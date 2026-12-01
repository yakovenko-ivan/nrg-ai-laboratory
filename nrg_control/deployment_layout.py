"""Pure construction of the proposed permanent lane registry.

This never creates, moves or adopts workspaces. Actual installed Git metadata,
venv prefixes, NRG source/build and release manifest must be checked by the
subsequent deployment controller before granting any execution.
"""
from pathlib import Path
from .workspaces import WorkspaceRegistry, REGISTRY_SCHEMA, WorkspaceError


def planned_roots(home):
    p=Path(home)
    if not p.is_absolute() or p.resolve()!=p:
        raise WorkspaceError('home must be an absolute nonsymlinked local path')
    return {k:p/v for k,v in {'science':'nrg-lab-science','development':'nrg-lab-dev',
        'controller':'nrg-lab-supervisor','evidence':'nrg-lab-evidence',
        'legacy':'projects/nrg-ai-laboratory'}.items()}


def registry_document(home, *, release_id, lab_commit, nrg_commit, nrg_build_sha256,
                      science_policy_sha256, development_policy_sha256):
    """Construct only from actual reviewed pins (no placeholder fallback)."""
    roots=planned_roots(home)
    if any(v is None or v=='' for v in (release_id,lab_commit,nrg_commit,nrg_build_sha256,science_policy_sha256,development_policy_sha256)):
        raise WorkspaceError('actual release, LAB, NRG, build and policy pins required')
    rows=[]
    for lane,policy in [('development',development_policy_sha256),('science',science_policy_sha256)]:
        root=roots[lane]; source=root/'LAB'
        d={'workspace_id':lane,'lane':lane,'profile':lane,'root':str(root),
           'source_root':str(source),'git_dir':str(source/'.git'),'venv_python':str(source/'.venv/bin/python'),
           'runtime_root':str(root/'runtime'),'state_root':str(root/'state'),'tool_policy_sha256':policy,
           'lab_commit':lab_commit,'nrg_commit':nrg_commit}
        if lane=='science': d.update(release_id=release_id,release_store_root=str(root/'releases'),nrg_build_sha256=nrg_build_sha256)
        rows.append(d)
    doc={'schema':REGISTRY_SCHEMA,'registry_id':'permanent-local-lab','development_root':str(roots['development']),'workspaces':rows}
    WorkspaceRegistry(doc)
    return doc

# An inert staging plan is deliberately NOT an admission registry.
STAGING_SCHEMA = 'nrg-local-staging-plan/1'
DORMANT = ('native_execution', 'remote_execution', 'advisor_publish',
           'advisor_receive', 'specialist_dispatch', 'release_adoption')
PIN_FIELDS = {'lab_commit', 'nrg_commit', 'python_sha256', 'python_version',
              'policy_sha256', 'pytest_version'}


def staging_document(home, *, lane_pins):
    """Construct an inert plan; no fake binary or release pins, no authority."""
    import re
    roots = planned_roots(home)
    if set(lane_pins) != {'science', 'development'}:
        raise WorkspaceError('exactly two staging lanes required')
    rows = {}
    for lane, pins in lane_pins.items():
        if set(pins) != PIN_FIELDS:
            raise WorkspaceError('unexpected staging pins')
        for name, length in [('lab_commit', 40), ('nrg_commit', 40),
                             ('python_sha256', 64), ('policy_sha256', 64)]:
            if not isinstance(pins[name], str) or not re.fullmatch('[0-9a-f]{%d}' % length, pins[name]):
                raise WorkspaceError('invalid staging pin: ' + name)
        version = pins['python_version']
        if not isinstance(version, list) or len(version) != 3 or any(type(x) is not int or x < 0 for x in version):
            raise WorkspaceError('invalid interpreter version pin')
        if pins['pytest_version'] != '8.3.5':
            raise WorkspaceError('staging requires pinned pytest 8.3.5')
        root = roots[lane]
        rows[lane] = {**pins, 'python_version': list(version), 'root': str(root),
                      'lab': str(root/'LAB'), 'nrg': str(root/'LAB/.local/NRG'),
                      'python': str(root/'LAB/.venv/bin/python'),
                      'runtime': str(root/'runtime'), 'state': str(root/'state'),
                      'build': str(root/'build'),
                      'policy': str(roots['controller']/'policies'/f'{lane}.json')}
    return {'schema': STAGING_SCHEMA, 'home': str(Path(home)), 'lanes': rows,
            'authority': 'none', 'disabled': list(DORMANT),
            'controller': str(roots['controller']), 'evidence': str(roots['evidence']),
            'release_store': str(roots['science']/'releases')}


