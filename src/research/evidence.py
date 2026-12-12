"""Evidence from report bodies. Never infer units, annualise a quarter or read the title as data."""

import hashlib
import re
from datetime import date
from pathlib import Path

from audit_mechanical import parse_frontmatter, strip_frontmatter
from consensus.engine import _extract_broker, _normalize_rating, _RATING_CONTEXT_PATTERN

# Canonical units are CNY 100m, CNY/share, percentage points and multiples.
FIELDS = {
    "revenue": ("营业收入", "亿元", r"营业收入|营收"),
    "profit": (
        "归母净利润",
        "亿元",
        r"归属母公司净利润|归属于上市公司股东的净利润|归母净利(?:润)?",
    ),
    "adjusted": (
        "扣非归母净利润",
        "亿元",
        r"扣非归母净利润|归属于上市公司股东的扣除非经常性损益的净利润",
    ),
    "cash": (
        "经营现金流净额",
        "亿元",
        r"经营活动产生的现金流量净额|经营现金流净额|经营现金流量净额",
    ),
    "eps": ("每股收益", "元", r"(?:基本)?每股收益|\bEPS\b|EPS"),
    "margin": ("毛利率", "%", r"毛利率"),
    "roe": ("加权平均 ROE", "%", r"加权平均净资产收益率|加权平均ROE"),
    "pe": ("市盈率", "倍", r"市盈率|P/E|PE"),
    "target": ("目标价", "元", r"目标价(?:格|位)?|target price"),
}
NUM = r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
YEAR = r"(?:FY)?(20\d{2})\s*(?:年(?:度)?|[EA])?"
AMOUNTS = {"亿元": 1, "百万元": 0.01, "万元": 0.0001, "元": 1e-8}
NON_ANNUAL = re.compile(
    r"季度|半年|上半|下半|[一二三四]季|Q[1-4]|[1-4]Q|H[12]|[12]H|前[三九]|月度|\d月|\d\s*[-至]\s*\d+月",
    re.I,
)
SIGNALS = {
    "risk": r"风险|不及预期|不确定|下行|承压|恶化|放缓|下滑",
    "driver": r"假设|驱动|受益|主要系|由于|逻辑|渠道|单价|产能|销量|市占率|需求|成本",
    "catalyst": r"催化|投产|发布|落地|招标|上市时间|开工|交付",
    "test": r"证伪|若|一旦|低于|高于|触发",
}


def sentences(body):
    for page, text in enumerate(body.split("\f"), 1):
        for line in text.splitlines():
            for piece in re.split(r"(?<=[。！？；;])", line):
                for pos in range(0, len(piece), 480):
                    quote = piece[pos : pos + 480].strip()
                    if quote:
                        yield page, quote


def normal(value, unit, key):
    if len(value) > 32:
        return None
    target = FIELDS[key][1]
    if target == "亿元" and unit in AMOUNTS:
        return round(float(value.replace(",", "")) * AMOUNTS[unit], 8)
    if (
        unit == target
        or (unit.lower() == "x" and target == "倍")
        or (unit == "％" and target == "%")
    ):
        return float(value.replace(",", ""))
    return None


def table_facts(body, kind):
    """Read single-block FY tables only when columns and explicit units line up."""
    for page, block in enumerate(body.split("\f"), 1):
        columns = []
        for line in block.splitlines():
            quote = line.strip()
            if not quote:
                columns = []
            cells = (
                [c.strip() for c in quote.strip("|").split("|")]
                if "|" in quote
                else quote.split()
            )
            if len(cells) < 2 or len(quote) > 480:
                continue
            header = [
                c.upper() for c in cells if re.fullmatch(r"20\d\d(?:[AEae]|年)?", c)
            ]
            if len(header) >= 2:
                columns = (
                    header
                    if [v.upper() for v in cells[-len(header) :]] == header
                    and len(set(header)) == len(header)
                    else []
                )
                heading = quote
                continue
            if not columns or len(cells) <= len(columns):
                continue
            label = "".join(cells[: -len(columns)])
            for key, (_, _, pattern) in FIELDS.items():
                match = re.fullmatch(
                    rf"(?:{pattern})"
                    r"[(（](?:人民币)?(亿元|百万元|万元|元|倍|[xX%％])(?:[/／]股)?[）)]",
                    label,
                    re.I,
                )
                if not match or key == "target":
                    continue
                for col, value in zip(columns, cells[-len(columns) :]):
                    if not re.fullmatch(NUM, value) or kind == "note":
                        continue
                    if (kind == "broker") != col.endswith("E"):
                        continue
                    n = normal(value, match[1], key)
                    if n is not None:
                        yield dict(
                            page=page,
                            quote=quote,
                            heading=heading,
                            key=key,
                            year=col[:4],
                            value=n,
                            low=n,
                            high=n,
                        )


