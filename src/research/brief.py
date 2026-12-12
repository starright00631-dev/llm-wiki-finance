"""Generate a deterministic research agenda. Computations remain separate from source statements."""

from statistics import median
from .analysis import change


def brief(report):
    items = []

    def add(title, detail, action, refs):
        items.append(dict(title=title, detail=detail, action=action, refs=refs))

    for rule in report["checks"]:
        if rule["state"] in ("到期待核", "触发反证"):
            add(
                ("事后复盘 · " if rule.get("retrospective") else "")
                + rule["state"]
                + " · "
                + rule["claim"],
                "反方解释 · " + rule["counter"],
                rule["next"],
                [rule["actual"]] if rule["actual"] else [],
            )
    rows = [r for r in report["rows"] if r["key"] == "profit" and r["n"]]
    for r in rows[:2]:
        fresh = [v["value"] for v in r["entries"] if v["age"] <= 180]
        age = max(e["age"] for e in r["entries"])
        baseline = f"{r['n']} 家机构的样本中位数为 {r['median']:,.2f} 亿元"
        if r["actual"]:
            a = r["actual"]["value"]
            gap = f"，相差 {r['surprise']:+.2f}%" if r["surprise"] is not None else ""
            position = (
                "低于全部样本"
                if a < r["low"]
                else "高于全部样本"
                if a > r["high"]
                else "在样本范围内"
            )
            add(
                f"{r['year']} 年归母净利润{position}",
                f"{baseline}，年报披露 {a:,.2f} 亿元{gap}。",
                "对照收入、利润率和现金流，区分经营变化与预测过时。",
                [r["actual"], *r["entries"]],
            )
        elif r["n"] > 1:
            low = min(r["entries"], key=lambda e: e["value"])
            high = max(r["entries"], key=lambda e: e["value"])
            add(
                f"{r['year']} 年归母净利润预测相差 {r['high'] - r['low']:,.2f} 亿元",
                f"{baseline}。{low['broker']} 与 {high['broker']} 分别为区间两端。",
                "核对两份报告对销量、价格、费用率的假设，检查预测时间差。",
                [low, high],
            )
        else:
            add(
                f"{r['year']} 年只有单家预测",
                baseline + "，不足以判断机构间分歧。",
                "补充独立来源，核对是否有更近期的预测。",
                r["entries"],
            )
        revised = [v for v in r["entries"] if v["previous"] and v["revision"]]
        if revised:
            main = max(revised, key=lambda v: abs(v["revision"]))
            prev = main["previous"]
            add(
                f"{r['year']} 年预测修订幅度最大的是{main['broker']}",
                f"有 {len(revised)} 家机构的预测发生变化。{main['broker']}从 {prev['value']:,.2f} 亿元"
                f"调整到 {main['value']:,.2f} 亿元，变动 {main['revision']:+.2f}%。",
                "对照两份材料的收入和利润率假设。库内两次观察之间可能另有报告。",
                [prev, main],
            )
        if len(fresh) < r["n"]:
            recent = f"中位数为 {median(fresh):,.2f} 亿元" if fresh else "没有可用观测"
            delta = (
                change(r["actual"]["value"], median(fresh))
                if fresh and r["actual"]
                else None
            )
            gap = f"，实际相对该值偏差 {delta:+.2f}%" if delta is not None else ""
            add(
                f"{r['year']} 年样本中最早的预测距基准日 {age} 天",
                f"仅保留基准日前 180 天内的材料，剩下 {len(fresh)} 家，{recent}{gap}。",
                "补齐临近披露日的预测，再判断偏差是否来自过早的假设。",
                r["entries"],
            )
    for b in report["bridges"][:1]:
        add(
            f"{b['year']} 年利润同比变动 {b['delta']:+,.2f} 亿元",
            f"按上年归母净利率计算，收入变动贡献 {b['scale']:+,.2f} 亿元，"
            f"按当年收入计算，净利率变动贡献 {b['margin']:+,.2f} 亿元。",
            "这是算术分解。继续查分部量价、税金、期间费用与少数股东损益。",
            b["sources"],
        )
        if b["cash_change"] is not None and b["profit_change"] is not None:
            add(
                "现金流与利润增速相差 %.2f 个百分点"
                % abs(b["cash_change"] - b["profit_change"]),
                f"经营活动现金流净额同比 {b['cash_change']:+.2f}%，归母净利润同比 {b['profit_change']:+.2f}%。",
                "查现金流量表补充资料中的应收、存货、预收与税费变动，并核对合并范围。",
                b["sources"],
            )
    seen = set()
    for insight in report.get("insights", []):
        category = insight["category"]
        key = insight["key"]
        if (category, key) in seen or (category == "quarters" and key != "profit"):
            continue
        seen.add((category, key))
        title, action = {
            "quarters": (
                "分季核对",
                "分季数取自年报。核对单季收入、利润率和去年同期基数。",
            ),
            "management": (
                "公司解释",
                "这是发行人的解释。请对照报表附注和独立资料复核。",
            ),
            "adjustment": ("扣非对照", "核对非经常性损益明细、所得税和少数股东影响。"),
        }[category]
        add(
            insight["year"] + " 年" + insight["label"] + " · " + title,
            insight["text"],
            action,
            insight["refs"],
        )
    if not rows:
        add(
            "缺少可比的年度盈利预测",
            "仅将明确标出财年、归母口径、单位和预测性质的数字纳入比较。",
            "补一份有日期和机构的研报，并在公司披露后录入同年实际值。",
            [],
        )
    return items
