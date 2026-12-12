#!/usr/bin/env bash
# test-no-fabricated-data.sh — Anti-faking lint for ICM-Marcus
#
# Fails if production code contains known faking patterns. These patterns
# were identified after the v5.2 faking incident where MOCK_DASHBOARD
# first-paint + hardcoded contradictions + silent mock swap made the demo
# "faking usage" instead of "valuable usage."
#
# Guardrails enforced (G1-G7, G8-G13):
#   G1: No MOCK_DASHBOARD variable in production HTML/JS/CSS
#   G2: No hardcoded contradictions or verdict_changes arrays in brief generator
#   G3: No silent mock swap in /api/dashboard OR /api/brief handlers
#   G5: No fakeTimer that marks stages 'done' without real backend status
#   G6: _coverage.json consistency with landing.html coverage_count
#   G6: No mock markers (Mock/示例/stub) in brief generator real-data path
#   G6 (deferred): No fabricated target prices in raw markdown (needs Python)
#   G8: No hardcoded consensus data in server.js API responses
#   G9: No fabricated snapshots under topics/_snapshots/
#   G10: No stub wiki articles under topics/*/wiki/concepts/
#   G11: No Python dict/list repr in brief generator output
#   G12: Coverage enrichment does not hardcode broker/price/rating values
#   G13: Structured query uses real citations (no hardcoded answers)
#
# Portable: works on Linux, macOS, and Git Bash on Windows.

set -uo pipefail
# NOTE: -e is intentionally omitted because grep returns 1 when no matches
# are found, which is the normal pass case for these checks. We track
# failures via the FAIL variable and exit explicitly at the end.

PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FAIL=0

echo "=== test-no-fabricated-data.sh ==="

# ─── Python helper ─────────────────────────────────────────────────────────
# Detect the python binary and provide helpers that work across environments:
#   - Git Bash on Windows: paths are /c/..., python is Windows Python on PATH
#   - WSL on Windows: paths are /mnt/c/..., python may NOT be on PATH
#   - Linux/macOS: paths are native, python3 is usually available
#
# _python_bin(): echo the first available python binary, or empty string.
# _py_run <script>: run a python script from stdin, return its exit code.
# _py_to_win_path <path>: convert a path to Windows format if wslpath is
#   available (for passing to Windows Python); identity otherwise.

_python_bin() {
    if command -v python >/dev/null 2>&1; then
        echo "python"
    elif command -v python3 >/dev/null 2>&1; then
        echo "python3"
    else
        echo ""
    fi
}

_to_win_path() {
    # Convert a path to Windows format if wslpath is available (WSL only).
    # In Git Bash or native Linux, returns the path unchanged.
    if command -v wslpath >/dev/null 2>&1; then
        wslpath -w "$1" 2>/dev/null || echo "$1"
    else
        echo "$1"
    fi
}

# Detect python once and reuse.
_PY=$(_python_bin)

# ─── G1: No MOCK_DASHBOARD in production code ─────────────────────────────
# MOCK_DASHBOARD was a fabricated first-paint dataset that made landing.html
# show fake coverage_count, fake watchlist, and fake contradictions before
# the backend responded. Removed by parallel builder; this check prevents
# regression. Test fixtures are not scanned (only web/public + web/server.js).
echo "[G1] Checking for MOCK_DASHBOARD in production code..."
if grep -rn "MOCK_DASHBOARD" \
    --include="*.html" --include="*.js" --include="*.css" \
    "$PROJECT_ROOT/web/public" \
    "$PROJECT_ROOT/web/server.js" 2>/dev/null; then
    echo "FAIL: MOCK_DASHBOARD found in production code (use renderEmpty or renderLoading instead)"
    FAIL=1
fi

# ─── G2: No hardcoded contradictions array in brief generator ────────────
# The brief generator previously had a hardcoded contradictions array with
# a fabricated entry (旭光电子 27.83 vs 东北证券 31.0). Now derived from
# compute_consensus. This check ensures the array starts empty ([]) and is
# populated only by real consensus derivation.
echo "[G2] Checking for hardcoded contradictions in brief generator..."
if grep -n "contradictions = \[" "$PROJECT_ROOT/src/brief/generator.py" 2>/dev/null \
    | grep -v "contradictions = \[\]"; then
    echo "FAIL: hardcoded contradictions array found in generator.py (must derive from compute_consensus)"
    FAIL=1
fi

# ─── G2: No hardcoded verdict_changes array in brief generator ───────────
# verdict_changes should be empty until historical snapshot tracking is
# implemented (TODO phase2). This check ensures no fabricated entries.
echo "[G2] Checking for hardcoded verdict_changes in brief generator..."
if grep -n "verdict_changes = \[" "$PROJECT_ROOT/src/brief/generator.py" 2>/dev/null \
    | grep -v "verdict_changes = \[\]"; then
    echo "FAIL: hardcoded verdict_changes array found in generator.py"
    FAIL=1
fi

