"""Morning brief generator — produces a daily brief from wiki activity."""
import argparse
import json
import sys
from datetime import datetime, date as date_cls
from pathlib import Path

from coverage.fields import FIELD_LABELS, FIELD_VALUES
from consensus.engine import compute_consensus


def _parse_log_line(line):
    """Parse a log line of the form: ## [YYYY-MM-DD] operation | Description.

    Returns (date_str, op, desc) or None if the line does not match.
    """
    if not line.startswith("## ["):
        return None
    try:
        date_part = line.split("]")[0].replace("## [", "")
        rest = line.split("]", 1)[1].strip()
        if "|" in rest:
            op, desc = rest.split("|", 1)
            op = op.strip()
            desc = desc.strip()
        else:
            op = rest.strip()
            desc = ""
        return date_part, op, desc
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Staleness + consensus helpers (FIX 1 / FIX 2)
# ---------------------------------------------------------------------------

def _days_since(date_str, today=None):
    """Return integer days between date_str (YYYY-MM-DD) and today.

    Returns None if date_str cannot be parsed. Today defaults to datetime.now().
    """
    if not date_str or date_str == "unknown":
        return None
    try:
        d = datetime.strptime(date_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None
    today = today or date_cls.today()
    return (today - d).days


def _staleness_status(cons, today=None):
    """Classify a ticker's coverage freshness from its consensus report list.

    Returns (status, broker_ages) where status is one of:
      - "新鲜"      : all broker reports < 90 days old
      - "部分陈旧"  : at least one report between 90 and 180 days, OR
                     some (but not all) reports > 180 days
      - "陈旧"      : every report > 180 days
    broker_ages is a list of (broker, date_str, days) tuples for diagnostic use.
    """
    if not isinstance(cons, dict):
        return ("未知", [])
    tp = cons.get("target_price", {}) or {}
    brokers = tp.get("by_broker", []) or []
    if not brokers:
        return ("未知", [])

    ages = []
    for r in brokers:
        if not isinstance(r, dict):
            continue
        days = _days_since(r.get("date"), today=today)
        if days is None:
            continue
        ages.append((r.get("broker", "未知"), r.get("date"), days))

    if not ages:
        return ("未知", [])

    all_days = [a[2] for a in ages]
    if all(d < 90 for d in all_days):
        return ("新鲜", ages)
    if all(d > 180 for d in all_days):
        return ("陈旧", ages)
    return ("部分陈旧", ages)


def _format_rating_dist(rating_dist):
    """Format rating_distribution dict as '增持×2, 买入×1'."""
    if not isinstance(rating_dist, dict) or not rating_dist:
        return "无"
    parts = []
    # Stable ordering: by descending count, then by rating name.
    for rating, count in sorted(rating_dist.items(),
                                 key=lambda kv: (-kv[1], kv[0])):
        parts.append(f"{rating}×{count}")
    return ", ".join(parts) if parts else "无"


def _format_target_price(tp):
    """Format target_price mean as '¥27.83' or '无' if missing."""
    if isinstance(tp, dict):
        mean = tp.get("mean")
        if mean is not None:
            return f"¥{mean}"
    return "无"


def _latest_report_date(cons):
    """Return the most recent broker report date (YYYY-MM-DD string) or '无'."""
    if not isinstance(cons, dict):
        return "无"
    tp = cons.get("target_price", {}) or {}
    brokers = tp.get("by_broker", []) or []
    dates = []
    for r in brokers:
        if isinstance(r, dict) and r.get("date") and r["date"] != "unknown":
            dates.append(r["date"])
    return max(dates) if dates else "无"


# ---------------------------------------------------------------------------
# Snapshot diff helpers (FIX 3)
# ---------------------------------------------------------------------------

def _snapshots_dir(project_root):
    return Path(project_root) / "topics" / "_snapshots"


def _load_previous_snapshot(snapshots_dir, today_str):
    """Load the most recent snapshot strictly older than today_str.

    Returns the parsed dict or None if no prior snapshot exists.
    """
    if not snapshots_dir.exists():
        return None
    candidates = []
    for p in snapshots_dir.glob("*.json"):
        stem = p.stem
        # Only consider YYYY-MM-DD filenames.
        try:
            d = datetime.strptime(stem, "%Y-%m-%d").date()
        except ValueError:
            continue
        if stem >= today_str:
            continue
        candidates.append((stem, p))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    _, latest_path = candidates[0]
    try:
        return json.loads(latest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _write_snapshot(snapshots_dir, today_str, ticker_data):
    """Write today's snapshot file. Returns the written Path or None on error."""
    try:
        snapshots_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "date": today_str,
            "tickers": ticker_data,
        }
        out = snapshots_dir / f"{today_str}.json"
        out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return out
    except OSError:
        return None


def _build_snapshot_ticker_data(consensus_by_ticker):
    """Build the per-ticker payload for the snapshot file."""
    out = {}
    for ticker, cons in consensus_by_ticker.items():
        if not isinstance(cons, dict) or cons.get("error"):
            continue
        tp = cons.get("target_price", {}) or {}
        brokers = tp.get("by_broker", []) or []
        broker_ratings = {}
        for r in brokers:
            if not isinstance(r, dict):
                continue
            broker_ratings[r.get("broker", "未知")] = {
                "rating": r.get("rating", "未明确"),
                "target_price": r.get("target_price"),
                "date": r.get("date", "unknown"),
            }
        out[ticker] = {
            "consensus_tp": tp.get("mean"),
            "rating_dist": cons.get("rating_distribution", {}) or {},
            "broker_ratings": broker_ratings,
        }
    return out


def _diff_snapshots(prev, current):
    """Compute rating/TP changes between two snapshots.

    Returns a list of human-readable change strings. Empty list == no changes.
    Each change string is suitable for direct rendering as a bullet point.
    """
    if not isinstance(prev, dict) or not isinstance(current, dict):
        return []
    prev_tickers = prev.get("tickers", {}) or {}
    curr_tickers = current.get("tickers", {}) or {}
    changes = []

    for ticker, curr_data in curr_tickers.items():
        prev_data = prev_tickers.get(ticker) or {}
        prev_brokers = prev_data.get("broker_ratings", {}) or {}
        curr_brokers = curr_data.get("broker_ratings", {}) or {}

        for broker, curr_br in curr_brokers.items():
            prev_br = prev_brokers.get(broker)

            if prev_br is None:
                # New broker coverage
                rating = curr_br.get("rating", "未明确")
                tp = curr_br.get("target_price")
                if tp is not None:
                    changes.append(
                        f"- {broker} 首次覆盖 {ticker} 给予{rating}，目标价¥{tp}"
                    )
                else:
                    changes.append(
                        f"- {broker} 首次覆盖 {ticker} 给予{rating}"
                    )
                continue

            # Existing broker: check rating and TP changes
            prev_rating = prev_br.get("rating", "未明确")
            curr_rating = curr_br.get("rating", "未明确")
            prev_tp = prev_br.get("target_price")
            curr_tp = curr_br.get("target_price")

            if prev_rating != curr_rating:
                changes.append(
                    f"- {broker} 调整 {ticker} 评级：{prev_rating} → {curr_rating}"
                )
            else:
                # Rating unchanged — note maintenance (only when other changes
                # exist we still emit the maintenance line so analysts see the
                # broker is still actively covering).
                # We collect these separately and append at end if any other
                # changes exist; if NO changes at all, we'll filter them out.
                pass

            if prev_tp != curr_tp:
                if prev_tp is None and curr_tp is not None:
                    changes.append(
                        f"- {broker} 给予 {ticker} 目标价¥{curr_tp}"
                    )
                elif prev_tp is not None and curr_tp is None:
                    changes.append(
                        f"- {broker} 撤销 {ticker} 目标价（原¥{prev_tp}）"
                    )
                else:
                    changes.append(
                        f"- {broker} 调整 {ticker} 目标价：¥{prev_tp} → ¥{curr_tp}"
                    )

    # Append maintenance notes only if there were other changes (so the section
    # is non-empty). Maintenance alone == "no change".
    if changes:
        maintained = []
        for ticker, curr_data in curr_tickers.items():
            prev_data = prev_tickers.get(ticker) or {}
            prev_brokers = prev_data.get("broker_ratings", {}) or {}
            curr_brokers = curr_data.get("broker_ratings", {}) or {}
            for broker, curr_br in curr_brokers.items():
                prev_br = prev_brokers.get(broker)
                if prev_br is None:
                    continue
                if prev_br.get("rating") == curr_br.get("rating") and \
                   prev_br.get("target_price") == curr_br.get("target_price"):
                    rating = curr_br.get("rating", "未明确")
                    maintained.append(
                        f"- {broker} 维持 {ticker} {rating}评级"
                    )
        changes.extend(maintained)

    return changes


def _format_consensus_as_markdown(cons):
    """Format a consensus dict as human-readable markdown bullets.

    Renders target_price stats, rating_distribution, and broker_reports
    as nested bullet lists instead of Python repr (e.g. avoids
    ``{'增持': 2, '买入': 1}``). Returns a list of markdown lines.
    """
    lines = []
    if not isinstance(cons, dict):
        return lines

    tp = cons.get("target_price", {}) or {}
    if isinstance(tp, dict) and tp:
        lines.append("- 目标价统计:")
        for key in ("mean", "median", "high", "low", "count"):
            val = tp.get(key)
            if val is not None:
                lines.append(f"  - {key}: {val}")

    rating_dist = cons.get("rating_distribution", {}) or {}
    if isinstance(rating_dist, dict) and rating_dist:
        lines.append("- 评级分布:")
        for rating, count in rating_dist.items():
            lines.append(f"  - {rating}: {count}")

    broker_reports = tp.get("by_broker", []) or [] if isinstance(tp, dict) else []
    if isinstance(broker_reports, list) and broker_reports:
        lines.append("- 券商报告:")
        for report in broker_reports:
            if not isinstance(report, dict):
                lines.append(f"  - {report}")
                continue
            broker = report.get("broker", "未知")
            tp_val = report.get("target_price")
            rating = report.get("rating", "未明确")
            date = report.get("date", "unknown")
            tp_str = f"{tp_val}" if tp_val is not None else "N/A"
            lines.append(
                f"  - {broker} ({date}): 目标价 {tp_str}, 评级 {rating}"
            )

    return lines


def generate_brief(project_root, date=None):
    """Generate morning brief for given date (YYYY-MM-DD). 'today' resolves to now()."""
    if not date or date == "today":
        date = datetime.now().strftime("%Y-%m-%d")

    project = Path(project_root)
    topics_dir = project / "topics"

    recent_ingests = []
    recent_compiles = []
    recent_audits = []

    if topics_dir.exists():
        for topic_dir in topics_dir.iterdir():
            if not topic_dir.is_dir() or topic_dir.name.startswith("."):
                continue
            log_file = topic_dir / "log.md"
            if not log_file.exists():
                continue
            try:
                text = log_file.read_text(encoding="utf-8")
            except OSError:
                continue
            for line in text.split("\n"):
                parsed = _parse_log_line(line)
                if not parsed:
                    continue
                log_date, op, desc = parsed
                if log_date != date:
                    continue
                entry = {"topic": topic_dir.name, "op": op, "desc": desc}
                if "ingest" in op:
                    recent_ingests.append(entry)
                elif "compile" in op:
                    recent_compiles.append(entry)
                elif "audit" in op:
                    recent_audits.append(entry)

    # Load coverage list
    coverage_file = topics_dir / "_coverage.json" if topics_dir.exists() else None
    coverage = []
    if coverage_file and coverage_file.exists():
        try:
            coverage = (
                json.loads(coverage_file.read_text(encoding="utf-8"))
                .get("covered_names", [])
            )
        except (json.JSONDecodeError, OSError):
            coverage = []

    for item in coverage:
        slug = item.get("topic_slug") or f"company-{item.get('ticker')}"
        item["has_research"] = any((topics_dir / slug / "raw/papers").glob("*.md"))

    # Group coverage by field (5-field enum, see coverage.fields)
    by_field = {}
    for c in coverage:
        field = c.get("field", "unknown")
        if field not in FIELD_VALUES:
            continue
        by_field.setdefault(field, []).append(c)

    fields_section = []
    for field in sorted(by_field.keys()):
        tickers = by_field[field]
        fields_section.append({
            "field": field,
            "label": FIELD_LABELS[field],
            "ticker_count": len(tickers),
            "tickers": [t["ticker"] for t in tickers],
        })

    brief_lines = [
        f"# 晨会简报 · {date}",
        "",
        f"覆盖股票池: {len(coverage)} 只",
        f"24小时摄入: {len(recent_ingests)} 篇",
        f"编译完成: {len(recent_compiles)} 篇",
        f"审计完成: {len(recent_audits)} 次",
        "",
    ]

    if recent_ingests:
        brief_lines.append("## 新摄入")
        for ing in recent_ingests[:5]:
            brief_lines.append(f"- [{ing['topic']}] {ing['desc']}")
        brief_lines.append("")

    if fields_section:
        brief_lines.append("## 行业分组")
        for fs in fields_section:
            brief_lines.append(
                f"- {fs['label']} ({fs['field']}): {fs['ticker_count']} 只 — {', '.join(fs['tickers'])}"
            )
        brief_lines.append("")

    if coverage:
        brief_lines.append("## 覆盖列表")
        for c in coverage[:10]:
            brief_lines.append(
                f"- {c.get('ticker', '')} {c.get('name', '')} ({FIELD_LABELS.get(c.get('field', ''), c.get('field', ''))})"
            )
        brief_lines.append("")

    # --- Pre-compute consensus for every covered ticker with research ---
    # Cached once so the consensus table, staleness alerts, contradictions,
    # and rating-change snapshot all share the same source of truth without
    # re-running compute_consensus four times per ticker.
    today_date = date_cls.today()
    consensus_by_ticker = {}
    for c in coverage:
        ticker = c.get("ticker")
        if not ticker or not c.get("has_research"):
            continue
        try:
            cons = compute_consensus(project_root, ticker)
        except Exception:
            continue
        if isinstance(cons, dict) and not cons.get("error"):
            consensus_by_ticker[ticker] = cons

    # --- FIX 1: 覆盖股票共识一览 (per-ticker consensus table) ---
    # Show a one-row-per-ticker summary so analysts don't have to call
    # /api/ticker-brief/:ticker for each stock individually.
    cons_rows = []
    for c in coverage:
        ticker = c.get("ticker", "")
        if not ticker or not c.get("has_research"):
            continue
        cons = consensus_by_ticker.get(ticker)
        if not cons:
            continue
        tp = cons.get("target_price", {}) or {}
        report_count = cons.get("report_count", 0)
        tp_str = _format_target_price(tp)
        rating_str = _format_rating_dist(cons.get("rating_distribution"))
        latest = _latest_report_date(cons)
        status, _ = _staleness_status(cons, today=today_date)
        # Mark non-fresh rows with a warning glyph for at-a-glance scanning.
        status_cell = status if status == "新鲜" else f"⚠ {status}"
        cons_rows.append({
            "ticker": ticker,
            "name": c.get("name", ""),
            "broker_count": report_count,
            "tp_str": tp_str,
            "rating_str": rating_str,
            "latest": latest,
            "status": status_cell,
            "status_raw": status,
        })

    if cons_rows:
        brief_lines.append("## 覆盖股票共识一览")
        brief_lines.append("")
        brief_lines.append(
            "| 代码 | 名称 | 券商数 | 目标价共识 | 评级分布 | 最新研报 | 状态 |"
        )
        brief_lines.append(
            "|------|------|--------|-----------|---------|---------|------|"
        )
        for r in cons_rows:
            brief_lines.append(
                f"| {r['ticker']} | {r['name']} | {r['broker_count']} | "
                f"{r['tp_str']} | {r['rating_str']} | {r['latest']} | {r['status']} |"
            )
        brief_lines.append("")

    # --- FIX 2: 覆盖陈旧提醒 (staleness alerts) ---
    # Surface (a) tickers with no broker coverage at all, and (b) tickers
    # where individual broker reports are >180 days old, so the analyst
    # knows which coverage to refresh.
    no_coverage = []
    stale_bullets = []
    for c in coverage:
        ticker = c.get("ticker", "")
        name = c.get("name", "")
        if not ticker:
            continue
        if not c.get("has_research"):
            no_coverage.append({"ticker": ticker, "name": name})
            continue
        cons = consensus_by_ticker.get(ticker)
        if not cons:
            no_coverage.append({"ticker": ticker, "name": name})
            continue
        status, ages = _staleness_status(cons, today=today_date)
        # Only flag reports older than 180 days.
        stale_brokers = [(b, d, days) for (b, d, days) in ages if days > 180]
        if not stale_brokers:
            continue
        # If every broker is stale, treat as fully stale; otherwise partial.
        all_stale = bool(ages) and all(days > 180 for _, _, days in ages)
        for broker, bdate, days in stale_brokers:
            tag = "完全陈旧" if all_stale else "部分陈旧"
            stale_bullets.append({
                "ticker": ticker,
                "name": name,
                "tag": tag,
                "broker": broker,
                "date": bdate,
                "days": days,
            })

    if no_coverage or stale_bullets:
        brief_lines.append("## 覆盖陈旧提醒")
        brief_lines.append("")
        brief_lines.append("以下股票的研究覆盖已过期，建议更新：")
        for entry in no_coverage:
            brief_lines.append(
                f"- **{entry['ticker']} {entry['name']}**：无任何券商研报，建议尽快建立覆盖"
            )
        for sb in stale_bullets:
            brief_lines.append(
                f"- **{sb['ticker']} {sb['name']}**（{sb['tag']}）："
                f"{sb['broker']}报告已发布 {sb['days']} 天"
                f"（{sb['date']}），建议获取最新研报"
            )
        brief_lines.append("")

    # --- FIX 4: Enhanced contradictions ---
    # Original logic surfaced >20% target-price spreads. We additionally
    # surface (a) rating disagreements across brokers and (b) target-price
    # gaps where some brokers publish a TP and others don't. All entries
    # are derived from real consensus data — never fabricated.
    contradictions = []
    for c in coverage:
        ticker = c.get("ticker")
        if not ticker:
            continue
        cons = consensus_by_ticker.get(ticker)
        if not cons:
            continue
        tp = cons.get("target_price", {}) or {}
        brokers = tp.get("by_broker", []) or []
        rating_dist = cons.get("rating_distribution", {}) or {}
        name = c.get("name", ticker)

        # (a) Target-price spread > 20% (existing logic, kept intact).
        high, low = tp.get("high"), tp.get("low")
        if high and low and low > 0:
            spread_pct = (high - low) / low * 100.0
            if spread_pct > 20:
                contradictions.append({
                    "type": "tp_spread",
                    "entity": name,
                    "ticker": ticker,
                    "claim_a": f"高目标价 {high:.2f}",
                    "claim_b": f"低目标价 {low:.2f}",
                    "severity": "HIGH" if spread_pct > 40 else "MEDIUM",
                    "spread_pct": round(spread_pct, 1),
                    "consensus": cons,
                })

        # (b) Rating disagreements — brokers land in different canonical
        # rating buckets (买入 vs 增持, 增持 vs 中性, etc.).
        if isinstance(rating_dist, dict) and len(rating_dist) > 1:
            # Skip "未明确" — that's absence of a rating, not a disagreement.
            real_ratings = {k: v for k, v in rating_dist.items()
                            if k and k != "未明确"}
            if len(real_ratings) > 1:
                # Build "国泰海通 增持 vs 浙商证券 买入" style summary.
                per_broker = []
                for r in brokers:
                    if not isinstance(r, dict):
                        continue
                    rt = r.get("rating")
                    if rt and rt != "未明确":
                        per_broker.append((r.get("broker", "未知"), rt))
                if len(per_broker) >= 2:
                    summary = " vs ".join(f"{b} {rt}" for b, rt in per_broker)
                    contradictions.append({
                        "type": "rating_disagreement",
                        "entity": name,
                        "ticker": ticker,
                        "claim_a": per_broker[0][1],
                        "claim_b": per_broker[1][1] if len(per_broker) > 1 else "",
                        "severity": "MEDIUM",
                        "summary": summary,
                        "rating_dist": rating_dist,
                        "consensus": cons,
                    })

        # (c) Target-price gaps — some brokers publish a TP and others don't.
        # A TP/no-TP split is itself a material disagreement on valuation
        # methodology. Format: "国泰海通目标价¥27.83 vs 东北证券无明确目标价".
        tp_holders = []
        no_tp_holders = []
        for r in brokers:
            if not isinstance(r, dict):
                continue
            broker = r.get("broker", "未知")
            rating = r.get("rating", "未明确")
            rtp = r.get("target_price")
            if rtp is not None:
                tp_holders.append((broker, rtp, rating))
            else:
                no_tp_holders.append((broker, rating))
        if tp_holders and no_tp_holders:
            tp_summary_parts = [
                f"{b}目标价¥{tp}" for (b, tp, _) in tp_holders
            ]
            no_tp_summary_parts = [
                f"{b}无明确目标价" + (f"（仅给予{rt}评级）" if rt and rt != "未明确" else "")
                for (b, rt) in no_tp_holders
            ]
            summary = " vs ".join(tp_summary_parts + no_tp_summary_parts)
            contradictions.append({
                "type": "tp_gap",
                "entity": name,
                "ticker": ticker,
                "claim_a": tp_summary_parts[0] if tp_summary_parts else "",
                "claim_b": no_tp_summary_parts[0] if no_tp_summary_parts else "",
                "severity": "LOW",
                "summary": summary,
                "consensus": cons,
            })

    # Render contradictions as readable markdown. Each type gets a tailored
    # header line; the consensus breakdown is appended underneath for context.
    if contradictions:
        brief_lines.append("## 共识矛盾")
        brief_lines.append("")
        for con in contradictions:
            brief_lines.append(f"### {con['entity']}")
            ctype = con.get("type", "tp_spread")
            if ctype == "tp_spread":
                brief_lines.append(f"- 严重程度: {con['severity']}")
                brief_lines.append(f"- 价差幅度: {con['spread_pct']}%")
                brief_lines.append(f"- {con['claim_a']} vs {con['claim_b']}")
            elif ctype == "rating_disagreement":
                brief_lines.append(f"- 严重程度: {con['severity']}")
                brief_lines.append(f"- 评级分歧: {con.get('summary', '')}")
                brief_lines.append(f"- 评级分布: {_format_rating_dist(con.get('rating_dist'))}")
            elif ctype == "tp_gap":
                brief_lines.append(f"- 严重程度: {con['severity']}")
                brief_lines.append(f"- 目标价差异: {con.get('summary', '')}")
            brief_lines.extend(_format_consensus_as_markdown(con.get("consensus", {})))
            brief_lines.append("")
        brief_lines.append("")

    # --- FIX 3: 评级变化 (baseline snapshot + diff) ---
    # Replace the previous "Phase 2 规划中" placeholder. On first run we
    # write today's baseline snapshot; on subsequent runs we diff against
    # the most recent prior snapshot and surface rating/TP changes.
    snapshots_dir = _snapshots_dir(project)
    current_snapshot_data = _build_snapshot_ticker_data(consensus_by_ticker)
    prev_snapshot = _load_previous_snapshot(snapshots_dir, date)
    current_snapshot = {"date": date, "tickers": current_snapshot_data}
    snapshot_path = _write_snapshot(snapshots_dir, date, current_snapshot_data)

    brief_lines.append("## 评级变化")
    if prev_snapshot is None:
        brief_lines.append(
            "> 首次快照已创建。明日将展示评级变化对比。"
        )
        if snapshot_path:
            try:
                rel = snapshot_path.relative_to(project)
                brief_lines.append(f"> 快照路径: `{rel}`")
            except ValueError:
                brief_lines.append(f"> 快照路径: `{snapshot_path}`")
    else:
        changes = _diff_snapshots(prev_snapshot, current_snapshot)
        if changes:
            brief_lines.append(
                f"对比基准: {prev_snapshot.get('date', '未知')} → {date}"
            )
            brief_lines.append("")
            for line in changes:
                brief_lines.append(line)
        else:
            brief_lines.append(
                f"对比基准: {prev_snapshot.get('date', '未知')} → {date}，无评级或目标价变化。"
            )
    brief_lines.append("")

    return {
        "brief_markdown": "\n".join(brief_lines),
        "date": date,
        "generated_at": datetime.now().isoformat(),
        "watchlist": coverage,
        "recent_updates": recent_ingests[:10],
        "contradictions": contradictions,
        "coverage_count": len(coverage),
        "source_count": len(recent_ingests),
        "fields": fields_section,
        "consensus_rows": cons_rows,
        "staleness": {
            "no_coverage": no_coverage,
            "stale": stale_bullets,
        },
        "rating_changes": {
            "had_previous_snapshot": prev_snapshot is not None,
            "previous_date": prev_snapshot.get("date") if prev_snapshot else None,
            "snapshot_path": str(snapshot_path) if snapshot_path else None,
            "changes": _diff_snapshots(prev_snapshot, current_snapshot)
                       if prev_snapshot else [],
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate morning brief.")
    parser.add_argument("--date", default=None, help="YYYY-MM-DD or 'today'")
    parser.add_argument("--project-root", default=None)
    args = parser.parse_args()

    project_root = args.project_root or str(Path(__file__).parent.parent.parent)
    result = generate_brief(project_root, args.date)
    print(json.dumps(result, ensure_ascii=False, indent=2))
