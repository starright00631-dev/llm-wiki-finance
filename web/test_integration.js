#!/usr/bin/env node
/**
 * test_integration.js — Integration tests for ICM-Marcus pretotype.
 *
 * Tests (9 total):
 * 1. Health check           — GET /api/health returns 200 {status:'ok'}
 * 2. Landing page served    — GET /landing.html returns 200, mentions ICM Marcus
 * 3. Upload form served     — GET /upload returns 200, contains form/pdf markers
 * 4. Viewer page served     — GET /viewer.html returns 200, non-empty
 * 5. Demo results API       — GET /api/demo-results returns 200 array
 * 6. Result API structure   — GET /api/result/:id has markdown + audit_report
 * 7. Rate limiter module    — exports canUpload/remaining, canUpload allows first
 * 8. Full upload flow       — POST /api/upload with PDF (skips if no test PDF)
 * 9. No fabricated data     — E2E anti-faking: dashboard, ticker-brief, landing
 *
 * Run: node test_integration.js
 *
 * Prerequisites:
 * - npm install must have been run (for koa and runtime deps)
 * - Python pipeline + pdftotext required only for test 8 (auto-skipped otherwise)
 * - Server must NOT be running — the test starts its own instance on port 3999
 *
 * Zero test-framework dependency: uses only Node.js built-ins
 * (assert, http, child_process, fs, path). Multipart form bodies are
 * constructed manually with Buffer — no 'form-data' package needed.
 */

'use strict';

const assert = require('assert');
const http = require('http');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');

const TEST_PORT = 3999;
const baseUrl = `http://localhost:${TEST_PORT}`;

let serverProcess = null;
let settled = false; // guards the premature-exit reject
const testResults = { passed: 0, failed: 0, tests: [] };

// ── Entry point ─────────────────────────────────────────────────────────────

