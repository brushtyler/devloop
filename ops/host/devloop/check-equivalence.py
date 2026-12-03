#!/usr/bin/env python3
"""Check that the configuration of devloop's own project is the same before and after its
migration to the project file (ADR 0006, R3).

    python3 ops/host/devloop/check-equivalence.py --before DIR [--before-local FILE]
        [--before-project FILE] --after DIR [--after-local FILE] --after-project FILE
        [--root CHECKOUT]

``DIR`` is an installation of devloop: a pinned copy (``<state_dir>/current``) or the top of a
checkout, holding ``devloop/`` with its ``config.toml``. "Before" is the installation of before
R3 with the overlay of before; "after" the installation of R3 with the project file and the
overlay that gains the keys of ``ops/host/devloop/overlay.toml``. Each side runs in a Python of
its own, with only its installation on the module path, as ``devloop pin`` checks a copy. For
R4 (the project's data in the prompts) on a host already migrated to R3, "before" is the
installation of R3 with its project file (``--before-project``), and "after" the installation
of R4 with the project file that gains ``[prompts]``. For R5 (the project's tests, ADR 0006),
"before" is the installation in use with its project file (``--before-project``), and "after"
the installation of R5 with the project file that gains ``[tests]``. The script compares, side
by side:

- the values of the effective configuration, key by key. The SHA-256 of the project file
  (``review_policy.project``) is left out on purpose: R2 puts it in the policy version by
  construction, so the version differs. In its place the version of the policy after, computed
  without the hash, must be the version of before. The project's data in the prompts
  (``prompts.*``, R4) is left out too: before R4 its text was in the templates;
- the prompts of ``devloop/prompts/``, each rendered with the values of the configuration
  (``repo``, ``base_branch``, ``test_cmd``, ``language``, the documentation map and, from R4,
  the project's data in the prompts); the other placeholders stay as they are, the same on both
  sides;
- the test modules ``local_tests`` selects: the mode, and with ``changed`` the modules picked for
  each file the checkout ``--root`` tracks (default: the checkout of this script). An
  installation of before R5 has its selection and its format of the CI logs built in: its
  ``tests`` are those built-in values, and its own code selects the modules.

Relative paths are taken from the current directory, as usual, even though each side runs in
its installation. It prints every difference and ends with 0 when there is none, 1 when there is
one, 2 when a side does not load. It reads the files it is given and writes nothing, not even
byte code in the installations: the operator runs it as root (ops/host/migrate.md).
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
# Left out of the comparison of the values (ADR 0006, R3): the hash of the project file, which
# the policy version includes by construction since R2.
DECLARED = ('review_policy.project',)
# Left out too, every key under it (ADR 0006, R4): the project's data in the prompts, whose
# text was in the templates before R4. The rendered prompts are compared in its place.
DECLARED_TABLES = ('prompts',)


def declared(key):
    return key in DECLARED or key.split('.')[0] in DECLARED_TABLES

# Run by each side with only its installation on the module path.
DUMP = r'''
import dataclasses, inspect, json, subprocess, sys
from pathlib import Path
from devloop import config, context, localtests

local, project, root = sys.argv[1] or None, sys.argv[2] or None, Path(sys.argv[3])
if project:
    if 'project' not in inspect.signature(config.load_config).parameters:
        sys.exit('this installation cannot read a project file')
    cfg = config.load_config(None, local, project)
else:
    cfg = config.load_config(None, local)
policy = cfg.review_policy
bare = (dataclasses.replace(policy, project='') if hasattr(policy, 'project') else policy)
values = dict(repo=cfg.repo, base_branch=cfg.base_branch, test_cmd=cfg.test_cmd,
              language=cfg.language, docs=context.docs_map_section(cfg.docs.entries))
if hasattr(context, 'prompt_values'):  # R4: the project's data in the prompts
    values.update(context.prompt_values(cfg))
prompts ={path.stem: context._template(path.stem, **values)
           for path in sorted(context.PROMPT_DIR.glob('*.md'))}
effective = dataclasses.asdict(cfg)
tests = getattr(cfg, 'tests', None)
if tests is None:
    # Before R5 (ADR 0006): the selection and the format of the CI logs were in the code.
    effective['tests'] = {'selection': 'python-unittest-modules', 'source_prefixes': ['ssdlc_'],
                       'dir_modules': [[localtests.DEVLOOP_DIR, localtests.DEVLOOP_TESTS]],
                       'ci_log_format': 'run-tests'}
selected = {}
if cfg.local_tests == 'changed':
    modules = sorted(p.name for p in (root / 'tests').glob('test_*.py'))
    files = subprocess.run(['git', 'ls-files', '-z'], cwd=root, check=True,
                           capture_output=True, text=True).stdout.split('\0')
    extra = () if tests is None else (tests,)
    selected = {f: localtests.select_modules([f], modules, *extra) for f in files if f}
print(json.dumps({'config': effective, 'version': bare.version(),
                  'prompts': prompts,
                  'tests': {'local_tests': cfg.local_tests, 'selected': selected}},
                 default=str))
'''


def dump(install, local, project, root):
    """The configuration, prompts and test selection of the installation ``install``, or
    SystemExit(2) when it does not load."""
    install = Path(install).resolve()
    if not (install / 'devloop' / 'config.toml').is_file():
        print(f'{install}: not an installation of devloop (no devloop/config.toml)',
              file=sys.stderr)
        raise SystemExit(2)
    env = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'PYTHONHOME')}
    env['PYTHONPATH'] = str(install)
    # -B: no bytecode either. Run as root (ops/host/migrate.md), Python would otherwise write
    # __pycache__ into the read-only pinned copy, as pin.py avoids.
    done = subprocess.run([sys.executable, '-P', '-B', '-c', DUMP, str(local or ''),
                           str(project or ''), str(root)],
                          cwd=install, env=env, capture_output=True, text=True)
    if done.returncode:
        print(f'{install}: the configuration does not load: '
              f'{(done.stderr or done.stdout).strip()}', file=sys.stderr)
        raise SystemExit(2)
    return json.loads(done.stdout)


def flatten(value, prefix=''):
    """``{dotted key: value}`` of the tables of ``value``; a list is one value."""
    if isinstance(value, dict) and value:
        out = {}
        for key, item in value.items():
            out.update(flatten(item, f'{prefix}.{key}' if prefix else str(key)))
        return out
    return {prefix: value}


def differences(before, after):
    """The lines that tell ``before`` from ``after``, the dumps of the two sides."""
    lines = []
    old, new = flatten(before['config']), flatten(after['config'])
    for key in sorted(set(old) | set(new)):
        if declared(key) or old.get(key, '<missing>') == new.get(key, '<missing>'):
            continue
        lines.append(f'config {key}: before {json.dumps(old.get(key, "<missing>"))}, '
                     f'after {json.dumps(new.get(key, "<missing>"))}')
    if before['version'] != after['version']:
        lines.append('policy version without the project file: before '
                     f'{before["version"]}, after {after["version"]}')
    for name in sorted(set(before['prompts']) | set(after['prompts'])):
        if before['prompts'].get(name) != after['prompts'].get(name):
            lines.append(f'prompt {name}: rendered differently')
    if before['tests']['local_tests'] != after['tests']['local_tests']:
        lines.append(f'local_tests: before {before["tests"]["local_tests"]}, '
                     f'after {after["tests"]["local_tests"]}')
    old, new = before['tests']['selected'], after['tests']['selected']
    for path in sorted(set(old) | set(new)):
        if old.get(path) != new.get(path):
            lines.append(f'tests for {path}: before {old.get(path)}, after {new.get(path)}')
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--before', required=True, metavar='DIR',
                        help='the installation of before R3')
    parser.add_argument('--before-local', metavar='FILE', help='the overlay of before R3')
    parser.add_argument('--before-project', metavar='FILE',
                        help='the project file of before, when the installation of before is '
                             'R3 or later (R4: the file without [prompts]; R5: the file '
                             'without [tests])')
    parser.add_argument('--after', required=True, metavar='DIR',
                        help='the installation of R3')
    parser.add_argument('--after-local', metavar='FILE', help='the overlay of after R3')
    parser.add_argument('--after-project', required=True, metavar='FILE',
                        help="the project file of devloop's own project")
    parser.add_argument('--root', default=str(ROOT), metavar='CHECKOUT',
                        help='the checkout whose tracked files select the tests')
    args = parser.parse_args(argv)
    # Each side runs in its installation: a relative path is the caller's, so it is made
    # absolute here, before any process changes directory. Not resolved: a link stays a link,
    # and the project file's read still refuses it.
    for name in ('before', 'after', 'before_local', 'before_project', 'after_local',
                 'after_project', 'root'):
        if getattr(args, name):
            setattr(args, name, os.path.abspath(getattr(args, name)))
    for path in (args.before_local, args.before_project, args.after_local, args.after_project):
        if path and not Path(path).is_file():
            parser.error(f'{path}: not a file')
    before = dump(args.before, args.before_local, args.before_project, args.root)
    after = dump(args.after, args.after_local, args.after_project, args.root)
    lines = differences(before, after)
    for line in lines:
        print(line)
    if lines:
        print(f'{len(lines)} difference(s): the migration is not equivalent')
        return 1
    values = [key for key in flatten(after['config']) if not declared(key)]
    print(f'equivalent: {len(values)} values of the '
          f'configuration, {len(after["prompts"])} prompts, the test selection of '
          f'{len(after["tests"]["selected"])} files; left out by design: '
          f'{", ".join(DECLARED)} (the project file\'s hash, in the policy version since R2), '
          f'{", ".join(t + ".*" for t in DECLARED_TABLES)} (the project\'s data in the prompts '
          'since R4, compared through the rendered prompts)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
