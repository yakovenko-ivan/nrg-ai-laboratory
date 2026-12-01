"""Read-only GitHub principal / immutable commit verification for A1.2c.

A submitted COMMENT review on a dedicated mission PR is the deliberate
protocol action. Its *server-attributed account and commit_id* are the
identity proof, not a Git author, a self-declared name or mutable review
text. The local grant still controls execution authority. No write API.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import math
import re
import ssl
import time
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

SHA = re.compile(r"[0-9a-f]{40}\Z")
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
MAX_RESPONSE = 2 * 1024 * 1024

class AuthorityError(ValueError):
    """Missing, malformed, stale or inconsistent identity evidence."""

@dataclass(frozen=True)
class ControlIdentity:
    repository: str
    repository_id: int
    principal_login: str
    principal_id: int
    source_sha256: str

    @property
    def api(self) -> str:
        return "https://api.github.com/repos/" + self.repository

    @property
    def remote(self) -> str:
        return "git@github.com:" + self.repository + ".git"


# Process-local, explicitly installed from operator-pinned bytes. Never infer
# identity from a PR, a grant supplied remotely, environment defaults or Git.
_identity: ControlIdentity | None = None


def configure_identity(path: str | Path, expected_sha256: str) -> ControlIdentity:
    from .offline_env import read_regular
    global _identity
    raw = read_regular(Path(path), 8192)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_sha256:
        raise AuthorityError("control identity digest mismatch")
    obj = _strict_json(raw)
    if (type(obj) is not dict or set(obj) != {"schema", "repository", "repository_id", "principal_login", "principal_id"}
            or obj["schema"] != "nrg-control-identity/1"):
        raise AuthorityError("control identity schema mismatch")
    if (not isinstance(obj["repository"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", obj["repository"])
            or not isinstance(obj["principal_login"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", obj["principal_login"])):
        raise AuthorityError("invalid control identity names")
    selected = ControlIdentity(obj["repository"], _int(obj["repository_id"], "repository ID"),
                               obj["principal_login"], _int(obj["principal_id"], "principal ID"), actual)
    if _identity is not None and _identity != selected:
        raise AuthorityError("control identity already pinned for this process")
    _identity = selected
    return selected


def identity() -> ControlIdentity:
    if _identity is None:
        raise AuthorityError("remote control identity not configured; local operation remains available")
    return _identity


def add_identity_args(parser):
    parser.add_argument("--identity-config", type=Path)
    parser.add_argument("--identity-sha256")


def configure_from_args(args):
    if not args.identity_config or not args.identity_sha256:
        raise AuthorityError("remote execution requires both operator-pinned identity arguments")
    return configure_identity(args.identity_config, args.identity_sha256)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AuthorityError("GitHub API redirect refused")


def _int(value: Any, field: str) -> int:
    if type(value) is not int or value <= 0:
        raise AuthorityError(f"invalid {field}")
    return value


def _epoch(value: Any) -> float:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise AuthorityError("invalid GitHub UTC timestamp")
    try:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00").timestamp()
    except (ValueError, OverflowError) as exc:
        raise AuthorityError("invalid GitHub UTC timestamp") from exc
    if not math.isfinite(stamp):
        raise AuthorityError("nonfinite GitHub timestamp")
    return stamp


def _strict_json(raw: bytes) -> Any:
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise AuthorityError("duplicate GitHub JSON key")
            out[k] = v
        return out
    def bad_constant(_):
        raise AuthorityError("nonfinite GitHub JSON constant")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=bad_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuthorityError("invalid GitHub API JSON") from exc


@dataclass(frozen=True)
class ReviewProof:
    repository_id: int
    principal_id: int
    pr_number: int
    review_id: int
    commit: str
    head_ref: str
    submitted_at: float


def verify_review(pr: Mapping[str, Any], review: Mapping[str, Any], *,
                  expected_pr: int, expected_head_ref: str, expected_commit: str,
                  issued_at: float, expires_at: float, now: float | None = None) -> ReviewProof:
    """Validate server records against a local immutable grant and exact commit.

    Caller must independently verify the commit is present on the expected
    remote ref, read the manifest blob from that commit, and enforce the
    manifest scope/ledger. Never interpret review text as commands. Review
    state must be COMMENTED; a comment review on the dedicated lane is the
    authorization action by protocol (not an arbitrary PR discussion).
    """
    bound = identity()
    now = time.time() if now is None else now
    if any(type(x) not in (int, float) or not math.isfinite(x)
           for x in (issued_at, expires_at, now)) or not issued_at <= now < expires_at:
        raise AuthorityError("local authorization window not live")
    if not isinstance(expected_commit, str) or not SHA.fullmatch(expected_commit):
        raise AuthorityError("expected commit must be a full lowercase hash")
    _int(expected_pr, "PR number")
    if not isinstance(expected_head_ref, str) or not re.fullmatch(r"(?:missions/[A-Za-z0-9][A-Za-z0-9_-]{0,63}/[A-Za-z0-9][A-Za-z0-9_-]{0,63}|auth-probe/a1\.2c-review-v1)", expected_head_ref):
        raise AuthorityError("head ref not in dedicated authorization lane")
    try:
        if (type(pr["number"]) is not int or pr["number"] != expected_pr
                or pr["state"] != "open" or pr["merged"] is not False or pr["draft"] is not False):
            raise AuthorityError("PR not open, unmerged and non-draft")
        if any(type(record["id"]) is not int or record["id"] != bound.repository_id
               for record in (pr["head"]["repo"], pr["base"]["repo"])):
            raise AuthorityError("PR repository mismatch")
        if pr["base"]["ref"] != "main" or pr["head"]["ref"] != expected_head_ref or pr["head"]["sha"] != expected_commit:
            raise AuthorityError("PR base/head binding mismatch")
        for actor in (pr["user"], review["user"]):
            if type(actor["id"]) is not int or actor["id"] != bound.principal_id or actor["login"] != bound.principal_login:
                raise AuthorityError("server-attributed principal mismatch")
        if review["state"] != "COMMENTED" or review["commit_id"] != expected_commit:
            raise AuthorityError("review state or commit binding mismatch")
        if review["pull_request_url"] != f"{bound.api}/pulls/{expected_pr}":
            raise AuthorityError("review PR identity mismatch")
        pr_created = _epoch(pr["created_at"])
        submitted = _epoch(review["submitted_at"])
        if not issued_at <= pr_created <= submitted <= now < expires_at:
            raise AuthorityError("PR/review outside grant time window")
        rid = _int(review["id"], "review ID")
    except (KeyError, TypeError, AttributeError) as exc:
        raise AuthorityError("missing/malformed GitHub authority metadata") from exc
    return ReviewProof(bound.repository_id, bound.principal_id, expected_pr, rid, expected_commit, expected_head_ref, submitted)


class GitHubReadClient:
    """Fixed repository, HTTPS, no redirects or proxy env, GET only.

    Never log token or response body. The token is provisioned only to the
    trusted supervisor, not candidate subprocesses. Same-user process
    isolation is not guaranteed by this class.
    """
    def __init__(self, token: str, *, timeout: float = 15.0):
        if not isinstance(token, str) or not re.fullmatch(r"github_pat_[A-Za-z0-9_]{20,240}", token):
            raise AuthorityError("expected a fine-grained GitHub PAT (enter locally, not in chat)")
        if not math.isfinite(timeout) or not 0 < timeout <= 30:
            raise AuthorityError("invalid API timeout")
        self.identity = identity()
        self._token = token
        self._timeout = timeout
        self._opener = build_opener(ProxyHandler({}), _NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))

    def __repr__(self):
        return "GitHubReadClient(repository=<pinned>, token=<redacted>)"

    def _get(self, suffix: str) -> Any:
        # Only internally constructed exact endpoints (no arbitrary URLs).
        if not re.fullmatch(r"(?:|/pulls(?:\?state=open&base=main&per_page=100&page=[1-9][0-9]{0,2}|/[1-9][0-9]*(?:/reviews(?:/[1-9][0-9]*|\?per_page=100&page=[1-9][0-9]{0,2}))?))", suffix):
            raise AuthorityError("unapproved API endpoint")
        request = Request(self.identity.api + suffix, method="GET", headers={
            "Authorization": "Bearer " + self._token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "nrg-lab-supervisor/1",
        })
        try:
            with self._opener.open(request, timeout=self._timeout) as resp:
                if resp.status != 200 or resp.geturl() != self.identity.api + suffix:
                    raise AuthorityError("unexpected GitHub API response")
                raw = resp.read(MAX_RESPONSE + 1)
        except HTTPError as exc:
            raise AuthorityError(f"GitHub read API HTTP {exc.code}") from None
        except (URLError, OSError, TimeoutError) as exc:
            raise AuthorityError("GitHub read API network/timeout failure") from None
        if len(raw) > MAX_RESPONSE:
            raise AuthorityError("GitHub API response exceeds cap")
        return _strict_json(raw)

    def verify_repository(self) -> None:
        data = self._get("")
        if not isinstance(data, dict) or type(data.get("id")) is not int or data.get("id") != self.identity.repository_id or data.get("full_name") != self.identity.repository or data.get("private") is not True or data.get("default_branch") != "main":
            raise AuthorityError("private control repository identity mismatch")

    def pull(self, number: int) -> dict:
        data = self._get(f"/pulls/{_int(number, 'PR number')}")
        if not isinstance(data, dict):
            raise AuthorityError("invalid pull request response")
        return data

    def review(self, number: int, review_id: int) -> dict:
        data = self._get(f"/pulls/{_int(number, 'PR number')}/reviews/{_int(review_id, 'review ID')}")
        if not isinstance(data, dict):
            raise AuthorityError("invalid review response")
        return data

    def pulls(self, *, page: int = 1) -> list:
        data = self._get(f"/pulls?state=open&base=main&per_page=100&page={_int(page, 'page')}")
        if not isinstance(data, list) or len(data) > 100:
            raise AuthorityError("invalid pull request list")
        return data

    def reviews(self, number: int, *, page: int = 1) -> list:
        data = self._get(f"/pulls/{_int(number, 'PR number')}/reviews?per_page=100&page={_int(page, 'page')}")
        if not isinstance(data, list) or len(data) > 100:
            raise AuthorityError("invalid review list")
        return data
