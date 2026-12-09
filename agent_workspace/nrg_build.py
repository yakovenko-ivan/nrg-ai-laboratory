"""Profile-driven NRG CMake build backend (candidate v2).

Purpose
-------
Give ordinary Pi a small, reusable way to request an *operator-profiled* NRG
CMake build for the existing 0D campaign interface (``computing_module`` plus
``package_interface``) without accepting any free-form command, source path,
environment, executable or CMake flag string from the agent.

The agent may choose only:

* a supported interface key (``0d_ignition_delay`` or ``1d_wall_flame``),
* an optional backend key naming one compiler declared by the operator profile.

Everything else (lane, roots, pinned commit, compiler, dependency paths,
generator, attempt id, limits) comes from an operator-owned local profile
selected out of band.  The profile is the operator's explicit build
authorization; this module is not an authenticated sandbox and the direct CLI
is operator-controlled.

Design rules honoured here
--------------------------
* Absolute argv, ``shell=False``, fixed environment allowlist, no network, no
  install, no package manager, no historical build cache, no FetchContent.
* The build root is derived from interface + source pin + stable configuration
  digest + operator attempt id, must be strictly absent, and is created
  atomically.  Failed roots are preserved; nothing is ever overwritten or
  deleted.
* Plan identity is a SHA-256 over the resolved plan (lane/roots, source commit
  and selector tree/blob identity, tool executable paths and hashes,
  dependency config/lib/header/module hashes, environment identity, options,
  argv, targets, artifacts, limits, attempt).  Execution re-resolves the plan
  and refuses a changed identity.
* Static preflight proves presence/shape of installed packages only.  Actual
  CMake target selection is verified from ``CMakeCache.txt`` after configure
  (before build), and resolved link provenance from the CMake File API before build.
* A timed-out stage is a failure even if the child returned rc=0.  Every stage
  has a bounded wait, a log streamed to disk, and a durable receipt (success
  or failure) with stage/rc/first error/partial evidence.  Launch exceptions
  and cancellation also produce a failure receipt.  There is no retry and no
  silent fallback.
* The module never selects a runtime.

Process bounds are cooperative: a same-user child process group is terminated
(SIGTERM, then SIGKILL) on timeout or cancellation.  This is a
process-group/time limit, not an OS sandbox, and bridge cancellation is not
claimed to be hard cancellation.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PLAN_SCHEMA = "nrg-build-plan/2"
RECEIPT_SCHEMA = "nrg-build-receipt/2"

# Bridge timeout is 1800 s (index.ts BUILD_TIMEOUT_MS).  A build command must
# finish its own teardown before that fires.
BRIDGE_TIMEOUT_S = 1800
CLEANUP_RESERVE_S = 120
MAX_DURATION_S = BRIDGE_TIMEOUT_S - CLEANUP_RESERVE_S

# Reserved inside the cumulative deadline for process-group shutdown and
# receipt writing, so a stage can never consume the whole budget.
STAGE_SHUTDOWN_RESERVE_S = 60

SUPPORTED_INTERFACES: dict[str, dict[str, Any]] = {
    "0d_ignition_delay": {
        "selector": "src/tests/classic_tests/0D_ignition_delay_campaign.f90",
        "source_rel": "package_interface/src/tests/classic_tests/0D_ignition_delay_campaign.f90",
        "targets": ("computing_module", "package_interface"),
        "artifacts": (
            "bin/Release/computing_module",
            "bin/Release/package_interface_0D_ignition_delay_campaign",
        ),
    },
    "1d_wall_flame": {
        "selector": "src/tests/classic_tests/1D_wall_flame_campaign.f90",
        "source_rel": "package_interface/src/tests/classic_tests/1D_wall_flame_campaign.f90",
        "targets": ("package_interface",),
        "artifacts": ("bin/Release/package_interface_1D_wall_flame_campaign",),
    },
}

# Fixed requirements from computing_module/CMakeLists.txt.  These are imported
# target names resolved by CMake during configure; their literal spelling need
# not appear in exported config text and is not used as a blocking text search.
REQUIRED_SUNDIALS_TARGETS = (
    "SUNDIALS::cvode",
    "SUNDIALS::nvecserial",
    "SUNDIALS::fcvode_mod",
    "SUNDIALS::fnvecserial_mod",
    "SUNDIALS::fsunmatrixdense_mod",
    "SUNDIALS::fsunlinsoldense_mod",
)
REQUIRED_SUNDIALS_ARCHIVES = (
    "libsundials_cvode.a",
    "libsundials_nvecserial.a",
    "libsundials_sunmatrixdense.a",
    "libsundials_sunlinsoldense.a",
    "libsundials_fcvode_mod.a",
    "libsundials_fnvecserial_mod.a",
    "libsundials_fsunmatrixdense_mod.a",
    "libsundials_fsunlinsoldense_mod.a",
)
REQUIRED_SUNDIALS_MODULES = (
    "fcvode_mod.mod",
    "fnvector_serial_mod.mod",
    "fsunmatrix_dense_mod.mod",
    "fsunlinsol_dense_mod.mod",
)
REQUIRED_OPTIONS = (
    "NRG_ENABLE_OPENMP",
    "NRG_ENABLE_CVODE",
    "NRG_ENABLE_CGNS",
    "NRG_USE_SYSTEM_CGNS",
    "NRG_ENABLE_CHEMISTRY_PROFILE",
)
ALLOWED_OPTIONS = REQUIRED_OPTIONS + ("BUILD_TESTING",)
LANES = ("science", "development")

# Environment keys whose values form the reproducible build environment
# identity.  Only a hash is recorded, never raw values.
ENV_IDENTITY_KEYS = (
    "PATH",
    "LD_LIBRARY_PATH",
    "LIBRARY_PATH",
    "CPATH",
    "ONEAPI_ROOT",
    "INTEL_TARGET_ARCH",
    "NLSPATH",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "OMP_NUM_THREADS",
)
BUILD_ENV_ALLOWLIST = ENV_IDENTITY_KEYS + (
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TMP",
    "TEMP",
    "DYLD_LIBRARY_PATH",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)

_FORBIDDEN_PATH_CHARS = (";", "&", "|", "`", "$", "<", ">", "\n", "\r", "\t", "\0")
_ATTEMPT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_CONFIGURE_CACHE_KEYS = (
    "CMAKE_BUILD_TYPE",
    "CMAKE_GENERATOR",
    "CMAKE_Fortran_COMPILER",
    "CMAKE_C_COMPILER",
    "PACKAGE_INTERFACE_SOURCE",
    "SUNDIALS_DIR",
    "HDF5_DIR",
    "cgns_DIR",
    "CMAKE_PREFIX_PATH",
    "FETCHCONTENT_FULLY_DISCONNECTED",
) + ALLOWED_OPTIONS


class BuildError(RuntimeError):
    """Fail-closed build/plan error; never a scientific or build PASS."""


@dataclass(frozen=True)
class ProbeResult:
    rc: int
    out: str
    err: str
    timed_out: bool = False


@dataclass
class StageResult:
    stage: str
    rc: int
    elapsed_s: float
    log_path: Path | None
    timed_out: bool = False
    cancelled: bool = False
    cleanup_failed: bool = False
    descendants_unresolved: bool = False
    launch_error: str | None = None
    stdout_tail: str = ""
    stderr_tail: str = ""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_env(base: dict[str, str] | None = None) -> dict[str, str]:
    source = os.environ if base is None else base
    return {k: source[k] for k in BUILD_ENV_ALLOWLIST if k in source}


def env_identity(environment: dict[str, str]) -> dict[str, str]:
    """Return a sorted, value-free identity for every passed allowlisted key."""
    h = hashlib.sha256()
    for key in sorted(environment):
        h.update(key.encode("utf-8"))
        h.update(b"=")
        h.update(str(environment[key]).encode("utf-8"))
        h.update(b"\0")
    return {"sha256": h.hexdigest(), "keys_present": sorted(environment)}


def _require_abs_path(value: Any, field: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise BuildError(f"{field} must be a non-empty absolute path string")
    if any(ch in value for ch in _FORBIDDEN_PATH_CHARS):
        raise BuildError(f"{field} contains forbidden shell/control characters: {value!r}")
    path = Path(value)
    if not path.is_absolute():
        raise BuildError(f"{field} must be an absolute path: {value!r}")
    return path


def _require_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise BuildError(f"{field} must be a boolean")
    return value


def _require_int(value: Any, field: str, low: int, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise BuildError(f"{field} must be an integer")
    if not low <= value <= high:
        raise BuildError(f"{field} must be in [{low}, {high}]")
    return value


def load_profile(path: str | Path) -> dict[str, Any]:
    """Load and validate an operator-owned build profile (TOML)."""
    raw_path = Path(path).expanduser()
    if raw_path.is_symlink():
        raise BuildError(f"profile is a symlink (refusing): {raw_path}")
    profile_path = raw_path.resolve()
    if not profile_path.is_file():
        raise BuildError(f"build profile missing: {profile_path}")
    import tomllib

    with profile_path.open("rb") as fh:
        data = tomllib.load(fh)
    if not isinstance(data, dict) or data.get("schema_version") != 2:
        raise BuildError("profile schema_version must be 2")

    source = data.get("source") or {}
    if source.get("lane") not in LANES:
        raise BuildError(f"source.lane must be one of {list(LANES)}")
    lane_root = _require_abs_path(source.get("lane_root"), "source.lane_root")
    source_root = _require_abs_path(source.get("root"), "source.root")
    if not source_root.is_relative_to(lane_root):
        raise BuildError("source.root must be inside the declared lane root")
    if source_root == lane_root:
        raise BuildError("source.root must be below the lane root, not equal to it")
    commit = source.get("commit")
    if not isinstance(commit, str) or len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit.lower()):
        raise BuildError("source.commit must be a 40-character hexadecimal commit")
    if "allow_dirty" in source:
        raise BuildError("source.allow_dirty is not supported: a clean pinned source is required")

    build = data.get("build") or {}
    root_parent = _require_abs_path(build.get("root_parent"), "build.root_parent")
    if not root_parent.is_relative_to(lane_root):
        raise BuildError("build.root_parent must be inside the declared lane root")
    cmake_path = _require_abs_path(build.get("cmake"), "build.cmake")
    if (build.get("generator") or "Ninja") not in ("Ninja", "Unix Makefiles"):
        raise BuildError("build.generator must be Ninja or Unix Makefiles")
    _require_int(build.get("parallel_jobs"), "build.parallel_jobs", 1, 64)
    timeout = _require_int(build.get("timeout_seconds"), "build.timeout_seconds", 1, MAX_DURATION_S)
    if timeout < STAGE_SHUTDOWN_RESERVE_S + 1:
        raise BuildError("build.timeout_seconds leaves no room for the shutdown reserve")
    _require_int(build.get("min_free_bytes"), "build.min_free_bytes", 0, 1 << 40)
    attempt = build.get("attempt", "01")
    if not isinstance(attempt, str) or not _ATTEMPT_RE.match(attempt):
        raise BuildError("build.attempt must match [A-Za-z0-9][A-Za-z0-9._-]{0,31}")

    compilers = data.get("compilers") or {}
    if not isinstance(compilers, dict) or not compilers:
        raise BuildError("profile declares no compilers")
    for key, spec in compilers.items():
        if not isinstance(key, str) or not key or any(ch in key for ch in _FORBIDDEN_PATH_CHARS + (" ",)):
            raise BuildError(f"invalid compiler key: {key!r}")
        if not isinstance(spec, dict):
            raise BuildError(f"compilers.{key} must be a table")
        _require_abs_path(spec.get("fortran"), f"compilers.{key}.fortran")
        _require_abs_path(spec.get("c"), f"compilers.{key}.c")
        if not isinstance(spec.get("family"), str) or not spec["family"]:
            raise BuildError(f"compilers.{key}.family must be a non-empty string")
        if "fortran_version" in spec and not isinstance(spec["fortran_version"], str):
            raise BuildError(f"compilers.{key}.fortran_version must be a string when present")
        if "c_version" in spec and not isinstance(spec["c_version"], str):
            raise BuildError(f"compilers.{key}.c_version must be a string when present")

    options = data.get("options") or {}
    if not isinstance(options, dict):
        raise BuildError("options must be a table")
    for key, value in options.items():
        if key not in ALLOWED_OPTIONS:
            raise BuildError(f"unsupported CMake option: {key!r}")
        if value not in ("ON", "OFF") and not isinstance(value, bool):
            raise BuildError(f"option {key} must be ON/OFF")
    for key in REQUIRED_OPTIONS:
        if key not in options:
            raise BuildError(f"options must declare {key} explicitly")
    if options.get("NRG_ENABLE_CGNS") in ("ON", True) and options.get("NRG_USE_SYSTEM_CGNS") not in ("ON", True):
        raise BuildError("CGNS ON requires NRG_USE_SYSTEM_CGNS=ON (bundled CGNS is not supported)")
    if options.get("NRG_ENABLE_CVODE") in ("ON", True) and not (data.get("dependencies") or {}):
        raise BuildError("CVODE ON requires approved SUNDIALS dependency settings")

    deps = data.get("dependencies") or {}
    for name in (
        "SUNDIALS_DIR",
        "HDF5_DIR",
        "cgns_DIR",
        "sundials_include",
        "sundials_module",
        "sundials_lib",
        "hdf5_include",
        "hdf5_lib",
        "cgns_include",
        "cgns_lib",
    ):
        _require_abs_path(deps.get(name), f"dependencies.{name}")
    for name in ("sundials_version", "hdf5_version", "cgns_version"):
        if not isinstance(deps.get(name), str) or not deps[name]:
            raise BuildError(f"dependencies.{name} must be a non-empty version string")
    _require_bool(deps.get("cgns_hdf5_static"), "dependencies.cgns_hdf5_static")

    return {
        "schema_version": 2,
        "source": {"lane": source["lane"], "lane_root": str(lane_root), "root": str(source_root), "commit": commit.lower()},
        "build": {
            "root_parent": str(root_parent),
            "cmake": str(cmake_path),
            "generator": build.get("generator") or "Ninja",
            "parallel_jobs": int(build["parallel_jobs"]),
            "timeout_seconds": int(timeout),
            "min_free_bytes": int(build["min_free_bytes"]),
            "attempt": attempt,
        },
        "compilers": compilers,
        "options": options,
        "dependencies": deps,
    }


def profile_sha256(profile: dict[str, Any]) -> str:
    return _sha256_text(_canonical(profile))


class SystemProbe:
    """Real, shell-free probes used by planning and execution."""

    def run(self, argv: list[str], timeout: int = 60, cwd: Path | None = None) -> ProbeResult:
        try:
            proc = subprocess.run(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout,
                cwd=str(cwd) if cwd else None,
                env=build_env(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ProbeResult(-9, "", f"probe timed out after {timeout}s", timed_out=True)
        except OSError as exc:
            return ProbeResult(127, "", f"probe launch failed: {exc}")
        return ProbeResult(proc.returncode, proc.stdout or "", proc.stderr or "")

    def disk_free(self, path: Path) -> int:
        p = path
        while not p.exists():
            if p.parent == p:
                break
            p = p.parent
        import shutil

        return int(shutil.disk_usage(p).free)


_DEFAULT_PROBE = SystemProbe()


def _first_error_log(log_path: Path | None) -> str:
    if log_path is None or not log_path.is_file():
        return ""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    for ln in lines:
        if "error" in ln.lower():
            return ln[:400]
    return lines[-1][:400] if lines else ""


def _sha256_or_none(path: Path) -> str | None:
    try:
        return sha256_file(path)
    except OSError:
        return None


def _cmake_files(directory: Path) -> dict[str, str]:
    if not directory.is_dir():
        return {}
    found: dict[str, str] = {}
    for p in sorted(directory.glob("*.cmake")):
        if p.is_file() and not p.is_symlink():
            found[p.name] = sha256_file(p)
    return found


def _static_file(directory: Path, name: str, field: str) -> dict[str, Any]:
    path = directory / name
    if path.is_symlink():
        raise BuildError(f"{field} must not be a symlink: {path}")
    if not path.is_file():
        raise BuildError(f"{field} missing: {path}")
    return {"path": str(path), "sha256": sha256_file(path), "size_bytes": path.stat().st_size}


def _active_define(text: str, name: str) -> str | None:
    """Return the value of an active ``#define name value`` (comments ignored)."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    for line in text.splitlines():
        stripped = line.split("//", 1)[0].strip()
        match = re.match(r"#\s*define\s+" + re.escape(name) + r"\s+(.+?)\s*$", stripped)
        if match:
            return match.group(1).strip()
    return None


