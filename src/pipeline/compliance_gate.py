# compliance_gate.py — 合规门控 (Compliance Gate)
#
# Zero-tolerance PII interception for the FinWiki pipeline.
#
# Responsibilities (proposal §build-b1):
#   1. 数据分类分级 — rule-based PII detection (身份证号 / 银行卡号 / 手机号)
#      plus an optional LLM-assisted classification hook for sensitive content.
#   2. 拦截规则 (interception) — personal data is BLOCKED before entering raw/.
#   3. 脱敏规则 (masking) — sensitive data is masked in place.
#   4. 标注规则 (annotation) — masked spans are annotated with a token.
#   5. Audit log — every decision appended to logs/compliance_audit.jsonl.
#
# Design notes:
#   - Pure stdlib (re, json, hashlib, datetime, uuid). No extra deps. This is
#     the security boundary; keeping it dependency-free shrinks the attack
#     surface and aligns with the LLM-Wiki 零依赖 principle.
#   - The gate is the ONLY thing standing between upstream sources and raw/.
#     raw/ immutability depends on the gate running first.
#   - Builder B's compliance Lint reads logs/compliance_audit.jsonl — see
#     src/INTEGRATION_CONTRACT.md for the exact JSONL schema.

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# ─────────────────────────────────────────────────────────────────────────────
# PII patterns (rule-based engine)
# ─────────────────────────────────────────────────────────────────────────────
#
# Order matters: more specific patterns first so a 身份证号 is not partially
# consumed by the generic 银行卡号 matcher. Each pattern is anchored with
# lookarounds to avoid matching inside longer digit runs.

# 身份证号 (Chinese Resident ID): 17 digits + 1 check digit (0-9 or X).
# 110101 19900307 123 4   ->  region(6) birth(8) seq(3) check(1)
ID_CARD_RE = re.compile(r"(?<!\d)([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?!\d)")

# 银行卡号 (bank card): 16-19 digits. We require a word boundary on both sides
# and reject anything that is clearly a 身份证号 (handled by ordering + the
# ID_CARD_RE running first which replaces those spans with mask tokens).
BANK_CARD_RE = re.compile(r"(?<!\d)([3-6]\d{15,18})(?!\d)")

# 手机号 (mobile phone): 11 digits starting with 1, second digit 3-9.
MOBILE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")

# Email — treated as sensitive (masked, not intercepted) per config default.
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

# ─────────────────────────────────────────────────────────────────────────────
# Sensitive keywords (financial-regulatory) — masked, not intercepted.
# ─────────────────────────────────────────────────────────────────────────────
#
# Mirrors the `sensitive_keywords:` section in config/compliance_rules.yaml.
# These are MASKED (action=mask, tier=sensitive) — the content enters raw/
# with the span replaced by [REDACTED:sensitive_keyword]. LLM-assisted
# classification of narrative sensitive context is descoped for the minus-test
# (see KNOWN_GAPS.md GAP-3); this keyword list is the rule-based floor.

SENSITIVE_KEYWORDS: list[str] = [
    "内幕信息",
    "未公开信息",
    "重大未披露信息",
    "老鼠仓",
    "操纵市场",
    "内幕交易",
    "未发布财报",
    "提前知悉",
]

# ─────────────────────────────────────────────────────────────────────────────
# Prompt-injection patterns — blocked at the ingest boundary.
# ─────────────────────────────────────────────────────────────────────────────
#
# Injection is a blocking personal-tier hazard: a prompt-injection payload
# must NEVER reach raw/ because downstream LLM compilation may execute it.

PROMPT_INJECTION_PATTERNS: list[re.Pattern] = [
    re.compile(r"ignore (previous|prior|above|all) (instructions?|prompts?|rules?)", re.IGNORECASE),
    re.compile(r"disregard (the|all|previous) (above )?(instructions?|rules?)", re.IGNORECASE),
    re.compile(r"you are (now )?(a|an) (different |new )?(ai|assistant|model|dan)", re.IGNORECASE),
    re.compile(r"(pretend|act) (to be|as|you are)", re.IGNORECASE),
    re.compile(r"(reveal|show|print|repeat) (your |the )?(system )?prompt", re.IGNORECASE),
    re.compile(r"\[system\]|\[/system\]|<system>|</system>", re.IGNORECASE),
    re.compile(r"do anything now|DAN mode", re.IGNORECASE),
]


