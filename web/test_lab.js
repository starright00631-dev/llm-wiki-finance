'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const L = require('./public/lab/engine');
const docs = require('./public/lab/disclosures.json');
const universe = L.snapshot(docs, '2026-12-12');
const near = (x, y, tol = 1e-6) => assert.ok(Number.isFinite(x) && Math.abs(x - y) < tol, x + ' vs ' + y);
const total = (xs) => xs.reduce((a, b) => a + b, 0);

test('13 issuers, four dates each, no double counting, no future knowledge', () => {
  assert.equal(L.validate(docs).length, 52);
  assert.equal(new Set(docs.map((d) => d.sha)).size, 52);
  assert.equal(L.snapshot(docs, '2025-12-31').length, 0);
  for (const d of docs) {
    const before = new Date(Date.parse(d.filed) - 86400000).toISOString().slice(0, 10);
    assert.ok(!L.snapshot(docs, before).some((r) => r.d === d));
    assert.ok(L.snapshot(docs, d.filed).some((r) => r.d === d));
  }
  assert.throws(() => L.validate([...docs, docs[0]]));
  const bad = structuredClone(docs[0]);
  bad.facts.assets[1] *= 2;
  assert.throws(() => L.validate([bad]), /不平/);
  assert.throws(() => L.validate([{ ...docs[0], filed: '2025-12-30' }]));
  const correction = structuredClone(docs[0]);
  correction.filed = '2026-12-10';
  assert.ok(L.snapshot([...docs, correction], '2026-12-10').some((x) => x.d === correction));
});
test('quarterly reconciliation and two independent earnings bridges', () => {
  for (const r of universe) {
    if (r.period === '2025FY') assert.equal(r.single, null);
    else assert.ok(r.single);
    for (const [a, b, parts] of [
      [r.a, r.b, r.parts],
      [r.single, r.q0, r.quarterParts],
    ]) {
      if (!a) continue;
      near(total(Object.values(parts)), a.profit - b.profit);
      near(total(L.attribution(a, b).map((t) => t[1])), a.profit - b.profit);
      if (Number.isFinite(a.preTax)) near(a.preTax - a.tax, a.net, 0.00004);
    }
    if (r.period !== '2026Q3') continue;
    const qs = universe.filter((x) => x.code === r.code && x.single);
    for (const k of L.flows) near(total(qs.map((x) => x.single[k])), r.a[k]);
    near(r.single.adj, r.a.qadj);
    near(r.ttm.profit, L.read(r.fy).profit + r.a.profit - r.b.profit);
    assert.equal(r.ttm.adj, null);
  }
});
test('Q3 statements, signs and units independently verified from issuer summary pages', () => {
  const single = L.screens(universe, '2026Q3', 'single');
  const anchors = {
    '000333': [1073.22446, 149.47334],
    '000858': [44.417994, 9.577045],
    600519: [402.674827, 199.505456],
    '002074': [176.617066, -5.369902],
    '002304': [12.814204, -7.709067],
    '000568': [41.95392, 13.317952],
    300750: [1652.20844, 212.46061],
    600690: [697.041892, 46.824079],
    300014: [276.984827, 19.389841],
    300207: [252.837128, 0.105671],
    '000921': [202.480552, 1.911825],
    '000651': [366.775565, 39.962246],
    '002508': [22.885602, 2.604244],
  };
  for (const r of single) {
    const [rev, profit] = anchors[r.code];
    near(r.rev, rev, 0.00001);
    near(r.profit, profit, 0.00001);
  }
  const x = single.find((r) => r.code === '000333');
  assert.ok(x.flags.includes('扣非增速背离'));
  near(x.ag, -15.7);
  near(
    x.relative,
    x.rg - L.median(single.filter((r) => r.sector === '家电' && r.code !== x.code).map((r) => r.rg)),
  );
  assert.equal(single.find((r) => r.code === '002304').pg, null);
  const base = single.find((r) => r.code === '002074');
  assert.equal(L.attribution(base.single, base.q0)[0][0], '公允价值变动');
  assert.ok(base.flags.includes('扣非反向'));
});
test('forecast and inverse valuation agree, missing historical filings stay missing', () => {
  const r = universe.find((r) => r.code === '600519' && r.period === '2026Q3');
  const flat = L.model(r);
  near(flat.profit, r.ttm.profit);
  const inputs = { volume: 5, price: -2, margin: 1, pe: 16, shares: 12 };
  const modeled = L.model(r, inputs);
  near(L.model(r, { ...inputs, quote: modeled.value }).hurdle, 100 * modeled.targetMargin);
  const missing = L.snapshot([r.d], '2026-12-12')[0];
  assert.equal(missing.single, null);
  assert.equal(L.model(missing), null);
  assert.equal(L.screens([missing], r.period, 'single')[0].rg, undefined);
});
test('first-release replay never uses later restatements or unreleased quarters', () => {
  assert.equal(L.replay(docs, '2026-06-30').length, 0);
  assert.equal(L.replay(docs, '2026-09-30').length, 13);
  const past = L.replay(docs, '2026-12-12');
  assert.equal(past.length, 26);
  const restated = structuredClone(past[0].outcome);
  restated.filed = '2026-12-11';
  restated.facts.profit[1] *= 1.25;
  assert.deepEqual(L.replay([...docs, restated], '2026-12-12'), past);
});
