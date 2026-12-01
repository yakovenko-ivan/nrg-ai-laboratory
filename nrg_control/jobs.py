"""Typed operation registry and job-spec schema for the control transport.

Only the operations registered here can ever be launched. A job spec is a
small declarative JSON document; there is deliberately no command string,
script path or executable field anywhere in the schema.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

JOB_SCHEMA = "nrg-control-job/1"
REPORT_SCHEMA = "nrg-control-report/1"

#: Fixed static fact read by the one authorized bridge probe. It is a
#: repository constant, not remote content: a request can only ask the
#: worker to report this value together with the pinned candidate commit
#: and the local challenge.
PROBE_FACT = "NRG-BRIDGE-PROBE-v1"
PROBE_FACT_PATH = "nrg_control/bridge_fact.txt"
PROBE_FACT_SHA256 = hashlib.sha256(PROBE_FACT.encode("utf-8")).hexdigest()

#: The A1.2b disposable qualification task is fixed locally. The remote
#: request only carries the challenge and candidate commit; it can never
#: substitute a prompt, path, source or command.
CANDIDATE_EDIT_TEST_PROBE_INSTRUCTION = (
    "Create exactly one file and change nothing else. Use the write tool "
    "only. The supervisor will verify the exact bytes; do not improvise."
)

_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")

#: Canonical JSON serialization used for the immutable spec hash.
_SPEC_FIELDS = (
    "job_id",
    "operation",
    "args",
    "submitted_by",
    "created_at",
    "expires_at",
)


class JobSpecError(ValueError):
    """Raised when a job spec is malformed."""


@dataclass(frozen=True)
class Operation:
    """A bounded, typed operation the worker is allowed to run."""

    name: str
    description: str
    tools: tuple[str, ...]
    required_args: tuple[str, ...] = field(default=())
    max_prompt_bytes: int = 8_192

    def build_prompt(self, args: Mapping[str, Any]) -> str:
        """Render the fixed prompt template for this operation."""
        rendered = _TEMPLATES[self.name](args)
        if len(rendered.encode("utf-8")) > self.max_prompt_bytes:
            raise JobSpecError(
                f"operation {self.name!r} prompt exceeds "
                f"{self.max_prompt_bytes} bytes"
            )
        return rendered


def _review_readonly_prompt(args: Mapping[str, Any]) -> str:
    paths = args["paths"]
    question = str(args["question"])
    if not isinstance(paths, list) or not paths:
        raise JobSpecError("review_readonly requires a non-empty 'paths' list")
    for p in paths:
        if not isinstance(p, str) or not p or len(p) > 256:
            raise JobSpecError(f"invalid path entry: {p!r}")
    if len(question) > 2_000:
        raise JobSpecError("question too long (max 2000 chars)")
    lines = "\n".join(f"- {p}" for p in paths)
    return (
        "Perform a bounded read-only review task for the NRG AI "
        "Laboratory. Inspect only the following files or directories "
        f"relative to the current workspace:\n{lines}\n\n"
        f"Question:\n{question}\n\n"
        "Answer with a compact structured report. Do not modify anything."
    )


def _status_report_prompt(args: Mapping[str, Any]) -> str:
    return (
        "Report the current engineering status of the candidate "
        "workspace by reading engineering_status.json in the current "
        "directory, and summarize phase, blockers and changed files "
        "compactly. Do not modify anything."
    )


def _candidate_edit_test_probe_prompt(args: Mapping[str, Any]) -> str:
    # The real instruction is assembled by the supervisor from a fixed
    # local constant. This template only exists so generic spec
    # validation also bounds the operation's prompt size.
    return CANDIDATE_EDIT_TEST_PROBE_INSTRUCTION


def _bridge_probe_prompt(args: Mapping[str, Any]) -> str:
    return (
        "Read-only bridge probe. Read exactly the file "
        f"{PROBE_FACT_PATH} in the current workspace and reply with "
        "three lines and nothing else:\n"
        f"commit={args['candidate_commit']}\n"
        f"challenge={args['challenge']}\n"
        "fact=<the exact contents of the fact file, trimmed>\n"
        "Do not modify anything and do not read any other file."
    )


_TEMPLATES = {
    "review_readonly": _review_readonly_prompt,
    "status_report": _status_report_prompt,
    "bridge_probe": _bridge_probe_prompt,
    "candidate_edit_test_probe": _candidate_edit_test_probe_prompt,
}

#: The complete registry of runnable operations. Nothing outside this
#: mapping can be launched by any remote content.
OPERATIONS: dict[str, Operation] = {
    op.name: op
    for op in (
        Operation(
            name="review_readonly",
            description=(
                "Read-only review of allowlisted workspace files by the "
                "Pi reviewer with read/grep/find/ls tools only."
            ),
            tools=("read", "grep", "find", "ls"),
            required_args=("paths", "question"),
        ),
        Operation(
            name="status_report",
            description=(
                "Compact sanitized status report from the candidate "
                "workspace (read-only)."
            ),
            tools=("read", "grep", "find", "ls"),
            required_args=(),
        ),
        Operation(
            name="candidate_edit_test_probe",
            description=(
                "One locally preauthorized disposable edit/test probe "
                "performed by a bounded Pi development child. The remote "
                "request supplies only a challenge and candidate commit."
            ),
            tools=("write", "read"),
            required_args=("challenge", "candidate_commit"),
            max_prompt_bytes=8_192,
        ),
        Operation(
            name="bridge_probe",
            description=(
                "One harmless read-only probe: report the pinned "
                "candidate commit, the local challenge and a fixed "
                "repository fact."
            ),
            tools=("read",),
            required_args=("challenge", "candidate_commit"),
            max_prompt_bytes=2_048,
        ),
    )
}


def canonical_spec_bytes(spec: Mapping[str, Any]) -> bytes:
    """Canonical serialization of the immutable fields of a job spec."""
    return json.dumps(
        {k: spec[k] for k in _SPEC_FIELDS},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def spec_sha256(spec: Mapping[str, Any]) -> str:
    """Full identity hash, including the job ID (changed-content check)."""
    return hashlib.sha256(canonical_spec_bytes(spec)).hexdigest()


def content_sha256(spec: Mapping[str, Any]) -> str:
    """Content hash for replay detection.

    Excludes the job ID (a replay uses a new ID) and the timestamps
    (created_at/expires_at): the same task resubmitted with fresh
