'use strict';
const $ = (id) => document.getElementById(id);
const esc = (v) =>
  String(v ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const num = (v) =>
  Number.isFinite(v)
    ? v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : '—';
const pct = (v) => (Number.isFinite(v) ? (v > 0 ? '+' : '') + num(v) + '%' : '—');
const diff = (v) => `<span class="${v < 0 ? 'negative' : 'positive'}">${pct(v)}</span>`;
const today = () =>
  new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const kind = { broker: '券商预测', filing: '公司披露', note: '调研笔记' };
const dataOf = (form) => Object.fromEntries(new FormData(form));
let report,
  tab = 'summary',
  index = 0,
  serial = 0,
  refs = [],
  estimates;
const jump = (key, label) => `<button class="link" data-tab="${key}">${esc(label)} ↗</button>`;
function cite(f, label) {
  if (!f) return '—';
  const i = refs.push(f) - 1;
  return `<button class="link" data-ref="${i}">${esc(label ?? (f.broker && f.broker !== '未知' ? f.broker : '披露') + ' ' + f.date)}</button>`;
}
function links(items) {
  const unique = new Map(items.map((f) => [f.id + f.quote, f]));
  return `<div class="links">${[...unique.values()].map((f) => cite(f)).join('')}</div>`;
}
function table(head, rows) {
  return `<div class="scroll"><table><thead><tr>${head.map((x) => `<th>${x}</th>`).join('')}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((v) => `<td>${v}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
async function api(url, body) {
  const options =
    body instanceof FormData
      ? { method: 'POST', body }
      : body
        ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
        : {};
  const res = await fetch(url, options);
  const data = await res.json();
  if (!res.ok) throw Error(data.error || '无法完成操作');
  return data;
}
function notify(message = '') {
  $('notice').textContent = message;
  $('notice').hidden = !message;
}
async function init(slug, asof) {
  const status = await api('/api/status');
  if (/^company-\d{6}$/.test(slug) && !status.topics.includes(slug)) status.topics.unshift(slug);
  $('opt').hidden = status.llm_mode !== 'live';
  $('import').elements.mode.options[1].disabled = !status.pdf;
  $('import').querySelector('option[value=annual]').disabled = !status.pdf;
  if (!status.pdf) $('import').elements.mode.options[1].text = 'PDF 需安装 Poppler';
  $('topic').replaceChildren(
    ...status.topics.map((t) => new Option(t === 'case-moutai' ? '贵州茅台 · 历史案例' : t, t)),
  );
  $('empty').hidden = !!status.topics.length;
  $('desk').hidden = !status.topics.length;
  if (!status.topics.length) return;
  if (status.topics.includes(slug)) $('topic').value = slug;
  $('asof').value = asof || today();
  await refresh();
}
async function refresh() {
  const n = ++serial,
    slug = $('topic').value,
    asof = $('asof').value || today();
  notify('正在按发布日期重建样本…');
  $('view').replaceChildren();
  $('answer').replaceChildren();
  $('rerank').checked = false;
  $('save').disabled = true;
  const next = await api(`/api/research/${encodeURIComponent(slug)}?asof=${asof}`);
  if (n !== serial) return;
  report = next;
  const refCode=slug.match(/^company-(\d{6})$/)?.[1]
  $('backLab').href=refCode?'/terminal.html?tab=company&code='+refCode+'&asof='+report.asof:'/terminal.html';
  estimates = null;
  refs = [];
  index = Math.max(
    0,
    report.rows.findIndex((r) => r.key === 'profit' && r.n),
  );
  const docs = report.documents;
  $('company').textContent = docs.find((d) => d.company)?.company || slug;
  $('meta').textContent =
    `${slug === 'case-moutai' ? '600519 / 历史摘编' : slug}   ·   ${docs.length} 份材料   ·   排除 ${report.future} 份未来材料`;
  $('scope').textContent =
    slug === 'case-moutai'
      ? '案例材料为表格转录和观点转述。点击数字核对摘编与原始链接。将日期设为 2026-04-16 可回到年报披露前。'
      : '按材料发布日期回看。每家机构每个财年、指标只取一份，披露当天及之后的预测不参与预期差。';
  $('warnings').innerHTML = report.warnings.map((w) => `<div class="warn">${esc(w)}</div>`).join('');
  history.replaceState(null, '', `?topic=${encodeURIComponent(slug)}&asof=${report.asof}`);
  $('save').disabled = false;
  notify();
  render();
}
function chart(row) {
  if (!row) return '<p>等待可比的年度数据。</p>';
  const values = [...row.entries, ...(row.actual ? [row.actual] : [])];
  const max = Math.max(...values.map((v) => Math.abs(v.value)), 1);
  return `<small>${row.year} ${row.label} / ${row.unit}</small>
    <div class="big ${row.surprise < 0 ? 'negative' : ''}">${row.surprise != null ? pct(row.surprise) : num(row.median ?? row.actual?.value)}</div>
    <p>${row.surprise != null ? '实际值相对样本中位数' : row.n ? '样本中位数' : '披露值'} · ${row.n} 家</p>
    ${values
      .map(
        (
          v,
        ) => `<div class="row">${cite(v, v === row.actual ? '实际披露' : v.broker)}<b>${num(v.value)}</b></div>
      <div class="bar ${v === row.actual ? 'actual' : ''}"><b style="width:${(100 * Math.abs(v.value)) / max}%"></b></div>`,
      )
      .join('')}
    <p>条长按绝对值。${row.cutoff ? '首次披露 ' + row.cutoff : '按所选日期截取'}。</p>`;
}
function signals() {
  const labels = { risk: '风险', driver: '经营假设', catalyst: '催化剂', test: '验证条件' };
  const items = [];
  for (const d of report.documents) {
    const seen = new Set();
    for (const f of d.facts) {
      if (!labels[f.key] || seen.has(f.quote)) continue;
      seen.add(f.quote);
      items.push(
        `<div class="item"><small>${labels[f.key]} · ${cite({ ...f, id: d.id }, d.title)}</small>${esc(f.quote)}</div>`,
      );
    }
  }
  return items.slice(0, 6).join('') || '<p>暂无匹配段落，可导入调研纪要或研报。</p>';
}
function summary() {
  return `<div class="grid"><div><article><small>01 &nbsp; / &nbsp; 研究员简报</small>
    ${report.agenda
      .map(
        (a) => `<div class="item"><h3>${esc(a.title)}</h3><p>${esc(a.detail)}</p>
    <div class="action">核查建议 · ${esc(a.action)}</div>${links(a.refs)}</div>`,
      )
      .join('')}
    </article>${jump('thesis', '写下论点与反证条件')}</div>
    <div><article>${chart(report.rows[index])}${jump('numbers', '对照预测与实际')}</article>
    <article><h2>假设与风险</h2>${signals()}</article></div></div>`;
}
function numbers() {
  const rows = report.rows;
  if (!rows.length)
    return '<article>缺少可比数据，请检查年份、预测标记、单位、来源类型和发布日期。</article>';
  const r = rows[index];
  return `<article><h2>按财年核对</h2><p>点击指标查看各机构的预测、修订和出处。偏差 = 实际值 ÷ 样本中位数 − 1，分母非正时留空。目标价区间取中点。</p>
    ${table(
      ['财年 / 指标', '单位', '家数', '最低', '中位数', '最高', '实际值', '偏差'],
      rows.map((x, i) => [
        `<button class="link" data-index="${i}">${i === index ? '● ' : ''}${x.year} ${x.label}</button>`,
        x.unit,
        x.n,
        num(x.low),
        num(x.median),
        num(x.high),
        cite(x.actual, num(x.actual?.value)),
        diff(x.surprise),
      ]),
    )}
    </article>${quarterTable()}<article id="detail"><h2>${r.year} ${r.label} · ${r.unit}</h2>
    <p>样本截止于 ${r.cutoff ? r.cutoff + ' 之前' : report.asof + ' 当日'}。橙色表示距基准日超过 180 天，修订相对库内上一次同机构预测。</p>
    ${r.issues.map((x) => `<p class="warn">${esc(x)}</p>`).join('')}
    ${
      r.n
        ? table(
            ['机构', '日期', '距基准日', '前次预测', '本次预测', '修订', '实际相对预测'],
            r.entries.map((e) => [
              esc(e.broker),
              e.date,
              `<span class="${e.age > 180 ? 'negative' : ''}">${e.age} 天</span>`,
              cite(e.previous, num(e.previous?.value)),
              cite(e, num(e.value)),
              diff(e.revision),
              diff(e.surprise),
            ]),
          )
        : '<p>暂无同口径预测。</p>'
    }
    ${r.entries
      .map(
        (e) => `<div class="item">${cite(e)} &nbsp; ${esc(e.heading || '')} ${esc(e.quote)}
    ${e.previous ? `<p>对照 ${cite(e.previous)} · ${esc(e.previous.quote)}</p>` : ''}</div>`,
      )
      .join('')}
    </article>`;
}
function model() {
  const choices = report.rows.filter((r) => r.key === 'eps' && r.median > 0);
  const e = choices[0];
  const start = estimates || { eps: e?.median || '', pe: '', price: '' };
  return `<article><h2>价格隐含了怎样的盈利要求？</h2>
    <p>按每股收益 × 市盈率推演。股价和倍数由你输入，九格情景按两个变量各上下浮动 10% 计算。适用于盈利为正且股本口径可比的情形。</p>
    ${e ? `<p>可载入样本 EPS 中位数 &nbsp; ${choices.map((v) => `<button data-eps="${v.median}">${v.year}E · ${num(v.median)} 元</button>`).join(' ')}</p>` : ''}
    <form id="valuation" class="pair">${[
      ['eps', '基准 EPS（元）'],
      ['pe', '假设市盈率（倍）'],
      ['price', '对照股价（元，选填）'],
    ]
      .map(
        ([k, l]) =>
          `<label>${l}<input type="number" name="${k}" min="0" step="any" value="${esc(start[k])}"></label>`,
      )
      .join('')}</form>
    <div id="matrix"></div></article>`;
}
function valuation() {
  estimates = dataOf($('valuation'));
  const [e, p, s] = ['eps', 'pe', 'price'].map((k) => Number(estimates[k]));
  const v = [0.9, 1, 1.1];
  $('matrix').innerHTML =
    e > 0 && p > 0
      ? `<p class="action">基准情景 ${num(e * p)} 元。${s > 0 ? `对照价隐含 EPS ${num(s / p)} 元，比基准高低 ${diff(100 * (s / p / e - 1))}，对应市盈率 ${num(s / e)} 倍。` : ''}</p>
    ${table(
      ['EPS / PE', ...v.map((x) => num(x * p) + ' 倍')],
      v.map((y) => [num(y * e) + ' 元', ...v.map((x) => num(x * y * e * p) + ' 元')]),
    )}`
      : '<p>请输入正的每股收益及估值倍数。</p>';
}
function thesis() {
  return `<div class="grid"><article><h2>跟踪中的论点</h2>
  <p>保留原判。只有公司披露的同年实际值可以触发反证，预测仅作参照。</p>
  ${
    report.checks
      .map(
        (
          c,
        ) => `<div class="item"><small>${c.created} 建立 · ${c.due} 复核${c.retrospective ? ' · 事后复盘' : ''}</small><h3>${esc(c.claim)}</h3>
  <p>反方解释 · ${esc(c.counter)}</p>${c.year} 年${report.fields[c.key][0]} ${esc(c.op)} ${c.limit} ${report.fields[c.key][1]}
  <p>预测 ${num(c.median)} · 实际 ${cite(c.actual, num(c.actual?.value))} · <strong>${c.state}</strong></p>
  <div class="action">${esc(c.next)}</div></div>`,
      )
      .join('') || '<p>当前时点没有已记录的论点。</p>'
  }</article>
  <article><h2>新增验证条件</h2>
  <form id="rule"><label>我的论点<input required name="claim" maxlength="320" placeholder="例如，销量增长能抵消费用压力"></label>
  <label>反方解释<input required name="counter" maxlength="320" placeholder="例如，渠道补库掩盖了终端疲弱"></label>
  <div class="pair"><label>财年<input required name="year" pattern="20[0-9]{2}" value="${today().slice(0, 4)}"></label>
  <label>指标<select name="key">${Object.entries(report.fields)
    .filter(([k]) => !['target', 'pe'].includes(k))
    .map(([k, f]) => `<option value="${k}">${f[0]} · ${f[1]}</option>`)
    .join('')}</select></label>
  <label>触发条件<select name="op"><option value="<">低于</option><option value=">">高于</option></select></label>
  <label>阈值<input type="number" step="any" required name="limit"></label></div>
  <label>下一步核查<input required name="next" maxlength="320" placeholder="向渠道核对库存周转天数"></label>
  <label>复核日<input type="date" name="due" required></label>
  <output></output><button class="primary">按今日日期记录</button></form></article></div>`;
}
function sources() {
  return `<article><h2>材料与提取结果</h2><p>点开标题查看保存的正文与链接。摘编案例仅对照转录文本，需回到原始文件核查。</p>
    ${report.documents
      .map(
        (d) => `<div class="item"><small>${d.date} · ${kind[d.kind]} · ${d.pdf ? 'PDF' : '文本'}</small>
    <h3>${cite(d, d.title)}</h3><details><summary>${d.facts.length} 条候选信息</summary>
    ${d.facts.map((f) => `<p>${cite({ ...f, id: d.id }, report.fields[f.key]?.[0] || { driver: '假设', risk: '风险', test: '验证', rating: '评级', catalyst: '催化剂' }[f.key])} · ${esc(f.heading || '')} ${esc(f.quote)}</p>`).join('')}
    </details></div>`,
      )
      .join('')}</article>`;
}
function render() {
  document
    .querySelectorAll('#tabs button')
    .forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.tab === tab)));
  $('view').innerHTML = { summary, numbers, thesis, model, sources }[tab]();
  if (tab === 'model') {
    $('valuation').oninput = valuation;
    $('valuation').onsubmit = (e) => e.preventDefault();
    valuation();
  }
}

