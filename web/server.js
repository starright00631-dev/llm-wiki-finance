'use strict';

/**
 * ICM-Marcus pretotype — native Koa backend server.
 *
 * NATIVE KOA — no koa-connect, no Express middleware wrappers. This rewrite
 * was mandated after the koa-connect wrapper caused ctx leaks.
 *
 * Routes:
 *   GET  /                            -> redirect to /landing.html
 *   GET  /upload                      -> serve web/public/upload.html
 *   GET  /query                       -> serve web/public/query.html
 *   GET  /result/:id                  -> serve web/public/viewer.html
 *   GET  /wiki                        -> serve web/public/wiki.html
 *   GET  /wiki.html                   -> serve web/public/wiki.html
 *   POST /api/upload                  -> multipart PDF + question -> { result_id }
 *   POST /api/query                   -> { question, topic_slug? } -> cited answer
 *   GET  /api/result/:id              -> JSON result envelope
 *   GET  /api/result/:id/stream       -> SSE stream of processing steps
 *   GET  /api/wiki/:topic_slug        -> compiled articles + activity log
 *   GET  /api/status                  -> LLM mode + available topics
 *   GET  /api/health                  -> { status, timestamp }
 *   GET  /api/demo-results            -> list demo result IDs (optional topic_slug filter)
 */

// --- Core module imports (needed before .env loading below) -----------------
const path = require('path');
const fs = require('fs');
const dns = require('dns');
const dnsPromises = dns.promises;
const crypto = require('crypto');

// --- .env loading (optional, makes LLM_API_KEY available to subprocess) -----
// Try dotenv first; fall back to manual parsing so the server works even
// without the dotenv npm package installed.
try {
  require('dotenv').config({ path: path.join(__dirname, '.env') });
} catch (e) {
  const envPath = path.join(__dirname, '.env');
  try {
    if (fs.existsSync(envPath)) {
      const content = fs.readFileSync(envPath, 'utf-8');
      for (const line of content.split('\n')) {
        const m = line.match(/^\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*)\s*$/);
        if (m && !(m[1] in process.env)) {
          let val = m[2];
          // Strip surrounding quotes if present
          if ((val.startsWith('"') && val.endsWith('"')) ||
              (val.startsWith("'") && val.endsWith("'"))) {
            val = val.slice(1, -1);
          }
          process.env[m[1]] = val;
        }
      }
    }
  } catch (readErr) {
    // .env not readable — continue with existing env
  }
}

const Koa = require('koa');
const Router = require('@koa/router');
const multer = require('@koa/multer');
const serve = require('koa-static');
const bodyParser = require('koa-bodyparser');
const { execFile } = require('child_process');

const storage = require('./storage');
const { canUpload, remaining } = require('./rate_limiter');

const PORT = process.env.PORT || 3000;
const PROJECT_ROOT = path.join(__dirname, '..');
const PUBLIC_DIR = path.join(__dirname, 'public');
const PYTHON_SCRIPT = path.join(__dirname, 'run_pipeline.py');
const GET_WIKI_SCRIPT = path.join(__dirname, 'get_wiki.py');
const QUERY_SCRIPT = path.join(__dirname, 'query_pipeline.py');
const PIPELINE_TIMEOUT_MS = 120000; // Marcus abandons after 2 minutes
const WIKI_SCRIPT_TIMEOUT_MS = 30000;
const QUERY_TIMEOUT_MS = 90000; // LLM synthesis across articles
const MAX_PDF_BYTES = 10 * 1024 * 1024; // 10MB
const MAX_QUESTION_CHARS = 500;

// FIX (DEFECT 4): Query cache TTL. The Python query_pipeline.py writes
// SHA256-keyed cache files to cache/query/*.json with no expiry, so mock-mode
// garbage from a previous run can be served as real. The Node.js layer prunes
// stale entries before invoking Python (see pruneStaleQueryCache), which makes
// Python see a cache miss and re-run the LLM. Default: 24 hours.
const CACHE_TTL_MS = 24 * 60 * 60 * 1000; // 86400000 ms
const QUERY_CACHE_DIR = path.join(PROJECT_ROOT, 'cache', 'query');

// Topic slug validator (path traversal prevention)
const SLUG_RE = /^[a-zA-Z0-9_-]+$/;

// Build env for Python subprocesses, explicitly forwarding LLM config so the
// pipeline can call GLM-4-Flash even if the parent process env was filtered.
function buildPythonEnv() {
  return {
    ...process.env,
    // Critical: Python scripts import from src/ (e.g. coverage.fields,
    // consensus.engine). Without this, generator.py fails with
    // ModuleNotFoundError: No module named 'coverage' — breaking
    // /api/dashboard and /api/brief, which the landing page depends on.
    PYTHONPATH: [
      path.join(PROJECT_ROOT, 'src'),
      process.env.PYTHONPATH || '',
    ].filter(Boolean).join(path.delimiter),
    LLM_API_KEY: process.env.LLM_API_KEY || '',
    LLM_BASE_URL: process.env.LLM_BASE_URL || '',
    LLM_MODEL: process.env.LLM_MODEL || '',
  };
}

const app = new Koa();
const router = new Router();

// --- multer: memory storage so storage.savePdf(originalName, buffer) owns disk I/O
const upload = multer({
  storage: multer.memoryStorage(),
  limits: { fileSize: MAX_PDF_BYTES },
  fileFilter: (req, file, cb) => {
    const ext = path.extname(file.originalname).toLowerCase();
    if (ext !== '.pdf') {
      const err = new Error('Only PDF files are allowed (.pdf extension)');
      err.status = 400;
      return cb(err);
    }
    cb(null, true);
  },
});

// ---------------------------------------------------------------------------
// Global error handler (safety net for middleware-thrown errors like multer's)
// ---------------------------------------------------------------------------
app.use(async (ctx, next) => {
  try {
    await next();
  } catch (err) {
    if (err && err.code === 'LIMIT_FILE_SIZE') {
      ctx.status = 413;
      ctx.type = 'application/json';
      ctx.body = { error: 'File too large. Maximum 10MB PDF.' };
      return;
    }
    ctx.status = (err && err.status) || 500;
    ctx.type = 'application/json';
    // For 5xx errors, return a generic message to avoid leaking implementation
    // details (file paths, library names, stack info). For 4xx errors, the
    // message is typically user-facing (e.g. validation) and safe to return.
    if (ctx.status >= 500) {
      ctx.body = { error: 'Internal Server Error' };
      console.error('[server] unhandled error:', err);
    } else {
      ctx.body = { error: (err && err.message) || 'Request failed' };
    }
  }
});

// ---------------------------------------------------------------------------
// Security headers (manual, helmet-light)
// ---------------------------------------------------------------------------
app.use(async (ctx, next) => {
  ctx.set('X-Content-Type-Options', 'nosniff');
  await next();
});

// --- bodyparser: parses JSON/form bodies, skips multipart (left to multer)
app.use(bodyParser());

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

async function listTopics() {
  const topicsDir = path.join(PROJECT_ROOT, 'topics');
  try {
    const entries = await fs.promises.readdir(topicsDir, { withFileTypes: true });
    return entries
      .filter((e) => e.isDirectory() && !e.name.startsWith('.'))
      .map((e) => e.name)
      .sort();
  } catch (err) {
    return [];
  }
}

// FIX (DEFECT 4): Prune stale query cache entries before invoking Python.
// query_pipeline.py caches results in cache/query/<sha256>.json with no TTL.
// Without this prune, mock-mode garbage from a previous run (or any stale
// answer) would be served as fresh. We delete any cache file whose mtime is
// older than CACHE_TTL_MS, so Python sees a miss and re-runs the pipeline.
// Errors are logged and swallowed — cache pruning must never break a query.
async function pruneStaleQueryCache() {
  let entries;
  try {
    entries = await fs.promises.readdir(QUERY_CACHE_DIR, { withFileTypes: true });
  } catch (err) {
    // ENOENT is expected on a fresh install; nothing to prune.
    return;
  }
  const now = Date.now();
  for (const entry of entries) {
    if (!entry.isFile() || !entry.name.endsWith('.json')) continue;
    const full = path.join(QUERY_CACHE_DIR, entry.name);
    try {
      const stat = await fs.promises.stat(full);
      if (now - stat.mtimeMs > CACHE_TTL_MS) {
        await fs.promises.unlink(full);
        console.log(`[query-cache] pruned stale entry ${entry.name} (age=${Math.round((now - stat.mtimeMs) / 1000)}s)`);
      }
    } catch (statErr) {
      // File may have been removed concurrently; not fatal.
      console.warn(`[query-cache] could not stat ${entry.name}:`, statErr.message);
    }
  }
}

// ---------------------------------------------------------------------------
// Multi-source ingest helpers (URL + text)
// ---------------------------------------------------------------------------

const MAX_URL_LENGTH = 2000;
const MAX_TEXT_BYTES = 100 * 1024;       // 100KB for text ingest
const MAX_URL_CONTENT_BYTES = 10 * 1024 * 1024; // 10MB for URL fetch
const URL_FETCH_TIMEOUT_MS = 30000;      // 30s
const MAX_QUESTION_LENGTH = 500;
const MAX_TITLE_LENGTH = 200;

const PRIVATE_HOSTNAMES = new Set([
  'localhost', '0.0.0.0', '::', '::1', '[::1]', 'ip6-localhost',
  'ip6-loopback', 'broadcasthost',
]);

