'use strict';
// Temporary edit script — applies ticker route additions to server.js.
const fs = require('fs');
const path = require('path');

const target = path.join(__dirname, 'server.js');
let src = fs.readFileSync(target, 'utf8');

// ============================================================================
// EDIT 1: Insert /ticker/:ticker and /ticker.html routes before the Coverage
// section. We anchor on the Coverage section comment block.
// ============================================================================
const coverageAnchor = '// ---------------------------------------------------------------------------\n// Coverage list / Watchlist';
const idx = src.indexOf(coverageAnchor);
if (idx === -1) {
  console.error('FAIL: Coverage section anchor not found');
  process.exit(1);
}

const tickerRoutes = [
  '// ---------------------------------------------------------------------------',
  '// Ticker page — serves web/public/ticker.html.',
  '// The client-side JS reads the ticker either from the URL path',
  '// (/ticker/600353) or from the ?ticker= query param (/ticker.html?ticker=600353).',
  '// ---------------------------------------------------------------------------',
  '',
  "router.get('/ticker/:ticker', async (ctx) => {",
  "  const filepath = path.join(PUBLIC_DIR, 'ticker.html');",
  '  try {',
  '    await fs.promises.access(filepath, fs.constants.R_OK);',
  "    ctx.type = 'html';",
  '    ctx.body = fs.createReadStream(filepath);',
  '  } catch (err) {',
  '    ctx.status = 404;',
  "    ctx.type = 'application/json';",
  '    ctx.body = {',
  "      error: 'Ticker page (ticker.html) not found. Ensure web/public/ticker.html exists.',",
  '    };',
  '  }',
  '});',
  '',
  "router.get('/ticker.html', async (ctx) => {",
  "  const filepath = path.join(PUBLIC_DIR, 'ticker.html');",
  '  try {',
  '    await fs.promises.access(filepath, fs.constants.R_OK);',
  "    ctx.type = 'html';",
  '    ctx.body = fs.createReadStream(filepath);',
  '  } catch (err) {',
  '    ctx.status = 404;',
  "    ctx.type = 'application/json';",
    '    ctx.body = {',
  "      error: 'Ticker page (ticker.html) not found. Ensure web/public/ticker.html exists.',",
  '    };',
  '  }',
  '});',
  '',
  ''
].join('\n');

src = src.slice(0, idx) + tickerRoutes + src.slice(idx);
console.log('EDIT 1 applied: /ticker/:ticker and /ticker.html routes inserted');

// ============================================================================
// EDIT 2: Add caching to /api/consensus and add /api/metrics route.
// Replace the entire consensus section (from the section comment through the
// closing of the consensus route) with a cached version + metrics route.
// ============================================================================

// The consensus section starts with this comment and ends with the closing
// of the router.get('/api/consensus/:ticker', ...) handler.
const consensusSectionStart = '// ---------------------------------------------------------------------------\n// Consensus — calls Python src/consensus/engine.py --ticker TICKER\n// ---------------------------------------------------------------------------\n';
const startIdx = src.indexOf(consensusSectionStart);
if (startIdx === -1) {
  console.error('FAIL: Consensus section start not found');
  process.exit(1);
}

// Find the end of the /api/consensus route handler. It ends with:
//   console.error('[consensus] error:', err);
// });
//
// followed by a blank line and the Excel/CSV Export section comment.
const excelSectionStart = '// ---------------------------------------------------------------------------\n// Excel/CSV Export';
const endIdx = src.indexOf(excelSectionStart, startIdx);
if (endIdx === -1) {
  console.error('FAIL: Excel/CSV Export section not found');
  process.exit(1);
}