async function runTests() {
    console.log('ICM-Marcus integration tests');
    console.log('='.repeat(48));

    console.log('\nStarting server on port %d ...', TEST_PORT);
    await startServer();
    console.log('Server is up.\n');

    try {
        await test('Health check returns ok', async () => {
            const res = await httpGet(`${baseUrl}/api/health`);
            assert.strictEqual(res.status, 200, `expected 200, got ${res.status}`);
            const body = JSON.parse(res.body);
            assert.strictEqual(body.status, 'ok', `expected status='ok', got '${body.status}'`);
        });

        await test('Landing page is served', async () => {
            const res = await httpGet(`${baseUrl}/landing.html`);
            assert.strictEqual(res.status, 200);
            assert.ok(
                res.body.includes('ICM Marcus') || res.body.includes('ICM-Marcus'),
                'landing page should mention ICM Marcus'
            );
        });

        await test('Upload form is served', async () => {
            const res = await httpGet(`${baseUrl}/upload`);
            assert.strictEqual(res.status, 200);
            assert.ok(
                res.body.includes('upload-form') ||
                res.body.includes('type="file"') ||
                res.body.toLowerCase().includes('pdf'),
                'upload page should contain a file upload form'
            );
        });

        await test('Viewer page is served', async () => {
            const res = await httpGet(`${baseUrl}/viewer.html`);
            assert.strictEqual(res.status, 200);
            assert.ok(res.body.length > 0, 'viewer page should not be empty');
        });

        await test('Demo results API returns an array', async () => {
            const res = await httpGet(`${baseUrl}/api/demo-results`);
            assert.strictEqual(res.status, 200);
            const body = JSON.parse(res.body);
            assert.ok(Array.isArray(body), `expected array, got ${typeof body}`);
        });

        await test('Result API returns valid structure (if demo exists)', async () => {
            const demosRes = await httpGet(`${baseUrl}/api/demo-results`);
            const demos = JSON.parse(demosRes.body);
            if (!Array.isArray(demos) || demos.length === 0) {
                console.log('  (skipped — no demo results; run seed_demo.js first)');
                return;
            }
            const demoId = demos[0].id;
            assert.ok(demoId, 'demo entry must have an id');
            const res = await httpGet(`${baseUrl}/api/result/${encodeURIComponent(demoId)}`);
            assert.strictEqual(res.status, 200);
            const result = JSON.parse(res.body);
            assert.ok(result.markdown !== undefined, 'result must have markdown');
            assert.ok(result.audit_report !== undefined, 'result must have audit_report');
            const ar = result.audit_report;
            assert.ok(ar.total_gates !== undefined, 'audit_report.total_gates required');
            assert.ok(ar.passed !== undefined, 'audit_report.passed required');
            assert.ok(ar.failed !== undefined, 'audit_report.failed required');
            assert.ok(Array.isArray(ar.defects), 'audit_report.defects must be an array');
        });

        await test('Rate limiter module exports expected API', async () => {
            const limiter = require('./rate_limiter');
            assert.ok(typeof limiter.canUpload === 'function', 'canUpload must be a function');
            assert.ok(typeof limiter.remaining === 'function', 'remaining must be a function');
            // First upload from a fresh IP must be allowed.
            assert.ok(limiter.canUpload('integration-test-ip'), 'first upload should be allowed');
            assert.ok(limiter.remaining('integration-test-ip') >= 0, 'remaining should be >= 0');
        });

        await test('Full upload flow (skips if no test PDF)', async () => {
            const testPdf = findTestPdf();
            if (!testPdf) {
                console.log('  (skipped — no test PDF in web/test-fixtures/ or web/uploads/)');
                return;
            }
            const question = '目标价是多少？';
            const res = await httpPostMultipart(
                `${baseUrl}/api/upload`,
                { question },
                testPdf.buffer,
                testPdf.filename,
                120000 // 2-min timeout — pipeline runs 30-90s
            );
            // Accept 200 (JSON) or 302 (redirect to viewer).
            assert.ok(
                res.status === 200 || res.status === 302,
                `expected 200 or 302, got ${res.status}`
            );

            let resultId = null;
            if (res.status === 302) {
                const loc = res.headers.location || '';
                const m = loc.match(/[?&]id=([^&]+)/);
                resultId = m ? decodeURIComponent(m[1]) : null;
            } else {
                try {
                    const body = JSON.parse(res.body);
                    resultId = body.id || body.result_id || null;
                } catch (e) {
                    assert.fail(`upload returned 200 but body is not JSON: ${res.body.slice(0, 200)}`);
                }
            }

            if (resultId) {
                const rr = await httpGet(`${baseUrl}/api/result/${encodeURIComponent(resultId)}`);
                assert.strictEqual(rr.status, 200);
                const result = JSON.parse(rr.body);
                assert.ok(result.markdown !== undefined, 'uploaded result must have markdown');
                assert.ok(result.audit_report !== undefined, 'uploaded result must have audit_report');
            }
        });

        // ───────────────────────────────────────────────────────────────────
        // E2E Test: No fabricated data in production responses
        // ───────────────────────────────────────────────────────────────────
        // This is the runtime complement to tests/test-no-fabricated-data.sh
        // (static lint). It asserts that live API responses and served HTML
        // do not contain the faking patterns identified in the v5.2 incident:
        //   - MOCK_DASHBOARD first-paint in landing.html (G1)
        //   - silent mock swap in /api/dashboard with status 200 (G3)
        //   - fabricated "东北证券 31.0" target price in ticker-brief (G2/G4)
        //   - renderAll(MOCK_DASHBOARD, ...) call on first paint (G1)
        await test('No fabricated data in production responses', async () => {
            // --- G3: /api/dashboard must NOT silently swap mock data with 200 ---
            // When Python is unavailable, /api/dashboard returns 500 with
            // { error, mock_available: true }. When Python is available, it
            // returns 200 with real data (never mock: true).
            const dashRes = await httpGet(`${baseUrl}/api/dashboard`);
            if (dashRes.status === 500) {
                let errBody = {};
                try { errBody = JSON.parse(dashRes.body); } catch (e) { /* non-JSON */ }
                assert.ok(
                    errBody.mock_available === true || errBody.error,
                    'dashboard 500 should include mock_available or error field'
                );
                console.log('  (dashboard returned 500 — honest error state)');
            } else if (dashRes.status === 200) {
                let dash = {};
                try { dash = JSON.parse(dashRes.body); } catch (e) { /* non-JSON */ }
                // If Python is available, dashboard returns real data.
                // It must NOT be mock data.
                assert.ok(
                    !dash.mock,
                    'dashboard should not return mock data with status 200'
                );
                console.log(`  (dashboard returned real data, coverage_count=${dash.coverage_count})`);
            }

            // --- G2/G4: /api/ticker-brief/600353 must not contain fabricated prices ---
            // The old hardcoded value was "东北证券 31.0" — a target price that
            // the 东北证券 report does not actually contain (it defines only a
            // rating tier, not a target price). This endpoint may not exist yet
            // (added by parallel builder); skip if 404.
            const briefRes = await httpGet(`${baseUrl}/api/ticker-brief/600353`);
            if (briefRes.status === 404) {
                console.log('  (skipped — /api/ticker-brief/600353 not implemented)');
            } else if (briefRes.status === 200) {
                let brief = {};
                try { brief = JSON.parse(briefRes.body); } catch (e) { /* non-JSON */ }
                const briefStr = JSON.stringify(brief);
                // The fabricated pattern was "东北证券" + "31.0" appearing together.
                assert.ok(
                    !(briefStr.includes('31.0') && briefStr.includes('东北证券')),
                    'ticker-brief must not contain fabricated "东北证券 31.0" target price'
                );
                // If consensus is present, verify report_count matches actual papers.
                const cons = brief.consent || brief.consensus;
                if (cons && typeof cons.report_count === 'number') {
                    // 600353 has 3 broker reports in the demo data.
                    // Warn (not fail) if mismatch — paper count may change.
                    if (cons.report_count !== 3) {
                        console.log(`  WARN: ticker-brief report_count=${cons.report_count} (expected 3 for 600353)`);
                    }
                }
                console.log('  (ticker-brief returned real consensus data)');
            }

            // --- G1: landing.html must NOT contain MOCK_DASHBOARD variable ---
            const landingRes = await httpGet(`${baseUrl}/landing.html`);
            assert.strictEqual(landingRes.status, 200);
            assert.ok(
                !landingRes.body.includes('MOCK_DASHBOARD'),
                'landing.html must not contain MOCK_DASHBOARD variable'
            );

            // --- G1: landing.html must NOT call renderAll(MOCK_DASHBOARD, ...) ---
            assert.ok(
                !landingRes.body.includes('renderAll(MOCK_DASHBOARD'),
                'landing.html must not call renderAll(MOCK_DASHBOARD, ...) on first paint'
            );

            // --- G1: landing.html must NOT call renderLoading(MOCK_DASHBOARD) ---
            assert.ok(
                !landingRes.body.includes('renderLoading(MOCK_DASHBOARD'),
                'landing.html must not call renderLoading(MOCK_DASHBOARD, ...) on first paint'
            );
        });
    } finally {
        await stopServer();
    }

    // Summary
    console.log('\n' + '='.repeat(48));
    console.log(`Passed: ${testResults.passed}`);
    console.log(`Failed: ${testResults.failed}`);
    console.log('='.repeat(48));

    if (testResults.failed > 0) {
        process.exit(1);
    }
}