function isPrivateIPv4(ip) {
  const parts = ip.split('.').map(Number);
  if (parts.length !== 4 || parts.some((p) => isNaN(p) || p < 0 || p > 255)) {
    return false;
  }
  const [a, b] = parts;
  // 0.0.0.0/8, 10.0.0.0/8, 127.0.0.0/8, 169.254.0.0/16,
  // 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10 (CGNAT)
  if (a === 0 || a === 10 || a === 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  return false;
}

function isPrivateIPv6(ip) {
  const lower = ip.toLowerCase();
  if (lower === '::1' || lower === '::') return true;
  if (lower.startsWith('fc') || lower.startsWith('fd')) return true; // fc00::/7
  if (lower.startsWith('fe8') || lower.startsWith('fe9') ||
      lower.startsWith('fea') || lower.startsWith('feb')) return true; // fe80::/10
  // IPv4-mapped IPv6 (::ffff:x.x.x.x)
  const v4Mapped = lower.match(/::ffff:(\d+\.\d+\.\d+\.\d+)$/);
  if (v4Mapped) return isPrivateIPv4(v4Mapped[1]);
  return false;
}

function isPrivateIP(ip) {
  if (!ip) return true;
  if (ip.includes(':')) return isPrivateIPv6(ip);
  if (ip.includes('.')) return isPrivateIPv4(ip);
  return true; // unknown format, treat as private (safe default)
}

// SSRF check: validate URL protocol, hostname, and resolved IP addresses.
async function validateUrlSafe(urlStr) {
  let parsed;
  try {
    parsed = new URL(urlStr);
  } catch {
    return { safe: false, reason: 'Invalid URL format' };
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return { safe: false, reason: 'Only http/https protocols are allowed' };
  }
  const hostname = parsed.hostname.replace(/^\[|\]$/g, ''); // strip IPv6 brackets
  if (PRIVATE_HOSTNAMES.has(hostname.toLowerCase())) {
    return { safe: false, reason: 'Hostname is blocked (localhost/private)' };
  }
  // Resolve hostname and reject if any resolved IP is private
  try {
    const addresses = await dnsPromises.lookup(hostname, { all: true });
    if (addresses.length === 0) {
      return { safe: false, reason: 'Could not resolve hostname' };
    }
    for (const addr of addresses) {
      if (isPrivateIP(addr.address)) {
        return { safe: false, reason: 'Hostname resolves to a private IP address' };
      }
    }
  } catch (err) {
    return { safe: false, reason: 'DNS resolution failed: ' + (err.message || 'unknown error') };
  }
  return { safe: true, parsed };
}

// Basic HTML → plain text conversion (no external dependencies).
function htmlToText(html) {
  let text = html;
  // Remove script/style/noscript blocks (with content)
  text = text.replace(/<script[\s\S]*?<\/script>/gi, '');
  text = text.replace(/<style[\s\S]*?<\/style>/gi, '');
  text = text.replace(/<noscript[\s\S]*?<\/noscript>/gi, '');
  // Remove HTML comments
  text = text.replace(/<!--[\s\S]*?-->/g, '');
  // Convert block-level closing tags + <br> to newlines
  text = text.replace(/<\/(p|div|li|h[1-6]|tr|ul|ol|table|section|article|header|footer)>/gi, '\n');
  text = text.replace(/<br\s*\/?>/gi, '\n');
  // Remove all remaining tags
  text = text.replace(/<[^>]+>/g, '');
  // Decode common HTML entities
  text = text.replace(/&amp;/g, '&')
             .replace(/&lt;/g, '<')
             .replace(/&gt;/g, '>')
             .replace(/&quot;/g, '"')
             .replace(/&#39;/g, "'")
             .replace(/&#x27;/g, "'")
             .replace(/&nbsp;/g, ' ')
             .replace(/&#(\d+);/g, (_, dec) => String.fromCharCode(parseInt(dec, 10)))
             .replace(/&#x([0-9a-fA-F]+);/g, (_, hex) => String.fromCharCode(parseInt(hex, 16)));
  // Collapse whitespace
  text = text.replace(/[ \t]+/g, ' ');
  text = text.replace(/\n{3,}/g, '\n\n');
  text = text.split('\n').map((l) => l.trim()).join('\n').trim();
  return text;
}

function extractHtmlTitle(html) {
  const m = html.match(/<title[^>]*>([\s\S]*?)<\/title>/i);
  if (!m) return '';
  let title = m[1];
  title = title.replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
               .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&nbsp;/g, ' ');
  return title.trim();
}

// Slugify text for filename use (lowercase, hyphenated, max 40 chars).
function slugifyText(text) {
  let slug = (text || '').toLowerCase()
    .replace(/[^\w\s-]/g, '')
    .replace(/[\s_]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 40);
  if (!slug) slug = 'ingest';
  return slug;
}

function makeRawFilename(sourceText) {
  const today = new Date().toISOString().slice(0, 10); // YYYY-MM-DD
  const slug = slugifyText(sourceText);
  const rand = crypto.randomBytes(3).toString('hex');
  return `${today}-${slug}-${rand}.md`;
}

// Save a raw source file under topics/<topic_slug>/raw/<subdir>/<filename>.md
async function saveRawSource(topicSlug, subdir, filename, frontmatter, body) {
  const dir = path.join(PROJECT_ROOT, 'topics', topicSlug, 'raw', subdir);
  await fs.promises.mkdir(dir, { recursive: true });
  const filepath = path.join(dir, filename);
  const content = frontmatter + '\n\n' + body;
  await fs.promises.writeFile(filepath, content, 'utf-8');
  return filepath;
}

// Shared pipeline runner — calls run_pipeline.py and returns parsed JSON.
async function runPipeline(filepath, question, topicSlug) {
  return new Promise((resolve, reject) => {
    const args = [PYTHON_SCRIPT, filepath, question, topicSlug];
    const env = buildPythonEnv();
    execFile(
      'python',
      args,
      { cwd: PROJECT_ROOT, env, timeout: PIPELINE_TIMEOUT_MS, maxBuffer: 10 * 1024 * 1024 },
      (err, stdout, stderr) => {
        if (err) {
          if (stderr) {
            console.error('[pipeline] stderr:', stderr.toString().slice(0, 2000));
          }
          if (err.killed) {
            return reject(new Error(`Pipeline timed out after ${PIPELINE_TIMEOUT_MS / 1000}s`));
          }
          if (err.code === 'ENOENT') {
            return reject(new Error('Python executable not found. Ensure "python" is on PATH.'));
          }
          return reject(new Error(`Pipeline failed: ${err.message}`));
        }
        let parsed;
        try {
          parsed = JSON.parse(stdout.toString());
        } catch (e) {
          console.error('[pipeline] non-JSON stdout (first 500 chars):', stdout.toString().slice(0, 500));
          return reject(new Error('Pipeline did not return valid JSON'));
        }
        resolve(parsed);
      }
    );
  });
}

// Validate question string (non-empty, max 500 chars). Returns trimmed question or throws.
function validateQuestion(questionRaw) {
  const question = (questionRaw || '').trim();
  if (!question) {
    const err = new Error('Question is required');
    err.status = 400;
    throw err;
  }
  if (question.length > MAX_QUESTION_LENGTH) {
    const err = new Error(`Question exceeds ${MAX_QUESTION_LENGTH} characters`);
    err.status = 400;
    throw err;
  }
  return question;
}

// Validate topic_slug (alphanumeric, hyphens, underscores). Returns default if empty.
function validateTopicSlug(topicSlugRaw) {
  const topicSlug = (topicSlugRaw || '').trim() || 'broker-research';
  if (!SLUG_RE.test(topicSlug)) {
    const err = new Error('Invalid topic_slug: only letters, numbers, hyphens, and underscores are allowed');
    err.status = 400;
    throw err;
  }
  return topicSlug;
}

// ---------------------------------------------------------------------------
// Routes
// ---------------------------------------------------------------------------

router.get('/', async (ctx) => {
  try {
    // Primary landing = cross-broker compare dashboard (10 decision-grade artifacts)
    // The morning brief (landing.html) remains accessible via the "晨会" nav link.
    ctx.redirect('/compare.html');
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[/] error:', err);
  }
});

router.get('/api/health', async (ctx) => {
  try {
    ctx.body = { status: 'ok', timestamp: new Date().toISOString() };
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[health] error:', err);
  }
});

// --- GET /api/status — LLM mode + available topics (for the LLM badge) ------
router.get('/api/status', async (ctx) => {
  try {
    const rawKey = (process.env.LLM_API_KEY || '').trim();
    // Treat placeholder values as "not configured"
    const PLACEHOLDERS = new Set(['', 'PASTE_YOUR_KEY_HERE', 'YOUR_KEY_HERE', 'TODO', 'xxx']);
    const hasKey = !!rawKey && !PLACEHOLDERS.has(rawKey);
    const llm_mode = hasKey ? 'live' : 'mock';
    const model = hasKey
      ? (process.env.LLM_MODEL || 'z-ai/glm-5.2')
      : 'mock';
    const topics = await listTopics();
    ctx.type = 'application/json';
    ctx.body = { llm_mode, model, topics };
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[status] error:', err);
  }
});

router.get('/api/demo-results', async (ctx) => {
  try {
    const topicFilter = ctx.query.topic_slug;
    const results = await storage.listResults();

    if (!topicFilter) {
      ctx.type = 'application/json';
      ctx.body = results;
      return;
    }

    // Validate the filter to avoid injection / weird input
    if (!SLUG_RE.test(topicFilter)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid topic_slug filter' };
      return;
    }

    // Filter by reading each result's full data and checking wiki_path,
    // which contains "topics/<topic_slug>/...".
    const filtered = [];
    for (const r of results) {
      try {
        const full = await storage.getResult(r.id);
        const wikiPath = full.wiki_path || '';
        if (
          wikiPath.includes(`topics${path.sep}${topicFilter}`) ||
          wikiPath.includes(`topics/${topicFilter}`)
        ) {
          filtered.push(r);
        }
      } catch (e) {
        /* skip unreadable */
      }
    }

    ctx.type = 'application/json';
    ctx.body = filtered;
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[demo-results] error:', err);
  }
});

router.get('/api/result/:id', async (ctx) => {
  try {
    const id = ctx.params.id;
    // Security: validate result ID to prevent path traversal (e.g. ../../etc/passwd).
    // Result IDs are generated as `${Date.now()}-${crypto.randomBytes(4).toString('hex')}`,
    // so only alphanumeric, hyphens, and underscores are legitimate.
    if (!SLUG_RE.test(id)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid result ID' };
      return;
    }
    const result = await storage.getResult(id);
    ctx.type = 'application/json';
    ctx.body = {
      id: result.id || id,
      markdown: result.markdown,
      audit_report: result.audit_report,
      citations: result.citations || [],
      processing_steps: result.processing_steps || [],
      llm_mode: result.llm_mode || '',
      question: result.question,
      pdf_name: result.pdf_name,
      created_at: result.created_at,
    };
  } catch (err) {
    ctx.type = 'application/json';
    if (err.code === 'ENOENT') {
      ctx.status = 404;
      ctx.body = { error: 'Result not found' };
    } else {
      ctx.status = 500;
      ctx.body = { error: 'Internal Server Error' };
      console.error('[result] error:', err);
    }
  }
});

// --- GET /api/result/:id/stream — SSE stream of processing steps ------------
// Upload is synchronous, so the stored result already contains all processing
// steps. This endpoint replays them as SSE events for future streaming UI.
router.get('/api/result/:id/stream', async (ctx) => {
  const id = ctx.params.id;
  if (!SLUG_RE.test(id)) {
    ctx.status = 400;
    ctx.type = 'application/json';
    ctx.body = { error: 'Invalid result ID' };
    return;
  }

  let result;
  try {
    result = await storage.getResult(id);
  } catch (err) {
    ctx.type = 'application/json';
    ctx.status = err.code === 'ENOENT' ? 404 : 500;
    ctx.body = { error: err.code === 'ENOENT' ? 'Result not found' : 'Internal Server Error' };
    return;
  }

  // SSE headers
  ctx.status = 200;
  ctx.set('Content-Type', 'text/event-stream; charset=utf-8');
  ctx.set('Cache-Control', 'no-cache, no-transform');
  ctx.set('Connection', 'keep-alive');
  ctx.set('X-Accel-Buffering', 'no'); // disable nginx buffering if proxied

  const steps = Array.isArray(result.processing_steps) ? result.processing_steps : [];
  const res = ctx.res;

  // Flush headers immediately so the client knows the stream started.
  if (typeof res.flushHeaders === 'function') {
    res.flushHeaders();
  }

  // Send each stored step as an SSE "step" event.
  for (const step of steps) {
    res.write(`event: step\ndata: ${JSON.stringify(step)}\n\n`);
  }

  // Final "done" event signals the stream is complete.
  res.write(`event: done\ndata: ${JSON.stringify({ result_id: id })}\n\n`);
  res.end();
});

// --- GET /api/wiki/stats — aggregate wiki counts (FIX DEFECT 2) ------------
// query.html calls /api/wiki/stats?topic=<slug> to show an article count on
// the welcome screen. Previously this endpoint did not exist, so the fetch
// failed silently and the count stayed as "—". We compute real counts by
// scanning topics/<slug>/wiki/concepts/*.md and topics/<slug>/raw/papers/*.md.
// An optional ?topic=<slug> scopes counts to a single topic; without it, we
// aggregate across all topics. Response shape (always):
//   { topic_count, article_count, raw_count, last_updated }
router.get('/api/wiki/stats', async (ctx) => {
  try {
    const topicFilter = typeof ctx.query.topic === 'string' ? ctx.query.topic.trim() : '';
    if (topicFilter && !SLUG_RE.test(topicFilter)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid topic: only letters, numbers, hyphens, and underscores are allowed' };
      return;
    }

    const topicsRoot = path.join(PROJECT_ROOT, 'topics');
    let topicDirs;
    try {
      const entries = await fs.promises.readdir(topicsRoot, { withFileTypes: true });
      topicDirs = entries
        .filter((e) => e.isDirectory() && !e.name.startsWith('.'))
        .map((e) => e.name)
        .filter((name) => !topicFilter || name === topicFilter)
        .sort();
    } catch (err) {
      // topics/ missing — treat as empty wiki.
      topicDirs = [];
    }

    let articleCount = 0;
    let rawCount = 0;
    let lastUpdatedMs = 0;

    for (const topicName of topicDirs) {
      const conceptsDir = path.join(topicsRoot, topicName, 'wiki', 'concepts');
      const papersDir = path.join(topicsRoot, topicName, 'raw', 'papers');

      // Count compiled wiki concept articles (*.md only).
      try {
        const files = await fs.promises.readdir(conceptsDir, { withFileTypes: true });
        for (const f of files) {
          if (!f.isFile() || !f.name.endsWith('.md')) continue;
          articleCount++;
          try {
            const st = await fs.promises.stat(path.join(conceptsDir, f.name));
            if (st.mtimeMs > lastUpdatedMs) lastUpdatedMs = st.mtimeMs;
          } catch (e) { /* ignore stat failure on individual file */ }
        }
      } catch (err) {
        // concepts dir missing for this topic — skip.
      }

      // Count ingested raw papers (*.md only — PDFs are the binary source, not
      // a wiki article, so we follow the spec which says scan *.md).
      try {
        const files = await fs.promises.readdir(papersDir, { withFileTypes: true });
        for (const f of files) {
          if (!f.isFile() || !f.name.endsWith('.md')) continue;
          rawCount++;
          try {
            const st = await fs.promises.stat(path.join(papersDir, f.name));
            if (st.mtimeMs > lastUpdatedMs) lastUpdatedMs = st.mtimeMs;
          } catch (e) { /* ignore stat failure on individual file */ }
        }
      } catch (err) {
        // papers dir missing for this topic — skip.
      }
    }

    ctx.type = 'application/json';
    ctx.body = {
      topic_count: topicDirs.length,
      article_count: articleCount,
      raw_count: rawCount,
      last_updated: lastUpdatedMs > 0 ? new Date(lastUpdatedMs).toISOString() : null,
    };
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[wiki:stats] error:', err);
  }
});

// --- GET /api/raw/:topicSlug/:filename — serve raw paper text (FIX DEFECT 3) -
// Frontend has no way to download the underlying raw markdown for a paper
// without this endpoint. We serve ONLY from topics/<topicSlug>/raw/papers/,
// with strict validation on both path segments to prevent traversal:
//   - topicSlug must match COVERAGE_TICKER_RE (alphanumeric + . _ -)
//   - filename must match SAFE_RAW_FILENAME_RE (alphanumeric + . _ -), no '..'
// Content-Type is text/markdown so browsers render it as text.
router.get('/api/raw/:topicSlug/:filename', async (ctx) => {
  try {
    const topicSlug = ctx.params.topicSlug;
    const filename = ctx.params.filename;

    // Validate topic slug against the coverage ticker regex (allows dots,
    // underscores, hyphens, alphanumerics; max 32 chars).
    if (!COVERAGE_TICKER_RE.test(topicSlug)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid topicSlug' };
      return;
    }

    // Validate filename: alphanumeric, dash, dot, underscore, and CJK
    // characters (research report filenames contain Chinese broker names).
    // Reject path separators, ".." segments, or other special characters.
    // Path traversal is blocked by the ".." check + resolvedPath check below.
    const SAFE_RAW_FILENAME_RE = /^[A-Za-z0-9._\u4e00-\u9fff\u3400-\u4dbf-]{1,128}$/;
    if (!SAFE_RAW_FILENAME_RE.test(filename) || filename.includes('..')) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid filename' };
      return;
    }

    const papersDir = path.join(PROJECT_ROOT, 'topics', topicSlug, 'raw', 'papers');
    const filePath = path.join(papersDir, filename);

    // Defense-in-depth: ensure the resolved path is still inside papersDir.
    // (path.join normalizes, but this guards against any clever bypass.)
    const resolvedPapers = path.resolve(papersDir);
    const resolvedFile = path.resolve(filePath);
    if (!resolvedFile.startsWith(resolvedPapers + path.sep) && resolvedFile !== resolvedPapers) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid filename' };
      return;
    }

    try {
      await fs.promises.access(resolvedFile, fs.constants.R_OK);
    } catch (err) {
      ctx.status = 404;
      ctx.type = 'application/json';
      ctx.body = { error: 'File not found' };
      return;
    }

    ctx.status = 200;
    ctx.set('Content-Type', 'text/markdown; charset=utf-8');
    ctx.body = fs.createReadStream(resolvedFile);
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[raw] error:', err);
  }
});

// --- GET /api/wiki/:topic_slug — compiled articles + activity log ----------
router.get('/api/wiki/:topic_slug', async (ctx) => {
  const topicSlug = ctx.params.topic_slug;
  if (!SLUG_RE.test(topicSlug)) {
    ctx.status = 400;
    ctx.type = 'application/json';
    ctx.body = { error: 'Invalid topic_slug: only letters, numbers, hyphens, and underscores are allowed' };
    return;
  }

  // Check topic directory exists before spawning Python (cheap 404)
  const topicDir = path.join(PROJECT_ROOT, 'topics', topicSlug);
  try {
    await fs.promises.access(topicDir, fs.constants.R_OK);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = { error: 'Topic not found' };
    return;
  }

  try {
    const output = await new Promise((resolve, reject) => {
      const env = buildPythonEnv();
      execFile(
        'python',
        [GET_WIKI_SCRIPT, topicSlug],
        { cwd: PROJECT_ROOT, env, timeout: WIKI_SCRIPT_TIMEOUT_MS, maxBuffer: 5 * 1024 * 1024 },
        (err, stdout, stderr) => {
          if (err) {
            if (stderr) {
              console.error('[wiki] stderr:', stderr.toString().slice(0, 1000));
            }
            return reject(err);
          }
          resolve(stdout.toString());
        }
      );
    });

    const data = JSON.parse(output);
    // If the Python script reported a missing topic, surface as 404.
    if (data.error && data.articles && data.articles.length === 0) {
      ctx.status = 404;
      ctx.type = 'application/json';
      ctx.body = { error: 'Topic not found' };
      return;
    }
    ctx.type = 'application/json';
    ctx.body = data;
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[wiki] error:', err);
  }
});

router.post('/api/upload', upload.single('pdf'), async (ctx) => {
  try {
    const ip = ctx.ip;

    // Validate file presence BEFORE consuming a rate-limit slot
    const file = ctx.file;
    if (!file) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'No PDF file uploaded (multipart field name must be "pdf")' };
      return;
    }

    const question = (ctx.request.body && ctx.request.body.question) || '';
    if (!question.trim()) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Question is required' };
      return;
    }

    const topicSlug =
      (ctx.request.body && ctx.request.body.topic_slug) || 'broker-research';

    // Security: validate topic_slug to prevent path traversal in the Python
    // pipeline (run_pipeline.py builds paths like project_root/topics/<topic_slug>).
    // Only alphanumeric, hyphens, and underscores are allowed.
    if (!SLUG_RE.test(topicSlug)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid topic_slug: only letters, numbers, hyphens, and underscores are allowed' };
      return;
    }

    // Security: verify the uploaded file is actually a PDF by checking magic bytes.
    // Multer's fileFilter only checks the extension, which can be spoofed.
    const PDF_MAGIC = Buffer.from('%PDF', 'ascii');
    if (!file.buffer || file.buffer.length < 4 || !file.buffer.slice(0, 4).equals(PDF_MAGIC)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'File is not a valid PDF (missing %PDF magic bytes)' };
      return;
    }

    // Rate limit: 10 uploads/hour per IP
    if (!canUpload(ip)) {
      ctx.status = 429;
      ctx.type = 'application/json';
      ctx.body = {
        error: 'Rate limit exceeded: max 10 uploads per hour. Please try again later.',
      };
      return;
    }
    ctx.set('X-RateLimit-Remaining', String(remaining(ip)));

    // Save PDF to disk
    const { filepath } = await storage.savePdf(file.originalname, file.buffer);

    // Call Python pipeline: python run_pipeline.py <pdfPath> <question> <topicSlug>
    // Explicitly forward LLM env vars so the subprocess can reach GLM-4-Flash.
    const pipelineOutput = await new Promise((resolve, reject) => {
      const args = [PYTHON_SCRIPT, filepath, question, topicSlug];
      const env = buildPythonEnv();
      execFile(
        'python',
        args,
        { cwd: PROJECT_ROOT, env, timeout: PIPELINE_TIMEOUT_MS, maxBuffer: 10 * 1024 * 1024 },
        (err, stdout, stderr) => {
          if (err) {
            if (stderr) {
              console.error('[pipeline] stderr:', stderr.toString().slice(0, 2000));
            }
            if (err.killed) {
              return reject(
                new Error(`Pipeline timed out after ${PIPELINE_TIMEOUT_MS / 1000}s`)
              );
            }
            if (err.code === 'ENOENT') {
              return reject(
                new Error('Python executable not found. Ensure "python" is on PATH.')
              );
            }
            return reject(new Error(`Pipeline failed: ${err.message}`));
          }
          let parsed;
          try {
            parsed = JSON.parse(stdout.toString());
          } catch (e) {
            console.error(
              '[pipeline] non-JSON stdout (first 500 chars):',
              stdout.toString().slice(0, 500)
            );
            return reject(new Error('Pipeline did not return valid JSON'));
          }
          resolve(parsed);
        }
      );
    });

    // Persist the result envelope
    // Multer decodes multipart filenames as Latin-1; re-decode as UTF-8 for CJK
    const pdfName = Buffer.from(file.originalname, 'latin1').toString('utf8');
    const resultId = await storage.saveResult({
      markdown: pipelineOutput.markdown,
      audit_report: pipelineOutput.audit_report,
      citations: pipelineOutput.citations || [],
      processing_steps: pipelineOutput.processing_steps || [],
      wiki_path: pipelineOutput.wiki_path,
      llm_mode: pipelineOutput.llm_mode,
      question,
      pdf_name: pdfName,
      created_at: new Date().toISOString(),
    });

    ctx.type = 'application/json';
    ctx.body = { result_id: resultId };
  } catch (err) {
    ctx.status = err.status || 500;
    ctx.type = 'application/json';
    // For 5xx errors, return a generic message to avoid leaking implementation
    // details (e.g. Python traceback fragments, file paths). 4xx errors are
    // typically user-facing (validation, rate limit) and safe to expose.
    if (ctx.status >= 500) {
      ctx.body = { error: 'Upload processing failed' };
    } else {
      ctx.body = { error: err.message || 'Upload processing failed' };
    }
    console.error('[upload] error:', err);
  }
});

