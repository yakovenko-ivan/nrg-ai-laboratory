"""Deterministic headless-Pi role dispatch for A1.3 (WP1).

This adapter does not invent a native tool or a new agent role.  It
invokes the *existing, pinned* Pi role definitions (``nrg-evidence``,
``nrg-architect``, ``nrg-scientist``) through the documented non-
interactive Pi CLI, with:

* an externally supplied, lead-owned policy that pins each role file's
  sha256, model, thinking level, tool allowlist and maximum lifetime;
* sanitized child environments with no transport credentials;
* extension/skill/prompt-template discovery disabled (``-ne -ns -np``)
  so no unreviewed extension is loaded;
* one bounded foreground child per invocation and a persisted shared
  cumulative budget (invocations and tokens);
* actual JSON usage accounting and a compact evidence document.

Candidate code never decides dispatch authority: the policy file lives
outside the candidate tree and a digest mismatch fails closed.  Read-only
roles (evidence, scientist) may only receive read-only Pi tools.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Mapping

from nrg_mission.proc import run_bounded

from .sanitize import SanitizationError, sanitize_text, strip_child_env

POLICY_SCHEMA = "nrg-a1-3-role-policy/1"
EVIDENCE_SCHEMA = "nrg-a1-3-role-evidence/1"
ROLES = ("nrg-evidence", "nrg-architect", "nrg-scientist")
READ_ONLY_ROLES = frozenset({"nrg-evidence", "nrg-scientist"})
DEFAULT_MODEL = "ollama/deepseek-v4.1-flash:cloud"
DEFAULT_THINKING = {
    "nrg-evidence": "low",
    "nrg-architect": "medium",
    "nrg-scientist": "medium",
}
DEFAULT_TOOLS = {
    "nrg-evidence": "read,grep,find,ls",
    "nrg-architect": "read,grep,find,ls",
    "nrg-scientist": "read,grep,find,ls",
}
MAX_DEADLINE_S = 900.0
MAX_PROMPT_BYTES = 64 * 1024
MAX_EVIDENCE_BYTES = 4 * 1024 * 1024
READ_ONLY_TOOLS = frozenset({"read", "grep", "find", "ls"})
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class DispatchError(RuntimeError):
    """Role dispatch is not permitted by the reviewed policy."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bounded_text(value: Any, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value:
        raise DispatchError(f"{label} must be a non-empty string")
    if len(value.encode("utf-8")) > limit:
        raise DispatchError(f"{label} exceeds the byte ceiling")
    return value


class RolePolicy:
    """Lead-owned dispatch policy, loaded from outside the candidate tree."""

    def __init__(self, document: Mapping[str, Any], *, root: str | Path):
        if not isinstance(document, Mapping):
            raise DispatchError("role policy must be an object")
        if set(document) != {"schema", "root", "roles", "budget"}:
            raise DispatchError("role policy has unexpected fields")
        if document.get("schema") != POLICY_SCHEMA:
            raise DispatchError("role policy schema mismatch")
        self.root = Path(root).resolve()
        roles = document.get("roles")
        if not isinstance(roles, Mapping) or set(roles) != set(ROLES):
            raise DispatchError("role policy must define exactly the pinned roles")
        self.roles: dict[str, dict[str, Any]] = {}
        for name in ROLES:
            spec = roles[name]
            if not isinstance(spec, Mapping):
                raise DispatchError(f"role {name} must be an object")
            if set(spec) != {
                "definition_sha256", "model", "thinking", "tools",
                "max_deadline_s",
            }:
                raise DispatchError(f"role {name} has unexpected fields")
            digest = spec["definition_sha256"]
            if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
                raise DispatchError(f"role {name} digest is malformed")
            model = _bounded_text(spec["model"], f"{name} model", 120)
            thinking = spec["thinking"]
            if thinking not in {"off", "minimal", "low", "medium", "high"}:
                raise DispatchError(f"role {name} thinking level is invalid")
            tools = _bounded_text(spec["tools"], f"{name} tools", 200)
            tool_set = {item.strip() for item in tools.split(",") if item.strip()}
            if not tool_set:
                raise DispatchError(f"role {name} has no tools")
            if name in READ_ONLY_ROLES and not tool_set <= READ_ONLY_TOOLS:
                raise DispatchError(
                    f"read-only role {name} may not receive write/shell tools"
                )
            if "*" in tool_set or "bash" in tool_set or "edit" in tool_set \
                    or "write" in tool_set:
                raise DispatchError(f"role {name} requests a forbidden tool")
            deadline = spec["max_deadline_s"]
            if not isinstance(deadline, (int, float)) or isinstance(deadline, bool):
                raise DispatchError(f"role {name} deadline must be numeric")
            if not (0 < float(deadline) <= MAX_DEADLINE_S):
                raise DispatchError(f"role {name} deadline is out of range")
            self.roles[name] = {
                "definition_sha256": digest,
                "model": model,
                "thinking": thinking,
                "tools": tools,
                "max_deadline_s": float(deadline),
            }
        budget = document.get("budget")
        if not isinstance(budget, Mapping) or set(budget) != {
            "max_invocations", "max_total_tokens"
        }:
            raise DispatchError("budget must pin invocations and tokens")
        self.max_invocations = self._budget_int(
            budget["max_invocations"], "max_invocations"
        )
        self.max_total_tokens = self._budget_int(
            budget["max_total_tokens"], "max_total_tokens"
        )
        declared_root = document.get("root")
        if not isinstance(declared_root, str) or Path(declared_root).resolve() != self.root:
            raise DispatchError("role policy root does not match the supplied root")

    @staticmethod
    def _budget_int(value: Any, label: str) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise DispatchError(f"{label} must be a positive integer")
        return value

    @classmethod
    def load(cls, path: str | Path, *, root: str | Path) -> "RolePolicy":
        try:
            raw = Path(path).read_bytes()
        except OSError as exc:
            raise DispatchError(f"role policy unreadable: {exc}") from None
        if len(raw) > 64 * 1024:
            raise DispatchError("role policy exceeds the byte ceiling")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise DispatchError("role policy is not valid bounded JSON") from None
        return cls(document, root=root)

    def verify_definitions(self) -> dict[str, str]:
        digests: dict[str, str] = {}
        for name, spec in self.roles.items():
            path = self.root / ".pi" / "agents" / f"{name}.md"
            if path.is_symlink() or not path.is_file():
                raise DispatchError(f"role definition is missing: {name}")
            actual = _sha256(path.read_bytes())
            if actual != spec["definition_sha256"]:
                raise DispatchError(f"role definition digest mismatch: {name}")
            digests[name] = actual
        return digests

    def role_path(self, name: str) -> Path:
        return self.root / ".pi" / "agents" / f"{name}.md"


