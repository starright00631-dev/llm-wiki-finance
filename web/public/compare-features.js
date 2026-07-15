/* compare-features.js — Renderers for 4 new decision-grade artifacts.
 *
 * Loaded after compare.html. Provides renderThesisDrift, renderF4AutoStrip,
 * renderFalsifiability, and renderBpqs functions that consume the artifacts
 * produced by /api/compare/:ticker.
 *
 * Anti-hallucination: every value rendered is sourced verbatim from the
 * structured extract's verbatim_quote fields — no client-side inference.
 */
(function () {
    'use strict';

    // Expose renderers to compare.html's scope (window-level).
    window.renderThesisDrift = function (a) {
        const verdictClass = {
            SWAPPED: 'signal-alert',
            DRIFTING: 'signal-alert',
            EVOLVING: 'signal-warn',
            STABLE: 'signal-ok',
        }[a.verdict] || 'signal-warn';
        let html = `
            <div style="margin-bottom: 18px;">
                <span class="artifact-signal ${verdictClass}">判定: ${escapeHtml(a.verdict)}</span>
                <span class="artifact-signal signal-warn" style="margin-left: 8px;">评级类别未变: ${a.rating_class_unchanged ? '是' : '否'}</span>
                <span class="artifact-signal signal-warn" style="margin-left: 8px;">营收漂移: ${a.revenue_drift_flag ? '触发' : '未触发'}</span>
            </div>
            <p style="font-family: var(--font-serif); color: var(--ink-2); margin: 0 0 16px;">
                <strong>判定理由：</strong>${escapeHtml(a.verdict_reason || '—')}
            </p>`;
        if (a.revenue_drift_detail) {
            const d = a.revenue_drift_detail;
            html += `
            <p style="font-family: var(--font-mono); font-size: 0.8125rem; color: var(--ink-muted); margin: 0 0 16px;">
                营收漂移明细 (${escapeHtml(d.year)}): 最早 ¥${d.earliest_value}亿 → 最新 ¥${d.latest_value}亿 (漂移 ${d.drift_pct.toFixed(1)}%)
            </p>`;
        }
        html += '<table class="matrix"><thead><tr><th>概念</th>';
        (a.brokers_chronological || []).forEach(b => {
            html += `<th>${escapeHtml(b)}</th>`;
        });
        html += '<th>轨迹</th></tr></thead><tbody>';
        (a.concept_trajectories || []).forEach(ct => {
            html += `<tr><td><strong>${escapeHtml(ct.concept)}</strong></td>`;
            (ct.per_broker_prominence || []).forEach(p => {
                const cls = {
                    STANDALONE: 'signal-alert',
                    HEADLINE: 'signal-warn',
                    DEMOTED: 'signal-warn',
                    SILENT: 'signal-ok',
                    NEW: 'signal-warn',
                    UNCLASSIFIED: '',
                }[p.prominence] || '';
                html += `<td><span class="artifact-signal ${cls}">${escapeHtml(p.prominence)}</span></td>`;
            });
            html += `<td style="font-family: var(--font-mono); font-size: 0.75rem; color: var(--ink-muted);">${escapeHtml(ct.trajectory_summary || '')}</td></tr>`;
        });
        html += '</tbody></table>';
        return html;
    };

    window.renderF4AutoStrip = function (a) {
        let html = '<div class="summary-stats">';
        const headlineRange = a.headline_tp_range || {};
        const compRange = a.comparable_tp_range || {};
        html += `<div class="stat"><div class="stat-num">¥${headlineRange.low != null ? headlineRange.low : '—'}</div><div class="stat-label">头条 TP 下限</div></div>`;
        html += `<div class="stat"><div class="stat-num">¥${headlineRange.high != null ? headlineRange.high : '—'}</div><div class="stat-label">头条 TP 上限</div></div>`;
        html += `<div class="stat"><div class="stat-num alert">¥${compRange.low != null ? compRange.low : '—'}</div><div class="stat-label">剥离后 TP 下限</div></div>`;
        html += `<div class="stat"><div class="stat-num alert">¥${compRange.high != null ? compRange.high : '—'}</div><div class="stat-label">剥离后 TP 上限</div></div>`;
        html += '</div>';

        html += '<table class="matrix"><thead><tr><th>券商</th><th>头条 TP</th><th>溢价 %</th><th>溢价催化剂</th><th>剥离后 TP</th><th>对头条 upside</th><th>对剥离 upside</th><th>判定</th></tr></thead><tbody>';
        (a.brokers_with_tp || []).forEach(b => {
            const verdictCls = {
                PREMIUM_STRIPPED: 'signal-alert',
                PREMIUM_REALIZED: 'signal-ok',
                PREMIUM_SPECULATIVE: 'signal-warn',
                NO_PREMIUM: 'signal-ok',
            }[b.verdict] || '';
            html += `<tr>
                <td><strong>${escapeHtml(b.broker)}</strong><br><span style="font-family:var(--font-mono);font-size:0.6875rem;color:var(--ink-muted);">${escapeHtml(b.report_date)}</span></td>
                <td class="num-cell">¥${b.headline_tp != null ? b.headline_tp.toFixed(2) : '—'}</td>
                <td class="num-cell ${b.premium_pct ? 'num-high' : ''}">${b.premium_pct != null ? b.premium_pct.toFixed(1) + '%' : '—'}</td>
                <td>${b.premium_catalyst ? escapeHtml(b.premium_catalyst) : '—'}</td>
                <td class="num-cell ${b.stripped_tp != null && b.headline_tp != null && b.stripped_tp < b.headline_tp ? 'num-low' : ''}">¥${b.stripped_tp != null ? b.stripped_tp.toFixed(2) : '—'}</td>
                <td class="num-cell">${b.upside_to_headline != null ? b.upside_to_headline.toFixed(1) + '%' : '—'}</td>
                <td class="num-cell">${b.upside_to_stripped != null ? b.upside_to_stripped.toFixed(1) + '%' : '—'}</td>
                <td><span class="artifact-signal ${verdictCls}">${escapeHtml(b.verdict)}</span></td>
            </tr>`;
        });
        html += '</tbody></table>';

        if (a.brokers_without_tp && a.brokers_without_tp.length) {
            html += '<div class="signals" style="margin-top: 14px;">';
            a.brokers_without_tp.forEach(b => {
                html += `<div class="signal-card warn"><strong>${escapeHtml(b.broker)}</strong> (${escapeHtml(b.report_date)}): ${escapeHtml(b.reason)}</div>`;
            });
            html += '</div>';
        }
        if (a.verdict_summary) {
            html += `<p style="font-family: var(--font-serif); color: var(--ink-2); margin-top: 16px; padding: 12px 16px; background: var(--paper); border-left: 3px solid var(--claret);">${escapeHtml(a.verdict_summary)}</p>`;
        }
        return html;
    };

    window.renderFalsifiability = function (a) {
        const summary = a.cross_broker_summary || {};
        let html = '<div class="summary-stats">';
        html += `<div class="stat"><div class="stat-num">最可证伪</div><div class="stat-label">${escapeHtml(summary.most_falsifiable || '—')}</div></div>`;
        html += `<div class="stat"><div class="stat-num">最不可证伪</div><div class="stat-label">${escapeHtml(summary.least_falsifiable || '—')}</div></div>`;
        html += `<div class="stat"><div class="stat-num">${summary.average_ratio != null ? (summary.average_ratio * 100).toFixed(1) + '%' : '—'}</div><div class="stat-label">平均可证伪比</div></div>`;
        html += '</div>';

        html += '<table class="matrix"><thead><tr><th>券商</th><th>判定</th><th>可证伪比</th><th>催化剂数</th><th>证伪条件数</th><th>硬数字数</th><th>时间约束数</th></tr></thead><tbody>';
        (a.per_broker || []).forEach(b => {
            const verdictCls = {
                FALSIFIABLE: 'signal-ok',
                PARTIALLY_FALSIFIABLE: 'signal-warn',
                UNFALSIFIABLE: 'signal-alert',
            }[b.verdict] || '';
            html += `<tr>
                <td><strong>${escapeHtml(b.broker)}</strong><br><span style="font-family:var(--font-mono);font-size:0.6875rem;color:var(--ink-muted);">${escapeHtml(b.report_date)}</span></td>
                <td><span class="artifact-signal ${verdictCls}">${escapeHtml(b.verdict)}</span></td>
                <td class="num-cell">${b.falsifiability_ratio != null ? (b.falsifiability_ratio * 100).toFixed(1) + '%' : '—'}</td>
                <td class="num-cell">${b.catalyst_count}</td>
                <td class="num-cell">${b.falsification_criteria_count}</td>
                <td class="num-cell">${b.hard_numeric_count}</td>
                <td class="num-cell">${b.time_bound_count}</td>
            </tr>`;
        });
        html += '</tbody></table>';

        if (a.red_flags && a.red_flags.length) {
            html += '<div class="signals" style="margin-top: 14px;">';
            html += '<div style="font-family: var(--font-mono); font-size: 0.6875rem; font-weight: 600; color: var(--claret); letter-spacing: 0.06em; text-transform: uppercase; margin-bottom: 8px;">红旗警示</div>';
            a.red_flags.forEach(rf => {
                html += `<div class="signal-card"><strong>⚠</strong> ${escapeHtml(rf)}</div>`;
            });
            html += '</div>';
        }
        return html;
    };

    window.renderBpqs = function (a) {
        let html = '<table class="matrix"><thead><tr><th>排名</th><th>券商</th><th>归一化得分</th><th>D1 数字</th><th>D2 时间</th><th>D4 分部</th><th>D5 方法</th><th>D6 评级</th><th>状态</th></tr></thead><tbody>';
        (a.ranking || []).forEach(r => {
            const brokerData = (a.per_broker || []).find(b => b.broker === r.broker) || {};
            const dims = brokerData.dimensions || {};
            const fmtDim = (d) => d ? `${d.score}/${d.max}` : '—';
            const statusCls = {
                verified: 'signal-ok',
                weak: 'signal-warn',
                excluded: 'signal-warn',
                'n/a': 'signal-alert',
            }[brokerData.bpqs_status] || '';
            html += `<tr>
                <td><strong>#${r.rank}</strong></td>
                <td><strong>${escapeHtml(r.broker)}</strong></td>
                <td class="num-cell num-high">${r.normalized_score.toFixed(1)}</td>
                <td class="num-cell">${fmtDim(dims.D1_numeric_grounding)}</td>
                <td class="num-cell">${fmtDim(dims.D2_time_bound_catalysts)}</td>
                <td class="num-cell">${fmtDim(dims.D4_segment_coverage)}${dims.D4_segment_coverage && dims.D4_segment_coverage.reason ? ' <span style="color:var(--ink-muted);font-size:0.6875rem;">(' + escapeHtml(dims.D4_segment_coverage.reason) + ')</span>' : ''}</td>
                <td class="num-cell">${fmtDim(dims.D5_methodology_clarity)}</td>
                <td class="num-cell">${fmtDim(dims.D6_rating_band)}</td>
                <td><span class="artifact-signal ${statusCls}">${escapeHtml(brokerData.bpqs_status || '—')}</span></td>
            </tr>`;
        });
        html += '</tbody></table>';

        if (a.dimension_winners) {
            html += '<div class="signals" style="margin-top: 14px;">';
            html += '<div style="font-family: var(--font-mono); font-size: 0.6875rem; font-weight: 600; color: var(--claret); letter-spacing: 0.06em; text-transform: uppercase; margin-bottom: 8px;">单维度冠军</div>';
            Object.entries(a.dimension_winners).forEach(([dim, broker]) => {
                html += `<div class="signal-card ok"><strong>${escapeHtml(dim)}</strong> → ${escapeHtml(broker)}</div>`;
            });
            html += '</div>';
        }
        if (a.summary) {
            html += `<p style="font-family: var(--font-serif); color: var(--ink-2); margin-top: 16px; padding: 12px 16px; background: var(--paper); border-left: 3px solid var(--forest);">${escapeHtml(a.summary)}</p>`;
        }
        return html;
    };

    // Patch escapeHtml if compare.html didn't define it globally.
    if (typeof window.escapeHtml !== 'function') {
        window.escapeHtml = function (s) {
            if (s === null || s === undefined) return '';
            return String(s).replace(/[&<>"']/g, c => ({
                '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
            })[c]);
        };
    }
})();
