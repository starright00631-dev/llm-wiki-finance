/* ============================================================
   wiki.js — Editorial × Swiss Grid knowledge browser for ICM Marcus
   ------------------------------------------------------------
   Fetches compiled articles from /api/wiki/:topic_slug and
   renders cards view, list view, and a force-directed SVG
   knowledge graph. Also renders stats, activity log, and an
   article detail modal. XSS-safe: all user-controlled text
   goes through escapeHtml() before any innerHTML assignment.
   ============================================================ */
(function () {
    'use strict';

    var $ = function (id) { return document.getElementById(id); };

    // ============================================================
    // State
    // ============================================================
    var state = {
        topic: 'company-600353',
        data: null,
        entityFilter: 'all',
        verdictFilter: 'all',
        confidenceFilter: 'all',
        brokerFilter: 'all',
        ratingFilter: 'all',
        hasThesisFilter: false,
        hasRisksFilter: false,
        hasMetricsFilter: false,
        sortBy: 'updated',
        searchQuery: '',
        view: 'cards',
        selectedForCompare: []
    };

    var VIEW_STORAGE_KEY = 'icm-marcus-wiki-view';
    var TOPIC_STORAGE_KEY = 'icm-marcus-wiki-topic';

    // Force-directed graph caps
    var MAX_GRAPH_NODES = 50;
    var MAX_GRAPH_EDGES = 200;

    // Graph runtime state (DOM elements reused across frames)
    var graphState = {
        nodes: [],
        edges: [],
        svg: null,
        edgesG: null,
        nodesG: null,
        tooltip: null,
        width: 0,
        height: 0,
        rafId: null,
        alpha: 1,
        running: false,
        dragNode: null,
        initialized: false
    };

    // ============================================================
    // Config — Confidence, Verdict, Entities
    // ============================================================
    var CONFIDENCE = {
        high:   { color: '#0D7E4B', label: 'High',   rank: 3 },
        medium: { color: '#B75F00', label: 'Medium', rank: 2 },
        low:    { color: '#990F3D', label: 'Low',    rank: 1 }
    };
    var CONFIDENCE_ORDER = { high: 3, medium: 2, low: 1 };

    function confOf(level) {
        return CONFIDENCE[level] || { color: '#8C8682', label: '?', rank: 0 };
    }

    // Verdict color map for graph nodes (hex — used as SVG fill)
    var VERDICT_COLORS = {
        supported:    '#0D7E4B',
        weakened:     '#B75F00',
        contradicted: '#990F3D',
        unresolved:   '#8C8682'
    };

    var VERDICT_LABELS = {
        supported:    '✓ Supported',
        weakened:     '⚠ Weakened',
        contradicted: '✕ Contradicted',
        unresolved:   '? Unresolved'
    };

    // 6-entity schema — colored dots match viewer.js ENTITY_CONFIG
    var ENTITY_CONFIG = [
        { key: 'companies',    label: '公司',     color: '#990F3D' },
        { key: 'industries',   label: '行业',     color: '#0F5499' },
        { key: 'metrics',      label: '指标',     color: '#0D7E4B' },
        { key: 'events',       label: '事件',     color: '#B75F00' },
        { key: 'opinions',     label: '观点',     color: '#990F3D' },
        { key: 'risk_factors', label: '风险因子', color: '#B75F00' }
    ];

    // Rating config — maps Chinese rating labels to CSS classes and colors.
    // Accepts both Chinese (买入/增持/中性/减持/卖出) and English keys.
    var RATING_CONFIG = {
        '买入': { key: 'buy',         label: '买入', color: '#C8102E', rank: 5 },
        'buy':  { key: 'buy',         label: '买入', color: '#C8102E', rank: 5 },
        '增持': { key: 'overweight',  label: '增持', color: '#0D7E4B', rank: 4 },
        'overweight':  { key: 'overweight',  label: '增持', color: '#0D7E4B', rank: 4 },
        '推荐': { key: 'overweight',  label: '推荐', color: '#0D7E4B', rank: 4 },
        '中性': { key: 'neutral',     label: '中性', color: '#8C8682', rank: 3 },
        'neutral':     { key: 'neutral',     label: '中性', color: '#8C8682', rank: 3 },
        '持有': { key: 'neutral',     label: '持有', color: '#8C8682', rank: 3 },
        '减持': { key: 'underweight', label: '减持', color: '#B75F00', rank: 2 },
        'underweight': { key: 'underweight', label: '减持', color: '#B75F00', rank: 2 },
        '回避': { key: 'underweight', label: '回避', color: '#B75F00', rank: 2 },
        '卖出': { key: 'sell',        label: '卖出', color: '#4A0000', rank: 1 },
        'sell':        { key: 'sell',        label: '卖出', color: '#4A0000', rank: 1 }
    };

    var RATING_ORDER = ['buy', 'overweight', 'neutral', 'underweight', 'sell', 'unknown'];

    function ratingOf(rating) {
        if (!rating) return null;
        var r = String(rating).trim();
        if (RATING_CONFIG.hasOwnProperty(r)) return RATING_CONFIG[r];
        // Try case-insensitive English match
        var lower = r.toLowerCase();
        if (RATING_CONFIG.hasOwnProperty(lower)) return RATING_CONFIG[lower];
        // Fuzzy: check if rating contains any known keyword
        for (var k in RATING_CONFIG) {
            if (Object.prototype.hasOwnProperty.call(RATING_CONFIG, k)) {
                if (r.indexOf(k) !== -1 || k.indexOf(r) !== -1) {
                    return RATING_CONFIG[k];
                }
            }
        }
        return { key: 'unknown', label: r || '未知', color: '#8C8682', rank: 0 };
    }

    var OP_LABELS = {
        ingest: 'Ingest',
        compile: 'Compile',
        audit: 'Audit',
        cache_hit: 'Cache',
        query: 'Query',
        init: 'Init'
    };

    // ============================================================
    // Utilities — XSS protection
    // ============================================================
    function escapeHtml(s) {
        if (s === null || s === undefined) return '';
        return String(s)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function escapeRegExp(s) {
        return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }

    function svgEl(name, attrs) {
        var el = document.createElementNS('http://www.w3.org/2000/svg', name);
        if (attrs) {
            for (var k in attrs) {
                if (Object.prototype.hasOwnProperty.call(attrs, k)) {
                    el.setAttribute(k, attrs[k]);
                }
            }
        }
        return el;
    }

    function truncate(str, max) {
        if (!str) return '';
        if (str.length <= max) return str;
        return str.slice(0, max - 1) + '…';
    }

    function formatTimestamp(ts) {
        if (!ts) return '—';
        var d = new Date(ts);
        if (isNaN(d.getTime())) return String(ts);
        var mm = String(d.getMonth() + 1).padStart(2, '0');
        var dd = String(d.getDate()).padStart(2, '0');
        var hh = String(d.getHours()).padStart(2, '0');
        var mi = String(d.getMinutes()).padStart(2, '0');
        return mm + '-' + dd + ' ' + hh + ':' + mi;
    }

    function formatDate(ts) {
        if (!ts) return '—';
        var d = new Date(ts);
        if (isNaN(d.getTime())) return String(ts);
        return d.getFullYear() + '-' +
               String(d.getMonth() + 1).padStart(2, '0') + '-' +
               String(d.getDate()).padStart(2, '0');
    }

    function debounce(fn, wait) {
        var t = null;
        return function () {
            var ctx = this, args = arguments;
            clearTimeout(t);
            t = setTimeout(function () { fn.apply(ctx, args); }, wait);
        };
    }

    function prefersReducedMotion() {
        return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }

    function highlightText(text, query) {
        var safe = escapeHtml(text);
        if (!query) return safe;
        var re = new RegExp('(' + escapeRegExp(query) + ')', 'gi');
        return safe.replace(re, '<mark class="search-hl">$1</mark>');
    }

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

    // ============================================================
    // Toast (uses global.js if available)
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
    // Article helpers
    // ============================================================
    function getArticleVerdict(article) {
        var verdict = null;
        if (article && article.audit_report && article.audit_report.four_pass &&
            article.audit_report.four_pass.verdict) {
            verdict = article.audit_report.four_pass.verdict;
        } else if (article && article.four_pass && article.four_pass.verdict) {
            verdict = article.four_pass.verdict;
        } else if (article && article.verdict) {
            verdict = article.verdict;
        }
        if (!verdict) return null;
        verdict = String(verdict).toLowerCase();
        if (!VERDICT_LABELS.hasOwnProperty(verdict)) return null;
        return verdict;
    }

    function getArticleConfidence(article) {
        var c = article && article.confidence ? String(article.confidence).toLowerCase() : '';
        if (CONFIDENCE.hasOwnProperty(c)) return c;
        return null;
    }

    function getArticleEntityTypes(article) {
        if (!article || !article.entities || typeof article.entities !== 'object') {
            return [];
        }
        var out = [];
        for (var i = 0; i < ENTITY_CONFIG.length; i++) {
            var key = ENTITY_CONFIG[i].key;
            var items = article.entities[key];
            if (Array.isArray(items) && items.length > 0) {
                out.push(key);
            }
        }
        return out;
    }

    function getArticleEntityCount(article) {
        if (!article || !article.entities) return 0;
        var n = 0;
        for (var i = 0; i < ENTITY_CONFIG.length; i++) {
            var items = article.entities[ENTITY_CONFIG[i].key];
            if (Array.isArray(items)) n += items.length;
        }
        return n;
    }

    function getArticleCitationCount(article) {
        if (!article) return 0;
        if (Array.isArray(article.citations)) return article.citations.length;
        if (article.audit_report && Array.isArray(article.audit_report.citations)) {
            return article.audit_report.citations.length;
        }
        if (Array.isArray(article.sources)) return article.sources.length;
        return 0;
    }

    function articleMatchesEntityFilter(article, filterKey) {
        if (filterKey === 'all') return true;
        var types = getArticleEntityTypes(article);
        return types.indexOf(filterKey) !== -1;
    }

    // ============================================================
    // Enhanced article helpers — broker, rating, report metadata
    // ============================================================
    function getArticleBroker(article) {
        if (!article) return null;
        // Direct frontmatter field
        if (article.broker) return String(article.broker).trim();
        // Nested in metadata
        if (article.metadata && article.metadata.broker) return String(article.metadata.broker).trim();
        // In frontmatter object
        if (article.frontmatter && article.frontmatter.broker) return String(article.frontmatter.broker).trim();
        return null;
    }

    function getArticleRating(article) {
        if (!article) return null;
        var raw = null;
        if (article.rating) raw = article.rating;
        else if (article.metadata && article.metadata.rating) raw = article.metadata.rating;
        else if (article.frontmatter && article.frontmatter.rating) raw = article.frontmatter.rating;
        if (!raw) return null;
        var r = ratingOf(raw);
        return r;
    }

    function getArticleRatingKey(article) {
        var r = getArticleRating(article);
        return r ? r.key : null;
    }

    function getArticleReportDate(article) {
        if (!article) return null;
        var d = null;
        if (article.report_date) d = article.report_date;
        else if (article.metadata && article.metadata.report_date) d = article.metadata.report_date;
        else if (article.frontmatter && article.frontmatter.report_date) d = article.frontmatter.report_date;
        if (!d) return null;
        // Normalize: if it's a full timestamp, take the date part
        var s = String(d).trim();
        if (s.indexOf('T') !== -1) s = s.split('T')[0];
        return s;
    }

    function getArticleMetricsCount(article) {
        if (!article) return 0;
        // Direct frontmatter field
        if (typeof article.metrics_count === 'number') return article.metrics_count;
        if (article.metrics_count) {
            var n = parseInt(article.metrics_count, 10);
            if (!isNaN(n)) return n;
        }
        if (article.metadata && article.metadata.metrics_count) {
            var n2 = parseInt(article.metadata.metrics_count, 10);
            if (!isNaN(n2)) return n2;
        }
        if (article.frontmatter && article.frontmatter.metrics_count) {
            var n3 = parseInt(article.frontmatter.metrics_count, 10);
            if (!isNaN(n3)) return n3;
        }
        // Count from body: ## 财务指标 table rows
        var body = article.body || '';
        var metricsSection = body.match(/##\s*财务指标[\s\S]*?(?=##\s|$)/);
        if (metricsSection) {
            var rows = metricsSection[0].split('\n').filter(function (line) {
                return line.trim().startsWith('|') && line.trim().endsWith('|') && line.indexOf('---') === -1 && line.indexOf('指标') === -1;
            });
            return Math.max(0, rows.length);
        }
        return 0;
    }

    function getArticleHasThesis(article) {
        if (!article) return false;
        if (typeof article.has_thesis === 'boolean') return article.has_thesis;
        if (article.metadata && typeof article.metadata.has_thesis === 'boolean') return article.metadata.has_thesis;
        if (article.frontmatter && typeof article.frontmatter.has_thesis === 'boolean') return article.frontmatter.has_thesis;
        // Detect from body
        var body = article.body || '';
        return /##\s*投资逻辑/.test(body);
    }

    function getArticleHasRisks(article) {
        if (!article) return false;
        if (typeof article.has_risks === 'boolean') return article.has_risks;
        if (article.metadata && typeof article.metadata.has_risks === 'boolean') return article.metadata.has_risks;
        if (article.frontmatter && typeof article.frontmatter.has_risks === 'boolean') return article.frontmatter.has_risks;
        var body = article.body || '';
        return /##\s*风险提示/.test(body);
    }

    function getArticleHasPeers(article) {
        if (!article) return false;
        if (typeof article.has_peers === 'boolean') return article.has_peers;
        if (article.metadata && typeof article.metadata.has_peers === 'boolean') return article.metadata.has_peers;
        if (article.frontmatter && typeof article.frontmatter.has_peers === 'boolean') return article.frontmatter.has_peers;
        var body = article.body || '';
        return /##\s*可比公司/.test(body);
    }

    function getArticleRawPaperUrl(article) {
        if (!article) return null;
        // sources frontmatter may contain raw paper path
        var sources = article.sources;
        if (Array.isArray(sources) && sources.length > 0) {
            for (var i = 0; i < sources.length; i++) {
                var s = sources[i];
                if (typeof s === 'string') {
                    // Look for raw paper path (papers/)
                    if (s.indexOf('papers/') !== -1 || s.indexOf('raw/') !== -1) {
                        return s;
                    }
                }
            }
            // Return first source if no paper-specific one found
            if (typeof sources[0] === 'string') return sources[0];
        }
        // Check raw_paper field
        if (article.raw_paper) return article.raw_paper;
        if (article.metadata && article.metadata.raw_paper) return article.metadata.raw_paper;
        // Use article path if it points to a paper
        if (article.path && article.path.indexOf('papers/') !== -1) return article.path;
        return null;
    }

    // Build a valid /api/raw/:topicSlug/:filename URL from a raw paper path.
    // The server route expects exactly 2 segments after /api/raw/. Source paths
    // like "raw/papers/2025-07-15_浙商证券_旭光电子-600353.md" or
    // "/topics/company-600353/raw/papers/foo.md" must be decomposed into
    // topicSlug + filename. (Agent D found this 4-segment vs 2-segment mismatch.)
    function buildRawPaperApiUrl(rawPath, fallbackTopic) {
        if (!rawPath) return null;
        // If already a full URL, return as-is
        if (rawPath.indexOf('http') === 0) return rawPath;
        // Extract filename = last path segment
        var parts = rawPath.split('/');
        var filename = parts[parts.length - 1];
        if (!filename || !filename.match(/^[A-Za-z0-9._-]{1,128}$/)) return null;
        // Extract topicSlug: look for "topics/<slug>" pattern, or use fallback
        var topicSlug = fallbackTopic || '';
        for (var i = 0; i < parts.length - 1; i++) {
            if (parts[i] === 'topics' && parts[i + 1]) {
                topicSlug = parts[i + 1];
                break;
            }
        }
        // If rawPath starts with raw/papers/, the topic is the fallback
        if (!topicSlug && rawPath.indexOf('raw/') === 0) {
            topicSlug = fallbackTopic || '';
        }
        if (!topicSlug) return null;
        return '/api/raw/' + encodeURIComponent(topicSlug) + '/' + encodeURIComponent(filename);
    }

    function getArticleTargetPrice(article) {
        if (!article) return null;
        var body = article.body || '';
        // Try to extract target price from body
        var m = body.match(/目标价[^：:]*[：:]\s*([0-9,.]+)/);
        if (m) return m[1];
        m = body.match(/目标价[^\d]*([0-9,.]+)/);
        if (m) return m[1];
        return null;
    }

    function getArticleMetricValue(article, metricName) {
        if (!article) return null;
        var body = article.body || '';
        // Search in financial metrics table
        var pattern = new RegExp('\\|\\s*' + metricName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*\\|\\s*([^|]+)\\|', 'i');
        var m = body.match(pattern);
        if (m) return m[1].trim();
        return null;
    }

    function articleMatchesBrokerFilter(article, filterKey) {
        if (filterKey === 'all') return true;
        var broker = getArticleBroker(article);
        if (!broker) return false;
        return broker === filterKey;
    }

    function articleMatchesRatingFilter(article, filterKey) {
        if (filterKey === 'all') return true;
        var r = getArticleRating(article);
        if (!r) return false;
        return r.key === filterKey;
    }

    function articleMatchesVerdictFilter(article, filterKey) {
        if (filterKey === 'all') return true;
        var v = getArticleVerdict(article);
        return v === filterKey;
    }

    function articleMatchesConfidenceFilter(article, filterKey) {
        if (filterKey === 'all') return true;
        var c = getArticleConfidence(article);
        return c === filterKey;
    }

    function articleMatchesSearch(article, query) {
        if (!query) return true;
        var q = query.toLowerCase();
        var title = (article.title || '').toLowerCase();
        var summary = (article.summary || '').toLowerCase();
        var tags = Array.isArray(article.tags) ? article.tags.join(' ').toLowerCase() : '';
        var body = (article.body || '').toLowerCase();
        return title.indexOf(q) !== -1 ||
               summary.indexOf(q) !== -1 ||
               tags.indexOf(q) !== -1 ||
               body.indexOf(q) !== -1;
    }

    function applyAllFilters(articles) {
        var out = [];
        for (var i = 0; i < articles.length; i++) {
            var a = articles[i];
            if (!articleMatchesEntityFilter(a, state.entityFilter)) continue;
            if (!articleMatchesVerdictFilter(a, state.verdictFilter)) continue;
            if (!articleMatchesConfidenceFilter(a, state.confidenceFilter)) continue;
            if (!articleMatchesBrokerFilter(a, state.brokerFilter)) continue;
            if (!articleMatchesRatingFilter(a, state.ratingFilter)) continue;
            if (state.hasThesisFilter && !getArticleHasThesis(a)) continue;
            if (state.hasRisksFilter && !getArticleHasRisks(a)) continue;
            if (state.hasMetricsFilter && getArticleMetricsCount(a) === 0) continue;
            if (!articleMatchesSearch(a, state.searchQuery)) continue;
            out.push(a);
        }
        return out;
    }

    function sortArticles(articles) {
        var sorted = articles.slice();
        if (state.sortBy === 'updated') {
            sorted.sort(function (a, b) {
                var ta = new Date(a.updated || a.created || 0).getTime();
                var tb = new Date(b.updated || b.created || 0).getTime();
                return tb - ta;
            });
        } else if (state.sortBy === 'title') {
            sorted.sort(function (a, b) {
                return String(a.title || '').localeCompare(String(b.title || ''));
            });
        } else if (state.sortBy === 'confidence') {
            sorted.sort(function (a, b) {
                var ra = (CONFIDENCE_ORDER[getArticleConfidence(a)] || 0);
                var rb = (CONFIDENCE_ORDER[getArticleConfidence(b)] || 0);
                return rb - ra;
            });
        } else if (state.sortBy === 'entities') {
            sorted.sort(function (a, b) {
                return getArticleEntityCount(b) - getArticleEntityCount(a);
            });
        } else if (state.sortBy === 'metrics') {
            sorted.sort(function (a, b) {
                return getArticleMetricsCount(b) - getArticleMetricsCount(a);
            });
        } else if (state.sortBy === 'report_date') {
            sorted.sort(function (a, b) {
                var da = getArticleReportDate(a) || '';
                var db = getArticleReportDate(b) || '';
                return db.localeCompare(da);
            });
        }
        return sorted;
    }

    // ============================================================
    // Topic select (load list from /api/status)
    // ============================================================
    function loadTopicList() {
        var select = $('topic-select');
        if (!select) return;

        // Restore saved topic if any
        var savedTopic = null;
        try { savedTopic = localStorage.getItem(TOPIC_STORAGE_KEY); } catch (e) {}
        if (savedTopic) state.topic = savedTopic;

        fetch('/api/status', { cache: 'no-store' })
            .then(function (res) { return res.ok ? res.json() : {}; })
            .then(function (data) {
                var topics = (data && data.topics) || [];
                select.innerHTML = '';
                if (topics.length === 0) {
                    var opt = document.createElement('option');
                    opt.value = state.topic;
                    opt.textContent = state.topic;
                    select.appendChild(opt);
                } else {
                    topics.forEach(function (t) {
                        var o = document.createElement('option');
                        var val = typeof t === 'string' ? t : (t.slug || t.value);
                        var label = typeof t === 'string' ? t : (t.label || t.name || t.slug || t.value);
                        if (!val) return;
                        o.value = val;
                        o.textContent = label;
                        if (val === state.topic) o.selected = true;
                        select.appendChild(o);
                    });
                    if (!select.value) select.value = state.topic;
                }
            })
            .catch(function () {
                select.innerHTML = '<option value="' + escapeHtml(state.topic) + '">' + escapeHtml(state.topic) + '</option>';
            });

        select.addEventListener('change', function () {
            state.topic = select.value || state.topic;
            try { localStorage.setItem(TOPIC_STORAGE_KEY, state.topic); } catch (e) {}
            loadWiki();
        });
    }

    // ============================================================
    // Load wiki data
    // ============================================================
    function loadWiki() {
        showLoading();
        hideError();

        fetch('/api/wiki/' + encodeURIComponent(state.topic), { cache: 'no-store' })
            .then(function (res) {
                if (!res.ok) throw new Error('HTTP ' + res.status);
                return res.json();
            })
            .then(function (data) {
                state.data = data || { articles: [], log: [] };
                renderAll();
            })
            .catch(function (err) {
                showError('加载失败：' + (err.message || String(err)));
            });
    }

    function showLoading() {
        var loading = $('articles-loading');
        var grid = $('articles-grid');
        var empty = $('articles-empty');
        if (loading) loading.style.display = '';
        if (grid) grid.hidden = true;
        if (empty) empty.hidden = true;
    }

    function showError(msg) {
        var banner = $('error-banner');
        var messageEl = $('error-message');
        var loading = $('articles-loading');
        if (loading) loading.style.display = 'none';
        if (banner) banner.hidden = false;
        if (messageEl) messageEl.textContent = msg;
    }

    function hideError() {
        var banner = $('error-banner');
        if (banner) banner.hidden = true;
    }

    // ============================================================
    // Render everything
    // ============================================================
    function renderAll() {
        var loading = $('articles-loading');
        if (loading) loading.style.display = 'none';

        var articles = (state.data && state.data.articles) || [];
        renderStats(articles);
        renderArticles();
        renderActivity();
        renderCompareBar();
        if (state.view === 'graph') {
            renderGraph();
        }
    }

    // ============================================================
    // Stats bar
    // ============================================================
    function renderStats(articles) {
        var total = articles.length;
        var entityCount = 0;
        var verdictCounts = { supported: 0, weakened: 0, contradicted: 0, unresolved: 0 };
        var auditedCount = 0;
        var latest = '';

        articles.forEach(function (a) {
            entityCount += getArticleEntityCount(a);
            var v = getArticleVerdict(a);
            if (v) {
                verdictCounts[v]++;
                auditedCount++;
            }
            var u = a.updated || a.created;
            if (u && (!latest || u > latest)) latest = u;
        });

        var statArticles = $('stat-articles');
        var statArticlesSub = $('stat-articles-sub');
        var statEntities = $('stat-entities');
        var statEntitiesSub = $('stat-entities-sub');
        var statAudits = $('stat-audits');
        var statAuditsSub = $('stat-audits-sub');
        var statRecent = $('stat-recent');
        var statRecentSub = $('stat-recent-sub');

        if (statArticles) statArticles.textContent = String(total);
        if (statArticlesSub) statArticlesSub.textContent = total === 0 ? '尚无文章' : '编译完成';

        if (statEntities) statEntities.textContent = String(entityCount);
        if (statEntitiesSub) statEntitiesSub.textContent = '6 类实体';

        if (statAudits) statAudits.textContent = auditedCount > 0 ? String(auditedCount) : '—';
        if (statAuditsSub) {
            if (auditedCount > 0) {
                var supportedPct = Math.round((verdictCounts.supported / auditedCount) * 100);
                statAuditsSub.textContent = '已审计 · ' + supportedPct + '% supported';
            } else {
                statAuditsSub.textContent = '未审计';
            }
        }

        if (statRecent) statRecent.textContent = latest ? formatDate(latest) : '—';
        if (statRecentSub) statRecentSub.textContent = latest ? formatTimestamp(latest) : '最新更新';

        // Enhanced stats: brokers, ratings, metrics, date range
        var brokerSet = {};
        var ratingCounts = { buy: 0, overweight: 0, neutral: 0, underweight: 0, sell: 0, unknown: 0 };
        var totalMetrics = 0;
        var reportDates = [];

        articles.forEach(function (a) {
            var broker = getArticleBroker(a);
            if (broker) brokerSet[broker] = (brokerSet[broker] || 0) + 1;
            var r = getArticleRating(a);
            if (r && ratingCounts.hasOwnProperty(r.key)) ratingCounts[r.key]++;
            else ratingCounts.unknown++;
            totalMetrics += getArticleMetricsCount(a);
            var rd = getArticleReportDate(a);
            if (rd) reportDates.push(rd);
        });

        var uniqueBrokers = Object.keys(brokerSet);
        var statBrokers = $('stat-brokers');
        var statBrokersSub = $('stat-brokers-sub');
        if (statBrokers) statBrokers.textContent = uniqueBrokers.length > 0 ? String(uniqueBrokers.length) : '—';
        if (statBrokersSub) {
            if (uniqueBrokers.length > 0) {
                var topBroker = uniqueBrokers.sort(function (x, y) { return brokerSet[y] - brokerSet[x]; })[0];
                statBrokersSub.textContent = '最多: ' + topBroker + ' (' + brokerSet[topBroker] + ')';
            } else {
                statBrokersSub.textContent = '研报来源';
            }
        }

        // Ratings mini bar chart
        var chartEl = $('stat-ratings-chart');
        var legendEl = $('stat-ratings-legend');
        var ratedCount = ratingCounts.buy + ratingCounts.overweight + ratingCounts.neutral + ratingCounts.underweight + ratingCounts.sell;
        if (chartEl) {
            if (ratedCount === 0 && ratingCounts.unknown === 0) {
                chartEl.innerHTML = '<div class="rb-empty">—</div>';
            } else {
                var maxCount = 0;
                RATING_ORDER.forEach(function (k) { if (ratingCounts[k] > maxCount) maxCount = ratingCounts[k]; });
                if (maxCount === 0) maxCount = 1;
                var chartHtml = '';
                RATING_ORDER.forEach(function (k) {
                    var count = ratingCounts[k] || 0;
                    if (count === 0) return;
                    var heightPct = Math.round((count / maxCount) * 100);
                    var label = k === 'unknown' ? '其他' : (RATING_CONFIG[k] ? RATING_CONFIG[k].label : k);
                    chartHtml += '<div class="rb-bar rating-' + k + '" style="height:' + Math.max(heightPct, 8) + '%" title="' + escapeHtml(label) + ': ' + count + '"></div>';
                });
                chartEl.innerHTML = chartHtml;
            }
        }
        if (legendEl) {
            if (ratedCount === 0 && ratingCounts.unknown === 0) {
                legendEl.innerHTML = '';
            } else {
                var legendHtml = '';
                RATING_ORDER.forEach(function (k) {
                    var count = ratingCounts[k] || 0;
                    if (count === 0) return;
                    var label = k === 'unknown' ? '其他' : (RATING_CONFIG[k] ? RATING_CONFIG[k].label : k);
                    var color = k === 'unknown' ? 'var(--rule-strong)' : (RATING_CONFIG[k] ? RATING_CONFIG[k].color : '#8C8682');
                    legendHtml += '<span class="rl-item"><span class="rl-dot" style="background:' + color + '"></span>' + escapeHtml(label) + ' ' + count + '</span>';
                });
                legendEl.innerHTML = legendHtml;
            }
        }

        // Total metrics
        var statMetrics = $('stat-metrics');
        var statMetricsSub = $('stat-metrics-sub');
        if (statMetrics) statMetrics.textContent = totalMetrics > 0 ? String(totalMetrics) : '—';
        if (statMetricsSub) statMetricsSub.textContent = totalMetrics > 0 ? '已提取 · 平均 ' + (articles.length > 0 ? Math.round(totalMetrics / articles.length) : 0) + ' 篇' : '尚无指标';

        // Date range
        var statDateRange = $('stat-date-range');
        var statDateRangeSub = $('stat-date-range-sub');
        if (statDateRange) {
            if (reportDates.length > 0) {
                reportDates.sort();
                var oldest = reportDates[0];
                var newest = reportDates[reportDates.length - 1];
                if (reportDates.length === 1) {
                    statDateRange.textContent = oldest;
                } else {
                    statDateRange.textContent = oldest.slice(2) + '→' + newest.slice(2);
                }
            } else {
                statDateRange.textContent = '—';
            }
        }
        if (statDateRangeSub) {
            if (reportDates.length > 0) {
                statDateRangeSub.textContent = reportDates.length + ' 份研报';
            } else {
                statDateRangeSub.textContent = '报告日期范围';
            }
        }

        // Populate broker filter dropdown
        var brokerFilter = $('broker-filter');
        if (brokerFilter) {
            var currentBroker = state.brokerFilter;
            var brokerHtml = '<option value="all">全部券商</option>';
            uniqueBrokers.sort().forEach(function (b) {
                brokerHtml += '<option value="' + escapeHtml(b) + '"' + (b === currentBroker ? ' selected' : '') + '>' + escapeHtml(b) + ' (' + brokerSet[b] + ')</option>';
            });
            // Only update if content changed (avoid resetting selection during typing)
            if (brokerFilter.getAttribute('data-broker-count') !== String(uniqueBrokers.length)) {
                brokerFilter.innerHTML = brokerHtml;
                brokerFilter.value = currentBroker;
                brokerFilter.setAttribute('data-broker-count', String(uniqueBrokers.length));
            }
        }
    }

    // ============================================================
    // Articles render (cards + list)
    // ============================================================
    function renderArticles() {
        var articles = (state.data && state.data.articles) || [];
        var filtered = sortArticles(applyAllFilters(articles));

        renderCardsView(filtered);
        renderListView(filtered);
        if (state.view === 'graph') {
            renderGraph();
        }
    }

    function renderCardsView(articles) {
        var grid = $('articles-grid');
        var empty = $('articles-empty');
        if (!grid) return;

        if (articles.length === 0) {
            grid.hidden = true;
            if (empty) empty.hidden = false;
            return;
        }
        grid.hidden = false;
        if (empty) empty.hidden = true;

        var html = '';
        articles.forEach(function (article, i) {
            var verdict = getArticleVerdict(article);
            var confidence = getArticleConfidence(article);
            var conf = confOf(confidence);
            var title = article.title || article.slug || 'Untitled';
            var summary = article.summary || '';
            var updated = article.updated || article.created || '';
            var citationCount = getArticleCitationCount(article);
            var entityCount = getArticleEntityCount(article);
            var entityTypes = getArticleEntityTypes(article);
            var tags = Array.isArray(article.tags) ? article.tags : [];
            var category = article.category || 'concept';

            var verdictCls = verdict ? 'verdict-' + verdict : '';
            var slug = article.slug || '';
            var isSelected = state.selectedForCompare.indexOf(slug) !== -1;

            html += '<article class="article-card ' + verdictCls + '" data-slug="' + escapeHtml(slug) + '" data-path="' + escapeHtml(article.path || '') + '" tabindex="0" role="button" aria-label="' + escapeHtml(title) + '">';
            // Compare checkbox
            html += '<label class="compare-checkbox-wrap' + (isSelected ? ' selected' : '') + '" data-compare-slug="' + escapeHtml(slug) + '" title="选择进行对比" onclick="event.stopPropagation()">';
            html += '<input type="checkbox" class="compare-cb"' + (isSelected ? ' checked' : '') + '>';
            html += '<span>对比</span>';
            html += '</label>';
            html += '<div class="article-card-head">';
            html += '<span class="article-category">' + escapeHtml(category) + '</span>';
            if (confidence) {
                html += '<span class="article-confidence ' + confidence + '" style="color:' + conf.color + '">' + conf.label + '</span>';
            }
            html += '</div>';
            html += '<h3 class="article-title">' + highlightText(title, state.searchQuery) + '</h3>';
            if (summary) {
                html += '<p class="article-summary">' + highlightText(truncate(summary, 200), state.searchQuery) + '</p>';
            }
            // Enhanced badges: broker, rating, metrics count, report date
            var broker = getArticleBroker(article);
            var rating = getArticleRating(article);
            var metricsCount = getArticleMetricsCount(article);
            var hasThesis = getArticleHasThesis(article);
            var hasRisks = getArticleHasRisks(article);
            var hasPeers = getArticleHasPeers(article);
            var reportDate = getArticleReportDate(article);
            if (broker || rating || metricsCount > 0 || reportDate) {
                html += '<div class="article-badges">';
                if (broker) html += '<span class="badge badge-broker">' + escapeHtml(broker) + '</span>';
                if (rating) html += '<span class="badge badge-rating rating-' + rating.key + '">' + escapeHtml(rating.label) + '</span>';
                if (metricsCount > 0) html += '<span class="badge badge-metrics"><span class="badge-num">' + metricsCount + '</span> 项指标</span>';
                if (reportDate) html += '<span class="badge">◷ ' + escapeHtml(reportDate) + '</span>';
                html += '</div>';
            }
            // Feature tags
            if (hasThesis || hasRisks || hasPeers) {
                html += '<div class="feature-tags">';
                if (hasThesis) html += '<span class="feature-tag tag-thesis">投资逻辑</span>';
                if (hasRisks) html += '<span class="feature-tag tag-risks">风险</span>';
                if (hasPeers) html += '<span class="feature-tag tag-peers">可比</span>';
                html += '</div>';
            }
            // Entity dots
            if (entityTypes.length > 0) {
                html += '<div class="article-meta" style="border-top:none;padding-top:0;">';
                ENTITY_CONFIG.forEach(function (cfg) {
                    if (entityTypes.indexOf(cfg.key) !== -1) {
                        html += '<span class="article-entity-dot" style="background:' + cfg.color + '" title="' + escapeHtml(cfg.label) + '"></span>';
                    }
                });
                html += '<span style="margin-left:6px">×' + entityCount + '</span>';
                html += '</div>';
            }
            html += '<div class="article-meta">';
            html += '<span class="article-meta-item">◷ ' + escapeHtml(formatDate(updated)) + '</span>';
            if (citationCount > 0) {
                html += '<span class="article-meta-item">▤ ' + citationCount + '</span>';
            }
            if (verdict) {
                html += '<span class="article-meta-item" style="color:' + VERDICT_COLORS[verdict] + '">' + VERDICT_LABELS[verdict] + '</span>';
            }
            html += '</div>';
            if (tags.length > 0) {
                html += '<div class="article-meta" style="border-top:none;padding-top:0;flex-wrap:wrap;">';
                tags.slice(0, 4).forEach(function (tag) {
                    html += '<span class="article-tag">' + escapeHtml(tag) + '</span>';
                });
                if (tags.length > 4) {
                    html += '<span class="article-tag">+' + (tags.length - 4) + '</span>';
                }
                html += '</div>';
            }
            html += '</article>';
        });
        grid.innerHTML = html;

        // Wire up clicks
        grid.querySelectorAll('.article-card').forEach(function (card) {
            card.addEventListener('click', function (e) {
                // Ignore clicks on the compare checkbox or its label
                if (e.target.closest('.compare-checkbox-wrap')) return;
                openArticleModal(card.getAttribute('data-slug'), card.getAttribute('data-path'));
            });
            card.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    card.click();
                }
            });
        });
        // Wire up compare checkboxes
        grid.querySelectorAll('.compare-checkbox-wrap').forEach(function (label) {
            label.addEventListener('click', function (e) {
                e.stopPropagation();
                e.preventDefault();
                var cb = label.querySelector('.compare-cb');
                if (!cb) return;
                cb.checked = !cb.checked;
                toggleArticleSelection(label.getAttribute('data-compare-slug'));
            });
        });
    }

    function renderListView(articles) {
        var list = $('articles-list');
        var empty = $('list-empty');
        if (!list) return;

        if (articles.length === 0) {
            list.hidden = true;
            if (empty) empty.hidden = false;
            return;
        }
        list.hidden = false;
        if (empty) empty.hidden = true;

        var html = '';
        articles.forEach(function (article, i) {
            var verdict = getArticleVerdict(article);
            var confidence = getArticleConfidence(article);
            var title = article.title || article.slug || 'Untitled';
            var summary = article.summary || '';
            var updated = article.updated || article.created || '';

            html += '<div class="article-row" data-slug="' + escapeHtml(article.slug || '') + '" data-path="' + escapeHtml(article.path || '') + '" tabindex="0" role="button" aria-label="' + escapeHtml(title) + '">';
            html += '<div class="article-row-num">' + (i + 1) + '</div>';
            html += '<div>';
            html += '<div class="article-row-title">' + highlightText(title, state.searchQuery) + '</div>';
            if (summary) {
                html += '<div class="article-row-summary">' + highlightText(truncate(summary, 120), state.searchQuery) + '</div>';
            }
            // Broker + rating badges
            var lvBroker = getArticleBroker(article);
            var lvRating = getArticleRating(article);
            var lvMetrics = getArticleMetricsCount(article);
            if (lvBroker || lvRating || lvMetrics > 0) {
                html += '<div style="margin-top:3px;display:flex;gap:4px;flex-wrap:wrap;">';
                if (lvBroker) html += '<span style="font-family:var(--font-mono);font-size:0.625rem;color:var(--cobalt);background:var(--cobalt-tint);padding:1px 5px;border-radius:2px;">' + escapeHtml(lvBroker) + '</span>';
                if (lvRating) html += '<span style="font-family:var(--font-mono);font-size:0.625rem;color:#fff;background:' + lvRating.color + ';padding:1px 5px;border-radius:2px;">' + escapeHtml(lvRating.label) + '</span>';
                if (lvMetrics > 0) html += '<span style="font-family:var(--font-mono);font-size:0.625rem;color:var(--ink-2);background:var(--paper-2);padding:1px 5px;border-radius:2px;">' + lvMetrics + ' 指标</span>';
                html += '</div>';
            }
            html += '</div>';
            html += '<div class="article-row-meta">' + escapeHtml(formatDate(updated)) + '</div>';
            if (verdict) {
                html += '<div class="article-row-verdict ' + verdict + '">' + VERDICT_LABELS[verdict] + '</div>';
            } else if (confidence) {
                html += '<div class="article-row-verdict unresolved">' + (confOf(confidence).label) + '</div>';
            } else {
                html += '<div class="article-row-verdict unresolved">—</div>';
            }
            html += '</div>';
        });
        list.innerHTML = html;

        list.querySelectorAll('.article-row').forEach(function (row) {
            row.addEventListener('click', function () {
                openArticleModal(row.getAttribute('data-slug'), row.getAttribute('data-path'));
            });
            row.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    row.click();
                }
            });
        });
    }

    // ============================================================
    // Activity log
    // ============================================================
    function renderActivity() {
        var log = (state.data && state.data.log) || (state.data && state.data.activity_log) || [];
        var list = $('activity-list');
        var empty = $('activity-empty');
        var countEl = $('timeline-count');
        if (!list) return;

        if (countEl) countEl.textContent = log.length + ' entries';

        if (log.length === 0) {
            list.hidden = true;
            if (empty) empty.hidden = false;
            return;
        }
        list.hidden = false;
        if (empty) empty.hidden = true;

        var html = '';
        log.forEach(function (entry) {
            var date = entry.date || entry.timestamp || entry.created_at || '';
            var op = entry.operation || entry.op || entry.type || 'query';
            var desc = entry.description || entry.message || entry.detail || '';
            var meta = entry.meta || entry.user || '';
            var opLabel = OP_LABELS[op] || op;

            html += '<div class="activity-row">';
            html += '<div class="activity-date">' + escapeHtml(formatTimestamp(date)) + '</div>';
            html += '<div class="activity-op ' + escapeHtml(op) + '">' + escapeHtml(opLabel) + '</div>';
            html += '<div class="activity-desc">' + escapeHtml(desc) + '</div>';
            html += '<div class="activity-meta">' + escapeHtml(meta) + '</div>';
            html += '</div>';
        });
        list.innerHTML = html;
    }

    // ============================================================
    // Force-directed SVG graph
    // ------------------------------------------------------------
    // Build DOM ONCE in setupGraphDOM(), then update positions each
    // animation frame via transform attributes. Node/edge caps:
    // MAX_GRAPH_NODES=50, MAX_GRAPH_EDGES=200.
    // ============================================================
    function buildGraphData() {
        var articles = (state.data && state.data.articles) || [];
        var nodes = [];
        var edges = [];
        var entityNodeIndex = {}; // {entityKey|name: nodeIndex}

        // Article nodes
        articles.forEach(function (article, i) {
            if (nodes.length >= MAX_GRAPH_NODES) return;
            var verdict = getArticleVerdict(article) || 'unresolved';
            var title = article.title || article.slug || 'Article ' + (i + 1);
            nodes.push({
                id: 'a-' + (article.slug || i),
                kind: 'article',
                label: truncate(title, 28),
                fullLabel: title,
                color: VERDICT_COLORS[verdict],
                radius: 10,
                article: article,
                x: 0, y: 0, vx: 0, vy: 0
            });
        });

        // Entity nodes + edges (article → entity)
        articles.forEach(function (article, i) {
            if (!article.entities) return;
            ENTITY_CONFIG.forEach(function (cfg) {
                var items = article.entities[cfg.key];
                if (!Array.isArray(items)) return;
                items.forEach(function (item) {
                    var name = (typeof item === 'string') ? item : (item.name || item.value || '');
                    if (!name) return;
                    var nodeKey = cfg.key + '|' + name;
                    if (!entityNodeIndex.hasOwnProperty(nodeKey)) {
                        if (nodes.length >= MAX_GRAPH_NODES) return;
                        entityNodeIndex[nodeKey] = nodes.length;
                        nodes.push({
                            id: 'e-' + nodeKey,
                            kind: 'entity',
                            entityKey: cfg.key,
                            label: truncate(name, 22),
                            fullLabel: name + ' (' + cfg.label + ')',
                            color: cfg.color,
                            radius: 6,
                            article: null,
                            x: 0, y: 0, vx: 0, vy: 0
                        });
                    }
                    if (edges.length >= MAX_GRAPH_EDGES) return;
                    edges.push({
                        source: i,
                        target: entityNodeIndex[nodeKey]
                    });
                });
            });
        });

        return { nodes: nodes, edges: edges };
    }

    function setupGraphDOM() {
        var svg = $('graph-svg');
        var edgesG = $('graph-edges');
        var nodesG = $('graph-nodes');
        var tooltip = $('graph-tooltip');
        if (!svg || !edgesG || !nodesG) return false;

        var rect = svg.getBoundingClientRect();
        graphState.svg = svg;
        graphState.edgesG = edgesG;
        graphState.nodesG = nodesG;
        graphState.tooltip = tooltip;
        graphState.width = rect.width;
        graphState.height = rect.height;
        graphState.initialized = true;
        return true;
    }

    function renderGraph() {
        var svg = $('graph-svg');
        var empty = $('graph-empty');
        if (!svg) return;

        if (!setupGraphDOM()) return;

        var data = buildGraphData();
        graphState.nodes = data.nodes;
        graphState.edges = data.edges;

        if (data.nodes.length === 0) {
            if (empty) empty.hidden = false;
            graphState.edgesG.innerHTML = '';
            graphState.nodesG.innerHTML = '';
            return;
        }
        if (empty) empty.hidden = true;

        // Initialize positions in a circle
        var cx = graphState.width / 2;
        var cy = graphState.height / 2;
        var radius = Math.min(graphState.width, graphState.height) / 3;
        data.nodes.forEach(function (n, i) {
            var angle = (i / data.nodes.length) * Math.PI * 2;
            n.x = cx + Math.cos(angle) * radius + (Math.random() - 0.5) * 20;
            n.y = cy + Math.sin(angle) * radius + (Math.random() - 0.5) * 20;
            n.vx = 0; n.vy = 0;
        });

        // Build edge DOM ONCE
        graphState.edgesG.innerHTML = '';
        data.edges.forEach(function (e) {
            var line = svgEl('line', {
                'class': 'edge',
                'data-source': e.source,
                'data-target': e.target,
                x1: '0', y1: '0', x2: '0', y2: '0'
            });
            e.el = line;
            graphState.edgesG.appendChild(line);
        });

        // Build node DOM ONCE (group: circle + label)
        graphState.nodesG.innerHTML = '';
        data.nodes.forEach(function (n) {
            var g = svgEl('g', {
                'class': 'node-group',
                'data-node-id': n.id,
                transform: 'translate(0,0)'
            });
            var circle = svgEl('circle', {
                'class': 'node-circle',
                cx: '0', cy: '0',
                r: String(n.radius),
                fill: n.color
            });
            var label = svgEl('text', {
                'class': 'node-label',
                x: '0', y: String(n.radius + 12),
                'text-anchor': 'middle'
            });
            label.textContent = n.label;
            g.appendChild(circle);
            g.appendChild(label);
            n.el = g;
            n.circleEl = circle;
            n.labelEl = label;

            // Interactions
            g.addEventListener('mouseenter', function (ev) {
                highlightNode(n);
                showGraphTooltip(n, ev);
            });
            g.addEventListener('mousemove', function (ev) {
                moveGraphTooltip(ev);
            });
            g.addEventListener('mouseleave', function () {
                unhighlightAll();
                hideGraphTooltip();
            });
            g.addEventListener('click', function () {
                if (n.kind === 'article' && n.article) {
                    openArticleModal(n.article.slug, n.article.path);
                }
            });
            // Drag
            g.addEventListener('mousedown', function (ev) {
                startDrag(n, ev);
            });

            graphState.nodesG.appendChild(g);
        });

        graphState.alpha = 1;
        if (!graphState.running) {
            graphState.running = true;
            requestAnimationFrame(stepGraph);
        }
    }

    function stepGraph() {
        if (!graphState.initialized || graphState.nodes.length === 0) {
            graphState.running = false;
            return;
        }

        var nodes = graphState.nodes;
        var edges = graphState.edges;
        var width = graphState.width;
        var height = graphState.height;
        var alpha = graphState.alpha;
        var center = { x: width / 2, y: height / 2 };

        // Repulsion (O(n²) — capped at MAX_GRAPH_NODES so fine)
        for (var i = 0; i < nodes.length; i++) {
            for (var j = i + 1; j < nodes.length; j++) {
                var a = nodes[i], b = nodes[j];
                var dx = b.x - a.x;
                var dy = b.y - a.y;
                var dist2 = dx * dx + dy * dy;
                if (dist2 < 0.01) {
                    dx = (Math.random() - 0.5) * 0.5;
                    dy = (Math.random() - 0.5) * 0.5;
                    dist2 = 0.25;
                }
                var dist = Math.sqrt(dist2);
                var force = (alpha * 800) / dist2;
                var fx = (dx / dist) * force;
                var fy = (dy / dist) * force;
                a.vx -= fx; a.vy -= fy;
                b.vx += fx; b.vy += fy;
            }
        }

        // Attraction (edges)
        for (var k = 0; k < edges.length; k++) {
            var s = nodes[edges[k].source];
            var t = nodes[edges[k].target];
            if (!s || !t) continue;
            var dx = t.x - s.x;
            var dy = t.y - s.y;
            var dist = Math.sqrt(dx * dx + dy * dy) || 0.01;
            var targetDist = 80;
            var force = (dist - targetDist) * 0.04 * alpha;
            var fx = (dx / dist) * force;
            var fy = (dy / dist) * force;
            s.vx += fx; s.vy += fy;
            t.vx -= fx; t.vy -= fy;
        }

        // Centering + integration
        for (var m = 0; m < nodes.length; m++) {
            var n = nodes[m];
            // Center gravity
            n.vx += (center.x - n.x) * 0.005 * alpha;
            n.vy += (center.y - n.y) * 0.005 * alpha;
            // Damping
            n.vx *= 0.85;
            n.vy *= 0.85;
            // Dragged node skips integration
            if (graphState.dragNode === n) continue;
            n.x += n.vx;
            n.y += n.vy;
            // Bounds
            var r = n.radius + 4;
            if (n.x < r) { n.x = r; n.vx *= -0.5; }
            if (n.x > width - r) { n.x = width - r; n.vx *= -0.5; }
            if (n.y < r) { n.y = r; n.vy *= -0.5; }
            if (n.y > height - r) { n.y = height - r; n.vy *= -0.5; }
        }

        // Update DOM positions
        for (var p = 0; p < nodes.length; p++) {
            var node = nodes[p];
            if (node.el) {
                node.el.setAttribute('transform', 'translate(' + node.x.toFixed(2) + ',' + node.y.toFixed(2) + ')');
            }
        }
        for (var q = 0; q < edges.length; q++) {
            var e = edges[q];
            var sn = nodes[e.source];
            var tn = nodes[e.target];
            if (e.el && sn && tn) {
                e.el.setAttribute('x1', sn.x.toFixed(2));
                e.el.setAttribute('y1', sn.y.toFixed(2));
                e.el.setAttribute('x2', tn.x.toFixed(2));
                e.el.setAttribute('y2', tn.y.toFixed(2));
            }
        }

        // Cool down
        graphState.alpha *= 0.985;
        if (graphState.alpha < 0.005) {
            graphState.running = false;
            return;
        }
        requestAnimationFrame(stepGraph);
    }

    function highlightNode(node) {
        // Highlight connected edges and neighbor nodes
        var edges = graphState.edges;
        var nodes = graphState.nodes;
        var neighborIds = {};
        neighborIds[node.id] = true;
        edges.forEach(function (e) {
            var s = nodes[e.source];
            var t = nodes[e.target];
            if (!s || !t) return;
            if (s.id === node.id) {
                if (e.el) e.el.classList.add('highlighted');
                neighborIds[t.id] = true;
            } else if (t.id === node.id) {
                if (e.el) e.el.classList.add('highlighted');
                neighborIds[s.id] = true;
            }
        });
        nodes.forEach(function (n) {
            if (n.circleEl) {
                if (neighborIds[n.id]) {
                    n.circleEl.setAttribute('stroke-width', '3');
                } else {
                    n.circleEl.setAttribute('stroke-width', '2');
                }
            }
            if (n.labelEl) {
                if (neighborIds[n.id]) {
                    n.labelEl.classList.add('highlighted');
                } else {
                    n.labelEl.classList.remove('highlighted');
                }
            }
        });
    }

    function unhighlightAll() {
        graphState.edges.forEach(function (e) {
            if (e.el) e.el.classList.remove('highlighted');
        });
        graphState.nodes.forEach(function (n) {
            if (n.circleEl) n.circleEl.setAttribute('stroke-width', '2');
            if (n.labelEl) n.labelEl.classList.remove('highlighted');
        });
    }

    function showGraphTooltip(node, ev) {
        var tooltip = graphState.tooltip;
        if (!tooltip) return;
        var text = node.fullLabel || node.label || '';
        if (node.kind === 'article') {
            var v = getArticleVerdict(node.article);
            text += v ? ' · ' + VERDICT_LABELS[v] : '';
        }
        tooltip.textContent = text;
        tooltip.style.display = 'block';
        moveGraphTooltip(ev);
    }

    function moveGraphTooltip(ev) {
        var tooltip = graphState.tooltip;
        if (!tooltip || tooltip.style.display === 'none') return;
        var wrap = tooltip.parentNode;
        var rect = wrap.getBoundingClientRect();
        var x = ev.clientX - rect.left + 12;
        var y = ev.clientY - rect.top + 12;
        var tw = tooltip.offsetWidth;
        var th = tooltip.offsetHeight;
        if (x + tw > rect.width - 8) x = rect.width - tw - 8;
        if (y + th > rect.height - 8) y = ev.clientY - rect.top - th - 8;
        tooltip.style.left = x + 'px';
        tooltip.style.top = y + 'px';
    }

    function hideGraphTooltip() {
        if (graphState.tooltip) graphState.tooltip.style.display = 'none';
    }

    function startDrag(node, ev) {
        ev.preventDefault();
        graphState.dragNode = node;
        graphState.alpha = Math.max(graphState.alpha, 0.4);
        if (!graphState.running) {
            graphState.running = true;
            requestAnimationFrame(stepGraph);
        }
        var svg = graphState.svg;
        var rect = svg.getBoundingClientRect();
        var onMove = function (e) {
            var x = e.clientX - rect.left;
            var y = e.clientY - rect.top;
            node.x = x; node.y = y;
            node.vx = 0; node.vy = 0;
        };
        var onUp = function () {
            graphState.dragNode = null;
            document.removeEventListener('mousemove', onMove);
            document.removeEventListener('mouseup', onUp);
        };
        document.addEventListener('mousemove', onMove);
        document.addEventListener('mouseup', onUp);
    }

    function resetGraph() {
        if (!graphState.initialized) return;
        var nodes = graphState.nodes;
        var cx = graphState.width / 2;
        var cy = graphState.height / 2;
        var radius = Math.min(graphState.width, graphState.height) / 3;
        nodes.forEach(function (n, i) {
            var angle = (i / nodes.length) * Math.PI * 2;
            n.x = cx + Math.cos(angle) * radius;
            n.y = cy + Math.sin(angle) * radius;
            n.vx = 0; n.vy = 0;
        });
        graphState.alpha = 1;
        if (!graphState.running) {
            graphState.running = true;
            requestAnimationFrame(stepGraph);
        }
    }

    // ============================================================
    // Article modal
    // ============================================================
    function openArticleModal(slug, path) {
        var articles = (state.data && state.data.articles) || [];
        var article = null;
        for (var i = 0; i < articles.length; i++) {
            if (articles[i].slug === slug || articles[i].path === path) {
                article = articles[i];
                break;
            }
        }
        if (!article) return;

        var titleEl = $('modal-title');
        var metaEl = $('modal-meta');
        var bodyEl = $('modal-body');
        var sourceEl = $('modal-source');
        var backdrop = $('modal-backdrop');
        if (!titleEl || !bodyEl || !backdrop) return;

        titleEl.textContent = article.title || article.slug || '—';

        var metaParts = [];
        var v = getArticleVerdict(article);
        if (v) metaParts.push(VERDICT_LABELS[v]);
        var c = getArticleConfidence(article);
        if (c) metaParts.push(confOf(c).label);
        var broker = getArticleBroker(article);
        if (broker) metaParts.push(broker);
        var rating = getArticleRating(article);
        if (rating) metaParts.push(rating.label);
        var reportDate = getArticleReportDate(article);
        if (reportDate) metaParts.push(reportDate);
        if (article.updated) metaParts.push(formatDate(article.updated));
        if (article.category) metaParts.push(article.category);
        metaEl.textContent = metaParts.join(' · ');

        var body = article.body || article.summary || '';
        bodyEl.innerHTML = simpleMarkdownToHtml(body);

        // Render TOC sidebar from section headers
        renderModalToc(body);

        sourceEl.textContent = article.path ? 'src: ' + article.path : (article.slug || '');

        backdrop.classList.add('open');
        document.body.style.overflow = 'hidden';

        // Wire up copy / open
        var copyBtn = $('modal-copy');
        var openBtn = $('modal-open');
        if (copyBtn) {
            copyBtn.onclick = function () {
                copyToClipboard('# ' + (article.title || '') + '\n\n' + body).then(function () {
                    toast('已复制文章', 'success');
                }).catch(function () { toast('复制失败', 'error'); });
            };
        }
        if (openBtn) {
            openBtn.onclick = function () {
                if (article.path) {
                    var rawUrl = buildRawPaperApiUrl(article.path, article.topic || state.topic);
                    if (rawUrl) {
                        window.open(rawUrl, '_blank', 'noopener');
                    } else {
                        toast('无法解析研报路径', 'warning');
                    }
                } else {
                    toast('未提供文件路径', 'warning');
                }
            };
        }
        // Wire up "查看原始研报" button
        var rawReportBtn = $('modal-raw-report');
        if (rawReportBtn) {
            var rawPaperUrl = getArticleRawPaperUrl(article);
            if (rawPaperUrl) {
                rawReportBtn.disabled = false;
                rawReportBtn.onclick = function () {
                    var url = buildRawPaperApiUrl(rawPaperUrl, article.topic || state.topic);
                    if (url) {
                        window.open(url, '_blank', 'noopener');
                    } else {
                        toast('无法解析研报路径', 'warning');
                    }
                };
            } else {
                rawReportBtn.disabled = true;
                rawReportBtn.onclick = null;
            }
        }
    }

    function closeModal() {
        var backdrop = $('modal-backdrop');
        if (!backdrop) return;
        backdrop.classList.remove('open');
        document.body.style.overflow = '';
        // Hide TOC when closing
        var toc = $('modal-toc');
        if (toc) toc.classList.remove('visible');
    }

    // ============================================================
    // Modal TOC — build sidebar from markdown headers
    // ============================================================
    function renderModalToc(md) {
        var tocEl = $('modal-toc');
        var navEl = $('modal-toc-nav');
        var bodyEl = $('modal-body');
        if (!tocEl || !navEl || !bodyEl) return;

        var headers = [];
        var lines = (md || '').split('\n');
        for (var i = 0; i < lines.length; i++) {
            var line = lines[i];
            var m = line.match(/^(#{1,4})\s+(.+)$/);
            if (m) {
                headers.push({ level: m[1].length, text: m[2].trim(), id: 'toc-h-' + i });
            }
        }

        if (headers.length < 2) {
            tocEl.classList.remove('visible');
            navEl.innerHTML = '';
            return;
        }

        tocEl.classList.add('visible');
        var html = '';
        headers.forEach(function (h, idx) {
            var cls = 'toc-item toc-h' + h.level;
            html += '<a class="' + cls + '" data-toc-idx="' + idx + '" data-toc-line="' + escapeHtml(h.id) + '">' + escapeHtml(h.text) + '</a>';
        });
        navEl.innerHTML = html;

        // Wire up TOC clicks — scroll to the header in the body
        navEl.querySelectorAll('.toc-item').forEach(function (item) {
            item.addEventListener('click', function (e) {
                e.preventDefault();
                var idx = parseInt(item.getAttribute('data-toc-idx'), 10);
                if (isNaN(idx) || !headers[idx]) return;
                // Find the corresponding header element in the rendered body
                var headerEls = bodyEl.querySelectorAll('h1, h2, h3, h4');
                if (headerEls[idx]) {
                    headerEls[idx].scrollIntoView({ behavior: 'smooth', block: 'start' });
                }
            });
        });
    }

    // ============================================================
    // Comparison view — select 2+ articles and compare
    // ============================================================
    function toggleArticleSelection(slug) {
        if (!slug) return;
        var idx = state.selectedForCompare.indexOf(slug);
        if (idx === -1) {
            state.selectedForCompare.push(slug);
        } else {
            state.selectedForCompare.splice(idx, 1);
        }
        renderCompareBar();
        // Update card checkbox states without full re-render
        var grid = $('articles-grid');
        if (grid) {
            grid.querySelectorAll('.compare-checkbox-wrap').forEach(function (label) {
                var s = label.getAttribute('data-compare-slug');
                var selected = state.selectedForCompare.indexOf(s) !== -1;
                label.classList.toggle('selected', selected);
                var cb = label.querySelector('.compare-cb');
                if (cb) cb.checked = selected;
            });
        }
    }

    function renderCompareBar() {
        var bar = $('compare-bar');
        var countEl = $('compare-count');
        var namesEl = $('compare-names');
        var goBtn = $('compare-go-btn');
        if (!bar) return;

        var count = state.selectedForCompare.length;
        if (count === 0) {
            bar.classList.remove('visible');
            return;
        }
        bar.classList.add('visible');
        if (countEl) countEl.textContent = String(count);
        if (namesEl) {
            var articles = (state.data && state.data.articles) || [];
            var names = state.selectedForCompare.map(function (slug) {
                for (var i = 0; i < articles.length; i++) {
                    if (articles[i].slug === slug) {
                        return articles[i].title || articles[i].slug || '?';
                    }
                }
                return slug;
            });
            namesEl.textContent = names.join(' · ');
        }
        if (goBtn) goBtn.disabled = count < 2;
    }

    function clearComparison() {
        state.selectedForCompare = [];
        renderCompareBar();
        // Update card checkbox states
        var grid = $('articles-grid');
        if (grid) {
            grid.querySelectorAll('.compare-checkbox-wrap').forEach(function (label) {
                label.classList.remove('selected');
                var cb = label.querySelector('.compare-cb');
                if (cb) cb.checked = false;
            });
        }
        toast('已清除对比选择', 'info', 1500);
    }

    function openCompareModal() {
        if (state.selectedForCompare.length < 2) {
            toast('请至少选择 2 篇文章进行对比', 'warning');
            return;
        }
        var articles = (state.data && state.data.articles) || [];
        var selected = [];
        for (var i = 0; i < articles.length; i++) {
            if (state.selectedForCompare.indexOf(articles[i].slug) !== -1) {
                selected.push(articles[i]);
            }
        }
        if (selected.length < 2) {
            toast('找不到选中的文章', 'error');
            return;
        }

        var backdrop = $('compare-modal-backdrop');
        var subEl = $('compare-modal-sub');
        var contentEl = $('compare-modal-content');
        if (!backdrop || !contentEl) return;

        if (subEl) subEl.textContent = selected.length + ' 篇研报对比';

        var html = renderCompareTable(selected);
        contentEl.innerHTML = html;

        backdrop.classList.add('open');
        document.body.style.overflow = 'hidden';
    }

    function closeCompareModal() {
        var backdrop = $('compare-modal-backdrop');
        if (!backdrop) return;
        backdrop.classList.remove('open');
        document.body.style.overflow = '';
    }

    function renderCompareTable(articles) {
        if (!articles || articles.length < 2) {
            return '<div class="compare-empty">需要至少 2 篇文章进行对比</div>';
        }

        // Define comparison rows
        var rows = [
            { label: '券商', get: function (a) { var b = getArticleBroker(a); return b || '—'; } },
            { label: '评级', get: function (a) { var r = getArticleRating(a); return r ? r.label : '—'; }, cellClass: 'cell-rating' },
            { label: '报告日期', get: function (a) { var d = getArticleReportDate(a); return d || '—'; } },
            { label: '指标数', get: function (a) { var n = getArticleMetricsCount(a); return n > 0 ? String(n) : '—'; } },
            { label: '置信度', get: function (a) { var c = getArticleConfidence(a); return c ? confOf(c).label : '—'; } },
            { label: '审计判决', get: function (a) { var v = getArticleVerdict(a); return v ? VERDICT_LABELS[v] : '—'; } },
            { label: '目标价', get: function (a) { return getArticleTargetPrice(a) || '—'; }, cellClass: 'cell-rating' },
            { label: '更新时间', get: function (a) { var u = a.updated || a.created; return u ? formatDate(u) : '—'; } },
            { label: '投资逻辑', get: function (a) { return getArticleHasThesis(a) ? '✓ 有' : '— 无'; } },
            { label: '风险提示', get: function (a) { return getArticleHasRisks(a) ? '✓ 有' : '— 无'; } },
            { label: '可比公司', get: function (a) { return getArticleHasPeers(a) ? '✓ 有' : '— 无'; } },
            { label: '实体数', get: function (a) { return String(getArticleEntityCount(a)); } },
            { label: '引用数', get: function (a) { return String(getArticleCitationCount(a)); } }
        ];

        // Try to extract common financial metrics from each article
        var metricNames = [];
        var metricValues = {}; // {metricName: {slug: value}}
        articles.forEach(function (a) {
            var body = a.body || '';
            var metricsSection = body.match(/##\s*财务指标[\s\S]*?(?=##\s|$)/);
            if (metricsSection) {
                var lines = metricsSection[0].split('\n');
                lines.forEach(function (line) {
                    var m = line.match(/^\|\s*([^|]+)\s*\|\s*([^|]+)\s*\|/);
                    if (m) {
                        var name = m[1].trim();
                        var value = m[2].trim();
                        if (name === '---' || name === '指标' || name.indexOf('---') !== -1) return;
                        if (metricNames.indexOf(name) === -1) {
                            metricNames.push(name);
                            metricValues[name] = {};
                        }
                        metricValues[name][a.slug || a.title || ''] = value;
                    }
                });
            }
        });

        // Add metric rows
        metricNames.slice(0, 15).forEach(function (name) {
            rows.push({
                label: name,
                get: function (a) {
                    var v = metricValues[name][a.slug || a.title || ''];
                    return v || '—';
                }
            });
        });

        // Build table HTML
        var html = '<div class="compare-table-wrap"><table class="compare-table"><thead><tr><th>对比项</th>';
        articles.forEach(function (a) {
            var title = a.title || a.slug || '—';
            html += '<th>' + escapeHtml(truncate(title, 30)) + '</th>';
        });
        html += '</tr></thead><tbody>';

        rows.forEach(function (row) {
            html += '<tr><th>' + escapeHtml(row.label) + '</th>';
            // Gather values for agree/differ detection
            var values = articles.map(function (a) { return row.get(a); });
            var nonEmpty = values.filter(function (v) { return v && v !== '—'; });
            var allSame = nonEmpty.length >= 2 && nonEmpty.every(function (v) { return v === nonEmpty[0]; });
            var anyDifferent = nonEmpty.length >= 2 && !allSame;

            values.forEach(function (v) {
                var cls = row.cellClass || '';
                if (v && v !== '—') {
                    if (allSame) cls += (cls ? ' ' : '') + 'cell-agree';
                    else if (anyDifferent) cls += (cls ? ' ' : '') + 'cell-differ';
                } else {
                    cls += (cls ? ' ' : '') + 'cell-empty';
                }
                html += '<td class="' + cls + '">' + escapeHtml(v) + '</td>';
            });
            html += '</tr>';
        });

        html += '</tbody></table></div>';

        // Add summary
        html += '<div style="margin-top:16px;font-family:var(--font-mono);font-size:0.75rem;color:var(--ink-2);">';
        html += '<strong>图例：</strong>';
        html += '<span style="display:inline-block;margin:0 8px;padding:2px 8px;background:var(--forest-tint);color:var(--forest);border-radius:2px;">券商一致</span>';
        html += '<span style="display:inline-block;margin:0 8px;padding:2px 8px;background:var(--amber-tint);color:var(--amber);border-radius:2px;">券商分歧</span>';
        html += '<span style="display:inline-block;margin:0 8px;padding:2px 8px;background:var(--muted-tint);color:var(--ink-3);border-radius:2px;">无数据</span>';
        html += '</div>';

        return html;
    }

    // Minimal markdown → HTML (escape-first, reused from viewer.js pattern)
    function simpleMarkdownToHtml(md) {
        if (!md) return '<p style="color:var(--ink-3)">— 无内容 —</p>';
        var html = md;
        html = html.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

        html = html.replace(/^#### (.+)$/gm, '<h4>$1</h4>');
        html = html.replace(/^### (.+)$/gm, '<h3>$1</h3>');
        html = html.replace(/^## (.+)$/gm, '<h2>$1</h2>');
        html = html.replace(/^# (.+)$/gm, '<h1>$1</h1>');

        html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
        html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');
        html = html.replace(/`(.+?)`/g, '<code>$1</code>');

        html = html.replace(/\[([^\]]+)\]\(([^)]+)\)/g, function (match, text, url) {
            var trimmedUrl = url.trim();
            if (/^https?:\/\//i.test(trimmedUrl) ||
                trimmedUrl.startsWith('/') ||
                trimmedUrl.startsWith('#')) {
                return '<a href="' + trimmedUrl + '" target="_blank" rel="noopener noreferrer">' + text + '</a>';
            }
            return text;
        });

        html = html.replace(/^&gt; (.+)$/gm, '<blockquote>$1</blockquote>');
        html = html.replace(/^---$/gm, '<hr>');
        html = html.replace(/^- (.+)$/gm, '<li>$1</li>');
        html = html.replace(/(<li>[\s\S]*?<\/li>\n?)+/g, function (match) { return '<ul>' + match + '</ul>'; });

        var blocks = html.split(/\n\n+/);
        html = blocks.map(function (block) {
            if (block.match(/^<(h\d|ul|ol|table|blockquote|hr)/)) return block;
            if (block.trim() === '') return '';
            return '<p>' + block.replace(/\n/g, '<br>') + '</p>';
        }).join('\n');
        return html;
    }

    // ============================================================
    // View switching
    // ============================================================
    function setView(view) {
        state.view = view;
        try { localStorage.setItem(VIEW_STORAGE_KEY, view); } catch (e) {}

        var cardsView = $('cards-view');
        var listView = $('list-view');
        var graphView = $('graph-view');
        if (cardsView) cardsView.classList.toggle('active', view === 'cards');
        if (listView) listView.classList.toggle('active', view === 'list');
        if (graphView) graphView.classList.toggle('active', view === 'graph');

        document.querySelectorAll('.view-toggle-btn').forEach(function (btn) {
            btn.classList.toggle('active', btn.getAttribute('data-view') === view);
        });

        if (view === 'graph') {
            // Defer to ensure SVG is visible (gets bounding rect)
            setTimeout(renderGraph, 30);
        }
    }

    // ============================================================
    // Wire up controls
    // ============================================================
    function wireControls() {
        // Search input
        var searchInput = $('search-input');
        var searchClear = $('search-clear');
        if (searchInput) {
            searchInput.addEventListener('input', debounce(function () {
                state.searchQuery = searchInput.value.trim();
                if (searchClear) searchClear.classList.toggle('visible', !!state.searchQuery);
                renderArticles();
            }, 200));
        }
        if (searchClear) {
            searchClear.addEventListener('click', function () {
                if (searchInput) searchInput.value = '';
                state.searchQuery = '';
                searchClear.classList.remove('visible');
                renderArticles();
                if (searchInput) searchInput.focus();
            });
        }

        // Entity filter chips
        var entityFilters = $('entity-filters');
        if (entityFilters) {
            entityFilters.addEventListener('click', function (e) {
                var btn = e.target.closest('[data-entity]');
                if (!btn) return;
                entityFilters.querySelectorAll('.chip').forEach(function (c) { c.classList.remove('active'); });
                btn.classList.add('active');
                state.entityFilter = btn.getAttribute('data-entity');
                renderArticles();
            });
        }

        // Verdict filter chips
        var verdictFilters = $('verdict-filters');
        if (verdictFilters) {
            verdictFilters.addEventListener('click', function (e) {
                var btn = e.target.closest('[data-verdict]');
                if (!btn) return;
                verdictFilters.querySelectorAll('.chip').forEach(function (c) { c.classList.remove('active'); });
                btn.classList.add('active');
                state.verdictFilter = btn.getAttribute('data-verdict');
                renderArticles();
            });
        }

        // Confidence filter
        var confFilter = $('confidence-filter');
        if (confFilter) {
            confFilter.addEventListener('change', function () {
                state.confidenceFilter = confFilter.value;
                renderArticles();
            });
        }

        // Broker filter
        var brokerFilter = $('broker-filter');
        if (brokerFilter) {
            brokerFilter.addEventListener('change', function () {
                state.brokerFilter = brokerFilter.value;
                renderArticles();
            });
        }

        // Rating filter chips
        var ratingFilters = $('rating-filters');
        if (ratingFilters) {
            ratingFilters.addEventListener('click', function (e) {
                var btn = e.target.closest('[data-rating]');
                if (!btn) return;
                ratingFilters.querySelectorAll('.chip').forEach(function (c) { c.classList.remove('active'); });
                btn.classList.add('active');
                state.ratingFilter = btn.getAttribute('data-rating');
                renderArticles();
            });
        }

        // Feature toggles
        var toggleThesis = $('toggle-thesis');
        if (toggleThesis) {
            toggleThesis.addEventListener('change', function () {
                state.hasThesisFilter = toggleThesis.checked;
                toggleThesis.parentElement.classList.toggle('active', toggleThesis.checked);
                renderArticles();
            });
        }
        var toggleRisks = $('toggle-risks');
        if (toggleRisks) {
            toggleRisks.addEventListener('change', function () {
                state.hasRisksFilter = toggleRisks.checked;
                toggleRisks.parentElement.classList.toggle('active', toggleRisks.checked);
                renderArticles();
            });
        }
        var toggleMetrics = $('toggle-metrics');
        if (toggleMetrics) {
            toggleMetrics.addEventListener('change', function () {
                state.hasMetricsFilter = toggleMetrics.checked;
                toggleMetrics.parentElement.classList.toggle('active', toggleMetrics.checked);
                renderArticles();
            });
        }

        // Sort select
        var sortSelect = $('sort-select');
        if (sortSelect) {
            sortSelect.addEventListener('change', function () {
                state.sortBy = sortSelect.value;
                renderArticles();
            });
        }

        // View toggle
        document.querySelectorAll('.view-toggle-btn').forEach(function (btn) {
            btn.addEventListener('click', function () {
                setView(btn.getAttribute('data-view'));
            });
        });

        // Refresh button
        var refreshBtn = $('refresh-btn');
        if (refreshBtn) {
            refreshBtn.addEventListener('click', function () {
                loadWiki();
                toast('已刷新', 'info', 1500);
            });
        }

        // Help button
        var helpBtn = $('help-btn');
        if (helpBtn) {
            helpBtn.addEventListener('click', function () {
                toast('点击文章查看详情 · 拖拽图谱节点重新布局 · 切换视图模式探索 · 勾选对比框选择多篇研报进行对比 · 使用券商/评级/特征过滤筛选', 'info', 5000);
            });
        }

        // Error retry
        var errorRetry = $('error-retry');
        if (errorRetry) {
            errorRetry.addEventListener('click', loadWiki);
        }

        // Graph reset
        var graphReset = $('graph-reset');
        if (graphReset) {
            graphReset.addEventListener('click', resetGraph);
        }

        // Modal close
        var modalClose = $('modal-close');
        var modalBackdrop = $('modal-backdrop');
        if (modalClose) modalClose.addEventListener('click', closeModal);
        if (modalBackdrop) {
            modalBackdrop.addEventListener('click', function (e) {
                if (e.target === modalBackdrop) closeModal();
            });
        }
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape') {
                closeModal();
                closeCompareModal();
            }
        });

        // Comparison bar buttons
        var compareClearBtn = $('compare-clear-btn');
        if (compareClearBtn) {
            compareClearBtn.addEventListener('click', clearComparison);
        }
        var compareGoBtn = $('compare-go-btn');
        if (compareGoBtn) {
            compareGoBtn.addEventListener('click', openCompareModal);
        }

        // Comparison modal close
        var compareModalClose = $('compare-modal-close');
        if (compareModalClose) {
            compareModalClose.addEventListener('click', closeCompareModal);
        }
        var compareModalBackdrop = $('compare-modal-backdrop');
        if (compareModalBackdrop) {
            compareModalBackdrop.addEventListener('click', function (e) {
                if (e.target === compareModalBackdrop) closeCompareModal();
            });
        }

        // Re-render graph on resize
        var resizeTimer = null;
        window.addEventListener('resize', function () {
            clearTimeout(resizeTimer);
            resizeTimer = setTimeout(function () {
                if (state.view === 'graph' && graphState.initialized) {
                    var rect = graphState.svg.getBoundingClientRect();
                    graphState.width = rect.width;
                    graphState.height = rect.height;
                    graphState.alpha = Math.max(graphState.alpha, 0.3);
                    if (!graphState.running) {
                        graphState.running = true;
                        requestAnimationFrame(stepGraph);
                    }
                }
            }, 200);
        });
    }

    // ============================================================
    // Init
    // ============================================================
    document.addEventListener('DOMContentLoaded', function () {
        // Restore view from storage
        try {
            var savedView = localStorage.getItem(VIEW_STORAGE_KEY);
            if (savedView === 'cards' || savedView === 'list' || savedView === 'graph') {
                state.view = savedView;
            }
        } catch (e) {}

        // Apply initial view state to DOM
        var initialView = state.view;
        document.querySelectorAll('.view-toggle-btn').forEach(function (btn) {
            btn.classList.toggle('active', btn.getAttribute('data-view') === initialView);
        });

        wireControls();
        loadTopicList();
        loadWiki();

        // Apply view after a tick (so initial 'active' class is set on sections)
        setTimeout(function () { setView(state.view); }, 0);
    });

})();