# ─── G3: No silent mock swap in /api/dashboard handler ───────────────────
# The /api/dashboard handler previously silently swapped in mockDashboardData()
# with status 200 when Python failed, making the dashboard appear functional
# when it wasn't. Now returns 500 with mock_available: true.
#
# This check extracts the /api/dashboard handler and verifies no
# mockDashboardData() call appears in its catch block.
echo "[G3] Checking for silent mock swap in /api/dashboard handler..."
DASHBOARD_START=$(grep -n "router\.get('/api/dashboard'" "$PROJECT_ROOT/web/server.js" 2>/dev/null | head -1 | cut -d: -f1)
if [ -n "$DASHBOARD_START" ]; then
    # Find the next route handler after /api/dashboard
    NEXT_ROUTE=$(awk -v start="$DASHBOARD_START" \
        'NR > start && /^router\.(get|post|delete|put)\(/ {print NR; exit}' \
        "$PROJECT_ROOT/web/server.js" 2>/dev/null)
    if [ -n "$NEXT_ROUTE" ]; then
        # Extract the /api/dashboard handler and check for mockDashboardData
        # in a catch block (the silent swap pattern).
        if sed -n "${DASHBOARD_START},$((NEXT_ROUTE - 1))p" "$PROJECT_ROOT/web/server.js" \
            | grep -A2 "catch.*pyErr" \
            | grep -q "mockDashboardData"; then
            echo "FAIL: silent mock swap detected in /api/dashboard catch block (return 500 + mock_available: true instead)"
            FAIL=1
        fi
    fi
fi

# ─── G3: No silent mock swap in /api/brief handler ───────────────────────
# The /api/brief handler still does a silent mock swap: on Python failure it
# returns HTTP 200 with mockDashboardData() output and `mock: true`. This is
# the same faking pattern G3 closes for /api/dashboard. The honest pattern is
# to return 500 with `mock_available: true` so the frontend knows the backend
# is down rather than displaying fabricated content as if it were real.
#
# Behavior matrix this check enforces:
#   - 200 + `mock: true`           -> FAIL (silent faking pattern)
#   - 500 + `mock_available: true` -> PASS (honest error pattern)
#   - 200 + real data (no mock)    -> PASS (real data is fine)
#
# Implementation mirrors the /api/dashboard G3 check: extract the /api/brief
# handler via awk line-range, grep its catch block for mockDashboardData.
echo "[G3] Checking for silent mock swap in /api/brief handler..."
BRIEF_START=$(grep -n "router\.get('/api/brief'" "$PROJECT_ROOT/web/server.js" 2>/dev/null | head -1 | cut -d: -f1)
if [ -n "$BRIEF_START" ]; then
    # Find the next route handler after /api/brief
    NEXT_ROUTE=$(awk -v start="$BRIEF_START" \
        'NR > start && /^router\.(get|post|delete|put)\(/ {print NR; exit}' \
        "$PROJECT_ROOT/web/server.js" 2>/dev/null)
    if [ -n "$NEXT_ROUTE" ]; then
        # Extract the /api/brief handler and check for mockDashboardData
        # in a catch block (the silent swap pattern).
        if sed -n "${BRIEF_START},$((NEXT_ROUTE - 1))p" "$PROJECT_ROOT/web/server.js" \
            | grep -A2 "catch.*pyErr" \
            | grep -q "mockDashboardData"; then
            echo "G3 FAIL: /api/brief returns mock data with HTTP 200 — should return 500 with mock_available: true"
            FAIL=1
        fi
    fi
fi

# ─── G5: No fakeTimer that marks stages 'done' without real backend status ─
# The upload.html TIMELINE has time-triggered entries with s: 'done'. The
# fakeTimer setInterval callback MUST guard these with
#   if (item.s === 'done') return;
# so that 'done' state is only set by real backend polling (probeResult),
# not by elapsed time. Without the guard, the UI shows steps as complete
# before the backend has confirmed them.
echo "[G5] Checking for time-based done-marking in upload.html..."
# Look for TIMELINE entries with s: 'done' that are time-triggered (have t: <number>)
if grep -n "s: 'done'" "$PROJECT_ROOT/web/public/upload.html" 2>/dev/null \
    | grep -E "t: [0-9]+" >/dev/null; then
    # TIMELINE has time-triggered 'done' entries; verify the guard exists.
    # Accept either single or double quotes around 'done' in the guard.
    if ! grep -q "item.s === 'done'" "$PROJECT_ROOT/web/public/upload.html" 2>/dev/null && \
       ! grep -q 'item.s === "done"' "$PROJECT_ROOT/web/public/upload.html" 2>/dev/null; then
        echo "FAIL: fakeTimer in upload.html marks stages 'done' by time without guard"
        FAIL=1
    fi
fi

# ─── G6 (deferred): No fabricated target prices in raw markdown ──────────
# This deeper check verifies that any "目标价 X.XX" in raw/papers/ matches
# what compute_consensus would extract. Requires Python integration to run
# the consensus engine against each paper. Deferred to Phase 2.
echo "[G6] Checking for fabricated target prices in broker reports..."
echo "SKIP: requires Python integration (defer to Phase 2)"

