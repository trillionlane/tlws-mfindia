"""Closed read-only PR profiles. No release authority or general code sandbox.

Profiles and protected-source pins come exclusively from the target base Git
object. Unknown/mixed/high-risk changes never acquire a routine classification.
"""
import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROSTER = 'scripts/ci_routine_profiles.json'
AUTHORITY = ('scripts/ci_risk_policy.py', 'scripts/run_ci_targeted.py',
             'scripts/ci_routine_policy.py', 'scripts/run_ci_routine.py', ROSTER,
             '.github/workflows/verify.yml', 'uv.lock', 'pyproject.toml')
PURE = frozenset({'len', 'dict', 'list', 'tuple', 'sorted', 'enumerate', 'zip',
                  'min', 'max', 'str', 'int', 'bool', 'set', 'FamilyDiscoveryPage'})
CRITICAL = re.compile(r'amfi|isin|issuer|identity|family_id|scheme_code|plan|option|in_scope|latest_nav|aum|expense|return|permission|auth|scope|taxonomy', re.I)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.DEVNULL)


def blob(root, commit, path):
    return git(root, 'show', commit + ':' + path)


def dump(node):
    return ast.dump(node, include_attributes=False)


def protected(raw, allowed):
    """Freeze imports, declarations, SQL/calls/guards/identity and their control context.

    This is deliberately conservative, not proof of arbitrary Python semantics.
    Only pure response/pagination computation may differ; source review remains
    mandatory. Even a harmless guard/SQL/import change goes FULL.
    """
    tree = ast.parse(raw)
    observed, projection = set(), []
    global_names = set()
    for top in tree.body:
        if isinstance(top, (ast.Import, ast.ImportFrom)):
            global_names.update(alias.asname or alias.name.split('.')[0] for alias in top.names)
        elif isinstance(top, (ast.FunctionDef, ast.ClassDef)):
            global_names.add(top.name)
        elif isinstance(top, ast.Assign):
            global_names.update(target.id for target in top.targets if isinstance(target, ast.Name))
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name not in allowed:
            projection.append(dump(node))
            continue
        observed.add(node.name)
        signature = {name: dump(value) if isinstance(value, ast.AST) else value
                     for name, value in ast.iter_fields(node) if name != 'body'}
        fragments = []
        parameters = {arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)}
        def unsafe_target(target):
            return (not isinstance(target, ast.Name) or target.id in parameters | global_names
                    or bool(CRITICAL.search(dump(target))))
        def visit(item, path=(), controls=()):
            # Pin control conditions enclosing protected fragments too: moving a
            # guard under `if False` cannot retain the same protection hash.
            if isinstance(item, (ast.If, ast.IfExp, ast.While)):
                controls += (dump(item.test),)
            elif isinstance(item, (ast.For, ast.AsyncFor, ast.comprehension)):
                controls += (dump(item),)
            critical = isinstance(item, (ast.Import, ast.ImportFrom, ast.Lambda,
                                         ast.Global, ast.Nonlocal, ast.With, ast.Try,
                                         ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                                         ast.Delete, ast.NamedExpr, ast.Await, ast.Yield, ast.YieldFrom))
            if isinstance(item, ast.Call):
                critical |= not (isinstance(item.func, ast.Name) and item.func.id in PURE)
            if isinstance(item, ast.Assign):
                critical |= any(unsafe_target(target) for target in item.targets)
            if isinstance(item, ast.AnnAssign):
                critical |= unsafe_target(item.target)
            if isinstance(item, ast.Subscript):
                critical |= bool(CRITICAL.search(dump(item.slice)))
            if isinstance(item, ast.Dict):
                critical |= any(key is not None and CRITICAL.search(dump(key)) for key in item.keys)
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                critical |= bool(CRITICAL.search(item.value) or re.search(
                    r'\b(SELECT|WITH|INSERT|UPDATE|DELETE|CREATE|GRANT|ALTER|DROP)\b', item.value, re.I))
            if critical:
                fragments.append((path, controls, dump(item)))
                return
            for field, value in ast.iter_fields(item):
                if isinstance(value, ast.AST):
                    visit(value, path + (field,), controls)
                elif isinstance(value, list):
                    for i, child in enumerate(value):
                        if isinstance(child, ast.AST):
                            visit(child, path + (field, i), controls)
        for i, statement in enumerate(node.body):
            visit(statement, ('body', i))
        # No new names or callable targets/import reachability are permitted.
        names = sorted({item.id for item in ast.walk(node) if isinstance(item, ast.Name)})
        projection.append({'function':node.name, 'signature':signature,
                           'names':names, 'protected':fragments})
    if observed != set(allowed):
        raise ValueError('closed function inventory differs')
    return digest(projection)