clock
    values under a new ID must still be recognized as a replay.
    """
    body = {
        k: spec[k]
        for k in _SPEC_FIELDS
        if k not in ("job_id", "created_at", "expires_at")
    }
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()


def _validate_bridge_probe_args(args: Mapping[str, Any]) -> None:
    challenge = args.get("challenge")
    commit = args.get("candidate_commit")
    if not isinstance(challenge, str) or not _CHALLENGE_RE.fullmatch(challenge):
        raise JobSpecError(
            "bridge_probe challenge must be 16-64 chars of [A-Za-z0-9_-]"
        )
    if not isinstance(commit, str) or not _COMMIT_RE.fullmatch(commit):
        raise JobSpecError(
            "bridge_probe candidate_commit must be a 40-char lowercase "
            "git commit hash"
        )


def _validate_candidate_edit_test_probe_args(args: Mapping[str, Any]) -> None:
    _validate_bridge_probe_args(args)


#: Per-operation typed argument validation. No operation accepts free-form
#: prompts, scripts, commands or filesystem paths.
_ARG_VALIDATORS = {
    "bridge_probe": _validate_bridge_probe_args,
    "candidate_edit_test_probe": _validate_candidate_edit_test_probe_args,
}


def validate_operation_args(
    operation: str, args: Mapping[str, Any]
) -> None:
    validator = _ARG_VALIDATORS.get(operation)
    if validator is not None:
        validator(args)


def probe_verdict(
    text: str, args: Mapping[str, Any]
) -> tuple[bool, dict[str, Any]]:
    """Check a bridge-probe reply against the pinned challenge/commit/fact.

    The model reply is documentation only; the authority-bearing values
    (challenge, commit, fact hash) are computed locally by the worker.
    """
    details = {
        "challenge": args["challenge"],
        "candidate_commit": args["candidate_commit"],
        "fact_sha256": PROBE_FACT_SHA256,
        "fact_matched": PROBE_FACT in (text or ""),
        "commit_matched": args["candidate_commit"] in (text or ""),
        "challenge_matched": args["challenge"] in (text or ""),
    }
    ok = all(
        details[key]
        for key in ("fact_matched", "commit_matched", "challenge_matched")
    )
    return ok, details


def validate_spec(spec: Any) -> dict[str, Any]:
    """Structurally validate a job spec. Raises JobSpecError if malformed."""
    if not isinstance(spec, dict):
        raise JobSpecError("spec must be a JSON object")
    allowed_fields = {"schema", *_SPEC_FIELDS}
    unknown_fields = set(spec) - allowed_fields
    if unknown_fields:
        raise JobSpecError(
            f"unknown spec fields (rejected): {sorted(unknown_fields)}"
        )
    if spec.get("schema") != JOB_SCHEMA:
        raise JobSpecError(f"schema must be {JOB_SCHEMA!r}")
    for key in _SPEC_FIELDS:
        if key not in spec:
            raise JobSpecError(f"missing required field {key!r}")
    job_id = spec["job_id"]
    if (
        not isinstance(job_id, str)
        or not job_id
        or len(job_id) > 64
        or not all(c.isalnum() or c in "-_" for c in job_id)
    ):
        raise JobSpecError("job_id must be a short slug of [A-Za-z0-9_-]")
    operation = spec["operation"]
    if operation not in OPERATIONS:
        raise JobSpecError(f"unknown operation {operation!r}")
    if not isinstance(spec["submitted_by"], str) or not spec["submitted_by"]:
        raise JobSpecError("submitted_by must be a non-empty string")
    for key in ("created_at", "expires_at"):
        value = spec[key]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise JobSpecError(f"{key} must be a numeric epoch timestamp")
    if spec["expires_at"] <= spec["created_at"]:
        raise JobSpecError("expires_at must be after created_at")
    args = spec["args"]
    if not isinstance(args, dict):
        raise JobSpecError("args must be a JSON object")
    allowed_args = {
        "review_readonly": {"paths", "question"},
        "status_report": set(),
        "bridge_probe": {"challenge", "candidate_commit"},
        "candidate_edit_test_probe": {"challenge", "candidate_commit"},
    }[operation]
    unknown_args = set(args) - allowed_args
    if unknown_args:
        raise JobSpecError(
            f"unknown args for operation {operation!r}: "
            f"{sorted(unknown_args)}"
        )
    op = OPERATIONS[operation]
    for required in op.required_args:
        if required not in args:
            raise JobSpecError(
                f"operation {operation!r} requires arg {required!r}"
            )
    validate_operation_args(operation, args)
    # Render the prompt now so oversized/invalid args fail validation.
    op.build_prompt(args)
    if len(json.dumps(spec).encode("utf-8")) > 32_768:
        raise JobSpecError("spec exceeds 32 KiB")
    return dict(spec)