def facts(body, kind):
    """Yield only explicit values. A bare number or a growth rate is never an amount."""
    yield from table_facts(body, kind)
    for page, quote in sentences(body):
        ref = {"quote": quote, "page": page}
        for name, pattern in SIGNALS.items():
            if re.search(pattern, quote):
                yield dict(ref, key=name)
        rating = _RATING_CONTEXT_PATTERN.search(quote.replace("“", '"'))
        if rating:
            yield dict(ref, key="rating", value=_normalize_rating(rating[1]))
        for key, (_, _, pattern) in FIELDS.items():
            if not re.search(pattern, quote, re.I):
                continue
            if key != "target" and NON_ANNUAL.search(quote):
                continue
            for match in re.finditer(
                rf"(?:{pattern})\s*(?:预测|预计|为|约为|上调至|下调至|至|约|分别为|[:：]){{0,2}}\s*"
                rf"(?:人民币)?\s*({NUM})(?:\s*[-~至–]\s*({NUM}))?\s*(亿元|百万元|万元|元|倍|[xX%％])",
                quote,
                re.I,
            ):
                before = quote[: match.start()]
                if re.search(
                    r"(?:原|前次|此前|原先|上次|扣非|若|假如|假设|如果)\s*$", before
                ):
                    continue
                if re.search(
                    r"美元|港元|港币|USD|HKD|若|假如|如果|假设|情景|上限|下限",
                    quote,
                    re.I,
                ):
                    continue
                if "扣非" in quote and key != "adjusted":
                    continue
                years = re.findall(YEAR, before, re.I)
                if key != "target" and (
                    not years or re.search(r"20\d\d\s*[-~至/、]\s*\d{2}", before)
                ):
                    continue
                if kind == "filing" and re.search(
                    r"预计|预测|目标|展望|指引|预算|20\d\dE|业绩预告", quote, re.I
                ):
                    continue
                if (
                    kind == "broker"
                    and key != "target"
                    and not re.search(r"预测|预计|预期|20\d\dE|有望|估计", quote, re.I)
                ):
                    continue
                lo = normal(match[1], match[3], key)
                hi = normal(match[2] or match[1], match[3], key)
                if (
                    lo is None
                    or hi is None
                    or (match[2] and key != "target")
                    or hi < lo
                ):
                    continue
                if key == "target" and (
                    lo <= 0 or re.search(r"上调至|下调至", quote[match.end() :])
                ):
                    continue
                yield dict(
                    ref,
                    key=key,
                    year=years[-1] if key != "target" else "",
                    value=(lo + hi) / 2,
                    low=lo,
                    high=hi,
                )


def read_document(path: Path, topic: Path):
    from .annual import read_annual

    data = path.read_bytes()
    text = data.decode("utf-8")
    body = strip_frontmatter(text).strip("\r\n")
    fm = parse_frontmatter(text)
    kind = fm.get("kind") or ("broker" if path.parent.name == "papers" else "note")
    stamp = fm.get("report_date", "")
    if not stamp and not fm.get("kind") and re.match(r"^\d{4}-\d\d-\d\d_", path.name):
        stamp = path.name[:10]
    try:
        date.fromisoformat(stamp)
    except (ValueError, TypeError):
        stamp = ""
    broker = fm.get("broker") or _extract_broker(text)
    return dict(
        id=hashlib.sha256(data).hexdigest(),
        title=fm.get("title") or path.stem,
        path=path.relative_to(topic).as_posix(),
        date=stamp,
        kind=kind,
        broker=broker,
        source=fm.get("source", ""),
        company=fm.get("company", ""),
        pdf=path.with_suffix(".pdf").is_file(),
        annual_digest=fm.get("annual_digest", ""),
        facts=read_annual(body) if fm.get("annual_digest") else list(facts(body, kind)),
        body=body,
    )


def select(doc, key, year=""):
    hits = [f for f in doc["facts"] if f["key"] == key and f.get("year", "") == year]
    if (
        not hits
        or len({(f.get("value"), f.get("low"), f.get("high")) for f in hits}) != 1
    ):
        return None
    return dict(hits[0], id=doc["id"], broker=doc["broker"], date=doc["date"])
