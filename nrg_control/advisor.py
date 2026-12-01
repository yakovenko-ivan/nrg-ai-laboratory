"""Optional, data-only external observations and scientific recommendations.

The local durable checkpoint is authoritative for custody, never for execution.
This module owns no grants, admission, release selection or model invocation.
A trusted host may connect a *dedicated* GitTransport checkout to the private
control repo. Failure to publish/receive is a reported local-only condition,
not a reason to interrupt authorized science. No automatic retry or daemon.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import stat
from typing import Callable

from .offline_env import read_regular, safe_root
from .pr_authority import _strict_json, GitHubReadClient, identity
from .sanitize import sanitize_text
from .transport import GitTransport

MAX_DOC = 64 * 1024
MAX_TEXT = 8192
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
CHECKPOINT_SCHEMA = "nrg-advisor-checkpoint/1"
ADVISORY_SCHEMA = "nrg-advisor-advisory/1"
CHECKPOINT_FIELDS = frozenset({"schema", "checkpoint_id", "produced_at", "lab_commit", "nrg_commit",
    "release_id", "mission_id", "phase", "case_ids", "state_summary", "decisions", "specialist_findings",
    "question", "requested_advice", "first_fault_sha256", "artifact_hashes", "metrics"})
ADVISORY_FIELDS = frozenset({"schema", "advisory_id", "checkpoint_id", "checkpoint_sha256", "text", "model", "produced_at"})
COUNT_FIELDS = frozenset({"operator_interventions", "tool_calls", "tool_failures", "model_invocations", "new_bytes"})
TIME_FIELDS = frozenset({"wall_s", "chemistry_wall_s", "reference_wall_s", "provider_reported_cost_usd"})
USAGE_FIELDS = frozenset({"input", "output", "cacheRead", "cacheWrite", "reasoning", "responses", "totalTokens", "costUsd"})
ROLES = frozenset({"lead", "worker", "nrg-architect", "nrg-scientist", "nrg-evidence"})


class AdvisorError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise AdvisorError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(doc):
    raw = (json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    require(len(raw) <= MAX_DOC, "advisor document exceeds byte cap")
    return raw


def _pattern(value, pattern, label):
    require(isinstance(value, str) and pattern.fullmatch(value), "invalid " + label)
    return value


def _text(value, label, maximum=MAX_TEXT):
    require(isinstance(value, str) and len(value.encode('utf-8')) <= maximum, "invalid/oversized " + label)
    clean = sanitize_text(value, maximum)
    require(len(clean.encode('utf-8')) <= maximum, "redacted text exceeds cap")
    return clean


def _number(value, label, count=False):
    require(type(value) is int if count else type(value) in (int, float), "invalid " + label)
    require(0 <= value <= 10**15 and math.isfinite(value), "nonfinite/out-of-range " + label)
    return value


def _metrics(doc):
    require(type(doc) is dict and set(doc) <= COUNT_FIELDS | TIME_FIELDS | {"usage_by_role"}, "unsupported telemetry fields")
    out = {k: _number(v, k, k in COUNT_FIELDS) for k,v in doc.items() if k != "usage_by_role"}
    if "usage_by_role" in doc:
        roles = doc["usage_by_role"]
        require(type(roles) is dict and set(roles) <= ROLES, "unknown telemetry role")
        out["usage_by_role"] = {}
        for role, usage in roles.items():
            require(type(usage) is dict and set(usage) <= USAGE_FIELDS, "unknown token/cost fields")
            out["usage_by_role"][role] = {k: _number(v,k,k!="costUsd") for k,v in usage.items()}
    return out


def checkpoint(doc):
    require(type(doc) is dict and set(doc) == CHECKPOINT_FIELDS and doc['schema']==CHECKPOINT_SCHEMA, "checkpoint schema mismatch")
    out = dict(doc)
    for key in ('checkpoint_id','mission_id','release_id','phase'):
        out[key] = _pattern(doc[key],SLUG,key)
    for key in ('lab_commit','nrg_commit'):
        out[key] = _pattern(doc[key],HEX40,key)
    out['produced_at'] = _number(doc['produced_at'],'produced_at')
    for key in ('state_summary','decisions','specialist_findings','question'):
        out[key] = _text(doc[key],key)
    require(type(doc['requested_advice']) is bool,'requested_advice must be boolean')
    require(type(doc['case_ids']) is list and len(doc['case_ids']) <= 256,'invalid case_ids')
    out['case_ids'] = [_pattern(x,SLUG,'case_id') for x in doc['case_ids']]
    require(type(doc['artifact_hashes']) is list and len(doc['artifact_hashes']) <= 256,'invalid artifact_hashes')
    out['artifact_hashes'] = [_pattern(x,HEX64,'artifact_hash') for x in doc['artifact_hashes']]
    if doc['first_fault_sha256'] is not None:
        _pattern(doc['first_fault_sha256'],HEX64,'first fault')
    out['metrics'] = _metrics(doc['metrics'])
    encode(out)
    return out


def advisory(doc, checkpoint_id, checkpoint_sha256):
    require(type(doc) is dict and set(doc)==ADVISORY_FIELDS and doc['schema']==ADVISORY_SCHEMA,'advisory schema mismatch; no execution fields allowed')
    require(doc['checkpoint_id']==checkpoint_id and doc['checkpoint_sha256']==checkpoint_sha256,'advisory checkpoint identity mismatch')
    _pattern(doc['advisory_id'],SLUG,'advisory ID')
    return dict(doc, text=_text(doc['text'],'advice'),model=_text(doc['model'],'model',160),produced_at=_number(doc['produced_at'],'produced_at'))


class AdvisorStore:
    def __init__(self, root):
        self.root = safe_root(Path(root))
        require(self.root.is_dir(), 'operator-owned advisor state root must exist')
        for name in ('outbox','inbox','reconciled','published'):
            p = self.root/name
            p.mkdir(mode=0o700,exist_ok=True)
            require(p.is_dir() and p.resolve()==p,'unsafe advisor state directory')

    @contextmanager
    def locked(self):
        fd=os.open(self.root/'LOCK', os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK, 0o600)
        try:
            require(stat.S_ISREG(os.fstat(fd).st_mode), "unsafe advisor lock file")
            # Nonblocking: an optional advisor operation must not stall science.
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def _path(self, lane, identifier):
        _pattern(identifier,SLUG,'checkpoint ID')
        return safe_root(self.root/lane/(identifier+'.json'))

    def _retain(self,path,raw):
        # Same bytes are idempotent; different bytes never overwrite evidence.
        if path.exists():
            require(read_regular(path,MAX_DOC)==raw,'conflicting immutable advisor record')
            return
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'wb') as f:
            f.write(raw); f.flush(); os.fsync(f.fileno())
        dfd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(dfd)
        finally: os.close(dfd)

    def save_checkpoint(self,doc):
        clean=checkpoint(doc); raw=encode(clean); key=clean['checkpoint_id']
        with self.locked(): self._retain(self._path('outbox',key),raw)
        return {'checkpoint_id':key,'checkpoint_sha256':sha(raw),'authority':'none','disposition':'LOCAL_RETAINED'}

    def read_checkpoint(self,key):
        raw=read_regular(self._path('outbox',key),MAX_DOC)
        require(encode(checkpoint(_strict_json(raw)))==raw,'checkpoint custody/schema mismatch')
        return raw

    def receive(self,key,raw):
        require(len(raw)<=MAX_DOC,'advisory document too large')
        expected=sha(self.read_checkpoint(key)); doc=advisory(_strict_json(raw),key,expected)
        envelope={'schema':'nrg-advisor-inbox/1','authority':'none','source_sha256':sha(raw),'advisory':doc}
        with self.locked(): self._retain(self._path('inbox',key),encode(envelope))
        return envelope

    def reconcile(self,key,source_sha256,decision,rationale):
        require(decision in ('accepted','rejected','deferred'),'invalid advisory disposition')
        with self.locked():
            raw=read_regular(self._path('inbox',key),MAX_DOC); received=_strict_json(raw)
            require(received['authority']=='none' and received['source_sha256']==source_sha256,'advisory receipt identity mismatch')
            doc={'schema':'nrg-advisor-reconciliation/1','checkpoint_id':key,'source_sha256':source_sha256,
                 'inbox_sha256':sha(raw),'authority':'none','decision':decision,'rationale':_text(rationale,'rationale')}
            self._retain(self._path('reconciled',key),encode(doc))
        return doc


def _remote_blob(transport,key):
    # Read a regular bounded blob from the exact freshly fetched commit, not a
    # potentially stale worktree or symlink. No arbitrary path is accepted.
    ref=transport._git('rev-parse',f'origin/{transport.branch}').stdout.strip()
    _pattern(ref,HEX40,'remote head')
    row=transport._git('ls-tree',ref,'--',key).stdout.strip()
    if not row: return None
    parts=row.split('\t',1)
    require(len(parts)==2 and parts[1]==key and parts[0].startswith('100644 blob '),'remote advisor record is not a regular blob')
    spec=ref+':'+key; size=int(transport._git('cat-file','-s',spec).stdout.strip())
    require(0<size<=MAX_DOC,'remote advisor record exceeds cap')
    proc=subprocess.run(['git','-C',str(transport.workdir),'cat-file','blob',spec],capture_output=True,check=True,timeout=transport.timeout)
    require(len(proc.stdout)==size,'remote advisor byte readback mismatch')
    return proc.stdout


class AdvisorSync:
    """Trusted host-only adapter; injection is used for disposable Git tests."""
    def __init__(self,store,transport=None,verify_private: Callable[[],None]|None=None,*,publish=False,receive=False):
        self.store=store; self.transport=transport; self.verify_private=verify_private
        self.publish_enabled=publish; self.receive_enabled=receive

    @classmethod
    def live(cls,store,checkout,client: GitHubReadClient,*,publish=False,receive=False):
        require(isinstance(client,GitHubReadClient) and client.identity==identity(),'pinned private repository client required')
        return cls(store,GitTransport(checkout,client.identity.remote,branch='main',timeout=10),client.verify_repository,publish=publish,receive=receive)

    def _sync(self):
        require(self.transport is not None and self.verify_private is not None,'advisor transport not configured')
        self.verify_private(); self.transport.ensure_clone(); self.transport.verify_checkout()
        self.transport.sync(); self.transport.verify_checkout()

    def flush(self,key):
        raw=self.store.read_checkpoint(key)
        if not self.publish_enabled: return {'disposition':'LOCAL_ONLY','authority':'none','checkpoint_sha256':sha(raw)}
        try:
            with self.store.locked():
                self._sync(); path='observations/'+key+'.json'
                current=_remote_blob(self.transport,path)
                if current is None:
                    self.transport.publish_bytes(path,raw,'advisor observation: '+key)
                elif current!=raw:
                    raise AdvisorError('immutable remote observation conflict')
                self._sync()
                require(_remote_blob(self.transport,path)==raw,'remote observation readback mismatch')
                receipt={'authority':'none','disposition':'PUBLISHED','checkpoint_sha256':sha(raw)}
                self.store._retain(self.store._path('published',key),encode(receipt))
            return receipt
        except Exception as exc:
            # Never include raw Git/HTTP stderr (possible private paths/secrets).
            return {'authority':'none','disposition':'LOCAL_ONLY_PENDING','checkpoint_sha256':sha(raw),'error_type':type(exc).__name__}

    def poll(self,key):
        self.store.read_checkpoint(key)
        if not self.receive_enabled: return {'disposition':'ADVICE_DISABLED','authority':'none'}
        try:
            with self.store.locked():
                self._sync(); raw=_remote_blob(self.transport,'advisories/'+key+'.json')
            if raw is None:return {'disposition':'NO_ADVICE','authority':'none'}
            return self.store.receive(key,raw)
        except Exception as exc:
            return {'disposition':'ADVICE_UNAVAILABLE_OR_REJECTED','authority':'none','error_type':type(exc).__name__}
