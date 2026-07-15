"""query package - Read-only query interface for ICM-Marcus.

Given a question and a topic wiki, returns a cited answer pointing into
wiki/ (transitively raw/). The answer is grounded: every numeric token
in the answer must be byte-found in at least one cited wiki file (Gate G9).
"""
from .cited_answer import Citation, CitedAnswer, CitedAnswerPayload

__all__ = ["Citation", "CitedAnswer", "CitedAnswerPayload"]