def build_argv(pi_bin: str, policy: RolePolicy, role: str, prompt: str) -> list[str]:
    """Exact, closed argv.  No caller-supplied Pi flags are accepted."""
    if role not in policy.roles:
        raise DispatchError("unknown role")
    spec = policy.roles[role]
    return [
        pi_bin,
        "-p",
        "--no-session",
        "-ne",
        "-ns",
        "-np",
        "-nc",
        "--no-tools",
        "-t", spec["tools"],
        "--model", spec["model"],
        "--thinking", spec["thinking"],
        "--append-system-prompt", str(policy.role_path(role)),
        "--mode", "json",
        prompt,
    ]


def _child_env() -> dict[str, str]:
    env = strip_child_env(dict(os.environ))
    env["PI_OFFLINE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    for name in list(env):
        upper = name.upper()
        if upper in {"SSH_AUTH_SOCK", "GH_TOKEN", "GITHUB_TOKEN"} or \
                upper.startswith("GITHUB_") or upper.startswith("GIT_SSH"):
            env.pop(name, None)
    return env


def parse_usage(output: str) -> dict[str, Any]:
    """Count real assistant responses and provider-reported token usage."""
    responses = 0
    final_text = ""
    totals = {
        "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0,
        "reasoning": 0, "totalTokens": 0, "costUsd": 0.0,
    }
    for line in output.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, Mapping):
            continue
        if record.get("type") in ("message", "message_end") and isinstance(
            record.get("message"), Mapping
        ):
            message = record["message"]
            if message.get("role") != "assistant":
                continue
            responses += 1
            for part in message.get("content", []) or []:
                if isinstance(part, Mapping) and part.get("type") == "text":
                    final_text = str(part.get("text", ""))
            usage = message.get("usage")
            if isinstance(usage, Mapping):
                for key in ("input", "output", "cacheRead", "cacheWrite",
                            "reasoning", "totalTokens"):
                    value = usage.get(key, 0)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        totals[key] += int(value)
                cost = usage.get("cost")
                if isinstance(cost, Mapping):
                    value = cost.get("total", 0)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        totals["costUsd"] += float(value)
        elif record.get("type") in (None, "message") and record.get("role") == "assistant":
            # ``pi --mode json`` may emit bare message records.
            responses += 1
            for part in record.get("content", []) or []:
                if isinstance(part, Mapping) and part.get("type") == "text":
                    final_text = str(part.get("text", ""))
    totals["responses"] = responses
    totals["costUsd"] = round(totals["costUsd"], 6)
    return {"usage": totals, "final_text": final_text}