def test_roster(raw):
    """M-only assertion-body edits; fixtures, decorators/IDs/imports stay fixed."""
    tree = ast.parse(raw)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith('test_'):
            node.body = [ast.Pass()]
    return dump(tree)


def select(root, base, head, checkout, paths):
    """Return no profile (FULL) for any unavailable, dirty or uncertain evidence."""
    try:
        roster = json.loads(blob(root, base, ROSTER))
        if (roster['version'] != 1 or roster['scope'] != 'PR_ONLY_NO_RELEASE'
                or roster.get('python_minor') != list(sys.version_info[:2])):
            return None
        # Candidate cannot enroll itself or supply a replacement selector/roster.
        for path in AUTHORITY:
            if blob(root, base, path) != blob(root, head, path) or blob(root, base, path) != blob(root, checkout, path):
                return None
        changes = git(root, 'diff', '--name-status', '--no-renames', '-z', base + '...' + head).split(b'\0')
        if any(state != b'M' for state in changes[:-1:2]):
            return None
        if git(root, 'status', '--porcelain', '--untracked-files=normal'):
            return None
        actual_changes = git(root, 'diff', '--name-status', '--no-renames', '-z', base, checkout).split(b'\0')
        if (any(state != b'M' for state in actual_changes[:-1:2])
                or set(actual_changes[1:-1:2]) != {path.encode() for path in paths}):
            return None
        profiles = [profile for profile in roster['profiles']
                    if profile['source'] in paths and set(paths) <= {profile['source'], *profile['tests']}]
        if len(profiles) != 1:
            return None
        profile = profiles[0]
        for path in paths:
            for commit in (base, head, checkout):
                entry = git(root, 'ls-tree', '-z', commit, '--', path)
                if not entry.startswith(b'100644 blob ') or entry.count(b'\0') != 1:
                    return None
            current = Path(root) / path
            if current.is_symlink() or current.read_bytes() != blob(root, checkout, path):
                return None
            old, new = blob(root, base, path), blob(root, checkout, path)
            if new != blob(root, head, path):
                return None
            if path == profile['source']:
                if protected(old, profile['functions']) != profile['protected_sha256']:
                    return None
                if protected(new, profile['functions']) != profile['protected_sha256']:
                    return None
            elif test_roster(old) != test_roster(new):
                return None
        # Pin the complete untouched source/dependency namespace, not just filenames.
        dependency_tree = git(root, 'ls-tree', '-r', '-z', base, '--',
                              'src', 'scripts', 'config', 'contracts', 'sql', 'uv.lock', 'pyproject.toml')
        return {'id':profile['id'], 'scope':'PR_ONLY_NO_RELEASE', 'profile':profile,
                'policy_base':base, 'roster_sha256':hashlib.sha256(blob(root, base, ROSTER)).hexdigest(),
                'dependency_tree_sha256':hashlib.sha256(dependency_tree).hexdigest(),
                'base_tree':git(root, 'rev-parse', base+'^{tree}').decode().strip(),
                'head_tree':git(root, 'rev-parse', head+'^{tree}').decode().strip(),
                'checkout_tree':git(root, 'rev-parse', checkout+'^{tree}').decode().strip(),
                'diff_sha256':hashlib.sha256(git(root, 'diff', '--binary', base+'...'+head)).hexdigest(),
                'checkout_diff_sha256':hashlib.sha256(git(root, 'diff', '--binary', base, checkout)).hexdigest(),
                'changed_objects':[{'path':path, 'base_blob':hashlib.sha256(blob(root, base, path)).hexdigest(),
                    'checkout_blob':hashlib.sha256(blob(root, checkout, path)).hexdigest()} for path in sorted(paths)]}
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError, SyntaxError):
        return None
