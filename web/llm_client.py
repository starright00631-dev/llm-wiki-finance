#!/usr/bin/env python3
"""llm_client.py — Robust LLM client for the ICM-Marcus wiki.

This is the single, canonical LLM client used by both:
  - web/query_pipeline.py        (query mode: synthesize across wiki articles)
  - src/compile/llm_compiler.py  (ingest mode: compile PDF → wiki article)

It reads API configuration from web/.env (the "box"). The box is the ONLY
place the API key lives — it is gitignored and never logged.

Robustness contract:
  - Auto-loads web/.env on import (stdlib parser, no python-dotenv dep).
  - is_llm_available() detects placeholder/empty keys → caller uses mock mode.
  - call_llm() returns a parsed JSON dict on success, or None on ANY failure
    (network, timeout, HTTP error, JSON parse error). Callers MUST fall back
    to mock mode when None is returned. The pipeline never hard-fails on LLM
    issues.
  - Retries on 429/5xx/network errors with exponential backoff (1s, 2s, 4s).
  - Never retries on 401 (bad key) — fails fast.
  - Never logs or exposes the API key. Error messages contain only the HTTP
    status code and reason.
  - Strips markdown code fences (```json ... ```) from LLM output before JSON
    parsing, so models that wrap JSON in code blocks still parse correctly.

Usage:
    from llm_client import is_llm_available, call_llm

    if not is_llm_available():
        # fall back to mock mode
        ...

    result = call_llm(
        messages=[
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user", "content": "..."},
        ],
        temperature=0.2,
        response_format={"type": "json_object"},
    )
    if result is None:
        # fall back to mock mode
        ...
    # result is a parsed JSON dict
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


# ── .env loading (stdlib, no python-dotenv dependency) ──────────────────────

_ENV_PATH = Path(__file__).resolve().parent / ".env"

# Values that indicate the key has not been set by the user yet.
_PLACEHOLDER_KEYS = {
    "",
    "PASTE_YOUR_KEY_HERE",
    "paste_your_key_here",
    "YOUR_KEY_HERE",
    "your_key_here",
    "XXX",
    "xxx",
    "TODO",
    "REPLACE_ME",
}


def _load_env_file() -> None:
    """Load web/.env into os.environ (without overriding existing shell vars).

    Stdlib-only: parses KEY=value lines, strips quotes, skips comments/blanks.
    If python-dotenv is installed, it was already called by the caller; this
    is a fallback so the client works even without that package.
    """
    if not _ENV_PATH.exists():
        return
    try:
        content = _ENV_PATH.read_text(encoding="utf-8")
    except OSError:
        return
    for raw_line in content.splitlines():
        line = raw_line.strip()
        # Skip blank lines and comments
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        value = value.strip()
        # Strip surrounding quotes (single or double)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        # Shell environment takes precedence — never override an existing var
        if key not in os.environ:
            os.environ[key] = value


# Load .env on import so is_llm_available() works immediately
_load_env_file()


# ── Configuration ───────────────────────────────────────────────────────────

_DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
_DEFAULT_MODEL = "z-ai/glm-5.2"
_DEFAULT_TIMEOUT = 60
# Temperature 0.0 — extraction/synthesis tasks must be deterministic.
# Higher temperatures (even 0.2) allow sampling drift that produces
# paraphrased quotes, rounded numbers, and invented details — all of
# which violate the G7/G9 byte-found anti-hallucination gates. The
# system relies on the LLM copying source text verbatim; any creativity
# is a defect. Callers MAY override per-call if they have a specific
# reason, but the default is 0.0.
_DEFAULT_TEMPERATURE = 0.0
# Max output tokens. 32768 — allows comprehensive structured extraction
# (6-entity schema + relationships + citations) without truncation.
# Note: max_tokens controls OUTPUT length, not input context window.
# The context window is determined by the model (GLM-5.2) and cannot
# be changed via this parameter.
_DEFAULT_MAX_TOKENS = 32768
_DEFAULT_RETRIES = 3


def _get_key() -> str:
    return os.environ.get("LLM_API_KEY", "").strip()


def _get_base_url() -> str:
    return (os.environ.get("LLM_BASE_URL", "").strip() or _DEFAULT_BASE_URL).rstrip("/")


def _get_model() -> str:
    return os.environ.get("LLM_MODEL", "").strip() or _DEFAULT_MODEL


def is_llm_available() -> bool:
    """Return True if a real (non-placeholder) API key is configured."""
    key = _get_key()
    return bool(key) and key not in _PLACEHOLDER_KEYS


def get_config() -> dict:
    """Return a sanitized config dict for logging (key is masked)."""
    key = _get_key()
    if key and key not in _PLACEHOLDER_KEYS:
        masked = key[:4] + "***" + key[-4:] if len(key) > 12 else "***"
    else:
        masked = "(not set)"
    return {
        "model": _get_model(),
        "base_url": _get_base_url(),
        "api_key": masked,
        "available": is_llm_available(),
    }


# ── Markdown codeblock stripping ────────────────────────────────────────────

def _strip_codeblock(content: str) -> str:
    """Strip a wrapping ```json ... ``` (or ``` ... ```) fence if present.

    Some LLMs wrap JSON output in markdown code blocks even when
    response_format=json_object is requested. This normalizes the output so
    json.loads() can parse it.
    """
    s = content.strip()
    if not s.startswith("```"):
        return s
    # Drop the opening fence line (```json or ```)
    first_nl = s.find("\n")
    if first_nl == -1:
        return s
    s = s[first_nl + 1:]
    # Drop the closing fence
    if s.rstrip().endswith("```"):
        s = s.rstrip()
        s = s[: s.rfind("```")]
    return s.strip()


# ── Core API call ───────────────────────────────────────────────────────────

# Do NOT retry on these status codes (retrying won't help)
_NO_RETRY_STATUS = {400, 401, 403, 404, 422}

# DO retry on these status codes (transient failures)
_RETRY_STATUS = {429, 500, 502, 503, 504}


def call_llm(
    messages: list[dict],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    response_format: dict | None = None,
    seed: int | None = None,
    timeout: int | None = None,
    retries: int | None = None,
) -> dict | None:
    """Call the LLM and return a parsed JSON dict, or None on any failure.

    Args:
        messages: OpenAI-format messages [{"role": "system|user|assistant",
            "content": "..."}]. At least one message is required.
        temperature: 0.0-2.0. Lower = more deterministic. Default 0.2.
        max_tokens: Max response tokens. Default 8192.
        response_format: {"type": "json_object"} for JSON mode, or None.
        seed: Optional int for deterministic outputs (useful for testing).
        timeout: Request timeout in seconds. Default 60.
        retries: Max retry attempts on transient failures. Default 3.

    Returns:
        Parsed JSON dict from the LLM's response content, or None on any
        failure (network, HTTP, JSON parse, etc.). Callers MUST fall back
        to mock mode when None is returned.

    Security:
        The API key is read from env and sent only in the Authorization
        header. It is never logged, never included in error messages, and
        never returned in the result dict.
    """
    if not is_llm_available():
        _stderr_log("[llm_client] no API key configured — returning None")
        return None

    if not messages or not isinstance(messages, list):
        _stderr_log("[llm_client] invalid messages argument")
        return None

    temp = temperature if temperature is not None else _DEFAULT_TEMPERATURE
    max_tok = max_tokens if max_tokens is not None else _DEFAULT_MAX_TOKENS
    tout = timeout if timeout is not None else _DEFAULT_TIMEOUT
    max_retries = retries if retries is not None else _DEFAULT_RETRIES

    payload: dict = {
        "model": _get_model(),
        "messages": messages,
        "temperature": temp,
        "max_tokens": max_tok,
    }
    if response_format is not None:
        payload["response_format"] = response_format
    if seed is not None:
        payload["seed"] = seed

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    url = f"{_get_base_url()}/chat/completions"
    headers = {
        "Authorization": f"Bearer {_get_key()}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    last_error = ""
    for attempt in range(1, max_retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=tout) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            status = e.code
            # Non-retryable: bad key, bad request
            if status in _NO_RETRY_STATUS:
                _stderr_log(
                    f"[llm_client] HTTP {status} (non-retryable) "
                    f"on attempt {attempt}/{max_retries}: {e.reason}"
                )
                return None
            # Retryable: rate limit, server error
            last_error = f"HTTP {status}: {e.reason}"
            _stderr_log(
                f"[llm_client] {last_error} on attempt {attempt}/{max_retries}"
            )
            if attempt < max_retries:
                _backoff_sleep(attempt)
            continue
        except urllib.error.URLError as e:
            last_error = f"network error: {e.reason}"
            _stderr_log(
                f"[llm_client] {last_error} on attempt {attempt}/{max_retries}"
            )
            if attempt < max_retries:
                _backoff_sleep(attempt)
            continue
        except TimeoutError:
            last_error = f"timeout after {tout}s"
            _stderr_log(
                f"[llm_client] {last_error} on attempt {attempt}/{max_retries}"
            )
            if attempt < max_retries:
                _backoff_sleep(attempt)
            continue

        # ── Parse the response envelope ────────────────────────────────
        try:
            envelope = json.loads(body)
        except json.JSONDecodeError as e:
            _stderr_log(
                f"[llm_client] response JSON parse error: {e!r} "
                f"(body preview: {body[:200]!r})"
            )
            return None

        try:
            content = envelope["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            _stderr_log(
                f"[llm_client] response shape error: {e!r} "
                f"(envelope keys: {list(envelope.keys()) if isinstance(envelope, dict) else type(envelope).__name__})"
            )
            return None

        if not isinstance(content, str) or not content.strip():
            _stderr_log("[llm_client] empty content in LLM response")
            return None

        # ── Parse the content as JSON ──────────────────────────────────
        content = _strip_codeblock(content)
        try:
            result = json.loads(content)
        except json.JSONDecodeError as e:
            _stderr_log(
                f"[llm_client] content JSON parse error: {e!r} "
                f"(content preview: {content[:200]!r})"
            )
            return None

        if not isinstance(result, dict):
            _stderr_log(
                f"[llm_client] content is not a JSON object "
                f"(got {type(result).__name__})"
            )
            return None

        return result

    # All retries exhausted
    _stderr_log(
        f"[llm_client] all {max_retries} attempts failed. Last error: {last_error}"
    )
    return None


def _backoff_sleep(attempt: int) -> None:
    """Exponential backoff: 1s, 2s, 4s, ... (capped at 8s)."""
    delay = min(2 ** (attempt - 1), 8)
    time.sleep(delay)


def _stderr_log(msg: str) -> None:
    """Log to stderr so stdout JSON output is not polluted."""
    print(msg, file=sys.stderr)


# ── Self-test (run with: python web/llm_client.py) ──────────────────────────

if __name__ == "__main__":
    cfg = get_config()
    print("LLM client configuration:")
    for k, v in cfg.items():
        print(f"  {k}: {v}")
    print()
    if not is_llm_available():
        print("Status: MOCK MODE (no API key configured)")
        print("Paste your key into web/.env to enable real LLM mode.")
    else:
        print("Status: LIVE MODE (API key detected)")
        print("Sending a minimal test request...")
        result = call_llm(
            messages=[
                {"role": "system", "content": "You are a test echo. Reply with JSON."},
                {"role": "user", "content": 'Reply with: {"ok": true, "echo": "hello"}'},
            ],
            temperature=0.0,
            max_tokens=100,
            response_format={"type": "json_object"},
            retries=1,
        )
        if result is None:
            print("Test FAILED — check stderr above for details.")
        else:
            print(f"Test OK — received: {result}")