def _version_code(version: str) -> str:
    parts = [int(part) for part in re.split(r"[._-]", version) if part.isdigit()]
    while len(parts) < 3:
        parts.append(0)
    return str(parts[0] * 1000 + parts[1] * 100 + parts[2] * 10)


def _dependency_report(profile: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Static preflight only: presence/shape/hashes and active version macros."""
    deps = profile["dependencies"]
    report: dict[str, Any] = {}
    blockers: list[str] = []

    def safe(label: str, fn):
        try:
            return fn()
        except BuildError as exc:
            blockers.append(f"{label}: {exc}")
            return None

    for name in ("SUNDIALS_DIR", "HDF5_DIR", "cgns_DIR"):
        directory = Path(deps[name])
        report[name] = {"path": str(directory), "exists": directory.is_dir(), "cmake_files": _cmake_files(directory)}
        if not directory.is_dir():
            blockers.append(f"{name} directory missing: {directory}")
        elif not report[name]["cmake_files"]:
            blockers.append(f"{name} contains no CMake config files: {directory}")
    report["sundials_targets_required"] = list(REQUIRED_SUNDIALS_TARGETS)
    report["sundials_target_resolution"] = "resolved by CMake during configure; File API evidence checked before build"

    def sundials_checks() -> dict[str, Any]:
        inc = Path(deps["sundials_include"])
        mod = Path(deps["sundials_module"])
        lib = Path(deps["sundials_lib"])
        config = _static_file(inc, "sundials/sundials_config.h", "SUNDIALS sundials_config.h")
        text = Path(config["path"]).read_text(encoding="utf-8", errors="replace")
        precision = _active_define(text, "SUNDIALS_DOUBLE_PRECISION") in ("1", "1L")
        index64 = _active_define(text, "SUNDIALS_INT64_T") in ("1", "1L")
        raw_version = _active_define(text, "SUNDIALS_VERSION")
        version_value = raw_version.strip('"') if raw_version else None
        if not precision:
            blockers.append("SUNDIALS active macro SUNDIALS_DOUBLE_PRECISION is not 1")
        if not index64:
            blockers.append("SUNDIALS active macro SUNDIALS_INT64_T is not 1")
        if version_value != deps["sundials_version"]:
            blockers.append(f"SUNDIALS active version {version_value!r} != declared {deps['sundials_version']!r}")
        modules = {name: _static_file(mod, name, f"SUNDIALS module {name}") for name in REQUIRED_SUNDIALS_MODULES}
        archives = {name: _static_file(lib, name, f"SUNDIALS archive {name}") for name in REQUIRED_SUNDIALS_ARCHIVES}
        return {
            "include_dir": str(inc),
            "module_dir": str(mod),
            "lib_dir": str(lib),
            "config_header": config,
            "precision_double": precision,
            "index64": index64,
            "version": version_value,
            "modules": modules,
            "archives": archives,
        }

    report["sundials_files"] = safe("SUNDIALS files", sundials_checks)

    def hdf5_checks() -> dict[str, Any]:
        inc = Path(deps["hdf5_include"])
        lib = Path(deps["hdf5_lib"])
        header = _static_file(inc, "H5public.h", "HDF5 H5public.h")
        text = Path(header["path"]).read_text(encoding="utf-8", errors="replace")
        parts = deps["hdf5_version"].split(".")
        active = tuple(_active_define(text, key) for key in ("H5_VERS_MAJOR", "H5_VERS_MINOR", "H5_VERS_RELEASE"))
        if active != tuple(parts[:3]):
            blockers.append(f"HDF5 active version macros {active} != declared {deps['hdf5_version']!r}")
        archive = _static_file(lib, "libhdf5.a", "HDF5 static archive")
        return {
            "include_dir": str(inc),
            "lib_dir": str(lib),
            "header": header,
            "archive": archive,
            "active_version": ".".join(active) if all(active) else None,
        }

    report["hdf5_files"] = safe("HDF5 files", hdf5_checks)

    def cgns_checks() -> dict[str, Any]:
        inc = Path(deps["cgns_include"])
        lib = Path(deps["cgns_lib"])
        header = _static_file(inc, "cgnslib.h", "CGNS cgnslib.h")
        text = Path(header["path"]).read_text(encoding="utf-8", errors="replace")
        active_code = _active_define(text, "CGNS_VERSION")
        expected_code = _version_code(deps["cgns_version"])
        if active_code != expected_code:
            blockers.append(f"CGNS active CGNS_VERSION {active_code!r} != declared code {expected_code!r}")
        archive = _static_file(lib, "libcgns.a", "CGNS static archive")
        return {
            "include_dir": str(inc),
            "lib_dir": str(lib),
            "header": header,
            "archive": archive,
            "active_version_code": active_code,
        }

    cgns_files = safe("CGNS files", cgns_checks)
    report["cgns_files"] = cgns_files
    if cgns_files is not None:
        if not deps.get("cgns_hdf5_static"):
            blockers.append("CGNS requires an operator attestation that the static build is HDF5-enabled")
        report["cgns_verification"] = "static attestation only; configure/link File API evidence is the later check"
    report["verification_scope"] = (
        "static preflight only (headers/modules/archives/hashes/active macros); "
        "CMake target/include/link verification happens after configure via File API"
    )
    return report, blockers


def _profile_options(profile: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in (profile.get("options") or {}).items():
        if isinstance(value, bool):
            value = "ON" if value else "OFF"
        out[key] = str(value)
    return dict(sorted(out.items()))


def _config_digest(identity: dict[str, Any]) -> str:
    return _sha256_text(_canonical(identity))


def _resolve_build_root(profile: dict[str, Any], interface: str, config_digest: str) -> Path:
    attempt = profile["build"]["attempt"]
    parent = Path(profile["build"]["root_parent"])
    return parent / f"nrg-build-{interface}-{profile['source']['commit'][:12]}-{config_digest[:12]}-{attempt}"


def _assert_absent_and_contained(build_root: Path, lane_root: Path) -> None:
    if not build_root.is_relative_to(lane_root):
        raise BuildError("build root escaped the lane root")
    for parent in build_root.parents:
        if parent == lane_root:
            break
        if parent.exists() and parent.is_symlink():
            raise BuildError(f"build root path contains a symlink: {parent}")
        if not parent.is_relative_to(lane_root):
            raise BuildError("build root path escaped the lane root")


def _probe_budget(deadline: float | None, requested: int) -> int:
    if deadline is None:
        return requested
    remaining = int(deadline - time.monotonic() - STAGE_SHUTDOWN_RESERVE_S)
    if remaining <= 0:
        raise BuildError("outer command budget exhausted during preflight")
    return max(1, min(requested, remaining))


def _group_alive(pgid: int) -> bool:
    """Report whether any non-zombie process remains in the child's group."""
    try:
        entries = os.listdir("/proc")
    except OSError:
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            stat = Path("/proc", entry, "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        close = stat.rfind(")")
        fields = stat[close + 2 :].split() if close >= 0 else []
        if len(fields) < 3:
            continue
        if fields[0] == "Z":
            continue
        try:
            if int(fields[2]) == pgid:
                return True
        except ValueError:
            continue
    return False


def resolve_plan(
    profile: dict[str, Any],
    interface: str,
    backend: str | None = None,
    probe: SystemProbe | Any = None,
    env: dict[str, str] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Resolve a deterministic build plan; never launches a build."""
    probe = probe or _DEFAULT_PROBE
    environment = build_env() if env is None else dict(env)
    if interface not in SUPPORTED_INTERFACES:
        raise BuildError(f"unsupported interface {interface!r}; allowed: {sorted(SUPPORTED_INTERFACES)}")
    spec = SUPPORTED_INTERFACES[interface]
    compilers = profile["compilers"]
    if backend is None:
        if len(compilers) != 1:
            raise BuildError(f"profile declares multiple compilers {sorted(compilers)}; select one backend")
        backend = next(iter(compilers))
    if backend not in compilers:
        raise BuildError(f"unknown backend {backend!r}; profile declares {sorted(compilers)}")
    compiler_spec = compilers[backend]

    lane_root = Path(profile["source"]["lane_root"]).resolve()
    source_root = Path(profile["source"]["root"]).resolve()
    build_cfg = profile["build"]
    commit = profile["source"]["commit"]
    blockers: list[str] = []

    # Canonical containment: reject traversal/symlink escapes from the lane.
    if not source_root.is_relative_to(lane_root):
        raise BuildError("canonical source root escaped the declared lane root")
    build_parent = Path(build_cfg["root_parent"]).resolve()
    if not build_parent.is_relative_to(lane_root):
        raise BuildError("canonical build root parent escaped the declared lane root")
    for raw in (Path(profile["source"]["lane_root"]), Path(profile["source"]["root"]), Path(build_cfg["root_parent"])):
        if raw.is_symlink():
            raise BuildError(f"declared source/build root must not be a symlink: {raw}")
    if build_parent == source_root or build_parent.is_relative_to(source_root):
        raise BuildError("build.root_parent must not be inside the NRG source tree")
    if source_root.is_relative_to(build_parent):
        raise BuildError("build root parent must not contain the NRG source tree")

    head = probe.run(["git", "-C", str(source_root), "rev-parse", "HEAD"], timeout=_probe_budget(deadline, 30))
    head_sha = head.out.strip().lower()
    if head.timed_out:
        raise BuildError("source HEAD probe timed out")
    if head.rc != 0:
        blockers.append(f"source is not a readable git checkout: {head.err.strip()[:200]}")
    elif head_sha != commit:
        blockers.append(f"source HEAD {head_sha} does not match pinned commit {commit}")
    status = probe.run(["git", "-C", str(source_root), "status", "--porcelain"], timeout=_probe_budget(deadline, 30))
    clean = status.rc == 0 and not status.out.strip() and not status.timed_out
    if not clean:
        blockers.append("source worktree is dirty or unreadable")

    selector = spec["selector"]
    source_rel = spec["source_rel"]
    selector_path = source_root / source_rel
    selector_info: dict[str, Any] = {"path": str(selector_path), "source_relative": source_rel, "exists": False}
    if selector_path.is_symlink() or not selector_path.is_file():
        blockers.append(f"selector missing or symlink: {source_rel}")
    else:
        selector_info["exists"] = True
        selector_info["sha256"] = sha256_file(selector_path)
        tree = probe.run(["git", "-C", str(source_root), "ls-tree", "-z", commit, "--", source_rel], timeout=_probe_budget(deadline, 30))
        entry = tree.out.split("\0")[0] if tree.rc == 0 else ""
        parts = entry.split("\t", 1)[0].split()
        blob = parts[2] if len(parts) == 3 else None
        selector_info["blob_sha1"] = blob
        if tree.timed_out or tree.rc != 0 or len(parts) != 3 or parts[0] not in {"100644", "100755"} or parts[1] != "blob":
            blockers.append(f"selector is not a regular blob at pinned commit: {source_rel}")
        else:
            hashed = probe.run(
                ["git", "-C", str(source_root), "hash-object", "--no-filters", str(selector_path)],
                timeout=_probe_budget(deadline, 30),
            )
            if hashed.timed_out or hashed.rc != 0 or hashed.out.strip().lower() != blob:
                blockers.append(f"working selector does not match the pinned tree blob: {source_rel}")

    cmake = Path(build_cfg["cmake"])
    cmake_sha = _sha256_or_none(cmake) if cmake.is_file() else None
    cmake_res = probe.run([str(cmake), "--version"], timeout=_probe_budget(deadline, 30))
    cmake_version = (cmake_res.out.strip().splitlines() or ["unknown"])[0] if cmake_res.rc == 0 and not cmake_res.timed_out else "unavailable"
    if cmake_res.timed_out or cmake_res.rc != 0:
        blockers.append(f"CMake unavailable at {cmake}")

    def compiler_identity(path_str: str, family: str, field: str, declared: str | None) -> dict[str, Any]:
        requested = Path(path_str)
        if not requested.exists():
            blockers.append(f"{field} must be an existing path (not a dangling symlink): {requested}")
            return {"path": str(requested), "family": family, "version": "unavailable", "sha256": None, "exists": False}
        try:
            path = requested.resolve(strict=True)
        except OSError as exc:
            blockers.append(f"{field} cannot be resolved: {exc}")
            return {"path": str(requested), "family": family, "version": "unavailable", "sha256": None, "exists": False}
        if not path.is_file() or not os.access(path, os.X_OK):
            blockers.append(f"{field} resolved to a non-executable file: {path}")
            return {"path": str(path), "family": family, "version": "unavailable", "sha256": None, "exists": False}
        res = probe.run([str(path), "--version"], timeout=_probe_budget(deadline, 60))
        version = (res.out.strip().splitlines() or ["unknown"])[0] if res.rc == 0 and not res.timed_out else "unavailable"
        if res.timed_out or res.rc != 0:
            blockers.append(f"{field} --version failed at {path}")
        if declared and declared not in version:
            blockers.append(f"{field} version {version!r} does not match declared {declared!r}")
        return {
            "requested_path": str(requested),
            "path": str(path),
            "family": family,
            "version": version,
            "sha256": sha256_file(path),
            "exists": True,
        }

    fortran = compiler_identity(compiler_spec["fortran"], compiler_spec["family"], "compilers.fortran", compiler_spec.get("fortran_version"))
    ccompiler = compiler_identity(compiler_spec["c"], "GNU" if backend == "ifx" else compiler_spec["family"], "compilers.c", compiler_spec.get("c_version"))

    deps_report, dep_blockers = _dependency_report(profile)
    blockers.extend(dep_blockers)

    free_ok = False
    try:
        free_ok = probe.disk_free(build_parent) >= int(build_cfg["min_free_bytes"])
        if not free_ok:
            blockers.append("free space below profile minimum")
    except OSError as exc:
        blockers.append(f"free-space probe failed: {exc}")

    environment_identity = env_identity(environment)
    options = _profile_options(profile)
    flags = {
        "PACKAGE_INTERFACE_SOURCE": selector,
        "CMAKE_BUILD_TYPE": "Release",
        "CMAKE_Fortran_COMPILER": fortran["path"],
        "CMAKE_C_COMPILER": ccompiler["path"],
        "SUNDIALS_DIR": profile["dependencies"]["SUNDIALS_DIR"],
        "HDF5_DIR": profile["dependencies"]["HDF5_DIR"],
        "cgns_DIR": profile["dependencies"]["cgns_DIR"],
        "CMAKE_PREFIX_PATH": ";".join(str(Path(profile["dependencies"][key]).parent) for key in ("sundials_lib", "hdf5_lib", "cgns_lib")),
        "FETCHCONTENT_FULLY_DISCONNECTED": "ON",
        **options,
    }

    identity = {
        "schema": PLAN_SCHEMA,
        "interface": interface,
        "backend": backend,
        "backend_family": compiler_spec["family"],
        "profile_sha256": profile_sha256(profile),
        "lane": profile["source"]["lane"],
        "lane_root": str(lane_root),
        "source_root": str(source_root),
        "source_commit": commit,
        "source_head": head_sha,
        "source_clean": clean,
        "selector": selector,
        "source_relative": source_rel,
        "selector_info": selector_info,
        "targets": list(spec["targets"]),
        "expected_artifacts": list(spec["artifacts"]),
        "generator": build_cfg["generator"],
        "build_type": "Release",
        "parallel_jobs": build_cfg["parallel_jobs"],
        "timeout_seconds": build_cfg["timeout_seconds"],
        "min_free_bytes": build_cfg["min_free_bytes"],
        "attempt": build_cfg["attempt"],
        "min_free_ok": free_ok,
        "cmake": {"path": str(cmake), "version": cmake_version, "sha256": cmake_sha},
        "compiler": fortran,
        "c_compiler": ccompiler,
        "flags": flags,
        "options": options,
        "dependencies": deps_report,
        "environment_identity": environment_identity,
        "static_preflight": {
            "git_head_ok": head.rc == 0 and head_sha == commit,
            "clean_ok": clean,
            "free_ok": free_ok,
        },
    }
    digest = _config_digest(identity)
    build_root = _resolve_build_root(profile, interface, digest)
    try:
        _assert_absent_and_contained(build_root, lane_root)
    except BuildError as exc:
        blockers.append(str(exc))
    root_absent = not build_root.exists() and not build_root.is_symlink()
    if not root_absent:
        blockers.append(f"build root already exists: {build_root} (no overwrite; use a new attempt id)")
    if build_root.is_symlink():
        blockers.append(f"build root is a symlink: {build_root}")

    configure_argv = [
        str(cmake),
        "-S",
        str(source_root),
        "-B",
        str(build_root),
        "-G",
        build_cfg["generator"],
    ] + [f"-D{key}={value}" for key, value in flags.items()]
    build_argv = [
        str(cmake),
        "--build",
        str(build_root),
        "--target",
        *spec["targets"],
        "--parallel",
        str(build_cfg["parallel_jobs"]),
    ]

    required_links: dict[str, list[str]] = {}
    sundials_files = deps_report.get("sundials_files") if isinstance(deps_report, dict) else None
    if "computing_module" in spec["targets"] and options.get("NRG_ENABLE_CVODE") == "ON" and isinstance(sundials_files, dict):
        required_links["computing_module"] = [v["path"] for v in sundials_files["archives"].values()]
    if options.get("NRG_ENABLE_CGNS") == "ON" and isinstance(deps_report, dict):
        h5 = deps_report.get("hdf5_files")
        cg = deps_report.get("cgns_files")
        if isinstance(h5, dict) and isinstance(cg, dict):
            for target_name in spec["targets"]:
                required_links.setdefault(target_name, []).extend([h5["archive"]["path"], cg["archive"]["path"]])

    plan: dict[str, Any] = {
        **identity,
        "config_digest": digest,
        "build_root": str(build_root),
        "build_root_absent": root_absent,
        "configure_argv": configure_argv,
        "build_argv": build_argv,
        "expected_cache": {
            "CMAKE_BUILD_TYPE": "Release",
            "CMAKE_GENERATOR": build_cfg["generator"],
            "CMAKE_Fortran_COMPILER": fortran["path"],
            "CMAKE_C_COMPILER": ccompiler["path"],
            "PACKAGE_INTERFACE_SOURCE": selector,
            "SUNDIALS_DIR": profile["dependencies"]["SUNDIALS_DIR"],
            "HDF5_DIR": profile["dependencies"]["HDF5_DIR"],
            "cgns_DIR": profile["dependencies"]["cgns_DIR"],
            "CMAKE_PREFIX_PATH": flags["CMAKE_PREFIX_PATH"],
            "FETCHCONTENT_FULLY_DISCONNECTED": "ON",
            **options,
        },
        "required_link_libraries": required_links,
        "file_api_query": str(build_root / ".cmake" / "api" / "v1" / "query" / "codemodel-v2"),
        "generated_at": _now(),
    }
    return {
        "can_build": not blockers,
        "blockers": blockers,
        "plan": plan,
        "plan_sha256": _sha256_text(_canonical({k: v for k, v in plan.items() if k != "generated_at"})),
    }


class SubprocessRunner:
    """Bounded, streaming stage runner: fixed argv, ``shell=False``.

    The child is started in its own session.  On timeout or cancellation the
    whole process group receives SIGTERM, then SIGKILL after a bounded wait.
    A stage whose cleanup cannot be confirmed is reported as failed and never
    as success.  This is cooperative same-user containment, not a sandbox.
    """

    def __init__(self, environment: dict[str, str] | None = None) -> None:
        self._env = build_env() if environment is None else dict(environment)
        self._cancel_requested = False
        self._cancel_signals = 0
        self._main_thread = threading.current_thread() is threading.main_thread()

    def _handle_signal(self, _signum: int, _frame: Any) -> None:
        self._cancel_requested = True
        self._cancel_signals += 1

    def run(self, argv: list[str], timeout: int, log_path: Path, cwd: Path | None = None) -> StageResult:
        if not argv or not all(isinstance(a, str) for a in argv):
            raise BuildError("stage argv must be a non-empty list of strings")
        if not Path(argv[0]).is_absolute():
            raise BuildError(f"stage argv[0] must be absolute: {argv[0]!r}")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        timed_out = False
        cancelled = False
        cleanup_failed = False
        descendants_unresolved = False
        launch_error: str | None = None
        proc: subprocess.Popen[Any] | None = None
        previous = None
        if self._main_thread:
            try:
                previous = signal.signal(signal.SIGTERM, self._handle_signal)
            except (ValueError, OSError):
                previous = None

        def group_alive() -> bool:
            return _group_alive(proc.pid) if proc is not None else False
        with log_path.open("w", encoding="utf-8") as log:
            log.write(f"# stage argv: {' '.join(argv)}\n")
            log.flush()
            try:
                proc = subprocess.Popen(
                    argv,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    text=True,
                    env=self._env,
                    cwd=str(cwd) if cwd else None,
                    start_new_session=True,
                    shell=False,
                )
                stage_deadline = started + max(1, int(timeout))
                while proc.poll() is None:
                    if self._cancel_requested:
                        cancelled = True
                        break
                    if time.monotonic() >= stage_deadline:
                        timed_out = True
                        break
                    time.sleep(0.1)
            except OSError as exc:
                launch_error = str(exc)
                log.write(f"\n# launch_error: {exc}\n")
                log.flush()
            finally:
                # Group-aware cleanup: the leader may exit while descendants
                # remain (timeout, cancellation, or a nonzero exit).  The
                # SIGTERM handler stays installed until cleanup is finished.
                if proc is not None and group_alive():
                    if proc.poll() == 0 and not (timed_out or cancelled):
                        cleanup_failed = True  # successful leader, unexpected live descendants
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except OSError:
                        pass
                    cleanup_deadline = time.monotonic() + 10
                    while group_alive() and time.monotonic() < cleanup_deadline:
                        time.sleep(0.1)
                    if group_alive():
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except OSError:
                            pass
                        hard_deadline = time.monotonic() + 5
                        while group_alive() and time.monotonic() < hard_deadline:
                            time.sleep(0.1)
                if proc is not None:
                    descendants_unresolved = group_alive()
                    cleanup_failed = cleanup_failed or descendants_unresolved
                    try:
                        proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        cleanup_failed = True
                cancelled = cancelled or self._cancel_requested
                if previous is not None:
                    try:
                        signal.signal(signal.SIGTERM, previous)
                    except (ValueError, OSError):
                        pass
                rc = proc.returncode if proc is not None and proc.returncode is not None else (-9 if timed_out else 127)
                log.write(
                    f"# rc: {rc}\n# timed_out: {timed_out}\n# cancelled: {cancelled}\n"
                    f"# cleanup_failed: {cleanup_failed}\n"
                    f"# descendants_unresolved: {descendants_unresolved}\n"
                    f"# cancellation_signals: {self._cancel_signals}\n"
                )
                log.flush()
        elapsed = time.monotonic() - started
        return StageResult(
            stage="stage",
            rc=int(rc),
            elapsed_s=round(elapsed, 3),
            log_path=log_path,
            timed_out=timed_out,
            cancelled=cancelled,
            cleanup_failed=cleanup_failed,
            descendants_unresolved=descendants_unresolved,
            launch_error=launch_error,
        )


def _read_selected_cache(build_root: Path) -> dict[str, str]:
    cache = build_root / "CMakeCache.txt"
    if not cache.is_file():
        return {}
    selected: dict[str, str] = {}
    for line in cache.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("//") or "=" not in line or ":" not in line.split("=", 1)[0]:
            continue
        key = line.split("=", 1)[0].split(":", 1)[0]
        if key in _CONFIGURE_CACHE_KEYS:
            selected[key] = line.split("=", 1)[1]
    return dict(sorted(selected.items()))


def _cache_mismatches(cache: dict[str, str], expected: dict[str, str]) -> list[str]:
    problems: list[str] = []
    if not cache:
        return ["CMakeCache.txt missing or unreadable after configure"]
    for key, want in expected.items():
        got = cache.get(key)
        if key in ("CMAKE_Fortran_COMPILER", "CMAKE_C_COMPILER"):
            if got is None or Path(got).resolve() != Path(want).resolve():
                problems.append(f"{key}: selected {got!r} != planned {want!r}")
        elif got != want:
            problems.append(f"{key}: selected {got!r} != planned {want!r}")
    return problems


def _write_file_api_query(build_root: Path, plan: dict[str, Any]) -> None:
    """Write the CMake File API codemodel-v2 query before configure."""
    query = Path(plan["file_api_query"])
    query.parent.mkdir(parents=True, exist_ok=True)
    # Stateless query: the filename alone requests codemodel-v2.
    query.touch(exist_ok=False)


def _load_reply(build_root: Path) -> tuple[dict[str, Any], Path]:
    reply_dir = build_root / ".cmake" / "api" / "v1" / "reply"
    indexes = sorted(reply_dir.glob("index-*.json"), key=lambda p: p.stat().st_mtime)
    if not indexes:
        raise BuildError(f"CMake File API reply index missing under {reply_dir}")
    index_path = indexes[-1]
    index = json.loads(index_path.read_text(encoding="utf-8"))
    codemodel_file = (index.get("reply") or {}).get("codemodel-v2", {}).get("jsonFile")
    if not codemodel_file:
        raise BuildError("CMake File API reply has no codemodel-v2 object")
    codemodel_path = reply_dir / codemodel_file
    if not codemodel_path.is_file():
        raise BuildError(f"CMake File API codemodel reply missing: {codemodel_path}")
    return json.loads(codemodel_path.read_text(encoding="utf-8")), reply_dir


def _file_api_evidence(build_root: Path, plan: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """Generator-aware target/include/link evidence from the CMake File API.

    Ninja does not emit ``link.txt``.  The codemodel reply is the deterministic
    evidence for the actual imported dependency archives, module/include paths
    and build-local (relative) libraries.  This runs after configure and before
    build, so an unexpected selection stops the build.
    """
    problems: list[str] = []
    evidence: dict[str, Any] = {"generator": None, "targets": {}}
    try:
        codemodel, reply_dir = _load_reply(build_root)
    except (BuildError, OSError, json.JSONDecodeError) as exc:
        return [f"CMake File API codemodel unavailable: {exc}"], evidence

    evidence["generator"] = (codemodel.get("configurations") or [{}])[0].get("name")
    configs = codemodel.get("configurations") or []
    if not configs:
        return ["CMake File API codemodel has no configurations"], evidence
    targets = {t.get("name"): t for t in configs[0].get("targets", [])}

    allowed_roots = [
        build_root,
        Path(plan["dependencies"]["sundials_files"]["lib_dir"]),
        Path(plan["dependencies"]["hdf5_files"]["lib_dir"]),
        Path(plan["dependencies"]["cgns_files"]["lib_dir"]),
        Path(plan["compiler"]["path"]).parent,
        Path(plan["compiler"]["path"]).parent.parent / "lib",
        Path(plan["c_compiler"]["path"]).parent,
        Path("/usr/lib"),
        Path("/lib"),
        Path("/usr/lib64"),
        Path("/usr/lib/x86_64-linux-gnu"),
    ]

    for name in plan["targets"]:
        entry = targets.get(name)
        if entry is None:
            problems.append(f"CMake File API codemodel missing target: {name}")
            continue
        target_file = reply_dir / str(entry.get("jsonFile", ""))
        if not target_file.is_file():
            problems.append(f"CMake File API target reply missing: {name}")
            continue
        try:
            target = json.loads(target_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"invalid CMake File API target reply {name}: {exc}")
            continue
        includes: list[str] = []
        for group in target.get("compileGroups", []):
            includes.extend(str(inc.get("path")) for inc in group.get("includes", []))
            for fragment in group.get("compileCommandFragments", []):
                text = str(fragment.get("fragment", ""))
                if text.startswith("-I") and len(text) > 2:
                    includes.append(text[2:])
        libs: list[str] = []
        relative_libs: list[str] = []
        fragments = (target.get("link") or {}).get("commandFragments")
        if not isinstance(fragments, list):
            problems.append(f"target {name} has no File API link.commandFragments")
            continue
        for fragment in fragments:
            if fragment.get("role") != "libraries":
                continue
            try:
                tokens = shlex.split(str(fragment.get("fragment", "")))
            except ValueError as exc:
                problems.append(f"target {name} has invalid link fragment: {exc}")
                continue
            for token in tokens:
                # Normal system runtime flags (-lm, -ldl, -lpthread, Intel
                # runtime flags) are not library paths. External scientific
                # dependencies must be identified by their exact archives.
                if token.startswith("-"):
                    if token.startswith(("-lsundials", "-lcgns", "-lhdf5")):
                        problems.append(f"target {name} uses unresolved dependency flag: {token}")
                    continue
                candidate = Path(token)
                if candidate.is_absolute():
                    libs.append(str(candidate))
                else:
                    relative_libs.append(str(candidate))
                    libs.append(str((build_root / candidate).resolve()))
        evidence["targets"][name] = {"includes": includes, "libraries": libs, "relative_libraries": relative_libs,
                                     "link_command_fragments": fragments}

        if name == "computing_module" and plan["options"]["NRG_ENABLE_CVODE"] == "ON":
            for required_inc in (
                plan["dependencies"]["sundials_files"]["include_dir"],
                plan["dependencies"]["sundials_files"]["module_dir"],
            ):
                if not any(Path(inc).resolve() == Path(required_inc).resolve() for inc in includes):
                    problems.append(f"target {name} does not include approved path: {required_inc}")
        for lib in libs:
            resolved = Path(lib).resolve()
            for prefix, dep_key in (("libsundials", "sundials_files"), ("libhdf5", "hdf5_files"), ("libcgns", "cgns_files")):
                if resolved.name.startswith(prefix) and not resolved.is_relative_to(Path(plan["dependencies"][dep_key]["lib_dir"]).resolve()):
                    problems.append(f"target {name} selects a non-approved scientific dependency: {resolved}")
            if not any(resolved.is_relative_to(root.resolve()) for root in allowed_roots if root.exists()):
                problems.append(f"target {name} selects an unapproved library: {resolved}")

    for name, required in plan["required_link_libraries"].items():
        got = evidence["targets"].get(name, {}).get("libraries", [])
        for path in required:
            if not any(Path(lib).resolve() == Path(path).resolve() for lib in got):
                problems.append(f"target {name} missing required linked archive: {path}")
    return problems, evidence


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _source_post_check(plan: dict[str, Any], probe: Any, deadline: float) -> dict[str, Any]:
    head = probe.run(["git", "-C", plan["source_root"], "rev-parse", "HEAD"], timeout=_probe_budget(deadline, 30))
    status = probe.run(["git", "-C", plan["source_root"], "status", "--porcelain"], timeout=_probe_budget(deadline, 30))
    selector = Path(plan["source_root"]) / plan["source_relative"]
    current_sha = sha256_file(selector) if selector.is_file() and not selector.is_symlink() else None
    return {
        "head": head.out.strip().lower(),
        "head_ok": head.rc == 0 and head.out.strip().lower() == plan["source_commit"],
        "clean": status.rc == 0 and not status.out.strip(),
        "selector_sha256": current_sha,
        "selector_ok": current_sha == plan["selector_info"].get("sha256"),
    }


def execute_build(
    profile: dict[str, Any],
    interface: str,
    expected_plan_sha256: str,
    backend: str | None = None,
    probe: SystemProbe | Any = None,
    runner: SubprocessRunner | Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Execute a previously planned build, bound to the exact plan identity."""
    started = time.monotonic()
    probe = probe or _DEFAULT_PROBE
    environment = build_env() if env is None else dict(env)
    runner = runner or SubprocessRunner(environment)
    if interface not in SUPPORTED_INTERFACES:
        raise BuildError("unsupported interface")
    if not isinstance(expected_plan_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_plan_sha256):
        raise BuildError("expected_plan_sha256 is required for plan->execute binding")

    # Re-preflight is inside the outer command budget.
    total_budget = int(profile["build"]["timeout_seconds"])
    deadline = started + total_budget
    try:
        planned = resolve_plan(profile, interface, backend, probe=probe, env=environment, deadline=deadline)
    except BuildError as exc:
        _preflight_failure_receipt(profile, interface, backend, str(exc), expected_plan_sha256)
        raise
    if planned["plan_sha256"] != expected_plan_sha256:
        raise BuildError(
            "build plan identity changed since confirmation "
            f"(planned {expected_plan_sha256[:12]}, now {planned['plan_sha256'][:12]}); re-plan required"
        )
    plan = planned["plan"]
    if not planned["can_build"]:
        raise BuildError("build plan is not buildable: " + "; ".join(planned["blockers"]))

    build_root = Path(plan["build_root"])
    try:
        _assert_absent_and_contained(build_root, Path(plan["lane_root"]))
        build_root.parent.mkdir(parents=True, exist_ok=True)
        os.mkdir(build_root)  # atomic; fails if it already exists
    except FileExistsError:
        raise BuildError(f"build root already exists: {build_root} (no overwrite; use a new attempt id)")
    except OSError as exc:
        raise BuildError(f"cannot create fresh build root {build_root}: {exc}")
    _write_file_api_query(build_root, plan)

    stages: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    artifacts: dict[str, Any] = {}
    source_post_check: dict[str, Any] | None = None

    def failure(stage: str, rc: int, first_error: str, log_path: Path | None, **extra: Any) -> dict[str, Any]:
        receipt = {
            "schema": RECEIPT_SCHEMA,
            "status": "failed",
            "plan_sha256": planned["plan_sha256"],
            "plan": plan,
            "interface": plan["interface"],
            "backend": plan["backend"],
            "source_commit": plan["source_commit"],
            "source_root": plan["source_root"],
            "build_root": str(build_root),
            "stages": stages,
            "checks": checks,
            "failure": {
                "stage": stage,
                "rc": rc,
                "first_error": first_error,
                "log_path": str(log_path) if log_path else None,
                "total_elapsed_s": round(time.monotonic() - started, 3),
                **extra,
            },
            "artifacts": artifacts,
            "cmake_cache": _read_selected_cache(build_root),
            "source_post_check": source_post_check,
            "recorded_at": _now(),
        }
        _write_json(build_root / "build_receipt.json", receipt)
        return receipt

    def stage_timeout() -> int:
        left = deadline - time.monotonic() - STAGE_SHUTDOWN_RESERVE_S
        if left <= 0:
            raise BuildError("cumulative build deadline exhausted before next stage")
        return max(1, int(left))

    stage_specs: list[tuple[str, list[str], Path]] = [
        ("configure", plan["configure_argv"], build_root / "cmake_configure.log"),
        ("build", plan["build_argv"], build_root / "cmake_build.log"),
    ]
    for stage, argv, log_path in stage_specs:
        try:
            timeout = stage_timeout()
        except BuildError as exc:
            return failure("deadline", 0, str(exc), None, outcome="DEADLINE_EXHAUSTED")
        try:
            result = runner.run(argv, timeout=timeout, log_path=log_path, cwd=build_root)
        except Exception as exc:  # noqa: BLE001 -- bounded failure receipt, no retry
            return failure(stage, -1, f"stage launch failed: {exc}", log_path, outcome="LAUNCH_ERROR")
        stages.append(
            {
                "stage": stage,
                "argv": argv,
                "rc": result.rc,
                "elapsed_s": result.elapsed_s,
                "timed_out": bool(getattr(result, "timed_out", False)),
                "cancelled": bool(getattr(result, "cancelled", False)),
                "cleanup_failed": bool(getattr(result, "cleanup_failed", False)),
                "descendants_unresolved": bool(getattr(result, "descendants_unresolved", False)),
                "launch_error": getattr(result, "launch_error", None),
                "log_path": str(result.log_path),
            }
        )
        if result.launch_error:
            return failure(stage, result.rc, result.launch_error, result.log_path, outcome="LAUNCH_ERROR")
        if result.timed_out:
            return failure(stage, result.rc, _first_error_log(result.log_path), result.log_path, outcome="TIMEOUT")
        if result.cancelled:
            return failure(stage, result.rc, "stage cancelled by external SIGTERM", result.log_path, outcome="CANCELLED")
        if result.cleanup_failed or result.descendants_unresolved:
            return failure(stage, result.rc, "process-group cleanup could not be confirmed", result.log_path, outcome="CLEANUP_UNRESOLVED")
        if result.rc != 0:
            return failure(stage, result.rc, _first_error_log(result.log_path), result.log_path, outcome="NONZERO_EXIT")

        if stage == "configure":
            cache = _read_selected_cache(build_root)
            problems = _cache_mismatches(cache, plan["expected_cache"])
            checks.append({"check": "configure_cache", "ok": not problems, "problems": problems, "cache": cache})
            if problems:
                return failure("configure_verify", 1, "; ".join(problems), None, outcome="CACHE_MISMATCH")
            api_problems, api_evidence = _file_api_evidence(build_root, plan)
            checks.append({"check": "file_api_codemodel", "ok": not api_problems, "problems": api_problems, "evidence": api_evidence})
            if api_problems:
                return failure("configure_verify", 1, "; ".join(api_problems), None, outcome="FILE_API_MISMATCH")

    for rel in plan["expected_artifacts"]:
        path = build_root / rel
        if path.is_symlink():
            return failure("artifact_verify", 1, f"artifact is a symlink: {rel}", None)
        if not path.is_file():
            return failure("artifact_verify", 1, f"expected artifact missing: {rel}", None)
        if path.stat().st_size <= 0:
            return failure("artifact_verify", 1, f"artifact is empty: {rel}", None)
        if not os.access(path, os.X_OK):
            return failure("artifact_verify", 1, f"artifact is not executable: {rel}", None)
        artifacts[rel] = {
            "path": str(path),
            "sha256": sha256_file(path),
            "size_bytes": path.stat().st_size,
            "executable": True,
        }

    try:
        source_post_check = _source_post_check(plan, probe, deadline)
    except BuildError as exc:
        return failure("source_post_check", 0, str(exc), None, outcome="POST_CHECK_INCOMPLETE")
    if not all((source_post_check["head_ok"], source_post_check["clean"], source_post_check["selector_ok"])):
        return failure("source_post_check", 1, "source tree changed during build", None, outcome="SOURCE_CHANGED")

    receipt = {
        "schema": RECEIPT_SCHEMA,
        "status": "succeeded",
        "plan_sha256": planned["plan_sha256"],
        "plan": plan,
        "interface": plan["interface"],
        "backend": plan["backend"],
        "source_commit": plan["source_commit"],
        "source_root": plan["source_root"],
        "build_root": str(build_root),
        "stages": stages,
        "checks": checks,
        "failure": None,
        "artifacts": artifacts,
        "cmake_cache": _read_selected_cache(build_root),
        "compiler_identity": {"fortran": plan["compiler"], "c": plan["c_compiler"], "cmake": plan["cmake"]},
        "dependency_identity": plan["dependencies"],
        "environment_identity": plan["environment_identity"],
        "source_post_check": source_post_check,
        "total_elapsed_s": round(time.monotonic() - started, 3),
        "recorded_at": _now(),
    }
    _write_json(build_root / "build_receipt.json", receipt)
    return receipt


def _preflight_failure_receipt(
    profile: dict[str, Any],
    interface: str,
    backend: str | None,
    error: str,
    expected_plan_sha256: str,
) -> None:
    """Best-effort durable receipt when preflight itself fails during execute.

    Only a validated, existing lane-root build parent is used, and the receipt
    is created exclusively (never overwriting earlier evidence).
    """
    raw_parent = Path(profile["build"]["root_parent"])
    lane_root = Path(profile["source"]["lane_root"]).resolve()
    parent = raw_parent.resolve()
    if raw_parent.is_symlink() or not parent.is_dir() or not parent.is_relative_to(lane_root):
        return
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "status": "failed",
        "plan_sha256": expected_plan_sha256,
        "interface": interface,
        "backend": backend,
        "lane": profile["source"]["lane"],
        "source_root": profile["source"]["root"],
        "source_commit": profile["source"]["commit"],
        "attempt": profile["build"]["attempt"],
        "stages": [],
        "checks": [],
        "failure": {"stage": "preflight", "rc": -1, "first_error": error, "log_path": None},
        "artifacts": {},
        "recorded_at": _now(),
    }
    stamp = _now().replace(":", "").replace("-", "")
    target = parent / (
        f"nrg-build-{interface}-{profile['source']['commit'][:12]}-"
        f"{profile['build']['attempt']}-{stamp}.preflight-failure.json"
    )
    payload = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    try:
        with target.open("x", encoding="utf-8") as fh:
            fh.write(payload)
    except FileExistsError:
        return