// --- POST /api/query — ask a question against the accumulated wiki ----------
// Accepts JSON: { question: string, topic_slug?: string }
// Returns: { markdown, query_answer, citations, llm_mode, articles_used, error }
//
// This is SEPARATE from /api/upload. Upload ingests ONE PDF into the wiki.
// Query synthesizes across ALL accumulated wiki articles to answer a question.
// Anti-hallucination is enforced by query_pipeline.py: every citation points
// to a real wiki article, and the LLM is grounded strictly in article bodies.
router.post('/api/query', async (ctx) => {
  try {
    const ip = ctx.ip;

    // Rate limit: reuse the upload bucket (same IP-based sliding window).
    // Query is cheaper than upload, but applying the same cap keeps abuse
    // simple to reason about.
    if (!canUpload(ip)) {
      ctx.status = 429;
      ctx.type = 'application/json';
      ctx.body = {
        error: 'Rate limit exceeded: max 10 requests per hour. Please try again later.',
      };
      return;
    }
    ctx.set('X-RateLimit-Remaining', String(remaining(ip)));

    // --- Validate body ---
    const body = ctx.request.body || {};
    const question = typeof body.question === 'string' ? body.question : '';
    if (!question.trim()) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Question is required' };
      return;
    }
    if (question.length > MAX_QUESTION_CHARS) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: `Question too long (max ${MAX_QUESTION_CHARS} chars)` };
      return;
    }

    // --- Validate / default topic_slug ---
    let topicSlug = typeof body.topic_slug === 'string' ? body.topic_slug.trim() : '';
    if (!topicSlug) {
      const topics = await listTopics();
      if (topics.length === 0) {
        ctx.status = 400;
        ctx.type = 'application/json';
        ctx.body = { error: 'No topics available. Please upload a document first.' };
        return;
      }
      topicSlug = topics[0];
    }
    if (!SLUG_RE.test(topicSlug)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = {
        error: 'Invalid topic_slug: only letters, numbers, hyphens, and underscores are allowed',
      };
      return;
    }

    // Cheap 404 before spawning Python: verify topic dir exists.
    const topicDir = path.join(PROJECT_ROOT, 'topics', topicSlug);
    try {
      await fs.promises.access(topicDir, fs.constants.R_OK);
    } catch (err) {
      ctx.status = 404;
      ctx.type = 'application/json';
      ctx.body = { error: 'Topic not found' };
      return;
    }

    // FIX (DEFECT 4): Prune stale query cache entries before invoking Python.
    // Any cache file older than CACHE_TTL_MS is deleted so Python sees a miss
    // and re-runs the LLM, instead of returning stale/mock-mode garbage.
    await pruneStaleQueryCache();

    // --- Call Python: python query_pipeline.py <question> <topic_slug> ---
    const pipelineOutput = await new Promise((resolve, reject) => {
      const args = [QUERY_SCRIPT, question, topicSlug];
      const env = buildPythonEnv();
      execFile(
        'python',
        args,
        { cwd: PROJECT_ROOT, env, timeout: QUERY_TIMEOUT_MS, maxBuffer: 10 * 1024 * 1024 },
        (err, stdout, stderr) => {
          if (err) {
            if (stderr) {
              console.error('[query] stderr:', stderr.toString().slice(0, 2000));
            }
            if (err.killed) {
              return reject(new Error(`Query timed out after ${QUERY_TIMEOUT_MS / 1000}s`));
            }
            if (err.code === 'ENOENT') {
              return reject(new Error('Python executable not found. Ensure "python" is on PATH.'));
            }
            return reject(new Error(`Query failed: ${err.message}`));
          }
          let parsed;
          try {
            parsed = JSON.parse(stdout.toString());
          } catch (e) {
            console.error(
              '[query] non-JSON stdout (first 500 chars):',
              stdout.toString().slice(0, 500)
            );
            return reject(new Error('Query did not return valid JSON'));
          }
          resolve(parsed);
        }
      );
    });

    ctx.type = 'application/json';
    ctx.body = {
      markdown: pipelineOutput.markdown,
      query_answer: pipelineOutput.query_answer,
      citations: Array.isArray(pipelineOutput.citations) ? pipelineOutput.citations : [],
      llm_mode: pipelineOutput.llm_mode || '',
      articles_used: Array.isArray(pipelineOutput.articles_used) ? pipelineOutput.articles_used : [],
      error: pipelineOutput.error || null,
    };
  } catch (err) {
    ctx.status = err.status || 500;
    ctx.type = 'application/json';
    // For 5xx errors, return a generic message to avoid leaking implementation
    // details (Python traceback fragments, file paths). 4xx errors are
    // typically user-facing (validation, rate limit) and safe to expose.
    if (ctx.status >= 500) {
      ctx.body = { error: 'Query processing failed' };
    } else {
      ctx.body = { error: err.message || 'Query processing failed' };
    }
    console.error('[query] error:', err);
  }
});

