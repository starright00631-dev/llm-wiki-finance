"""cited_answer.py - Read-only query interface for ICM-Marcus.

Given a question and a topic wiki, returns a cited answer pointing into
wiki/ (transitively raw/). The answer is grounded: every numeric token
in the answer must be byte-found in at least one cited wiki file (Gate G9).

The query interface does NOT call the LLM directly. It takes a
pre-computed CitedAnswerPayload (LLM output upstream) and validates
it against the wiki. If validation fails, returns grounded=False.

This is the user-facing read API: query_wiki(question, topic_wiki).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


# Gate G7: minimum citation string length (bytes).
MIN_CITATION_LEN = 20


@dataclass
class Citation:
    """A single citation pointing into the wiki.

    Attributes
    ----------
    wiki_path : str
        Relative path to the wiki file, e.g. "wiki/concepts/600353-target-price.md".
    cited_string : str
        The byte-found substring in the wiki file (>=20 chars per G7).
    page_number : int
        PDF page (for audit-chain, 0 if unknown).
    """
    wiki_path: str
    cited_string: str
    page_number: int = 0


@dataclass
class CitedAnswerPayload:
    """Pre-computed answer payload (from upstream LLM synthesis).

    Attributes
    ----------
    question : str
        The user question.
    answer : str
        The synthesized answer text.
    citations : list[Citation]
        Citations backing the answer.
    """
    question: str
    answer: str
    citations: list[Citation] = field(default_factory=list)


@dataclass
class CitedAnswer:
    """A validated cited answer.

    Attributes
    ----------
    question : str
        The user question.
    answer : str
        The synthesized answer text.
    citations : list[Citation]
        Citations backing the answer.
    grounded : bool
        True iff Gate G9 passes (all citations byte-found + all numbers covered).
    validation_errors : list[str]
        List of validation errors (empty if grounded=True).
    """
    question: str
    answer: str
    citations: list[Citation]
    grounded: bool
    validation_errors: list[str] = field(default_factory=list)

    @classmethod
    def from_payload(cls, payload: CitedAnswerPayload, wiki_root: Path) -> "CitedAnswer":
        """Validate the payload against wiki/ and return a grounded answer.

        Validation gates:
        - G7: each citation's cited_string must be >=20 chars AND byte-found
              in the cited wiki file.
        - G9: every numeric token in the answer must appear in at least one
              cited wiki file's text.

        Parameters
        ----------
        payload : CitedAnswerPayload
            The pre-computed answer + citations.
        wiki_root : Path
            The topic wiki root (contains wiki/, raw/, etc.).

        Returns
        -------
        CitedAnswer
            grounded=True iff all gates pass.
        """
        errors: list[str] = []
        wiki_texts: dict[str, str] = {}

        for i, cite in enumerate(payload.citations):
            if len(cite.cited_string) < MIN_CITATION_LEN:
                errors.append(
                    f"citation[{i}] cited_string too short: "
                    f"{len(cite.cited_string)} < {MIN_CITATION_LEN} (G7)")
                continue

            full_path = wiki_root / cite.wiki_path
            if not full_path.exists():
                errors.append(
                    f"citation[{i}] wiki_path not found: {cite.wiki_path}")
                continue

            if cite.wiki_path not in wiki_texts:
                wiki_texts[cite.wiki_path] = full_path.read_text(encoding="utf-8")
            text = wiki_texts[cite.wiki_path]

            if cite.cited_string not in text:
                errors.append(
                    f"citation[{i}] cited_string not byte-found in "
                    f"{cite.wiki_path} (G7)")

        answer_numbers = _extract_numbers(payload.answer)
        if answer_numbers:
            all_wiki_text = "\n".join(wiki_texts.values())
            for num in answer_numbers:
                if num not in all_wiki_text:
                    errors.append(
                        f"answer number '{num}' not found in any cited "
                        f"wiki file (G9)")

        grounded = len(errors) == 0
        return cls(
            question=payload.question,
            answer=payload.answer,
            citations=payload.citations,
            grounded=grounded,
            validation_errors=errors,
        )
def _extract_numbers(text: str) -> list[str]:
    """Extract numeric tokens from text for G9 coverage checking.

    Matches integers, decimals, and percentages. Returns the matched
    strings (without surrounding context) so they can be byte-searched
    in the wiki text.

    Uses the same regex as ``audit_mechanical.extract_numbers``:
    ``r"\\d+(?:\\.\\d+)?%?"`` — percentages are captured as a single
    token (e.g. ``"12%"``) so G9 and CitedAnswer agree on grounding.

    Examples
    --------
    >>> _extract_numbers("Target price 15.5 yuan, up 12%")
    ["15.5", "12%"]
    >>> _extract_numbers("No numbers here")
    []
    """
    return re.findall(r"\d+(?:\.\d+)?%?", text)


def query_wiki(question: str, payload: CitedAnswerPayload, wiki_root: Path) -> CitedAnswer:
    """Convenience: validate a pre-computed answer against the wiki.

    This is the user-facing read API. The LLM synthesis happens upstream;
    this function validates the result and returns a CitedAnswer with
    grounded=True/False.
    """
    return CitedAnswer.from_payload(payload, wiki_root)