// ── Server lifecycle ────────────────────────────────────────────────────────

function startServer() {
    return new Promise((resolve, reject) => {
        const env = { ...process.env, PORT: String(TEST_PORT), NODE_ENV: 'test' };
        serverProcess = spawn('node', ['server.js'], {
            cwd: __dirname,
            env,
            stdio: ['ignore', 'pipe', 'pipe'],
        });

        let stderrBuf = '';
        serverProcess.stderr.on('data', (d) => { stderrBuf += d.toString(); });
        serverProcess.stdout.on('data', () => {}); // drain

        serverProcess.on('error', (err) => {
            if (!settled) {
                settled = true;
                reject(new Error(`Failed to spawn server: ${err.message}`));
            }
        });

        serverProcess.on('exit', (code) => {
            if (!settled && code !== null) {
                settled = true;
                reject(new Error(
                    `Server exited before health check (code=${code}). ` +
                    `Stderr tail:\n${stderrBuf.slice(-2000)}`
                ));
            }
        });

        // Poll the health endpoint — more robust than watching log text.
        const deadline = Date.now() + 15000;
        (async function poll() {
            while (Date.now() < deadline) {
                try {
                    await httpGet(`${baseUrl}/api/health`, 2000);
                    settled = true;
                    resolve();
                    return;
                } catch (e) {
                    await sleep(300);
                }
            }
            if (!settled) {
                settled = true;
                reject(new Error(
                    `Server did not respond to /api/health within 15s. ` +
                    `Stderr tail:\n${stderrBuf.slice(-2000)}`
                ));
            }
        })();
    });
}