// --- POST /api/ingest-url — fetch URL content, extract text, compile --------
router.post('/api/ingest-url', async (ctx) => {
  try {
    const ip = ctx.ip;
    const body = ctx.request.body || {};
    const url = (body.url || '').trim();
    const question = validateQuestion(body.question);
    const topicSlug = validateTopicSlug(body.topic_slug);

    // Validate URL presence and length
    if (!url) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'URL is required' };
      return;
    }
    if (url.length > MAX_URL_LENGTH) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: `URL exceeds ${MAX_URL_LENGTH} characters` };
      return;
    }

    // SSRF check: validate protocol, hostname, and resolved IP addresses
    const urlCheck = await validateUrlSafe(url);
    if (!urlCheck.safe) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'URL validation failed: ' + urlCheck.reason };
      return;
    }

    // Rate limit: reuse the same per-IP budget as /api/upload
    if (!canUpload(ip)) {
      ctx.status = 429;
      ctx.type = 'application/json';
      ctx.body = {
        error: 'Rate limit exceeded: max 10 uploads per hour. Please try again later.',
      };
      return;
    }
    ctx.set('X-RateLimit-Remaining', String(remaining(ip)));

    // Fetch URL content with timeout
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), URL_FETCH_TIMEOUT_MS);
    let response;
    try {
      response = await fetch(url, {
        signal: controller.signal,
        redirect: 'follow',
        headers: { 'User-Agent': 'ICM-Marcus/1.0 (Knowledge Compiler)' },
      });
    } catch (fetchErr) {
      if (fetchErr.name === 'AbortError') {
        ctx.status = 504;
        ctx.type = 'application/json';
        ctx.body = { error: `URL fetch timed out after ${URL_FETCH_TIMEOUT_MS / 1000}s` };
        return;
      }
      ctx.status = 502;
      ctx.type = 'application/json';
      ctx.body = { error: 'Failed to fetch URL: ' + (fetchErr.message || 'unknown error') };
      return;
    } finally {
      clearTimeout(timeout);
    }

    if (!response.ok) {
      ctx.status = 502;
      ctx.type = 'application/json';
      ctx.body = { error: `URL returned HTTP ${response.status}` };
      return;
    }

    // Check content length (header-based early reject)
    const contentLengthHeader = parseInt(response.headers.get('content-length') || '0', 10);
    if (contentLengthHeader > MAX_URL_CONTENT_BYTES) {
      ctx.status = 413;
      ctx.type = 'application/json';
      ctx.body = { error: 'URL content exceeds 10MB limit' };
      return;
    }

    // Read body and enforce size limit on actual content
    const responseText = await response.text();
    if (Buffer.byteLength(responseText, 'utf-8') > MAX_URL_CONTENT_BYTES) {
      ctx.status = 413;
      ctx.type = 'application/json';
      ctx.body = { error: 'URL content exceeds 10MB limit' };
      return;
    }

    // Extract title and text from HTML
    const pageTitle = extractHtmlTitle(responseText);
    const textContent = htmlToText(responseText);

    if (!textContent.trim()) {
      ctx.status = 422;
      ctx.type = 'application/json';
      ctx.body = { error: 'No text content could be extracted from the URL' };
      return;
    }

    // Save as raw/articles/<slug>.md with frontmatter
    const titleForSlug = pageTitle || urlCheck.parsed.hostname || 'url-ingest';
    const filename = makeRawFilename(titleForSlug);
    const today = new Date().toISOString().slice(0, 10);
    const safeTitle = (pageTitle || titleForSlug).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
    const safeUrl = url.replace(/\\/g, '\\\\').replace(/"/g, '\\"');
    const frontmatter = [
      '---',
      `title: "${safeTitle}"`,
      `source: "${safeUrl}"`,
      'type: articles',
      `ingested: ${today}`,
      'tags: [url, ingest]',
      'origin: url_fetch',
      `summary: "Ingested from ${safeUrl}"`,
      '---',
    ].join('\n');

    const filepath = await saveRawSource(topicSlug, 'articles', filename, frontmatter, textContent);

    // Call Python pipeline with the saved .md file path
    const pipelineOutput = await runPipeline(filepath, question, topicSlug);

    // Persist the result envelope (same shape as /api/upload)
    const resultId = await storage.saveResult({
      markdown: pipelineOutput.markdown,
      audit_report: pipelineOutput.audit_report,
      citations: pipelineOutput.citations || [],
      processing_steps: pipelineOutput.processing_steps || [],
      wiki_path: pipelineOutput.wiki_path,
      llm_mode: pipelineOutput.llm_mode,
      question,
      pdf_name: pageTitle || urlCheck.parsed.hostname,
      created_at: new Date().toISOString(),
    });

    ctx.type = 'application/json';
    ctx.body = { result_id: resultId };
  } catch (err) {
    ctx.status = err.status || 500;
    ctx.type = 'application/json';
    if (ctx.status >= 500) {
      ctx.body = { error: 'URL ingest processing failed' };
    } else {
      ctx.body = { error: err.message || 'URL ingest processing failed' };
    }
    console.error('[ingest-url] error:', err);
  }
});

