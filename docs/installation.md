# Installation and bootstrap

This is the installation sequence for the ordinary laboratory. Native library commands live in [operator provisioning](operator-provisioning.md), not in this guide. Do not reinstall already verified environments merely to synchronize source or reproduce a milestone.

## Prerequisites

Git, Python 3.11+ with venv/pip, and for Pi use Node.js 20+ and a separately installed Pi. Native research also needs NRG source, CMake/build tools, compatible C/Fortran compilers, installed libraries and task_setup. The demonstrated configuration uses WSL2 Ubuntu, Python 3.12.3, Intel ifx 2026.2.0 and GCC 13.3.0; see the provisioning guide for the full versioned reference. Other platforms require their own verification.

## Recommended bootstrap

For each new lane, independently clone LAB and NRG from approved GitHub revisions; keep the exact commits, not just branch names. For the admitted build route use `<lane>/LAB/.local/NRG`, `<lane>/LAB/.venv` and a sibling `<lane>/build`. Keep Science and Development independent. See [operational deployment](operational-deployment.md).

From the fresh LAB clone, after explicit package/network approval:

```bash
python3 scripts/bootstrap.py --dev --init-local-config
```

This provisions the LAB Python environment in editable mode, creates the local config if absent and runs diagnostics. It does not install Pi, compilers, NRG or native libraries. For approved offline provisioning, use the retained wheelhouse and the guide; `scripts/bootstrap.py --offline` disables PEP-517 build isolation, not a general guarantee of network isolation. Existing venvs must not be changed without review. Cantera/visualization are optional scientific dependencies, not prerequisites for a source-only installation.

## Configure NRG

The operator provisions native dependencies once and verifies compiler ABI and package exports. Create the lane-specific build profile from the [portable example](../config/nrg-build-profile.example.toml). The reviewed ordinary build tool compiles the approved source using those installed libraries; no automatic dependency fetching. Once built, select the exact runtime separately. [Configuration](configuration.md) explains both configurations, including the 0D-only profile. The ordinary route does not require the dormant supervisor/CURRENT machinery.

## Manual Python installation

For a fresh ordinary environment only, the equivalent editable package installation is `python -m pip install -e '.[dev]'` in its verified venv after approved dependency provisioning. Use the actual `pyproject.toml` requirements and the reference provisioning procedure. Do not substitute system Python for a lane interpreter.

## Installed commands

`nrg-lab`, `nrg-lab-config`, `nrg-lab-doctor` are the editable-install entry points. Run `python -m pytest -q` with the verified lane interpreter for the default portable profile. Use `nrg-lab-doctor` and `nrg-lab-config validate --no-runtime` for source/configuration checks. Native readiness additionally requires verified executable hashes, compatible task_setup, dynamic linkage, `nrg_lab_info` and the actual required interface. A passing doctor is not native execution or science qualification.

## Windows 11 / WSL2

Use Linux filesystem paths rather than Windows-mounted build/run directories where practical. Initialize Intel runtime variables in the same shell that starts Pi. The [earlier manual WSL2 procedure](wsl2-deployment.md) is useful historical troubleshooting, not the current provisioning or agent build recipe.

## Pi

Continue to [getting started](getting-started.md) for the operator-owned build/runtime configuration switch and first scientific mission. Do not invoke historical commissioning extensions as ordinary tools.
