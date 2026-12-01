"""A1.3 supervisor contract tests, part 1: spec/grant/pins validation,
native-vs-saved endpoint semantics, archive sealing/readback and
inheritance-by-raw-byte-hash. Disposable fixtures only.
"""

from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path

import pytest

from nrg_mission import MISSION_SPEC_SCHEMA
from nrg_mission.archive import ArchiveError, inherit_member, seal_archive, \
    verify_archive
from nrg_mission.nrg_adapter import CaseError, check_saved_endpoint, \
    parse_history
from nrg_mission.spec import GrantError, SpecError, check_pins, \
    validate_grant, validate_spec


def make_limits(**overrides) -> dict:
    limits = {
        "mission_wall_s": 600.0,
        "child_external_s": 30.0,
        "child_grace_s": 2.0,
        "reference_external_s": 30.0,
        "stage_bytes_cap": 64 * 1024 * 1024,
        "combined_bytes_cap": 128 * 1024 * 1024,
        "min_free_bytes": 1024 * 1024,
        "poll_interval_s": 0.1,
        "seal_reserve_s": 5.0,
    }
    limits.update(overrides)
    return limits


def make_spec(tmp_path: Path, **overrides) -> dict:
    spec = {
        "schema": MISSION_SPEC_SCHEMA,
        "mission_id": "test-mission",
        "grant_sha256": "0" * 64,
        "pins": {
            "computing_module": {"path": str(tmp_path / "cm"), "sha256": "0" * 64},
            "interface": {"path": str(tmp_path / "iface"), "sha256": "0" * 64},
        },
        "roots": {
            "stage_dir": str(tmp_path / "stage"),
            "archive_dir": str(tmp_path / "archive"),
        },
        "limits": make_limits(),
        "forecast": {"payload_bytes_forecast": 1000, "wall_s_forecast": 60},
        "cases": [
            {
                "case_id": "c1",
                "namelist": str(tmp_path / "c1.nml"),
                "expected": {"final_time_s": 5e-5, "cadence_s": 1e-5},
            }
        ],
        "inheritance": [],
    }
    spec.update(overrides)
    return spec


def write_grant(tmp_path: Path, **overrides) -> Path:
    grant = {"issued_at": time.time() - 10,
             "expires_at": time.time() + 3600,
             "scope": "engineering-test"}
    grant.update(overrides)
    path = tmp_path / "mission_grant.json"
    path.write_text(json.dumps(grant))
    return path


# -- spec validation --------------------------------------------------------


def test_malformed_specs_rejected(tmp_path):
    with pytest.raises(SpecError):
        validate_spec({})
    with pytest.raises(SpecError, match="schema"):
        validate_spec(make_spec(tmp_path, schema="wrong"))
    with pytest.raises(SpecError, match="unknown spec fields"):
        validate_spec(make_spec(tmp_path, command="rm -rf /"))
    with pytest.raises(SpecError, match="duplicate case_id"):
        spec = make_spec(tmp_path)
        spec["cases"].append(dict(spec["cases"][0]))
        validate_spec(spec)
    with pytest.raises(SpecError, match="seal reserve"):
        validate_spec(make_spec(tmp_path, limits=make_limits(
            mission_wall_s=1.0, seal_reserve_s=10.0)))
    # Grace must fit inside the child deadline.
    with pytest.raises(SpecError, match="grace"):
        validate_spec(make_spec(tmp_path, limits=make_limits(
            child_external_s=2.0, child_grace_s=5.0)))


# -- grant validation --------------------------------------------------------


def test_grant_stale_expired_missing_hash_mismatch(tmp_path):
    grant = write_grant(tmp_path)
    good = validate_grant(grant, _sha(grant))
    assert good["scope"] == "engineering-test"
    with pytest.raises(GrantError, match="missing"):
        validate_grant(tmp_path / "nope.json", "0" * 64)
    with pytest.raises(GrantError, match="hash mismatch"):
        validate_grant(grant, "1" * 64)
    expired = write_grant(tmp_path, expires_at=time.time() - 1)
    with pytest.raises(GrantError, match="expired"):
        validate_grant(expired, _sha(expired))


def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


# -- pin verification (wrong hash/binary/inputs) -------------------------------


def test_pins_wrong_binary_hash_stops_before_launch(tmp_path):
    cm = tmp_path / "cm"
    cm.write_text("#!/bin/sh\n:")
    spec = make_spec(tmp_path)
    spec["pins"]["computing_module"]["sha256"] = _sha(cm)
    iface = tmp_path / "iface"
    iface.write_text("#!/bin/sh\n:")
    spec["pins"]["interface"]["sha256"] = "f" * 64  # wrong hash
    with pytest.raises(SpecError, match="hash mismatch"):
        check_pins(spec)


def test_pins_missing_binary_stops_before_launch(tmp_path):
    spec = make_spec(tmp_path)  # binaries do not exist
    with pytest.raises(SpecError, match="missing"):
        check_pins(spec)