// --- POST /api/ingest-text — save user-provided text, compile ---------------
router.post('/api/ingest-text', async (ctx) => {
  try {
    const ip = ctx.ip;
    const body = ctx.request.body || {};
    const text = body.text || '';
    const question = validateQuestion(body.question);
    const topicSlug = validateTopicSlug(body.topic_slug);

    // Validate text content
    if (!text.trim()) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Text content is required' };
      return;
    }
    if (Buffer.byteLength(text, 'utf-8') > MAX_TEXT_BYTES) {
      ctx.status = 413;
      ctx.type = 'application/json';
      ctx.body = { error: 'Text content exceeds 100KB limit' };
      return;
    }

    // Validate or derive title
    let title = (body.title || '').trim();
    if (!title) {
      // Derive from first non-empty line
      const firstLine = text.split('\n').find((l) => l.trim().length > 0);
      title = (firstLine || 'Text Ingest').slice(0, MAX_TITLE_LENGTH).trim();
    }
    if (title.length > MAX_TITLE_LENGTH) {
      title = title.slice(0, MAX_TITLE_LENGTH);
    }

    // Rate limit: reuse the same per-IP budget as /api/upload
    if (!canUpload(ip)) {
      ctx.status = 429;
      ctx.type = 'application/json';
      ctx.body = {
        error: 'Rate limit exceeded: max 10 uploads per hour. Please try again later.',
      };
      return;
    }
    ctx.set('X-RateLimit-Remaining', String(remaining(ip)));

    // Save as raw/notes/<slug>.md with frontmatter
    const filename = makeRawFilename(title);
    const today = new Date().toISOString().slice(0, 10);
    const safeTitle = title.replace(/\\/g, '\\\\').replace(/"/g, '\\"');
    const frontmatter = [
      '---',
      `title: "${safeTitle}"`,
      'source: "TEXT_INPUT"',
      'type: notes',
      `ingested: ${today}`,
      'tags: [text, ingest]',
      'origin: text_input',
      `summary: "User-provided text: ${safeTitle}"`,
      '---',
    ].join('\n');

    const filepath = await saveRawSource(topicSlug, 'notes', filename, frontmatter, text);

    // Call Python pipeline with the saved .md file path
    const pipelineOutput = await runPipeline(filepath, question, topicSlug);

    // Persist the result envelope (same shape as /api/upload)
    const resultId = await storage.saveResult({
      markdown: pipelineOutput.markdown,
      audit_report: pipelineOutput.audit_report,
      citations: pipelineOutput.citations || [],
      processing_steps: pipelineOutput.processing_steps || [],
      wiki_path: pipelineOutput.wiki_path,
      llm_mode: pipelineOutput.llm_mode,
      question,
      pdf_name: title,
      created_at: new Date().toISOString(),
    });

    ctx.type = 'application/json';
    ctx.body = { result_id: resultId };
  } catch (err) {
    ctx.status = err.status || 500;
    ctx.type = 'application/json';
    if (ctx.status >= 500) {
      ctx.body = { error: 'Text ingest processing failed' };
    } else {
      ctx.body = { error: err.message || 'Text ingest processing failed' };
    }
    console.error('[ingest-text] error:', err);
  }
});

// --- POST /api/compile-all — recompile all raw sources in a topic ----------
// Recompiles every raw/papers/*.md in the topic by running the full pipeline
// (extract → compile → render → audit gates). Returns {article_count, errors}.
// This is the honest path: every article goes through all 12 gates.
router.post('/api/compile-all', async (ctx) => {
  try {
    const body = ctx.request.body || {};
    const topicSlug = body.topic_slug;
    if (!topicSlug || !SLUG_RE.test(topicSlug)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid or missing topic_slug' };
      return;
    }

    const papersDir = path.join(PROJECT_ROOT, 'topics', topicSlug, 'raw', 'papers');
    let rawFiles = [];
    try {
      rawFiles = (await fs.promises.readdir(papersDir))
        .filter(f => f.endsWith('.md') && f !== '_index.md')
        .map(f => ({ name: f, path: path.join(papersDir, f) }));
    } catch (e) {
      // No papers directory — nothing to compile
      ctx.type = 'application/json';
      ctx.body = { article_count: 0, errors: [], message: 'No raw papers found in topic' };
      return;
    }

    if (rawFiles.length === 0) {
      ctx.type = 'application/json';
      ctx.body = { article_count: 0, errors: [], message: 'No raw papers found in topic' };
      return;
    }

    let successCount = 0;
    const errors = [];

    for (const rawFile of rawFiles) {
      // Find the .pdf sibling for G1/G2 gates
      const pdfPath = rawFile.path.replace(/\.md$/, '.pdf');
      let sourcePath = pdfPath;
      try {
        await fs.promises.access(pdfPath, fs.constants.R_OK);
      } catch {
        // No PDF sibling — use the .md file itself (G1/G2 will skip gracefully)
        sourcePath = rawFile.path;
      }

      try {
        const result = await runPipeline(sourcePath, '', topicSlug);
        if (result && !result.error) {
          successCount++;
        } else {
          errors.push({
            file: rawFile.name,
            error: result?.error || 'Unknown pipeline error'
          });
        }
      } catch (err) {
        errors.push({ file: rawFile.name, error: err.message });
      }
    }

    ctx.type = 'application/json';
    ctx.body = {
      article_count: successCount,
      errors,
      total_raw: rawFiles.length,
    };
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Compile-all failed: ' + (err.message || 'Internal Server Error') };
    console.error('[compile-all] error:', err);
  }
});

