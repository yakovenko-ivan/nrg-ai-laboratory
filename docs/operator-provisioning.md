# Operator provisioning for agent-operated NRG builds

**Reference configuration: 2026-12-09.** Demonstrated in Development for a combined Intel Fortran Release build of NRG and its 0D ignition-delay interface. The installed configuration was independently reproduced in Science on the same host; see [release record](release-v0.8.0.md). This guide describes a versioned installation procedure, not a grant to install software, compile, run a campaign or publish a release.

## 1. Responsibility and installation model

The operator provisions the compiler, CMake/Ninja, Python and Pi environments, and the optional native dependencies used by NRG. The laboratory plans and executes approved NRG builds using those already installed dependencies. It does not install or update packages, call `sudo`, download dependency source, modify package exports, or fall back silently to another library or compiler. Missing or incompatible prerequisites are a preflight STOP, not a request for the agent to repair the system.

NRG has two optional external capabilities of interest: CVODE (provided by SUNDIALS) and CGNS field output (with HDF5). HDF5 is a transitive CGNS dependency. NRG's existing bundled CGNS option remains available for separately approved manual use; the reviewed agent-operated route uses the installed packages only. NRG source need not be modified to enable these options. The initial reviewed build tool admits the 0D selector and checks the full installed dependency stack; do not infer that a dependency-free or 1D tool profile has been qualified simply because CMake supports it.

Use independent LAB and NRG clones, Python virtual environments, build/runtime/state directories in Science and Development. Versioned, operator-owned native installations may be shared on the same host. This is reproducible environment separation, not OS-level security isolation. A shared dependency update is a new environment identity for both lanes and must be recorded before either lane uses it.

## 2. Reference versions and layout

| Component | Reference configuration |
|---|---|
| OS | Ubuntu under WSL2; Linux filesystem for source/build/output |
| Fortran | Intel oneAPI ifx 2026.2.0 |
| C | GCC 13.3.0 |
| Build tools | CMake 3.28.3; Ninja 1.11.1 |
| SUNDIALS | 7.7.0; static, double precision, 64-bit indices, CVODE and F2003 interfaces |
| HDF5 | 1.14.6; static C library |
| CGNS | 4.5.2; static C library with HDF5 support |
| Python | 3.12.3, a separate `.venv` for each LAB clone |
| Python reference/analysis | Cantera 3.2.0, NumPy 2.5.5, SciPy 1.18.1, pandas 3.1.2, Matplotlib 3.11.2, h5py 3.16.0, pytest 8.3.5 |

Use the following example installation prefixes (change them deliberately in the local build profile if necessary):

```text
/opt/nrg-dependencies/
  sundials-7.7.0-ifx/
    include/sundials/sundials_config.h
    fortran/*.mod
    lib/libsundials_*.a
    lib/cmake/sundials/SUNDIALSConfig.cmake
  hdf5-1.14.6/
    include/H5public.h
    lib/libhdf5.a
    cmake/hdf5-config.cmake
  cgns-4.5.2/
    include/cgnslib.h
    lib/libcgns.a
    lib/cmake/cgns/cgns-config.cmake
```

Distribution-provided packages can be used in other profiles if their actual ABI, Fortran module compiler compatibility, imported targets and link paths satisfy the requested build. The reference profile specifically uses the above static installations. Do not mix ifx-generated `.mod` files with gfortran, or silently change SUNDIALS precision/index width. A new compiler or dependency version is a distinct configuration requiring its own verification.

## 3. Prepare the operator shell and verified source

All commands in this guide are for an operator-controlled Linux shell, not the agent's read-only shell. Stop at any nonzero command; retain the build/log evidence and investigate before retrying. Do not overwrite an existing prefix or reuse another compiler's build cache. For fresh hosts, obtain Git, CMake, Ninja, GCC, Python/venv/pip, Intel oneAPI and Pi using their approved installation sources; record the actual versions. The following assumes they are already installed.

```bash
source /opt/intel/oneapi/setvars.sh
command -v ifx
ifx --version
gcc --version
cmake --version
ninja --version
python3 --version
```

Start Pi from this same initialized shell when an ifx build or runtime is needed. A different shell or already-running dashboard/service does not automatically inherit this environment. In particular, check `libiomp5.so` and other runtime libraries using `ldd` on the actual executables before execution.

Obtain the exact upstream source releases. Record source URL, archive SHA-256, license and extraction identity. Use the operator-approved checksum manifest; do not treat a directory name as proof of authenticity. For HDF5 and CGNS, the pinned NRG source (`f242e4e9a0950d3c7d6d12e2ca78f16041b652af`, `cmake/NRGCGNSDependencies.cmake`) records:

