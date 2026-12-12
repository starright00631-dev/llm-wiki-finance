"""Web worker. JSON over stdin keeps private inputs out of process arguments."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import sys
import tempfile
import uuid
from dataclasses import asdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from audit_mechanical import parse_frontmatter, strip_frontmatter
from audit_mechanical.four_pass import run_four_pass_audit
from audit_mechanical.log_chain import append_log_entry, verify_chain
from audit_mechanical.pdf_text import PdfTextError, extract_pdf_text
from audit_mechanical.pipeline import run_all_gates
from compile.domain_detector import detect_domain
from compile.wiki_registry import mark_compiled, regenerate_index, generate_content_slug
from pipeline.compliance_gate import ComplianceGate
from research.evidence import FIELDS, read_document, sentences
from research import annual
from research.analysis import ask, research
from research.brief import brief
from research.questions import investigate


class Invalid(ValueError):
    pass


def clean(value, limit=200):
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise Invalid("字段类型或长度不正确")
    return " ".join(value.split()).replace('"', "”")


def iso(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise Invalid("日期应为有效的 YYYY-MM-DD")


def guard(text, source):
    ok, safe = ComplianceGate().safe_for_raw(text, source)
    if not ok:
        raise Invalid("材料包含受限内容，请先脱敏")
    return safe


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp-" + uuid.uuid4().hex)
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def load(topic):
    docs, warnings = [], []
    if not verify_chain(topic / "log.md"):
        return [], ["日志哈希链异常，已暂停计算"]
    reg = topic / ".compiled.json"
    hashes = {}
    if reg.exists():
        entries = json.loads(reg.read_text(encoding="utf8"))["compiled_sources"]
        hashes = {v["raw_path"]: k for k, v in entries.items()}
    for path in sorted((topic / "raw").glob("*/*.md")):
        if path.name.startswith("_") or path.parent.name not in (
            "papers",
            "notes",
            "articles",
            "filings",
        ):
            continue
        expected = hashes.get(path.relative_to(topic).as_posix())
        if expected and not hashlib.sha256(path.read_bytes()).hexdigest().startswith(
            expected
        ):
            warnings.append(path.name + " 内容已改变，排除")
            continue
        if not expected:
            warnings.append(path.name + " 未编译，未纳入计算")
            continue
        doc = read_document(path, topic)
        pdf_hash = parse_frontmatter(path.read_text(encoding="utf8")).get("pdf_sha256")
        if pdf_hash and (
            not doc["pdf"]
            or hashlib.sha256(path.with_suffix(".pdf").read_bytes()).hexdigest()
            != pdf_hash
        ):
            warnings.append(path.name + " 原始 PDF 完整性检查失败，排除")
            continue
        if not doc["date"]:
            warnings.append(doc["title"] + " 缺少发布日期，不进入时点计算")
        docs.append(doc)
    return docs, warnings


def pdf_text(binary):
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "upload.pdf"
        source.write_bytes(binary)
        try:
            return extract_pdf_text(str(source))
        except PdfTextError:
            raise Invalid("PDF 读取失败，请检查 Poppler、加密状态或先做 OCR")


def annual_preview(data):
    binary = base64.b64decode(data["pdf"], validate=True)
    stamp = iso(data.get("report_date"))
    try:
        text = annual.extract(pdf_text(binary), data["topic_slug"][-6:], stamp)
    except ValueError as error:
        raise Invalid(str(error)) from error
    if guard(text, "pdf") != text:
        raise Invalid("摘录包含敏感字段，请脱敏后手工录入")
    return dict(
        text=text,
        metrics=annual.preview(text),
        annual_digest=hashlib.sha256(binary).hexdigest(),
    )


def prepare(topic, payload):
    binary = (
        base64.b64decode(payload["pdf"], validate=True) if payload.get("pdf") else None
    )
    text = pdf_text(binary) if binary else payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise Invalid("未提取到正文，扫描件请先做 OCR")
    if len(text) > 3_000_000:
        raise Invalid("文本过长，请分拆材料")
    text = text.replace("\r\n", "\n").strip("\r\n")
    safe = guard(text, "pdf" if binary else "text")
    if safe != text:
        binary = None  # never archive an unredacted binary alongside masked text
    domain = detect_domain(safe)
    if domain["domain"] == "non-financial" and domain["confidence"] in (
        "medium",
        "high",
    ):
        raise Invalid("内容与金融研究不符，请检查材料")
    kind = payload.get("kind") or (
        "broker" if payload.get("broker") or binary else "note"
    )
    if kind not in ("broker", "note", "filing"):
        raise Invalid("未知来源类型")
    stamp = iso(payload["report_date"]) if payload.get("report_date") else ""
    broker = clean(payload.get("broker", ""), 60)
    if kind == "broker" and payload.get("kind") and not broker:
        raise Invalid("券商研报需要机构名称")
    if payload.get("kind") and not stamp:
        raise Invalid("请填写发布日期")
    meta = dict(
        kind=kind,
        report_date=stamp,
        broker=broker,
        company=clean(payload.get("company", ""), 80),
        title=clean(payload.get("title") or safe[:65]),
        source=clean(
            payload.get("source") or ("UPLOAD" if payload.get("pdf") else "TEXT_INPUT"),
            2000,
        ),
        origin={
            "broker": "research_report",
            "filing": "company_disclosure",
            "note": "text_input",
        }[kind],
    )
    if payload.get("annual_digest"):
        if safe != text or kind != "filing":
            raise Invalid("年报摘录有变化，请重新预览")
        meta["annual_digest"] = payload["annual_digest"]
    if binary:
        meta["pdf_sha256"] = hashlib.sha256(binary).hexdigest()
    header = "\n".join(f'{k}: "{v}"' for k, v in meta.items() if v)
    if guard(header, "metadata") != header:
        raise Invalid("来源信息含敏感字段，请先脱敏")
    folder = {
        "broker": "papers",
        "filing": "filings",
        "note": "articles" if payload.get("source") else "notes",
    }[kind]
    digest = hashlib.sha256(
        (kind + "\0" + broker + "\0" + stamp + "\0" + safe).encode()
    ).hexdigest()
    raw = topic / "raw" / folder / ((stamp or "undated") + "_" + digest[:24] + ".md")
    data = ("---\n" + header + "\n---\n\n" + safe).encode()
    if raw.exists():
        if raw.read_bytes() != data:
            raise Invalid("同一材料已存在，来源信息不同，请核实原记录")
        return raw, True
    if binary:
        atomic(raw.with_suffix(".pdf"), binary)
    atomic(raw, data)
    return raw, False


def compile_source(topic, raw, question, duplicate=False):
    doc = read_document(raw, topic)
    fm = parse_frontmatter(raw.read_text(encoding="utf8"))
    log = topic / "log.md"
    wiki = topic / "wiki/concepts" / (generate_content_slug(topic.name, raw) + ".md")
    if not verify_chain(log):
        raise Invalid("日志链校验失败")
    if doc["pdf"] and fm.get("pdf_sha256"):
        if (
            hashlib.sha256(raw.with_suffix(".pdf").read_bytes()).hexdigest()
            != fm["pdf_sha256"]
        ):
            raise Invalid("原 PDF 指纹已变化")
    result = ask([doc], question, "9999-12-31")
    quotes = list(
        dict.fromkeys(
            [(f["page"], f["quote"]) for f in doc["facts"]]
            + [(c["page_number"], c["cited_string"]) for c in result["citations"]]
        )
    )
    if not quotes:
        quotes = list(sentences(doc["body"]))[:3]
    quotes = quotes[:40]
    header = [
        "---",
        'title: "' + clean(doc["title"][:200]) + '"',
        "sources: [" + doc["path"] + "]",
        "origin: " + str(fm.get("origin") or "unverified"),
        "confidence: unreviewed",
        "updated: " + date.today().isoformat(),
        "summary: " + clean(quotes[0][1][:90]),
        "verbatim_quotes:",
    ]
    for page, quote in quotes:
        header.append(f"  - page:{page} {quote}" if doc["pdf"] else "  - " + quote)
    body = ["---", "", "## 证据摘录", ""] + [
        (f"> page {p} · " if doc["pdf"] else "> ") + q + "\n" for p, q in quotes
    ]
    atomic(wiki, "\n".join(header + body + ["## Sources", "- " + doc["path"]]).encode())
    append_log_entry(log, "ingest", raw.name, file_path=raw)
    audit = run_all_gates(str(wiki), str(raw), log_path=str(log))
    four = run_four_pass_audit(str(wiki), str(raw), str(log))
    report = dict(asdict(audit), four_pass=asdict(four))
    for step in report["four_pass"]["passes"]:
        step["metadata"].pop("log_path", None)
    if audit.failed == 0 and four.verdict.value != "contradicted":
        mark_compiled(topic, raw, wiki, question, "local")
        append_log_entry(log, "compile_done", wiki.name)
        regenerate_index(topic)
    else:
        result = dict(
            result, markdown="审计异常，待人工复核。", query_answer="", citations=[]
        )
    append_log_entry(log, "audit", f"{raw.name} · {audit.failed} 项异常")
    return dict(
        result,
        audit_report=report,
        raw_path=doc["path"],
        wiki_path=wiki.relative_to(topic).as_posix(),
        document_id=doc["id"],
        duplicate=duplicate,
        pdf_name=doc["title"],
        question=question,
        processing_steps=[
            dict(
                step="ingest", label="合规与来源检查", status="done", detail=doc["path"]
            ),
            dict(
                step="audit",
                label="审计",
                status="warn" if audit.failed else "done",
                detail=f"{audit.passed}/{audit.total_gates}",
            ),
        ],
    )


def add_rule(topic, rules, data):
    rule = {
        k: clean(data.get(k, ""), 320)
        for k in ("claim", "key", "year", "op", "next", "counter")
    }
    if not rule["claim"] or not rule["next"] or not rule["counter"]:
        raise Invalid("请补齐论点、反方解释和下一项核查")
    if (
        rule["key"] not in FIELDS
        or rule["key"] in ("target", "pe")
        or rule["op"] not in ("<", ">")
    ):
        raise Invalid("请选择可用年报检验的指标")
    if not re.fullmatch("20[0-9]{2}", rule["year"]):
        raise Invalid("请输入四位财年")
    limit = data.get("limit")
    if type(limit) not in (int, float) or not math.isfinite(limit):
        raise Invalid("阈值必须是有限数值")
    rule.update(
        id=uuid.uuid4().hex,
        limit=limit,
        due=iso(data.get("due")),
        created=date.today().isoformat(),
    )
    content = json.dumps([*rules, rule], ensure_ascii=False)
    if guard(content, "thesis") != content:
        raise Invalid("请先脱敏")
    atomic(topic / "theses.json", content.encode())
    append_log_entry(topic / "log.md", "thesis", rule["id"])
    return rule


def worker(data):
    slug = data.get("topic_slug")
    if not isinstance(slug, str) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", slug
    ):
        raise Invalid("主题标识无效")
    topic = ROOT / "topics" / slug
    op = data.get("op")
    if op == "annual_preview":
        return annual_preview(data)
    if op in ("ingest", "rebuild", "rule") and not verify_chain(topic / "log.md"):
        raise Invalid("日志链校验失败，已暂停写入")
    if op in ("ingest", "query", "rebuild"):
        question = guard(clean(data.get("question", ""), 500), "question")
        if op == "ingest":
            raw, duplicate = prepare(topic, data)
            return compile_source(topic, raw, question, duplicate)
        if op == "rebuild":
            raw = topic / "raw/papers" / Path(data["name"]).name
            text = raw.read_text(encoding="utf8")
            if guard(text, "rebuild") != text:
                raise Invalid("请先脱敏")
            return compile_source(topic, raw, question)
    path = topic / "theses.json"
    rules = json.loads(path.read_text(encoding="utf8")) if path.exists() else []
    if op == "rule":
        return add_rule(topic, rules, dict(data, op=data.get("operator")))
    docs, warnings = load(topic)
    asof = iso(data.get("asof") or date.today().isoformat())
    if op == "query":
        if not data.get("asof") and not any(d["date"] for d in docs):
            return ask(docs, question, asof)
        return investigate(docs, question, asof, data.get("rerank") is True)
    if op == "source":
        for d in docs:
            if d["id"] == data.get("id") and d["date"] <= asof:
                return dict(body=d["body"], title=d["title"], source=d["source"])
        raise Invalid("找不到该来源")
    report = research(docs, asof, rules)
    return dict(report, agenda=brief(report), warnings=warnings, topic_slug=slug)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 4:
            p, question, slug = sys.argv[1:]
            file = Path(p)
            content = (
                {"pdf": base64.b64encode(file.read_bytes()).decode()}
                if file.suffix.lower() == ".pdf"
                else {"text": strip_frontmatter(file.read_text(encoding="utf8"))}
            )
            payload = dict(
                content,
                op="ingest",
                topic_slug=slug,
                title=file.name,
                question=question,
            )
        else:
            payload = json.load(sys.stdin)
        print(json.dumps(worker(payload), ensure_ascii=False, allow_nan=False))
    except Invalid as error:
        print(json.dumps({"error": str(error), "status": 422}, ensure_ascii=False))
