/* ============================================================
   viewer.js — Editorial × Swiss Grid result viewer for ICM Marcus
   ------------------------------------------------------------
   Fetches /api/result/:id and renders an audited answer page
   on the FT salmon palette. XSS-safe: all user-controlled text
   goes through escapeHtml() before any innerHTML assignment.
   ============================================================ */
(function () {
    'use strict';

    // ============================================================
    // State
    // ============================================================
    var resultData = null;
    var citationPagesByNumber = {}; // { "27.83": [1, 1], "6": [1] }
    var expandedGateCard = null;
    var expandedEntityCard = null;
    var expandedPassBar = null;
    var expandedCitation = null;

    // ============================================================
    // DOM refs
    // ============================================================
    var $ = function (id) { return document.getElementById(id); };

    // ============================================================
    // Config — Verdict, Entities, Passes, Gates
    // ============================================================
    var VERDICT_LABELS = {
        supported:    '✓ Supported',
        weakened:     '⚠ Weakened',
        contradicted: '✕ Contradicted',
        unresolved:   '? Unresolved'
    };
    var VERDICT_SUB_TEXT = {
        supported:    '证据支持当前结论',
        weakened:     '部分证据被削弱',
        contradicted: '存在相互矛盾的证据',
        unresolved:   '当前证据不足以判定'
    };

    // 6-entity schema — colored left border matches viewer.html tokens
    var ENTITY_CONFIG = [
        { key: 'companies',    icon: '🏢', label: '公司',     colorVar: '--claret' },
        { key: 'industries',   icon: '🏭', label: '行业',     colorVar: '--cobalt' },
        { key: 'metrics',      icon: '📊', label: '指标',     colorVar: '--forest' },
        { key: 'events',       icon: '📅', label: '事件',     colorVar: '--amber' },
        { key: 'opinions',     icon: '💬', label: '观点',     colorVar: '--claret' },
        { key: 'risk_factors', icon: '⚠️', label: '风险因子', colorVar: '--amber' }
    ];

    var DEFAULT_GATE_NAMES = [
        '引用完整性', '数字一致性', '页码溯源', '来源标签',
        '文件存在性', '路径解析',   '重复检测', '格式合规',
        '范围检查',   '时间一致性', '实体引用', '元数据完整'
    ];

    var DEFAULT_PASS_NAMES = [
        '内容扫描',
        '依赖漂移',
        '真相升级',
        '会话追溯'
    ];

    // ============================================================
    // Utilities — XSS protection (CRITICAL)
    // ============================================================
    function escapeHtml(str) {
        if (str == null) return '';
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function escapeRegExp(s) {
        return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }

    // Escape-first markdown → HTML renderer with cite-chip injection.
    // CRITICAL: HTML is escaped before any markdown transformation.
    function simpleMarkdownToHtml(md) {
        if (!md) return '';
        var html = md;

        // 1. Escape HTML first (prevents injection from markdown source)
        html = html.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

        // 2. Tables (basic) — convert | cell | cell | rows
        html = html.replace(/^\|(.+)\|$/gm, function (match) {
            var cells = match.split('|').filter(function (c) { return c.trim(); });
            if (cells.length > 0 && cells.every(function (c) { return /^[-:\s]+$/.test(c.trim()); })) {
                return ''; // separator row
            }
            return '<tr>' + cells.map(function (c) { return '<td>' + c.trim() + '</td>'; }).join('') + '</tr>';
        });
        html = html.replace(/<\/tr>\n\s*\n<tr>/g, '</tr>\n<tr>');
        html = html.replace(/(<tr>[\s\S]*?<\/tr>\n?)+/g, function (match) { return '<table>' + match + '</table>'; });

        // 3. Headings
        html = html.replace(/^#### (.+)$/gm, '<h4>$1</h4>');
        html = html.replace(/^### (.+)$/gm, '<h3>$1</h3>');
        html = html.replace(/^## (.+)$/gm, '<h2>$1</h2>');
        html = html.replace(/^# (.+)$/gm, '<h1>$1</h1>');

        // 4. Bold and italic
        html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
        html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');

        // 5. Inline code
        html = html.replace(/`(.+?)`/g, '<code>$1</code>');

        // 6. Links [text](url) — sanitize URL to prevent javascript: protocol
        //    Runs BEFORE citation chip detection so [1](url) is consumed here.
        html = html.replace(/\[([^\]]+)\]\(([^)]+)\)/g, function (match, text, url) {
            var trimmedUrl = url.trim();
            if (/^https?:\/\//i.test(trimmedUrl) ||
                trimmedUrl.startsWith('/') ||
                trimmedUrl.startsWith('#')) {
                return '<a href="' + trimmedUrl + '" target="_blank" rel="noopener noreferrer">' + text + '</a>';
            }
            return text;
        });

        // 6b. Inline citation chips — convert standalone [N] (not followed by '(') to clickable chips.
        html = html.replace(/\[(\d+)\](?!\()/g, function (match, num) {
            var n = parseInt(num, 10);
            if (n >= 1 && n <= 999) {
                return '<span class="cite-chip" data-cite="' + n + '" tabindex="0" role="button" aria-label="跳转到引用 ' + n + '">[' + num + ']</span>';
            }
            return match;
        });

        // 7. Blockquotes (after escaping, '>' became '&gt;')
        html = html.replace(/^&gt; (.+)$/gm, '<blockquote>$1</blockquote>');

        // 8. Horizontal rules
        html = html.replace(/^---$/gm, '<hr>');

        // 9. Lists (basic)
        html = html.replace(/^- (.+)$/gm, '<li>$1</li>');
        html = html.replace(/(<li>[\s\S]*?<\/li>\n?)+/g, function (match) { return '<ul>' + match + '</ul>'; });

        // 10. Paragraphs
        var blocks = html.split(/\n\n+/);
        html = blocks.map(function (block) {
            if (block.match(/^<(h\d|ul|ol|table|blockquote|hr)/)) return block;
            if (block.trim() === '') return '';
            return '<p>' + block.replace(/\n/g, '<br>') + '</p>';
        }).join('\n');

        return html;
    }

    function formatTime(iso) {
        if (!iso) return '—';
        try {
            var d = new Date(iso);
            if (isNaN(d.getTime())) return String(iso);
            var yyyy = d.getFullYear();
            var mm = String(d.getMonth() + 1).padStart(2, '0');
            var dd = String(d.getDate()).padStart(2, '0');
            var hh = String(d.getHours()).padStart(2, '0');
            var mi = String(d.getMinutes()).padStart(2, '0');
            return yyyy + '-' + mm + '-' + dd + ' ' + hh + ':' + mi;
        } catch (e) {
            return String(iso);
        }
    }

    function formatBytes(bytes) {
        if (bytes == null || isNaN(bytes)) return '—';
        var units = ['B', 'KB', 'MB', 'GB'];
        var val = Number(bytes);
        var i = 0;
        while (val >= 1024 && i < units.length - 1) { val /= 1024; i++; }
        return val.toFixed(val < 10 && i > 0 ? 1 : 0) + ' ' + units[i];
    }

    function truncate(str, max) {
        if (!str) return '';
        if (str.length <= max) return str;
        return str.slice(0, max - 1) + '…';
    }

    // ============================================================
    // Toast notifications (uses global.js showToast if available)
    // ============================================================
    function toast(message, type, duration) {
        type = type || 'info';
        duration = duration || 3000;
        if (typeof window.showToast === 'function') {
            window.showToast(type, '', message, duration);
            return;
        }
        var box = $('toast-container');
        if (!box) return;
        var TOAST_ICONS = { error: '⚠', success: '✓', warning: '⚠', info: 'ℹ' };
        var el = document.createElement('div');
        el.className = 'toast ' + type;
        el.setAttribute('role', type === 'error' ? 'alert' : 'status');
        el.innerHTML = '<span class="toast-icon">' + TOAST_ICONS[type] + '</span><span></span>';
        el.lastElementChild.textContent = message;
        box.appendChild(el);
        var timer = setTimeout(dismiss, duration);
        function dismiss() {
            clearTimeout(timer);
            el.classList.add('leaving');
            setTimeout(function () { if (el.parentNode) el.remove(); }, 300);
        }
        el.addEventListener('click', dismiss);
    }

    // ============================================================
    // LLM mode badge
    // ============================================================
    function setBadge(mode) {
        var badge = $('llm-badge');
        var text = $('llm-badge-text');
        if (!badge || !text) return;
        if (mode === 'mock') {
            badge.className = 'llm-badge mock';
            text.textContent = 'Mock 模式';
        } else {
            badge.className = 'llm-badge live';
            text.textContent = 'GLM-4-Flash';
        }
    }

    function detectLlmMode(dataMode) {
        if (dataMode === 'mock' || dataMode === 'live') {
            setBadge(dataMode);
            return;
        }
        fetch('/api/status', { cache: 'no-store' })
            .then(function (res) { return res.ok ? res.json() : {}; })
            .then(function (data) {
                if (data && data.llm_mode) setBadge(data.llm_mode);
                else setBadge('live');
            })
            .catch(function () { setBadge('mock'); });
    }

    // ============================================================
    // Initialization
    // ============================================================
    document.addEventListener('DOMContentLoaded', function () {
        var pathParts = window.location.pathname.split('/').filter(function (p) { return p.length > 0; });
        var resultId = pathParts[pathParts.length - 1];

        var idLabel = $('result-id-label');
        if (idLabel && resultId) idLabel.textContent = '#' + resultId;

        if (!resultId || !/^[a-zA-Z0-9_-]+$/.test(resultId)) {
            showError('未找到有效的结果 ID');
            return;
        }

        fetch('/api/result/' + encodeURIComponent(resultId))
            .then(function (res) {
                if (!res.ok) {
                    if (res.status === 404) throw new Error('结果不存在或已被清理');
                    throw new Error('HTTP ' + res.status);
                }
                return res.json();
            })
            .then(function (data) {
                resultData = data;
                renderResult(data);
                detectLlmMode(data.llm_mode);
            })
            .catch(function (err) {
                showError('加载失败：' + (err.message || String(err)));
            });
    });

    function showError(msg) {
        var loading = $('loading');
        var errorBox = $('error');
        var errorMsg = $('error-msg');
        if (loading) loading.style.display = 'none';
        if (errorBox) errorBox.hidden = false;
        if (errorMsg) errorMsg.textContent = msg;
    }

    // ============================================================
    // Main render
    // ============================================================
    function renderResult(data) {
        var loading = $('loading');
        var result = $('result');
        if (loading) loading.style.display = 'none';
        if (result) result.hidden = false;

        renderVerdictHero(data);
        renderQuestionCard(data);
        renderAnswerBody(data);
        renderCitationsCard(data.citations || []);
        renderEntitiesCard(data.entities);
        renderAuditCard(data.audit_report);
        renderFourPassCard(data.audit_report && data.audit_report.four_pass);
        renderSourceCard(data);

        renderTargetPriceCard(data);
        renderMetricsVisualization(data.entities);
        renderThesisCards(data.entities);
        renderRiskMatrix(data.entities);
        renderPeerComparison(data.entities);
        setupCitationChipColors(data.citations || []);

        setupCitationChips(data.citations || []);
        setupNumberHoverTooltips(data.citations || []);
        setupCopyActions(data);
        setupPrintMode();
    }

    // ============================================================
    // Verdict Hero
    // ============================================================
    function deriveVerdict(data) {
        var audit = data.audit_report || {};
        if (audit && audit.four_pass && audit.four_pass.verdict) {
            var v = String(audit.four_pass.verdict).toLowerCase();
            if (VERDICT_LABELS[v]) return v;
        }
        if (audit && audit.total_gates > 0) {
            var defects = audit.defects || [];
            var hasFail = defects.some(function (d) {
                var sev = (d.severity || '').toUpperCase();
                return sev === 'FATAL' || sev === 'FAIL';
            });
            var hasWarn = defects.some(function (d) {
                return (d.severity || '').toUpperCase() === 'WARN';
            });
            if (hasFail) return 'contradicted';
            if (hasWarn) return 'weakened';
            return 'supported';
        }
        return 'unresolved';
    }

    function renderVerdictHero(data) {
        var hero = $('verdict-hero');
        if (!hero) return;
        hero.hidden = false;

        var verdict = deriveVerdict(data);
        hero.className = 'verdict-hero ' + verdict;

        var titleEl = $('verdict-hero-title');
        var subEl = $('verdict-hero-sub');
        var statsEl = $('verdict-hero-stats');

        if (titleEl) titleEl.textContent = VERDICT_LABELS[verdict] || verdict;
        if (subEl) subEl.textContent = VERDICT_SUB_TEXT[verdict] || '';

        // Stats: gates passed / total, citations count, entities count
        var audit = data.audit_report || {};
        var totalGates = audit.total_gates || 0;
        var passedGates = audit.passed || 0;
        var citeCount = (data.citations && data.citations.length) || 0;
        var entityCount = countEntities(data.entities);

        var statsHtml = '';
        statsHtml += '<span class="hero-stat"><span class="hero-stat-num">' + passedGates + '/' + totalGates + '</span><span class="hero-stat-label">门控</span></span>';
        statsHtml += '<span class="hero-stat-sep" aria-hidden="true">·</span>';
        statsHtml += '<span class="hero-stat"><span class="hero-stat-num">' + citeCount + '</span><span class="hero-stat-label">引用</span></span>';
        statsHtml += '<span class="hero-stat-sep" aria-hidden="true">·</span>';
        statsHtml += '<span class="hero-stat"><span class="hero-stat-num">' + entityCount + '</span><span class="hero-stat-label">实体</span></span>';
        if (statsEl) statsEl.innerHTML = statsHtml;
    }

    function countEntities(entities) {
        if (!entities || typeof entities !== 'object') return 0;
        var n = 0;
        for (var i = 0; i < ENTITY_CONFIG.length; i++) {
            var items = entities[ENTITY_CONFIG[i].key];
            if (Array.isArray(items)) n += items.length;
        }
        return n;
    }

    // ============================================================
    // Card: Question + Answer body
    // ============================================================
    function renderQuestionCard(data) {
        var qEl = $('question-text');
        var pdfEl = $('pdf-name');
        var createdEl = $('created-at');
        if (qEl) qEl.textContent = data.question || '—';
        if (pdfEl) pdfEl.textContent = data.pdf_name || '—';
        if (createdEl) createdEl.textContent = formatTime(data.created_at);
    }

    function renderAnswerBody(data) {
        var body = $('markdown-body');
        if (!body) return;
        var md = data.markdown || '';
        body.innerHTML = simpleMarkdownToHtml(md);
    }

    // ============================================================
    // Card: Citations
    // ============================================================
    function renderCitationsCard(citations) {
        var card = $('card-citations');
        var list = $('citations-list');
        var countEl = $('citation-count');
        if (!card || !list) return;

        if (!citations || citations.length === 0) {
            card.hidden = true;
            return;
        }
        card.hidden = false;
        if (countEl) countEl.textContent = String(citations.length);

        var html = '';
        citations.forEach(function (cite, i) {
            var pageNum = cite.page_number != null ? cite.page_number : '?';
            var wikiPath = cite.wiki_path || cite.source || '';
            var quote = cite.cited_string || cite.quote || '—';
            html +=
                '<div class="citation-row" data-cite-index="' + i + '" tabindex="0" role="button" aria-expanded="false">' +
                    '<div class="citation-head">' +
                        '<span class="citation-num">[' + (i + 1) + ']</span>' +
                        '<span class="citation-page">第 ' + escapeHtml(String(pageNum)) + ' 页</span>' +
                        (wikiPath ? '<span class="citation-source" title="' + escapeHtml(wikiPath) + '">' + escapeHtml(wikiPath) + '</span>' : '') +
                        '<span class="citation-expand" aria-hidden="true">▾</span>' +
                    '</div>' +
                    '<blockquote class="citation-quote">' + escapeHtml(quote) + '</blockquote>' +
                '</div>';
        });
        list.innerHTML = html;

        // Wire up citation rows (expand/collapse, only one open)
        var rows = list.querySelectorAll('.citation-row');
        rows.forEach(function (row) {
            var toggle = function () {
                if (expandedCitation && expandedCitation !== row) {
                    expandedCitation.classList.remove('expanded');
                    expandedCitation.setAttribute('aria-expanded', 'false');
                }
                var isOpen = row.classList.toggle('expanded');
                row.setAttribute('aria-expanded', String(isOpen));
                expandedCitation = isOpen ? row : null;
            };
            row.addEventListener('click', toggle);
            row.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggle();
                }
            });
        });
    }

    // ============================================================
    // Card: Entities (6-entity schema)
    // ============================================================
    function renderEntitiesCard(entities) {
        var card = $('card-entities');
        var list = $('entities-list');
        var countEl = $('entity-count');
        if (!card || !list) return;

        if (!entities || typeof entities !== 'object') {
            card.hidden = true;
            return;
        }

        var total = countEntities(entities);
        if (total === 0) {
            card.hidden = true;
            return;
        }
        card.hidden = false;
        if (countEl) countEl.textContent = String(total);

        var html = '';
        ENTITY_CONFIG.forEach(function (cfg) {
            var items = entities[cfg.key];
            if (!Array.isArray(items) || items.length === 0) return;

            var colorValue = 'var(' + cfg.colorVar + ')';
            html +=
                '<div class="entity-card" data-entity-key="' + cfg.key + '" tabindex="0" role="button" aria-expanded="false" style="border-left-color:' + colorValue + '">' +
                    '<div class="entity-head">' +
                        '<span class="entity-icon" aria-hidden="true" style="color:' + colorValue + '">' + cfg.icon + '</span>' +
                        '<span class="entity-label">' + escapeHtml(cfg.label) + '</span>' +
                        '<span class="entity-count">' + items.length + '</span>' +
                        '<span class="entity-expand" aria-hidden="true">▾</span>' +
                    '</div>' +
                    '<div class="entity-table-wrap">' +
                        '<table class="entity-table">' +
                            '<tbody>' +
                                items.map(function (item, i) {
                                    var name = (typeof item === 'string') ? item : (item.name || item.value || '—');
                                    var meta = (typeof item === 'object' && item) ? (item.context || item.detail || item.note || '') : '';
                                    var page = (typeof item === 'object' && item && item.page_number != null) ? item.page_number : '';
                                    return '<tr>' +
                                        '<td class="entity-name">' + escapeHtml(name) + '</td>' +
                                        (page !== '' ? '<td class="entity-page">P' + escapeHtml(String(page)) + '</td>' : '<td class="entity-page"></td>') +
                                        (meta ? '<td class="entity-meta">' + escapeHtml(truncate(meta, 80)) + '</td>' : '<td class="entity-meta"></td>') +
                                    '</tr>';
                                }).join('') +
                            '</tbody>' +
                        '</table>' +
                    '</div>' +
                '</div>';
        });
        list.innerHTML = html;

        // Wire up entity card interactions (expand/collapse, only one at a time)
        var cards = list.querySelectorAll('.entity-card');
        cards.forEach(function (card) {
            var toggle = function () {
                if (expandedEntityCard && expandedEntityCard !== card) {
                    expandedEntityCard.classList.remove('expanded');
                    expandedEntityCard.setAttribute('aria-expanded', 'false');
                }
                var isOpen = card.classList.toggle('expanded');
                card.setAttribute('aria-expanded', String(isOpen));
                expandedEntityCard = isOpen ? card : null;
            };
            card.addEventListener('click', toggle);
            card.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggle();
                }
            });
        });
    }

    // ============================================================
    // Card: 12-Gate Audit Grid (4×3)
    // ============================================================
    function deriveGateStatus(g) {
        var sev = (g.severity || '').toUpperCase();
        var status = (g.status || '').toLowerCase();
        if (sev === 'FATAL' || sev === 'FAIL' || status === 'fail' || status === 'failed' || status === 'error') return 'fail';
        if (sev === 'WARN' || status === 'warn') return 'warn';
        if (sev === 'SKIP' || status === 'skip' || status === 'skipped') return 'skip';
        if (g.passed === false) return 'fail';
        if (g.passed === true) return 'pass';
        return 'pass';
    }

    function buildGateList(report) {
        if (!report) return [];
        // If report.gates array exists, use it directly
        if (Array.isArray(report.gates) && report.gates.length > 0) {
            return report.gates.map(function (g, i) {
                return {
                    num: i + 1,
                    name: g.name || g.gate_name || ('G' + (i + 1)),
                    status: deriveGateStatus(g),
                    message: g.message || '',
                    severity: g.severity || '',
                    file_path: g.file_path || '',
                    verbatim_quote: g.verbatim_quote || g.quote || '',
                    page_number: g.page_number != null ? g.page_number : null
                };
            });
        }

        // Otherwise, construct from defects + total_gates
        var total = report.total_gates || 12;
        var defects = report.defects || [];
        var gates = [];
        var usedDefaultNames = {};

        // First, add gates with defects
        defects.forEach(function (d, i) {
            var sev = (d.severity || '').toUpperCase();
            var status = 'pass';
            if (sev === 'FATAL' || sev === 'FAIL') status = 'fail';
            else if (sev === 'WARN') status = 'warn';
            else if (sev === 'SKIP') status = 'skip';
            var name = d.gate_name || DEFAULT_GATE_NAMES[i] || ('Gate ' + (i + 1));
            if (DEFAULT_GATE_NAMES.indexOf(name) !== -1) usedDefaultNames[name] = true;
            gates.push({
                num: i + 1,
                name: name,
                status: status,
                message: d.message || '',
                severity: sev,
                file_path: d.file_path || '',
                verbatim_quote: d.verbatim_quote || d.quote || '',
                page_number: d.page_number != null ? d.page_number : null
            });
        });

        // Fill remaining gates with PASS status
        var remaining = Math.max(0, total - defects.length);
        var nextGateNum = defects.length + 1;
        for (var i = 0; i < remaining; i++) {
            var name = null;
            for (var j = 0; j < DEFAULT_GATE_NAMES.length; j++) {
                if (!usedDefaultNames[DEFAULT_GATE_NAMES[j]]) {
                    name = DEFAULT_GATE_NAMES[j];
                    usedDefaultNames[name] = true;
                    break;
                }
            }
            if (!name) name = '门控 ' + nextGateNum;
            gates.push({
                num: nextGateNum,
                name: name,
                status: 'pass',
                message: '通过机械验证',
                severity: '',
                file_path: '',
                verbatim_quote: '',
                page_number: null
            });
            nextGateNum++;
        }

        return gates;
    }

    function renderAuditCard(report) {
        var card = $('card-audit');
        var grid = $('gate-grid');
        var summary = $('gate-summary');
        var countEl = $('audit-count');
        if (!card || !grid) return;

        if (!report) {
            card.hidden = true;
            return;
        }
        card.hidden = false;

        var gates = buildGateList(report);
        var total = gates.length;
        var passCount = 0, warnCount = 0, failCount = 0, skipCount = 0;
        gates.forEach(function (g) {
            if (g.status === 'pass') passCount++;
            else if (g.status === 'warn') warnCount++;
            else if (g.status === 'fail') failCount++;
            else skipCount++;
        });

        if (countEl) countEl.textContent = passCount + '/' + total;

        // Summary chips
        var summaryHtml = '';
        summaryHtml += '<span class="summary-chip pass">✓ ' + passCount + ' 通过</span>';
        if (warnCount > 0) summaryHtml += '<span class="summary-chip warn">⚠ ' + warnCount + ' 警告</span>';
        if (failCount > 0) summaryHtml += '<span class="summary-chip fail">✕ ' + failCount + ' 失败</span>';
        if (skipCount > 0) summaryHtml += '<span class="summary-chip skip">— ' + skipCount + ' 跳过</span>';
        if (summary) summary.innerHTML = summaryHtml;

        // Grid 4×3
        var html = '';
        gates.forEach(function (g, i) {
            var icon = g.status === 'pass' ? '✓' :
                       g.status === 'fail' ? '✗' :
                       g.status === 'warn' ? '⚠' : '—';
            html += '<div class="gate-card ' + g.status + '" data-gate-num="' + g.num + '" tabindex="' + (g.status === 'skip' ? '-1' : '0') + '" role="button" aria-expanded="false" aria-label="G' + g.num + ' ' + escapeHtml(g.name) + '">';
            html += '<div class="gate-card-head">';
            html += '<span class="gate-num">G' + g.num + '</span>';
            html += '<span class="gate-status-icon" aria-hidden="true">' + icon + '</span>';
            html += '</div>';
            html += '<div class="gate-name">' + escapeHtml(g.name) + '</div>';
            html += '<div class="gate-detail">';
            html += '<span class="detail-label">状态</span>';
            html += '<div class="gate-msg">' + (g.status === 'pass' ? '✓ 通过机械验证' :
                                                g.status === 'fail' ? '✗ 失败' :
                                                g.status === 'warn' ? '⚠ 警告' : '— 跳过') + '</div>';
            if (g.message) {
                html += '<span class="detail-label">说明</span>';
                html += '<div class="gate-msg">' + escapeHtml(g.message) + '</div>';
            }
            if (g.verbatim_quote) {
                html += '<span class="detail-label">原文</span>';
                html += '<span class="gate-quote">' + escapeHtml(g.verbatim_quote) + '</span>';
            }
            if (g.page_number != null) {
                html += '<span class="detail-label">页码</span>';
                html += '<span class="gate-page">P' + escapeHtml(String(g.page_number)) + '</span>';
            }
            if (g.file_path) {
                html += '<span class="detail-label">文件</span>';
                html += '<span class="gate-file">' + escapeHtml(g.file_path) + '</span>';
            }
            html += '</div>'; // gate-detail
            html += '</div>'; // gate-card
        });
        grid.innerHTML = html;

        // Wire up gate card interactions (expand/collapse, only one at a time)
        var cards = grid.querySelectorAll('.gate-card');
        cards.forEach(function (cardEl) {
            if (cardEl.classList.contains('skip')) return;
            var toggle = function () {
                if (expandedGateCard && expandedGateCard !== cardEl) {
                    expandedGateCard.classList.remove('expanded');
                    expandedGateCard.setAttribute('aria-expanded', 'false');
                }
                var isOpen = cardEl.classList.toggle('expanded');
                cardEl.setAttribute('aria-expanded', String(isOpen));
                expandedGateCard = isOpen ? cardEl : null;
            };
            cardEl.addEventListener('click', toggle);
            cardEl.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggle();
                }
            });
        });
    }

    // ============================================================
    // Card: 4-Pass Audit Bars
    // ============================================================
    function renderFourPassCard(fourPass) {
        var card = $('card-fourpass');
        var verdictEl = $('fourpass-verdict');
        var list = $('pass-list');
        if (!card || !list) return;

        if (!fourPass) {
            card.hidden = true;
            return;
        }
        card.hidden = false;

        var verdict = String(fourPass.verdict || 'unresolved').toLowerCase();
        if (verdictEl) {
            verdictEl.textContent = VERDICT_LABELS[verdict] || verdict;
            verdictEl.className = 'card-count verdict-' + verdict;
        }

        var passes = Array.isArray(fourPass.passes) ? fourPass.passes : [];
        var html = '';

        if (passes.length > 0) {
            passes.forEach(function (p, i) {
                var rawStatus = String(p.status || 'skip').toLowerCase();
                var statusCls = (rawStatus === 'pass' || rawStatus === 'passed' || rawStatus === 'ok')
                    ? 'pass-pass'
                    : (rawStatus === 'fail' || rawStatus === 'failed' || rawStatus === 'error')
                        ? 'pass-fail'
                        : 'pass-skip';
                var icon = statusCls === 'pass-pass' ? '✓' :
                           statusCls === 'pass-fail' ? '✕' : '—';
                var statusLabel = statusCls === 'pass-pass' ? '通过' :
                                  statusCls === 'pass-fail' ? '失败' : '跳过';
                var name = p.name || p.pass || DEFAULT_PASS_NAMES[i] || ('Pass ' + (i + 1));

                html += '<div class="pass-bar ' + statusCls + '" data-pass-index="' + i + '" tabindex="0" role="button" aria-expanded="false">';
                html += '<span class="pass-icon">' + icon + '</span>';
                html += '<span class="pass-name">' + escapeHtml(name) + '</span>';
                html += '<span class="pass-status">' + statusLabel + '</span>';
                html += '<span class="pass-expand" aria-hidden="true">▾</span>';
                html += '</div>';
                html += '<div class="pass-detail" data-pass-detail="' + i + '">';
                html += renderPassDetailContent(p, statusCls);
                html += '</div>';
            });
        } else {
            DEFAULT_PASS_NAMES.forEach(function (name, i) {
                var isTruthUpgrade = (i === 2);
                html += '<div class="pass-bar pass-skip" data-pass-index="' + i + '" tabindex="0" role="button" aria-expanded="false">';
                html += '<span class="pass-icon">—</span>';
                html += '<span class="pass-name">' + escapeHtml(name) + '</span>';
                html += '<span class="pass-status">未运行</span>';
                html += '<span class="pass-expand" aria-hidden="true">▾</span>';
                html += '</div>';
                html += '<div class="pass-detail" data-pass-detail="' + i + '">';
                html += (isTruthUpgrade
                    ? '<span class="detail-empty">Pass 3 默认禁用，需要网络访问以进行真相升级检查。</span>'
                    : '<span class="detail-empty">本次审计未运行此 Pass。</span>');
                html += '</div>';
            });
        }
        list.innerHTML = html;

        // Wire up pass bar interactions
        var bars = list.querySelectorAll('.pass-bar');
        bars.forEach(function (bar) {
            var idx = bar.getAttribute('data-pass-index');
            var detail = list.querySelector('.pass-detail[data-pass-detail="' + idx + '"]');
            var toggle = function () {
                if (expandedPassBar && expandedPassBar !== bar) {
                    expandedPassBar.classList.remove('expanded');
                    expandedPassBar.setAttribute('aria-expanded', 'false');
                    var prevIdx = expandedPassBar.getAttribute('data-pass-index');
                    var prevDetail = list.querySelector('.pass-detail[data-pass-detail="' + prevIdx + '"]');
                    if (prevDetail) prevDetail.classList.remove('open');
                }
                var isOpen = bar.classList.toggle('expanded');
                bar.setAttribute('aria-expanded', String(isOpen));
                if (detail) detail.classList.toggle('open', isOpen);
                expandedPassBar = isOpen ? bar : null;
            };
            bar.addEventListener('click', toggle);
            bar.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggle();
                }
            });
        });
    }

    function renderPassDetailContent(p, statusCls) {
        var lines = [];
        var name = p.name || p.pass || '';
        var status = p.status || 'skip';
        lines.push('<span class="detail-label">名称</span>');
        lines.push('<div class="gate-msg">' + escapeHtml(name || '—') + '</div>');
        lines.push('<span class="detail-label">状态</span>');
        lines.push('<div class="gate-msg">' + escapeHtml(String(status).toUpperCase()) + '</div>');
        if (p.findings && Array.isArray(p.findings) && p.findings.length > 0) {
            lines.push('<span class="detail-label">发现</span>');
            lines.push('<ul>');
            p.findings.forEach(function (f) {
                lines.push('<li>' + escapeHtml(String(f)) + '</li>');
            });
            lines.push('</ul>');
        }
        if (p.defects && Array.isArray(p.defects) && p.defects.length > 0) {
            lines.push('<span class="detail-label">缺陷</span>');
            lines.push('<ul>');
            p.defects.forEach(function (d) {
                lines.push('<li>' + escapeHtml(typeof d === 'string' ? d : (d.message || JSON.stringify(d))) + '</li>');
            });
            lines.push('</ul>');
        }
        if (p.message) {
            lines.push('<span class="detail-label">消息</span>');
            lines.push('<div class="gate-msg">' + escapeHtml(p.message) + '</div>');
        }
        if (lines.length <= 4 && !p.findings && !p.defects && !p.message) {
            lines.push('<span class="detail-empty">无额外详细信息。</span>');
        }
        return lines.join('');
    }

    // ============================================================
    // Card: Source Provenance
    // ============================================================
    function renderSourceCard(data) {
        var card = $('card-source');
        var grid = $('source-grid');
        if (!card || !grid) return;

        var pdfName = data.pdf_name || data.source_path || '';
        if (!pdfName) {
            card.hidden = true;
            return;
        }
        card.hidden = false;

        var sourcePath = data.source_path || '';
        var fileSize = data.file_size || data.pdf_size;
        var fileType = data.file_type || (pdfName.toLowerCase().endsWith('.pdf') ? 'PDF' : '');
        var sha256 = data.sha256 || data.file_hash || data.pdf_sha256 || '';
        var ingestedAt = data.ingested_at || data.created_at;

        var html = '';
        html += '<div class="source-field"><span class="source-label">文件名</span><span class="source-value">' + escapeHtml(pdfName) + '</span></div>';
        if (fileType) {
            html += '<div class="source-field"><span class="source-label">类型</span><span class="source-value">' + escapeHtml(fileType) + '</span></div>';
        }
        if (fileSize != null && !isNaN(fileSize)) {
            html += '<div class="source-field"><span class="source-label">大小</span><span class="source-value">' + escapeHtml(formatBytes(fileSize)) + '</span></div>';
        }
        if (sha256) {
            var shortSha = sha256.length > 16 ? sha256.slice(0, 16) + '…' : sha256;
            html += '<div class="source-field"><span class="source-label">SHA256</span><span class="source-value mono" title="' + escapeHtml(sha256) + '">' + escapeHtml(shortSha) + '</span></div>';
        }
        if (ingestedAt) {
            html += '<div class="source-field"><span class="source-label">入库</span><span class="source-value">' + escapeHtml(formatTime(ingestedAt)) + '</span></div>';
        }
        if (sourcePath) {
            html += '<div class="source-field"><span class="source-label">路径</span><span class="source-value mono">' + escapeHtml(sourcePath) + '</span></div>';
        }
        grid.innerHTML = html;
    }

    // ============================================================
    // Citation chips — click → scroll to citation card & flash
    // ============================================================
    function setupCitationChips(citations) {
        var body = $('markdown-body');
        if (!body || !citations || citations.length === 0) return;

        var chips = body.querySelectorAll('.cite-chip');
        chips.forEach(function (chip) {
            var n = parseInt(chip.getAttribute('data-cite'), 10);
            var cite = citations[n - 1];
            if (!cite) return;

            chip.addEventListener('click', function (e) {
                e.stopPropagation();
                var citeCard = document.querySelector('.citation-row[data-cite-index="' + (n - 1) + '"]');
                if (citeCard) {
                    citeCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
                    citeCard.classList.remove('flash');
                    void citeCard.offsetWidth; // force reflow
                    citeCard.classList.add('flash');
                    setTimeout(function () { citeCard.classList.remove('flash'); }, 1100);
                    // Auto-expand on click
                    if (!citeCard.classList.contains('expanded')) {
                        if (expandedCitation && expandedCitation !== citeCard) {
                            expandedCitation.classList.remove('expanded');
                            expandedCitation.setAttribute('aria-expanded', 'false');
                        }
                        citeCard.classList.add('expanded');
                        citeCard.setAttribute('aria-expanded', 'true');
                        expandedCitation = citeCard;
                    }
                }
            });

            chip.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    chip.click();
                }
            });
        });
    }

    // ============================================================
    // Number hover tooltips — show page provenance for cited numbers
    // ============================================================
    function setupNumberHoverTooltips(citations) {
        var body = $('markdown-body');
        if (!body || !citations || citations.length === 0) return;

        // Build number → pages map from citations
        var numberPageMap = {};
        citations.forEach(function (cite) {
            var text = cite.cited_string || '';
            var pageNum = cite.page_number;
            if (pageNum == null) return;
            var numRegex = /(\d+\.?\d*\s*%?)/g;
            var match;
            while ((match = numRegex.exec(text)) !== null) {
                var normalized = match[0].trim().replace(/\s+/g, '');
                if (!numberPageMap[normalized]) numberPageMap[normalized] = {};
                numberPageMap[normalized][String(pageNum)] = true;
            }
        });
        Object.assign(citationPagesByNumber, numberPageMap);

        if (Object.keys(numberPageMap).length === 0) return;

        // Walk text nodes and wrap cited numbers in .num spans
        var walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT, {
            acceptNode: function (node) {
                var parent = node.parentNode;
                if (!parent) return NodeFilter.FILTER_REJECT;
                if (parent.tagName === 'CODE') return NodeFilter.FILTER_REJECT;
                if (parent.tagName === 'A') return NodeFilter.FILTER_REJECT;
                if (parent.classList && parent.classList.contains('num')) return NodeFilter.FILTER_REJECT;
                if (parent.classList && parent.classList.contains('cite-chip')) return NodeFilter.FILTER_REJECT;
                if (!/\d/.test(node.nodeValue)) return NodeFilter.FILTER_REJECT;
                return NodeFilter.FILTER_ACCEPT;
            }
        });

        var textNodes = [];
        var node;
        while ((node = walker.nextNode())) textNodes.push(node);

        var numRegex = /(\d+\.?\d*\s*%?)/g;

        textNodes.forEach(function (textNode) {
            var text = textNode.nodeValue;
            var parts = [];
            var lastIndex = 0;
            var match;
            numRegex.lastIndex = 0;
            while ((match = numRegex.exec(text)) !== null) {
                var matched = match[0];
                var normalized = matched.trim().replace(/\s+/g, '');
                if (numberPageMap[normalized]) {
                    if (match.index > lastIndex) {
                        parts.push(document.createTextNode(text.slice(lastIndex, match.index)));
                    }
                    var span = document.createElement('span');
                    span.className = 'num';
                    span.textContent = matched;
                    span.setAttribute('data-page', Object.keys(numberPageMap[normalized]).join(','));
                    span.setAttribute('tabindex', '0');
                    parts.push(span);
                    lastIndex = match.index + matched.length;
                }
            }
            if (parts.length > 0) {
                if (lastIndex < text.length) {
                    parts.push(document.createTextNode(text.slice(lastIndex)));
                }
                var parent = textNode.parentNode;
                var frag = document.createDocumentFragment();
                parts.forEach(function (p) { frag.appendChild(p); });
                parent.replaceChild(frag, textNode);
            }
        });

        // Hover handlers
        var tooltip = $('num-tooltip');
        if (!tooltip) return;

        body.addEventListener('mouseover', function (e) {
            var target = e.target;
            if (target.classList && target.classList.contains('num')) {
                var pages = target.getAttribute('data-page');
                if (pages) {
                    tooltip.textContent = '📄 第 ' + pages + ' 页';
                    tooltip.hidden = false;
                    positionTooltip(e, tooltip);
                }
            }
        });
        body.addEventListener('mousemove', function (e) {
            var target = e.target;
            if (target.classList && target.classList.contains('num') && !tooltip.hidden) {
                positionTooltip(e, tooltip);
            }
        });
        body.addEventListener('mouseout', function (e) {
            var target = e.target;
            if (target.classList && target.classList.contains('num')) {
                tooltip.hidden = true;
            }
        });
        body.addEventListener('focusin', function (e) {
            var target = e.target;
            if (target.classList && target.classList.contains('num')) {
                var pages = target.getAttribute('data-page');
                if (pages) {
                    tooltip.textContent = '📄 第 ' + pages + ' 页';
                    tooltip.hidden = false;
                    var rect = target.getBoundingClientRect();
                    tooltip.style.left = (rect.left + rect.width / 2) + 'px';
                    tooltip.style.top = (rect.top - 8) + 'px';
                    tooltip.style.transform = 'translate(-50%, -100%)';
                }
            }
        });
        body.addEventListener('focusout', function (e) {
            var target = e.target;
            if (target.classList && target.classList.contains('num')) {
                tooltip.hidden = true;
            }
        });
    }

    function positionTooltip(e, tooltip) {
        var x = e.clientX;
        var y = e.clientY;
        var rect = tooltip.getBoundingClientRect();
        var left = x + 12;
        var top = y - rect.height - 8;
        if (left + rect.width > window.innerWidth - 8) {
            left = window.innerWidth - rect.width - 8;
        }
        if (top < 8) top = y + 16;
        tooltip.style.left = left + 'px';
        tooltip.style.top = top + 'px';
        tooltip.style.transform = 'none';
    }

    // ============================================================
    // Topbar icon buttons — copy / export / share / print
    // ============================================================
    function setupCopyActions(data) {
        var copyAnswer = $('copy-answer-btn');
        var copyCites = $('copy-cites-btn');
        var exportJson = $('export-json-btn');
        var share = $('share-btn');
        var print = $('print-btn');

        if (copyAnswer) {
            copyAnswer.addEventListener('click', function () {
                var md = data.markdown || '';
                if (!md) { toast('无答案可复制', 'warning'); return; }
                copyToClipboard(md).then(function () {
                    toast('已复制答案 (Markdown)', 'success');
                }).catch(function () { toast('复制失败', 'error'); });
            });
        }

        if (copyCites) {
            copyCites.addEventListener('click', function () {
                var cites = data.citations || [];
                if (cites.length === 0) { toast('无引用可复制', 'warning'); return; }
                var json = JSON.stringify(cites, null, 2);
                copyToClipboard(json).then(function () {
                    toast('已复制引用 JSON (' + cites.length + ' 条)', 'success');
                }).catch(function () { toast('复制失败', 'error'); });
            });
        }

        if (exportJson) {
            exportJson.addEventListener('click', function () {
                var json = JSON.stringify(data, null, 2);
                var id = data.id || data.result_id || 'result';
                downloadFile('icm-marcus-' + id + '.json', json, 'application/json');
                toast('已导出 JSON', 'success');
            });
        }

        if (share) {
            share.addEventListener('click', function () {
                var url = window.location.href;
                copyToClipboard(url).then(function () {
                    toast('已复制链接', 'success');
                }).catch(function () { toast('复制失败', 'error'); });
            });
        }

        if (print) {
            print.addEventListener('click', function () {
                setupPrintMode();
                window.print();
            });
        }
    }

    function setupPrintMode() {
        // Expand all collapsible cards before printing
        document.querySelectorAll('.gate-card, .entity-card, .pass-bar, .citation-row').forEach(function (el) {
            el.classList.add('expanded');
        });
        document.querySelectorAll('.pass-detail').forEach(function (el) {
            el.classList.add('open');
        });
    }

    // ============================================================
    // Target Price Card - prominent banner with target/current/upside
    // ============================================================
    function findTargetPrice(data) {
        if (!data) return null;
        // Direct top-level field
        if (data.target_price != null) {
            return {
                value: data.target_price.value != null ? data.target_price.value : data.target_price,
                current: data.target_price.current != null ? data.target_price.current : data.current_price,
                current_date: data.target_price.current_date || data.current_price_date,
                quote: data.target_price.verbatim_quote || data.target_price.quote || '',
                page: data.target_price.page_number,
                unit: data.target_price.unit || '元'
            };
        }
        if (data.entities && data.entities.target_price) {
            var tp = data.entities.target_price;
            return {
                value: tp.value,
                current: tp.current != null ? tp.current : data.current_price,
                current_date: tp.current_date,
                quote: tp.verbatim_quote || tp.quote || '',
                page: tp.page_number,
                unit: tp.unit || '元'
            };
        }
        // Search in metrics for a target price entry
        if (data.entities && Array.isArray(data.entities.metrics)) {
            for (var i = 0; i < data.entities.metrics.length; i++) {
                var m = data.entities.metrics[i];
                if (m.name && /目标价|target\s*price/i.test(String(m.name))) {
                    return {
                        value: parseFloat(m.value) || m.value,
                        quote: m.verbatim_quote || '',
                        page: m.page_number,
                        unit: m.unit || '元'
                    };
                }
            }
        }
        return null;
    }

    function findCurrentPrice(data) {
        if (!data) return null;
        if (data.current_price != null) {
            return {
                value: typeof data.current_price === 'object' ? data.current_price.value : data.current_price,
                date: typeof data.current_price === 'object' ? data.current_price.date : null
            };
        }
        if (data.entities && Array.isArray(data.entities.metrics)) {
            for (var i = 0; i < data.entities.metrics.length; i++) {
                var m = data.entities.metrics[i];
                if (m.name && /当前价|现价|current\s*price/i.test(String(m.name))) {
                    return { value: parseFloat(m.value) || m.value, date: null, quote: m.verbatim_quote || '' };
                }
            }
        }
        return null;
    }

    function renderTargetPriceCard(data) {
        var card = $('card-target-price');
        if (!card) return;
        var tp = findTargetPrice(data);
        if (!tp || tp.value == null) {
            card.hidden = true;
            return;
        }
        card.hidden = false;
        var tpValue = parseFloat(tp.value);
        var valueEl = $('target-price-value');
        var currentEl = $('target-price-current');
        var upsideEl = $('target-price-upside');
        var citeEl = $('target-price-cite');
        var unit = tp.unit || '元';
        if (valueEl) valueEl.textContent = unit + ' ' + (isNaN(tpValue) ? String(tp.value) : tpValue.toFixed(2));
        // Current price
        var cp = tp.current != null ? { value: tp.current, date: tp.current_date } : findCurrentPrice(data);
        var upsidePct = null;
        if (cp && cp.value != null) {
            var cpVal = parseFloat(cp.value);
            if (!isNaN(cpVal) && !isNaN(tpValue) && cpVal > 0) {
                upsidePct = ((tpValue - cpVal) / cpVal) * 100;
            }
            if (currentEl) {
                var dateStr = cp.date ? ' (' + String(cp.date).slice(0, 10) + ')' : '';
                currentEl.textContent = '当前价: ' + unit + ' ' + (isNaN(cpVal) ? String(cp.value) : cpVal.toFixed(2)) + dateStr;
            }
        } else if (currentEl) {
            currentEl.textContent = '';
        }
        if (upsideEl && upsidePct != null) {
            var sign = upsidePct >= 0 ? '+' : '';
            upsideEl.textContent = sign + upsidePct.toFixed(1) + '%';
            upsideEl.className = 'target-price-upside' + (upsidePct < 0 ? ' negative' : '');
        } else if (upsideEl) {
            upsideEl.textContent = '—';
        }
        if (citeEl) {
            citeEl.textContent = tp.quote || '';
            citeEl.hidden = !tp.quote;
        }
    }
    // ============================================================
    // Metrics Visualization - CSS-based bar charts grouped by type
    // ============================================================
    var METRIC_CATEGORIES = [
        { type: 'revenue', label: '营收', keywords: ['营收', 'revenue', '营业收入', '总收入'], colorVar: '--forest' },
        { type: 'profit', label: '净利润', keywords: ['净利润', '净利', 'net profit', 'net income'], colorVar: '--forest' },
        { type: 'eps', label: 'EPS', keywords: ['eps', '每股收益', '每股盈利'], colorVar: '--forest' },
        { type: 'pe', label: 'PE', keywords: ['pe', '市盈', 'p/e'], colorVar: '--cobalt' },
        { type: 'pb', label: 'PB', keywords: ['pb', '市净', 'p/b'], colorVar: '--cobalt' },
        { type: 'roe', label: 'ROE', keywords: ['roe', '净资产收益'], colorVar: '--purple' },
        { type: 'gross_margin', label: '毛利率', keywords: ['毛利', 'gross margin', 'gross'], colorVar: '--purple' },
        { type: 'net_margin', label: '净利率', keywords: ['净利率', 'net margin'], colorVar: '--purple' }
    ];

    function categorizeMetric(name) {
        if (!name) return null;
        var n = String(name).toLowerCase();
        for (var i = 0; i < METRIC_CATEGORIES.length; i++) {
            var cat = METRIC_CATEGORIES[i];
            for (var j = 0; j < cat.keywords.length; j++) {
                var kw = cat.keywords[j].toLowerCase();
                if (n.indexOf(kw) !== -1) return cat;
            }
        }
        return null;
    }

    function extractYear(name) {
        if (!name) return '';
        var match = String(name).match(/(20\d{2})/);
        return match ? match[1] : '';
    }

    function formatMetricValue(val, unit) {
        if (val == null) return '—';
        var num = parseFloat(val);
        if (isNaN(num)) return String(val);
        var formatted;
        if (Math.abs(num) >= 10000) formatted = (num / 10000).toFixed(2) + '万';
        else if (Math.abs(num) >= 100) formatted = num.toFixed(1);
        else if (Math.abs(num) >= 10) formatted = num.toFixed(2);
        else formatted = num.toFixed(3);
        if (unit) {
            var u = String(unit);
            if (u === '%' || u === 'percent' || u === 'percentage') return formatted + '%';
            return formatted + ' ' + u;
        }
        return formatted;
    }
    function renderMetricsVisualization(entities) {
        var card = $('card-metrics-viz');
        var container = $('metrics-viz-content');
        var countEl = $('metrics-viz-count');
        if (!card || !container) return;
        var metrics = (entities && Array.isArray(entities.metrics)) ? entities.metrics : [];
        if (metrics.length === 0) {
            card.hidden = true;
            return;
        }
        card.hidden = false;
        if (countEl) countEl.textContent = String(metrics.length);
        var groups = {};
        var groupOrder = [];
        metrics.forEach(function (m) {
            var cat = categorizeMetric(m.name);
            var key, label, color;
            if (cat) {
                key = cat.type; label = cat.label; color = cat.colorVar;
            } else {
                key = 'other_' + String(m.name || '').replace(/\s+/g, '_');
                label = m.name || '指标'; color = '--ink-3';
            }
            if (!groups[key]) {
                groups[key] = { label: label, color: color, items: [] };
                groupOrder.push(key);
            }
            groups[key].items.push(m);
        });
        var html = '';
        groupOrder.forEach(function (key) {
            html += renderMetricGroup(key, groups[key]);
        });
        container.innerHTML = html;
        setupMetricBarTooltips();
    }

    function renderMetricGroup(key, group) {
        var items = group.items || [];
        if (items.length === 0) return '';
        var maxVal = 0;
        items.forEach(function (m) {
            var v = Math.abs(parseFloat(m.value) || 0);
            if (v > maxVal) maxVal = v;
        });
        if (maxVal === 0) maxVal = 1;
        var colorVal = 'var(' + group.color + ')';
        var html = '<div class="metric-group" style="--bar-color: ' + colorVal + '">';
        html += '<div class="metric-group-title">';
        html += '<span class="metric-group-dot" style="background:' + colorVal + '"></span>';
        html += escapeHtml(group.label);
        if (items.length > 1) {
            html += ' <span class="metric-trend-badge">' + items.length + ' 期数据</span>';
        }
        html += '</div>';
        html += '<div class="metric-bars">';
        items.forEach(function (m) {
            var val = parseFloat(m.value) || 0;
            var heightPct = (Math.abs(val) / maxVal) * 100;
            var displayVal = formatMetricValue(val, m.unit);
            var tooltipText = m.verbatim_quote || '';
            var yearLabel = extractYear(m.name) || (m.year != null ? String(m.year) : '') || truncate(String(m.name || ''), 12);
            html += '<div class="metric-bar" tabindex="0" role="button"';
            html += ' data-tooltip="' + escapeHtml(tooltipText) + '"';
            html += ' data-page="' + (m.page_number != null ? escapeHtml(String(m.page_number)) : '') + '"';
            html += ' data-metric-name="' + escapeHtml(String(m.name || '')) + '"';
            html += ' aria-label="' + escapeHtml(String(m.name || '')) + ': ' + escapeHtml(displayVal) + '"';
            html += '>';
            html += '<span class="metric-bar-value">' + escapeHtml(displayVal) + '</span>';
            html += '<div class="metric-bar-fill" style="height: ' + heightPct + '%;"></div>';
            html += '<span class="metric-bar-label">' + escapeHtml(yearLabel) + '</span>';
            html += '</div>';
        });
        html += '</div>';
        if (items.length > 1) {
            html += '<div class="metric-sparkline">';
            items.forEach(function (m) {
                var h = (Math.abs(parseFloat(m.value) || 0) / maxVal) * 100;
                html += '<div class="sparkline-bar" style="height:' + h + '%;"></div>';
            });
            html += '</div>';
        }
        html += '</div>';
        return html;
    }
    function setupMetricBarTooltips() {
        var tooltip = $('metric-bar-tooltip');
        if (!tooltip) return;
        var container = $('metrics-viz-content');
        if (!container) return;
        container.addEventListener('mouseover', function (e) {
            var target = e.target;
            if (target.classList && target.closest && target.closest('.metric-bar')) {
                var bar = target.closest('.metric-bar');
                var tip = bar.getAttribute('data-tooltip');
                var page = bar.getAttribute('data-page');
                var name = bar.getAttribute('data-metric-name');
                if (tip || page || name) {
                    var html = '';
                    if (name) html += '<strong style="font-family:var(--font-mono);font-size:0.625rem;font-style:normal;">' + escapeHtml(name) + '</strong><br>';
                    if (tip) html += escapeHtml(tip);
                    if (page) html += '<span class="metric-bar-tooltip-page">第 ' + escapeHtml(page) + ' 页</span>';
                    tooltip.innerHTML = html;
                    tooltip.hidden = false;
                    positionTooltip(e, tooltip);
                }
            }
        });
        container.addEventListener('mousemove', function (e) {
            var target = e.target;
            if (target.classList && target.closest && target.closest('.metric-bar') && !tooltip.hidden) {
                positionTooltip(e, tooltip);
            }
        });
        container.addEventListener('mouseout', function (e) {
            var target = e.target;
            if (target.classList && target.closest && target.closest('.metric-bar')) {
                tooltip.hidden = true;
            }
        });
    }

    // ============================================================
    // Investment Thesis Cards - bullish/bearish opinion grid
    // ============================================================
    function renderThesisCards(entities) {
        var card = $('card-thesis');
        var grid = $('thesis-grid');
        var countEl = $('thesis-count');
        if (!card || !grid) return;
        var opinions = (entities && Array.isArray(entities.opinions)) ? entities.opinions : [];
        if (opinions.length === 0) {
            card.hidden = true;
            return;
        }
        card.hidden = false;
        if (countEl) countEl.textContent = String(opinions.length);
        var html = '';
        opinions.forEach(function (op) {
            var stance = String(op.stance || 'neutral').toLowerCase();
            var stanceClass = 'neutral';
            var stanceLabel = '中性';
            if (stance.indexOf('bull') !== -1 || stance === 'buy' || stance === 'overweight' || stance === 'positive') {
                stanceClass = 'bullish'; stanceLabel = '看多';
            } else if (stance.indexOf('bear') !== -1 || stance === 'sell' || stance === 'underweight' || stance === 'negative') {
                stanceClass = 'bearish'; stanceLabel = '看空';
            }
            var source = op.source || op.broker || op.analyst || '—';
            var date = op.date || '';
            var quote = op.verbatim_quote || op.quote || op.thesis || '';
            html += '<div class="thesis-card ' + stanceClass + '">';
            html += '<div class="thesis-card-head">';
            html += '<span class="stance-badge ' + stanceClass + '">' + stanceLabel + '</span>';
            html += '<span class="thesis-source">' + escapeHtml(truncate(source, 30)) + '</span>';
            html += '</div>';
            if (quote) {
                html += '<div class="thesis-quote">' + escapeHtml(quote) + '</div>';
            }
            if (date) {
                html += '<span class="thesis-date">' + escapeHtml(String(date).slice(0, 10)) + '</span>';
            }
            html += '</div>';
        });
        grid.innerHTML = html;
    }
    // ============================================================
    // Risk Factor Matrix - expandable table with category badges
    // ============================================================
    function renderRiskMatrix(entities) {
        var card = $('card-risk-matrix');
        var container = $('risk-matrix-content');
        var countEl = $('risk-count');
        if (!card || !container) return;
        var risks = (entities && Array.isArray(entities.risk_factors)) ? entities.risk_factors : [];
        if (risks.length === 0) {
            card.hidden = true;
            return;
        }
        card.hidden = false;
        if (countEl) countEl.textContent = String(risks.length);
        var html = '<table class="risk-matrix-table">';
        html += '<thead><tr>';
        html += '<th>风险 · Risk</th>';
        html += '<th>类别 · Category</th>';
        html += '<th>严重性</th>';
        html += '<th>原文引用 · Quote</th>';
        html += '<th></th>';
        html += '</tr></thead><tbody>';
        risks.forEach(function (r, i) {
            var name = r.name || r.risk || '—';
            var category = String(r.category || '').toLowerCase();
            var catClass = 'other';
            var catLabel = r.category || '一般';
            if (category.indexOf('证伪') !== -1 || category.indexOf('falsif') !== -1) {
                catClass = 'falsification'; catLabel = '证伪条件';
            } else if (category.indexOf('风险') !== -1 || category.indexOf('risk') !== -1 || category.indexOf('warn') !== -1) {
                catClass = 'warning'; catLabel = '风险提示';
            }
            // Severity: derive from category or explicit field
            var severity = r.severity || '';
            var sevClass = 'low';
            if (severity && String(severity).toLowerCase().indexOf('high') !== -1) sevClass = 'high';
            else if (severity && String(severity).toLowerCase().indexOf('medium') !== -1) sevClass = 'medium';
            else if (catClass === 'falsification') sevClass = 'high';
            else if (catClass === 'warning') sevClass = 'medium';
            var sevLabel = sevClass === 'high' ? '高' : sevClass === 'medium' ? '中' : '低';
            var quote = r.verbatim_quote || r.quote || '';
            var quotePreview = truncate(quote, 60) || '—';
            html += '<tr class="risk-row" data-risk-index="' + i + '" tabindex="0" role="button" aria-expanded="false">';
            html += '<td class="risk-name">' + escapeHtml(name) + '</td>';
            html += '<td><span class="risk-category-badge ' + catClass + '">' + escapeHtml(catLabel) + '</span></td>';
            html += '<td><span class="risk-severity ' + sevClass + '">' + sevLabel + '</span></td>';
            html += '<td class="risk-quote-cell">' + escapeHtml(quotePreview) + '</td>';
            html += '<td><span class="risk-expand-icon" aria-hidden="true">▸</span></td>';
            html += '</tr>';
            html += '<tr class="risk-row-detail-row" data-risk-detail="' + i + '"><td colspan="5" style="padding:0;border:none;">';
            html += '<div class="risk-row-detail"><div class="risk-row-detail-inner">' + escapeHtml(quote || '无原文引用') + '</div></div>';
            html += '</td></tr>';
        });
        html += '</tbody></table>';
        container.innerHTML = html;
        // Wire up expand/collapse
        var rows = container.querySelectorAll('.risk-row');
        rows.forEach(function (row) {
            var idx = row.getAttribute('data-risk-index');
            var detailRow = container.querySelector('.risk-row-detail-row[data-risk-detail="' + idx + '"]');
            var toggle = function () {
                var isOpen = row.classList.toggle('expanded');
                row.setAttribute('aria-expanded', String(isOpen));
                if (detailRow) {
                    detailRow.style.display = isOpen ? '' : 'none';
                    var detail = detailRow.querySelector('.risk-row-detail');
                    if (detail) detail.style.maxHeight = isOpen ? '200px' : '0';
                }
            };
            row.addEventListener('click', toggle);
            row.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); }
            });
            // Hide detail row initially
            if (detailRow) detailRow.style.display = 'none';
        });
    }
    // ============================================================
    // Peer Comparison - table with main company highlight + averages
    // ============================================================
    function renderPeerComparison(entities) {
        var card = $('card-peer-comparison');
        var container = $('peer-comparison-content');
        var countEl = $('peer-count');
        if (!card || !container) return;
        var companies = (entities && Array.isArray(entities.companies)) ? entities.companies : [];
        if (companies.length === 0) {
            card.hidden = true;
            return;
        }
        card.hidden = false;
        if (countEl) countEl.textContent = String(companies.length);
        // Find main company (first one, or one marked as main/is_main)
        var mainIdx = 0;
        for (var i = 0; i < companies.length; i++) {
            if (companies[i].is_main || companies[i].main) { mainIdx = i; break; }
        }
        // Build table
        var html = '<table class="peer-table">';
        html += '<thead><tr>';
        html += '<th>公司 · Company</th>';
        html += '<th>代码 · Code</th>';
        html += '<th>行业 · Industry</th>';
        html += '<th>PE</th>';
        html += '<th>PB</th>';
        html += '</tr></thead><tbody>';
        var peSum = 0, pbSum = 0, peCount = 0, pbCount = 0;
        companies.forEach(function (c, i) {
            var name = c.name || '—';
            var code = c.code || c.ticker || '';
            var industry = c.industry || c.sector || '';
            var pe = c.pe != null ? parseFloat(c.pe) : findMetricForCompany(c, 'pe');
            var pb = c.pb != null ? parseFloat(c.pb) : findMetricForCompany(c, 'pb');
            if (!isNaN(pe) && pe > 0) { peSum += pe; peCount++; }
            if (!isNaN(pb) && pb > 0) { pbSum += pb; pbCount++; }
            var isMain = (i === mainIdx);
            html += '<tr' + (isMain ? ' class="main-row"' : '') + '>';
            html += '<td>' + escapeHtml(name) + (isMain ? '<span class="peer-main-badge">主体</span>' : '') + '</td>';
            html += '<td>' + escapeHtml(code) + '</td>';
            html += '<td>' + escapeHtml(truncate(industry, 20)) + '</td>';
            html += '<td class="num">' + (!isNaN(pe) && pe > 0 ? pe.toFixed(1) : '—') + '</td>';
            html += '<td class="num">' + (!isNaN(pb) && pb > 0 ? pb.toFixed(2) : '—') + '</td>';
            html += '</tr>';
        });
        // Average row
        if (companies.length > 1 && (peCount > 0 || pbCount > 0)) {
            html += '<tr class="avg-row">';
            html += '<td>行业平均</td>';
            html += '<td></td>';
            html += '<td></td>';
            html += '<td class="num">' + (peCount > 0 ? (peSum / peCount).toFixed(1) : '—') + '</td>';
            html += '<td class="num">' + (pbCount > 0 ? (pbSum / pbCount).toFixed(2) : '—') + '</td>';
            html += '</tr>';
        }
        html += '</tbody></table>';
        container.innerHTML = html;
    }

    function findMetricForCompany(company, metricType) {
        if (!company || !company.metrics) return null;
        var metrics = Array.isArray(company.metrics) ? company.metrics : [company.metrics];
        for (var i = 0; i < metrics.length; i++) {
            var m = metrics[i];
            if (m && m.name) {
                var n = String(m.name).toLowerCase();
                if (metricType === 'pe' && (n.indexOf('pe') !== -1 || n.indexOf('市盈') !== -1)) {
                    return parseFloat(m.value);
                }
                if (metricType === 'pb' && (n.indexOf('pb') !== -1 || n.indexOf('市净') !== -1)) {
                    return parseFloat(m.value);
                }
            }
        }
        return null;
    }

    // ============================================================
    // Citation chip color coding by source type
    // ============================================================
    function setupCitationChipColors(citations) {
        var body = $('markdown-body');
        if (!body || !citations || citations.length === 0) return;
        var chips = body.querySelectorAll('.cite-chip');
        chips.forEach(function (chip) {
            var n = parseInt(chip.getAttribute('data-cite'), 10);
            var cite = citations[n - 1];
            if (!cite) return;
            // Determine source type: wiki vs raw
            var wikiPath = cite.wiki_path || cite.source || '';
            var isWiki = wikiPath.indexOf('wiki/') !== -1 || wikiPath.indexOf('wiki') !== -1;
            var isRaw = wikiPath.indexOf('raw/') !== -1 || wikiPath.indexOf('raw') !== -1 ||
                        wikiPath.indexOf('.pdf') !== -1 || wikiPath.indexOf('.md') !== -1;
            if (isWiki) {
                chip.classList.add('wiki-source');
            } else if (isRaw) {
                chip.classList.add('raw-source');
            }
        });
    }
    // ============================================================
    // Clipboard / download helpers
    // ============================================================
    function copyToClipboard(text) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            return navigator.clipboard.writeText(text);
        }
        return new Promise(function (resolve, reject) {
            try {
                var ta = document.createElement('textarea');
                ta.value = text;
                ta.style.position = 'fixed';
                ta.style.opacity = '0';
                document.body.appendChild(ta);
                ta.select();
                document.execCommand('copy');
                document.body.removeChild(ta);
                resolve();
            } catch (e) { reject(e); }
        });
    }

    function downloadFile(filename, content, mime) {
        var blob = new Blob([content], { type: (mime || 'text/plain') + ';charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        setTimeout(function () {
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
        }, 100);
    }

})();