function stopServer() {
    if (!serverProcess) return Promise.resolve();
    const proc = serverProcess;
    serverProcess = null;
    return new Promise((resolve) => {
        let done = false;
        const finish = () => { if (!done) { done = true; resolve(); } };
        proc.on('exit', finish);
        // SIGTERM works on Unix; on Windows Node kills the process regardless.
        try { proc.kill('SIGTERM'); } catch (e) { /* already dead */ }
        // Hard fallback after 3s (unref so it never blocks process exit).
        const t1 = setTimeout(() => {
            try { proc.kill('SIGKILL'); } catch (e) { /* already dead */ }
            finish();
        }, 3000);
        t1.unref();
        // Final safety net.
        const t2 = setTimeout(finish, 5000);
        t2.unref();
    });
}

// ── HTTP helpers ────────────────────────────────────────────────────────────

function httpGet(url, timeoutMs) {
    timeoutMs = timeoutMs || 10000;
    return new Promise((resolve, reject) => {
        const req = http.get(url, (res) => {
            let body = '';
            res.on('data', (chunk) => { body += chunk; });
            res.on('end', () => resolve({
                status: res.statusCode,
                body,
                headers: res.headers,
            }));
        });
        req.on('error', reject);
        req.setTimeout(timeoutMs, () => {
            req.destroy(new Error(`GET ${url} timed out after ${timeoutMs}ms`));
        });
    });
}

function httpPostMultipart(url, fields, fileBuffer, fileName, timeoutMs) {
    timeoutMs = timeoutMs || 120000;
    return new Promise((resolve, reject) => {
        const boundary = '----ICMMarcusTest' + Math.random().toString(16).slice(2);
        const chunks = [];

        for (const [name, value] of Object.entries(fields)) {
            chunks.push(Buffer.from(
                `--${boundary}\r\n` +
                `Content-Disposition: form-data; name="${name}"\r\n\r\n` +
                `${value}\r\n`,
                'utf8'
            ));
        }

        if (fileBuffer) {
            chunks.push(Buffer.from(
                `--${boundary}\r\n` +
                `Content-Disposition: form-data; name="pdf"; filename="${fileName}"\r\n` +
                `Content-Type: application/pdf\r\n\r\n`,
                'utf8'
            ));
            chunks.push(fileBuffer);
            chunks.push(Buffer.from('\r\n', 'utf8'));
        }

        chunks.push(Buffer.from(`--${boundary}--\r\n`, 'utf8'));
        const body = Buffer.concat(chunks);

        const parsed = new URL(url);
        const options = {
            hostname: parsed.hostname,
            port: parsed.port,
            path: parsed.pathname + parsed.search,
            method: 'POST',
            headers: {
                'Content-Type': `multipart/form-data; boundary=${boundary}`,
                'Content-Length': body.length,
            },
        };

        const req = http.request(options, (res) => {
            let respBody = '';
            res.on('data', (chunk) => { respBody += chunk; });
            res.on('end', () => resolve({
                status: res.statusCode,
                body: respBody,
                headers: res.headers,
            }));
        });

        req.on('error', reject);
        req.setTimeout(timeoutMs, () => {
            req.destroy(new Error(`POST ${url} timed out after ${timeoutMs}ms`));
        });
        req.write(body);
        req.end();
    });
}

// ── Test PDF discovery ──────────────────────────────────────────────────────

function findTestPdf() {
    const dirs = [
        path.join(__dirname, 'test-fixtures'),
        path.join(__dirname, 'uploads'),
    ];
    for (const dir of dirs) {
        if (!fs.existsSync(dir)) continue;
        let entries;
        try { entries = fs.readdirSync(dir); } catch (e) { continue; }
        for (const name of entries) {
            if (!name.toLowerCase().endsWith('.pdf')) continue;
            const full = path.join(dir, name);
            try {
                const buf = fs.readFileSync(full);
                if (buf.length > 4 && buf.slice(0, 4).toString('ascii') === '%PDF') {
                    return { buffer: buf, filename: name };
                }
            } catch (e) { /* skip unreadable */ }
        }
    }
    return null;
}

// ── Utilities ───────────────────────────────────────────────────────────────

function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
}

async function test(name, fn) {
    try {
        await fn();
        testResults.passed++;
        testResults.tests.push({ name, status: 'PASS' });
        console.log(`  \u2713 ${name}`);
    } catch (err) {
        testResults.failed++;
        testResults.tests.push({ name, status: 'FAIL', error: err.message });
        console.log(`  \u2717 ${name}`);
        console.log(`      ${err.message}`);
    }
}

// ── Run ─────────────────────────────────────────────────────────────────────

runTests().catch((err) => {
    console.error('\nTest runner crashed:', err);
    stopServer().then(() => process.exit(1));
});