| Source archive | SHA-256 in NRG pin |
|---|---|
| [HDF5 1.14.6](https://github.com/HDFGroup/hdf5/releases/download/hdf5_1.14.6/hdf5-1.14.6.tar.gz) | `e4defbac30f50d64e1556374aa49e574417c9e72c6b1de7a4ff88c4b1bea6e9b` |
| [CGNS 4.5.2](https://github.com/CGNS/CGNS/archive/refs/tags/v4.5.2.tar.gz) | `95075e1fd0b51d97b1b96b73ebe03b1a551fbcc9cd2b2b6f487ccccedcff5964` |

Use the [SUNDIALS upstream releases](https://github.com/LLNL/sundials/releases) for 7.7.0 and verify the archive against the approved digest before unpacking. The December Development installation reused retained source trees; their original archive digests were not independently re-established in that provisioning operation. Do not invent a SUNDIALS source digest or claim a clean upstream download was demonstrated.

Place verified extracted source trees at operator-selected paths. The following examples assume `SUNDIALS_SRC`, `HDF5_SRC`, and `CGNS_SRC` are absolute paths to those trees. Use fresh scratch directories, owned by the operator. Save configure/build/install logs and `CMakeCache.txt` for each package. No LAB or NRG source changes are necessary.

```bash
work=$(mktemp -d "$HOME/nrg-deps.XXXXXX")
sundials=/opt/nrg-dependencies/sundials-7.7.0-ifx
hdf5=/opt/nrg-dependencies/hdf5-1.14.6
cgns=/opt/nrg-dependencies/cgns-4.5.2

# Check that the source paths are correct before proceeding.
for src in "$SUNDIALS_SRC" "$HDF5_SRC" "$CGNS_SRC"; do
    test -f "$src/CMakeLists.txt" || printf 'STOP: missing source: %s\n' "$src"
done
# All three prefixes must be absent for a fresh installation.
# If any exists (including a symlink), inspect and verify it instead of replacing it.
```

## 4. Build and install SUNDIALS/CVODE

The following options reproduce the reference SUNDIALS configuration. The Fortran module ABI matters: use the same compatible ifx compiler that will compile NRG. Build as an unprivileged user. Stage installation with `DESTDIR`; inspect the staged contents before the operator copies them to a new versioned root.

```bash
cmake -S "$SUNDIALS_SRC" -B "$work/build-sundials" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_COMPILER=/usr/bin/gcc \
    -DCMAKE_Fortran_COMPILER="$(command -v ifx)" \
    -DCMAKE_INSTALL_PREFIX="$sundials" -DCMAKE_INSTALL_LIBDIR=lib \
    -DSUNDIALS_PRECISION=double -DSUNDIALS_INDEX_SIZE=64 \
    -DSUNDIALS_ENABLE_FORTRAN=ON -DSUNDIALS_ENABLE_CVODE=ON \
    -DSUNDIALS_ENABLE_CVODES=OFF -DSUNDIALS_ENABLE_ARKODE=OFF \
    -DSUNDIALS_ENABLE_IDA=OFF -DSUNDIALS_ENABLE_IDAS=OFF \
    -DSUNDIALS_ENABLE_KINSOL=OFF -DSUNDIALS_ENABLE_MPI=OFF \
    -DSUNDIALS_ENABLE_C_EXAMPLES=OFF \
    -DSUNDIALS_ENABLE_FORTRAN_EXAMPLES=OFF \
    -DSUNDIALS_ENABLE_EXAMPLES_INSTALL=OFF \
    -DBUILD_STATIC_LIBS=ON -DBUILD_SHARED_LIBS=OFF &&
cmake --build "$work/build-sundials" --parallel 4 &&
DESTDIR="$work/stage" cmake --install "$work/build-sundials"
```

Review staged files, then use the following installation pattern for this and each later package. Only the copy into the shared prefix requires administrative privileges. The destination must be absent; no in-place package upgrades.

```bash
sudo mkdir -p /opt/nrg-dependencies
if [ ! -e "$sundials" ] && [ ! -L "$sundials" ] &&
   [ -f "$work/stage$sundials/lib/cmake/sundials/SUNDIALSConfig.cmake" ]; then
    sudo cp -a --no-preserve=ownership "$work/stage$sundials" "$sundials"
else
    printf 'STOP: missing staged package or destination already exists.\n'
fi
```

Verify active preprocessor definitions (not examples in comments):

```bash
grep -E '^#define SUNDIALS_(VERSION |DOUBLE_PRECISION |INT64_T )' \
    "$sundials/include/sundials/sundials_config.h"
```

Expected: `SUNDIALS_VERSION "7.7.0"`, `SUNDIALS_DOUBLE_PRECISION 1`, `SUNDIALS_INT64_T 1`.

The required Fortran modules are in `fortran/`, not `include/`:

- `fcvode_mod.mod`
- `fnvector_serial_mod.mod`
- `fsunmatrix_dense_mod.mod`
- `fsunlinsol_dense_mod.mod`

Verify the six imported targets used by NRG at configuration time: `SUNDIALS::cvode`, `SUNDIALS::nvecserial`, `SUNDIALS::fcvode_mod`, `SUNDIALS::fnvecserial_mod`, `SUNDIALS::fsunmatrixdense_mod`, `SUNDIALS::fsunlinsoldense_mod`. Verify the eight installed archive files `libsundials_{cvode,nvecserial,sunmatrixdense,sunlinsoldense,fcvode_mod,fnvecserial_mod,fsunmatrixdense_mod,fsunlinsoldense_mod}.a` in `lib/`, and allow their legitimate additional transitive dependencies. A package-config text search alone cannot demonstrate that imported targets resolve.

## 5. Build and install HDF5

CGNS uses the C API; the Fortran/C++/Java bindings and optional compression, parallel and tool components are not needed for this reference profile.

```bash
cmake -S "$HDF5_SRC" -B "$work/build-hdf5" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=/usr/bin/gcc \
    -DCMAKE_INSTALL_PREFIX="$hdf5" -DCMAKE_INSTALL_LIBDIR=lib \
    -DBUILD_SHARED_LIBS=OFF -DBUILD_STATIC_LIBS=ON -DBUILD_TESTING=OFF \
    -DHDF5_BUILD_FORTRAN=OFF -DHDF5_BUILD_CPP_LIB=OFF \
    -DHDF5_BUILD_JAVA=OFF -DHDF5_BUILD_HL_LIB=OFF \
    -DHDF5_BUILD_TOOLS=OFF -DHDF5_BUILD_EXAMPLES=OFF \
    -DHDF5_BUILD_GENERATORS=OFF -DHDF5_ENABLE_PARALLEL=OFF \
    -DHDF5_ENABLE_Z_LIB_SUPPORT=OFF -DHDF5_ENABLE_SZIP_SUPPORT=OFF \
    -DHDF5_ENABLE_PLUGIN_SUPPORT=OFF -DHDF5_NO_PACKAGES=ON &&
cmake --build "$work/build-hdf5" --parallel 4 &&
DESTDIR="$work/stage" cmake --install "$work/build-hdf5"
```

After reviewing the staged contents, install as in section 4, using `$hdf5` as the destination and verifying `cmake/hdf5-config.cmake`. Check `lib/libhdf5.a` and `include/H5public.h`; the active `H5_VERS_MAJOR`, `H5_VERS_MINOR`, `H5_VERS_RELEASE` must be 1, 14 and 6. The installed config directory is `cmake/` at the prefix root in this profile, not `lib/cmake/hdf5/`.

## 6. Build and install CGNS with HDF5

Use the installed HDF5 prefix explicitly. Require the configure log to identify the intended HDF5 version and include directory, and the HDF5 static target. The following options are consistent with the reference NRG dependency configuration and successful standalone package installation. An unused CMake variable warning must be evaluated against actual generated targets; it is not evidence that the option took effect.

```bash
cmake -S "$CGNS_SRC" -B "$work/build-cgns" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=/usr/bin/gcc \
    -DCMAKE_INSTALL_PREFIX="$cgns" -DCMAKE_INSTALL_LIBDIR=lib \
    -DCMAKE_PREFIX_PATH="$hdf5" -DHDF5_DIR="$hdf5/cmake" \
    -DCGNS_ENABLE_HDF5=ON -DCGNS_ENABLE_FORTRAN=OFF \
    -DCGNS_BUILD_SHARED=OFF -DCGNS_USE_SHARED=OFF \
    -DCGNS_ENABLE_TESTS=OFF -DCGNS_BUILD_TESTING=OFF \
    -DCGNS_BUILD_CGNSTOOLS=OFF -DCGNS_ENABLE_PARALLEL=OFF \
    -DHDF5_NEED_MPI=OFF -DHDF5_NEED_ZLIB=OFF -DHDF5_NEED_SZIP=OFF &&
cmake --build "$work/build-cgns" --parallel 4 &&
DESTDIR="$work/stage" cmake --install "$work/build-cgns"
```

After review, use the same absent-prefix installation pattern with `$cgns` and `lib/cmake/cgns/cgns-config.cmake`. Verify `lib/libcgns.a` and the active `#define CGNS_VERSION 4520` in `include/cgnslib.h`. CGNS 4.5.2's installed CMake version metadata in the reference installation advertises `4.5`, not `4.5.2`. Use the exact configuration directory, version header and hashes; do not reject this known package solely because `find_package(cgns 4.5.2 EXACT ...)` fails.

### 6.1. Required transitive dependency check and conditional metadata repair

The December installation exported an `INTERFACE_LINK_LIBRARIES` expression in `cgns-targets.cmake` referring to `hdf5-static`, but `cgns-config.cmake` did not import the HDF5 target. In a separate consuming project, `find_package(cgns CONFIG ...)` then generated `-lhdf5-static` instead of the absolute HDF5 archive. Passing `HDF5_DIR` alone does not import HDF5. The NRG configure stage succeeded, but the build tool correctly refused compilation.

Inspect the actual export; CMake may serialize `$` as `\$`, so inspect the semantic target/dependency rather than relying on one exact text representation. **Do not weaken the link validator, create arbitrary library symlinks or change NRG source.** If the installed package already resolves HDF5 correctly, no repair is needed.

For this exact static installation, the operator-verified remedy was to prepend the following block to the installed `cgns-config.cmake`, before its target exports are included. Keep the unmodified config and a hash of both versions in the private provisioning record. Review the corrected file and apply it once with operator authorization; never apply blindly to other versions/layouts. Substitute the actual approved prefix if different.

```cmake
include(CMakeFindDependencyMacro)
find_dependency(HDF5 1.14.6 EXACT CONFIG REQUIRED COMPONENTS C static
    PATHS "/opt/nrg-dependencies/hdf5-1.14.6/cmake" NO_DEFAULT_PATH)
if(NOT TARGET hdf5-static)
    message(FATAL_ERROR "Expected installed HDF5 target hdf5-static is missing")
endif()
get_target_property(_nrg_hdf5_archive hdf5-static IMPORTED_LOCATION_RELEASE)
if(NOT _nrg_hdf5_archive STREQUAL "/opt/nrg-dependencies/hdf5-1.14.6/lib/libhdf5.a")
    message(FATAL_ERROR "Unexpected HDF5 archive: ${_nrg_hdf5_archive}")
endif()
unset(_nrg_hdf5_archive)
```

The reference repair modified only package metadata, not library bytes. This is host provisioning, not a LAB or NRG source patch. Verify the corrected export independently before using it. In a fresh temporary CMake consumer, request **only** the CGNS package, not an earlier manual HDF5 import. For example, use the following `CMakeLists.txt` with a `probe.c` containing `int main(void) { return 0; }`:

```cmake
cmake_minimum_required(VERSION 3.20)
project(NRGDependencyResolution LANGUAGES C)
find_package(cgns CONFIG REQUIRED
    PATHS "/opt/nrg-dependencies/cgns-4.5.2/lib/cmake/cgns" NO_DEFAULT_PATH)
if(NOT TARGET CGNS::cgns_static OR NOT TARGET hdf5-static)
    message(FATAL_ERROR "Expected CGNS/HDF5 imported targets are missing")
endif()
add_executable(dependency_resolution_probe probe.c)
target_link_libraries(dependency_resolution_probe PRIVATE CGNS::cgns_static)
```

Configure with Ninja/Release, explicit approved `-Dcgns_DIR=...` and `-DHDF5_DIR=...`, and `-DCMAKE_FIND_USE_PACKAGE_REGISTRY=OFF -DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=OFF -DFETCHCONTENT_FULLY_DISCONNECTED=ON`. Use a fresh build directory. The generated link command or CMake File API codemodel-v2 target `link.commandFragments` must contain the exact `libcgns.a` and `libhdf5.a` paths; unresolved `-lhdf5-static` is a STOP. For Ninja, `ninja -C <probe-build> -t commands dependency_resolution_probe` is a read-only command listing, not a build. Retain the configure and link-resolution evidence. This verifies package resolution; the actual NRG compilation verifies build compatibility. A CGNS field-write/readback remains a separate runtime check.

## 7. Provision Python separately in both lanes

For an existing pinned `.venv`, do not rerun bootstrap or change the interpreter merely to add analysis packages. The demonstrated provisioning used `ensurepip --default-pip` in each existing venv, a single operator-created wheelhouse, and offline installation into each venv independently. For a fresh installation create a venv per clone and follow the applicable LAB bootstrap procedure once. Do not share a venv directory or fall back to system Python.

For the reference environment, from an operator shell with `science` and `dev` set to the absolute paths of the two lane-specific `.venv/bin/python` launchers, use an approved wheelhouse. The following pins the demonstrated direct package versions; resolve and retain the complete transitive manifest for reproducibility. For a new environment, the current LAB `pyproject.toml` requirements also apply.

```bash
wheels=$(mktemp -d "$HOME/nrg-python-wheels.XXXXXX")
packages=(numpy==2.5.5 scipy==1.18.1 pandas==3.1.2 matplotlib==3.11.2
          cantera==3.2.0 h5py==3.16.0 pytest==8.3.5)
"$science" -I -m ensurepip --default-pip &&
"$dev" -I -m ensurepip --default-pip &&
"$dev" -I -m pip --isolated download --index-url https://pypi.org/simple \
    --only-binary=:all: --dest "$wheels" "${packages[@]}" &&
"$science" -I -m pip --isolated install --no-index --find-links "$wheels" "${packages[@]}" &&
"$dev" -I -m pip --isolated install --no-index --find-links "$wheels" "${packages[@]}"
```

The download is an explicit operator network action. An offline host can use a verified wheelhouse instead. Retain wheel hashes and each `pip freeze` output privately. The above reference versions were successfully installed and imported in both lanes; the exact transitive resolver output depends on the wheelhouse. For each venv run `python -I -m pip check` and an isolated import check of all seven packages; verify `sys.prefix` and package versions. Cantera is optional for building NRG, but required for the planned reference comparisons. Do not silently substitute a different mechanism or Python package.

## 8. Configure the agent build profile

See the [example profile](../config/nrg-build-profile.example.toml). Copy it to the invoking LAB's ignored `.local/build_profiles/` directory, replace the example paths and pin with reviewed actual values, and set `[build].profile` in `config/laboratory.local.toml` to its absolute path. Preserve unrelated local settings. The reviewed bridge requires the invoking LAB's own `config/laboratory.toml`, `config/laboratory.local.toml`, `.venv`, NRG checkout `LAB/.local/NRG`, and a separate sibling `build/` directory. Create that build parent if absent. Use the correct lane label; the example is not an authorization record until the operator configures and approves it locally.

The demonstrated build selects Release/Ninja, four jobs, 1200 s total backend budget, 5 GiB free-space preflight (not a hard quota), `NRG_ENABLE_OPENMP=ON`, `NRG_ENABLE_CVODE=ON`, `NRG_ENABLE_CGNS=ON`, `NRG_USE_SYSTEM_CGNS=ON`, `NRG_ENABLE_CHEMISTRY_PROFILE=OFF`, and disconnected FetchContent. The 0D CMake selector is `src/tests/classic_tests/0D_ignition_delay_campaign.f90` relative to `package_interface/`. The repository-relative source path includes `package_interface/`.

Pi uses `nrg_build_plan(interface="0d_ignition_delay", backend="ifx")` and, following inspection, `nrg_build_execute` with the full matching `expected_plan_sha256` and interactive operator confirmation. No arbitrary command/flag/path parameter is exposed. Source, tool/environment identities, dependencies, configuration and attempt identify the build. A fresh root is required. Any STOP preserves the evidence; a new attempt requires explicit operator approval and a fresh plan, not an automatic retry.

The resulting `bin/Release/computing_module` and `bin/Release/package_interface_0D_ignition_delay_campaign` must be regular executable files with recorded hashes. Check `ldd` for missing dynamic dependencies. The build tool does not select a runtime. Runtime selection and scientific execution remain separate approved operations. The conventional config lists 1D as well as 0D; do not point the 1D entry at a dummy executable to satisfy generic preparation validation. A reviewed 0D-only operating configuration or a subsequently qualified 1D build is required before generic preparation validation if that entry is unavailable.

## 9. Installation evidence and boundaries

Retain source/archive identities, exact toolchain versions, configure cache/options, installed headers, modules, archives and CMake configuration hashes, package-export correction and its verification, and the build receipt. Check the actual environment at each lane's build. Do not store machine-local paths, raw logs, local profiles, credentials, binaries or scientific output in public Git history. Publish the portable guide and configuration example; keep the exact local manifest and evidence in operator custody.

The combined Development build demonstrates this particular configuration, not every platform or compiler. The commands above consolidate the observed successful provisioning operations and the tested repair; they are not a claim that a new-machine install from fresh downloaded archives has already been executed. Science independently built the published candidate and used its own runtime in KSC25. This does not qualify a fresh installation on another host. See [development and release workflow](development-release-workflow.md) and [build milestone](nrg-build-milestone.md).
