"""Route analytical questions to point-in-time calculations, independently of LLM prose."""

import re
from statistics import median
from .analysis import ask, research
from .evidence import FIELDS


def investigate(docs, question, asof, rerank=False):
    years = set(re.findall(r"20\d\d", question))
    current = [d for d in docs if d["date"] and d["date"] <= asof]
    result = ask(current, question, asof, rerank)
    gap = re.search("预期差|兑现|超预期|低于预期|不及预期|偏差|落空|预测误差", question)
    revision = re.search("上调|下调|调低|调高|调整|修订|修正", question)
    explain = re.search("拆解|分解|归因|为什么|为何", question)
    if not any((gap, revision, explain)):
        return result
    report = research(current, asof)
    keys = {k for k, (_, _, pat) in FIELDS.items() if re.search(pat, question, re.I)}
    if not keys:
        keys = {"profit"}
    scope = {
        d["broker"]
        for d in current
        if d["kind"] == "broker" and d["broker"] in question
    }
    calculations = []
    for row in report["rows"]:
        if row["key"] not in keys or (years and row["year"] not in years):
            continue
        label = f"{row['year']} 年{row['label']}" if row["year"] else row["label"]
        entries = [e for e in row["entries"] if not scope or e["broker"] in scope]
        if revision:
            revised = [e for e in entries if e["previous"]]
            for e in sorted(
                revised, key=lambda e: abs(e["revision"] or 0), reverse=True
            ):
                prev = e["previous"]
                delta = (
                    f"，变动 {e['revision']:+.2f}%" if e["revision"] is not None else ""
                )
                calculations.append(
                    dict(
                        text=f"{label} · {e['broker']} 从 {prev['value']:,.2f} 调至 {e['value']:,.2f} {row['unit']}{delta}。",
                        refs=[prev, e],
                    )
                )
        if gap and row["actual"] and entries:
            final = row["actual"]["value"]
            base = median(e["value"] for e in entries)
            pct = f"，偏差 {(final / base - 1) * 100:+.2f}%" if base > 0 else ""
            calculations.append(
                dict(
                    text=f"{label} · 披露前 {len(entries)} 家样本中位数 {base:,.2f}，"
                    f"实际 {final:,.2f} {row['unit']}{pct}。",
                    refs=[row["actual"], *entries],
                )
            )
    if explain and "profit" in keys:
        for b in report["bridges"]:
            if not years or b["year"] in years:
                calculations.append(
                    dict(
                        text=f"{b['year']} 年归母净利润同比变动 {b['delta']:+.2f} 亿元。"
                        f"收入贡献 {b['scale']:+.2f} 亿元，归母净利率贡献 {b['margin']:+.2f} 亿元。"
                        "此分解无法单独证明经营原因。",
                        refs=b["sources"],
                    )
                )
    if not calculations:
        calculations.append(dict(text="缺少同口径的可比记录，无法完成计算。", refs=[]))
    result["calculations"] = calculations
    answer = "\n\n".join(c["text"] for c in calculations)
    result["query_answer"] = answer
    result["markdown"] = "## 按资料计算\n\n" + answer + "\n\n" + result["markdown"]
    return result