const newConsensusAndMetricsBlock = [
  '// ---------------------------------------------------------------------------',
  '// Consensus & Metrics — calls Python src/consensus/engine.py',
  '//',
  '// Both routes cache results in-memory for 5 minutes to avoid re-running the',
  '// Python consensus engine on every request. The cache is keyed by ticker.',
  '// ---------------------------------------------------------------------------',
  '',
  'const CONSENSUS_SCRIPT = path.join(PROJECT_ROOT, \'src\', \'consensus\', \'engine.py\');',
  'const CONSENSUS_TIMEOUT_MS = 15000;',
  '',
  '// In-memory cache: ticker -> { data, timestamp }',
  'const consensusCache = new Map();',
  'const metricsCache = new Map();',
  'const CACHE_TTL = 5 * 60 * 1000; // 5 minutes',
  '',
  '// Helper: return cached entry if fresh, else null.',
  'function getCached(cache, ticker) {',
  '  const entry = cache.get(ticker);',
  '  if (!entry) return null;',
  '  if (Date.now() - entry.timestamp > CACHE_TTL) {',
  '    cache.delete(ticker);',
  '    return null;',
  '  }',
  '  return entry.data;',
  '}',
  '',
  'router.get(\'/api/consensus/:ticker\', async (ctx) => {',
  '  try {',
  '    const ticker = ctx.params.ticker;',
  '    if (!COVERAGE_TICKER_RE.test(ticker)) {',
  '      ctx.status = 400;',
  '      ctx.type = \'application/json\';',
  '      ctx.body = { error: \'Invalid ticker format\' };',
  '      return;',
  '    }',
  '',
  '    // Serve from cache if fresh.',
  '    const cached = getCached(consensusCache, ticker);',
  '    if (cached) {',
  '      ctx.type = \'application/json\';',
  '      ctx.body = cached;',
  '      return;',
  '    }',
  '',
  '    const output = await new Promise((resolve, reject) => {',
  '      const env = buildPythonEnv();',
  '      execFile(',
  '        \'python\',',
  '        [CONSENSUS_SCRIPT, \'--ticker\', ticker],',
  '        { cwd: PROJECT_ROOT, env, timeout: CONSENSUS_TIMEOUT_MS, maxBuffer: 5 * 1024 * 1024 },',
  '        (err, stdout, stderr) => {',
  '          if (err) {',
  '            if (stderr) {',
  '              console.error(\'[consensus] stderr:\', stderr.toString().slice(0, 1000));',
  '            }',
  '            return reject(err);',
  '          }',
  '          try {',
  '            resolve(JSON.parse(stdout.toString()));',
  '          } catch (e) {',
  '            reject(new Error(\'Consensus script did not return valid JSON\'));',
  '          }',
  '        }',
  '      );',
  '    });',
  '',
  '    // Store in cache.',
  '    consensusCache.set(ticker, { data: output, timestamp: Date.now() });',
  '    ctx.type = \'application/json\';',
  '    ctx.body = output;',
  '  } catch (err) {',
  '    ctx.status = 500;',
  '    ctx.type = \'application/json\';',
  '    ctx.body = { error: \'Consensus computation failed\' };',
  '    console.error(\'[consensus] error:\', err);',
  '  }',
  '});',
  '',
  '// ---------------------------------------------------------------------------',
  '// Metrics — calls Python src/consensus/engine.py --ticker TICKER --metrics-only',
  '// Returns per-broker financial metrics (revenue/profit/EPS/PE/ROE).',
  '// Cached for 5 minutes alongside consensus.',
  '// ---------------------------------------------------------------------------',
  '',
  'router.get(\'/api/metrics/:ticker\', async (ctx) => {',
  '  try {',
  '    const ticker = ctx.params.ticker;',
  '    if (!COVERAGE_TICKER_RE.test(ticker)) {',
  '      ctx.status = 400;',
  '      ctx.type = \'application/json\';',
  '      ctx.body = { error: \'Invalid ticker format\' };',
  '      return;',
  '    }',
  '',
  '    // Serve from cache if fresh.',
  '    const cached = getCached(metricsCache, ticker);',
  '    if (cached) {',
  '      ctx.type = \'application/json\';',
  '      ctx.body = cached;',
  '      return;',
  '    }',
  '',
  '    const output = await new Promise((resolve, reject) => {',
  '      const env = buildPythonEnv();',
  '      execFile(',
  '        \'python\',',
  '        [CONSENSUS_SCRIPT, \'--ticker\', ticker, \'--metrics-only\'],',
  '        { cwd: PROJECT_ROOT, env, timeout: CONSENSUS_TIMEOUT_MS, maxBuffer: 5 * 1024 * 1024 },',
  '        (err, stdout, stderr) => {',
  '          if (err) {',
  '            if (stderr) {',
  '              console.error(\'[metrics] stderr:\', stderr.toString().slice(0, 1000));',
  '            }',
  '            return reject(err);',
  '          }',
  '          try {',
  '            resolve(JSON.parse(stdout.toString()));',
  '          } catch (e) {',
  '            reject(new Error(\'Metrics script did not return valid JSON\'));',
  '          }',
  '        }',
  '      );',
  '    });',
  '',
  '    // Store in cache.',
  '    metricsCache.set(ticker, { data: output, timestamp: Date.now() });',
  '    ctx.type = \'application/json\';',
  '    ctx.body = output;',
  '  } catch (err) {',
  '    ctx.status = 500;',
  '    ctx.type = \'application/json\';',
  '    ctx.body = { error: \'Metrics computation failed\' };',
  '    console.error(\'[metrics] error:\', err);',
  '  }',
  '});',
  '',
  ''
].join('\n');

src = src.slice(0, startIdx) + newConsensusAndMetricsBlock + src.slice(endIdx);
console.log('EDIT 2 applied: /api/consensus cached + /api/metrics route added');

// ============================================================================
// Write the modified content back.
// ============================================================================
fs.writeFileSync(target, src, 'utf8');
console.log('server.js updated successfully. New size:', src.length, 'bytes');
