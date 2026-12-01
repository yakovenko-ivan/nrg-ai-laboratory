#!/usr/bin/env python3
"""Opt-in incremental bounded-history reader for NRG 0D LAB monitoring.

No CFD actions or independent scientific evaluator are defined here.
The scientific evaluator is the original nrg_analysis.quasistationary_core.evaluate().

Reader contract:
- byte-offset append-only scanning with line framing (complete newline-terminated rows)
- original first state + full 100-us rolling window + one predecessor
- O(new bytes) ingestion and O(window rows * species) evaluation
- max sample density/line lengths/poll byte limits fail closed
- no positive quasistationarity verdict with unconsumed bytes or partial line
- strict inode/size/setup file identity; full-history finiteness/monotonicity remembered

Reader state is per-active-case and is not checkpointed. Restart of the LAB runner
requires a fresh monitor instance with full bounded-increment replay before verdict.
The lifecycle and graceful-STOP policy belong to campaign_runner.py.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import hashlib
import math
import os
import re
import time
from pathlib import Path

from nrg_analysis import quasistationary_core as core


class MonitorStop(RuntimeError):
    """Nonrecoverable monitoring/custody fault. STOP rather than silently rescan."""


@dataclass(frozen=True)
class Snapshot:
    result: core.CoreResult | None
    caught_up: bool
    pending_partial_line: bool
    backlog_bytes: int
    ingested_bytes: int
    total_numeric_rows: int
    retained_numeric_rows: int
    maximum_retained_numeric_rows: int
    source_offset: int


class IncrementalQuasistationarityMonitor:
    """Read-only streaming acquisition layer; invoke once per monitor check.

    Rollback/restart, file rewrite/replace and process handoff are intentionally
    unsupported in this prototype, and fail closed. Start a new validated attempt.
    """
    def __init__(self, case: str | Path, profile: core.CoreProfile,
                 *, max_window_rows: int = 8192,
                 max_line_bytes: int = 65536,
                 max_bytes_per_poll: int = 8 * 1024 * 1024,
                 chunk_bytes: int = 64 * 1024):
        self.case = Path(case).resolve(strict=True)
        self.profile = profile
        self.profile.validate()
        self.history_path = self.case / self.profile.history_file
        if self.history_path.is_symlink():
            raise MonitorStop('history path is a symlink')
        self.units, fields = core._find_postprocessor_setup(self.case, self.history_path.name)
        if self.units not in core.TIME_FACTORS:
            raise MonitorStop('unsupported output time units')
        self.factor = core.TIME_FACTORS[self.units]
        self.setup_files = sorted((self.case / 'task_setup').glob('post_processor*.inf'))
        if not self.setup_files:
            raise MonitorStop('postprocessor setup files missing')
        if any(p.is_symlink() for p in self.setup_files):
            raise MonitorStop('postprocessor setup is a symlink')
        self.setup_original = {str(p): p.read_bytes() for p in self.setup_files}
        self.setup_pins = {name: hashlib.sha256(data).hexdigest()
                           for name, data in self.setup_original.items()}
        self.fields = tuple(fields)
        if len({f.casefold() for f in fields}) != len(fields):
            raise MonitorStop('duplicate observable fields')
        self.index_by_field = {f.casefold(): i for i, f in enumerate(fields)}
        for name in ('temperature', 'pressure', 'density'):
            if name not in self.index_by_field:
                raise MonitorStop(f'missing observable: {name}')
        self.species = tuple(s for f in fields if (s := core._species_from_field(f)) is not None)
        if len({s.casefold() for s in self.species}) != len(self.species):
            raise MonitorStop('duplicate species names')
        if not self.species:
            raise MonitorStop('species channels missing')
        self.species_field_indices = tuple(self.index_by_field[
            f'specie_mass_fraction({s})'.casefold()] for s in self.species)
        self.max_window_rows = int(max_window_rows)
        self.max_line_bytes = int(max_line_bytes)
        self.max_bytes_per_poll = int(max_bytes_per_poll)
        self.chunk_bytes = int(chunk_bytes)
        if (self.max_window_rows < 2 or self.max_line_bytes < 256
                or self.max_bytes_per_poll < self.max_line_bytes
                or self.chunk_bytes < 256):
            raise ValueError('invalid resource bounds')
        self.identity: tuple[int,int] | None = None
        self.offset = 0
        self.line_number = 0
        self.data_started = False
        self.pending = b''
        self.width: int | None = None
        self.dimensions: int | None = None
        self.op_columns: tuple[int, ...] | None = None
        self.first: tuple[float,float,float,float,tuple[float,...]] | None = None
        self.window: deque[tuple[float,float,float,float,tuple[float,...]]] = deque()
        self.count = 0
        self.last_time: float | None = None
        self.max_rows_seen = 0

    @staticmethod
    def _sha(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    # NRG appends this *exact* namelist block after finalizing output. The
    # original setup bytes remain immutable; unrelated appends/edits STOP.
    _COUNTER_APPEND = re.compile(
        rb'[ \t]*&PPROC_OUTPUT_COUNTER[ \t]*\r?\n'
        rb'[ \t]*OUTPUT_COUNTER[ \t]*=[ \t]*([1-9][0-9]*)[ \t]*\r?\n'
        rb'[ \t]*/[ \t]*\r?\n'
    )

    def _verify_setup(self) -> dict[str, int]:
        if sorted((self.case / 'task_setup').glob('post_processor*.inf')) != self.setup_files:
            raise MonitorStop('postprocessor setup file inventory changed')
        counters: dict[str, int] = {}
        for pstr, digest in self.setup_pins.items():
            p = Path(pstr)
            if p.is_symlink() or not p.is_file():
                raise MonitorStop(f'postprocessor setup changed: {p}')
            actual = p.read_bytes()
            if hashlib.sha256(actual).hexdigest() == digest:
                continue
            original = self.setup_original[pstr]
            if not actual.startswith(original):
                raise MonitorStop(f'postprocessor setup changed: {p}')
            appended = actual[len(original):]
            match = self._COUNTER_APPEND.fullmatch(appended)
            if match is None:
                raise MonitorStop(f'postprocessor setup changed beyond NRG counter: {p}')
            counters[pstr] = int(match.group(1))
        return counters

    def reconcile_after_exit(self, *, max_final_bytes: int = 32 * 1024 * 1024,
                             max_final_polls: int = 16,
                             max_final_wall_s: float = 15.0) -> Snapshot:
        """Validate final EOF without rescanning bytes already consumed.

        Called only after the NRG child has exited and its file handles are closed.
        The result is diagnostic: it must NOT retroactively trigger a stop.
        """
        if max_final_bytes < 1 or max_final_polls < 1 or max_final_wall_s <= 0:
            raise ValueError('invalid final reconciliation bounds')
        started = time.monotonic()
        consumed = 0
        for _ in range(max_final_polls):
            if time.monotonic() - started >= max_final_wall_s:
                raise MonitorStop('final-history reconciliation wall limit exceeded')
            snapshot = self.poll()
            consumed += snapshot.ingested_bytes
            if consumed > max_final_bytes:
                raise MonitorStop('final-history reconciliation byte cap exceeded')
            if snapshot.caught_up:
                if snapshot.result is None or snapshot.total_numeric_rows < 2:
                    raise MonitorStop('missing or insufficient final-history records')
                counters = self._verify_setup()
                if counters and any(value != snapshot.total_numeric_rows
                                    for value in counters.values()):
                    raise MonitorStop('NRG output counter differs from final history row count')
                return snapshot
            if snapshot.pending_partial_line and snapshot.backlog_bytes == 0:
                raise MonitorStop('incomplete final-history line after NRG exit')
            if snapshot.ingested_bytes == 0:
                raise MonitorStop('missing final history or no progress at EOF')
        raise MonitorStop('final-history reconciliation poll cap exceeded')

    def _consume_line(self, raw: bytes) -> None:
        self.line_number += 1
        if len(raw) > self.max_line_bytes:
            raise MonitorStop(f'line cap exceeded at {self.line_number}')
        try:
            line = raw.rstrip(b'\r').decode('utf-8', errors='strict')
        except UnicodeError as exc:
            raise MonitorStop(f'invalid text encoding at {self.line_number}') from exc
        if not line.strip():
            return
        if core._is_metadata_line(line):
            if self.data_started:
                raise MonitorStop(f'metadata after numeric data at line {self.line_number}')
            return
        try:
            row = core._parse_numeric_row(line, self.history_path, self.line_number)
        except ValueError as exc:
            raise MonitorStop(f'complete malformed row at line {self.line_number}: {exc}') from exc
        if self.width is None:
            self.width = len(row)
            self.dimensions = self.width - 1 - len(self.fields)
            if self.dimensions not in (1, 2, 3):
                raise MonitorStop(f'invalid dimensionality: {self.dimensions}')
            self.op_columns = tuple(1 if i == 0 else 1 + self.dimensions + i
                                    for i in range(len(self.fields)))
        if len(row) != self.width:
            raise MonitorStop(f'inconsistent record width at line {self.line_number}: '
                              f'{len(row)} != {self.width}')
        self.data_started = True
        assert self.op_columns is not None
        def get(name: str) -> float:
            return row[self.op_columns[self.index_by_field[name]]]
        t = row[0] * self.factor
        T, p, rho = (get(s) for s in ('temperature', 'pressure', 'density'))
        ys = tuple(row[self.op_columns[i]] for i in self.species_field_indices)
        if not all(math.isfinite(x) for x in (t,T,p,rho,*ys)):
            raise MonitorStop(f'nonfinite time/T/p/rho/Y at line {self.line_number}')
        if self.last_time is not None and t <= self.last_time:
            raise MonitorStop(f'time not strictly increasing at line {self.line_number}')
        snapshot = (t,T,p,rho,ys)
        if self.first is None:
            self.first = snapshot
        self.last_time = t
        self.count += 1
        self.window.append(snapshot)
        target = t - self.profile.window_duration_s
        # Exactly retain the last row <= target and all rows after it.
        # This reproduces bisect_right(times, target)-1 in the canonical core.
        while len(self.window) > 1 and self.window[1][0] <= target:
            self.window.popleft()
        if len(self.window) > self.max_window_rows:
            raise MonitorStop(f'window row cap {self.max_window_rows} exceeded; '
                              'increase bound only after review of physical output cadence')
        self.max_rows_seen = max(self.max_rows_seen, len(self.window))

    def ingest_complete_bytes(self, data: bytes) -> None:
        """Feed appended bytes, retaining at most one short unfinished line.

        Useful for deterministic replay. For real files use poll().
        """
        buffer = self.pending + data
        parts = buffer.split(b'\n')
        self.pending = parts.pop()
        if len(self.pending) > self.max_line_bytes:
            raise MonitorStop('unfinished line cap exceeded')
        for raw_line in parts:
            self._consume_line(raw_line)

    def evaluate_latest(self) -> core.CoreResult:
        if not self.count:
            return core._empty_result(self.profile, 'insufficient_history',
                                      'history contains fewer than two samples', 0, None)
        rows = list(self.window)
        assert self.first is not None
        if self.first is not rows[0]:
            rows.insert(0, self.first)
        times = tuple(x[0] for x in rows)
        vals = dict(time_s=times,
                    temperature_K=tuple(x[1] for x in rows),
                    pressure_Pa=tuple(x[2] for x in rows),
                    density_kg_m3=tuple(x[3] for x in rows),
                    species_names=self.species,
                    species_series={name: tuple(x[4][j] for x in rows)
                                    for j,name in enumerate(self.species)})
        result = core.evaluate(profile=self.profile, **vals)
        return replace(result, history_rows=self.count)

    def poll(self) -> Snapshot:
        """Read bounded new bytes; never declare a product state with backlog/partial."""
        self._verify_setup()
        if self.history_path.is_symlink():
            raise MonitorStop('history path changed to symlink')
        if not self.history_path.is_file():
            if self.identity is not None:
                raise MonitorStop(f'history disappeared after monitoring began: {self.history_path}')
            return Snapshot(result=None, caught_up=False, pending_partial_line=False,
                            backlog_bytes=0, ingested_bytes=0, total_numeric_rows=0,
                            retained_numeric_rows=0, maximum_retained_numeric_rows=0,
                            source_offset=0)
        stat = self.history_path.stat()
        identity = (stat.st_dev, stat.st_ino)
        if self.identity is None:
            self.identity = identity
        if self.identity != identity or stat.st_size < self.offset:
            raise MonitorStop('history inode changed or file truncated')
        want = min(stat.st_size - self.offset, self.max_bytes_per_poll)
        read_total = 0
        with self.history_path.open('rb') as fh:
            fh.seek(self.offset)
            while read_total < want:
                data = fh.read(min(self.chunk_bytes, want-read_total))
                if not data:
                    raise MonitorStop('unexpected EOF while reading snapshotted history')
                self.ingest_complete_bytes(data)
                read_total += len(data)
        self.offset += read_total
        now = self.history_path.stat()
        if self.history_path.is_symlink() or (now.st_dev, now.st_ino) != self.identity or now.st_size < self.offset:
            raise MonitorStop('history replaced/truncated during read')
        backlog = max(0, now.st_size-self.offset)
        caught_up = backlog == 0 and not self.pending
        return Snapshot(result=self.evaluate_latest() if caught_up else None,
                        caught_up=caught_up, pending_partial_line=bool(self.pending),
                        backlog_bytes=backlog, ingested_bytes=read_total,
                        total_numeric_rows=self.count,
                        retained_numeric_rows=len(self.window),
                        maximum_retained_numeric_rows=self.max_rows_seen,
                        source_offset=self.offset)
