"""Conservative extraction of the SSE three-year and four-quarter summary tables."""

import re
from decimal import Decimal
from .evidence import AMOUNTS, FIELDS, NUM, normal

LABEL = {
    "营业收入": "revenue",
    "归属于上市公司股东的净利润": "profit",
    "归属于上市公司股东的扣除非经常性损益的净利润": "adjusted",
    "归属于上市公司股东的扣除非经常性损益后的净利润": "adjusted",
    "经营活动产生的现金流量净额": "cash",
    "基本每股收益（元／股）": "eps",
    "基本每股收益（元/股）": "eps",
}
Q_HEADER = "第一季度第二季度第三季度第四季度"


def compact(s):
    return "".join(s.split())


def amount(s):
    return Decimal(s.replace(",", ""))


def unit_of(lines):
    units = re.findall(
        r"单位[：:](亿元|百万元|万元|元)币种[：:]人民币", compact("".join(lines))
    )
    if len(units) != 1:
        raise ValueError("无法确认表格的人民币单位")
    return units[0]


def rows(lines, quarterly):
    """Rejoin labels split above/below the number line. Never shift missing columns."""
    for i, line in enumerate(lines):
        match = re.fullmatch(r"([^\d]*?)\s*(" + NUM + r")\s+(.+)", line.strip())
        if not match:
            continue
        cells = [match[2], *match[3].split()]
        if len(cells) != 4 or not all(
            re.fullmatch(NUM, v) and len(v) <= 28 for v in cells
        ):
            continue
        possible = set()
        for left in range(max(0, i - 2), i + 1):
            for right in range(i + 1, min(len(lines), i + 3) + 1):
                label = compact(
                    "".join(lines[left:i]) + match[1] + "".join(lines[i + 1 : right])
                )
                if label in LABEL:
                    possible.add(label)
        if len(possible) != 1:
            continue
        label = possible.pop()
        if not quarterly:
            now, prev, rate, _ = map(amount, cells)
            if prev > 0 and abs(100 * (now - prev) / prev - rate) > Decimal("0.02"):
                raise ValueError(f"{label}计算同比与年报不符，请人工核对")
        yield label, cells


def extract(text, ticker, stamp):
    pages = text.split("\f")[:20]
    cover = compact(pages[0])
    years = set(re.findall(r"(20\d\d)年年度报告", cover))
    codes = set(re.findall(r"(?:公司|证券|股票)代码[：:](\d{6})(?!\d)", cover))
    if len(years) != 1 or codes != {ticker} or "报告摘要" in cover:
        raise ValueError("请核对股票代码并上传有代码和年份的中文年报全文")
    year = years.pop()
    if stamp <= year + "-12-31":
        raise ValueError("发布日期应晚于财年末，请填写公告实际发布日期")
    sequence = "".join(f"{int(year) - i}年" for i in range(3))
    annual, quarters, reasons = {}, {}, {}
    for page, raw in enumerate(pages, 1):
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        flat = list(map(compact, lines))
        for i, line in enumerate(flat):
            main = line == "主要会计数据" + sequence
            financial = line == "主要财务指标" + sequence
            quarterly = line == Q_HEADER and any(
                year + "年分季度主要财务数据" in h for h in flat[max(0, i - 4) : i]
            )
            if not (main or financial or quarterly):
                continue
            unit = "元" if financial else unit_of(lines[max(0, i - 5) : i])
            stop = next(
                (
                    j
                    for j in range(i + 1, len(lines))
                    if re.search(
                        r"年末|本期末|^季度数据与|主要财务指标|^报告期末公司|^[一二三四五六七八九十]+、",
                        flat[j],
                    )
                ),
                len(lines),
            )
            if any("调整前" in x or "调整后" in x for x in flat[i:stop]):
                raise ValueError("存在追溯调整列，请逐项核对可比口径")
            for label, values in rows(lines[i + 1 : stop], quarterly):
                key = LABEL[label]
                if (key == "eps") != financial:
                    continue
                dest = quarters if quarterly else annual
                if key in dest:
                    raise ValueError(f"{label}出现重复行，请核实原表")
                dest[key] = (page, unit, label, values)
        for m in re.finditer(
            r"(?:^|\n)\s*((?:营业收入|经营活动产生的现金流量净额)变动原因说明[：:][^。；]{1,220}。)",
            raw,
        ):
            quote = compact(m[1])
            reasons.setdefault(
                "cash" if quote.startswith("经营") else "revenue", (page, quote)
            )
    if not {"profit", "revenue"} <= annual.keys():
        raise ValueError("未找到完整的归母净利润与营业收入三年表，请改用文本核录")
    # Keep compact, independently readable evidence. Preserve physical PDF page offsets.
    saved = [[] for _ in pages]
    saved[0].append(
        f"{ticker} {year}年年度报告 · 主要财务数据摘录（人民币，已合并断行）"
    )
    for key, (page, unit, label, values) in annual.items():
        saved[page - 1].append(
            f"{year}年 本期/上年/同比%/前年 {unit} {label} " + " ".join(values)
        )
        if key not in quarters:
            continue
        qp, qu, ql, qv = quarters[key]
        total = sum(map(amount, qv)) * Decimal(str(AMOUNTS[qu]))
        value = amount(values[0]) * Decimal(str(AMOUNTS[unit]))
        if abs(total - value) > Decimal("0.0000000002"):
            raise ValueError(f"{label}四季之和与全年不符，未导入，请核对调整口径")
        saved[qp - 1].append(f"{year}年 Q1/Q2/Q3/Q4 {qu} {ql} " + " ".join(qv))
    for key, (page, quote) in reasons.items():
        if key in annual:
            saved[page - 1].append(f"{year}年 公司说明 {key} {quote}")
    return "\f".join("\n".join(page) for page in saved).rstrip("\f")


def read_annual(body):
    facts = {}
    for page, block in enumerate(body.split("\f"), 1):
        for quote in block.splitlines():
            cells = quote.split()
            if len(cells) < 4:
                continue
            year, role, unit, label, *values = cells
            ref = dict(page=page, quote=quote, year=year[:4])
            if role == "公司说明":
                facts.setdefault(unit, {})["explanation"] = ref
            elif role in ("本期/上年/同比%/前年", "Q1/Q2/Q3/Q4"):
                key = LABEL[label]
                fact = facts.setdefault(key, {})
                if role.startswith("Q"):
                    fact["quarters"] = dict(
                        ref, values=[normal(v, unit, key) for v in values]
                    )
                else:
                    n = normal(values[0], unit, key)
                    fact.update(ref, key=key, value=n, low=n, high=n)
    return list(facts.values())


def preview(body):
    return [
        dict(f, label=FIELDS[f["key"]][0], unit=FIELDS[f["key"]][1])
        for f in read_annual(body)
    ]
