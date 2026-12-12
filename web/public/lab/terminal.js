'use strict';
const $ = (id) => document.getElementById(id);
const esc = (v) =>
  String(v ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const n = (v, d = 2) =>
  Number.isFinite(v)
    ? v.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d })
    : '—';
const sign = (v) => (v > 0 ? 'pos' : v < 0 ? 'neg' : '');
const delta = (v, u = '%') =>
  Number.isFinite(v) ? `<span class="${sign(v)}">${v > 0 ? '+' : ''}${n(v)}${u}</span>` : '—';
const pct = (v) => (Number.isFinite(v) ? n(v) + '%' : '—');
const button = (a, t, cls = 'link') =>
  `<button type="button" data-act="${esc(a)}" class="${cls}">${esc(t)}</button>`;
const options = (list, value) =>
  list
    .map(([k, t]) => `<option value="${esc(k)}" ${k === value ? 'selected' : ''}>${esc(t)}</option>`)
    .join('');
const table = (head, body, attrs = () => '') =>
  `<div class="scroll"><table><thead><tr>${head.map((h) => '<th>' + h + '</th>').join('')}</tr></thead><tbody>${body.map((cells, i) => `<tr ${attrs(i)}>${cells.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
const card = (title, body, ctrl = '') =>
  `<article><div class="row"><h2>${title}</h2>${ctrl}</div>${body}</article>`;
const stats = (items) =>
  `<div class="stats">${items.map(([k, v, t]) => `<div><small>${k}</small><b>${v}</b><small>${t || ''}</small></div>`).join('')}</div>`;
const stack = (...v) => '<div class="stack">' + v.join('') + '</div>';
const grid = (a, b, half = false) => `<div class="grid ${half ? 'half' : ''}">${a}${b}</div>`;
const note = (t) => `<p class="sub">${t}</p>`;
const unique = (a) => [...new Set(a)];
const stamp = () =>
  new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const dateLabel = (p) => p?.replace('Q2', 'H1').replace('Q3', ' 前三季');
const storeKey = 'marcus-research-v1';
let persistent = true;
function initialState() {
  try {
    return localStorage.getItem(storeKey);
  } catch {
    persistent = false;
    return null;
  }
}
let state = JSON.parse(initialState() || '{"stars":[],"weights":{},"calls":[],"extra":[],"models":{}}');
let docs = [],
  base = [],
  panel = [],
  rows = [],
  selected,
  period,
  sector = '',
  mode = 'ytd',
  screen = '',
  query = '',
  sortKey = 'relative',
  direction = -1,
  asof = stamp();
const tabs = {
  market: '全景筛选',
  industry: '行业对照',
  company: '公司研究',
  model: '盈利与估值',
  book: '自选与组合',
  review: '预测复盘',
};
const params = new URLSearchParams(location.search);
let tab = Object.hasOwn(tabs, params.get('tab')) ? params.get('tab') : 'market',
  code = params.get('code') || '000333';
const measures = {
  rg: '收入同比',
  pg: '归母同比',
  ag: '扣非同比',
  gm: '毛利率',
  gmDelta: '毛利率变动',
  nm: '归母净利率',
  cfo: '经营净现金',
  fcf: '现金余量',
  relative: '超同业',
  receipts: '收现比',
  rdRate: '研发费率',
  advChange: '合同负债变动',
  invChange: '存货变动',
  debt: '负债率',
  rev: '收入',
  profit: '归母净利',
};
const showMetric = (r, k) =>
  ['rg', 'pg', 'ag', 'advChange', 'invChange'].includes(k)
    ? delta(r[k])
    : ['gmDelta', 'relative'].includes(k)
      ? delta(r[k], 'pp')
      : ['rev', 'profit', 'fcf', 'cfo'].includes(k)
        ? n(r[k])
        : pct(r[k]);
const isStar = (k) => state.stars.includes(k);
const star = (k) => button('star:' + k, isStar(k) ? '★' : '☆', 'star ' + (isStar(k) ? 'on' : ''));
const company = (r) => star(r.code) + button('open:' + r.code, r.name) + ' <small>' + r.code + '</small>';
const source = (r) => button('source:' + r.code, '原表 ↗');
function save() {
  try {
    localStorage.setItem(storeKey, JSON.stringify(state));
  } catch {
    persistent = false;
    message('浏览器拒绝本地存储，请在关闭前导出备份。');
  }
}
function message(s) {
  $('message').innerHTML = s ? '<div class="notice">' + esc(s) + '</div>' : '';
}
function modal(title, html) {
  $('title').textContent = title;
  $('inside').innerHTML = html;
  $('drawer').showModal();
  $('drawer').scrollTop = 0;
}
function bars(items, suffix = '') {
  const max = Math.max(0.01, ...items.map(([, v]) => Math.abs(v || 0)));
  return items
    .map(
      ([k, v]) =>
        `<div class="bar"><span>${esc(k)}</span><div class="track"><i class="${sign(v)}" style="${v < 0 ? 'right' : 'left'}:50%;width:${(Math.abs(v || 0) * 50) / max}%"></i></div>${delta(v, suffix)}</div>`,
    )
    .join('');
}
function recalc() {
  panel = Lab.snapshot(docs, asof);
  const periods = unique(panel.map((r) => r.period)).sort((a, b) =>
    Lab.endKey(b).localeCompare(Lab.endKey(a)),
  );
  if (!periods.includes(period)) period = periods[0];
  const hasSingle = panel.some((r) => r.period === period && r.single);
  $('mode').options[1].disabled = !hasSingle;
  if (!hasSingle) mode = 'ytd';
  rows = Lab.screens(panel, period, mode);
  const sectors = unique(rows.map((r) => r.sector));
  if (!sectors.includes(sector)) sector = '';
  let valid = rows.filter((r) => !sector || r.sector === sector);
  selected = valid.find((r) => r.code === code) || valid[0];
  if (tab === 'market' && (query || screen)) {
    const group = filtered();
    selected = group.find((r) => r.code === code) || group[0] || selected;
  }
  code = selected?.code || code;
  $('period').innerHTML = options(
    periods.map((k) => [
      k,
      mode === 'single' && panel.some((r) => r.period === k && r.single)
        ? k.replace('FY', 'Q4')
        : dateLabel(k),
    ]),
    period,
  );
  $('sector').innerHTML = options([['', '全部行业'], ...sectors.map((k) => [k, k])], sector);
  $('ticker').innerHTML = options(
    valid.map((r) => [r.code, r.code + '  ' + r.name]),
    code,
  );
  $('asof').value = asof;
  $('mode').value = mode;
  $('stamp').textContent = `本期已披露 ${rows.length} 家 · 截至所选日共 ${panel.length} 份`;
  $('download').disabled = !selected || (tab === 'market' && filtered().length === 0);
}
const sectorList = () => unique(rows.map((r) => r.sector));
const bucket = (k) => rows.filter((r) => r.sector === k);
const med = (group, key) => Lab.median(group.map((r) => r[key]));
function summary() {
  return (
    '<div class="sectors">' +
    ['', ...sectorList()]
      .map((k) => {
        const group = k ? bucket(k) : rows;
        return `<button data-act="sector:${esc(k)}"><small>${group.length} 家 · 样本中位数</small><b>${esc(k || '全部样本')}</b><span>收入 ${delta(med(group, 'rg'))}</span><span>归母 ${delta(med(group, 'pg'))}</span></button>`;
      })
      .join('') +
    '</div>'
  );
}
function thesis(r) {
  const lines = [];
  if (!r) return '';
  if (!Number.isFinite(r.rev)) return note(r.warning);
  if (r.flags.includes('扣非增速背离') || r.flags.includes('扣非反向'))
    lines.push(
      `归母同比 ${delta(r.pg)}，扣非同比 ${delta(r.ag)}。归母与扣非相差 <b>${n(r.nonrec)} 亿元</b>，优先查非经常性损益明细和可持续性。`,
    );
  if (r.flags.includes('单季收入转弱'))
    lines.push(
      `累计收入同比 ${delta(r.metrics.rg)}，最近单季 ${delta(r.single.rg)}。用去年同季基数和今年发货节奏检验累计增长能否延续。`,
    );
  if (r.relative !== null)
    lines.push(`收入增速 ${delta(r.rg)}，其余同业中位数 ${delta(r.peer)}，差 ${delta(r.relative, 'pp')}。`);
  const parts = mode === 'single' ? r.quarterParts : r.parts;
  const [label, val] = Object.entries(parts).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))[0];
  lines.push(
    `归母同比增减 ${delta(r.delta, ' 亿')}，拆解中绝对影响最大的是${label}，贡献 ${delta(val, ' 亿')}。${label === '其余损益' ? '还需检查投资收益、减值、税费与少数股东。' : ''}`,
  );
  const entries = Lab.attribution(mode === 'single' ? r.single : r.metrics, mode === 'single' ? r.q0 : r.b);
  if (label === '其余损益' || r.flags.includes('扣非增速背离')) {
    const top = entries
      .filter(([k]) => !['毛利', '管理费用', '销售费用', '研发费用'].includes(k))
      .slice(0, 2);
    lines.push(
      '另按科目核对，' +
        top.map(([k, v]) => k + '影响 ' + delta(v, ' 亿')).join('，') +
        '。这些是账面贡献，不能直接视为非经常性损益。',
    );
  }
  const guide = {
    白酒: `合同负债较年初 ${delta(r.advChange)}，收现比 ${pct(r.receipts)}。对照预收和渠道库存，区分发货与终端动销。财务公司资金流会影响经营现金流。`,
    家电: `应收较年初 ${delta(r.arChange)}，销售费率 ${pct(r.salesRate)}。查渠道账期与促销返利，结合出口和汇率检验毛利率变化。`,
    锂电: `研发费率 ${pct(r.rdRate)}，资本开支 ${n(r.capex)} 亿元，经营现金流扣除资本开支后 ${delta(r.fcf, ' 亿')}。核对产能利用率、单位售价和扩产融资。`,
  };
  lines.push(
    Object.hasOwn(guide, r.sector)
      ? guide[r.sector]
      : `收现比 ${pct(r.receipts)}，存货较年初 ${delta(r.invChange)}，请结合业务季节性复核。`,
  );
  return lines.map((t) => '<div class="item"><p>' + t + '</p></div>').join('');
}
function focus(r) {
  return !r
    ? note('没有匹配公司')
    : card(
        star(r.code) + esc(r.name) + ' <small>' + r.code + '</small>',
        `<div>${r.flags.map((s) => '<span class="tag">' + s + '</span>').join('')}</div>${thesis(r)}<div class="row">${button('open:' + r.code, '公司研究 →', 'primary')}${button('model:' + r.code, '调整假设')}</div>`,
        source(r),
      );
}
function filtered() {
  return rows
    .filter(
      (r) =>
        (!sector || r.sector === sector) &&
        (!screen || (screen === 'stars' ? isStar(r.code) : r.flags.includes(screen))) &&
        (!query || (r.name + r.code).includes(query)),
    )
    .sort((a, b) =>
      !Number.isFinite(a[sortKey])
        ? Number.isFinite(b[sortKey])
          ? 1
          : 0
        : !Number.isFinite(b[sortKey])
          ? -1
          : direction * (a[sortKey] - b[sortKey]),
    );
}
function matrix(group, keys) {
  return table(
    [
      '公司 / 代码',
      ...keys.map((k) =>
        button('sort:' + k, measures[k] + (sortKey === k ? (direction > 0 ? ' ↑' : ' ↓') : ''), 'sort'),
      ),
      '披露日',
    ],
    group.map((r) => [company(r), ...keys.map((k) => showMetric(r, k)), r.filed.slice(5)]),
    (i) => `data-code="${group[i].code}" class="${group[i].code === code ? 'sel' : ''}"`,
  );
}
function market() {
  const group = filtered(),
    sel = group.find((r) => r.code === code) || group[0];
  const filters = unique(['', 'stars', ...rows.flatMap((r) => r.flags), screen]);
  const controls = `<div class="row"><input id="search" placeholder="证券代码 / 简称" value="${esc(query)}"><select id="screen">${options(
    filters.map((f) => [f, f === 'stars' ? '我的自选' : f || '全部信号']),
    screen,
  )}</select></div>`;
  return (
    summary() +
    grid(
      card(
        '财务筛选 <small>' + group.length + ' / ' + rows.length + '</small>',
        controls +
          matrix(group, [
            'rg',
            'pg',
            'ag',
            'relative',
            'gmDelta',
            'fcf',
            'rev',
            'profit',
            'receipts',
            'rdRate',
            'debt',
          ]) +
          note('点列名排序，点行查看信号。超同业为收入同比减其余同业中位数。pp 表示百分点。'),
        button('method', '筛选规则'),
      ),
      focus(sel),
    )
  );
}
function industry() {
  const chosen = sector || selected.sector,
    g = bucket(chosen);
  const factors = {
    白酒: ['advChange', 'receipts', 'invChange', 'gm', 'nm'],
    家电: ['receipts', 'gm', 'gmDelta', 'invChange', 'nm'],
    锂电: ['rdRate', 'gm', 'fcf', 'debt', 'invChange'],
  }[chosen];
  const factorKeys = Array.isArray(factors) ? factors : ['gm', 'nm', 'fcf'];
  const comparisons = sectorList().map((k) => {
    const a = bucket(k);
    return [
      button('sector:' + k, k),
      a.length,
      ...['rg', 'pg', 'ag', 'gmDelta', 'receipts', 'rdRate'].map((x) => showMetric({ [x]: med(a, x) }, x)),
      a.filter((r) => r.fcf < 0).length,
    ];
  });
  return (
    card(
      '同口径对照',
      table(
        [
          '行业',
          '已披露',
          '收入同比',
          '归母同比',
          '扣非同比',
          '毛利变动',
          '收现比',
          '研发费率',
          '现金余量为负',
        ],
        comparisons,
      ) + note('按公司取中位数，缺失与非正增速基数排除。单季模式仅纳入能还原单季的损益与现金流。'),
    ) +
    grid(
      card(
        esc(chosen) + ' · 经营质量',
        matrix(
          filtered().filter((r) => r.sector === chosen),
          factorKeys,
        ) + note('存货和合同负债使用期末对年初变动，负债率使用期末数。'),
      ),
      card(
        '收入同比 · ' + esc(chosen),
        bars(
          g.map((r) => [r.name, r.rg]),
          '%',
        ),
      ),
    ) +
    focus(selected)
  );
}

