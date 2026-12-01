"""Sanitization of anything published to the control repository.

Only compact, allowlisted, size-capped text ever leaves the local
machine through the transport. Absolute home paths are redacted and
credential-shaped material is rejected outright.
"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Mapping

_HOME = os.path.expanduser("~")

_CREDENTIAL_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(Bearer|Authorization)\s*[:=]\s*\S+", re.IGNORECASE),
)

_MAX_PATH_DEPTH = 24

#: Environment names that must never reach a candidate, development, RPC or
#: test child. The supervisor owns the repository credential and transport;
#: children receive no SSH agent, git SSH override or GitHub token.
_DENIED_ENV_EXACT = frozenset({
    "SSH_AUTH_SOCK",
    "SSH_AGENT_PID",
    "GIT_SSH",
    "GIT_SSH_COMMAND",
    "GIT_ASKPASS",
    "SSH_ASKPASS",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GH_HOST",
    "GIT_CREDENTIAL_HELPER",
})
# GitHub token variants only; provider/model secrets are not required in
# argv/logs/reports but may legitimately be present in the provider env.
_DENIED_ENV_PREFIXES = (
    "GITHUB_", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "GIT_CONFIG_KEY_",
    "GIT_CONFIG_VALUE_PARAMETERS", "GIT_CONFIG_PARAMETERS",
)
_DENIED_ENV_SUFFIXES = ("_GITHUB_TOKEN", "_GH_TOKEN")
_DENIED_ENV_EXTRA = frozenset({
    "NETRC", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_COUNT",
    "GIT_CONFIG_VALUE_0", "GIT_CONFIG_VALUE_1",
})


def strip_child_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return an environment with repository/model credentials removed.

    This is defence in depth for child processes, not an OS security
    boundary: same-user children can still read files their user can read.
    """
    source = os.environ if env is None else env
    out: dict[str, str] = {}
    for key, value in source.items():
        upper = key.upper()
        if upper in _DENIED_ENV_EXACT or upper in _DENIED_ENV_EXTRA:
            continue
        if upper.startswith("GIT_CREDENTIAL"):
            continue
        if any(upper.startswith(prefix) for prefix in _DENIED_ENV_PREFIXES):
            continue
        if any(upper.endswith(suffix) for suffix in _DENIED_ENV_SUFFIXES):
            continue
        out[key] = value
    out.setdefault("GIT_TERMINAL_PROMPT", "0")
    out.setdefault("GIT_CONFIG_NOSYSTEM", "1")
    out["PYTHONDONTWRITEBYTECODE"] = "1"
    return out


class SanitizationError(ValueError):
    """Content is unsafe to publish."""


def sanitize_text(text: str, max_bytes: int) -> str:
    """Redact local paths and reject credential-shaped content."""
    if not isinstance(text, str):
        raise SanitizationError("report must be text")
    for pattern in _CREDENTIAL_PATTERNS:
        if pattern.search(text):
            raise SanitizationError("report contains credential-shaped data")
    text = text.replace(_HOME, "<HOME>")
    encoded = text.encode("utf-8")
    if len(encoded) > max_bytes:
        text = encoded[: max_bytes - 1].decode("utf-8", errors="ignore")
        text = text + "…"
    # Strip control characters except tab/newline/carriage return.
    text = "".join(
        ch for ch in text if ch in "\t\n\r" or (ord(ch) >= 32)
    )
    return text


_REPORT_STRING_FIELDS = (
    "job_id",
    "state",
    "verdict",
    "summary",
    "updated_at",
    "schema",
    "attempt_id",
    "challenge",
    "candidate_commit",
    "fact_sha256",
    "head",
    "model",
)
_REPORT_NUMERIC_FIELDS = ("expires_at",)


def sanitize_report(report: Mapping[str, Any], max_bytes: int) -> dict[str, Any]:
    """Build a compact, allowlisted report document.

    Every string field (including failure summaries) passes through
    sanitize_text: home-path redaction, credential rejection and byte
    caps apply to the whole published document, not just the body text.
    Unknown fields are dropped; only the fixed report schema leaves the
    machine.
    """
    out: dict[str, Any] = {}
    for key in _REPORT_STRING_FIELDS:
        if key in report:
            value = report[key]
            out[key] = sanitize_text(str(value), max_bytes)
    for key in _REPORT_NUMERIC_FIELDS:
        if key in report:
            value = report[key]
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(float(value))
            ):
                raise SanitizationError(f"{key} must be a finite number")
            out[key] = value
    if "text" in report:
        out["text"] = sanitize_text(str(report["text"]), max_bytes)

    def _size(doc: Mapping[str, Any]) -> int:
        return len(
            json.dumps(doc, ensure_ascii=False, default=str).encode("utf-8")
        )

    # Hard whole-document cap: trim the body first, then other strings.
    if _size(out) > max_bytes and "text" in out:
        overhead = _size({k: v for k, v in out.items() if k != "text"}) + 16
        keep = max(0, max_bytes - overhead)
        out["text"] = out["text"].encode("utf-8")[:keep].decode(
            "utf-8", errors="ignore"
        )
    if _size(out) > max_bytes and "text" in out:
        out.pop("text")
    if _size(out) > max_bytes:
        for key, value in list(out.items()):
            if isinstance(value, str):
                out[key] = value[:32]
    if _size(out) > max_bytes:
        raise SanitizationError("report cannot be fitted under max_report_bytes")
    return out
