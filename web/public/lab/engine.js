'use strict';
// One calculation engine for the browser and the point-in-time API. Money in CNY 100m.
const Lab = (() => {
  const fields = {
    rev: '营业收入',
    cost: '营业成本',
    sell: '销售费用',
    admin: '管理费用',
    rd: '研发费用',
    net: '合并净利润',
    profit: '归母净利润',
    adj: '扣非归母净利润',
    eps: '基本每股收益',
    paid: '销售商品、提供劳务收到的现金',
    cfo: '经营现金流净额',
    capex: '购建长期资产支付现金',
    cash: '货币资金',
    ar: '应收账款',
    inv: '存货',
    adv: '合同负债',
    assets: '资产总计',
    equity: '归母权益',
    liab: '负债合计',
    allEquity: '权益合计',
    qadj: '第三季度扣非归母净利润',
  };
  const flows = ['rev', 'cost', 'sell', 'admin', 'rd', 'net', 'profit', 'adj', 'paid', 'cfo', 'capex'];
  const extras = {
    fin: '财务费用',
    invest: '投资收益',
    fv: '公允价值变动',
    credit: '信用减值损益',
    impair: '资产减值损益',
    other: '其他收益',
    tax: '所得税费用',
    surcharge: '税金及附加',
    preTax: '利润总额',
  };
  Object.assign(fields, extras);
  const rate = (a, b) => (Number.isFinite(a) && b > 0 ? (100 * a) / b : null);
  const growth = (a, b) => (b > 0 && Number.isFinite(a) ? 100 * (a / b - 1) : null);
  function median(xs) {
    const z = xs.filter(Number.isFinite).sort((a, b) => a - b),
      i = Math.floor(z.length / 2);
    return !z.length ? null : z.length % 2 ? z[i] : (z[i - 1] + z[i]) / 2;
  }
  function validate(docs) {
    if (!Array.isArray(docs) || docs.length > 5000) throw Error('需要不超过 5000 份的 JSON 数组');
    const keys = new Set(),
      names = new Map();
    for (const r of docs) {
      const id = r.code + ' ' + r.period + ' ' + r.filed;
      const check = (condition, message) => {
        if (!condition) throw Error(id + ' · ' + message);
      };
      check(
        typeof r.code === 'string' &&
          /^\d{6}$/.test(r.code) &&
          [r.name, r.sector].every((s) => typeof s === 'string' && s.trim() && s.length < 41) &&
          /^20\d\d(FY|Q[123])$/.test(r.period),
        '无效代码、公司、行业或财期',
      );
      const end = { FY: '12-31', Q1: '03-31', Q2: '06-30', Q3: '09-30' }[r.period.slice(4)];
      check(
        /^\d{4}-\d\d-\d\d$/.test(r.filed) &&
          Number.isFinite(Date.parse(r.filed)) &&
          new Date(r.filed).toISOString().slice(0, 10) === r.filed &&
          r.filed > r.period.slice(0, 4) + '-' + end,
        '日期须晚于报告期',
      );
      check(!keys.has(id), '同日重复披露，请先核对版本');
      keys.add(id);
      const identity = JSON.stringify([r.name, r.sector]);
      check(!names.has(r.code) || names.get(r.code) === identity, '同一代码的名称、行业须一致');
      names.set(r.code, identity);
      check(
        ['元', '千元', '万元', '百万元', '亿元'].includes(r.unit) &&
          typeof r.url === 'string' &&
          /^https:\/\/[^\s#]+$/.test(r.url) &&
          /^[a-f0-9]{64}$/.test(r.sha),
        '核对单位、HTTPS 原件地址和 SHA-256',
      );
      if (r.adjustedRates)
        check(
          r.period.endsWith('Q3') &&
            Array.isArray(r.adjustedRates) &&
            r.adjustedRates.length === 2 &&
            r.adjustedRates.every(Number.isFinite),
          '核对扣非同比',
        );
      if (r.review)
        check(
          Array.isArray(r.review) &&
            r.review.length === 4 &&
            Number.isInteger(r.review[0]) &&
            r.review[0] > 0 &&
            r.review.slice(1).every((x) => typeof x === 'string'),
          '核对研究注释',
        );
      const f = r.facts;
      check(
        f &&
          typeof f === 'object' &&
          !Array.isArray(f) &&
          Object.keys(f).every((k) => Object.hasOwn(fields, k)),
        '报表字段不符合模板',
      );
      check(!f.qadj || r.period.endsWith('Q3'), '单季扣非校验列仅适用于三季报');
      for (const k of Object.keys(fields)) {
        if ((k === 'qadj' || Object.hasOwn(extras, k)) && !f[k]) continue;
        const v = f[k];
        check(
          Array.isArray(v) &&
            v.length === 3 &&
            Number.isInteger(v[0]) &&
            v[0] > 0 &&
            Number.isFinite(v[1]) &&
            (Number.isFinite(v[2]) || (v[2] === null && ['qadj', 'adj'].includes(k))),
          '核对页码和本期、可比数 · ' + fields[k],
        );
      }
      for (const i of [1, 2]) {
        if (f.tax && f.preTax)
          check(
            Math.abs(f.preTax[i] - f.tax[i] - f.net[i]) <=
              Math.max(1e-8 * Math.abs(f.preTax[i]), r.unit === '元' ? 0.02 : 1),
            '税前利润、所得税和净利润不符',
          );
        check(
          f.rev[i] > 0 && f.assets[i] > 0 && f.cost[i] >= 0 && f.capex[i] >= 0,
          '收入、资产或支出口径异常',
        );
        check(
          Math.abs(f.assets[i] - f.liab[i] - f.allEquity[i]) <= Math.max(0.02, f.assets[i] * 1e-8),
          '资产负债表不平',
        );
      }
    }
    return docs;
  }
  function read(d, i = 1) {
    const scale = { 元: 1e-8, 千元: 1e-5, 万元: 1e-4, 百万元: 0.01, 亿元: 1 }[d.unit];
    return Object.fromEntries(
      Object.entries(d.facts)
        .filter(([k]) => Object.hasOwn(fields, k))
        .map(([k, v]) => [k, v[i] === null ? null : v[i] * (k === 'eps' ? 1 : scale)]),
    );
  }
  function diff(a, b) {
    return Object.fromEntries(
      [...flows, ...Object.keys(extras)].map((k) => [
        k,
        Number.isFinite(a[k]) && Number.isFinite(b[k]) ? a[k] - b[k] : null,
      ]),
    );
  }
  function stats(x, y) {
    const gm = 100 * (1 - x.cost / x.rev),
      nm = (100 * x.profit) / x.rev;
    return {
      ...x,
      rg: growth(x.rev, y.rev),
      pg: growth(x.profit, y.profit),
      ag: growth(x.adj, y.adj),
      gm,
      nm,
      gmDelta: gm - 100 * (1 - y.cost / y.rev),
      nmDelta: nm - (100 * y.profit) / y.rev,
      conversion: rate(x.cfo, x.net),
      receipts: rate(x.paid, x.rev),
      fcf: x.cfo - x.capex,
      salesRate: rate(x.sell, x.rev),
      rdRate: rate(x.rd, x.rev),
      nonrec: x.profit - x.adj,
      delta: x.profit - y.profit,
    };
  }
  function previous(period) {
    const p = period.slice(4),
      year = Number(period.slice(0, 4));
    return p === 'Q1' ? null : p === 'FY' ? year + 'Q3' : year + 'Q' + (Number(p[1]) - 1);
  }
  function next(period) {
    const p = period.slice(4),
      y = Number(period.slice(0, 4));
    return p === 'FY' ? y + 1 + 'Q1' : p === 'Q3' ? y + 'FY' : y + 'Q' + (Number(p[1]) + 1);
  }
  function bridge(a, b) {
    const base = b.profit / b.rev,
      volume = (a.rev - b.rev) * base;
    const cost = (b.cost / b.rev - a.cost / a.rev) * a.rev;
    const expenses = ['sell', 'admin', 'rd'].map((k) => (b[k] / b.rev - a[k] / a.rev) * a.rev);
    return {
      收入规模: volume,
      毛利率: cost,
      销售费率: expenses[0],
      管理费率: expenses[1],
      研发费率: expenses[2],
      其余损益: a.profit - b.profit - volume - cost - expenses.reduce((t, v) => t + v, 0),
    };
  }
  // An absolute accounting bridge, separate from the margin-rate bridge above.
  function attribution(a, b) {
    const result = { 毛利: a.rev - a.cost - (b.rev - b.cost) };
    for (const k of [
      'sell',
      'admin',
      'rd',
      'surcharge',
      'fin',
      'invest',
      'fv',
      'credit',
      'impair',
      'other',
      'tax',
    ]) {
      if (Number.isFinite(a[k]) && Number.isFinite(b[k]))
        result[fields[k]] =
          (a[k] - b[k]) * (['sell', 'admin', 'rd', 'surcharge', 'fin', 'tax'].includes(k) ? -1 : 1);
    }
    result['少数股东影响'] = b.net - b.profit - (a.net - a.profit);
    result['未列明净额'] = a.profit - b.profit - Object.values(result).reduce((a, b) => a + b, 0);
    return Object.entries(result).sort((x, y) => Math.abs(y[1]) - Math.abs(x[1]));
  }
  function snapshot(docs, asof) {
    const map = new Map();
    for (const d of docs)
      if (d.filed <= asof) {
        const id = d.code + d.period;
        if (!map.has(id) || map.get(id).filed < d.filed) map.set(id, d);
      }
    const panel = [];
    for (const d of map.values()) {
      const { code, name, sector, period, filed } = d;
      const a = read(d),
        b = read(d, 2),
        prev = previous(period),
        prior = map.get(code + prev);
      const fy = period.endsWith('FY') ? d : map.get(code + (Number(period.slice(0, 4)) - 1) + 'FY');
      const q = prior ? diff(a, read(prior)) : prev ? null : a;
      const q0 = prior ? diff(b, read(prior, 2)) : prev ? null : b;
      const ok =
        q && q.rev > 0 && q0.rev > 0 && (!Number.isFinite(a.qadj) || Math.abs(q.adj - a.qadj) < 0.000001);
      const ttm = fy
        ? Object.fromEntries(
            flows.map((k) => [k, d === fy ? a[k] : b[k] === null ? null : read(fy)[k] + a[k] - b[k]]),
          )
        : null;
      const metrics = stats(a, b),
        single = ok ? stats(q, q0) : null;
      if (d.adjustedRates) {
        metrics.ag = d.adjustedRates[1];
        if (single) single.ag = d.adjustedRates[0];
      }
      panel.push({
        code,
        name,
        sector,
        period,
        filed,
        d,
        prior,
        fy,
        a,
        b,
        ttm,
        single,
        q0,
        metrics,
        invChange: growth(a.inv, b.inv),
        arChange: growth(a.ar, b.ar),
        advChange: growth(a.adv, b.adv),
        debt: rate(a.liab, a.assets),
        warning: !ok ? (prior ? '差分异常，请核对重述或口径' : '缺少前一份累计报表') : '',
        parts: bridge(a, b),
        quarterParts: ok ? bridge(q, q0) : null,
      });
    }
    return panel.sort(
      (x, y) => x.code.localeCompare(y.code) || endKey(x.period).localeCompare(endKey(y.period)),
    );
  }
  const endKey = (p) => p.replace('FY', 'Q4');
  function screens(panel, period, mode = 'ytd') {
    const rows = panel
      .filter((r) => r.period === period)
      .map((r) => ({ ...r, ...(mode === 'single' ? r.single : r.metrics) }));
    for (const r of rows) {
      const peers = rows.filter((x) => x.sector === r.sector && x.code !== r.code);
      r.peer = median(peers.map((p) => p.rg));
      r.relative = r.peer !== null && Number.isFinite(r.rg) ? r.rg - r.peer : null;
      r.flags = [];
      if (r.rg > 0 && r.pg < 0) r.flags.push('增收降利');
      if (r.profit > 0 && r.cfo < 0) r.flags.push('盈利未收现');
      if ((r.profit > 0 && r.adj < 0) || (r.profit < 0 && r.adj > 0)) r.flags.push('扣非反向');
      if ((r.pg > 0 && r.ag < 0) || (r.pg < 0 && r.ag > 0)) r.flags.push('扣非增速背离');
      if (r.gmDelta < -2) r.flags.push('毛利承压');
      if (r.metrics.rg > 0 && r.single?.rg < 0) r.flags.push('单季收入转弱');
      if (r.sector === '白酒' && r.advChange < -25) r.flags.push('合同负债下降');
      if (r.sector === '锂电' && r.fcf < 0 && r.capex > r.rev * 0.1) r.flags.push('扩产资金缺口');
      if (r.sector === '家电' && r.arChange > 20 && r.receipts < 90) r.flags.push('应收与收现');
      if (r.warning && mode === 'single') r.flags = ['单季缺数'];
    }
    return rows;
  }
  // Remaining-year baseline uses the previous FY less the comparative YTD in the current filing.
  function model(row, { volume = 0, price = 0, margin = 0, pe = 0, shares = 0, quote = 0 } = {}) {
    const { a, b, d, fy } = row;
    if (!fy) return null;
    const annual = read(fy),
      full = d === fy,
      base = full ? annual : diff(annual, b);
    if (base.rev <= 0) return null;
    const revenue = base.rev * (1 + volume / 100) * (1 + price / 100);
    const targetMargin = base.profit / base.rev + margin / 100;
    const profit = (full ? 0 : a.profit) + revenue * targetMargin,
      eps = shares > 0 ? profit / shares : null;
    return {
      base,
      year: Number(d.period.slice(0, 4)) + Number(full),
      revenue,
      profit,
      targetMargin,
      eps,
      total: (full ? 0 : a.rev) + revenue,
      change: growth(profit, annual.profit),
      value: eps > 0 && pe > 0 ? eps * pe : null,
      hurdle:
        quote > 0 && pe > 0 && shares > 0 && revenue > 0
          ? (100 * ((quote * shares) / pe - (full ? 0 : a.profit))) / revenue
          : null,
    };
  }
  // Evaluate frozen prior-period run rates against the first subsequent filing, never revised future inputs.
  function replay(docs, asof) {
    const events = docs.filter((d) => d.filed <= asof).sort((a, b) => a.filed.localeCompare(b.filed));
    const seen = new Set(),
      out = [];
    for (const d of events) {
      if (seen.has(d.code + d.period)) continue;
      seen.add(d.code + d.period);
      const target = next(d.period);
      if (!['Q2', 'Q3', 'FY'].includes(target.slice(4))) continue;
      const outcome = events.find((v) => v.code === d.code && v.period === target && v.filed > d.filed);
      if (!outcome) continue;
      const base = snapshot(
        events.filter((v) => v.code === d.code),
        d.filed,
      ).find((v) => v.period === d.period);
      if (!base.single) continue;
      const actual = read(outcome).profit - base.a.profit;
      const run = base.single.profit,
        avg = base.a.profit / Number(d.period.at(-1));
      out.push({ d, outcome, actual, run, avg, error: actual - run });
    }
    return out;
  }
  return {
    fields,
    flows,
    extras,
    attribution,
    validate,
    snapshot,
    screens,
    median,
    rate,
    growth,
    read,
    bridge,
    model,
    replay,
    next,
    endKey,
  };
})();
if (typeof module !== 'undefined') module.exports = Lab;