function evidence(r) {
  const files = unique([r.d, r.prior, r.fy].filter(Boolean));
  return files
    .map(
      (
        d,
        i,
      ) => `<details ${i === 0 ? 'open' : ''}><summary>${esc(d.name)} · ${dateLabel(d.period)} · ${d.filed} · 原表${d.unit} ↗</summary>
 <p class="hash">SHA-256 ${esc(d.sha)}</p>${note('利润表、现金流量表列为年初至报告期末及上年同期。资产负债表列为期末及年初。成本、费用和资本开支按支出方向列示，财务费用为负代表净收入。基本 EPS 单位元。')}
 ${table(
   ['合并报表项目', '本期 / 期末', '同期 / 年初', 'PDF 页'],
   Object.keys(Lab.fields)
     .filter((k) => d.facts[k])
     .map((k) => {
       const [page, x, y] = d.facts[k];
       return [
         Lab.fields[k],
         n(x, k === 'eps' ? 4 : 2),
         n(y, k === 'eps' ? 4 : 2),
         `<a href="${esc(d.url)}#page=${page}" target="_blank" rel="noopener noreferrer">p.${page} ↗</a>`,
       ];
     }),
 )}
 ${d.adjustedRates ? note('披露的单季 / 累计扣非同比 ' + d.adjustedRates.join('% / ') + '%。比较期金额未单列，不反推金额。') : ''}</details>`,
    )
    .join('');
}
function history(r) {
  const trail = panel.filter((x) => x.code === r.code && Lab.endKey(x.period) <= Lab.endKey(period));
  return table(
    [
      '报告期',
      '收入',
      '同比',
      '归母',
      '同比',
      '扣非',
      '毛利率',
      '经营净现金',
      '购建支出',
      '现金余量',
      '披露日期',
    ],
    trail.map((x) => {
      const s = mode === 'single' ? x.single : x.metrics;
      return [
        button(
          'hist:' + x.period,
          mode === 'single'
            ? x.single
              ? x.period.replace('FY', 'Q4')
              : x.period + ' · 缺单季'
            : dateLabel(x.period),
        ),
        n(s?.rev),
        delta(s?.rg),
        n(s?.profit),
        delta(s?.pg),
        n(s?.adj),
        pct(s?.gm),
        n(s?.cfo),
        n(s?.capex),
        n(s?.fcf),
        x.filed,
      ];
    }),
  );
}
function statement(r) {
  const x = mode === 'single' ? r.single : r.metrics,
    y = mode === 'single' ? r.q0 : r.b;
  if (!x) return note(r.warning);
  return (
    table(
      ['财务项目', '本期', '上年同期', '增减额', '滚动十二月'],
      Lab.flows.map((k) => [
        Lab.fields[k],
        n(x[k]),
        n(y[k]),
        delta(Number.isFinite(y[k]) ? x[k] - y[k] : null, ''),
        n(r.ttm?.[k]),
      ]),
    ) +
    '<h3>资产负债表</h3>' +
    table(
      ['项目', '期末', '年初', '增减额', '变动率'],
      ['cash', 'ar', 'inv', 'adv', 'assets', 'liab', 'equity'].map((k) => [
        Lab.fields[k],
        n(r.a[k]),
        n(r.b[k]),
        delta(r.a[k] - r.b[k], ''),
        delta(Lab.growth(r.a[k], r.b[k])),
      ]),
    )
  );
}
function trace(r) {
  const a = mode === 'single' ? r.single : r.metrics,
    b = mode === 'single' ? r.q0 : r.b;
  if (!a) return '';
  const items = Lab.attribution(a, b);
  const positive = items.find((i) => i[1] > 0),
    negative = items.find((i) => i[1] < 0);
  const line = (i, t) => (i ? t + '为' + i[0] + '，影响 ' + delta(i[1], ' 亿') + '。' : '');
  return card(
    '从毛利到归母 · 科目变动',
    line(positive, '最大正贡献') +
      line(negative, '最大负贡献') +
      bars(items) +
      note(
        '按科目同比增减额加总，费用增加记负。未列明净额包括未单列和缺少对照的科目。此处与费率拆解是同一变动的两种视角，不能叠加。',
      ) +
      '<details><summary>查两期金额</summary>' +
      table(
        ['项目', '本期', '上年同期', '账面增减额'],
        Object.keys(Lab.extras).map((k) => [
          Lab.fields[k],
          n(a[k]),
          n(b[k]),
          delta(Number.isFinite(a[k]) && Number.isFinite(b[k]) ? a[k] - b[k] : null, ''),
        ]),
      ) +
      '</details>',
    source(r),
  );
}
function companyView(r) {
  const parts = mode === 'single' ? r.quarterParts : r.parts;
  return (
    card(
      esc(r.name) + ' · ' + r.code + ' <small>' + esc(r.sector) + ' / ' + r.filed + ' 披露</small>',
      history(r) + note('切换报告期可复核各期原表。未获取上年三季报时，不把全年误当第四季度。'),
      `<div>${star(code)} ${source(r)} ${button('model:' + code, '盈利推演', 'primary')}</div>`,
    ) +
    grid(
      stack(
        quarterlyChart(r),
        card(
          '利润变动拆解 · 亿元',
          parts
            ? bars(Object.entries(parts)) +
                note(
                  '先按上年归母净利率拆收入规模，再按本期收入拆毛利率、销售、管理和研发费率。其余损益含财务费用、投资损益、税项及少数股东等。各项相加等于归母同比变动。',
                )
            : note(r.warning),
        ),
        card('三张表联读', statement(r), source(r)),
      ),
      stack(
        card('交叉核验', thesis(r)),
        caseNote(r),
        trace(r),
        card(
          '我的研究材料',
          `<div id="local">正在读取同一股票的研报…</div><a href="research.html?topic=company-${r.code}&asof=${asof}&ticker=${r.code}&name=${encodeURIComponent(r.name)}">打开研报、预期与论点 →</a>`,
        ),
        callForm(r),
      ),
      true,
    )
  );
}
async function linked() {
  const node = $('local');
  if (!node) return;
  if (window.MARCUS_DATA) {
    node.parentElement.innerHTML =
      '<h3>离线研究快照</h3>本页内置公告数据。接入自有研报、自动提取年报及生成预期差需要运行仓库中的本地服务。';
    return;
  }
  try {
    if (location.protocol === 'file:') throw Error();
    const data = await (await fetch('/api/research/company-' + code + '?asof=' + asof)).json();
    const forecasts = data.rows.filter((r) => r.n && r.key === 'profit');
    node.innerHTML =
      note('按同一研究时点可见 ' + data.documents.length + ' 份本地材料。') +
      (forecasts.length
        ? table(
            ['财年', '样本', '归母预测中位数'],
            forecasts.map((r) => [r.year, r.n, n(r.median)]),
          )
        : note('没有同口径的本地归母预测。')) +
      data.warnings.map((x) => note(esc(x))).join('');
  } catch {
    node.textContent = '连接本地服务后可查研报。';
  }
}
const modelLabels = {
  volume: '余期销量变动 %',
  price: '价格及组合变动 %',
  margin: '净利率变动 pp',
  shares: '假设股本 · 亿股',
  pe: '假设市盈率 · 倍',
  quote: '对照股价 · 元',
};
const keyFor = (r) => [r.code, r.period, asof].join('/');
function modelView(r) {
  const inputs = state.models[keyFor(r)] || { volume: 0, price: 0, margin: 0 };
  const form = `<form id="assumptions"><div class="inputs">${Object.entries(modelLabels)
    .map(
      ([k, l]) =>
        `<label>${r.period.endsWith('FY') ? l.replace('余期', '次年') : l}<input name="${k}" type="number" step="any" min="${k === 'margin' ? -100 : k === 'price' || k === 'volume' ? -99 : 0}" max="${k === 'margin' ? 100 : 1000000}" value="${esc(inputs[k])}"></label>`,
    )
    .join('')}</div><button class="primary">保存此时点假设</button></form>`;
  return grid(
    stack(
      card(
        esc(r.name) + ' · 假设',
        form +
          note(
            '以去年同期为锚，零变化代表沿用上年余期的收入及归母净利率。量价为自设情景，股本请自行核对摊薄口径。输入 PE、股本和价格可反推要求的净利率。',
          ),
        source(r),
      ),
      callForm(r),
    ),
    `<div id="projection" class="stack"></div>`,
    true,
  );
}
function formValues(form) {
  return Object.fromEntries(Array.from(new FormData(form), ([k, v]) => [k, Number(v)]));
}
function projection() {
  const form = $('assumptions');
  if (!form) return;
  const x = formValues(form),
    r = selected,
    m = Lab.model(r, x),
    out = $('projection');
  if (!form.checkValidity()) {
    out.textContent = '请检查假设范围。';
    return;
  }
  if (!m) {
    out.textContent = '缺少上年年报，或对比期间收入非正，无法建立余期模型。';
    return;
  }
  const fy = period.endsWith('FY');
  const options = [-2, 0, 2],
    vol = [-10, 0, 10];
  out.innerHTML =
    stats([
      ['预测收入', n(m.total), m.year + ' 全年'],
      ['归母净利润', n(m.profit), delta(m.change) + ' 同比'],
      ['情景 EPS', n(m.eps), '元 / 股'],
      ['隐含股价', n(m.value), '元 · 正盈利适用'],
    ]) +
    card(
      '从收入到归母利润',
      `<p>${fy ? '以上年全年' : '以上年全年减上年同期'}为基数，收入 ${n(m.base.rev)} 亿 × 销量系数 ${n(1 + x.volume / 100, 4)} × 价格系数 ${n(1 + x.price / 100, 4)} = ${n(m.revenue)} 亿。</p>
 <p>基准净利率 ${pct((100 * m.base.profit) / m.base.rev)}，调整后 ${pct(m.targetMargin * 100)}。${fy ? '' : `本年已披露归母 ${n(r.a.profit)} 亿，`}预测部分贡献 ${n(m.revenue * m.targetMargin)} 亿。</p>
 ${m.hurdle !== null ? `<div class="notice">对照价要求的${fy ? '次年' : '余期'}净利率为 <b>${pct(m.hurdle)}</b>，相对假设差 ${delta(m.hurdle - 100 * m.targetMargin, 'pp')}。<br>要求全年归母 = 对照价 ÷ PE × 股本。</div>` : note('未填全价格、股本和倍数，不计算反向估值。')}`,
    ) +
    card(
      '全年归母敏感性 · 亿元',
      table(
        ['销量假设 / 净利率', ...options.map((a) => pct(m.targetMargin * 100 + a))],
        vol.map((v) => [
          pct(x.volume + v),
          ...options.map((a) =>
            x.volume + v <= -100
              ? '—'
              : n(Lab.model(r, { ...x, volume: x.volume + v, margin: x.margin + a }).profit),
          ),
        ]),
      ) + note('围绕当前销量增速上下浮动 10 个百分点，利润率上下浮动 2 个百分点。价格假设不变。'),
    );
}
function callForm(r) {
  return card(
    '锁定下期判断 · ' + Lab.next(r.period).replace('FY', 'Q4'),
    `<form id="call"><label>研究论点<input required name="claim" maxlength="150" placeholder="例如，收入增长可转化为经营现金"></label>
 <div class="inputs"><label>下季单季指标<select name="metric">${options([
   ['profit', '归母净利 · 亿'],
   ['adj', '扣非归母 · 亿'],
   ['rev', '收入 · 亿'],
   ['cfo', '经营净现金 · 亿'],
   ['gm', '毛利率 · %'],
 ])}</select></label><label>证伪方向<select name="op"><option value="lt">低于</option><option value="gt">高于</option></select></label><label>阈值<input required type="number" step="any" name="limit"></label></div>
 <label>反方解释与核查事项<textarea required maxlength="300" name="counter"></textarea></label>
 <button>记录并跟踪</button></form>` +
      note('用下份报表首次披露的单季数复核。回看录入会标为模拟，保留实际记录时间。'),
  );
}
function status(c) {
  const candidates = docs
    .filter((d) => d.code === c.code && d.period === c.target && d.filed <= asof)
    .sort((a, b) => a.filed.localeCompare(b.filed));
  const first = candidates[0];
  if (!first) return ['待披露', '—'];
  const periodRow = Lab.snapshot(
    docs.filter((d) => d.code === c.code),
    first.filed,
  ).find((x) => x.period === c.target);
  const v = periodRow?.single?.[c.metric];
  if (!Number.isFinite(v)) return ['缺可比数', '—'];
  return [(c.op === 'lt' ? v < c.limit : v > c.limit) ? '触发反证' : '未触发', n(v)];
}
function calls() {
  const list = state.calls.filter((c) => c.asof <= asof);
  return card(
    '论点验证 · ' + list.length,
    list.length
      ? list
          .map((c) => {
            const [verdict, value] = status(c);
            return `<div class="item"><div class="row"><strong>${esc(c.name)} · ${esc(c.claim)}</strong><span class="tag">${verdict} · ${value}</span></div>
 <p>${esc(c.target.replace('FY', 'Q4'))} 单季 ${esc(measures[c.metric] || Lab.fields[c.metric])} ${c.op === 'lt' ? '低于' : '高于'} ${n(c.limit)}。${esc(c.counter)}</p>${note(esc(c.asof) + ' 研究时点 · ' + (c.sim ? '事后模拟' : '前瞻记录') + ' · 实际记录于 ' + esc(c.created))}</div>`;
          })
          .join('')
      : note('在公司研究或盈利与估值中写下可证伪的判断，切换时点后查看复核结果。'),
  );
}