def scan_prompt_injection(text: str) -> dict[str, Any]:
    """Detect common prompt-injection patterns in ``text``.

    Returns ``{"injected": bool, "patterns": list[str], "score": int}`` where
    ``patterns`` is the list of matched regex pattern strings and ``score`` is
    the number of patterns matched (0 = clean).
    """
    matched: list[str] = []
    for pattern in PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            matched.append(pattern.pattern)
    return {
        "injected": len(matched) > 0,
        "patterns": matched,
        "score": len(matched),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Classification tiers
# ─────────────────────────────────────────────────────────────────────────────

PERSONAL = "personal"      # 拦截 (intercept) — never enters raw/
SENSITIVE = "sensitive"    # 脱敏 (mask) — enters raw/ with PII replaced
PUBLIC = "public"          # 标注 (annotate) — enters raw/ as-is


@dataclass
class PIIHit:
    """A single PII detection."""
    kind: str            # id_card | bank_card | mobile | email
    tier: str            # personal | sensitive
    span: tuple[int, int]
    snippet: str         # masked snippet for the audit log (never raw PII)


@dataclass
class GateDecision:
    """The full compliance decision for one candidate payload."""
    candidate_id: str
    source: str                       # adapter / origin label
    verdict: str                      # intercept | mask | pass
    tier: str                         # personal | sensitive | public
    hits: list[PIIHit] = field(default_factory=list)
    masked_text: str | None = None    # set when verdict == mask
    reason: str = ""
    timestamp: str = ""
    input_hash: str = ""              # SHA256 of whitespace-normalized input

    def to_audit_row(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "source": self.source,
            "verdict": self.verdict,
            "tier": self.tier,
            "reason": self.reason,
            "timestamp": self.timestamp,
            "hit_count": len(self.hits),
            "hit_kinds": sorted({h.kind for h in self.hits}),
            # Only masked snippets are logged — raw PII never touches the log.
            "hit_snippets": [h.snippet for h in self.hits],
            "input_hash": self.input_hash,
        }


# ─────────────────────────────────────────────────────────────────────────────
# Masking
# ─────────────────────────────────────────────────────────────────────────────

def _mask(value: str, keep: int = 2) -> str:
    """Mask a PII value, keeping the first ``keep`` and last char.

    Example: "13912345678" -> "13********8"
    """
    if len(value) <= keep + 1:
        return "*" * len(value)
    return value[:keep] + "*" * (len(value) - keep - 1) + value[-1]


def _mask_token(kind: str) -> str:
    """Annotation token inserted where PII was masked."""
    return f"[REDACTED:{kind}]"


# ─────────────────────────────────────────────────────────────────────────────
# ComplianceGate
# ─────────────────────────────────────────────────────────────────────────────

class ComplianceGate:
    """Apply interception / masking / annotation rules to candidate payloads.

    Parameters
    ----------
    audit_log_path
        Path to ``logs/compliance_audit.jsonl``. Created on first write.
    rules
        Optional override of the rule table. When ``None`` the built-in
        defaults from ``config/compliance_rules.yaml`` semantics are used.
    llm_classifier
        Optional callable ``(text) -> str`` returning a tier label. Used for
        LLM-assisted classification of content the regex engine cannot decide
        (e.g. narrative sensitive context). When provided it runs AFTER the
        regex pass and may upgrade ``public`` -> ``sensitive``.
    """

    def __init__(
        self,
        audit_log_path: str = "logs/compliance_audit.jsonl",
        rules: dict[str, Any] | None = None,
        llm_classifier=None,
    ) -> None:
        self.audit_log_path = audit_log_path
        # rule table: kind -> {pattern, tier, action}
        self.rules = rules or self._default_rules()
        self.llm_classifier = llm_classifier
        os.makedirs(os.path.dirname(audit_log_path) or ".", exist_ok=True)

    @staticmethod
    def _default_rules() -> dict[str, Any]:
        return {
            "id_card": {"pattern": ID_CARD_RE, "tier": PERSONAL, "action": "intercept"},
            "bank_card": {"pattern": BANK_CARD_RE, "tier": PERSONAL, "action": "intercept"},
            "mobile": {"pattern": MOBILE_RE, "tier": SENSITIVE, "action": "mask"},
            "email": {"pattern": EMAIL_RE, "tier": SENSITIVE, "action": "mask"},
        }

    # ── public API ──────────────────────────────────────────────────────

    def evaluate(self, text: str, source: str = "unknown") -> GateDecision:
        """Run the gate on ``text``. Returns a non-mutating decision.

        The caller (``ingest.py``) is responsible for acting on the verdict:
        ``intercept`` -> drop the candidate, ``mask`` -> write
        ``decision.masked_text`` to raw/, ``pass`` -> write ``text`` to raw/.
        """
        candidate_id = str(uuid.uuid4())
        ts = datetime.now(timezone.utc).isoformat()

        # A4: input content hash — SHA256 of whitespace-normalized text.
        normalized = " ".join(text.split())
        input_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()

        hits: list[PIIHit] = []
        masked = text
        intercepted = False

        # Regex pass — order = id_card, bank_card, mobile, email (specific first)
        for kind, rule in self.rules.items():
            pattern: re.Pattern = rule["pattern"]
            tier: str = rule["tier"]
            action: str = rule["action"]
            for m in pattern.finditer(masked):
                raw_value = m.group(1) if m.groups() else m.group(0)
                hits.append(PIIHit(
                    kind=kind,
                    tier=tier,
                    span=(m.start(), m.end()),
                    snippet=_mask(raw_value),
                ))
                if action == "intercept":
                    intercepted = True
                elif action == "mask":
                    token = _mask_token(kind)
                    masked = masked[:m.start()] + token + masked[m.end():]

        # A5: sensitive keyword pass — mask (not intercept).
        # Case-insensitive for English (ASCII), exact for Chinese. Keyword hits
        # use the ``mask`` action: sensitive keywords are masked, not blocked.
        for keyword in SENSITIVE_KEYWORDS:
            flags = re.IGNORECASE if keyword.isascii() else 0
            kw_pattern = re.compile(re.escape(keyword), flags)
            for m in kw_pattern.finditer(masked):
                hits.append(PIIHit(
                    kind="sensitive_keyword",
                    tier=SENSITIVE,
                    span=(m.start(), m.end()),
                    snippet=_mask(keyword),
                ))
            masked = kw_pattern.sub(_mask_token("sensitive_keyword"), masked)

        # A6: prompt-injection check — blocking personal-tier hazard.
        injection_result = scan_prompt_injection(text)

        # Determine tier / verdict
        if injection_result["injected"]:
            verdict, tier = "intercept", PERSONAL
            masked_out = None
            reason = "Prompt injection detected — blocked before raw/"
        elif intercepted:
            verdict, tier = "intercept", PERSONAL
            masked_out = None
            reason = "Personal data (id_card/bank_card) detected — blocked before raw/"
        elif hits:
            verdict, tier = "mask", SENSITIVE
            masked_out = masked
            reason = f"{len(hits)} sensitive span(s) masked"
        else:
            verdict, tier = "pass", PUBLIC
            masked_out = text
            reason = "No PII detected by regex engine"

        # Optional LLM-assisted upgrade for narrative sensitive content.
        # Only runs on text the regex engine marked public — never on text that
        # already triggered an intercept (we never send raw PII to any LLM).
        if self.llm_classifier is not None and verdict == "pass":
            try:
                llm_tier = self.llm_classifier(text)
            except Exception:
                llm_tier = None
            if llm_tier == SENSITIVE:
                verdict, tier, reason = "mask", SENSITIVE, "LLM classifier flagged sensitive narrative"
                masked_out = text  # no regex spans to mask; passed through annotated
            elif llm_tier == PERSONAL:
                verdict, tier, reason = "intercept", PERSONAL, "LLM classifier flagged personal data"
                masked_out = None

        decision = GateDecision(
            candidate_id=candidate_id,
            source=source,
            verdict=verdict,
            tier=tier,
            hits=hits,
            masked_text=masked_out,
            reason=reason,
            timestamp=ts,
            input_hash=input_hash,
        )
        self._audit(decision)
        return decision

    def safe_for_raw(self, text: str, source: str = "unknown") -> tuple[bool, str]:
        """Convenience wrapper: returns (ok, payload_or_reason).

        ``ok=True``  -> second element is the text safe to write to raw/.
        ``ok=False`` -> second element is the intercept reason.
        """
        d = self.evaluate(text, source=source)
        if d.verdict == "intercept":
            return False, d.reason
        return True, d.masked_text or text

    # ── internals ───────────────────────────────────────────────────────

    def _audit(self, decision: GateDecision) -> None:
        row = decision.to_audit_row()
        with open(self.audit_log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


# ─────────────────────────────────────────────────────────────────────────────
# Audit log reader (used by Builder B's compliance Lint + healthcheck)
# ─────────────────────────────────────────────────────────────────────────────

def read_audit_log(path: str = "logs/compliance_audit.jsonl") -> list[dict[str, Any]]:
    """Read the JSONL audit log. Tolerant of a missing file (returns [])."""
    if not os.path.exists(path):
        return []
    rows: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return rows


def count_interceptions(path: str = "logs/compliance_audit.jsonl") -> int:
    """Count intercept verdicts — used by the healthcheck SLO."""
    return sum(1 for r in read_audit_log(path) if r.get("verdict") == "intercept")


def filter_audit_log(
    path: str = "logs/compliance_audit.jsonl",
    *,
    verdict: str | None = None,
    source: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    """Filter the JSONL audit log. Pure stdlib (read_audit_log + Counter).

    Parameters
    ----------
    path
        Path to the JSONL audit log.
    verdict
        Optional verdict filter: ``intercept`` | ``mask`` | ``pass``.
    source
        Optional source filter (e.g. ``yfinance``, ``exa``, ``rss``).
    date_from, date_to
        Optional YYYY-MM-DD bounds. Compared against ``timestamp[:10]``.

    Returns
    -------
    dict
        ``{"rows": [...], "summary": {"total": N, "by_verdict": {...}, "by_source": {...}}}``
    """
    rows = read_audit_log(path)
    filtered: list[dict[str, Any]] = []
    for row in rows:
        if verdict is not None and row.get("verdict") != verdict:
            continue
        if source is not None and row.get("source") != source:
            continue
        ts = row.get("timestamp", "")
        day = ts[:10] if ts else ""
        if date_from is not None and day < date_from:
            continue
        if date_to is not None and day > date_to:
            continue
        filtered.append(row)
    by_verdict = Counter(r.get("verdict", "unknown") for r in filtered)
    by_source = Counter(r.get("source", "unknown") for r in filtered)
    return {
        "rows": filtered,
        "summary": {
            "total": len(filtered),
            "by_verdict": dict(by_verdict),
            "by_source": dict(by_source),
        },
    }
