"""Digest-pinned, offline pytest environment for the Development receiver.

The local dependency snapshot is an explicit trust input, not a package-index
signature. No pip, package resolution, downloads, or system-site fallback.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import time
from typing import Callable

SCHEMA = "nrg-offline-test-environment/1"
MAX_FILES = 6000
MAX_BYTES = 64 * 1024**2
MAX_MANIFEST = 2 * 1024**2
ROOTS = frozenset({"pytest", "_pytest", "pluggy", "iniconfig", "packaging", "pygments", "py.py"})
DIST = re.compile(r"(?:pytest|pluggy|iniconfig|packaging|pygments)-[A-Za-z0-9._+!-]+\.dist-info\Z")
HEX = re.compile(r"[a-f0-9]{64}\Z")


class OfflineEnvironmentError(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise OfflineEnvironmentError(message)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_root(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    require(path.resolve() == path, "symlinked dependency/root path refused")
    return path


def member(name: str) -> PurePosixPath:
    require(isinstance(name, str) and len(name) <= 512 and "\\" not in name,
            "invalid dependency member name")
    p = PurePosixPath(name)
    require(not p.is_absolute() and p.as_posix() == name and p.parts
            and all(part not in ("", ".", "..", "__pycache__") for part in p.parts)
            and (p.parts[0] in ROOTS or DIST.fullmatch(p.parts[0]))
            and p.suffix.lower() not in {".pth", ".pyc", ".pyo", ".so", ".dll", ".exe"}
            and (p.parts[0] != "py.py" or len(p.parts) == 1),
            "dependency member outside the pure-Python allowlist")
    return p


def read_regular(path: Path, limit: int) -> bytes:
    path = safe_root(path)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_size <= limit,
                "nonregular or oversized dependency input")
        with os.fdopen(os.dup(fd), "rb") as handle:
            raw = handle.read(limit + 1)
        require(len(raw) <= limit and len(raw) == st.st_size, "dependency input size changed")
        return raw
    finally:
        os.close(fd)


def canonical(obj) -> bytes:
    return (json.dumps(obj, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def test_environment() -> dict[str, str]:
    """Closed child environment: no PYTHONPATH, pytest options or transport secrets."""
    return {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8", "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_ALLOW_PROTOCOL": "file", "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}


def interpreter_identity(python: Path, timeout: float = 10.0) -> dict:
    python = Path(python).absolute()
    require(python.is_file(), "pinned Python missing")
    real = python.resolve()
    raw = read_regular(real, MAX_BYTES)
    proc = subprocess.run([str(python), "-I", "-c",
        "import json,sys; print(json.dumps([list(sys.version_info[:3]),sys._base_executable]))"],
        env=test_environment(), capture_output=True, timeout=timeout, check=True)
    version, base = json.loads(proc.stdout)
    base_digest = digest(read_regular(Path(base).resolve(), MAX_BYTES))
    return {"version": version, "sha256": digest(raw), "base_sha256": base_digest}


def create_snapshot(*, site: Path, hashes: dict, destination: Path, python: Path,
                    pytest_version: str = "8.3.5", remaining: Callable[[str], float] | None = None) -> str:
    """Copy only the pre-recorded dependency bytes to a fresh trusted snapshot."""
    remaining = remaining or (lambda phase: 60.0)
    site = safe_root(site)
    destination = safe_root(destination)
    require(type(hashes) is dict and 0 < len(hashes) <= MAX_FILES, "invalid dependency inventory")
    require(all(isinstance(v, str) and HEX.fullmatch(v) for v in hashes.values()), "invalid dependency digest")
    for key in hashes:
        member(key)
    identity = interpreter_identity(python, min(10.0, remaining("interpreter pin")))
    destination.mkdir(parents=False, exist_ok=False)
    files = destination / "files"
    files.mkdir()
    total = 0
    records = {}
    for name, expected in sorted(hashes.items()):
        remaining("dependency snapshot")
        raw = read_regular(site / member(name), MAX_BYTES - total)
        require(digest(raw) == expected, "dependency source digest mismatch: " + name)
        total += len(raw)
        target = files / member(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as f:
            f.write(raw)
        target.chmod(0o444)
        records[name] = {"sha256": expected, "size": len(raw)}
    manifest = canonical({"schema": SCHEMA, "python": identity, "pytest": pytest_version, "files": records})
    require(len(manifest) <= MAX_MANIFEST, "dependency manifest exceeds cap")
    path = destination / "manifest.json"
    with path.open("xb") as f:
        f.write(manifest)
    path.chmod(0o444)
    return digest(manifest)


class OfflineVenvFactory:
    """Receiver factory; reconstruct on every attempt, fail closed on any drift."""

    def __init__(self, snapshot: Path, manifest_sha256: str, *, pytest_version: str = "8.3.5"):
        self.snapshot = safe_root(snapshot)
        self.manifest_sha256 = manifest_sha256
        self.pytest_version = pytest_version
        self._manifest()

    def _manifest(self):
        raw = read_regular(self.snapshot / "manifest.json", MAX_MANIFEST)
        require(digest(raw) == self.manifest_sha256, "offline manifest digest mismatch")
        data = json.loads(raw)
        require(canonical(data) == raw and set(data) == {"schema", "python", "pytest", "files"}
                and data["schema"] == SCHEMA and data["pytest"] == self.pytest_version,
                "offline manifest schema/version mismatch")
        py = data["python"]
        require(set(py) == {"version", "sha256", "base_sha256"} and isinstance(py["version"], list)
                and len(py["version"]) == 3 and all(type(x) is int for x in py["version"])
                and HEX.fullmatch(py["sha256"]) and HEX.fullmatch(py["base_sha256"]), "invalid Python pin")
        files = data["files"]
        require(type(files) is dict and 0 < len(files) <= MAX_FILES, "invalid offline file inventory")
        total = 0
        for name, record in files.items():
            member(name)
            require(set(record) == {"sha256", "size"} and type(record["size"]) is int
                    and record["size"] >= 0 and HEX.fullmatch(record["sha256"]),
                    "invalid offline file record")
            total += record["size"]
        require(total <= MAX_BYTES, "offline manifest total exceeds cap")
        return data

    def __call__(self, child_root: Path, python_bin: str, *, remaining=None) -> Path:
        child = safe_root(child_root)
        require(child.is_dir() and not self.snapshot.is_relative_to(child)
                and not child.is_relative_to(self.snapshot), "offline snapshot overlaps candidate")
        end = time.monotonic() + 60.0
        outer = remaining or (lambda phase: 60.0)

        def budget(phase):
            n = min(end - time.monotonic(), outer(phase))
            require(math.isfinite(n) and n > 0, "offline environment deadline: " + phase)
            return n

        data = self._manifest()
        require(interpreter_identity(Path(python_bin), min(10.0, budget("Python verification"))) == data["python"],
                "offline environment Python pin mismatch")
        venv = child / ".venv"
        require(not venv.exists() and not venv.is_symlink(), "offline candidate venv already exists")
        subprocess.run([python_bin, "-I", "-m", "venv", "--copies", "--without-pip", str(venv)],
                       cwd=child, env=test_environment(), capture_output=True,
                       check=True, timeout=budget("venv creation"))
        major, minor = data["python"]["version"][:2]
        site = safe_root(venv / "lib" / f"python{major}.{minor}" / "site-packages")
        require(site.is_dir() and not any(site.iterdir()), "new venv site-packages not empty")
        for name, record in sorted(data["files"].items()):
            budget("verified dependency copy")
            raw = read_regular(self.snapshot / "files" / member(name), record["size"])
            require(len(raw) == record["size"] and digest(raw) == record["sha256"],
                    "offline dependency drift: " + name)
            target = site / member(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as handle:
                handle.write(raw)
            require(digest(read_regular(target, record["size"])) == record["sha256"],
                    "offline dependency copy mismatch")
        py = venv / "bin" / "python"
        proc = subprocess.run([str(py), "-c", "import json,sys,pytest; print(json.dumps([sys.prefix,pytest.__version__,pytest.__file__]))"],
                              cwd=child, env=test_environment(), capture_output=True,
                              timeout=budget("offline import verification"), check=True)
        prefix, version, module = json.loads(proc.stdout)
        require(Path(prefix) == venv and version == self.pytest_version
                and Path(module).resolve().is_relative_to(site), "offline pytest import pin mismatch")
        self.verify(child, py, remaining=budget)
        return py

    def verify(self, child_root: Path, python: Path, *, remaining=None) -> None:
        """Check the installed bytes before discarding a test environment."""
        remaining = remaining or (lambda phase: 60.0)
        data = self._manifest()
        venv = safe_root(Path(child_root) / ".venv")
        require(Path(python) == venv / "bin" / "python", "unexpected venv interpreter")
        cfg = read_regular(venv / "pyvenv.cfg", 16384).decode("utf-8")
        require(sum(line.strip().lower() == "include-system-site-packages = false"
                    for line in cfg.splitlines()) == 1, "system-site fallback refused")
        require(digest(read_regular(python.resolve(), MAX_BYTES)) == data["python"]["base_sha256"],
                "candidate interpreter digest mismatch")
        major, minor = data["python"]["version"][:2]
        site = safe_root(venv / "lib" / f"python{major}.{minor}" / "site-packages")
        observed = set()
        for directory, dirs, names in os.walk(site, followlinks=False):
            remaining("dependency readback")
            require(not any((Path(directory) / d).is_symlink() for d in dirs),
                    "symlinked installed dependency directory")
            for name in names:
                path = Path(directory) / name
                rel = path.relative_to(site).as_posix()
                require(rel in data["files"], "unexpected installed dependency member: " + rel)
                record = data["files"][rel]
                require(digest(read_regular(path, record["size"])) == record["sha256"],
                        "installed dependency changed: " + rel)
                observed.add(rel)
        require(observed == set(data["files"]), "installed dependency inventory incomplete")
