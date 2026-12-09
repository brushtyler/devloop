#!/usr/bin/env python3
"""Run a command as the GitHub App of the control plane, with a token limited to the permissions
it needs.

Usage:
    python3 scripts/control-plane-token.py [--state-dir DIR] [--perm NAME=LEVEL ...] \\
        [--allow-host-details] -- <command> [args...]
    python3 scripts/control-plane-token.py [--state-dir DIR] --check

Examples:
    python3 scripts/control-plane-token.py --state-dir <state_dir> -- \\
        gh issue comment 76 --body-file note.md
    python3 scripts/control-plane-token.py --state-dir <state_dir> \\
        --perm actions=read --perm checks=read -- gh pr checks 76

The app of the control plane (ADR 0013, point 2, #937): one app for every project, installed on
the repositories of the projects, an exception declared to the sets of apps per project of ADR
0006. The project whose state_dir is DIR (default: .devloop of this clone) declares it with
``[apps.control-plane]`` of the local overlay of that state_dir, ``config.local.toml``, set over
``devloop/config.toml`` of this clone (ADR 0006, R6), off by default; ``repo`` comes from there
too. The project file cannot hold them (its schema is closed), so it is not read. devloop counts
the app as a trusted provenance only, never as a request of the operator, and none of its
commands. scripts/agent-token.py does not expose it, and devloop never reads its key: the key
stays in the key_dir of the user of the control plane ($DEVLOOP_APP_KEY_DIR, else apps.key_dir of
the configuration, which is devloop's: set DEVLOOP_APP_KEY_DIR), not in devloop's.

Without --perm the token gets issues=write and pull_requests=write: enough for comments. Only
issues and pull_requests (read or write), and actions, checks, statuses, metadata and contents
read, each only with an explicit --perm, may be asked for: the control plane neither implements
nor merges, and its app never writes contents nor actions. contents=read is for a private
managed repository.

The token reaches the command through GH_TOKEN only; it is never printed.

The command also gets GH_REPO set to the project's ``repo`` (#571): the token is valid only
there. A GH_REPO of the caller naming another repository is refused before any key is read.

Before any key is read, the text the command publishes is checked as scripts/supervisor-token.py
checks it (#583, ``devloop.redact``): one that still holds an absolute path of the host or the
name of a key file is refused. --allow-host-details publishes it anyway; each use is written on
standard error and in the system log (syslog, devloop-publication).

--check (#726), run as the user of the control plane with its key, mints no token, prints none
and runs no command: it reads the permissions of the app's installation on the project's
repository (``GET /repos/{repo}/installation`` with the app's JWT) and compares them with
ops/github/control-plane.json of this clone. A permission of the manifest missing on the
installation, or there at a lower level (not granted, or not accepted by the owner), is an
error; one above the manifest a warning. contents=read missing is a warning for a repository
GitHub gives without credentials (public), an error otherwise. Exit 1 on an error.
"""

import os
import subprocess
import sys
from pathlib import Path