class RoleDispatcher:
    """One bounded invocation at a time with a persisted shared budget."""

    def __init__(
        self,
        *,
        policy: RolePolicy,
        pi_bin: str,
        cwd: str | Path,
        evidence_dir: str | Path,
        budget_path: str | Path,
    ):
        self.policy = policy
        self.pi_bin = pi_bin
        self.cwd = Path(cwd).resolve()
        self.evidence_dir = Path(evidence_dir)
        self.budget_path = Path(budget_path)

    # -- persisted budget -------------------------------------------------
    def load_budget(self) -> dict[str, Any]:
        try:
            data = json.loads(self.budget_path.read_text())
        except (OSError, ValueError):
            return {"invocations": 0, "tokens": 0, "cost_usd": 0.0,
                    "roles": {}}
        if not isinstance(data, dict):
            raise DispatchError("budget state is malformed")
        return data

    def _save_budget(self, data: Mapping[str, Any]) -> None:
        self.budget_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.budget_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True))
        os.replace(tmp, self.budget_path)

    def remaining(self) -> dict[str, Any]:
        budget = self.load_budget()
        return {
            "invocations": max(
                0, self.policy.max_invocations - int(budget.get("invocations", 0))
            ),
            "tokens": max(0, self.policy.max_total_tokens - int(budget.get("tokens", 0))),
            "cost_usd": float(budget.get("cost_usd", 0.0)),
        }

    # -- invocation -------------------------------------------------------
    def invoke(
        self,
        role: str,
        prompt: str,
        *,
        deadline_s: float | None = None,
        evidence_name: str | None = None,
        task: str = "",
    ) -> dict[str, Any]:
        if role not in ROLES:
            raise DispatchError("unknown role")
        _bounded_text(prompt, "prompt", MAX_PROMPT_BYTES)
        self.policy.verify_definitions()
        spec = self.policy.roles[role]
        requested = spec["max_deadline_s"] if deadline_s is None else float(deadline_s)
        if requested <= 0 or requested > spec["max_deadline_s"]:
            raise DispatchError("deadline exceeds the pinned role lifetime")
        if self.remaining()["invocations"] < 1:
            raise DispatchError("shared invocation budget is exhausted")
        name = evidence_name or f"{role}-{int(time.time())}"
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name):
            raise DispatchError("evidence_name is not a bounded name")

        argv = build_argv(self.pi_bin, self.policy, role, prompt)
        log_path = self.evidence_dir / f".{name}.raw.jsonl"
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        started = time.time()
        result = run_bounded(
            argv,
            cwd=self.cwd,
            deadline_s=requested,
            grace_s=min(10.0, requested / 4),
            env=_child_env(),
            stdout_path=log_path,
        )
        elapsed = time.time() - started
        try:
            raw = log_path.read_bytes()
        finally:
            try:
                log_path.unlink()
            except OSError:
                pass
        parsed = parse_usage(raw.decode("utf-8", "replace"))
        usage = parsed["usage"]
        rc = int(result["rc"])
        evidence = {
            "schema": EVIDENCE_SCHEMA,
            "role": role,
            "task": sanitize_text(task or name, 240),
            "model": spec["model"],
            "thinking": spec["thinking"],
            "tools": spec["tools"],
            "role_definition_sha256": spec["definition_sha256"],
            "argv": [item for item in argv if item != prompt],
            "prompt_sha256": _sha256(prompt.encode("utf-8")),
            "prompt_bytes": len(prompt.encode("utf-8")),
            "rc": rc,
            "deadline_s": requested,
            "wall_s": round(elapsed, 3),
            "deadline_hit": bool(result["deadline_hit"]),
            "usage": usage,
            "final_text": sanitize_text(parsed["final_text"], 64000),
            "stderr_tail": sanitize_text(result.get("stderr_tail", ""), 1024),
            "observed_at": time.time(),
            "authoritative": False,
        }
        raw_evidence = json.dumps(
            evidence, sort_keys=True, separators=(",", ":")
        ).encode()
        if len(raw_evidence) > MAX_EVIDENCE_BYTES:
            evidence["final_text"] = evidence["final_text"][:32768]
            raw_evidence = json.dumps(
                evidence, sort_keys=True, separators=(",", ":")
            ).encode()
        if len(raw_evidence) > MAX_EVIDENCE_BYTES:
            raise DispatchError("role evidence exceeds 4 MiB")
        evidence_path = self.evidence_dir / f"{name}.json"
        tmp = evidence_path.with_suffix(".tmp")
        tmp.write_bytes(raw_evidence)
        os.replace(tmp, evidence_path)

        budget = self.load_budget()
        budget["invocations"] = int(budget.get("invocations", 0)) + 1
        budget["tokens"] = int(budget.get("tokens", 0)) + int(
            usage.get("totalTokens", 0)
        )
        budget["cost_usd"] = round(
            float(budget.get("cost_usd", 0.0)) + float(usage.get("costUsd", 0.0)), 6
        )
        roles = budget.setdefault("roles", {})
        role_entry = roles.setdefault(role, {"invocations": 0, "tokens": 0})
        role_entry["invocations"] = int(role_entry.get("invocations", 0)) + 1
        role_entry["tokens"] = int(role_entry.get("tokens", 0)) + int(
            usage.get("totalTokens", 0)
        )
        self._save_budget(budget)
        return {
            "role": role,
            "model": spec["model"],
            "rc": rc,
            "evidence_path": str(evidence_path),
            "sha256": _sha256(raw_evidence),
            "usage": usage,
            "wall_s": round(elapsed, 3),
            "deadline_hit": bool(result["deadline_hit"]),
        }
