"""Drift monitor — lightweight distribution-drift detector for agent I/O.

Pure stdlib (json, statistics, re, collections). No network, no extra deps.

Purpose
-------
The compliance agent runs this as a WARNING-level check (Check 5) on every
synthesis it audits. The goal is to surface behavioral drift early: if the
agent layer's output distribution (length, vocabulary, verdict mix) shifts
far from the established baseline, something may have changed — a prompt
injection that slipped past the regex, a model swap, a data feed regression.

This is NOT a block-level gate. It records `checks["drift"]` so the
coordinator / operator can investigate. The threshold is intentionally
conservative (default 0.3) to avoid noise on small samples.

Functions
---------
snapshot_features(texts)
    Compute mean_length, std_length, top_keywords (top-20 normalized token
    frequencies), and verdict_distribution (empty when N/A — the compliance
    agent doesn't always have verdict labels).

save_baseline(features, path)
    Persist a baseline snapshot to JSON (default cache/drift_baseline.json).

load_baseline(path)
    Load a baseline, or return None if absent / unreadable.

check_drift(current, baseline, threshold=0.3)
    Compare two snapshots. Score = 0.4 * |mean_length shift in std units|
    + 0.6 * sum(|keyword freq diffs|). Flag drifted=True when score > threshold.
"""
from __future__ import annotations

import json
import os
import re
import statistics
from collections import Counter
from typing import Any

# Top-K keywords retained per snapshot. 20 is enough to characterize a
# short synthesis without bloating the baseline file.
_TOP_K = 20

# Tokenization: lowercase alphanumeric runs of length >= 2. Drops punctuation
# and single characters so "a" / "I" don't dominate the frequency table.
_TOKEN_RE = re.compile(r"[a-z0-9\u4e00-\u9fff]{2,}")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def snapshot_features(texts: list[str]) -> dict[str, Any]:
    """Compute a feature snapshot over a list of text blobs.

    Returns a dict with:
      mean_length: float — mean char length across non-empty texts (0.0 if none)
      std_length:  float — population stdev of lengths (0.0 if <2 samples)
      top_keywords: dict[str, float] — token -> normalized frequency, top-20
      verdict_distribution: dict — always empty here (N/A for free-text)
      n_samples: int
    """
    lengths = [len(t) for t in texts if t]
    n = len(lengths)
    if n == 0:
        return {
            "mean_length": 0.0,
            "std_length": 0.0,
            "top_keywords": {},
            "verdict_distribution": {},
            "n_samples": 0,
        }
    mean_length = sum(lengths) / n
    std_length = statistics.pstdev(lengths) if n > 1 else 0.0

    # Token frequencies, normalized so the table sums to ~1.0.
    counter: Counter[str] = Counter()
    for t in texts:
        counter.update(_tokenize(t))
    total = sum(counter.values()) or 1
    top_keywords = {
        tok: freq / total
        for tok, freq in counter.most_common(_TOP_K)
    }
    return {
        "mean_length": mean_length,
        "std_length": std_length,
        "top_keywords": top_keywords,
        "verdict_distribution": {},
        "n_samples": n,
    }


def save_baseline(
    features: dict[str, Any],
    path: str = "cache/drift_baseline.json",
) -> None:
    """Persist a baseline snapshot to JSON. Creates parent dirs."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(features, f, ensure_ascii=False, indent=2)


def load_baseline(path: str = "cache/drift_baseline.json") -> dict[str, Any] | None:
    """Load a baseline snapshot, or return None if absent / unreadable."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        return None
    except (OSError, json.JSONDecodeError):
        return None


def check_drift(
    current: dict[str, Any],
    baseline: dict[str, Any],
    threshold: float = 0.3,
) -> dict[str, Any]:
    """Compare two snapshots and return a drift verdict.

    Score composition (weights from the leader's B4 spec):
      - length-mean shift, in baseline-std units, weight 0.4
      - keyword-distribution shift (sum of |freq diffs| over the union of
        top keywords), weight 0.6

    `drifted` is True iff score > threshold. The `details` dict carries the
    components so the compliance agent can log them.
    """
    if not baseline:
        return {
            "drifted": False,
            "score": 0.0,
            "details": {"reason": "no baseline"},
        }

    cur_mean = float(current.get("mean_length", 0.0))
    base_mean = float(baseline.get("mean_length", 0.0))
    base_std = float(baseline.get("std_length", 0.0)) or 1.0  # avoid /0

    length_shift_std = abs(cur_mean - base_mean) / base_std
    length_component = 0.4 * min(length_shift_std, 1.0)  # cap at 1 std unit

    cur_kw = current.get("top_keywords", {}) or {}
    base_kw = baseline.get("top_keywords", {}) or {}
    all_keys = set(cur_kw) | set(base_kw)
    keyword_diff = sum(
        abs(float(cur_kw.get(k, 0.0)) - float(base_kw.get(k, 0.0)))
        for k in all_keys
    )
    keyword_component = 0.6 * min(keyword_diff, 1.0)  # cap at 1.0

    score = length_component + keyword_component
    drifted = score > threshold
    return {
        "drifted": drifted,
        "score": round(score, 4),
        "details": {
            "length_shift_std": round(length_shift_std, 4),
            "keyword_diff": round(keyword_diff, 4),
            "cur_mean_length": cur_mean,
            "base_mean_length": base_mean,
            "threshold": threshold,
        },
    }
