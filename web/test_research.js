'use strict';
// Run a complete, isolated copy. Never read or overwrite the analyst's topics or .env.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const { once } = require('node:events');

function pdf(title) {
  const stream = `BT /F1 12 Tf 48 720 Td (Research ${title}) Tj ET`;
  const objs = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`,
  ];
  let raw = '%PDF-1.4\n',
    xref = 'xref\n0 6\n0000000000 65535 f \n';
  objs.forEach((body, i) => {
    xref += String(raw.length).padStart(10, '0') + ' 00000 n \n';
    raw += `${i + 1} 0 obj\n${body}\nendobj\n`;
  });
  return new Blob([raw, xref, `trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${raw.length}\n%%EOF\n`], {
    type: 'application/pdf',
  });
}

test('research lifecycle with no key or pre-existing files', async (t) => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'marcus-'));
  const web = path.join(root, 'web');
  await fs.cp(path.resolve(__dirname, '../src'), path.join(root, 'src'), { recursive: true });
  await fs.cp(__dirname, web, {
    recursive: true,
    filter: (p) =>
      !['node_modules', '.env', 'uploads', 'results', 'logs', '__pycache__'].includes(path.basename(p)),
  });
  const port = 14000 + (process.pid % 20000);
  const server = spawn(process.execPath, ['server.js'], {
    cwd: web,
    env: {
      ...process.env,
      PORT: port,
      HOST: '127.0.0.1',
      LLM_API_KEY: '',
      NODE_PATH: path.join(__dirname, 'node_modules'),
    },
  });
  server.stderr.pipe(process.stderr);
  t.after(async () => {
    if (server.exitCode === null) {
      server.kill();
      await once(server, 'exit');
    }
    await fs.rm(root, { recursive: true, force: true });
  });
  await once(server.stdout, 'data', { signal: AbortSignal.timeout(10000) });
  async function req(url, body, status = 200) {
    const opts =
      body instanceof FormData
        ? { method: 'POST', body }
        : body
          ? {
              method: 'POST',
              headers: { 'content-type': 'application/json' },
              body: JSON.stringify(body),
            }
          : {};
    const res = await fetch(`http://127.0.0.1:${port}/api/${url}`, opts);
    const result = await res.json();
    assert.equal(res.status, status, JSON.stringify(result).slice(0, 250));
    return result;
  }
  assert.deepEqual((await req('status')).topics, []);
  const interim = await req('panel?asof=2026-09-30');
  assert.equal(interim.period, '2026Q2');
  assert.equal(interim.rows.length, 13);
  assert.ok(interim.rows.every((r) => r.filed <= '2026-09-30'));
  const later = await req('panel?asof=2026-11-01&period=2026Q3&mode=single');
  assert.equal(later.rows.find((r) => r.code === '000333').ag, -15.7);
  await req('panel?asof=2026-02-31', null, 400);
  const topic_slug = 'company-123456';
  const base = {
    topic_slug,
    kind: 'broker',
    broker: '甲证券',
    report_date: '2024-10-01',
    title: '研报',
    text: '2024E 归母净利润 10亿元。目标价：15元。风险提示：渠道去库存。',
  };
  const first = await req('ingest-text', base);
  assert.equal(first.audit_failed, 0);
  assert.equal((await req('ingest-text', base)).duplicate, true);
  await req('compare/123456', null, 422);
  await Promise.all([
    req('ingest-text', { ...base, broker: '乙证券', text: '2024E 归母净利润 20亿元。目标价：18元。' }),
    req('ingest-text', {
      topic_slug,
      kind: 'filing',
      report_date: '2025-04-01',
      text: '2024年归母净利润 12亿元。',
    }),
  ]);
  assert.equal((await req('compare/123456')).broker_count, 2);
  const q = await req('query', { topic_slug, question: '目标价是多少？' });
  assert.match(q.query_answer, /15元/);
  const rep = await req('research/' + topic_slug);
  assert.equal(rep.documents.length, 3);
  assert.equal(rep.rows[0].surprise, -20);
  assert.equal((await req('research/' + topic_slug + '?asof=2025-03-31')).rows[0].actual, null);
  await req('research/' + topic_slug + '/rules', {
    year: '2024',
    key: 'profit',
    op: '<',
    limit: 13,
    claim: '收入加速',
    counter: '订单取消',
    next: '核对预收',
    due: '2026-01-01',
  });
  assert.equal((await req('research/' + topic_slug)).checks[0].state, '触发反证');
  await req('ingest-text', { ...base, text: '身份证 110101199003071234' }, 422);
  assert.equal((await req('research/' + topic_slug)).documents.length, 3);
  assert.equal((await req('audit/log')).intercepts, 1);
  await req('ingest-text', { ...base, topic_slug: '../outside' }, 400);
  assert.equal((await req('health')).pdf, true, 'Install poppler-utils to run PDF tests');
  for (const name of ['FIRST', 'SECOND']) {
    const f = new FormData();
    f.append('topic_slug', topic_slug);
    f.append('question', 'Research');
    f.append('report_date', '2025-05-15');
    f.append('kind', 'note');
    f.append('pdf', pdf(name), name + '.pdf');
    const upload = await req('upload', f);
    const result = await req('result/' + upload.result_id);
    assert.equal(result.audit_report.failed, 0);
    assert.ok(result.markdown.includes(name));
    const source = await req('research/' + topic_slug + '/source/' + upload.document_id);
    assert.equal(source.body.trim(), 'Research ' + name);
  }
  await req('example', {});
  const demo = await req('research/case-moutai?asof=2026-04-17');
  assert.equal(demo.documents.length, 7);
  assert.equal(demo.rows.find((r) => r.year === '2025' && r.key === 'profit').surprise, -12.746);
  assert.equal(demo.bridges.length, 1);
  const quarters = demo.insights.find(
    (r) => r.category === 'quarters' && r.year === '2025' && r.key === 'profit',
  );
  assert.equal(quarters.refs.length, 4);
  assert.equal(quarters.refs[0].page, 7);
  assert.equal(quarters.refs[1].page, 6);
  assert.equal(quarters.deltas[3].toFixed(2), '-77.07');
  assert.equal(quarters.changes[3].toFixed(2), '-30.34');
  assert.equal(quarters.deltas.reduce((a, b) => a + b).toFixed(2), demo.bridges[0].delta.toFixed(2));
  const before = await req('research/case-moutai?asof=2026-04-16');
  assert.ok(before.insights.every((r) => r.year === '2024'));
  const q4 = await req('query', {
    topic_slug: 'case-moutai',
    question: '2025年归母净利润哪个季度变化最大？',
  });
  assert.match(q4.query_answer, /最大的是 Q4/);
  assert.match(q4.query_answer, /收入贡献/);
  const cash = await req('query', { topic_slug: 'case-moutai', question: '2025年经营现金流为何下降？' });
  assert.match(cash.query_answer, /公司说明/);
  assert.match(cash.query_answer, /合并经营现金流净额同比 -33.46%/);
  await req('annual/confirm', { token: 'missing' }, 422);
  await req(
    'annual/preview',
    { topic_slug, company: '示例', report_date: '2026-03-30', url: 'https://example.com/report.pdf' },
    400,
  );
  const analysis = await req('query', {
    topic_slug: 'case-moutai',
    question: '2025年归母净利润预期差和预测修订',
  });
  assert.match(analysis.query_answer, /-12.75%/);
  assert.match(analysis.query_answer, /-3.81%/);
  assert.ok(analysis.calculations.every((c) => c.refs.length >= 2));
  const raw = path.join(root, 'topics', topic_slug, rep.documents.find((d) => d.broker === '乙证券').path);
  await fs.appendFile(raw, '\n正文变更');
  const changed = await req('research/' + topic_slug);
  assert.equal(changed.rows[0].n, 1);
  assert.ok(changed.warnings.some((w) => w.includes('已改变')));
});