// --- HTML alias routes: serve specific files regardless of URL path --------

router.get('/upload', async (ctx) => {
  const filepath = path.join(PUBLIC_DIR, 'upload.html');
  try {
    await fs.promises.access(filepath, fs.constants.R_OK);
    ctx.type = 'html';
    ctx.body = fs.createReadStream(filepath);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = {
      error: 'Upload form (upload.html) not found. Ensure web/public/upload.html exists.',
    };
  }
});

router.get('/query', async (ctx) => {
  const filepath = path.join(PUBLIC_DIR, 'query.html');
  try {
    await fs.promises.access(filepath, fs.constants.R_OK);
    ctx.type = 'text/html; charset=utf-8';
    ctx.body = fs.createReadStream(filepath);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = {
      error: 'Query page (query.html) not found. Ensure web/public/query.html exists.',
    };
  }
});

router.get('/result/:id', async (ctx) => {
  // Validate result ID even for the HTML shell to prevent path traversal via
  // crafted URLs that might confuse downstream static handling.
  if (!SLUG_RE.test(ctx.params.id)) {
    ctx.status = 400;
    ctx.type = 'application/json';
    ctx.body = { error: 'Invalid result ID' };
    return;
  }
  const filepath = path.join(PUBLIC_DIR, 'viewer.html');
  try {
    await fs.promises.access(filepath, fs.constants.R_OK);
    ctx.type = 'html';
    ctx.body = fs.createReadStream(filepath);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = {
      error: 'Viewer (viewer.html) not found. Ensure web/public/viewer.html exists.',
    };
  }
});

router.get('/wiki', async (ctx) => {
  const filepath = path.join(PUBLIC_DIR, 'wiki.html');
  try {
    await fs.promises.access(filepath, fs.constants.R_OK);
    ctx.type = 'html';
    ctx.body = fs.createReadStream(filepath);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = {
      error: 'Wiki browser (wiki.html) not found. Ensure web/public/wiki.html exists.',
    };
  }
});

// --- GET /compare and /compare.html — serve the cross-broker comparison page
router.get('/compare', async (ctx) => {
  const filepath = path.join(PUBLIC_DIR, 'compare.html');
  try {
    await fs.promises.access(filepath, fs.constants.R_OK);
    ctx.type = 'html';
    ctx.body = fs.createReadStream(filepath);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = { error: 'Compare page (compare.html) not found.' };
  }
});

router.get('/compare.html', async (ctx) => {
  const filepath = path.join(PUBLIC_DIR, 'compare.html');
  try {
    await fs.promises.access(filepath, fs.constants.R_OK);
    ctx.type = 'html';
    ctx.body = fs.createReadStream(filepath);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = { error: 'Compare page (compare.html) not found.' };
  }
});

// ---------------------------------------------------------------------------
// GET /api/compare/:ticker — cross-broker comparison artifacts
//
// Invokes web/compare_api.py which loads cached structured extracts for the
// ticker, builds 6 + 4 = 10 decision-grade artifacts, and prints JSON.
// Strict 6-digit ticker validation (matches compare_api.py's ^\d{6}$).
//
// Returns: { ok, ticker, company, broker_count, brokers, artifacts }
// ---------------------------------------------------------------------------

const COMPARE_API_SCRIPT = path.join(__dirname, 'compare_api.py');
const COMPARE_TIMEOUT_MS = 90000; // allows LLM re-extraction if cache miss
const TICKER_6DIGIT_RE = /^\d{6}$/;

router.get('/api/compare/:ticker', async (ctx) => {
  try {
    const ticker = ctx.params.ticker;
    if (!TICKER_6DIGIT_RE.test(ticker)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid ticker format. Expected 6-digit code (e.g. 600353).' };
      return;
    }
    const output = await new Promise((resolve, reject) => {
      const env = buildPythonEnv();
      execFile(
        'python',
        [COMPARE_API_SCRIPT, ticker],
        { cwd: PROJECT_ROOT, env, timeout: COMPARE_TIMEOUT_MS, maxBuffer: 20 * 1024 * 1024 },
        (err, stdout, stderr) => {
          if (stderr) {
            console.error('[compare] stderr:', stderr.toString().slice(0, 2000));
          }
          if (err) {
            if (err.killed) {
              return reject(new Error(`Compare pipeline timed out after ${COMPARE_TIMEOUT_MS / 1000}s`));
            }
            if (err.code === 'ENOENT') {
              return reject(new Error('Python executable not found. Ensure "python" is on PATH.'));
            }
            return reject(err);
          }
          try {
            resolve(JSON.parse(stdout.toString()));
          } catch (e) {
            console.error('[compare] non-JSON stdout (first 500 chars):', stdout.toString().slice(0, 500));
            reject(new Error('Compare pipeline did not return valid JSON'));
          }
        }
      );
    });
    ctx.type = 'application/json';
    ctx.body = output;
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    // Preserve compare_api.py's structured error envelope if present
    const msg = (err && err.message) || 'Compare pipeline failed';
    ctx.body = { ok: false, error: msg };
    console.error('[compare] error:', msg);
  }
});

router.get('/wiki.html', async (ctx) => {
  const filepath = path.join(PUBLIC_DIR, 'wiki.html');
  try {
    await fs.promises.access(filepath, fs.constants.R_OK);
    ctx.type = 'html';
    ctx.body = fs.createReadStream(filepath);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = {
      error: 'Wiki browser (wiki.html) not found. Ensure web/public/wiki.html exists.',
    };
  }
});

// ---------------------------------------------------------------------------
// Coverage list / Watchlist — backed by topics/_coverage.json (Node CRUD)
// ---------------------------------------------------------------------------
// Ticker page — serves web/public/ticker.html.
// The client-side JS reads the ticker either from the URL path
// (/ticker/600353) or from the ?ticker= query param (/ticker.html?ticker=600353).
// ---------------------------------------------------------------------------

router.get('/ticker/:ticker', async (ctx) => {
  const filepath = path.join(PUBLIC_DIR, 'ticker.html');
  try {
    await fs.promises.access(filepath, fs.constants.R_OK);
    ctx.type = 'html';
    ctx.body = fs.createReadStream(filepath);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = {
      error: 'Ticker page (ticker.html) not found. Ensure web/public/ticker.html exists.',
    };
  }
});

router.get('/ticker.html', async (ctx) => {
  const filepath = path.join(PUBLIC_DIR, 'ticker.html');
  try {
    await fs.promises.access(filepath, fs.constants.R_OK);
    ctx.type = 'html';
    ctx.body = fs.createReadStream(filepath);
  } catch (err) {
    ctx.status = 404;
    ctx.type = 'application/json';
    ctx.body = {
      error: 'Ticker page (ticker.html) not found. Ensure web/public/ticker.html exists.',
    };
  }
});

// ---------------------------------------------------------------------------

const COVERAGE_FILE = path.join(PROJECT_ROOT, 'topics', '_coverage.json');
const COVERAGE_TICKER_RE = /^[A-Za-z0-9._-]{1,32}$/;
const COVERAGE_PRIORITY_RE = /^(tier0|tier1|tier2|tier3)$/;

async function readCoverageFile() {
  try {
    const raw = await fs.promises.readFile(COVERAGE_FILE, 'utf-8');
    const data = JSON.parse(raw);
    return Array.isArray(data.covered_names) ? data.covered_names : [];
  } catch (err) {
    if (err.code === 'ENOENT') return [];
    return [];
  }
}

async function writeCoverageFile(names) {
  await fs.promises.mkdir(path.dirname(COVERAGE_FILE), { recursive: true });
  const data = { version: 1, covered_names: names };
  await fs.promises.writeFile(
    COVERAGE_FILE,
    JSON.stringify(data, null, 2),
    'utf-8'
  );
}

// --- Coverage enrichment cache (5-minute TTL) -------------------------------
// enrich_coverage() scans the filesystem per ticker (brokers, staleness,
// health) which is more expensive than reading flat _coverage.json, so we
// memoize for COVERAGE_ENRICH_TTL_MS and dedupe concurrent refreshes.
const COVERAGE_ENRICH_TTL_MS = 5 * 60 * 1000; // 5 minutes
let _coverageEnrichCache = null;     // { data, ts }
let _coverageEnrichPromise = null;   // in-flight promise (dedupes concurrent)

