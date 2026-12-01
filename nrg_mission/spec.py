"""Typed declarative mission specification and local grant validation.

A mission spec binds exact source/binary/input pins, allowed roots, hard
limits and forecasts. It deliberately contains no command strings: the
operation registry and adapters alone decide how a typed step runs.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import stat
import time
from pathlib import Path
from typing import Any, Mapping

from . import MISSION_SPEC_SCHEMA


class SpecError(ValueError):
    """Malformed mission specification or pin mismatch."""


class GrantError(ValueError):
    """Missing, stale or hash-mismatched local engineering grant."""


SPEC_TOP_FIELDS = (
    "schema",
    "mission_id",
    "grant_sha256",
    "grant_path",
    "pins",
    "roots",
    "limits",
    "forecast",
    "cases",
    "inheritance",
    "reference",
)

MAX_GRANT_BYTES = 1024 * 1024  # local grant size ceiling, not a science quota

PIN_FIELDS = ("computing_module", "interface")
ROOT_FIELDS = ("stage_dir", "archive_dir")

LIMIT_FIELDS = (
    "mission_wall_s",
    "child_external_s",
    "child_grace_s",
    "reference_external_s",
    "stage_bytes_cap",
    "combined_bytes_cap",
    "min_free_bytes",
    "poll_interval_s",
    "seal_reserve_s",
)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise SpecError(msg)


def _positive_number(value: Any, name: str) -> float:
    _require(
        isinstance(value, (int, float)) and not isinstance(value, bool),
        f"{name} must be a positive number",
    )
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise SpecError(f"{name} must be a positive number") from None
    _require(
        math.isfinite(number) and number > 0,
        f"{name} must be a positive number",
    )
    return number


def _grant_epoch(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GrantError(f"{name} must be a finite numeric epoch")
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise GrantError(f"{name} must be a finite numeric epoch") from None
    if not math.isfinite(number):
        raise GrantError(f"{name} must be a finite numeric epoch")
    return number


def _reject_duplicate_grant_keys(pairs: list[tuple[str, Any]]) -> dict:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise GrantError(f"grant duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _first_nonfinite_json_number(value: Any, location: str = "$") -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return location
    if isinstance(value, dict):
        for key, item in value.items():
            found = _first_nonfinite_json_number(item, f"{location}.{key}")
            if found is not None:
                return found
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found = _first_nonfinite_json_number(item, f"{location}[{index}]")
            if found is not None:
                return found
    return None


def _read_grant_bytes(path: Path) -> bytes:
    """Read a grant exactly once from a non-symlink regular file."""
    flags = os.O_RDONLY | os.O_NONBLOCK
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    elif path.is_symlink():
        raise GrantError(f"grant must not be a symlink: {path}")
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        symlink_errnos = {errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP)}
        if exc.errno in symlink_errnos:
            raise GrantError(f"grant must not be a symlink: {path}") from None
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            raise GrantError(f"grant missing: {path}") from None
        if exc.errno == errno.EISDIR:
            raise GrantError(f"grant must be a regular file: {path}") from None
        raise GrantError(
            f"grant unreadable: {path}: {exc.strerror}"
        ) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise GrantError(f"grant must be a regular file: {path}")
        if st.st_size > MAX_GRANT_BYTES:
            raise GrantError("grant size exceeds byte ceiling")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, MAX_GRANT_BYTES + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_GRANT_BYTES:
                raise GrantError("grant size exceeds byte ceiling")
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        raise GrantError(
            f"grant unreadable: {path}: {exc.strerror}"
        ) from None
    finally:
        os.close(fd)


def validate_grant(grant_path: str | Path, expected_sha256: str) -> dict:
    """Load and validate the local engineering grant (identity + expiry)."""
    path = Path(grant_path)
    # Hash and parse the identical byte snapshot: never reopen for validation.
    payload = _read_grant_bytes(path)
    actual = hashlib.sha256(payload).hexdigest()
    if actual != expected_sha256:
        raise GrantError(
            f"grant hash mismatch: expected {expected_sha256[:16]}…, got "
            f"{actual[:16]}…"
        )
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GrantError(
            f"grant malformed JSON: invalid UTF-8 at byte {exc.start}"
        ) from None
    try:
        grant = json.loads(text, object_pairs_hook=_reject_duplicate_grant_keys)
    except json.JSONDecodeError as exc:
        raise GrantError(
            f"grant malformed JSON: {exc.msg} at line {exc.lineno} "
            f"column {exc.colno}"
        ) from None
    except GrantError:
        raise
    except (ValueError, RecursionError) as exc:
        raise GrantError("grant malformed JSON or parser limit exceeded") from None
    if not isinstance(grant, dict):
        raise GrantError("grant must be a JSON object")
    expires_raw = grant.get("expires_at")
    expires = _grant_epoch(expires_raw, "grant expires_at")
    now = time.time()
    # Preserve expired-grant precedence over all other grant-time defects.
    if now >= expires:
        raise GrantError(f"grant expired at {expires_raw}")
    try:
        nonfinite_at = _first_nonfinite_json_number(grant)
    except RecursionError:
        raise GrantError("grant nested JSON exceeds validation depth") from None
    if nonfinite_at is not None:
        raise GrantError(
            f"grant non-finite JSON constant at {nonfinite_at}"
        )
    started = _grant_epoch(grant.get("issued_at", 0), "grant issued_at")
    if started > expires:
        raise GrantError(
            f"grant issued_at {started} must not exceed expires_at {expires}"
        )
    if now < started:
        raise GrantError("grant not yet valid")
    return grant


def validate_spec(raw: Any) -> dict[str, Any]:
    """Structurally validate a mission spec."""
    _require(isinstance(raw, dict), "spec must be a JSON object")
    _require(
        raw.get("schema") == MISSION_SPEC_SCHEMA,
        f"schema must be {MISSION_SPEC_SCHEMA!r}",
    )
    unknown = set(raw) - set(SPEC_TOP_FIELDS)
    _require(not unknown, f"unknown spec fields: {sorted(unknown)}")
    mission_id = raw.get("mission_id", "")
    _require(
        isinstance(mission_id, str)
        and 0 < len(mission_id) <= 64
        and all(c.isalnum() or c in "-_" for c in mission_id),
        "mission_id must be a short slug",
    )
    _require(
        isinstance(raw.get("grant_sha256"), str)
        and len(raw["grant_sha256"]) == 64,
        "grant_sha256 must be a hex sha256",
    )

    pins = raw.get("pins")
    _require(isinstance(pins, dict), "pins must be an object")
    for field in PIN_FIELDS:
        pin = pins.get(field)
        _require(
            isinstance(pin, dict)
            and isinstance(pin.get("path"), str)
            and isinstance(pin.get("sha256"), str)
            and len(pin["sha256"]) == 64,
            f"pins.{field} must be {{path, sha256}}",
        )
    input_hashes = pins.get("input_hashes", {})
    _require(
        isinstance(input_hashes, dict)
        and all(
            isinstance(k, str) and isinstance(v, str) and len(v) == 64
            for k, v in input_hashes.items()
        ),
        "pins.input_hashes must map paths to hex sha256",
    )

    roots = raw.get("roots")
    _require(isinstance(roots, dict), "roots must be an object")
    for field in ROOT_FIELDS:
        _require(
            isinstance(roots.get(field), str) and roots[field],
            f"roots.{field} must be a non-empty string",
        )

    limits = raw.get("limits")
    _require(isinstance(limits, dict), "limits must be an object")
    missing = set(LIMIT_FIELDS) - set(limits)
    _require(not missing, f"limits missing fields: {sorted(missing)}")
    for field in LIMIT_FIELDS:
        _positive_number(limits[field], f"limits.{field}")
    _require(
        limits["child_external_s"] > limits["child_grace_s"],
        "child_external_s must exceed the grace period (deadline includes "
        "shutdown: schedule grace before the absolute deadline)",
    )
    _require(
        limits["mission_wall_s"] > limits["seal_reserve_s"],
        "mission_wall_s must exceed the seal reserve",
    )

    forecast = raw.get("forecast")
    _require(isinstance(forecast, dict), "forecast must be an object")
    _require(
        set(forecast) <= {"payload_bytes_forecast", "wall_s_forecast"},
        f"unknown forecast fields: {sorted(set(forecast))}",
    )
    # Forecasts are advisory only: nothing here treats them as limits.

    cases = raw.get("cases")
    _require(isinstance(cases, list) and cases, "cases must be a non-empty list")
    seen_ids: set[str] = set()
    for i, case in enumerate(cases):
        _require(isinstance(case, dict), f"case {i} must be an object")
        _require(
            set(case) <= {"case_id", "namelist", "expected"},
            f"unknown case fields: {sorted(set(case))}",
        )
        case_id = case.get("case_id", "")
        _require(
            isinstance(case_id, str)
            and 0 < len(case_id) <= 64
            and all(c.isalnum() or c in "-_" for c in case_id),
            f"case {i} case_id must be a short slug",
        )
        _require(case_id not in seen_ids, f"duplicate case_id {case_id!r}")
        seen_ids.add(case_id)
        namelist = case.get("namelist")
        _require(
            isinstance(namelist, str) and namelist,
            f"case {case_id} needs a namelist file path",
        )
        expected = case.get("expected", {})
        _require(isinstance(expected, dict), "expected must be an object")
        for key in ("final_time_s", "cadence_s"):
            if key in expected:
                _positive_number(expected[key], f"expected.{key}")

    inheritance = raw.get("inheritance", [])
    _require(isinstance(inheritance, list), "inheritance must be a list")
    for i, item in enumerate(inheritance):
        _require(
            isinstance(item, dict)
            and isinstance(item.get("archive"), str)
            and isinstance(item.get("member"), str)
            and isinstance(item.get("raw_sha256"), str)
            and len(item["raw_sha256"]) == 64,
            f"inheritance[{i}] must be {{archive, member, raw_sha256}}",
        )
    if isinstance(raw.get("grant_path"), str) and not raw["grant_path"]:
        raise SpecError("grant_path must be non-empty if present")

    reference = raw.get("reference", [])
    _require(isinstance(reference, list), "reference must be a list")
    for i, item in enumerate(reference):
        _require(
            isinstance(item, dict)
            and isinstance(item.get("request"), dict),
            f"reference[{i}] must be {{request_id?, request}}",
        )
    return dict(raw)


def check_pins(spec: Mapping[str, Any]) -> dict[str, str]:
    """Verify every binary/input pin before anything is launched.

    Returns the set of verified pin identities. A wrong hash or a
    missing file is a preflight STOP: no child is ever started.
    """
    verified: dict[str, str] = {}
    pins = spec["pins"]
    for field in PIN_FIELDS:
        pin = pins[field]
        path = Path(pin["path"])
        _require(path.is_file(), f"pin {field} missing: {path}")
        _require(
            not path.is_symlink(),
            f"pin {field} must not be a symlink: {path}",
        )
        resolved = path.resolve(strict=True)
        _require(
            str(resolved) == str(path),
            f"pin {field} resolves to {resolved} (path escape)",
        )
        actual = sha256_file(path)
        if actual != pin["sha256"]:
            raise SpecError(
                f"pin {field} hash mismatch: expected "
                f"{pin['sha256'][:16]}…, got {actual[:16]}…"
            )
        verified[field] = actual
    for rel, expected_hash in pins.get("input_hashes", {}).items():
        path = Path(rel)
        _require(path.is_file(), f"input hash target missing: {rel}")
        actual = sha256_file(path)
        if actual != expected_hash:
            raise SpecError(f"input {rel} hash mismatch")
        verified[f"input:{rel}"] = actual
    return verified


def check_roots(spec: Mapping[str, Any]) -> None:
    """Allowed roots must exist, be writable and not symlink-escaped."""
    for field in ROOT_FIELDS:
        raw = Path(spec["roots"][field])
        _require(raw.is_dir(), f"root {field} missing: {raw}")
        resolved = raw.resolve(strict=True)
        _require(
            not raw.is_symlink(),
            f"root {field} must not be a symlink",
        )
        _require(
            str(resolved) == str(raw),
            f"root {field} resolves to {resolved}",
        )