function caseNote(r) {
  if (!r.d.review) return '';
  const [page, title, text, check] = r.d.review;
  return card(
    esc(title),
    `<p>${esc(text)}</p><p class="notice">待验证 · ${esc(check)}</p>`,
    `<a href="${esc(r.d.url)}#page=${page}" target="_blank" rel="noopener noreferrer">季报 p.${page} ↗</a>`,
  );
}
function book() {
  const watched = unique([
    ...state.stars,
    ...Object.keys(state.weights).filter((k) => state.weights[k] > 0),
  ]);
  const group = watched.map(
    (k) =>
      rows.find((r) => r.code === k) || {
        code: k,
        name: panel.find((r) => r.code === k)?.name || k,
        flags: ['本期缺数'],
      },
  );
  const data = group.map((r) => [
    company(r),
    esc(r.sector || '—'),
    `<input class="weight" aria-label="${r.code} 权重" type="number" min="0" max="100" step="any" data-weight="${r.code}" value="${state.weights[r.code] || 0}">`,
    delta(r.rg),
    delta(r.pg),
    n(r.fcf),
    r.flags.map((f) => '<span class="tag">' + f + '</span>').join(''),
  ]);
  const pool = card(
    '自选观察 · 模拟权重 %',
    group.length
      ? table(['公司', '行业', '权重 %', '收入同比', '归母同比', '现金余量', '复核信号'], data) +
          note('权重合计不能超过 100%。移除自选前先把权重设为零。权重是当前模拟配置，回看只改变财务数据。')
      : note('在全景筛选中点星号加入公司。'),
    button('watch', '添加当前公司', 'primary'),
  );
  return pool + grid(`<div id="risk"></div>`, calls(), true);
}
function risk() {
  if (!$('risk')) return;
  const weights = Object.entries(state.weights).filter(([, w]) => w > 0);
  const exposures = new Map();
  let total = 0,
    missing = 0,
    loss = 0,
    negative = 0;
  for (const [k, w] of weights) {
    const r = rows.find((x) => x.code === k);
    total += w;
    if (!r || !Number.isFinite(r.rev)) {
      missing += w;
      continue;
    }
    const v = exposures.get(r.sector) || 0;
    exposures.set(r.sector, v + w);
    if (r.fcf < 0) negative += w;
    if (r.profit < 0) loss += w;
  }
  $('risk').innerHTML = card(
    '持仓暴露 · 权重加总',
    stats([
      ['剩余现金', pct(100 - total)],
      ['现金余量为负', pct(negative)],
      ['归母亏损', pct(loss)],
      ['本期缺数', pct(missing)],
    ]) +
      bars([...exposures], '%') +
      note('后两项经营风险可以重叠。按所选财期计算，缺数单列。') +
      `<div class="inputs"><label>冲击行业<select id="shockSector">${options([...exposures.keys()].map((k) => [k, k]))}</select></label><label>假设价格冲击 %<input id="shock" type="number" value="-10" min="-100" step="any"></label></div><p id="impact"></p>`,
  );
  const update = () => {
    $('impact').innerHTML =
      '其余价格不变，模拟组合变动 ' +
      delta(
        $('shock').checkValidity() && exposures.size
          ? (exposures.get($('shockSector').value) * $('shock').valueAsNumber) / 100
          : null,
      );
  };
  $('shock').oninput = update;
  $('shockSector').onchange = update;
  update();
}
function review() {
  const trials = Lab.replay(docs, asof).filter(
    (t) => (!sector || t.d.sector === sector) && Lab.endKey(t.outcome.period) <= Lab.endKey(period),
  );
  const error = (k) => Lab.median(trials.map((t) => Math.abs(t.actual - t[k])));
  return (
    stats([
      ['已兑现样本', trials.length, '公司 × 目标季度'],
      ['上季延续', n(error('run')), '绝对误差中位数 · 亿'],
      ['年内季均', n(error('avg')), '绝对误差中位数 · 亿'],
    ]) +
    savedModels() +
    calls() +
    card(
      '历史检验 · 单季归母净利润',
      note(
        '比较两种简单基准。每份一季报或半年报发布时，以上一单季或年内季均利润预测下一季。只在下份披露后计入误差，按首次披露冻结。单位为亿元，受规模和季节性影响。与当前行业筛选、报告期上限和研究时点联动，不代表交易收益。',
      ) +
        table(
          ['公司', '起算日', '目标单季', '上季延续', '年内季均', '实际', '实际 − 上季延续', '验证日'],
          trials
            .sort((a, b) => Math.abs(b.error) - Math.abs(a.error))
            .map((t) => [
              button('trial:' + t.d.code + ':' + t.outcome.period, t.d.name),
              t.d.filed,
              t.outcome.period.replace('FY', 'Q4'),
              n(t.run),
              n(t.avg),
              n(t.actual),
              delta(t.error, ''),
              t.outcome.filed,
            ]),
        ),
    )
  );
}
function method() {
  modal(
    '口径与触发条件',
    `<p>所有数值限于所选日前已经披露的材料。季度数据由累计数差分，比较列来自本次报告中的上年数据。年初余额与上年同期是不同口径。披露日期按公告路径记录，无法判断盘中是否可见。</p>
 <p>中位数按公司简单计算。超同业使用相同行业内其余可比公司的收入同比中位数。增长分母非正时留空。三季报扣非同比用公司列报值。毛利率按营业收入减营业成本再除以营业收入计算。收现比为销售收现除以营业收入，受税费、预收、票据和账期影响。</p>
 <p>现金余量为经营净现金减购建长期资产支出，未剔除金融业务。滚动十二月使用上年全年加本期减上年同期。未单列的扣非比较金额不反推。数据缺失、合并范围变化和重述可能妨碍比较。</p>
 <p>预警规则是可解释的研究线索。增收降利比较收入与归母同比方向，盈利未收现表示归母为正而经营净现金为负。扣非反向比较利润符号，增速背离比较同比方向。毛利承压是毛利率下降超过 2 个百分点，单季收入转弱是累计增长而单季下降。</p>
 <p>白酒关注合同负债较年初下降超 25%，家电关注应收较年初增加超 20% 且收现比低于 90%，锂电关注购建支出占收入超 10% 且现金余量为负。以上均为启发式阈值，不能直接推断因果、资金短缺或证券收益。行业样本由人工选取，存在选择偏差。</p>`,
  );
}
function validateState(x) {
  const bad = () => {
    throw Error('备份格式或数值异常，未恢复');
  };
  if (!x.stars.every((k) => typeof k === 'string' && /^\d{6}$/.test(k))) bad();
  if (
    Object.entries(x.weights).some(([k, w]) => !/^\d{6}$/.test(k) || !Number.isFinite(w) || w < 0) ||
    Object.values(x.weights).reduce((a, b) => a + b, 0) > 100.000001
  )
    bad();
  for (const c of x.calls) {
    if (
      !/^\d{6}$/.test(c.code) ||
      typeof c.target !== 'string' ||
      !/^20\d\d(Q[123]|FY)$/.test(c.target) ||
      !['profit', 'rev', 'adj', 'gm', 'cfo'].includes(c.metric) ||
      !['gt', 'lt'].includes(c.op) ||
      !Number.isFinite(c.limit) ||
      ![c.asof, c.created, c.claim, c.name, c.counter].every((v) => typeof v === 'string')
    )
      bad();
  }
  for (const m of Object.values(x.models))
    if (
      !m ||
      typeof m !== 'object' ||
      Object.entries(m).some(([k, v]) =>
        k === 'recorded'
          ? !/^\d{4}-\d\d-\d\d$/.test(v)
          : !Object.hasOwn(modelLabels, k) || !Number.isFinite(v),
      )
    )
      bad();
}
function dataDialog() {
  modal(
    '数据与备份',
    `<p>内置 ${base.length} 份披露，另有 ${state.extra.length} 份本机导入。按公告日期过滤后，当前时点可见 ${panel.length} 份公司财报。相同公司、同一财期采用截至该日最新版本。</p>
 <p>下载 JSON 模板，按同一结构录入新公司、新季度或更正报告。每个字段依次为 PDF 页码、本期、上年同期或年初。导入会校验必需字段与资产负债平衡，原始数字及指纹须自行核实。${button('raw', '下载内置披露')}</p>
 <div class="row">${button('template', '下载模板', 'primary')}<label>追加财报 JSON <input type="file" id="import" accept=".json"></label></div>
 <p>自选、模拟权重、模型假设、论点和追加数据仅保留在当前浏览器。备份包含自填内容，请妥善保管。</p>
 <div class="row">${button('backup', '导出备份', 'primary')}<label>恢复备份 <input type="file" id="restore" accept=".json"></label></div><div id="dataMsg"></div>`,
  );
}
function file(name, body) {
  const link = document.createElement('a');
  const url = URL.createObjectURL(new Blob([body], { type: 'text/plain;charset=utf-8' }));
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}
function exportMemo() {
  if ($('assumptions') && !$('assumptions').reportValidity()) return;
  file(code + '-' + period + '-' + mode + '-' + asof + '.md', serializeReport(selected));
}
function render() {
  recalc();
  $('nav').innerHTML = Object.entries(tabs)
    .map(([k, t]) => button('tab:' + k, t, k === tab ? 'active' : ''))
    .join('');
  $('view').innerHTML = !selected
    ? card('该时点尚无披露', '调整研究时点或在数据管理中添加材料。')
    : {
        market,
        industry,
        company: () => companyView(selected),
        model: () => modelView(selected),
        book,
        review,
      }[tab]();
  projection();
  risk();
  linked();
}
function choose(k, target) {
  sector = '';
  code = k;
  tab = target;
  query = '';
  screen = '';
}
function record(e) {
  e.preventDefault();
  const form = e.target,
    x = Object.fromEntries(new FormData(form));
  if (form.id === 'assumptions') {
    state.models[keyFor(selected)] = { ...formValues(form), recorded: stamp() };
    save();
    if (persistent) message('已保存 ' + asof + ' 的模型假设。');
  } else if (form.id === 'call') {
    const target = Lab.next(period),
      created = stamp();
    const sim =
      asof !== created || docs.some((d) => d.code === code && d.period === target && d.filed <= created);
    state.calls.unshift({
      ...x,
      code,
      name: selected.name,
      asof,
      target,
      created,
      sim,
      limit: Number(x.limit),
    });
    save();
    tab = 'review';
    render();
    message('已记录。目标财期首次披露后复核。');
  }
}
document.addEventListener('submit', record);
document.addEventListener('input', (e) => {
  if (e.target.closest('#assumptions')) projection();
});
document.addEventListener('click', (e) => {
  const action = e.target.closest('[data-act]')?.dataset.act;
  const row = e.target.closest('[data-code]');
  if (!action && !row) return;
  message('');
  const [op, k, t] = (action || 'select:' + row.dataset.code).split(':');
  if (op === 'tab') {
    tab = k;
    query = '';
    screen = '';
  }
  if (op === 'select') {
    code = k;
    const scroll = document.querySelector('.scroll');
    const offsets = [scroll?.scrollLeft, scroll?.scrollTop];
    render();
    const target = document.querySelector('.scroll');
    if (target) target.scrollTo(...offsets);
    return;
  }
  if (op === 'open' || op === 'model') {
    if (!rows.some((r) => r.code === k)) return message('该公司在所选财期尚无披露。请先切换报告期。');
    if (sector && !rows.some((r) => r.code === k && r.sector === sector)) sector = '';
    code = k;
    tab = op === 'open' ? 'company' : 'model';
    screen = '';
    query = '';
  }
  if (op === 'sector') {
    sector = k;
    screen = '';
    query = '';
  }
  if (op === 'sort') {
    direction = k === sortKey ? -direction : -1;
    sortKey = k;
  }
  if (op === 'restoreModel') {
    const [ticker, p, d] = k.split('/');
    choose(ticker, 'model');
    period = p;
    asof = d;
  }
  if (op === 'trial') {
    choose(k, 'company');
    period = t;
    mode = 'single';
  }
  if (op === 'hist') period = k;
  if (op === 'method') return method();
  if (op === 'source') {
    const x = rows.find((r) => r.code === k);
    return modal(x.name + ' · 证据索引', evidence(x));
  }
  if (op === 'star' || op === 'watch') {
    const ticker = k || code;
    if (!isStar(ticker)) state.stars.push(ticker);
    else if (op === 'star') {
      if (state.weights[ticker] > 0) return message('请先在组合中将该公司的模拟权重设为零。');
      state.stars = state.stars.filter((x) => x !== ticker);
    }
    save();
  }
  if (op === 'backup') return file('marcus-backup.json', JSON.stringify(state));
  if (op === 'raw') return file('disclosures.json', JSON.stringify(base, null, 2));
  if (op === 'template') return file('marcus-template.json', JSON.stringify([base[0]], null, 2));
  render();
});
document.addEventListener('change', async (e) => {
  const el = e.target;
  if (el.id === 'import' || el.id === 'restore') {
    try {
      const input = JSON.parse(await el.files[0].text());
      let next;
      if (el.id === 'import') {
        if (!Array.isArray(input)) throw Error('需要披露数组');
        next = { ...state, extra: [...state.extra, ...input] };
      } else {
        if (
          !Array.isArray(input.stars) ||
          !Array.isArray(input.calls) ||
          !Array.isArray(input.extra) ||
          !input.weights ||
          !input.models
        )
          throw Error('备份格式不符');
        validateState(input);
        if (!confirm('恢复会替换当前浏览器中的观察池、论点和导入数据，确定继续？')) return;
        next = input;
      }
      const combined = Lab.validate([...base, ...next.extra]);
      localStorage.setItem(storeKey, JSON.stringify(next));
      state = next;
      docs = combined;
      $('drawer').close();
      message('数据校验通过，已更新本机研究库。');
    } catch (err) {
      $('dataMsg').textContent = err.message;
      return;
    }
  } else if (el.dataset.weight) {
    const k = el.dataset.weight,
      updated = { ...state.weights, [k]: Number(el.value) };
    if (!el.checkValidity() || Object.values(updated).reduce((a, b) => a + b, 0) > 100.000001) {
      el.value = state.weights[k] || 0;
      return message('权重必须在 0 到 100 之间且合计不超过 100%。');
    }
    state.weights = updated;
    save();
    message('');
    return risk();
  } else if (el.id === 'asof') {
    asof = el.value || stamp();
    period = null;
  } else if (el.id === 'period') period = el.value;
  else if (el.id === 'mode') mode = el.value;
  else if (el.id === 'ticker') code = el.value;
  else if (el.id === 'sector') sector = el.value;
  else if (el.id === 'screen') {
    screen = el.value;
    render();
    return;
  } else if (el.id === 'search') {
    query = el.value.trim();
    render();
    return;
  } else return;
  screen = '';
  query = '';
  message('');
  render();
});
$('latest').onclick = () => {
  asof = stamp();
  period = null;
  screen = '';
  query = '';
  render();
};
$('data').onclick = dataDialog;
$('close').onclick = () => $('drawer').close();
$('download').onclick = exportMemo;
async function start() {
  if (/^\d{4}-\d\d-\d\d$/.test(params.get('asof'))) asof = params.get('asof');
  base = window.MARCUS_DATA || (await (await fetch('lab/disclosures.json')).json());
  docs = Lab.validate([...base, ...state.extra]);
  const target = docs
    .filter((d) => d.code === code && d.filed <= asof)
    .sort((a, b) => Lab.endKey(b.period).localeCompare(Lab.endKey(a.period)))[0];
  if (params.has('code') && target) period = target.period;
  if (params.has('code') && !target) {
    tab = 'market';
    message('指定公司在该时点无面板数据。以下显示当时可见的其他样本。');
  }
  if (!persistent) message('本地存储不可用，关闭此页前请导出备份。');
  render();
}
start().catch((e) => message('初始化失败 · ' + e.message));