# The root of this clone on the import path before the imports of devloop, in a statement that
# keeps them at the top of the module (pycodestyle E402 counts no ``if`` block as code).
if str(Path(__file__).resolve().parent.parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from devloop.apps import CONTROL_PLANE, AppAuth, check_role_app, find_key
from devloop.config import DEFAULT_CONFIG, ConfigError, apply_overlay, parse_config, read_toml
from devloop.redact import allow_option, publication_check

REPO_ROOT = Path(__file__).resolve().parent.parent
NAME = 'control-plane-token'
DEFAULT = {'issues': 'write', 'pull_requests': 'write'}
# The permissions of ops/github/control-plane.json, none above its level (ADR 0013, point 2):
# issues and pull_requests in writing; actions, checks, statuses and contents read only, and only
# with an explicit --perm, never in DEFAULT; never contents nor actions in writing.
ALLOWED = {'issues': {'read', 'write'}, 'pull_requests': {'read', 'write'},
           'actions': {'read'}, 'checks': {'read'}, 'statuses': {'read'},
           'metadata': {'read'}, 'contents': {'read'}}
# The launcher's default state_dir, of this clone.
STATE = REPO_ROOT / '.devloop'
LOCAL_CONFIG = 'config.local.toml'
STATE_DIR = '--state-dir'
CHECK = '--check'
# The manifest --check compares the installation with: one app for every project, so not among
# the manifests of the sets of apps of ops/github/apps/.
MANIFEST = REPO_ROOT / 'ops' / 'github' / 'control-plane.json'
# The credentials of the caller, never passed on beside the app's token.
CREDENTIALS = ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN')


def load_config(state):
    """The configuration of the project of ``state`` for ``repo`` and ``[apps]``, the only keys
    the token needs: ``devloop/config.toml`` of this clone with the overlay of ``state`` set
    over it (ADR 0006, R6). An empty ``test_cmd`` stands in for the project file."""
    overlay = Path(state) / LOCAL_CONFIG
    if not overlay.is_file():
        raise SystemExit(f'{NAME}: no local overlay {overlay}: the project\'s repo and '
                         f'[apps.{CONTROL_PLANE}] are there; pass {STATE_DIR} with devloop\'s '
                         'state_dir of the project')
    try:
        data = apply_overlay(read_toml(DEFAULT_CONFIG), read_toml(overlay, 'local config'))
        return parse_config({'test_cmd': '', **data})
    except ConfigError as exc:
        raise SystemExit(f'{NAME}: invalid config: {exc}') from exc


def parse(argv):
    """``(state, permissions, command)`` from the command line, or exit with the usage."""
    if '--' not in argv or (argv and argv[0] in {'-h', '--help'}):
        raise SystemExit(__doc__.strip())
    split = argv.index('--')
    options, command = argv[:split], argv[split + 1:]
    if not command:
        raise SystemExit(__doc__.strip())
    state, permissions = STATE, {}
    while options:
        if options[0] == STATE_DIR and len(options) >= 2:
            state, options = Path(options[1]), options[2:]
            continue
        if options[0] != '--perm' or len(options) < 2 or '=' not in options[1]:
            raise SystemExit(f'{NAME}: unexpected option {options[0]!r}; use '
                             f'{STATE_DIR} DIR or --perm NAME=LEVEL')
        name, level = options[1].split('=', 1)
        if level not in ALLOWED.get(name, ()):
            allowed = ', '.join(f'{k}={"|".join(sorted(v))}' for k, v in ALLOWED.items())
            raise SystemExit(f'{NAME}: permission {name}={level} is not allowed ({allowed})')
        permissions[name] = level
        options = options[2:]
    return state, permissions or dict(DEFAULT), command


def parse_check(argv):
    """The state_dir of ``[--state-dir DIR] --check`` (#726), None for a command line without
    --check; with --check, no command, no --perm and no other option."""
    options = argv[:argv.index('--')] if '--' in argv else argv
    if CHECK not in options:
        return None
    if options != argv:
        raise SystemExit(f'{NAME}: {CHECK} mints no token and runs no command: no -- <command> '
                         'beside it')
    state, options = STATE, list(argv)
    while options:
        if options[0] == CHECK:
            options = options[1:]
        elif options[0] == STATE_DIR and len(options) >= 2:
            state, options = Path(options[1]), options[2:]
        else:
            raise SystemExit(f'{NAME}: {CHECK} mints no token and runs no command: only '
                             f'{STATE_DIR} DIR beside it, not {options[0]!r}')
    return state


def app_auth(cfg, state):
    """The app of the control plane on the project's repository, with its key from the key_dir
    of the user running this script."""
    configured = cfg.apps.get(CONTROL_PLANE)
    if configured is None:
        raise SystemExit(f'{NAME}: no [apps.{CONTROL_PLANE}] in the overlay of {state}: the '
                         'project does not recognise the app of the control plane')
    key_dir = os.environ.get('DEVLOOP_APP_KEY_DIR') or cfg.app_key_dir
    return AppAuth(configured.app_id, configured.slug, find_key(key_dir, configured.slug),
                   cfg.repo)


def project_repo(repo):
    """``repo`` of the project as GH_REPO for the command (#571), or exit when the caller's
    GH_REPO names another repository: the token would not reach it. GH_REPO may carry the host
    (``github.com/OWNER/REPO``)."""
    chosen = os.environ.get('GH_REPO', '').strip().strip('/')
    if chosen.lower().startswith('github.com/'):
        chosen = chosen[len('github.com/'):]
    if chosen and chosen.lower() != repo.lower():
        raise SystemExit(f'{NAME}: GH_REPO={chosen} is not the project\'s repository {repo}, the '
                         f'only one the token reaches; unset it or pass the {STATE_DIR} of that '
                         'project')
    return repo


def main(argv, out=None):
    state = parse_check(argv)
    if state is not None:
        # #726: the installation against the manifest, with the app's JWT alone.
        cfg = load_config(state)
        try:
            app = app_auth(cfg, state)
        except (FileNotFoundError, PermissionError) as exc:
            raise SystemExit(f'{NAME}: {exc}') from exc
        return check_role_app(CONTROL_PLANE, app, MANIFEST, out)
    allow, argv = allow_option(argv)
    state, permissions, command = parse(argv)
    # The last check before publishing (#583): no path of the host nor key file in the text.
    stdin = publication_check(NAME, command, allow)
    cfg = load_config(state)
    repo = project_repo(cfg.repo)
    # Only the key of the control plane is read, from the key_dir of the user running this script.
    app = app_auth(cfg, state)
    env = {k: v for k, v in os.environ.items() if k not in CREDENTIALS}
    env['GH_TOKEN'] = app.token(permissions)
    # gh acts on the project's repository, not on the origin of the current clone (#571).
    env['GH_REPO'] = repo
    if stdin is not None:  # the body read from standard input for the check, passed on
        return subprocess.run(command, env=env, input=stdin, text=True).returncode
    return subprocess.run(command, env=env).returncode


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