def test_input_hash_mismatch_stops_before_launch(tmp_path):
    cm = tmp_path / "cm"
    cm.write_text("#!/bin/sh\n:")
    iface = tmp_path / "iface"
    iface.write_text("#!/bin/sh\n:")
    nml = tmp_path / "c1.nml"
    nml.write_text("&case_config /\n")
    spec = make_spec(tmp_path)
    spec["pins"]["computing_module"]["sha256"] = _sha(cm)
    spec["pins"]["interface"]["sha256"] = _sha(iface)
    spec["pins"]["input_hashes"] = {str(nml): "0" * 64}
    with pytest.raises(SpecError, match="input .* mismatch"):
        check_pins(spec)


# -- native-vs-saved endpoint semantics ------------------------------------------


def write_history(path: Path, times_us: list[float]) -> None:
    header = (
        "NRG post-processor output\n"
        "temperature_transducer\n"
    )
    lines = [header]
    for t_us in times_us:
        vals = [t_us, 300.0, 0.0, 101325.0, 0.9] + [0.05] * 11
        vals[5] = 0.99  # H2
        # Normalize the 11 species columns so sumY == 1
        ys = [0.09 for _ in range(10)] + [0.1]
        row = vals[:5] + ys
        lines.append(" ".join(f"{v:.8e}" for v in row) + "\n")
    path.write_text("".join(lines))


def test_saved_tail_within_cadence_is_ordinary():
    # The historical r2 STOP case: native final 4 ms, saved tail
    # 3.99981 ms, cadence 0.2 us -> ordinary tail, not premature.
    history = {"last_time_s": 3.99981e-3}
    result = check_saved_endpoint(
        history, native_final_time_s=4.0e-3, cadence_s=2e-7
    )
    assert result["verdict"] == "SAVED_ENDPOINT_WITHIN_CADENCE"


def test_premature_native_termination_is_terminal():
    history = {"last_time_s": 1.0e-3}
    with pytest.raises(CaseError, match="premature native termination"):
        check_saved_endpoint(
            history, native_final_time_s=4.0e-3, cadence_s=2e-7
        )


def test_parse_history_rejects_bad_rows(tmp_path):
    path = tmp_path / "reactor_history.dat"
    write_history(path, [0.0, 10.0, 10.0])  # duplicate time
    with pytest.raises(CaseError, match="strictly increasing"):
        parse_history(path)
    bad = tmp_path / "bad.dat"
    bad.write_text("wrong header\nwrong\n")
    with pytest.raises(CaseError, match="header"):
        parse_history(bad)


# -- archive sealing and readback -------------------------------------------------


def test_archive_seal_readback_and_tamper_detection(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "a.dat").write_bytes(b"alpha")
    (stage / "b.dat").write_bytes(b"beta" * 100)
    archive = tmp_path / "arch" / "m.zip"
    receipt = seal_archive(
        members=[("a.dat", stage / "a.dat"), ("b.dat", stage / "b.dat")],
        archive_path=archive,
        case_records={"c1": {"status": "completed"}},
    )
    assert receipt["archive_sha256"]
    assert receipt["manifest"]["a.dat"]["sha256"] == _sha(stage / "a.dat")
    # Independent readback passes.
    verify_archive(archive)
    # No overwrite, ever.
    with pytest.raises(ArchiveError, match="refusing to overwrite"):
        seal_archive(
            members=[("a.dat", stage / "a.dat")],
            archive_path=archive,
            case_records={},
        )
    # Tampering with a member is detected on readback.
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
    data = bytearray(archive.read_bytes())
    # Corrupt some stored bytes (inside the second member's data).
    data[len(data) // 2] ^= 0xFF
    archive.write_bytes(bytes(data))
    with pytest.raises(ArchiveError):
        verify_archive(archive)


def test_archive_failure_preserves_truthful_partial(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "a.dat").write_bytes(b"x")
    # Sealing into a file that cannot be created must raise, not fake it.
    blocked = tmp_path / "arch"
    blocked.write_text("not a directory")  # blocks archive creation
    with pytest.raises((ArchiveError, OSError)):
        seal_archive(
            members=[("a.dat", stage / "a.dat")],
            archive_path=blocked / "m.zip",
            case_records={},
        )
    assert (stage / "a.dat").exists()  # stage preserved


def test_inheritance_by_raw_byte_hash(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "hist.dat").write_bytes(b"history-bytes")
    archive = tmp_path / "src.zip"
    receipt = seal_archive(
        members=[("hist.dat", stage / "hist.dat")],
        archive_path=archive,
        case_records={},
    )
    record = inherit_member(
        archive_path=archive,
        member="hist.dat",
        raw_sha256=receipt["manifest"]["hist.dat"]["sha256"],
    )
    assert record["verdict"] == "INHERITED_VERIFIED"
    # Mismatched expected hash holds the dependent work.
    with pytest.raises(ArchiveError, match="hash mismatch"):
        inherit_member(
            archive_path=archive,
            member="hist.dat",
            raw_sha256="0" * 64,
        )
    with pytest.raises(ArchiveError, match="member missing"):
        inherit_member(
            archive_path=archive, member="nope.dat", raw_sha256="0" * 64
        )