async function readEnrichedCoverage() {
  const now = Date.now();
  if (_coverageEnrichCache && (now - _coverageEnrichCache.ts) < COVERAGE_ENRICH_TTL_MS) {
    return _coverageEnrichCache.data;
  }
  if (_coverageEnrichPromise) {
    return _coverageEnrichPromise;
  }
  _coverageEnrichPromise = new Promise((resolve, reject) => {
    // Call enrich_coverage directly via python -c so we get the enriched
    // watchlist (dynamic broker lists, staleness, health scores).
    execFile(
      'python',
      ['-c', 'from src.coverage.registry import enrich_coverage; import json; print(json.dumps(enrich_coverage("."), ensure_ascii=False))'],
      { cwd: PROJECT_ROOT, env: buildPythonEnv(), timeout: 15000, maxBuffer: 5 * 1024 * 1024 },
      (err, stdout, stderr) => {
        _coverageEnrichPromise = null;
        if (err) {
          if (stderr) {
            console.error('[coverage:enrich] stderr:', stderr.toString().slice(0, 1000));
          }
          return reject(err);
        }
        try {
          const data = JSON.parse(stdout.toString());
          _coverageEnrichCache = { data, ts: Date.now() };
          resolve(data);
        } catch (e) {
          reject(new Error('enrich_coverage did not return valid JSON'));
        }
      }
    );
  });
  return _coverageEnrichPromise;
}

router.get('/api/coverage', async (ctx) => {
  try {
    // Prefer enriched coverage (brokers, staleness, health) with 5-min
    // cache. Fall back to flat readCoverageFile() on error so the watchlist
    // still renders if the Python helper is unavailable.
    let data;
    try {
      data = await readEnrichedCoverage();
    } catch (pyErr) {
      console.error('[coverage:get] enrich failed, falling back to flat file:', pyErr && pyErr.message ? pyErr.message : pyErr);
      data = await readCoverageFile();
    }
    ctx.type = 'application/json';
    ctx.body = data;
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[coverage:get] error:', err);
  }
});

router.post('/api/coverage', async (ctx) => {
  try {
    const body = ctx.request.body || {};
    const ticker = (body.ticker || '').toString().trim();
    const name = (body.name || '').toString().trim();
    const sector = (body.sector || '').toString().trim();
    const priority = (body.priority || 'tier2').toString().trim();
    const exchange = (body.exchange || 'SSE').toString().trim();

    if (!ticker || !name || !sector) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'ticker, name, sector are required' };
      return;
    }
    if (!COVERAGE_TICKER_RE.test(ticker)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid ticker format' };
      return;
    }
    if (!COVERAGE_PRIORITY_RE.test(priority)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid priority (allowed: tier0|tier1|tier2|tier3)' };
      return;
    }

    const names = await readCoverageFile();
    if (names.some((n) => n.ticker === ticker)) {
      ctx.status = 409;
      ctx.type = 'application/json';
      ctx.body = { error: 'already_exists', ticker };
      return;
    }
    const entry = {
      ticker,
      name,
      exchange,
      sector,
      priority,
      added_date: new Date().toISOString().slice(0, 10),
      topic_slug: `company-${ticker}`,
      alert_count: 0,
    };
    names.push(entry);
    await writeCoverageFile(names);
    ctx.type = 'application/json';
    ctx.body = { ok: true, ticker };
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[coverage:add] error:', err);
  }
});

router.delete('/api/coverage/:ticker', async (ctx) => {
  try {
    const ticker = ctx.params.ticker;
    if (!COVERAGE_TICKER_RE.test(ticker)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid ticker format' };
      return;
    }
    const names = await readCoverageFile();
    const filtered = names.filter((n) => n.ticker !== ticker);
    await writeCoverageFile(filtered);
    ctx.type = 'application/json';
    ctx.body = { ok: true, ticker };
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[coverage:delete] error:', err);
  }
});

// ---------------------------------------------------------------------------
// Dashboard / Brief — calls Python src/brief/generator.py with mock fallback
// ---------------------------------------------------------------------------

const BRIEF_SCRIPT = path.join(PROJECT_ROOT, 'src', 'brief', 'generator.py');
const BRIEF_TIMEOUT_MS = 15000;

function mockDashboardData() {
  const today = new Date().toISOString().slice(0, 10);
  return {
    brief_markdown: `# 晨会简报 · ${today}\n\n(脱机模式 — Python 不可用)\n\n覆盖股票池: 0 只\n24小时摄入: 0 篇\n`,
    date: today,
    generated_at: new Date().toISOString(),
    watchlist: [],
    recent_updates: [],
    contradictions: [],
    verdict_changes: [],
    coverage_count: 0,
    source_count: 0,
    mock: true,
  };
}

async function runBriefPython(dateArg) {
  return new Promise((resolve, reject) => {
    const args = [BRIEF_SCRIPT, '--date', dateArg];
    const env = buildPythonEnv();
    execFile(
      'python',
      args,
      { cwd: PROJECT_ROOT, env, timeout: BRIEF_TIMEOUT_MS, maxBuffer: 5 * 1024 * 1024 },
      (err, stdout, stderr) => {
        if (err) {
          if (stderr) {
            console.error('[brief] stderr:', stderr.toString().slice(0, 1000));
          }
          return reject(err);
        }
        try {
          resolve(JSON.parse(stdout.toString()));
        } catch (e) {
          reject(new Error('Brief script did not return valid JSON'));
        }
      }
    );
  });
}

router.get('/api/dashboard', async (ctx) => {
  try {
    const dateArg = ctx.query.date || 'today';
    try {
      const data = await runBriefPython(dateArg);
      ctx.type = 'application/json';
      ctx.body = data;
    } catch (pyErr) {
      // HONEST: do NOT silently swap in mock data with status 200.
      // Return 500 so the frontend can show an honest empty/error
      // state. mock_available: true tells the frontend that a mock
      // generator exists if it wants to explicitly opt in (e.g. a
      // future test mode). The mockDashboardData() function is
      // retained for tests but is not used in the production path.
      ctx.status = 500;
      ctx.type = 'application/json';
      ctx.body = {
        error: pyErr && pyErr.message ? pyErr.message : 'brief generation failed',
        mock_available: true,
      };
      console.error('[dashboard] python error:', pyErr);
    }
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[dashboard] error:', err);
  }
});

router.get('/api/brief', async (ctx) => {
  try {
    const dateArg = ctx.query.date || 'today';
    try {
      const data = await runBriefPython(dateArg);
      ctx.type = 'application/json';
      ctx.body = {
        brief_markdown: data.brief_markdown,
        date: data.date,
        generated_at: data.generated_at,
      };
    } catch (pyErr) {
      // FIX (DEFECT 1): Mirror the /api/dashboard pattern above.
      // Previously this catch silently swapped in mock data with HTTP 200
      // + mock: true, and the frontend did not check the flag — so the stub
      // brief was rendered as real with a success toast. That is FAKING.
      // Now we return HTTP 500 with the real error and a mock_available
      // flag so the frontend can show an honest empty/error state.
      ctx.status = 500;
      ctx.type = 'application/json';
      ctx.body = {
        error: pyErr && pyErr.message ? pyErr.message : 'brief generation failed',
        mock_available: true,
      };
      console.error('[brief] python error:', pyErr);
    }
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[brief] error:', err);
  }
});

// ---------------------------------------------------------------------------
// Ticker Brief — single-ticker multi-broker brief (consensus + audit + LLM synthesis).
// Calls Python src/brief/ticker_brief.py <ticker> --project-root . --format json
// ---------------------------------------------------------------------------

const TICKER_BRIEF_SCRIPT = path.join(PROJECT_ROOT, 'src', 'brief', 'ticker_brief.py');
const TICKER_BRIEF_TIMEOUT_MS = 60000; // LLM synthesis can be slow

router.get('/api/ticker-brief/:ticker', async (ctx) => {
  try {
    const ticker = ctx.params.ticker;
    if (!COVERAGE_TICKER_RE.test(ticker)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid ticker format' };
      return;
    }
    const output = await new Promise((resolve, reject) => {
      const env = buildPythonEnv();
      execFile(
        'python',
        [TICKER_BRIEF_SCRIPT, ticker, '--project-root', '.', '--format', 'json'],
        { cwd: PROJECT_ROOT, env, timeout: TICKER_BRIEF_TIMEOUT_MS, maxBuffer: 10 * 1024 * 1024 },
        (err, stdout, stderr) => {
          if (stderr) {
            console.error('[ticker-brief] stderr:', stderr.toString().slice(0, 2000));
          }
          if (err) {
            return reject(err);
          }
          try {
            resolve(JSON.parse(stdout.toString()));
          } catch (e) {
            reject(new Error('Ticker brief script did not return valid JSON'));
          }
        }
      );
    });
    ctx.type = 'application/json';
    ctx.body = output;
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Ticker brief generation failed' };
    console.error('[ticker-brief] error:', err);
  }
});

// ---------------------------------------------------------------------------
// Consensus & Metrics — call compute_consensus / compute_metrics directly
// via python -c "from src.consensus.engine import ...".
//
// Both routes cache results in-memory for 5 minutes to avoid re-running the
// Python consensus engine on every request. The cache is keyed by ticker.
// ---------------------------------------------------------------------------

const CONSENSUS_SCRIPT = path.join(PROJECT_ROOT, 'src', 'consensus', 'engine.py');
const CONSENSUS_TIMEOUT_MS = 15000;

// In-memory cache: ticker -> { data, timestamp }
const consensusCache = new Map();
const metricsCache = new Map();
const CACHE_TTL = 5 * 60 * 1000; // 5 minutes

// Helper: return cached entry if fresh, else null.
function getCached(cache, ticker) {
  const entry = cache.get(ticker);
  if (!entry) return null;
  if (Date.now() - entry.timestamp > CACHE_TTL) {
    cache.delete(ticker);
    return null;
  }
  return entry.data;
}