// A common horizontal scale lets the two series be compared without a dual axis.
function quarterlyChart(r) {
  const points = panel
    .filter((x) => x.code === r.code && x.single && Lab.endKey(x.period) <= Lab.endKey(r.period))
    .slice(-6);
  if (!points.length) return '';
  const scale = Math.max(
    0.1,
    ...points.flatMap((x) => [Math.abs(x.single.profit), Math.abs(x.single.cfo)]),
  );
  const entries = points
    .map((x, i) => {
      const pos = 45 + (i * 480) / points.length + 240 / points.length;
      const rect = (k, left, color) => {
        const v = x.single[k],
          y = 111 - (v * 75) / scale;
        return `<rect x="${left}" y="${Math.min(y, 111)}" width="25" height="${Math.abs(y - 111)}" fill="${color}" rx="2"><title>${x.period} · ${Lab.fields[k]} ${n(v)} 亿元</title></rect><text x="${left + 12.5}" y="${v >= 0 ? y - 7 : y + 14}" fill="${color}" font-size="11">${n(v, 1)}</text>`;
      };
      return `<g text-anchor="middle">${rect('profit', pos - 36, '#245399')}${rect('cfo', pos + 9, '#057d74')}<text x="${pos}" y="222" fill="#59697a" font-size="12">${x.period.replace('FY', 'Q4')}</text></g>`;
    })
    .join('');
  return card(
    '单季利润和收现是否同步？',
    `<div class="row"><span style="color:#245399">■ 归母净利润</span><span style="color:#057d74">■ 经营净现金</span>亿元</div><svg viewBox="0 0 550 233" role="img" aria-label="单季归母净利润和经营净现金"><path d="M15 111 H540" stroke="#a9b6c4"/>${entries}</svg>` +
      note(
        '始终按单季展示。经营现金流为合并口径，归母净利润不含少数股东损益。二者可能因营运资金、非现金项目与合并口径而不同。',
      ),
  );
}
function savedModels() {
  const history = [];
  for (const [key, inputs] of Object.entries(state.models)) {
    const [ticker, basePeriod, stamp] = key.split('/');
    if (!stamp || stamp > asof || Lab.endKey(basePeriod) > Lab.endKey(period)) continue;
    const origin = Lab.snapshot(
      docs.filter((d) => d.code === ticker),
      stamp,
    ).find((x) => x.period === basePeriod);
    if (!origin || (sector && origin.sector !== sector)) continue;
    const m = Lab.model(origin, inputs);
    if (!m) continue;
    const actual = docs
      .filter((d) => d.code === ticker && d.period === m.year + 'FY' && d.filed <= asof)
      .sort((a, b) => a.filed.localeCompare(b.filed))[0];
    const final = actual ? Lab.read(actual).profit : null;
    history.push([
      button('restoreModel:' + key, origin.name),
      stamp,
      basePeriod,
      m.year,
      n(m.profit),
      n(final),
      final !== null ? delta(final - m.profit, '') : '待披露',
      inputs.recorded === stamp ? '当日' : '回看模拟',
    ]);
  }
  return card(
    '情景跟踪 · 全年归母',
    history.length
      ? table(
          ['公司', '研究时点', '输入财期', '预测年', '预测值', '首次披露', '实际 − 预测', '性质'],
          history,
        ) + note('点击公司恢复当时的模型。更改同一公司、研究日及财期的假设会覆盖该情景。')
      : note('在盈利与估值中保存假设后，这里会列出模型与首次披露值。'),
  );
}
function serializeReport(r) {
  const list = bucket(r.sector);
  const html = document.createElement('div');
  html.innerHTML = thesis(r);
  const text = Array.from(html.querySelectorAll('p'), (node) => node.textContent).join('\n\n');
  const lines = [
    '# ' + r.name + ' · ' + r.code,
    '',
    '研究时点 ' +
      asof +
      ' · ' +
      period +
      ' · ' +
      (mode === 'single' ? '单季' : '年初至报告期末') +
      ' · 亿元人民币',
    '',
    '## 调研线索',
    '',
    text,
  ];
  if (r.d.review) {
    const [page, title, stmt, test] = r.d.review;
    lines.push(
      '',
      '## ' + title,
      '',
      '[公司披露 p.' + page + '](' + r.d.url + '#page=' + page + ') ' + stmt,
      '',
      '下一步核查 · ' + test,
    );
  }
  const parts = mode === 'single' ? r.quarterParts : r.parts;
  if (parts)
    lines.push(
      '',
      '## 归母变动拆解',
      '',
      '项目 | 贡献（亿元）',
      '--- | ---:',
      ...Object.entries(parts).map(([k, v]) => k + ' | ' + n(v)),
      '归母净利增减 | ' + n(r.delta),
      '',
      '按上年归母净利率分解收入规模，其余损益是未单列的余项。',
    );
  const x = mode === 'single' ? r.single : r.metrics,
    y = mode === 'single' ? r.q0 : r.b;
  if (x)
    lines.push(
      '',
      '## 会计科目对照',
      '',
      '科目 | 贡献（亿元）',
      '---|---:',
      ...Lab.attribution(x, y).map(([k, v]) => k + ' | ' + n(v)),
      '',
      '该表与费率拆解为两种独立视角，请勿重复加总。',
    );
  lines.push(
    '',
    '## 同行业对照',
    '',
    '公司 | 收入同比 | 归母同比 | 扣非同比 | 现金余量',
    '---|---:|---:|---:|---:',
    ...list.map((x) => [x.name, pct(x.rg), pct(x.pg), pct(x.ag), n(x.fcf)].join(' | ')),
  );
  const inputs = $('assumptions') ? formValues($('assumptions')) : state.models[keyFor(r)];
  if (inputs) {
    const m = Lab.model(r, inputs);
    if (m)
      lines.push(
        '',
        '## 自设情景',
        '',
        ...Object.keys(modelLabels).map((k) => '- ' + modelLabels[k] + ' ' + (inputs[k] || '0')),
        '',
        `${m.year} 全年收入 ${n(m.total)} 亿，归母 ${n(m.profit)} 亿，EPS ${n(m.eps)} 元，情景股价 ${n(m.value)} 元。`,
      );
  }
  const calls = state.calls.filter((c) => c.asof <= asof && c.code === r.code);
  if (calls.length)
    lines.push(
      '',
      '## 下期复核',
      '',
      ...calls.map((c) =>
        [
          '- ' + c.claim,
          c.target.replace('FY', 'Q4'),
          measures[c.metric] || Lab.fields[c.metric],
          c.op === 'lt' ? '低于' : '高于',
          c.limit,
          c.counter,
          status(c).join(' '),
          c.sim ? '事后模拟' : '前瞻记录',
        ].join(' · '),
      ),
    );
  lines.push(
    '',
    '## 可复算来源',
    '',
    ...unique(list.flatMap((x) => [x.d, x.prior, x.fy].filter(Boolean))).map(
      (d) => `- [${d.name} ${d.period}](${d.url}) · ${d.filed} · SHA-256 ${d.sha}`,
    ),
  );
  return lines.join('\n');
}