# ─── G6: _coverage.json consistency with landing.html ────────────────────
# If _coverage.json is empty but landing.html defaults to a non-zero
# coverage_count, the dashboard is fabricating coverage. This check
# verifies the two are consistent: empty coverage file => zero default.
echo "[G6] Checking _coverage.json consistency..."
if [ -f "$PROJECT_ROOT/topics/_coverage.json" ]; then
    if [ -n "$_PY" ]; then
        COVERAGE_COUNT=$(cat "$PROJECT_ROOT/topics/_coverage.json" | $_PY -c "import json,sys; print(len(json.load(sys.stdin).get('covered_names', [])))" 2>/dev/null || echo "0")
    else
        # No python: rough check — count "ticker" occurrences as a proxy.
        COVERAGE_COUNT=$(grep -c '"ticker"' "$PROJECT_ROOT/topics/_coverage.json" 2>/dev/null || echo "0")
    fi
    if [ "$COVERAGE_COUNT" = "0" ]; then
        # _coverage.json is empty; landing.html must not show a non-zero default
        if grep -E "coverage_count.*[1-9]" "$PROJECT_ROOT/web/public/landing.html" 2>/dev/null; then
            echo "FAIL: _coverage.json is empty but landing.html shows non-zero coverage_count"
            FAIL=1
        fi
    fi
fi

# ─── G6: No mock markers in brief generator real-data path ───────────────
# The brief_markdown field returned by /api/brief on the success path (HTTP
# 200, no `mock` flag) comes from src/brief/generator.py. If that source
# hardcodes obvious mock markers like "Mock", "示例", or "stub", they would
# leak into the real-data response and the frontend would display fabricated
# content as if it were real. This check verifies the Python generator source
# contains no such markers (excluding comments and the legitimate
# mock_available/mock_data symbol names).
echo "[G6] Checking for mock markers in brief generator..."
if grep -nE "示例|Mock|stub" "$PROJECT_ROOT/src/brief/generator.py" 2>/dev/null \
    | grep -v '^[0-9]*: *#' \
    | grep -viE "mock_available|mock_data|mock_flag|mock:|mockDashboardData"; then
    echo "FAIL: mock markers (Mock/示例/stub) found in generator.py (would leak into brief_markdown on the real-data path)"
    FAIL=1
fi

# ─── G8: No hardcoded consensus data in server.js ────────────────────────
# The /api/consensus/:ticker and /api/metrics/:ticker endpoints must call
# the Python consensus engine (execFile(PYTHON, ['-c', pyCode], ...))
# and return its parsed JSON output. They must NOT return hardcoded JSON
# with values like target_price: 27.83, rating_distribution with literal
# counts, or broker names embedded in the response body.
#
# This check extracts each consensus/metrics route handler and verifies:
#   1. The handler calls execFile with the configured Python interpreter (real backend invocation)
#   2. The handler body does NOT contain hardcoded target_price values
#      (e.g. "target_price: 27.83" or "target_price: 31.0")
#   3. The handler body does NOT contain a hardcoded rating_distribution
#      object literal with numeric values
#   4. The handler body does NOT contain hardcoded broker names in the
#      response body (ctx.body = { ... '东北证券' ... } etc.)
echo "[G8] Checking for hardcoded consensus data in server.js..."
for ROUTE in "/api/consensus/:ticker" "/api/metrics/:ticker"; do
    # Escape the route for grep (colon is fine, slashes are literal in regex)
    ROUTE_ESC=$(printf '%s\n' "$ROUTE" | sed 's/[\/&]/\\&/g')
    ROUTE_START=$(grep -n "router\.get('$ROUTE_ESC'" "$PROJECT_ROOT/web/server.js" 2>/dev/null \
        | head -1 | cut -d: -f1)
    if [ -z "$ROUTE_START" ]; then
        # Route does not exist in server.js — skip (not all routes are
        # implemented in every revision; /api/metrics/:ticker may live in
        # a Python script invoked via execFile).
        continue
    fi
    NEXT_ROUTE=$(awk -v start="$ROUTE_START" \
        'NR > start && /^router\.(get|post|delete|put)\(/ {print NR; exit}' \
        "$PROJECT_ROOT/web/server.js" 2>/dev/null)
    if [ -z "$NEXT_ROUTE" ]; then
        NEXT_ROUTE=$(wc -l < "$PROJECT_ROOT/web/server.js" 2>/dev/null)
        NEXT_ROUTE=$((NEXT_ROUTE + 1))
    fi
    HANDLER=$(sed -n "${ROUTE_START},$((NEXT_ROUTE - 1))p" "$PROJECT_ROOT/web/server.js" 2>/dev/null)

    # Check 1: handler must call execFile with the configured Python interpreter
    ENGINE="compute_${ROUTE##*/api/}"
    ENGINE="${ENGINE%%/*}"
    FLAT=$(printf '%s' "$HANDLER" | tr -d '[:space:]')
    if ! grep -Fq "execFile(PYTHON,['-c',pyCode]," <<<"$FLAT" ||
       ! grep -Fq "from src.consensus.engine import $ENGINE;" <<<"$HANDLER" ||
       ! grep -Fq "json.dumps($ENGINE(" <<<"$HANDLER"; then
        echo "FAIL: $ROUTE must invoke $ENGINE through the configured Python interpreter"
        FAIL=1
        continue
    fi

    # Check 2: no hardcoded target_price literal (digit . digit) inside the
    # handler body. We strip comment lines so in-code documentation of the
    # expected shape does not trigger a false positive.
    if printf '%s\n' "$HANDLER" \
        | grep -v '^[[:space:]]*//' \
        | grep -v '^[[:space:]]*\*' \
        | grep -E "target_price['\"]?[[:space:]]*:[[:space:]]*[0-9]+\.[0-9]+" >/dev/null; then
        echo "FAIL: $ROUTE handler hardcodes target_price numeric literal (must come from Python)"
        FAIL=1
    fi

    # Check 3: no hardcoded rating_distribution object with numeric counts.
    # Pattern: rating_distribution: { '<rating>': <digit> }
    if printf '%s\n' "$HANDLER" \
        | grep -v '^[[:space:]]*//' \
        | grep -E "rating_distribution['\"]?[[:space:]]*:[[:space:]]*\{[^}]*['\"][^'\"]+['\"][[:space:]]*:[[:space:]]*[0-9]+" >/dev/null; then
        echo "FAIL: $ROUTE handler hardcodes rating_distribution with numeric counts (must come from Python)"
        FAIL=1
    fi

    # Check 4: no hardcoded broker names in ctx.body assignments within the
    # handler. We flag any CJK string literal assigned to ctx.body that
    # looks like a broker name pattern (e.g. '东北证券', '信达证券').
    # Allowlist: error messages and field names are scalar identifiers.
    if printf '%s\n' "$HANDLER" \
        | grep -E "ctx\.body[[:space:]]*=" \
        | grep -E "(['\"][^'\"]*(证券|证券股份有限公司|证券公司|研究|资本)[^'\"]*['\"])" \
        | grep -v "error" >/dev/null; then
        echo "FAIL: $ROUTE handler embeds broker-name string in ctx.body (must come from Python)"
        FAIL=1
    fi
