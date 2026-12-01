"""Reusable application-neutral scientific mission supervisor (A1.3).

One supervisor, typed declarative mission specs, qualified operation
adapters (NRG prepare/run/validate; bounded reference/analysis initially
Cantera), fresh attempt identity, single-owner lock, explicit stop/status,
first-fault gate, no implicit retries, cumulative persisted budget with
seal reserve, hard process-tree deadlines including shutdown, actual byte
accounting, inheritance by raw-byte hashes, strict-no-overwrite staging,
archive sealing with per-member raw-byte hashes and independent readback.

Forecasts are always separate from hard limits; polling-based byte checks
are recorded as operational monitoring, never as a strict quota claim.
"""

__version__ = "1.0.0"

MISSION_SPEC_SCHEMA = "nrg-mission/1"