async function inspect(ref) {
  const d = await api(`/api/research/${report.topic_slug}/source/${ref.id}?asof=${report.asof}`);
  const quote = ref.quote || ref.cited_string || '';
  const page = ref.page || ref.page_number;
  const doc = report.documents.find((d) => d.id === ref.id);
  const text = page ? d.body.split('\f')[page - 1] || '' : d.body;
  const i = quote ? text.indexOf(quote) : -1;
  const content =
    i < 0
      ? esc(text)
      : esc(text.slice(0, i)) + '<mark>' + esc(quote) + '</mark>' + esc(text.slice(i + quote.length));
  $('original').innerHTML =
    `<h3>${esc(d.title)}</h3><small>${(doc?.pdf || doc?.annual_digest) && page ? 'PDF 第 ' + page + ' 页 · ' : ''}SHA-256 · ${ref.id.slice(0, 16)}…</small>
    ${doc?.annual_digest ? '<p>年报摘录 · 原件 SHA-256 ' + esc(doc.annual_digest) + '</p>' : ''}
    ${/^https?:\/\//i.test(d.source) ? `<a target="_blank" rel="noopener noreferrer" href="${esc(doc?.annual_digest && page ? d.source.split('#')[0] + '#page=' + page : d.source)}">打开原始链接 ↗</a>` : ''}
    <pre>${content}</pre>`;
  $('source').showModal();
  $('original').querySelector('mark')?.scrollIntoView({ block: 'center' });
}
function save() {
  const ids = report.documents.map((d) => d.id);
  const ref = (f) => (f ? '[S' + (ids.indexOf(f.id) + 1) + ']' : '');
  const lines = [
    `# ${$('company').textContent} · ${report.asof}`,
    '按材料发布日期重建，仅代表本地样本。披露当天及之后的预测排除在外。目标价区间按中点。偏差 = 实际 / 预测 − 1。',
    ...report.warnings,
    '## 核心判断与待核查事项',
  ];
  for (const a of report.agenda)
    lines.push(
      '### ' + a.title,
      a.detail + ' ' + [...new Set(a.refs.map(ref))].join(' '),
      '下一步 · ' + a.action,
    );
  lines.push('## 逐项复核');
  for (const r of report.rows) {
    lines.push(
      `### ${r.year} ${r.label}（${r.unit}）`,
      `样本 ${r.n} 家 · 中位数 ${num(r.median)} · 实际 ${num(r.actual?.value)} ${ref(r.actual)} · 偏差 ${pct(r.surprise)}`,
      ...r.issues,
    );
    for (const e of r.entries)
      lines.push(
        `- ${e.broker} ${e.date} 预测 ${num(e.value)} ${ref(e)}，前值 ${num(e.previous?.value)} ${ref(e.previous)}，变动 ${pct(e.revision)}`,
      );
  }
  if (estimates?.eps > 0 && estimates.pe > 0)
    lines.push(
      '## 自设估值情景',
      `EPS ${estimates.eps} × PE ${estimates.pe} = ${num(estimates.eps * estimates.pe)} 元。对照价 ${estimates.price || '未填写'}。`,
    );
  lines.push('## 论点与反证');
  for (const c of report.checks)
    lines.push(
      `- ${c.claim}（${c.state}）· ${c.year} ${report.fields[c.key].join('/')} ${c.op} ${c.limit} ${ref(c.actual)}。反方解释 · ${c.counter}。${c.due} 核查 · ${c.next}`,
    );
  if (report.insights.some((r) => r.category === 'quarters')) {
    lines.push('## 分季核对');
    for (const item of report.insights.filter((r) => r.category === 'quarters'))
      lines.push(item.text + ' ' + item.refs.map((f) => ref(f) + ' p.' + f.page).join(' '));
  }
  lines.push('## 证据索引');
  for (const d of report.documents)
    lines.push(
      `- ${ref(d)} ${d.date} ${d.title} · ${d.path} · ${d.source} · SHA-256 ${d.id}${d.annual_digest ? ' · 原 PDF SHA-256 ' + d.annual_digest : ''}`,
    );
  const blob = new Blob([lines.join('\n\n')], { type: 'text/markdown;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${report.topic_slug}-${report.asof}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
let previewToken,
  previewVersion = 0;
function mode() {
  const f = $('import').elements,
    annual = f.kind.value === 'annual';
  previewToken = null;
  ++previewVersion;
  $('preview').replaceChildren();
  $('import').querySelector('button').textContent = annual ? '提取并核对年报' : '保存并更新研究';
  f.mode.options[0].disabled = annual;
  if (annual && f.mode.value === 'text') f.mode.value = 'pdf';
  f.mode.options[2].text = annual ? '公告 PDF 直链' : '网页正文';
  const m = f.mode.value;
  $('plain').hidden = m !== 'text';
  f.text.required = m === 'text';
  $('pdf').hidden = m !== 'pdf';
  f.pdf.required = m === 'pdf';
  $('url').hidden = m === 'pdf';
  f.source.required = m === 'url';
  $('broker').hidden = f.kind.value !== 'broker';
  f.broker.required = !$('broker').hidden;
  f.source.disabled = m === 'pdf';
  f.title.parentElement.hidden = annual;
  f.title.required = !annual;
  $('annualHelp').hidden = !annual;
  $('normalHelp').hidden = annual;
}
async function annualImport(form, data, input) {
  const out = form.querySelector('output');
  if (previewToken) {
    const token = previewToken;
    mode();
    return api('/api/annual/confirm', { token });
  }
  const version = previewVersion;
  const body = new FormData();
  for (const key of ['topic_slug', 'report_date', 'company']) body.append(key, input[key]);
  if (data.mode === 'pdf') body.append('pdf', data.pdf);
  else body.append('url', data.source);
  const result = await api('/api/annual/preview', body);
  if (version !== previewVersion) throw Error('输入已变动，请重新提取。');
  const { metrics, token, annual_digest } = result;
  previewToken = token;
  $('preview').innerHTML =
    `<h3>${esc(data.company)} · ${metrics[0].year} 年报</h3><p>从 ${esc(input.report_date)} 起可见。请核对报告、页码及单位。</p>
  ${table(
    ['指标', '本期', '单位', '页码', '四季合计'],
    metrics.map((f) => [
      esc(f.label),
      num(f.value),
      esc(f.unit),
      f.page,
      f.quarters ? '已核平' : f.key === 'eps' ? '不适用' : '未核对',
    ]),
  )}
  <details><summary>展开摘录和 PDF 指纹</summary><p>SHA-256 · ${esc(annual_digest)}</p>
  ${metrics
    .flatMap((f) => [f, f.quarters, f.explanation].filter(Boolean))
    .map((f) => `<p>第 ${f.page} 页 · ${esc(f.quote)}</p>`)
    .join('')}</details>
  <p>仅保留以上财务摘录和文件指纹。未识别项目留空。请保留本地原件。</p>`;
  form.querySelector('button').textContent = '确认入库';
  out.textContent = '';
  form.querySelector('button').scrollIntoView({ block: 'nearest' });
}
function quarterTable() {
  const items = report.insights.filter((r) => r.category === 'quarters');
  if (!items.length) return '';
  return `<article><h2>分季兑现 · 亿元</h2><p>每行已与全年数核对。下行显示相对上年同季的增速，基数非正时留空。所有季度均在年报披露后可见。</p>${table(
    ['年报 / 指标', 'Q1', 'Q2', 'Q3', 'Q4'],
    items.map((r) => [
      cite(r.refs[0], r.year + ' ' + r.label),
      ...r.values.map((v, i) => num(v) + (r.changes.length ? '<br>' + diff(r.changes[i]) : '')),
    ]),
  )}${items
    .filter((r) => r.factors)
    .map(
      (r) =>
        `<details><summary>${r.year} 年归母净利润同比拆解 · 亿元</summary>${table(
          ['季度', '合计变动', '收入贡献', '净利率贡献'],
          r.factors.map((f, i) => ['Q' + (i + 1), num(f.delta), num(f.scale), num(f.margin)]),
        )}${links(r.refs)}</details>`,
    )
    .join('')}</article>`;
}

function openForm() {
  const f = $('import').elements;
  const ticker = report?.topic_slug.match(/^company-(\d{6})$/)?.[1];
  f.ticker.value = ticker || '';
  f.company.value = ticker ? report.documents.find((d) => d.company)?.company || (params.get('ticker')===ticker?params.get('name'):'') || '' : '';
  f.report_date.max = today();
  f.report_date.value = f.kind.value === 'annual' ? '' : today();
  mode();
  $('upload').showModal();
}
async function submit(form) {
  const data = dataOf(form);
  if (form.id === 'ask') {
    const topic = report.topic_slug,
      n = serial;
    const rerank = $('rerank').checked;
    $('rerank').checked = false;
    const result = await api('/api/query', {
      ...data,
      topic_slug: topic,
      asof: report.asof,
      rerank,
    });
    if (n !== serial) return;
    $('answer').innerHTML =
      `<small>${{ reranked: '模型重排', 'local-fallback': '模型不可用，已用本地检索', local: '本地检索' }[result.llm_mode]}</small>` +
      (result.calculations || [])
        .map((c) => '<div class="item"><strong>' + esc(c.text) + '</strong>' + links(c.refs) + '</div>')
        .join('') +
      (result.citations
        .map(
          (c) =>
            `<div class="item">${cite(c, c.title + ' · ' + c.date)}<div>${esc(c.cited_string)}</div></div>`,
        )
        .join('') || esc(result.query_answer));
  } else if (form.id === 'rule') {
    await api(`/api/research/${report.topic_slug}/rules`, { ...data, limit: Number(data.limit) });
    $('asof').value = today();
    await refresh();
  } else if (form.id === 'import') {
    const topic_slug = 'company-' + data.ticker;
    const input = {
      topic_slug,
      title: data.title,
      kind: data.kind,
      company: data.company,
      report_date: data.report_date,
      broker: data.kind === 'broker' ? data.broker : '',
      question: '归母净利润、每股收益、目标价与风险',
    };
    let result;
    if (data.kind === 'annual') {
      result = await annualImport(form, data, input);
      if (!result) return;
    } else if (data.mode === 'pdf') {
      const body = new FormData();
      for (const [key, value] of Object.entries(input)) body.append(key, value);
      body.append('pdf', data.pdf);
      result = await api('/api/upload', body);
    } else if (data.mode === 'url') result = await api('/api/ingest-url', { ...input, url: data.source });
    else result = await api('/api/ingest-text', { ...input, text: data.text, source: data.source });
    $('upload').close();
    form.reset();
    tab = 'summary';
    await init(topic_slug);
    notify(
      result.audit_failed
        ? '发现审计异常，已排除材料。请查看审计结果。'
        : result.duplicate
          ? '材料已存在，未增加样本。'
          : '已更新研究。请核对提取结果。',
    );
    const link = document.createElement('a');
    link.textContent = ' 查看审计 ↗';
    link.href = '/result/' + result.result_id;
    $('notice').append(link);
  }
}
document.addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target,
    button = form.querySelector('button');
  if (!button) return;
  const out = form.querySelector('output') || $('answer');
  out.textContent = '正在处理…';
  button.disabled = true;
  try {
    await submit(form);
    if (form.id !== 'ask') out.textContent = '';
  } catch (error) {
    out.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});
document.addEventListener('click', async (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  try {
    if (b.hasAttribute('data-close')) b.closest('dialog').close();
    if (['add', 'start'].includes(b.id)) openForm();
    if (['example', 'demo'].includes(b.id)) {
      b.disabled = true;
      notify('正在读取历史材料…');
      if (
        !Array.from($('topic').options).some((o) => o.value === 'case-moutai') ||
        (report?.topic_slug === 'case-moutai' && !report.insights.length && !report.future)
      )
        await api('/api/example', {});
      tab = 'summary';
      await init('case-moutai');
    }
    if (b.id === 'today') {
      $('asof').value = today();
      await refresh();
    }
    if (b.id === 'save') save();
    if (b.dataset.tab) {
      tab = b.dataset.tab;
      render();
      $('tabs').scrollIntoView({ block: 'nearest' });
    }
    if (b.dataset.index !== undefined) {
      index = Number(b.dataset.index);
      render();
      $('detail').scrollIntoView({ block: 'nearest' });
    }
    if (b.dataset.ref !== undefined) await inspect(refs[Number(b.dataset.ref)]);
    if (b.dataset.eps) {
      $('valuation').elements.eps.value = b.dataset.eps;
      valuation();
    }
  } catch (error) {
    notify(error.message);
  } finally {
    if (['example', 'demo'].includes(b.id)) b.disabled = false;
  }
});
$('import').oninput = (e) => {
  const f = $('import').elements;
  if (e.target === f.kind && f.kind.value === 'annual') f.report_date.value = '';
  if (f.kind.value === 'annual' && e.target === f.source) {
    const stamp = f.source.value.match(/\/(20\d\d-\d\d-\d\d)\//);
    if (stamp) f.report_date.value = stamp[1];
  }
  mode();
};
$('upload').onclose = mode;
$('topic').onchange = () => {
  tab = 'summary';
  refresh().catch((e) => notify(e.message));
};
$('asof').onchange = () => refresh().catch((e) => notify(e.message));
const params = new URLSearchParams(location.search);
init(params.get('topic'), params.get('asof')).catch((e) => notify(e.message));
