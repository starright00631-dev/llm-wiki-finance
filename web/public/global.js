/* ============================================================
   ICM Marcus — Global Shared Interactions
   ------------------------------------------------------------
   Command palette, toasts, keyboard shortcuts, page transitions,
   clipboard, localStorage, URL params, animation helpers.
   Pure vanilla JS, no dependencies.
   XSS-safe: all dynamic text uses textContent, never innerHTML.
   Single light theme (Editorial × Swiss Grid). No dark theme.
   ============================================================ */
(function () {
    'use strict';

    // HONEST GUARD: If this page is opened via file:// protocol (e.g. double-
    // clicked in Explorer), absolute paths like "/compare.html" resolve to
    // "file:///C:/compare.html" — breaking ALL navigation. The app REQUIRES
    // the Node.js server (http://localhost:3000) for API endpoints and
    // correct URL resolution. Detect file:// and redirect to the server.
    if (window.location.protocol === 'file:') {
        var serverUrl = 'http://localhost:3000' + window.location.pathname.replace(/^.*[\\/]web[\\/]public[\\/]/, '/');
        var cleanPath = serverUrl.replace(/\\/g, '/');
        // Extract just the filename (e.g. landing.html, compare.html)
        var filename = window.location.pathname.replace(/\\/g, '/').split('/').pop();
        if (filename) {
            window.location.replace('http://localhost:3000/' + filename + window.location.search + window.location.hash);
        } else {
            window.location.replace('http://localhost:3000/');
        }
        return;
    }

    var NAMESPACE = 'icm-marcus-';
    var MAX_TOASTS = 3;
    var TRANSITION_MS = 200;

    /* ============================================================
       0. Reduced Motion Detection
       ============================================================ */
    window.prefersReducedMotion = function () {
        return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    };

    /* ============================================================
       1. LocalStorage Helpers (JSON-safe, namespaced)
       ============================================================ */
    window.lsGet = function (key, defaultValue) {
        try {
            var raw = localStorage.getItem(NAMESPACE + key);
            if (raw === null) return defaultValue;
            return JSON.parse(raw);
        } catch (e) {
            return defaultValue;
        }
    };

    window.lsSet = function (key, value) {
        try {
            localStorage.setItem(NAMESPACE + key, JSON.stringify(value));
            return true;
        } catch (e) {
            return false;
        }
    };

    window.lsRemove = function (key) {
        try {
            localStorage.removeItem(NAMESPACE + key);
            return true;
        } catch (e) {
            return false;
        }
    };

    /* ============================================================
       2. URL Query Param Helpers
       ============================================================ */
    window.getQueryParam = function (name) {
        var params = new URLSearchParams(window.location.search);
        return params.get(name);
    };

    window.setQueryParams = function (params) {
        var url = new URL(window.location.href);
        Object.keys(params).forEach(function (key) {
            if (params[key] === null || params[key] === undefined) {
                url.searchParams.delete(key);
            } else {
                url.searchParams.set(key, params[key]);
            }
        });
        window.history.replaceState({}, '', url.toString());
    };

    window.clearQueryParams = function () {
        var url = new URL(window.location.href);
        url.search = '';
        window.history.replaceState({}, '', url.toString());
    };

    /* ============================================================
       3. Toast Notification System
       ============================================================ */
    function ensureToastContainer() {
        var container = document.querySelector('.toast-container');
        if (!container) {
            container = document.createElement('div');
            container.className = 'toast-container';
            container.setAttribute('aria-live', 'polite');
            container.setAttribute('aria-atomic', 'true');
            document.body.appendChild(container);
        }
        return container;
    }

    function dismissToastElement(toast) {
        if (!toast || toast.classList.contains('toast-dismissing')) return;
        toast.classList.add('toast-dismissing');
        setTimeout(function () {
            if (toast.parentNode) toast.parentNode.removeChild(toast);
        }, 250);
    }

    // Toast type signatures - icon and color per type
    var TOAST_ICONS = {
        success: { icon: '\u2713', color: '#1e7e34' },
        error:   { icon: '\u2717', color: '#721c24' },
        warning: { icon: '\u26A0', color: '#856404' },
        info:    { icon: '\u2139', color: '#0c5460' }
    };

    window.showToast = function (type, title, message, duration) {
        duration = duration || 4000;
        var container = ensureToastContainer();

        // Enforce max visible toasts — dismiss oldest
        var existing = container.querySelectorAll('.toast:not(.toast-dismissing)');
        while (existing.length >= MAX_TOASTS) {
            dismissToastElement(existing[0]);
            existing = container.querySelectorAll('.toast:not(.toast-dismissing)');
        }

        var toast = document.createElement('div');
        toast.className = 'toast toast-' + type;
        toast.setAttribute('role', 'alert');
        toast.style.setProperty('--dur-toast', duration + 'ms');

        // Title row
        var titleEl = document.createElement('div');
        titleEl.className = 'toast-title';

        // Type signature - icon indicator (real data vs error vs warning)
        var iconInfo = TOAST_ICONS[type] || TOAST_ICONS.info;
        var iconSpan = document.createElement('span');
        iconSpan.className = 'toast-icon toast-icon-' + (type || 'info');
        iconSpan.setAttribute('aria-hidden', 'true');
        iconSpan.textContent = iconInfo.icon;
        iconSpan.style.color = iconInfo.color;
        iconSpan.style.fontWeight = '700';
        iconSpan.style.marginRight = '8px';
        iconSpan.style.fontSize = '15px';
        iconSpan.style.lineHeight = '1';
        titleEl.appendChild(iconSpan);

        var titleText = document.createElement('span');
        titleText.textContent = title || '';
        titleEl.appendChild(titleText);

        var closeBtn = document.createElement('button');
        closeBtn.className = 'toast-close';
        closeBtn.setAttribute('aria-label', '关闭');
        closeBtn.textContent = '\u00D7';
        titleEl.appendChild(closeBtn);

        toast.appendChild(titleEl);

        // Message
        if (message) {
            var msgEl = document.createElement('div');
            msgEl.className = 'toast-message';
            msgEl.textContent = message;
            toast.appendChild(msgEl);
        }

        // Progress bar
        var progress = document.createElement('div');
        progress.className = 'toast-progress';
        toast.appendChild(progress);

        // Generate ID
        var toastId = 'toast-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8);
        toast.dataset.toastId = toastId;

        // Auto-dismiss timer
        var dismissTimer = null;
        var remaining = duration;
        var start = Date.now();

        function dismiss() {
            if (dismissTimer) {
                clearTimeout(dismissTimer);
                dismissTimer = null;
            }
            dismissToastElement(toast);
        }

        closeBtn.addEventListener('click', dismiss);

        dismissTimer = setTimeout(dismiss, duration);

        // Pause on hover
        toast.addEventListener('mouseenter', function () {
            if (dismissTimer) {
                clearTimeout(dismissTimer);
                dismissTimer = null;
            }
            remaining = remaining - (Date.now() - start);
            if (remaining < 0) remaining = 0;
            progress.style.animationPlayState = 'paused';
        });
        toast.addEventListener('mouseleave', function () {
            start = Date.now();
            progress.style.animationPlayState = 'running';
            dismissTimer = setTimeout(dismiss, remaining);
        });

        container.appendChild(toast);
        return toastId;
    };

    window.dismissToast = function (id) {
        var toast = document.querySelector('[data-toast-id="' + CSS.escape(id) + '"]');
        if (toast) dismissToastElement(toast);
    };

    /* ============================================================
       4. Copy to Clipboard Helper
       ============================================================ */
    function fallbackCopy(text, successMessage) {
        try {
            var textarea = document.createElement('textarea');
            textarea.value = text;
            textarea.style.position = 'fixed';
            textarea.style.top = '-9999px';
            textarea.style.opacity = '0';
            document.body.appendChild(textarea);
            textarea.focus();
            textarea.select();
            var ok = false;
            try {
                ok = document.execCommand('copy');
            } catch (e) {
                ok = false;
            }
            document.body.removeChild(textarea);
            if (ok) {
                window.showToast('success', '复制成功', successMessage);
            } else {
                window.showToast('error', '复制失败', '请手动复制');
            }
        } catch (e) {
            window.showToast('error', '复制失败', '请手动复制');
        }
    }

    window.copyToClipboard = function (text, successMessage) {
        successMessage = successMessage || '已复制';
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(function () {
                window.showToast('success', '复制成功', successMessage);
            }).catch(function () {
                fallbackCopy(text, successMessage);
            });
        } else {
            fallbackCopy(text, successMessage);
        }
    };

    /* ============================================================
       5. Animation Helpers
       ============================================================ */
    function formatNumber(n, decimals) {
        decimals = decimals || 0;
        if (decimals > 0) {
            return n.toFixed(decimals).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
        }
        return Math.round(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    }

    window.animateCountUp = function (element, start, end, duration) {
        duration = duration || 1500;
        var range = end - start;
        if (range === 0) {
            element.textContent = formatNumber(end);
            return;
        }
        var decimals = (end % 1 !== 0) ? 2 : 0;
        var startTime = performance.now();

        function tick(now) {
            var elapsed = now - startTime;
            var progress = Math.min(elapsed / duration, 1);
            // ease-out cubic
            var eased = 1 - Math.pow(1 - progress, 3);
            var current = start + range * eased;
            element.textContent = formatNumber(current, decimals);
            if (progress < 1) {
                requestAnimationFrame(tick);
            } else {
                element.textContent = formatNumber(end, decimals);
            }
        }
        requestAnimationFrame(tick);
    };

    /* ============================================================
       6. Page Transition System + navigate() helper
       ============================================================ */
    function ensureTransitionOverlay() {
        var overlay = document.getElementById('page-transition');
        if (!overlay) {
            overlay = document.createElement('div');
            overlay.id = 'page-transition';
            document.body.appendChild(overlay);
        }
        return overlay;
    }

    function isInternalLink(link) {
        if (link.target === '_blank') return false;
        if (link.hasAttribute('download')) return false;
        var href = link.getAttribute('href');
        if (!href) return false;
        if (href.charAt(0) === '#' || href.indexOf('javascript:') === 0 ||
            href.indexOf('mailto:') === 0 || href.indexOf('tel:') === 0) return false;
        try {
            var url = new URL(link.href, window.location.href);
            return url.origin === window.location.origin;
        } catch (e) {
            return false;
        }
    }

    function navigateWithTransition(href) {
        // HONEST navigation: NEVER preventDefault the original click.
        // The old code called e.preventDefault() then deferred to setTimeout,
        // which killed navigation entirely if the timer callback failed or
        // the overlay trapped events. Now we navigate IMMEDIATELY — the
        // transition overlay is purely cosmetic and non-blocking.
        window.location.href = href;
    }

    // Public navigate() helper — pages can call window.navigate(path)
    window.navigate = function (path) {
        if (!path) return;
        if (window.location.pathname === path) return;
        navigateWithTransition(path);
    };

    function setupPageTransitions() {
        // Page transitions are DISABLED. The previous implementation used
        // e.preventDefault() on every internal <a> click, then deferred
        // navigation to a 200ms setTimeout. This created a single point of
        // failure: if the setTimeout callback didn't fire, or if the overlay
        // div swallowed subsequent clicks, EVERY navigation link on the page
        // was dead with no fallback. The user reported "EVERY navigation is
        // dead" — this was the root cause.
        //
        // Native <a href> navigation is always reliable. We keep the overlay
        // element for pageshow cleanup (in case any page added .active) but
        // no longer intercept clicks.
        ensureTransitionOverlay();

        // On page show (including back/forward), ensure overlay is hidden
        window.addEventListener('pageshow', function () {
            var overlay = document.getElementById('page-transition');
            if (overlay) overlay.classList.remove('active');
        });
    }

    /* ============================================================
       7. Command Palette
       ============================================================ */
    function getIconSVG(name) {
        var icons = {
            home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12l9-9 9 9"/><path d="M5 10v10h14V10"/></svg>',
            upload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>',
            query: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/></svg>',
            wiki: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/></svg>',
            demo: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 3 19 12 5 21 5 3"/></svg>',
            clear: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>',
            export: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
            help: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
            about: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>',
            search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/></svg>'
        };
        return icons[name] || icons.help;
    }

    function goTo(path) {
        window.navigate(path);
    }

    function clearConversation() {
        var containers = document.querySelectorAll('[data-conversation], #conversation, .conversation, #chat-messages');
        if (containers.length === 0) {
            window.showToast('info', '提示', '当前页面无可清空的对话');
            return;
        }
        containers.forEach(function (c) {
            while (c.firstChild) c.removeChild(c.firstChild);
        });
        window.showToast('success', '已清空', '对话已清除');
    }

    function exportJSON() {
        try {
            var data = {
                url: window.location.href,
                title: document.title,
                timestamp: new Date().toISOString()
            };
            var blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
            var url = URL.createObjectURL(blob);
            var a = document.createElement('a');
            a.href = url;
            a.download = 'icm-marcus-export-' + Date.now() + '.json';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
            window.showToast('success', '导出成功', 'JSON 文件已下载');
        } catch (e) {
            window.showToast('error', '导出失败', '无法生成 JSON');
        }
    }

    var COMMANDS = [
        // 导航 (Navigate)
        { id: 'nav-home',   cat: '导航', label: '首页',       icon: 'home',   shortcut: 'g h', action: function () { goTo('/'); } },
        { id: 'nav-upload', cat: '导航', label: '上传报告',   icon: 'upload', shortcut: 'g u', action: function () { goTo('/upload'); } },
        { id: 'nav-query',  cat: '导航', label: '查询对话',   icon: 'query',  shortcut: 'g q', action: function () { goTo('/query'); } },
        { id: 'nav-wiki',   cat: '导航', label: 'Wiki 知识库', icon: 'wiki',   shortcut: 'g w', action: function () { goTo('/wiki'); } },
        { id: 'nav-demo',   cat: '导航', label: '演示页面',   icon: 'demo',   shortcut: '',    action: function () { goTo('/demo'); } },

        // 操作 (Actions)
        { id: 'act-upload', cat: '操作', label: '新建上传',   icon: 'upload', shortcut: '', action: function () { goTo('/upload'); } },
        { id: 'act-query',  cat: '操作', label: '新建查询',   icon: 'query',  shortcut: '', action: function () { goTo('/query'); } },
        { id: 'act-clear',  cat: '操作', label: '清空对话',   icon: 'clear',  shortcut: '', action: clearConversation },
        { id: 'act-export', cat: '操作', label: '导出 JSON',  icon: 'export', shortcut: '', action: exportJSON },

        // 帮助 (Help)
        { id: 'help-shortcuts', cat: '帮助', label: '键盘快捷键',     icon: 'help',  shortcut: '?', action: showShortcutsHelp },
        { id: 'help-about',     cat: '帮助', label: '关于 ICM Marcus', icon: 'about', shortcut: '',  action: showAbout }
    ];

    var paletteState = {
        open: false,
        selected: 0,
        filtered: []
    };

    function getRecentCommands() {
        return window.lsGet('cmd-recent', []);
    }

    function addRecentCommand(cmdId) {
        var recent = getRecentCommands();
        recent = recent.filter(function (id) { return id !== cmdId; });
        recent.unshift(cmdId);
        recent = recent.slice(0, 5);
        window.lsSet('cmd-recent', recent);
    }

    function openCommandPalette() {
        if (paletteState.open) return;
        paletteState.open = true;
        paletteState.selected = 0;

        var overlay = document.createElement('div');
        overlay.className = 'modal-overlay cmd-overlay';
        overlay.id = 'cmd-palette-overlay';

        var palette = document.createElement('div');
        palette.className = 'cmd-palette';
        palette.setAttribute('role', 'dialog');
        palette.setAttribute('aria-modal', 'true');
        palette.setAttribute('aria-label', '命令面板');

        // Input wrapper
        var inputWrap = document.createElement('div');
        inputWrap.className = 'cmd-palette-input-wrap';
        inputWrap.innerHTML = getIconSVG('search');
        var input = document.createElement('input');
        input.className = 'cmd-palette-input';
        input.type = 'text';
        input.placeholder = '搜索命令...';
        input.setAttribute('aria-label', '搜索命令');
        inputWrap.appendChild(input);
        palette.appendChild(inputWrap);

        // Results container
        var results = document.createElement('div');
        results.className = 'cmd-palette-results';
        palette.appendChild(results);

        // Footer
        var footer = document.createElement('div');
        footer.className = 'cmd-palette-footer';
        var footerLeft = document.createElement('span');
        footerLeft.innerHTML = '<kbd>\u2191</kbd><kbd>\u2193</kbd> 导航 \u00B7 <kbd>Enter</kbd> 执行 \u00B7 <kbd>Esc</kbd> 关闭';
        footer.appendChild(footerLeft);
        var footerRight = document.createElement('span');
        footerRight.textContent = 'ICM Marcus';
        footer.appendChild(footerRight);
        palette.appendChild(footer);

        overlay.appendChild(palette);
        document.body.appendChild(overlay);

        function renderCommands(query) {
            while (results.firstChild) results.removeChild(results.firstChild);
            var q = (query || '').trim().toLowerCase();
            var cmds = [];

            if (!q) {
                // Show recent first, then all grouped by category
                var recentIds = getRecentCommands();
                var recentCmds = recentIds.map(function (id) {
                    for (var i = 0; i < COMMANDS.length; i++) {
                        if (COMMANDS[i].id === id) return COMMANDS[i];
                    }
                    return null;
                }).filter(Boolean);

                if (recentCmds.length > 0) {
                    renderCategory('最近使用', recentCmds);
                    cmds = cmds.concat(recentCmds);
                }

                var restCmds = COMMANDS.filter(function (c) {
                    return recentIds.indexOf(c.id) === -1;
                });
                var restGroups = groupByCategory(restCmds);
                Object.keys(restGroups).forEach(function (cat) {
                    renderCategory(cat, restGroups[cat]);
                    cmds = cmds.concat(restGroups[cat]);
                });
            } else {
                var filtered = COMMANDS.filter(function (c) {
                    return c.label.toLowerCase().indexOf(q) !== -1 ||
                           c.cat.toLowerCase().indexOf(q) !== -1 ||
                           c.id.toLowerCase().indexOf(q) !== -1;
                });
                var groups = groupByCategory(filtered);
                Object.keys(groups).forEach(function (cat) {
                    renderCategory(cat, groups[cat]);
                    cmds = cmds.concat(groups[cat]);
                });
            }

            paletteState.filtered = cmds;
            paletteState.selected = 0;
            updateSelection();
        }

        function groupByCategory(cmds) {
            var groups = {};
            cmds.forEach(function (c) {
                if (!groups[c.cat]) groups[c.cat] = [];
                groups[c.cat].push(c);
            });
            return groups;
        }

        function renderCategory(label, cmds) {
            if (cmds.length === 0) return;
            var catEl = document.createElement('div');
            catEl.className = 'cmd-category';
            catEl.textContent = label;
            results.appendChild(catEl);

            cmds.forEach(function (cmd) {
                var item = document.createElement('div');
                item.className = 'cmd-item';
                item.setAttribute('role', 'option');
                item.dataset.cmdId = cmd.id;

                var iconWrap = document.createElement('span');
                iconWrap.className = 'cmd-item-icon';
                iconWrap.innerHTML = getIconSVG(cmd.icon);
                item.appendChild(iconWrap);

                var labelEl = document.createElement('span');
                labelEl.className = 'cmd-item-label';
                labelEl.textContent = cmd.label;
                item.appendChild(labelEl);

                if (cmd.shortcut) {
                    var sc = document.createElement('span');
                    sc.className = 'cmd-item-shortcut';
                    sc.textContent = cmd.shortcut;
                    item.appendChild(sc);
                }

                item.addEventListener('click', function () {
                    executeCommand(cmd);
                });
                item.addEventListener('mouseenter', function () {
                    var idx = -1;
                    for (var i = 0; i < paletteState.filtered.length; i++) {
                        if (paletteState.filtered[i].id === cmd.id) { idx = i; break; }
                    }
                    if (idx !== -1) {
                        paletteState.selected = idx;
                        updateSelection();
                    }
                });

                results.appendChild(item);
            });
        }

        function updateSelection() {
            var items = results.querySelectorAll('.cmd-item');
            items.forEach(function (item, i) {
                if (i === paletteState.selected) {
                    item.classList.add('selected');
                    if (item.scrollIntoView) item.scrollIntoView({ block: 'nearest' });
                } else {
                    item.classList.remove('selected');
                }
            });
        }

        function executeCommand(cmd) {
            addRecentCommand(cmd.id);
            closeCommandPalette();
            try {
                cmd.action();
            } catch (e) {
                console.error('Command execution error:', e);
                window.showToast('error', '执行失败', '命令执行出错');
            }
        }

        // Initial render
        renderCommands('');

        // Focus input
        setTimeout(function () { input.focus(); }, 50);

        // Input listener (debounced)
        var inputTimeout;
        input.addEventListener('input', function () {
            clearTimeout(inputTimeout);
            inputTimeout = setTimeout(function () {
                renderCommands(input.value);
            }, 80);
        });

        // Keyboard navigation
        input.addEventListener('keydown', function (e) {
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                paletteState.selected = Math.min(paletteState.selected + 1, paletteState.filtered.length - 1);
                updateSelection();
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                paletteState.selected = Math.max(paletteState.selected - 1, 0);
                updateSelection();
            } else if (e.key === 'Enter') {
                e.preventDefault();
                if (paletteState.filtered[paletteState.selected]) {
                    executeCommand(paletteState.filtered[paletteState.selected]);
                }
            } else if (e.key === 'Escape') {
                e.preventDefault();
                closeCommandPalette();
            }
        });

        // Click overlay to close
        overlay.addEventListener('click', function (e) {
            if (e.target === overlay) closeCommandPalette();
        });

        function closeCommandPalette() {
            if (!paletteState.open) return;
            paletteState.open = false;
            overlay.classList.add('modal-closing');
            setTimeout(function () {
                if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
            }, 250);
        }

        window._closeCommandPalette = closeCommandPalette;
    }

    /* ============================================================
       8. Keyboard Shortcuts & Help Modal
       ============================================================ */
    var SHORTCUTS = [
        { keys: 'Cmd/Ctrl + K', desc: '打开命令面板' },
        { keys: 'Cmd/Ctrl + /', desc: '显示键盘快捷键' },
        { keys: 'g h', desc: '前往首页' },
        { keys: 'g u', desc: '前往上传' },
        { keys: 'g q', desc: '前往查询' },
        { keys: 'g w', desc: '前往 Wiki' },
        { keys: '?', desc: '显示帮助' },
        { keys: 'Esc', desc: '关闭弹窗/菜单' }
    ];

    function closeModal(overlay) {
        if (!overlay || !overlay.parentNode) return;
        overlay.classList.add('modal-closing');
        setTimeout(function () {
            if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
        }, 250);
    }

    function showShortcutsHelp() {
        var overlay = document.createElement('div');
        overlay.className = 'modal-overlay';

        var modal = document.createElement('div');
        modal.className = 'modal';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-label', '键盘快捷键');

        // Header
        var header = document.createElement('div');
        header.className = 'modal-header';
        var title = document.createElement('h2');
        title.textContent = '键盘快捷键';
        header.appendChild(title);
        var closeBtn = document.createElement('button');
        closeBtn.className = 'modal-close';
        closeBtn.setAttribute('aria-label', '关闭');
        closeBtn.textContent = '\u00D7';
        closeBtn.addEventListener('click', function () { closeModal(overlay); });
        header.appendChild(closeBtn);
        modal.appendChild(header);

        // Body with shortcuts table
        var body = document.createElement('div');
        body.className = 'modal-body';

        var table = document.createElement('table');
        table.className = 'table';
        table.style.width = '100%';

        SHORTCUTS.forEach(function (s) {
            var row = document.createElement('tr');

            var kbdCell = document.createElement('td');
            kbdCell.style.padding = '10px 12px';
            kbdCell.style.width = '40%';
            var kbd = document.createElement('code');
            kbd.style.fontFamily = 'var(--font-mono)';
            kbd.style.fontSize = '13px';
            kbd.style.color = 'var(--claret)';
            kbd.style.background = 'var(--paper-2)';
            kbd.style.padding = '3px 8px';
            kbd.style.borderRadius = 'var(--r-badge)';
            kbd.style.border = '1px solid var(--rule)';
            kbd.textContent = s.keys;
            kbdCell.appendChild(kbd);
            row.appendChild(kbdCell);

            var descCell = document.createElement('td');
            descCell.style.padding = '10px 12px';
            descCell.style.color = 'var(--muted)';
            descCell.textContent = s.desc;
            row.appendChild(descCell);

            table.appendChild(row);
        });

        body.appendChild(table);
        modal.appendChild(body);

        // Footer
        var footer = document.createElement('div');
        footer.className = 'modal-footer';
        var okBtn = document.createElement('button');
        okBtn.className = 'btn-primary';
        okBtn.textContent = '知道了';
        okBtn.addEventListener('click', function () { closeModal(overlay); });
        footer.appendChild(okBtn);
        modal.appendChild(footer);

        overlay.appendChild(modal);
        document.body.appendChild(overlay);

        overlay.addEventListener('click', function (e) {
            if (e.target === overlay) closeModal(overlay);
        });

        window._closeHelpModal = function () { closeModal(overlay); };
    }

    function showAbout() {
        var overlay = document.createElement('div');
        overlay.className = 'modal-overlay';

        var modal = document.createElement('div');
        modal.className = 'modal';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-label', '关于');

        var header = document.createElement('div');
        header.className = 'modal-header';
        var title = document.createElement('h2');
        title.textContent = '关于 ICM Marcus';
        header.appendChild(title);
        var closeBtn = document.createElement('button');
        closeBtn.className = 'modal-close';
        closeBtn.setAttribute('aria-label', '关闭');
        closeBtn.textContent = '\u00D7';
        closeBtn.addEventListener('click', function () { closeModal(overlay); });
        header.appendChild(closeBtn);
        modal.appendChild(header);

        var body = document.createElement('div');
        body.className = 'modal-body';
        body.style.lineHeight = '1.8';

        var p1 = document.createElement('p');
        p1.textContent = 'ICM Marcus 是一个基于 LLM Wiki 的金融智能分析平台。';
        p1.style.marginBottom = '12px';
        body.appendChild(p1);

        var p2 = document.createElement('p');
        p2.textContent = '功能包括：财报上传与解析、智能查询对话、Wiki 知识库管理、4-Pass 审计验证。';
        p2.style.marginBottom = '12px';
        body.appendChild(p2);

        var p3 = document.createElement('p');
        p3.textContent = '版本: 1.0.0';
        p3.style.color = 'var(--muted)';
        p3.style.fontSize = '14px';
        body.appendChild(p3);

        modal.appendChild(body);

        var footer = document.createElement('div');
        footer.className = 'modal-footer';
        var okBtn = document.createElement('button');
        okBtn.className = 'btn-primary';
        okBtn.textContent = '关闭';
        okBtn.addEventListener('click', function () { closeModal(overlay); });
        footer.appendChild(okBtn);
        modal.appendChild(footer);

        overlay.appendChild(modal);
        document.body.appendChild(overlay);

        overlay.addEventListener('click', function (e) {
            if (e.target === overlay) closeModal(overlay);
        });
    }

    // g-key sequence tracking
    var gKeyTimer = null;
    var gKeyActive = false;

    function setupKeyboardShortcuts() {
        document.addEventListener('keydown', function (e) {
            var tag = (e.target.tagName || '').toLowerCase();
            var isInput = tag === 'input' || tag === 'textarea' || tag === 'select' || e.target.isContentEditable;

            // Cmd/Ctrl + K — Command palette
            if ((e.metaKey || e.ctrlKey) && (e.key === 'k' || e.key === 'K')) {
                e.preventDefault();
                if (paletteState.open) {
                    if (window._closeCommandPalette) window._closeCommandPalette();
                } else {
                    openCommandPalette();
                }
                return;
            }

            // Cmd/Ctrl + / — Show shortcuts
            if ((e.metaKey || e.ctrlKey) && e.key === '/') {
                e.preventDefault();
                showShortcutsHelp();
                return;
            }

            // ESC — close any modal/menu
            if (e.key === 'Escape') {
                if (window._closeCommandPalette) { window._closeCommandPalette(); return; }
                if (window._closeHelpModal) { window._closeHelpModal(); return; }
                var openModal = document.querySelector('.modal-overlay:not(.modal-closing)');
                if (openModal) closeModal(openModal);
                return;
            }

            // Skip remaining shortcuts if in input
            if (isInput) return;

            // g-key sequences (g h, g u, g q, g w)
            if (e.key === 'g' && !e.metaKey && !e.ctrlKey && !e.altKey) {
                if (!gKeyActive) {
                    gKeyActive = true;
                    if (gKeyTimer) clearTimeout(gKeyTimer);
                    gKeyTimer = setTimeout(function () {
                        gKeyActive = false;
                    }, 800);
                } else {
                    gKeyActive = false;
                }
                return;
            }

            if (gKeyActive) {
                if (e.key === 'h') { e.preventDefault(); gKeyActive = false; goTo('/'); return; }
                if (e.key === 'u') { e.preventDefault(); gKeyActive = false; goTo('/upload'); return; }
                if (e.key === 'q') { e.preventDefault(); gKeyActive = false; goTo('/query'); return; }
                if (e.key === 'w') { e.preventDefault(); gKeyActive = false; goTo('/wiki'); return; }
                gKeyActive = false;
            }

            // ? — Show help
            if (e.key === '?' && !e.metaKey && !e.ctrlKey) {
                e.preventDefault();
                showShortcutsHelp();
                return;
            }
        });
    }

    /* ============================================================
       9. Shared Formatting Utilities
       ============================================================ */
    window.formatPrice = function (value, currency) {
        currency = currency || '\u00A5';
        if (value === null || value === undefined || value === '') return '\u672A\u660E\u786E';
        var num = Number(value);
        if (isNaN(num)) return '\u672A\u660E\u786E';
        return currency + num.toFixed(2);
    };

    window.formatStaleness = function (status) {
        var map = {
            fresh:      { label: '\u65B0\u9C9C',             class: 'badge-green' },
            stale:      { label: '\u90E8\u5206\u9648\u65E7', class: 'badge-amber' },
            very_stale: { label: '\u9648\u65E7',             class: 'badge-red' }
        };
        return map[status] || { label: '\u672A\u77E5', class: 'badge-grey' };
    };

    window.formatHealth = function (health) {
        var map = {
            green:   { label: '\u5065\u5EB7',     class: 'badge-green' },
            yellow:  { label: '\u9700\u5173\u6CE8', class: 'badge-amber' },
            red:     { label: '\u9700\u66F4\u65B0', class: 'badge-red' },
            unknown: { label: '\u672A\u77E5',     class: 'badge-grey' }
        };
        return map[health] || map.unknown;
    };

    window.formatRating = function (rating) {
        var map = {
            '\u4E70\u5165': 'badge-green',
            '\u589E\u6301': 'badge-green',
            '\u4E2D\u6027': 'badge-grey',
            '\u51CF\u6301': 'badge-red',
            '\u5356\u51FA': 'badge-red'
        };
        return { label: rating, class: map[rating] || 'badge-grey' };
    };

    window.formatRelativeDate = function (dateStr) {
        if (!dateStr) return '\u672A\u77E5';
        var then = new Date(dateStr);
        if (isNaN(then.getTime())) return '\u672A\u77E5';
        var days = Math.floor((Date.now() - then.getTime()) / 86400000);
        if (days <= 0) return '\u4ECA\u5929';
        if (days === 1) return '\u6628\u5929';
        if (days < 30) return days + ' \u5929\u524D';
        if (days < 365) return Math.floor(days / 30) + ' \u4E2A\u6708\u524D';
        return Math.floor(days / 365) + ' \u5E74\u524D';
    };

    window.escapeHtml = function (text) {
        if (text === null || text === undefined) return '';
        var div = document.createElement('div');
        div.textContent = String(text);
        return div.innerHTML;
    };

    /* ============================================================
       10. API Helper
       ============================================================ */
    window.fetchJson = async function (url, options) {
        options = options || {};
        try {
            var resp = await fetch(url, options);
            if (!resp.ok) {
                var error = await resp.json().catch(function () { return { error: resp.statusText }; });
                throw new Error(error.error || 'HTTP ' + resp.status);
            }
            return await resp.json();
        } catch (err) {
            console.error('[fetchJson] ' + url + ':', err);
            throw err;
        }
    };

    /* ============================================================
       11. Shared Badge Styles
       ============================================================ */
    function injectSharedBadgeStyles() {
        if (document.getElementById('icm-marcus-badge-styles')) return;
        var style = document.createElement('style');
        style.id = 'icm-marcus-badge-styles';
        style.textContent = [
            '.badge-green { background: #e6f4ea; color: #1e7e34; }',
            '.badge-amber { background: #fff3cd; color: #856404; }',
            '.badge-red   { background: #f8d7da; color: #721c24; }',
            '.badge-grey  { background: #e2e3e5; color: #383d41; }',
            '.badge-green, .badge-amber, .badge-red, .badge-grey {',
            '  display: inline-block; padding: 2px 8px; border-radius: 4px;',
            '  font-size: 12px; font-weight: 600; line-height: 1.4;',
            '  white-space: nowrap;',
            '}'
        ].join('\n');
        document.head.appendChild(style);
    }

    /* ============================================================
       12. Initialization
       ============================================================ */
    function init() {
        setupKeyboardShortcuts();
        setupPageTransitions();
        injectSharedBadgeStyles();

        // Mark as initialized
        document.documentElement.setAttribute('data-global-js', 'loaded');

        // Dispatch ready event
        try {
            document.dispatchEvent(new CustomEvent('icm-marcus:ready'));
        } catch (e) {
            // CustomEvent may not be available in very old browsers
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