def verify_staging(document):
    """Cooperative installed-layout preflight, not native admission or a sandbox.

    Launch only a bounded probe with the trusted pinned interpreter. The
    bootstrap must separately verify its offline dependency snapshot.
    """
    import hashlib
    import json
    import os
    import subprocess
    from .offline_env import test_environment

    def require(ok, message):
        if not ok:
            raise WorkspaceError(message)

    def directory(path):
        require(path.resolve() == path and path.is_dir(), 'missing or aliased directory: ' + str(path))

    def regular(path):
        require(path.resolve() == path and path.is_file() and path.stat().st_nlink == 1,
                'missing, linked or nonregular file: ' + str(path))

    def digest(path):
        regular(path)
        with path.open('rb') as handle:
            return hashlib.file_digest(handle, 'sha256').hexdigest()

    def git(root, *args):
        try:
            result = subprocess.run(['git', '-C', str(root), *args], env=test_environment(),
                                    capture_output=True, text=True, timeout=30, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorkspaceError('Git staging check failed: ' + ' '.join(args)) from exc
        return result.stdout.strip()

    def walk_error(exc):
        raise exc

    def clone(root, commit):
        directory(root)
        gd = root / '.git'; directory(gd)
        require(git(root, 'rev-parse', '--show-toplevel') == str(root), 'Git root mismatch')
        require(git(root, 'rev-parse', '--absolute-git-dir') == str(gd), 'Git directory mismatch')
        require(git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir') == str(gd), 'shared Git metadata')
        require(git(root, 'rev-parse', 'HEAD') == commit, 'source revision mismatch')
        require(not git(root, 'status', '--porcelain', '--untracked-files=all'), 'staging source dirty')
        objects = gd/'objects'; directory(objects)
        for name in ('alternates', 'http-alternates'):
            p = objects/'info'/name
            require(not p.exists() and not p.is_symlink(), 'Git object alternates refused')
        for current, dirs, names in os.walk(objects, followlinks=False, onerror=walk_error):
            for name in dirs:
                directory(Path(current)/name)
            for name in names:
                regular(Path(current)/name)

    try:
        pins = {lane: {k: row[k] for k in PIN_FIELDS} for lane, row in document['lanes'].items()}
        require(document == staging_document(document['home'], lane_pins=pins), 'invalid or mutated staging plan')
        seen = set()
        for name in ('controller', 'evidence', 'release_store'):
            path = Path(document[name]); directory(path)
            identity = (path.stat().st_dev, path.stat().st_ino)
            require(identity not in seen, 'shared staging directory inode'); seen.add(identity)
        current = Path(document['release_store'])/'CURRENT.json'
        require(not current.exists() and not current.is_symlink(), 'staging must not select a release')
        for lane, row in document['lanes'].items():
            for name in ('root', 'lab', 'nrg', 'runtime', 'state', 'build'):
                path = Path(row[name]); directory(path)
                identity = (path.stat().st_dev, path.stat().st_ino)
                require(identity not in seen, 'shared staging directory inode'); seen.add(identity)
            clone(Path(row['lab']), row['lab_commit'])
            clone(Path(row['nrg']), row['nrg_commit'])
            python = Path(row['python']); venv = python.parent.parent
            directory(venv)
            require(digest(python) == row['python_sha256'] and os.access(python, os.X_OK), 'interpreter pin mismatch')
            cfg = venv/'pyvenv.cfg'; regular(cfg)
            require(sum(line.strip().lower() == 'include-system-site-packages = false' for line in cfg.read_text().splitlines()) == 1,
                    'system site fallback refused')
            require(digest(Path(row['policy'])) == row['policy_sha256'], 'policy pin mismatch')
            try:
                probe = subprocess.run([str(python), '-I', '-B', '-c',
                    'import json,sys,pytest; print(json.dumps([sys.prefix, list(sys.version_info[:3]), pytest.__version__, pytest.__file__]))'],
                    env=test_environment(), capture_output=True, text=True, timeout=30, check=True)
                prefix, version, pytest_version, module = json.loads(probe.stdout)
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                raise WorkspaceError('staging interpreter/import probe failed') from exc
            require(Path(prefix) == venv and version == row['python_version'] and pytest_version == row['pytest_version']
                    and Path(module).resolve().is_relative_to(venv), 'interpreter prefix/version/import mismatch')
            identity = (python.stat().st_dev, python.stat().st_ino)
            require(identity not in seen, 'shared interpreter inode'); seen.add(identity)
    except (KeyError, TypeError, OSError, ValueError) as exc:
        raise WorkspaceError('invalid staging document or installed layout') from exc
    return {'verdict': 'STAGED_NON_NATIVE', 'authority': 'none', 'disabled': list(DORMANT)}