router.get('/api/consensus/:ticker', async (ctx) => {
  try {
    const ticker = ctx.params.ticker;
    if (!COVERAGE_TICKER_RE.test(ticker)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid ticker format' };
      return;
    }

    // Serve from cache if fresh.
    const cached = getCached(consensusCache, ticker);
    if (cached) {
      ctx.type = 'application/json';
      ctx.body = cached;
      return;
    }

    const output = await new Promise((resolve, reject) => {
      const env = buildPythonEnv();
      // Call compute_consensus directly via python -c (documented form).
      // Ticker is validated against COVERAGE_TICKER_RE above, so
      // JSON.stringify is safe against injection.
      const pyCode = 'from src.consensus.engine import compute_consensus; import json; print(json.dumps(compute_consensus(".", ' + JSON.stringify(ticker) + '), ensure_ascii=False, indent=2))';
      execFile(
        'python',
        ['-c', pyCode],
        { cwd: PROJECT_ROOT, env, timeout: CONSENSUS_TIMEOUT_MS, maxBuffer: 5 * 1024 * 1024 },
        (err, stdout, stderr) => {
          if (err) {
            if (stderr) {
              console.error('[consensus] stderr:', stderr.toString().slice(0, 1000));
            }
            return reject(err);
          }
          try {
            resolve(JSON.parse(stdout.toString()));
          } catch (e) {
            reject(new Error('Consensus script did not return valid JSON'));
          }
        }
      );
    });

    // Store in cache.
    consensusCache.set(ticker, { data: output, timestamp: Date.now() });
    ctx.type = 'application/json';
    ctx.body = output;
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Consensus computation failed' };
    console.error('[consensus] error:', err);
  }
});

// ---------------------------------------------------------------------------
// Metrics — calls compute_metrics directly via python -c.
// Returns per-broker financial metrics (revenue/profit/EPS/PE/ROE).
// Cached for 5 minutes alongside consensus.
// ---------------------------------------------------------------------------

router.get('/api/metrics/:ticker', async (ctx) => {
  try {
    const ticker = ctx.params.ticker;
    if (!COVERAGE_TICKER_RE.test(ticker)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid ticker format' };
      return;
    }

    // Serve from cache if fresh.
    const cached = getCached(metricsCache, ticker);
    if (cached) {
      ctx.type = 'application/json';
      ctx.body = cached;
      return;
    }

    const output = await new Promise((resolve, reject) => {
      const env = buildPythonEnv();
      // Call compute_metrics directly via python -c.
      const pyCode = 'from src.consensus.engine import compute_metrics; import json; print(json.dumps(compute_metrics(".", ' + JSON.stringify(ticker) + '), ensure_ascii=False, indent=2))';
      execFile(
        'python',
        ['-c', pyCode],
        { cwd: PROJECT_ROOT, env, timeout: CONSENSUS_TIMEOUT_MS, maxBuffer: 5 * 1024 * 1024 },
        (err, stdout, stderr) => {
          if (err) {
            if (stderr) {
              console.error('[metrics] stderr:', stderr.toString().slice(0, 1000));
            }
            return reject(err);
          }
          try {
            resolve(JSON.parse(stdout.toString()));
          } catch (e) {
            reject(new Error('Metrics script did not return valid JSON'));
          }
        }
      );
    });

    // Store in cache.
    metricsCache.set(ticker, { data: output, timestamp: Date.now() });
    ctx.type = 'application/json';
    ctx.body = output;
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Metrics computation failed' };
    console.error('[metrics] error:', err);
  }
});

// ---------------------------------------------------------------------------
// Excel/CSV Export — uses web/excel_export.js (no external deps)
// ---------------------------------------------------------------------------

const { generateEntitiesCsv, generateWatchlistCsv } = require('./excel_export');

function csvResponse(ctx, csv, filename) {
  // Prepend UTF-8 BOM so Excel interprets CJK characters correctly.
  const bom = '\uFEFF';
  const body = bom + csv + '\n';
  ctx.status = 200;
  ctx.set('Content-Type', 'text/csv; charset=utf-8');
  ctx.set('Content-Disposition', `attachment; filename="${filename}"`);
  ctx.set('X-Content-Type-Options', 'nosniff');
  ctx.body = body;
}

async function gatherEntitiesForTopic(topicSlug) {
  // Reuse the get_wiki.py pipeline to obtain articles, then flatten them.
  return new Promise((resolve) => {
    execFile(
      'python',
      [GET_WIKI_SCRIPT, topicSlug],
      { cwd: PROJECT_ROOT, env: buildPythonEnv(), timeout: WIKI_SCRIPT_TIMEOUT_MS, maxBuffer: 5 * 1024 * 1024 },
      (err, stdout, stderr) => {
        if (err) {
          if (stderr) {
            console.error('[export] stderr:', stderr.toString().slice(0, 1000));
          }
          return resolve([]);
        }
        try {
          const data = JSON.parse(stdout.toString());
          const articles = Array.isArray(data.articles) ? data.articles : [];
          resolve(
            articles.map((a) => ({
              title: a.title || '',
              category: a.category || '',
              tags: Array.isArray(a.tags) ? a.tags : [],
              summary: a.summary || '',
              confidence: a.confidence || '',
              sources: Array.isArray(a.sources) ? a.sources : [],
              updated: a.updated || '',
              slug: a.slug || '',
            }))
          );
        } catch (e) {
          resolve([]);
        }
      }
    );
  });
}

router.get('/api/export/entities', async (ctx) => {
  try {
    const topicSlug = (ctx.query.topic_slug || '').toString().trim();
    if (!topicSlug) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'topic_slug query parameter is required' };
      return;
    }
    if (!SLUG_RE.test(topicSlug)) {
      ctx.status = 400;
      ctx.type = 'application/json';
      ctx.body = { error: 'Invalid topic_slug' };
      return;
    }
    const articles = await gatherEntitiesForTopic(topicSlug);
    const csv = generateEntitiesCsv(articles);
    const today = new Date().toISOString().slice(0, 10);
    csvResponse(ctx, csv, `icm-marcus-entities-${today}.csv`);
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Export failed' };
    console.error('[export:entities] error:', err);
  }
});

router.get('/api/export/watchlist', async (ctx) => {
  try {
    const watchlist = await readCoverageFile();
    const csv = generateWatchlistCsv(watchlist);
    const today = new Date().toISOString().slice(0, 10);
    csvResponse(ctx, csv, `icm-marcus-watchlist-${today}.csv`);
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Export failed' };
    console.error('[export:watchlist] error:', err);
  }
});

// ---------------------------------------------------------------------------
// Compliance / Egress Gate
// ---------------------------------------------------------------------------

router.get('/api/compliance/egress-policy', async (ctx) => {
  try {
    // Source of truth is src/pipeline/egress_gate.py, but for low-latency
    // policy reads we return a Node-side mirror of the static policy.
    // Values are kept in sync with the Python module.
    const blockedHosts = [
      'api.openai.com',
      'api.anthropic.com',
      'generativelanguage.googleapis.com',
      'api.cohere.ai',
    ];
    const allowedModels = ['glm-4-flash', 'glm-4', 'qwen-max', 'deepseek-chat'];
    const mode = process.env.EGRESS_MODE || 'enforce';
    ctx.type = 'application/json';
    ctx.body = {
      allowed_models: allowedModels,
      blocked_hosts: blockedHosts,
      mode,
    };
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[egress-policy] error:', err);
  }
});

// Compliance Audit Log — reads logs/compliance_audit.jsonl written by
// src/pipeline/compliance_gate.py ComplianceGate. (A3 T1, ICE 100/125)
// Supports optional ?verdict=intercept&source=upload query filters.
router.get('/api/audit/log', async (ctx) => {
  try {
    const path = require('path');
    const auditLogPath = path.resolve('logs/compliance_audit.jsonl');
    const verdict = ctx.query.verdict;
    const source = ctx.query.source;

    if (!fs.existsSync(auditLogPath)) {
      ctx.type = 'application/json';
      ctx.body = { entries: [], total: 0, intercepts: 0 };
      return;
    }

    const content = fs.readFileSync(auditLogPath, 'utf-8');
    const lines = content.trim().split('\n').filter(Boolean);
    const entries = [];
    for (const line of lines) {
      try {
        const row = JSON.parse(line);
        if (verdict && row.verdict !== verdict) continue;
        if (source && row.source !== source) continue;
        entries.push(row);
      } catch (e) {
        // skip malformed lines
      }
    }

    ctx.type = 'application/json';
    ctx.body = {
      entries,
      total: entries.length,
      intercepts: entries.filter(e => e.verdict === 'intercept').length,
    };
  } catch (err) {
    ctx.status = 500;
    ctx.type = 'application/json';
    ctx.body = { error: 'Internal Server Error' };
    console.error('[audit-log] error:', err);
  }
});

// ---------------------------------------------------------------------------
// Register router BEFORE koa-static so API + HTML alias routes take priority;
// unmatched requests fall through to koa-static for direct file serving
// (landing.html, demo.html, styles.css, viewer.js, wiki.js, etc.).
// ---------------------------------------------------------------------------
app.use(router.routes()).use(router.allowedMethods());
app.use(serve(PUBLIC_DIR));

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------
storage
  .ensureDirs()
  .then(() => {
    app.listen(PORT, () => {
      const hasKey = !!(process.env.LLM_API_KEY && process.env.LLM_API_KEY.trim());
      console.log(`[icm-marcus] server listening on http://localhost:${PORT}`);
      console.log(`[icm-marcus] project root: ${PROJECT_ROOT}`);
      console.log(`[icm-marcus] public dir:   ${PUBLIC_DIR}`);
      console.log(`[icm-marcus] LLM mode:     ${hasKey ? 'live' : 'mock'}`);
    });
  })
  .catch((err) => {
    console.error('[icm-marcus] failed to init storage dirs:', err);
    process.exit(1);
  });

module.exports = app;