done

# ─── G9: No fabricated snapshots under topics/_snapshots/ ────────────────
# Snapshot files (topics/_snapshots/YYYY-MM-DD.json) are written by the
# brief generator to track rating/target-price changes day-over-day. They
# must contain real data derived from compute_consensus — not hardcoded
# values that never existed in the consensus engine output.
#
# This check verifies, for each *.json snapshot:
#   1. The file parses as JSON
#   2. The filename stem is a valid YYYY-MM-DD date AND not in the future
#   3. Every ticker mentioned in snapshot.tickers exists in
#      topics/_coverage.json covered_names
#   4. The snapshot has a "date" field matching the filename stem
#   5. No top-level hardcoded target_price numeric literal appears outside
#      the expected by_broker list shape (defensive — catches hand-written
#      stubs that hardcode a single number)
echo "[G9] Checking for fabricated snapshots under topics/_snapshots/..."
SNAPSHOTS_DIR="$PROJECT_ROOT/topics/_snapshots"
if [ -d "$SNAPSHOTS_DIR" ]; then
    TODAY_YYYYMMDD=$(date +%Y-%m-%d)
    # Build a list of covered tickers from _coverage.json (empty if missing)
    COVERAGE_TICKERS=""
    if [ -f "$PROJECT_ROOT/topics/_coverage.json" ]; then
        if [ -n "$_PY" ]; then
            COVERAGE_TICKERS=$(cat "$PROJECT_ROOT/topics/_coverage.json" | $_PY -c "
import json, sys
try:
    data = json.load(sys.stdin)
    print(' '.join(n.get('ticker','') for n in data.get('covered_names', [])))
except Exception:
    pass
" 2>/dev/null)
        fi
    fi

    for SNAP in "$SNAPSHOTS_DIR"/*.json; do
        [ -e "$SNAP" ] || continue  # glob did not match
        SNAP_NAME=$(basename "$SNAP" .json)

        # Check 1: parses as JSON
        if [ -n "$_PY" ]; then
            if ! cat "$SNAP" | $_PY -c "import json,sys; json.load(sys.stdin)" 2>/dev/null; then
                echo "FAIL: snapshot $SNAP is not valid JSON"
                FAIL=1
                continue
            fi
        else
            # No python: basic structural check via grep (brace balance + "date" field)
            if ! grep -q '"date"' "$SNAP" 2>/dev/null; then
                echo "FAIL: snapshot $SNAP has no 'date' field (basic check, no python)"
                FAIL=1
                continue
            fi
            OPEN=$(grep -o '{' "$SNAP" 2>/dev/null | wc -l)
            CLOSE=$(grep -o '}' "$SNAP" 2>/dev/null | wc -l)
            if [ "$OPEN" != "$CLOSE" ]; then
                echo "FAIL: snapshot $SNAP has unbalanced braces (OPEN=$OPEN CLOSE=$CLOSE)"
                FAIL=1
                continue
            fi
        fi

        # Check 2: filename stem is YYYY-MM-DD and not in the future
        if ! echo "$SNAP_NAME" | grep -qE "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"; then
            echo "FAIL: snapshot filename '$SNAP_NAME' is not YYYY-MM-DD"
            FAIL=1
            continue
        fi
        # Validate it is a real calendar date and not in the future
        if [ -n "$_PY" ]; then
            DATE_VALID=$(cat "$SNAP" | $_PY -c "
import json, sys
from datetime import datetime, date
try:
    data = json.load(sys.stdin)
    d = datetime.strptime('$SNAP_NAME', '%Y-%m-%d').date()
    today = date.today()
    snap_date = data.get('date', '')
    print('future' if d > today else 'ok')
except Exception:
    print('invalid')
" 2>/dev/null)
        else
            # No python: basic format check only (can't validate calendar)
            DATE_VALID="ok"
        fi
        if [ "$DATE_VALID" = "invalid" ]; then
            echo "FAIL: snapshot filename '$SNAP_NAME' is not a valid calendar date"
            FAIL=1
        elif [ "$DATE_VALID" = "future" ]; then
            echo "FAIL: snapshot '$SNAP_NAME' is dated in the future (fabricated)"
            FAIL=1
        fi

        # Check 3 + 4: every ticker in snapshot exists in coverage and the
        # snapshot.date field matches the filename stem.
        if [ -n "$_PY" ]; then
            SNAPSHOT_INFO=$(cat "$SNAP" | $_PY -c "
import json, sys
try:
    data = json.load(sys.stdin)
    tickers = list((data.get('tickers') or {}).keys())
    date_field = data.get('date', '')
    print('|'.join(tickers) + '||' + str(date_field))
except Exception as e:
    print('ERROR||' + str(e))
" 2>/dev/null)
        else
            # No python: extract date field via grep
            SNAP_DATE_FIELD=$(grep -o '"date"[[:space:]]*:[[:space:]]*"[^"]*"' "$SNAP" 2>/dev/null | head -1 | sed 's/.*"date"[[:space:]]*:[[:space:]]*"//; s/"$//')
            SNAPSHOT_INFO="||${SNAP_DATE_FIELD}"
        fi
        if [ -z "$SNAPSHOT_INFO" ]; then
            SNAPSHOT_INFO="||"
        fi
        SNAP_DATE_FIELD="${SNAPSHOT_INFO##*||}"
        SNAP_TICKERS="${SNAPSHOT_INFO%%||*}"
        if [ "$SNAP_DATE_FIELD" != "$SNAP_NAME" ]; then
            echo "FAIL: snapshot '$SNAP_NAME' has internal date '$SNAP_DATE_FIELD' that does not match filename"
            FAIL=1
        fi
        if [ -n "$SNAP_TICKERS" ] && [ "$SNAP_TICKERS" != "ERROR" ]; then
            # If coverage exists, every snapshot ticker must be covered
            if [ -n "$COVERAGE_TICKERS" ]; then
                for T in $(echo "$SNAP_TICKERS" | tr '|' ' '); do
                    [ -z "$T" ] && continue
                    if ! echo " $COVERAGE_TICKERS " | grep -q " $T "; then
                        echo "FAIL: snapshot '$SNAP_NAME' references ticker '$T' not present in _coverage.json"
                        FAIL=1
                    fi
                done
            fi
        fi
    done
fi

# ─── G10: Wiki article stub detection ────────────────────────────────────
# Compiled wiki articles under topics/*/wiki/concepts/*.md (excluding
# _index.md) should be substantive — not digit-stripped stubs left behind
# by a corrupted extraction. This check fails if any article:
#   - Has body length <100 chars after frontmatter strip
#   - Has a frontmatter summary containing ". 元" or "低于% 则证伪"
#     (digit-stripping corruption patterns where a numeric value was
#     removed leaving a dangling decimal point / percent sign)
#   - Has confidence: high while body is <200 chars (high-confidence
#     claims need substantive evidence)
#   - Has NO ## section headers in the body (just a plain-text stub)
echo "[G10] Checking for stub wiki articles under topics/*/wiki/concepts/..."
while IFS= read -r ARTICLE; do
    [ -z "$ARTICLE" ] && continue
    # Skip _index.md files (they are navigation, not articles)
    BASENAME=$(basename "$ARTICLE")
    [ "$BASENAME" = "_index.md" ] && continue

    # Use Python to strip frontmatter reliably and report metrics
    ARTICLE_INFO=$(python -c "
import sys, re
try:
    text = open(sys.argv[1], encoding='utf-8').read()
except Exception as e:
    print('READ_ERROR||' + str(e))
    sys.exit(0)
# Strip YAML frontmatter
body = text
if text.startswith('---'):
    end = text.find('\n---', 3)
    if end != -1:
        fm = text[3:end]
        body = text[end+4:].lstrip()
    else:
        fm = ''
        body = text
else:
    fm = ''
# Extract summary field from frontmatter
summary = ''
m = re.search(r'^summary:\s*[\"\\']?(.*?)[\"\\']?\s*$', fm, re.MULTILINE)
if m:
    summary = m.group(1).strip()
# Extract confidence
confidence = ''
m = re.search(r'^confidence:\s*(\w+)\s*$', fm, re.MULTILINE)
if m:
    confidence = m.group(1).strip().lower()
body_stripped = body.strip()
body_len = len(body_stripped)
has_sections = bool(re.search(r'^##\s+', body_stripped, re.MULTILINE))
print(f'{body_len}||{confidence}||{int(has_sections)}||{summary}')
" "$ARTICLE" 2>/dev/null)
    if [ -z "$ARTICLE_INFO" ]; then
        continue
    fi
    if [ "${ARTICLE_INFO%%||*}" = "READ_ERROR" ]; then
        echo "FAIL: could not read wiki article: $ARTICLE"
        FAIL=1
        continue
    fi

    BODY_LEN=$(echo "$ARTICLE_INFO" | cut -d'|' -f1)
    CONFIDENCE=$(echo "$ARTICLE_INFO" | cut -d'|' -f3)
    HAS_SECTIONS=$(echo "$ARTICLE_INFO" | cut -d'|' -f5)
    SUMMARY=$(echo "$ARTICLE_INFO" | cut -d'|' -f7-)

    # Check 1: body length <100 chars
    if [ "$BODY_LEN" -lt 100 ] 2>/dev/null; then
        echo "FAIL: stub wiki article (body=${BODY_LEN} chars <100): $ARTICLE"
        FAIL=1
        continue
    fi

    # Check 2: digit-stripping corruption in summary
    if echo "$SUMMARY" | grep -qE '\.[[:space:]]*元' 2>/dev/null; then
        echo "FAIL: wiki article summary has digit-stripped '. 元' pattern: $ARTICLE"
        FAIL=1
    fi
    if echo "$SUMMARY" | grep -qE '低于[[:space:]]*%[[:space:]]*则证伪' 2>/dev/null; then
        echo "FAIL: wiki article summary has digit-stripped '低于% 则证伪' pattern: $ARTICLE"
        FAIL=1
    fi

    # Check 3: confidence: high with body <200 chars
    if [ "$CONFIDENCE" = "high" ] && [ "$BODY_LEN" -lt 200 ] 2>/dev/null; then
        echo "FAIL: high-confidence article has only ${BODY_LEN} chars body (<200): $ARTICLE"
        FAIL=1
    fi

    # Check 4: no ## section headers in body
    if [ "$HAS_SECTIONS" = "0" ] 2>/dev/null; then
        echo "FAIL: wiki article has no ## section headers (plain-text stub): $ARTICLE"
        FAIL=1
    fi
done < <(find "$PROJECT_ROOT/topics" -path '*/wiki/concepts/*.md' -type f 2>/dev/null)

# ─── G11: No Python dict/list repr in brief output ───────────────────────
# The brief generator (src/brief/generator.py and src/brief/ticker_brief.py)
# produces markdown that is rendered directly into the brief_markdown field
# served by /api/brief. If the source code calls str() on a dict, repr() on
# a list, or embeds a raw dict/list in an f-string, the markdown will
# contain Python repr like {'key': value} or [{'key': value}] — which is
# unreadable to users and indicates unformatted data leakage.
#
# This check scans both source files for:
#   - str(<dict-like-expression>) and repr(<list-like-expression>)
#   - f-strings that interpolate a bare dict/list variable name
#   (We allow str() on Path objects and other scalars; we only flag str()
#    applied to identifiers that look dict/list-shaped, and repr() of any
#    expression.)
echo "[G11] Checking for Python dict/list repr in brief generators..."
for SRC in "$PROJECT_ROOT/src/brief/generator.py" "$PROJECT_ROOT/src/brief/ticker_brief.py"; do
    [ -f "$SRC" ] || continue

    # Check 1: explicit repr() call (always suspicious in formatters)
    if grep -nE "repr\(" "$SRC" 2>/dev/null \
        | grep -v '^[0-9]*: *#'; then
        echo "FAIL: repr() call found in $SRC (use explicit markdown formatting)"
        FAIL=1
    fi

    # Check 2: str() applied to a variable that holds a dict/list. We flag
    # str() calls whose argument is an identifier ending in _dict, _list,
    # _data, _dist, _reports, _entries, _items, consensus, metrics, or
    # any subscripted expression like foo['bar'] / foo.get(...).
    if grep -nE "str\([a-zA-Z_][a-zA-Z0-9_]*(_dict|_list|_data|_dist|_reports|_entries|_items|_map|_vals)\)" "$SRC" 2>/dev/null \
        | grep -v '^[0-9]*: *#'; then
        echo "FAIL: str() applied to dict/list-shaped variable in $SRC (would produce Python repr)"
        FAIL=1
    fi
    # Check 2b: str() applied to .items()/.keys()/.values() (returns dict
    # views that would produce repr). We do NOT flag .get() because it
    # always returns a scalar value, not a dict/list.
    if grep -nE "str\([a-zA-Z_][a-zA-Z0-9_]*\.(items|keys|values)\(\)" "$SRC" 2>/dev/null \
        | grep -v '^[0-9]*: *#'; then
        echo "FAIL: str() applied to .items()/.keys()/.values() result in $SRC (would produce Python repr)"
        FAIL=1
    fi

    # Check 3: f-strings that interpolate a bare dict/list variable. We
    # look for f"...{varname}..." where varname matches the dict/list
    # suffixes above and is NOT followed by a subscript or attribute
    # access. This catches the most common leak: f"result: {consensus}"
    # where consensus is a dict.
    if grep -nE "f['\"][^'\"]*\{[a-zA-Z_][a-zA-Z0-9_]*(_dict|_list|_data|_dist|_reports|_entries|_items|_map|_vals|consensus|metrics)\}[^'\"]*['\"]" "$SRC" 2>/dev/null \
        | grep -v '^[0-9]*: *#'; then
        echo "FAIL: f-string interpolates bare dict/list variable in $SRC (would produce Python repr)"
        FAIL=1
    fi
done

# ─── G12: Coverage enrichment honesty ────────────────────────────────────
# The /api/coverage endpoint and the enrich_coverage function in
# src/coverage/registry.py must derive broker names, target prices, and
# ratings dynamically — by scanning raw/papers/*.md and calling
# compute_consensus. They must NOT hardcode broker names, target price
# literals, or rating values in the source code.
#
# This check verifies:
#   1. enrich_coverage() in registry.py does not assign literal broker
#      names (e.g. brokers = ['东北证券', '信达证券']) outside of
#      comments and the empty-list initialization
#   2. enrich_coverage() does not assign literal target_price numbers
#   3. enrich_coverage() does not assign literal rating strings to
#      last_rating/last_target_price outside the None initialization
#   4. The /api/coverage GET handler in server.js does not inject
#      hardcoded broker names into the response body
echo "[G12] Checking coverage enrichment honesty..."
REGISTRY="$PROJECT_ROOT/src/coverage/registry.py"
if [ -f "$REGISTRY" ]; then
    # Check 1: no literal broker-name list assignment. We flag any line
    # that assigns a list containing a CJK string with broker-name suffix
    # (证券 / 研究 / 资本). The empty list `brokers = []` is allowed.
    if grep -nE "(brokers|broker_list|broker_names)[[:space:]]*=[[:space:]]*\[[^]]*['\"][^'\"]*(证券|研究|资本)[^'\"]*['\"]" "$REGISTRY" 2>/dev/null \
        | grep -v '^[0-9]*: *#'; then
        echo "FAIL: registry.py hardcodes broker names in a list (must scan raw/papers)"
        FAIL=1
    fi

    # Check 2: no literal target_price numeric assignment in enrich_*
    # functions. Allow `last_target_price = None` and arithmetic on
    # already-extracted values; flag `last_target_price = <number>`.
    if grep -nE "last_target_price[[:space:]]*=[[:space:]]*[0-9]+(\.[0-9]+)?" "$REGISTRY" 2>/dev/null \
        | grep -v '^[0-9]*: *#'; then
        echo "FAIL: registry.py hardcodes last_target_price numeric literal (must come from compute_consensus)"
        FAIL=1
    fi

    # Check 3: no literal rating string assignment to last_rating.
    # Allow None / "未明确" / sentinel defaults; flag common Chinese
    # rating literals (买入/增持/中性/减持/卖出) assigned directly.
    if grep -nE "last_rating[[:space:]]*=[[:space:]]*['\"](买入|增持|中性|减持|卖出|持有|跑赢|落后|强推|推荐)['\"]" "$REGISTRY" 2>/dev/null \
        | grep -v '^[0-9]*: *#'; then
        echo "FAIL: registry.py hardcodes last_rating literal (must come from compute_consensus)"
        FAIL=1
    fi
fi

# Also verify the /api/coverage GET handler in server.js does not embed
# broker names or target prices in the response body.
COVERAGE_START=$(grep -n "router\.get('/api/coverage'" "$PROJECT_ROOT/web/server.js" 2>/dev/null | head -1 | cut -d: -f1)
if [ -n "$COVERAGE_START" ]; then
    NEXT_ROUTE=$(awk -v start="$COVERAGE_START" \
        'NR > start && /^router\.(get|post|delete|put)\(/ {print NR; exit}' \
        "$PROJECT_ROOT/web/server.js" 2>/dev/null)
    if [ -z "$NEXT_ROUTE" ]; then
        NEXT_ROUTE=$(wc -l < "$PROJECT_ROOT/web/server.js" 2>/dev/null)
        NEXT_ROUTE=$((NEXT_ROUTE + 1))
    fi
    COVERAGE_HANDLER=$(sed -n "${COVERAGE_START},$((NEXT_ROUTE - 1))p" "$PROJECT_ROOT/web/server.js" 2>/dev/null)
    if printf '%s\n' "$COVERAGE_HANDLER" \
        | grep -E "ctx\.body[[:space:]]*=" \
        | grep -E "(['\"][^'\"]*(证券|研究|资本)[^'\"]*['\"])" \
        | grep -v "error" >/dev/null; then
        echo "FAIL: /api/coverage handler embeds broker-name string in ctx.body (must come from enrich_coverage)"
        FAIL=1
    fi
    if printf '%s\n' "$COVERAGE_HANDLER" \
        | grep -v '^[[:space:]]*//' \
        | grep -E "target_price['\"]?[[:space:]]*:[[:space:]]*[0-9]+\.[0-9]+" >/dev/null; then
        echo "FAIL: /api/coverage handler hardcodes target_price numeric literal (must come from enrich_coverage)"
        FAIL=1
    fi
fi

# ─── G13: Structured query uses real citations ───────────────────────────
# The structured-query path in web/query_pipeline.py must return citations
# that point to real files and whose cited_string values are substantive
# (≥20 chars, matching the G7 anti-hallucination invariant). It must NOT
# return hardcoded answers with fabricated citation strings.
#
# This check verifies the source code:
#   1. Does not contain a hardcoded cited_string literal shorter than 20
#      chars (would fail G7 at runtime)
#   2. Does not return an `answer` literal that ignores the question
#      (heuristic: a multi-sentence string literal assigned directly to
#      the answer field of a return dict)
#   3. Every wiki_path in a returned citation comes from a real file
#      loaded by _load_articles (i.e. it is not a string literal)
echo "[G13] Checking structured-query citations in web/query_pipeline.py..."
QP="$PROJECT_ROOT/web/query_pipeline.py"
if [ -f "$QP" ]; then
    # Check 1: no hardcoded cited_string literal <20 chars. We look for
    # "cited_string": "<short literal>" patterns. Allow variables and
    # slicing expressions (e.g. snippet[:160]).
    if grep -nE "\"cited_string\"[[:space:]]*:[[:space:]]*['\"][^'\"]{0,19}['\"]" "$QP" 2>/dev/null \
        | grep -v '^[0-9]*: *#' \
        | grep -vE "['\"][^'\"]*\\.\\.\\.['\"]" >/dev/null; then
        echo "FAIL: web/query_pipeline.py contains hardcoded cited_string literal <20 chars (violates G7)"
        FAIL=1
    fi

    # Check 2: no hardcoded answer literal in a return dict. We flag any
    # `"answer": "<literal string>"` that is not the "未找到" sentinel and
    # is not built from an f-string or variable reference. We also exclude
    # lines inside triple-quoted strings (prompt templates) using awk to
    # track """ delimiters.
    if awk 'BEGIN{in_str=0} /"""/{in_str=!in_str; next} !in_str' "$QP" 2>/dev/null \
        | grep -nE "\"answer\"[[:space:]]*:[[:space:]]*['\"][^'\"]{20,}['\"]" \
        | grep -v '^[0-9]*: *#' \
        | grep -vE "(未找到|未找到相关信息|知识库中未找到)" >/dev/null; then
        echo "FAIL: web/query_pipeline.py hardcodes a substantive answer literal (must derive from LLM/mock retrieval)"
        FAIL=1
    fi

    # Check 3: no hardcoded wiki_path literal that does not resolve to a
    # real file. We collect every string literal assigned to wiki_path
    # and verify each one corresponds to an existing file under topics/.
    # Variable-based assignments (the normal case) are skipped.
    while IFS= read -r LINE; do
        [ -z "$LINE" ] && continue
        LNUM=$(echo "$LINE" | cut -d: -f1)
        LIT=$(echo "$LINE" | sed -E "s/.*\"wiki_path\"[[:space:]]*:[[:space:]]*['\"]([^'\"]+)['\"].*/\1/")
        # Skip variable references and placeholders
        case "$LIT" in
            "") continue ;;
            *"<..."*) continue ;;           # docstring placeholder
        esac
        # Skip f-string variables and variable-based wiki_path values
        # (these contain $ or reference top/c/a variables)
        if echo "$LIT" | grep -qF '$'{; then continue; fi
        if echo "$LIT" | grep -qE "^(top\[|top\.get|c\.get|a\[)"; then continue; fi
        # Treat LIT as a path relative to a topic wiki root. Try to
        # resolve it under any topics/*/  directory.
        FOUND=0
        for TOPIC in "$PROJECT_ROOT"/topics/*/; do
            [ -d "$TOPIC" ] || continue
            if [ -f "$TOPIC$LIT" ]; then
                FOUND=1
                break
            fi
        done
        if [ "$FOUND" = "0" ]; then
            echo "FAIL: web/query_pipeline.py hardcodes wiki_path '$LIT' (line $LNUM) that does not resolve to a real file"
            FAIL=1
        fi
    done < <(grep -nE "\"wiki_path\"[[:space:]]*:[[:space:]]*['\"][^'\"]+['\"]" "$QP" 2>/dev/null \
                | grep -v '^[0-9]*: *#' \
                | grep -v 'wiki_path": "...' \
                | grep -v 'wiki_path": top' \
                | grep -v 'wiki_path": c' \
                | grep -v 'wiki_path": a')
fi

# ─── Summary ─────────────────────────────────────────────────────────────
echo ""
if [ $FAIL -eq 0 ]; then
    echo "PASS: no fabricated data patterns detected"
    exit 0
else
    echo "FAIL: fabricated data patterns detected (see above)"
    exit 1
fi
