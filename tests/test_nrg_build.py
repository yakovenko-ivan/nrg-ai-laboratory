"""Focused tests for the candidate profile-driven NRG build backend (v2).

These tests never configure/link NRG, never invoke a real compiler, git, or
CMake, and never touch a real build root.  ``FakeProbe``/``FakeRunner`` replace
the process boundaries.  They cover plan identity binding, the fixed interface
selector table, forbidden profile inputs, no-overwrite and fresh-root creation,
timeout/cancellation/launch faults, cache/link verification, artifact
integrity, and failure receipts.

Run from the repository root:

    python -m pytest -q tests/test_nrg_build.py
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from agent_workspace import nrg_build

ENV = {"PATH": "/usr/bin", "ONEAPI_ROOT": "/opt/intel/oneapi", "LD_LIBRARY_PATH": "/opt/x/lib"}
SUNDIALS_TARGETS = (
    "SUNDIALS::cvode",
    "SUNDIALS::nvecserial",
    "SUNDIALS::fcvode_mod",
    "SUNDIALS::fnvecserial_mod",
    "SUNDIALS::fsunmatrixdense_mod",
    "SUNDIALS::fsunlinsoldense_mod",
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _exe(path: Path) -> str:
    _write(path, "#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return str(path)


def _link_exe(real: Path, link: Path) -> str:
    _exe(real)
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.exists() or link.is_symlink():
        link.unlink()
    os.symlink(real, link)
    return str(link)


def _profile(tmp_path: Path, **overrides) -> dict:
    lab = tmp_path / "LAB"
    lab.mkdir(parents=True, exist_ok=True)
    src = lab / ".local" / "NRG"
    # Actual NRG layout: the CMake selector is repository-relative
    # ``src/tests/...``, while the file lives under ``package_interface/``.
    for rel in (
        "package_interface/src/tests/classic_tests/0D_ignition_delay_campaign.f90",
        "package_interface/src/tests/classic_tests/1D_wall_flame_campaign.f90",
    ):
        _write(src / rel, "program campaign\nend program\n")
    build_parent = lab / "build"
    build_parent.mkdir(parents=True, exist_ok=True)

    deps = tmp_path / "deps"
    sundials = deps / "sundials"
    _write(sundials / "SUNDIALSConfig.cmake", "SUNDIALS 7.7.0\n" + "\n".join(SUNDIALS_TARGETS))
    _write(sundials / "SUNDIALSConfigVersion.cmake", 'set(PACKAGE_VERSION "7.7.0")')
    hdf5 = deps / "hdf5"
    _write(hdf5 / "hdf5-config.cmake", 'set(HDF5_VERSION "1.14.6")')
    cgns = deps / "cgns"
    _write(cgns / "cgns-config.cmake", 'set(CGNS_VERSION "4.5.2")\ninclude(HDF5)')

    sundials_inc = deps / "sundials" / "include"
    sundials_mod = deps / "sundials" / "fortran"
    _write(
        sundials_inc / "sundials" / "sundials_config.h",
        "/* #define SUNDIALS_DOUBLE_PRECISION 0 */\n"
        "// #define SUNDIALS_INT64_T 0\n"
        "#define SUNDIALS_DOUBLE_PRECISION 1\n"
        "#define SUNDIALS_INT64_T 1\n"
        '#define SUNDIALS_VERSION "7.7.0"\n',
    )
    for name in nrg_build.REQUIRED_SUNDIALS_MODULES:
        _write(sundials_mod / name, "fake module")
    sundials_lib = deps / "sundials" / "lib"
    for name in nrg_build.REQUIRED_SUNDIALS_ARCHIVES:
        _write(sundials_lib / name, "fake archive " + name)
    hdf5_inc = deps / "hdf5" / "include"
    _write(
        hdf5_inc / "H5public.h",
        "/* #define H5_VERS_MAJOR 9 */\n#define H5_VERS_MAJOR 1\n"
        "#define H5_VERS_MINOR 14\n#define H5_VERS_RELEASE 6\n",
    )
    hdf5_lib = deps / "hdf5" / "lib"
    _write(hdf5_lib / "libhdf5.a", "fake hdf5 archive")
    cgns_inc = deps / "cgns" / "include"
    _write(cgns_inc / "cgnslib.h", "// #define CGNS_VERSION 1\n#define CGNS_VERSION 4520\n")
    cgns_lib = deps / "cgns" / "lib"
    _write(cgns_lib / "libcgns.a", "fake cgns archive")

    profile = {
        "schema_version": 2,
        "source": {"lane": "development", "lane_root": str(lab), "root": str(src), "commit": "a" * 40},
        "build": {
            "root_parent": str(build_parent),
            "cmake": _exe(tmp_path / "bin" / "cmake"),
            "generator": "Ninja",
            "parallel_jobs": 4,
            "timeout_seconds": 1200,
            "min_free_bytes": 5 * 1024**3,
            "attempt": "01",
        },
        "compilers": {
            "ifx": {
                "fortran": _link_exe(tmp_path / "bin" / "ifx-real", tmp_path / "bin" / "ifx"),
                "c": _link_exe(tmp_path / "bin" / "gcc-real", tmp_path / "bin" / "gcc"),
                "family": "IntelLLVM",
                "fortran_version": "1.0",
                "c_version": "1.0",
            }
        },
        "options": {
            "NRG_ENABLE_OPENMP": "ON",
            "NRG_ENABLE_CVODE": "ON",
            "NRG_ENABLE_CGNS": "ON",
            "NRG_USE_SYSTEM_CGNS": "ON",
            "NRG_ENABLE_CHEMISTRY_PROFILE": "OFF",
        },
        "dependencies": {
            "SUNDIALS_DIR": str(sundials),
            "HDF5_DIR": str(hdf5),
            "cgns_DIR": str(cgns),
            "sundials_include": str(sundials_inc),
            "sundials_module": str(sundials_mod),
            "sundials_lib": str(sundials_lib),
            "hdf5_include": str(hdf5_inc),
            "hdf5_lib": str(hdf5_lib),
            "cgns_include": str(cgns_inc),
            "cgns_lib": str(cgns_lib),
            "sundials_version": "7.7.0",
            "hdf5_version": "1.14.6",
            "cgns_version": "4.5.2",
            "cgns_hdf5_static": True,
        },
    }
    for dotted, value in overrides.items():
        node = profile
        parts = dotted.split("__")
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = value
    return profile


class FakeProbe:
    def __init__(self, head: str = "a" * 40, dirty: bool = False, free: int = 20 * 1024**3, pinned=None):
        self.head = head
        self.dirty = dirty
        self.free = free
        self.pinned = pinned or {}

    def run(self, argv, timeout=60, cwd=None):
        if argv[0] == "git":
            if "rev-parse" in argv:
                return nrg_build.ProbeResult(0, self.head + "\n", "")
            if "status" in argv:
                return nrg_build.ProbeResult(0, " M src/x.f90\n" if self.dirty else "", "")
            if "ls-tree" in argv:
                selector = argv[-1]
                root = Path(argv[argv.index("-C") + 1])
                target = root / selector
                if not target.is_file():
                    return nrg_build.ProbeResult(0, "", "")
                blob = self.pinned.get(selector) or hashlib.sha1(target.read_bytes()).hexdigest()
                return nrg_build.ProbeResult(0, f"100644 blob {blob}\t{selector}\0", "")
            if "hash-object" in argv:
                target = Path(argv[-1])
                return nrg_build.ProbeResult(0, hashlib.sha1(target.read_bytes()).hexdigest() + "\n", "")
        if "--version" in argv:
            name = Path(argv[0]).name
            return nrg_build.ProbeResult(0, f"{name} version 1.0\n", "")
        return nrg_build.ProbeResult(0, "", "")

    def disk_free(self, path):
        return self.free


class FakeRunner:
    def __init__(
        self,
        fail_stage: str | None = None,
        rc: int = 1,
        timed_out: bool = False,
        cache_override: dict | None = None,
        non_executable: bool = False,
        symlink_artifact: bool = False,
        raise_at: str | None = None,
        skip_link: bool = False,
    ):
        self.calls: list[list[str]] = []
        self.timeouts: list[int] = []
        self.plan: dict = {}
        self.fail_stage = fail_stage
        self.rc = rc
        self.timed_out = timed_out
        self.cache_override = cache_override or {}
        self.non_executable = non_executable
        self.symlink_artifact = symlink_artifact
        self.raise_at = raise_at
        self.skip_link = skip_link
        self.build_root: Path | None = None

    def run(self, argv, timeout, log_path, cwd=None):
        stage = "configure" if "-S" in argv else "build"
        self.calls.append(list(argv))
        self.timeouts.append(timeout)
        self.build_root = Path(cwd) if cwd else None
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if self.raise_at == stage:
            raise OSError("injected launch failure")
        if self.fail_stage == stage:
            log_path.write_text("CMake Error: injected failure\n", encoding="utf-8")
            return nrg_build.StageResult(stage, self.rc, 0.01, log_path, timed_out=self.timed_out)
        if stage == "configure":
            entries = dict(self.plan["expected_cache"])
            entries.update(self.cache_override)
            (self.build_root / "CMakeCache.txt").write_text(
                "".join(f"{key}:STRING={value}\n" for key, value in entries.items()), encoding="utf-8"
            )
            if not self.skip_link:
                self._write_file_api()
        else:
            for rel in self.plan["expected_artifacts"]:
                target = self.build_root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if self.symlink_artifact:
                    if target.exists():
                        target.unlink()
                    os.symlink("/bin/true", target)
                    continue
                target.write_bytes(b"\x7fELF fake " + rel.encode())
                target.chmod(0o644 if self.non_executable else 0o755)
        log_path.write_text("ok\n", encoding="utf-8")
        return nrg_build.StageResult(stage, 0, 0.01, log_path)

    def _write_file_api(self) -> None:
        """Emit a real-format CMake File API codemodel reply (no link.txt)."""
        deps = self.plan["dependencies"]
        reply = self.build_root / ".cmake" / "api" / "v1" / "reply"
        reply.mkdir(parents=True, exist_ok=True)
        targets = []
        for name in self.plan["targets"]:
            if name == "computing_module":
                includes = [
                    deps["sundials_files"]["include_dir"],
                    deps["sundials_files"]["module_dir"],
                ]
                libs = [v["path"] for v in deps["sundials_files"]["archives"].values()]
                libs += [deps["hdf5_files"]["archive"]["path"], deps["cgns_files"]["archive"]["path"]]
            else:
                includes = [deps["hdf5_files"]["include_dir"]]
                libs = [deps["hdf5_files"]["archive"]["path"], deps["cgns_files"]["archive"]["path"]]
            target_file = f"target-{name}.json"
            (reply / target_file).write_text(
                json.dumps(
                    {
                        "name": name,
                        "type": "EXECUTABLE",
                        "compileGroups": [{"includes": [{"path": inc} for inc in includes]}],
                        "link": {
                            "commandFragments": [{"fragment": '"' + lib + '"', "role": "libraries"} for lib in libs]
                            + [{"fragment": "libnrg_local.a", "role": "libraries"}, {"fragment": "-lm", "role": "libraries"}]
                        },
                    }
                ),
                encoding="utf-8",
            )
            targets.append({"name": name, "jsonFile": target_file})
        (reply / "codemodel-v2-1.json").write_text(
            json.dumps({"configurations": [{"name": "Release", "targets": targets}]}), encoding="utf-8"
        )
        (reply / "index-2026.json").write_text(
            json.dumps(
                {
                    "cmake": {"generator": {"name": self.plan["generator"]}},
                    "reply": {"codemodel-v2": {"jsonFile": "codemodel-v2-1.json"}},
                }
            ),
            encoding="utf-8",
        )


def _plan(profile, probe=None, env=None):
    return nrg_build.resolve_plan(profile, "0d_ignition_delay", "ifx", probe=probe or FakeProbe(), env=ENV if env is None else env)


def _execute(profile, planned, runner, probe=None, env=None):
    return nrg_build.execute_build(
        profile,
        "0d_ignition_delay",
        planned["plan_sha256"],
        "ifx",
        probe=probe or FakeProbe(),
        runner=runner,
        env=ENV if env is None else env,
    )


def test_plan_reports_resolved_identity_and_fixed_surface(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    assert planned["can_build"], planned["blockers"]
    plan = planned["plan"]
    assert plan["selector"] == "src/tests/classic_tests/0D_ignition_delay_campaign.f90"
    assert plan["source_relative"] == "package_interface/src/tests/classic_tests/0D_ignition_delay_campaign.f90"
    assert plan["selector_info"]["path"].endswith(plan["source_relative"])
    assert plan["selector_info"]["exists"] is True
    assert plan["targets"] == ["computing_module", "package_interface"]
    assert plan["attempt"] == "01"
    assert plan["build_root"].endswith("-01")
    assert plan["source_clean"] is True
    assert plan["cmake"]["sha256"] and plan["compiler"]["sha256"] and plan["c_compiler"]["sha256"]
    assert Path(plan["compiler"]["path"]).name == "ifx-real"  # symlink resolved
    assert plan["compiler"]["requested_path"].endswith("bin/ifx")
    assert plan["environment_identity"]["sha256"]
    assert plan["dependencies"]["sundials_files"]["precision_double"] is True
    assert plan["dependencies"]["sundials_files"]["index64"] is True
    assert plan["dependencies"]["sundials_files"]["module_dir"].endswith("fortran")
    assert plan["dependencies"]["cgns_files"]["active_version_code"] == "4520"


def test_execute_requires_exact_plan_identity(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    runner = FakeRunner()
    runner.plan = planned["plan"]
    with pytest.raises(nrg_build.BuildError, match="plan identity changed"):
        nrg_build.execute_build(profile, "0d_ignition_delay", "0" * 64, "ifx", probe=FakeProbe(), runner=runner, env=ENV)
    assert runner.calls == []
    assert not Path(planned["plan"]["build_root"]).exists()

    receipt = _execute(profile, planned, runner)
    assert receipt["status"] == "succeeded"
    assert receipt["plan_sha256"] == planned["plan_sha256"]
    assert [s["stage"] for s in receipt["stages"]] == ["configure", "build"]
    assert receipt["source_post_check"]["head_ok"] is True


def test_changed_source_settings_or_dependency_mutates_plan_identity(tmp_path):
    profile = _profile(tmp_path)
    base = _plan(profile)["plan_sha256"]
    assert _plan(profile, probe=FakeProbe(head="b" * 40))["can_build"] is False
    assert _plan(profile, probe=FakeProbe(dirty=True))["can_build"] is False

    changed_options = _profile(tmp_path / "b")
    changed_options["options"]["NRG_ENABLE_OPENMP"] = "OFF"
    assert nrg_build.resolve_plan(changed_options, "0d_ignition_delay", "ifx", probe=FakeProbe(), env=ENV)["plan_sha256"] != base

    # Genuine same-path dependency mutation (not a different fixture path).
    _write(Path(profile["dependencies"]["HDF5_DIR"]) / "hdf5-config.cmake", 'set(HDF5_VERSION "1.14.6")\n# mutated')
    mutated = _plan(profile)
    assert mutated["plan_sha256"] != base
    assert mutated["plan"]["dependencies"]["HDF5_DIR"]["cmake_files"] != {}


def test_same_path_environment_mutation_invalidates_plan(tmp_path):
    profile = _profile(tmp_path)
    base = _plan(profile)
    mutated_env = dict(ENV)
    mutated_env["PATH"] = "/usr/local/bin:/usr/bin"
    mutated = _plan(profile, env=mutated_env)
    assert mutated["plan"]["environment_identity"]["sha256"] != base["plan"]["environment_identity"]["sha256"]
    assert mutated["plan_sha256"] != base["plan_sha256"]


def test_selectors_and_backends_are_closed_sets(tmp_path):
    profile = _profile(tmp_path)
    with pytest.raises(nrg_build.BuildError, match="unsupported interface"):
        nrg_build.resolve_plan(profile, "some_other.f90", "ifx", probe=FakeProbe(), env=ENV)
    with pytest.raises(nrg_build.BuildError, match="unknown backend"):
        nrg_build.resolve_plan(profile, "0d_ignition_delay", "clang", probe=FakeProbe(), env=ENV)

    one_d = nrg_build.resolve_plan(profile, "1d_wall_flame", "ifx", probe=FakeProbe(), env=ENV)
    assert one_d["plan"]["selector"] == "src/tests/classic_tests/1D_wall_flame_campaign.f90"
    assert one_d["plan"]["targets"] == ["package_interface"]


def test_profile_rejects_relative_shell_dirty_and_bundled_cgns(tmp_path):
    bad = _profile(tmp_path / "a")
    bad["build"]["cmake"] = "cmake"
    with pytest.raises(nrg_build.BuildError, match="absolute"):
        nrg_build.load_profile(_write_profile(tmp_path / "a", bad))

    bad = _profile(tmp_path / "b")
    bad["build"]["cmake"] = "/usr/bin/cmake; rm -rf /"
    with pytest.raises(nrg_build.BuildError, match="forbidden"):
        nrg_build.load_profile(_write_profile(tmp_path / "b", bad))

    bad = _profile(tmp_path / "c")
    bad["options"]["EXTRA_FLAG"] = "ON"
    with pytest.raises(nrg_build.BuildError, match="unsupported CMake option"):
        nrg_build.load_profile(_write_profile(tmp_path / "c", bad))

    bad = _profile(tmp_path / "d")
    bad["source"]["allow_dirty"] = True
    with pytest.raises(nrg_build.BuildError, match="allow_dirty"):
        nrg_build.load_profile(_write_profile(tmp_path / "d", bad))

    bad = _profile(tmp_path / "e")
    bad["options"]["NRG_USE_SYSTEM_CGNS"] = "OFF"
    with pytest.raises(nrg_build.BuildError, match="bundled CGNS"):
        nrg_build.load_profile(_write_profile(tmp_path / "e", bad))

    bad = _profile(tmp_path / "f")
    bad["source"]["root"] = str(tmp_path / "elsewhere" / "NRG")
    with pytest.raises(nrg_build.BuildError, match="lane root"):
        nrg_build.load_profile(_write_profile(tmp_path / "f", bad))


def test_selector_must_match_pinned_tree(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    assert planned["can_build"], planned["blockers"]
    selector = Path(profile["source"]["root"]) / planned["plan"]["source_relative"]
    blob = planned["plan"]["selector_info"]["blob_sha1"]
    selector.write_text("-- tampered\n", encoding="utf-8")
    tampered = nrg_build.resolve_plan(
        profile, "0d_ignition_delay", "ifx", probe=FakeProbe(pinned={planned["plan"]["source_relative"]: blob}), env=ENV
    )
    assert tampered["can_build"] is False
    assert any("does not match the pinned tree blob" in b for b in tampered["blockers"])


def test_build_root_is_derived_from_configuration_and_attempt(tmp_path):
    profile = _profile(tmp_path)
    first = _plan(profile)["plan"]["build_root"]
    same = _plan(profile)["plan"]["build_root"]
    assert first == same

    other_options = _profile(tmp_path / "b")
    other_options["options"]["NRG_ENABLE_OPENMP"] = "OFF"
    assert _plan(other_options)["plan"]["build_root"] != first

    other_env = _plan(profile, env={**ENV, "OMP_NUM_THREADS": "4"})["plan"]["build_root"]
    assert other_env != first

    other_attempt = _profile(tmp_path / "c")
    other_attempt["build"]["attempt"] = "02"
    assert _plan(other_attempt)["plan"]["build_root"] != first
    assert _plan(other_attempt)["plan"]["build_root"].endswith("-02")


def test_symlink_build_root_and_ancestor_are_rejected(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    root = Path(planned["plan"]["build_root"])
    root.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(tmp_path / "elsewhere", root)
    blocked = _plan(profile)
    assert blocked["can_build"] is False
    assert any("symlink" in b or "already exists" in b for b in blocked["blockers"])


def test_existing_root_is_never_overwritten_and_failed_roots_preserved(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    root = Path(planned["plan"]["build_root"])
    root.mkdir(parents=True)
    (root / "stale.o").write_text("old", encoding="utf-8")
    fresh = _plan(profile)
    assert fresh["can_build"] is False
    assert any("no overwrite" in b for b in fresh["blockers"])
    with pytest.raises(nrg_build.BuildError, match="identity changed|not buildable"):
        _execute(profile, fresh, FakeRunner())
    assert (root / "stale.o").read_text(encoding="utf-8") == "old"


def test_timeout_with_zero_returncode_is_rejected_and_does_not_advance(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    runner = FakeRunner(fail_stage="configure", rc=0, timed_out=True)
    runner.plan = planned["plan"]
    receipt = _execute(profile, planned, runner)
    assert receipt["status"] == "failed"
    assert receipt["failure"]["stage"] == "configure"
    assert receipt["failure"]["outcome"] == "TIMEOUT"
    assert len(runner.calls) == 1  # build never starts


def test_launch_exception_produces_durable_receipt(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    runner = FakeRunner(raise_at="configure")
    receipt = _execute(profile, planned, runner)
    assert receipt["status"] == "failed"
    assert receipt["status"] == "failed"
    assert receipt["failure"]["stage"] == "configure"
    assert receipt["failure"]["outcome"] == "LAUNCH_ERROR"
    assert "injected launch failure" in receipt["failure"]["first_error"]


def test_cache_mismatch_fails_before_build(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    runner = FakeRunner(cache_override={"CMAKE_Fortran_COMPILER": "/usr/bin/gfortran"})
    runner.plan = planned["plan"]
    receipt = _execute(profile, planned, runner)
    assert receipt["status"] == "failed"
    assert receipt["failure"]["stage"] == "configure_verify"
    assert "CMAKE_Fortran_COMPILER" in receipt["failure"]["first_error"]
    assert len(runner.calls) == 1


def test_missing_file_api_evidence_is_a_failure(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    runner = FakeRunner(skip_link=True)
    runner.plan = planned["plan"]
    receipt = _execute(profile, planned, runner)
    assert receipt["status"] == "failed"
    assert receipt["failure"]["stage"] == "configure_verify"
    assert receipt["failure"]["outcome"] == "FILE_API_MISMATCH"
    assert receipt["artifacts"] == {}


def test_non_executable_and_symlink_artifacts_are_rejected(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    runner = FakeRunner(non_executable=True)
    runner.plan = planned["plan"]
    receipt = _execute(profile, planned, runner)
    assert receipt["status"] == "failed"
    assert receipt["failure"]["stage"] == "artifact_verify"
    assert "not executable" in receipt["failure"]["first_error"]

    profile2 = _profile(tmp_path / "b")
    planned2 = _plan(profile2)
    runner2 = FakeRunner(symlink_artifact=True)
    runner2.plan = planned2["plan"]
    receipt2 = _execute(profile2, planned2, runner2)
    assert receipt2["status"] == "failed"
    assert "symlink" in receipt2["failure"]["first_error"]


def test_success_receipt_records_artifacts_cache_source_and_environment(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    runner = FakeRunner()
    runner.plan = planned["plan"]
    receipt = _execute(profile, planned, runner)
    assert receipt["status"] == "succeeded"
    artifact = receipt["artifacts"]["bin/Release/computing_module"]
    assert artifact["path"] == str(Path(planned["plan"]["build_root"]) / "bin/Release/computing_module")
    assert artifact["sha256"] == nrg_build.sha256_file(Path(artifact["path"]))
    assert receipt["cmake_cache"]["CMAKE_Fortran_COMPILER"] == planned["plan"]["compiler"]["path"]
    assert receipt["checks"][0]["check"] == "configure_cache" and receipt["checks"][0]["ok"] is True
    assert receipt["checks"][1]["check"] == "file_api_codemodel" and receipt["checks"][1]["ok"] is True
    assert receipt["checks"][1]["evidence"]["targets"]["computing_module"]["relative_libraries"] == ["libnrg_local.a"]
    assert receipt["plan"]["environment_identity"]["sha256"] == planned["plan"]["environment_identity"]["sha256"]
    assert receipt["source_post_check"]["selector_ok"] is True


def test_duration_contract_reserves_cleanup_and_rejects_oversize(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    runner = FakeRunner()
    runner.plan = planned["plan"]
    _execute(profile, planned, runner)
    assert runner.timeouts[0] <= plan_timeout(planned) - nrg_build.STAGE_SHUTDOWN_RESERVE_S

    oversized = _profile(tmp_path / "oversize")
    oversized["build"]["timeout_seconds"] = nrg_build.MAX_DURATION_S + 1
    with pytest.raises(nrg_build.BuildError, match="timeout_seconds"):
        nrg_build.load_profile(_write_profile(tmp_path / "oversize", oversized))


def test_commented_abi_macros_are_ignored(tmp_path):
    profile = _profile(tmp_path)
    header = Path(profile["dependencies"]["sundials_include"]) / "sundials" / "sundials_config.h"
    header.write_text(
        "// #define SUNDIALS_DOUBLE_PRECISION 1\n"
        "#define SUNDIALS_DOUBLE_PRECISION 0\n"
        "#define SUNDIALS_INT64_T 1\n"
        '#define SUNDIALS_VERSION "7.7.0"\n',
        encoding="utf-8",
    )
    planned = _plan(profile)
    assert planned["can_build"] is False
    assert any("DOUBLE_PRECISION" in b for b in planned["blockers"])


def test_compiler_versions_are_per_tool_and_symlinks_resolved(tmp_path):
    profile = _profile(tmp_path)
    planned = _plan(profile)
    assert planned["plan"]["compiler"]["path"].endswith("ifx-real")
    assert planned["plan"]["c_compiler"]["path"].endswith("gcc-real")
    assert Path(planned["plan"]["compiler"]["requested_path"]).is_symlink()

    bad = _profile(tmp_path / "b")
    bad["compilers"]["ifx"]["c_version"] = "9.9"
    blocked = _plan(bad)
    assert blocked["can_build"] is False
    assert any("compilers.c" in b for b in blocked["blockers"])


def test_runner_timeout_cleans_process_group(tmp_path):
    runner = nrg_build.SubprocessRunner({})
    result = runner.run(["/bin/sh", "-c", "sleep 30"], timeout=1, log_path=tmp_path / "stage.log")
    assert result.timed_out is True
    assert result.rc != 0
    assert result.cleanup_failed is False
    assert result.descendants_unresolved is False
    assert "timed_out: True" in (tmp_path / "stage.log").read_text(encoding="utf-8")


def plan_timeout(planned):
    return planned["plan"]["timeout_seconds"]


def _write_profile(tmp: Path, profile: dict) -> Path:
    tmp.mkdir(parents=True, exist_ok=True)
    path = tmp / "profile.toml"
    path.write_text(_to_toml(profile), encoding="utf-8")
    return path


def _to_toml(profile: dict) -> str:
    lines: list[str] = []

    def emit(prefix: str, table: dict) -> None:
        scalars = {k: v for k, v in table.items() if not isinstance(v, dict)}
        nested = {k: v for k, v in table.items() if isinstance(v, dict)}
        for key, value in scalars.items():
            if isinstance(value, bool):
                rendered = "true" if value else "false"
            elif isinstance(value, int):
                rendered = str(value)
            elif isinstance(value, list):
                rendered = "[" + ", ".join(f'"{v}"' for v in value) + "]"
            else:
                rendered = json.dumps(value)
            lines.append(f"{key} = {rendered}")
        for key, value in nested.items():
            header = f"{prefix}{key}"
            lines.append(f"[{header}]")
            emit(header + ".", value)

    emit("", profile)
    return "\n".join(lines) + "\n"


def test_profile_roundtrip_through_toml(tmp_path):
    profile = _profile(tmp_path)
    loaded = nrg_build.load_profile(_write_profile(tmp_path / "roundtrip", profile))
    assert loaded["source"]["lane"] == "development"
    assert loaded["dependencies"]["cgns_hdf5_static"] is True
    assert loaded["build"]["attempt"] == "01"


@pytest.mark.parametrize("mode, object_type, allowed", [
    ("100644", "blob", True),
    ("100755", "blob", True),  # real NRG selector at f242e4e9
    ("120000", "blob", False),
    ("160000", "commit", False),
    ("040000", "tree", False),
])
def test_selector_git_regular_file_modes(tmp_path, mode, object_type, allowed):
    class ModeProbe(FakeProbe):
        def run(self, argv, timeout=60, cwd=None):
            result = super().run(argv, timeout=timeout, cwd=cwd)
            if argv[0] == "git" and "ls-tree" in argv:
                return nrg_build.ProbeResult(
                    result.rc,
                    result.out.replace("100644 blob ", f"{mode} {object_type} ", 1),
                    result.err,
                )
            return result

    planned = _plan(_profile(tmp_path), probe=ModeProbe())
    assert planned["can_build"] is allowed, planned["blockers"]
    if not allowed:
        assert any("selector is not a regular blob" in b for b in planned["blockers"])
