"""Prepare a reviewable panel from locally held mainland issuer PDFs. Never writes the live dataset."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from audit_mechanical.pdf_text import extract_pdf_text

# Use consolidated statement anchors, avoiding narrative extracts and parent-only reports.
TABLES = {
    "流动资产[:：]?$": {
        "cash": "货币资金",
        "ar": "应收账款",
        "inv": "存货",
        "adv": "合同负债",
        "assets": "资产总计",
        "liab": "负债合计",
        "equity": "归属于母公司(?:所有者|股东)权益",
        "allEquity": "(?:所有者|股东)权益(?:（或股东权|合计)",
    },
    "其中：营业收入": {
        "rev": "其中：营业收入",
        "cost": "(?:其中|减)：营业成本",
        "sell": "销售费用",
        "admin": "管理费用",
        "rd": "研发费用",
        "net": "[四五]、净利润",
        "profit": r"(?:1[.、])?归属于母公司(?:股东|所有者)的(?:净利|$)",
        "eps": "(?:[（(]一[）)])?基本每股收益",
        "fin": r"财务(?:费用|收入|[（(])",
        "fv": "公允价值变动",
        "invest": "投资(?:收益|损失|[(（])",
        "tax": "(?:减[：:])?所得税[(（]?费用",
        "credit": "信用减值",
        "impair": "资产减值",
        "other": "(?:加[：:])?其他收益",
        "surcharge": "税金及附加",
        "preTax": "[三四]、利润总额",
    },
    "销售商品、提供劳务收到": {
        "paid": "销售商品、提供劳务收到",
        "cfo": r"经营活动产生(?:/\(使用\))?的现金流",
        "capex": "购建固定资产、无形资产",
    },
}
OPTIONAL = {
    "fin",
    "invest",
    "fv",
    "tax",
    "credit",
    "impair",
    "other",
    "surcharge",
    "preTax",
}
AMOUNT = re.compile(
    r"(?:^|\s)([(（]?[−\-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?[)）]?|[−\-]?\d+\.\d+)(?=\s|$)"
)


def number(s):
    return float(
        s.replace("−", "-")
        .replace("(", "-")
        .replace("（", "-")
        .rstrip(")）")
        .replace(",", "")
    )


def parse(text, meta):
    pages = text.split("\f")
    cover = "".join("".join(pages[:10]).split())
    year, period = meta["period"][:4], meta["period"][4:]
    marker = {
        "Q1": "第一季度报告",
        "Q2": "半年度报告",
        "Q3": "第三季度报告",
        "FY": "年度报告",
    }[period]
    if (
        not re.fullmatch(r"\d{6}", meta["code"])
        or (
            meta["code"] not in cover
            and not (
                meta.get("issuer")
                and meta["issuer"].endswith("股份有限公司")
                and meta["issuer"] in cover
                and not re.search(r"(?:证券|公司|股票)代码[：:]?\d{6}", cover)
            )
        )
        or meta["name"] not in cover
        or not re.search(year + "年?" + marker, cover)
    ):
        raise ValueError("封面、公司代码、简称或期间不符")
    lines = [
        (i + 1, line.strip(), "".join(line.split()))
        for i, p in enumerate(pages)
        for line in p.splitlines()
        if line.strip()
    ]

    def find(pattern, start=0, end=None):
        return next(
            (
                i
                for i in range(start, min(end or len(lines), len(lines)))
                if re.match(pattern, lines[i][2])
            ),
            None,
        )

    result = {}
    start = 0
    # The generic form "流动资产" also appears outside a statement. Prefer a colon.
    for anchor, labels in TABLES.items():
        pos = find("流动资产[:：]$", start) if anchor.startswith("流动") else None
        if pos is None:
            pos = find(anchor, start)
        if pos is None:
            raise ValueError("没有合并报表锚点 " + anchor)
        start = pos
        if "营业收入" in anchor:
            context = "".join(x[2] for x in lines[max(0, pos - 25) : pos])
            if meta["unit"] not in {"元", "千元"} or ("千元" in context) != (
                meta["unit"] == "千元"
            ):
                raise ValueError("复核合并利润表单位")
        for k, pat in labels.items():
            begin = start
            if k == "allEquity":
                begin = find("少数股东权益", start, start + 175) or start
            idx = find(pat, begin, start + 175)
            if idx is None:
                continue
            for j in range(idx, min(idx + 3, len(lines))):
                page, line, compact = lines[j]
                if j != idx and re.match(
                    "资产处置|信用减值|资产减值|其中|汇兑收益|投资收益|公允价值|其他收益|加[:：]|减[:：]",
                    compact,
                ):
                    break
                vals = AMOUNT.findall(line)
                if len(vals) < 2:
                    continue
                x, y = map(number, vals[:2])
                if k in {"sell", "rd", "cost", "admin", "capex"}:
                    x, y = abs(x), abs(y)
                if meta.get("expense_sign") == "signed" and k in {
                    "tax",
                    "surcharge",
                    "fin",
                }:
                    x, y = -x, -y
                result[k] = [page, x, y]
                break
    missing = (
        {key for group in TABLES.values() for key in group} - result.keys() - OPTIONAL
    )
    if missing:
        raise ValueError("缺少项目 " + ", ".join(sorted(missing)))
    for i in (1, 2):
        if abs(result["assets"][i] - result["liab"][i] - result["allEquity"][i]) > 1:
            raise ValueError("合并资产负债表未核平")
        if (
            "preTax" in result
            and "tax" in result
            and abs(result["preTax"][i] - result["tax"][i] - result["net"][i]) > 1
        ):
            raise ValueError("税前利润与净利润不符，请确认费用正负号")
    # Use the headline table to independently locate adjusted profit and Q3.
    for i, (page, line, _) in enumerate(lines):
        if page > 20:
            break
        vals = [number(v) for v in AMOUNT.findall(line)]
        if result["profit"][1] not in vals:
            continue
        for j in range(i + 1, min(len(lines), i + 7)):
            p, raw, _ = lines[j]
            values = [v for v in AMOUNT.findall(raw) if "," in v]
            if len(values) < 2:
                continue
            if "扣除非" not in "".join(x[2] for x in lines[i : j + 2]):
                break
            if period == "Q3":
                result["qadj"] = [p, number(values[0]), None]
                result["adj"] = [p, number(values[1]), None]
                tail = (
                    raw.split(values[0], 1)[1]
                    .strip()
                    .replace("%", "")
                    .replace(",", "")
                    .split()
                )
                if len(tail) == 3 and float(tail[1]) == result["adj"][1]:
                    meta["adjustedRates"] = [float(tail[0]), float(tail[2])]
            else:
                result["adj"] = [p, number(values[0]), number(values[1])]
            return result
    raise ValueError("未匹配摘要的归母、扣非归母行")


def prepare(row, folder):
    path = folder / row["file"]
    meta = {
        k: row[k]
        for k in [
            "code",
            "name",
            "sector",
            "filed",
            "period",
            "unit",
            "url",
            "expense_sign",
        ]
    }
    meta["issuer"] = row.get("issuer", "")
    meta["sha"] = hashlib.sha256(path.read_bytes()).hexdigest()
    meta["facts"] = parse(extract_pdf_text(str(path)), meta)
    meta.pop("expense_sign")
    meta.pop("issuer")
    return meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.manifest.open(encoding="utf-8-sig", newline="") as src:
        rows = []
        for row in csv.DictReader(src):
            try:
                rows.append(prepare(row, args.manifest.parent))
            except (ValueError, KeyError, OSError) as error:
                raise SystemExit(f"{row.get('file')} · {error}") from error
    if not rows:
        raise SystemExit("没有待处理的报告")
    with args.output.open("x", encoding="utf-8") as dst:
        json.dump(rows, dst, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"已生成 {len(rows)} 份候选数据。请人工复核原件、页码、列序和单位后再导入。")


if __name__ == "__main__":
    main()
