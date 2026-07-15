"""Cross-border data transfer gate — blocks non-CN LLM endpoints.

The egress gate is a compliance control: it inspects the LLM base_url before
any payload is sent and rejects calls to non-CN hosts. In "enforce" mode an
unknown host is denied; in "audit" mode it is allowed but logged as unknown
jurisdiction so the operator can review the egress.
"""
import json
import os
from urllib.parse import urlparse

# CN-approved LLM providers (base_url host patterns)
CN_APPROVED_HOSTS = [
    "open.bigmodel.cn",        # Zhipu GLM
    "dashscope.aliyuncs.com",  # Alibaba Qwen
    "api.deepseek.com",        # DeepSeek
    "api.minimaxi.com",        # MiniMax
]

# Blocked hosts (non-CN)
BLOCKED_HOSTS = [
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "api.cohere.ai",
]


class EgressGate:
    def __init__(self):
        self.mode = os.environ.get("EGRESS_MODE", "enforce")  # enforce | audit

    def evaluate(self, base_url, model, payload_text=""):
        """Evaluate whether an LLM call is allowed.

        Returns a dict with: allowed, reason, host, jurisdiction, mode.
        """
        try:
            parsed = urlparse(base_url)
        except Exception:
            return {
                "allowed": False,
                "reason": "invalid_url",
                "host": "",
                "jurisdiction": "unknown",
                "mode": self.mode,
            }
        host = (parsed.hostname or "").lower()

        # Check blocked list
        for blocked in BLOCKED_HOSTS:
            if blocked in host:
                return {
                    "allowed": False,
                    "reason": f"host_blocked: {host} is in non-CN blocklist",
                    "host": host,
                    "jurisdiction": "non-CN",
                    "mode": self.mode,
                }

        # Check approved list
        is_approved = any(approved in host for approved in CN_APPROVED_HOSTS)
        if not is_approved and self.mode == "enforce":
            return {
                "allowed": False,
                "reason": f"host_not_in_cn_allowlist: {host}",
                "host": host,
                "jurisdiction": "unknown",
                "mode": self.mode,
            }

        return {
            "allowed": True,
            "reason": "host_in_cn_allowlist" if is_approved else "audit_mode",
            "host": host,
            "jurisdiction": "CN" if is_approved else "unknown",
            "mode": self.mode,
        }

    def get_policy(self):
        return {
            "allowed_models": ["glm-4-flash", "glm-4", "qwen-max", "deepseek-chat"],
            "blocked_hosts": BLOCKED_HOSTS,
            "cn_approved_hosts": CN_APPROVED_HOSTS,
            "mode": self.mode,
        }


if __name__ == "__main__":
    gate = EgressGate()
    print(json.dumps(gate.get_policy(), ensure_ascii=False, indent=2))
