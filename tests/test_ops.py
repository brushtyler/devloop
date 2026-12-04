"""ops/ (issue #402): guide, scripts and declarative files that recreate devloop's installation.

The scripts run here only with ``--dry-run`` and on temporary directories: a ``PATH`` of shims
records any command that would change the host (``sudo``, ``apt-get``, ``useradd``, …), and the
tests check that none ran.
"""
import configparser
import datetime
import getpass
import grp
import html
import importlib.util
import inspect
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import tomllib
import unittest
from pathlib import Path

import doc_contracts as docs
from devloop import agentuser, apps, events, redact
from devloop.config import load_config
from helpers import devloop_project

ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / 'ops'
SCRIPTS = ('host/setup-devloop.sh', 'host/setup-supervisor.sh', 'host/setup-agent-user.sh',
           'host/setup-coordinator.sh', 'host/setup-project.sh', 'host/apply-params.sh',
           'host/check-host.sh',
           'host/start-role.sh',
           'host/coordinator-wait.sh', 'host/role-wait.sh', 'host/role-watchdog.sh',
           'host/role-sentinel.sh', 'host/mailbox.sh', 'github/create-apps.sh')
BASH = shutil.which('bash')
ME = getpass.getuser()
PREFIX = 'brushtyler-devloop-'
DEVLOOP_KEYS = ('dispatcher', 'merger', 'claude-agent', 'codex-agent', 'agy-agent')
SUPERVISOR_KEYS = ('supervisor', 'claude-agent')
# Commands that change the host: in --dry-run none of them may run.
MUTATING = ('sudo', 'apt-get', 'useradd', 'setfacl', 'visudo', 'chown', 'chmod', 'install',
            'git', 'npm', 'runuser', 'touch', 'mkdir', 'systemctl', 'rsync', 'groupadd',
            'usermod', 'systemd-tmpfiles')
# The primary group of the user running the tests: the group of the repository locks of the
# checks (ADR 0006, R8), one the user is a member of.
GROUP = grp.getgrgid(os.getgid()).gr_name
LEVEL = {'read': 1, 'write': 2}
# The users of the host the fakes simulate (``OpsTestCase.fake_host``, #497), never the user that
# runs the tests: a default of params.env (devloop-agent, supervisor) may be that user.
FAKE_AGENT = 'opsdry-agent'
FAKE_SUPERVISOR = 'opsdry-supervisor'
FAKE_COORDINATOR = 'opsdry-coordinator'
FAKE_WATCHDOG = 'opsdry-watchdog'
# check-host.sh for a project whose overlay declares no coordinator (#571).
NO_COORDINATOR = ('  ok: {overlay} non dichiara né [apps.coordinator] né [roles.coordinator]: '
                  'nessun coordinatore per questo progetto (per aggiungerlo, setup-coordinator.sh)'
                  '\n')
# What the fakes of the CLIs print, as a model would: check-host.sh never shows it (#530).
MODEL_TEXT = 'MODEL-TEXT-4c1d9e'
# The real stat, which the fake of ``OpsTestCase.root_copy`` calls for any other path.
STAT = shutil.which('stat') or '/usr/bin/stat'
# How check-host.sh --dry-run prints a reading check as another user (#554): bash's [ -r ], which
# honours the ACLs, followed by the path; never /usr/bin/test.
READS = r'/usr/bin/bash -c \[\ -r\ \"\$1\"\ \] _ '
# What ``sudo --version`` prints for each sudo the fakes simulate: the host moved from sudo-rs to
# the classic sudo on 2026-11-20, and the scripts behave the same with either.
SUDO_FLAVORS = {'sudo-rs': 'sudo-rs 0.2.8', 'classic sudo': 'Sudo version 1.9.17p2'}
# The notice of a role to the operator (#593, N2 (a)): devloop-pinned notify, with its text.
NOTIFY = '@LAUNCHER_CMD@ notify *'


def token_script(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'),
                                                  ROOT / 'scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def supervisor_token():
    return token_script('supervisor-token')


def coordinator_token():
    return token_script('coordinator-token')


def highest(allowed):
    """The highest level of each permission a token script may ask for."""
    return {name: max(levels, key=LEVEL.get) for name, levels in allowed.items()}


def manifest(role):
    return json.loads((OPS / 'github/apps' / f'{role}.json').read_text())


# What devloop/apps.py asks for each role, action by action.
AGENT = (apps.IMPLEMENT, apps.REVIEW, apps.PR_COMMENT, apps.ISSUE_COMMENT)
REQUIRED = {
    'dispatcher': (apps.RERUN, apps.PR_COMMENT, apps.ISSUE_COMMENT),
    'merger': (apps.MERGE,),
    'claude-agent': AGENT,
    'codex-agent': AGENT,
    'agy-agent': AGENT,
    'implementer': (apps.IMPLEMENT, apps.PR_COMMENT, apps.ISSUE_COMMENT),
    # The supervisor writes through scripts/supervisor-token.py (#408): its default permissions
    # and the highest level of each permission it may ask for.
    'supervisor': (supervisor_token().DEFAULT, highest(supervisor_token().ALLOWED)),
    # The coordinator, likewise, through scripts/coordinator-token.py (#549).
    'coordinator': (coordinator_token().DEFAULT, highest(coordinator_token().ALLOWED)),
}


def render(template, values):
    """``render`` of ops/lib.sh: ``@NAME@`` replaced, one trailing newline."""
    text = (OPS / template).read_text().rstrip('\n')
    for name, value in values.items():
        text = text.replace(f'@{name}@', value)
    return text + '\n'


def agent_home_sealed():
    """``AGENT_HOME_SEALED`` of ops/lib.sh (#792): ``(name, kind)`` pairs, ``kind`` f or d."""
    out = subprocess.run([BASH, '-c', f'. {shlex.quote(str(OPS / "lib.sh"))}; '
                                      'printf "%s\\n" "${AGENT_HOME_SEALED[@]}"'],
                         capture_output=True, text=True, check=True).stdout
    return [tuple(line.rsplit(':', 1)) for line in out.splitlines()]


def failed_unit(tmp):
    """The unit of the notice of a service down (#593) in ``tmp``/systemd, as setup-devloop.sh
    installs it with the devloop command of the tests' parameters."""
    command = {'DEVLOOP_COMMAND': str(tmp / 'bin-root' / 'devloop')}
    (tmp / 'systemd/devloop-failed@.service').write_text(render(
        'host/devloop-failed@.service', command))
    # And those of the notice of the expiry of the maintenance of the host (#705).
    for unit in ('devloop-maintenance@.service', 'devloop-maintenance@.timer'):
        (tmp / 'systemd' / unit).write_text(render(f'host/{unit}', command))


@unittest.skipIf(BASH is None, 'bash is not installed')
class OpsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='ops-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = self.tmp / 'bin'
        self.bin.mkdir()
        self.calls = self.tmp / 'calls'
        for name in MUTATING:
            self.shim(name, 'echo "$(basename "$0") $*" >> "$OPS_TEST_CALLS"')
        # The anonymous git ls-remote of repo_public (#718) only reads: a public repository.
        self.shim('git', 'if [ "$1" = ls-remote ]; then exit 0; fi\n'
                         'echo "$(basename "$0") $*" >> "$OPS_TEST_CALLS"')
        self.release = self.tmp / 'os-release'
        self.release.write_text('ID=ubuntu\nVERSION_ID="26.04"\n')
        self.home = self.tmp / 'home'
        # The root of the files of cron, at and the linger (#792, OPS_HOST_ROOT of ops/lib.sh),
        # empty unless a test fills it.
        self.host_root = self.tmp / 'host-root'

    def shim(self, name, body):
        path = self.bin / name
        path.write_text(f'#!/bin/sh\n{body}\n')
        path.chmod(0o755)

    def fake_host(self, sudo, users=()):
        """Fakes of the host (#497) in the PATH of the scripts, which then never reach the real
        ``id``, ``getent``, ``getfacl`` or ``sudo``: what a test sees does not depend on the user
        that runs it nor on the host. They simulate:

        - ``id``: the current user ``ME``, the owner of the temporary files, unprivileged (uid
          1000) and in ``GROUP``; the users ``users``, each with a group of its own; no other;
        - ``getent group``: ``GROUP`` and the groups of ``users``;
        - ``getfacl``, unless the test has its own: no ACL entry for any user;
        - ``sudo``: ``sudo`` of ``SUDO_FLAVORS``, whose ``--version`` says which; any other call
          is recorded as a change of the host, as the shims of ``MUTATING`` (``setfacl``
          among them) are."""
        known = '|'.join(shlex.quote(u) for u in (ME, *users))
        groups = '|'.join(shlex.quote(g) for g in (GROUP, *users))
        self.shim('id', f'''opt=
case "$1" in -u | -un | -gn | -nG | -G) opt=$1; shift ;; esac
user=${{1:-{shlex.quote(ME)}}}
case "$user" in {known}) ;; *) echo "id: '$user': no such user" >&2; exit 1 ;; esac
if [ "$user" = {shlex.quote(ME)} ]; then uid=1000 group={shlex.quote(GROUP)}
else uid=1001 group=$user; fi
case "$opt" in
    -u) echo "$uid" ;;
    -un) echo "$user" ;;
    -gn | -nG) echo "$group" ;;
    -G) echo "$uid" ;;
    *) echo "uid=$uid($user) gid=$uid($group) groups=$uid($group)" ;;
esac''')
        self.shim('getent', f'''[ "$1" = group ] && [ $# -eq 2 ] || exit 2
case "$2" in {groups}) echo "$2:x:1000:" ;; *) exit 2 ;; esac''')
        if not (self.bin / 'getfacl').exists():
            self.shim('getfacl', 'echo "user::rwx"\necho "group::r-x"\necho "other::---"')
        self.shim('sudo', f'''if [ "$1" = --version ] || [ "$1" = -V ]; then
    echo {shlex.quote(SUDO_FLAVORS[sudo])}; exit 0
fi
echo "sudo $*" >> "$OPS_TEST_CALLS"''')

    def root_copy(self):
        """A COORDINATOR_OPS_DIR for setup-coordinator.sh --dry-run, which refuses one under
        directories not root's or that others can write (#530, R1-1). It lies under the
        temporary directory, which is the user's, and does not exist (#566): nothing of the
        host decides what the script prints. A fake ``stat`` in the PATH of the scripts shows
        the directories above it as root's, 755; any other path is the real stat's."""
        copy = self.tmp.resolve() / 'usr-local-lib' / 'devloop-coordinator-opstest'
        above = '|'.join(shlex.quote(str(path)) for path in copy.parents)
        self.shim('stat', f'''if [ "$1" = -c ] && [ $# -eq 3 ]; then
    case "$3" in {above})
        printf '%s\\n' "$2" | sed 's/%U/root/g; s/%G/root/g; s/%a/755/g'; exit 0 ;;
    esac
fi
exec {shlex.quote(STAT)} "$@"''')
        return str(copy)

    def params(self, **overrides):
        values = {
            'DEVLOOP_HOME': str(self.home / 'devloop'),
            'SUPERVISOR_HOME': str(self.home / 'supervisor'),
            'SYSTEMD_DIR': str(self.tmp / 'systemd'),
            'SUDOERS_FILE': str(self.tmp / 'sudoers.d' / 'devloop-supervisor'),
            'AGENT_HOME': str(self.home / 'agent'),
            'AGENT_SUDOERS_FILE': str(self.tmp / 'sudoers.d' / 'devloop-agent'),
            'REPO_LOCK_DIR': str(self.tmp / 'locks' / 'repos'),
            'REPO_LOCK_GROUP': GROUP,
            'TMPFILES_FILE': str(self.tmp / 'tmpfiles.d' / 'devloop-repos.conf'),
            # The coordinator (#530): a user the host does not have, unless a test fakes it.
            'COORDINATOR_USER': FAKE_COORDINATOR,
            'COORDINATOR_HOME': str(self.home / 'coordinator'),
            'COORDINATOR_SUDOERS_FILE': str(self.tmp / 'sudoers.d' / 'devloop-coordinator'),
            'COORDINATOR_OPS_DIR': str(self.tmp / 'lib' / 'devloop-coordinator'),
            # The mailbox between supervisor and coordinator (#543), with a group the user of
            # the tests is a member of.
            'COORDINATION_DIR': str(self.tmp / 'coordination'),
            'COORDINATION_GROUP': GROUP,
            # The root copies of the wake-up of the supervisor and of the watchdog of the roles,
            # and the watchdog's user (#602): none of them the host's.
            'SUPERVISOR_OPS_DIR': str(self.tmp / 'lib' / 'devloop-supervisor'),
            'WATCHDOG_OPS_DIR': str(self.tmp / 'lib' / 'devloop-role-watchdog'),
            'WATCHDOG_USER': FAKE_WATCHDOG,
            # The devloop command of the host and the directory of its projects (#588).
            'DEVLOOP_COMMAND': str(self.tmp / 'bin-root' / 'devloop'),
            'DEVLOOP_PROJECTS_DIR': str(self.tmp / 'etc-devloop' / 'projects'),
        }
        values.update(overrides)
        path = self.tmp / 'params.env'
        lines = [f'. {OPS / "params.env.example"}'] + [f'{k}={v}' for k, v in values.items()]
        path.write_text('\n'.join(lines) + '\n')
        return path

    def run_script(self, script, *args, arch='aarch64', redacted=False):
        """``script`` with ``args``. check-host.sh shows the real paths (--verbose), which the
        tests of its checks compare, unless ``redacted``: its default output, with the names of
        the parameters in their place (#583)."""
        if script == 'host/check-host.sh' and not redacted:
            args = ('--verbose', *args)
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH=arch, LC_ALL='C.UTF-8',
                   # The files of cron, at and the linger (#792): never the host's.
                   OPS_HOST_ROOT=str(self.host_root))
        return subprocess.run([BASH, str(OPS / script), *args], capture_output=True, text=True,
                              env=env, stdin=subprocess.DEVNULL, timeout=120)

    def redactions(self, params):
        """The map of the substitutions (#583) that ``ops_redactions`` of ops/lib.sh builds
        from the parameters ``params``, as setup-devloop.sh writes it."""
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), LC_ALL='C.UTF-8')
        done = subprocess.run(
            [BASH, '-c', f'. {shlex.quote(str(OPS / "lib.sh"))}; '
             f'PARAMS_FILE={shlex.quote(str(params))}; ops_load_params; ops_redactions'],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def lock_dir(self, path):
        """The directory of the repository locks as setup-devloop.sh leaves it (ADR 0006, R8),
        owned by the user of the tests instead of root, with its tmpfiles.d file."""
        path.mkdir(parents=True)
        path.chmod(0o3770)
        tmpfiles = self.tmp / 'tmpfiles.d/devloop-repos.conf'
        tmpfiles.parent.mkdir()
        tmpfiles.write_text(render('host/tmpfiles-devloop-repos.conf',
                                   {'REPO_LOCK_DIR': str(path), 'REPO_LOCK_GROUP': GROUP}))

    def mutating_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def tree(self):
        return sorted(str(p.relative_to(self.tmp)) for p in self.tmp.rglob('*')
                      if not p.is_relative_to(self.bin) and p != self.calls)


class LayoutTests(unittest.TestCase):
    def test_ops_has_the_guide_the_scripts_and_the_declarative_files(self):
        for name in ('README.md', 'params.env.example', 'lib.sh',
                     'host/setup-devloop.sh', 'host/setup-supervisor.sh', 'host/devloop.service',
                     'host/sudoers-supervisor', 'host/config.local.toml.example',
                     'host/setup-agent-user.sh', 'host/sudoers-agent',
                     'host/setup-coordinator.sh', 'host/sudoers-coordinator',
                     'host/setup-project.sh', 'host/apply-params.sh',
                     'host/check-host.sh', 'host/migrate.md', 'host/start-role.sh',
                     'host/role-wait.sh', 'host/role-watchdog.sh',
                     'host/devloop-role-watchdog@.service', 'host/devloop-role-watchdog@.timer',
                     'host/devloop-role-watchdog-failed@.service',
                     'host/role-watchdog-project.conf', 'host/role-sentinel.sh',
                     'host/devloop-role-sentinel@.service',
                     'host/devloop-role-sentinel-failed@.service',
                     'host/role-sentinel-project.conf',
                     'host/mailbox.sh', 'host/devloop-mailbox-prune@.service',
                     'host/devloop-mailbox-prune@.timer', 'host/mailbox-prune-project.conf',
                     'host/devloop-command', 'host/devloop-command-project',
                     'github/create-apps.sh', 'github/ruleset-main.json', 'github/tokens.md',
                     *(f'github/apps/{role}.json' for role in REQUIRED)):
            self.assertTrue((OPS / name).is_file(), name)

    def test_the_scripts_are_bash(self):
        # The guide runs them with `bash <script>`; the shebang says which shell they need.
        for script in SCRIPTS:
            first = (OPS / script).read_text().splitlines()[0]
            self.assertEqual(first, '#!/usr/bin/env bash', script)

    def test_no_secret_in_ops(self):
        secret = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{20,}'
                            r'|github_pat_[A-Za-z0-9_]{20,}|client_secret|webhook_secret')
        for path in OPS.rglob('*'):
            if path.is_file():
                self.assertNotIn(path.suffix, {'.pem', '.key'}, path)
                self.assertIsNone(secret.search(path.read_text()), path)

    def test_the_local_params_stay_out_of_git(self):
        if not (ROOT / '.git').exists():
            self.skipTest('not a git checkout')
        done = subprocess.run(['git', 'check-ignore', '-q', 'ops/params.env'], cwd=ROOT)
        self.assertEqual(done.returncode, 0)

    @unittest.skipIf(BASH is None, 'bash is not installed')
    def test_the_scripts_pass_bash_n(self):
        for script in ('lib.sh', *SCRIPTS):
            done = subprocess.run([BASH, '-n', str(OPS / script)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, f'{script}: {done.stderr}')

    # A permission probe run as another user through check_as, as_user or sudo with test or [ as
    # the command: /usr/bin/test of uutils (Ubuntu 26.04's) ignores the ACLs (#554). What a
    # quoted `bash -c '…'` holds is bash's builtin, which honours them, so quotes are dropped.
    PROBE_AS_USER = re.compile(r'(?:\bcheck_as|\bas_user|\bsudo)\b.*(?:^|\s)'
                               r'(?:/usr/bin/|/bin/)?(?:test|\[)\s+-[rwx]\b')

    @classmethod
    def probes_as_user(cls, text):
        lines = text.replace('\\\n', ' ').splitlines()
        return [line.strip() for line in lines
                if cls.PROBE_AS_USER.search(re.sub(r"'[^']*'", "''", line))]

    def test_no_permission_probe_as_another_user_runs_usr_bin_test(self):
        # The pattern catches the probes #554 replaced, and not bash's builtin.
        self.assertTrue(self.probes_as_user(
            'check_as "$U" "$U legge $LOG" test -r "$LOG"\n'))
        self.assertTrue(self.probes_as_user(
            'check_as "$U" "$U legge $F" \\\n        test -r "$F"\n'))
        self.assertTrue(self.probes_as_user('sudo -u "$U" -H -- /usr/bin/test -w "$F"\n'))
        self.assertTrue(self.probes_as_user('as_user "$U" [ -x "$F" ]\n'))
        self.assertFalse(self.probes_as_user(
            'check_as "$U" "$U legge $F" /usr/bin/bash -c \'[ -r "$1" ]\' _ "$F"\n'))
        for path in sorted(OPS.rglob('*.sh')):
            with self.subTest(path=str(path.relative_to(OPS))):
                self.assertEqual(self.probes_as_user(path.read_text(encoding='utf-8')), [])

    def test_the_guide_explains_another_project_and_the_migration(self):
        guide = ' '.join((OPS / 'README.md').read_text().split())
        for phrase in ('## Un altro progetto', '**devloop nel repository gestito**',
                       "**Sorgente dell'installazione a parte** (ADR 0006, R1)", '`SOURCE_REF`',
                       '`scripts/devloop-pinned`', '`core/`', '`review_policy.sensitive_path_lists`',
                       'devloop/prompts/',
                       '## Migrazione su un\'altra macchina', 'host/migrate.md',
                       'Ubuntu 26.04 LTS su aarch64', 'shellcheck', 'tokens.md'):
            self.assertIn(phrase, guide)
        migrate = (OPS / 'host/migrate.md').read_text()
        for phrase in ('ledger-open-turns.json', 'model-unavailability.json', 'activity.json',
                       'config.local.toml', 'turn-journal.jsonl', '~/supervisor',
                       'memory', '--project-config .devloop/project.toml',
                       '--local-config .devloop/config.local.toml pin origin/main',
                       'mai due dispatcher attivi', 'systemctl stop'):
            self.assertIn(phrase, migrate)

    def test_the_guide_completes_the_manifest_flow_before_the_installation(self):
        # The manifest flow ends with the exchange of the code (POST /app-manifests/<code>/
        # conversions, within an hour); its answer holds the private key, which goes to key_dir.
        guide = ' '.join((OPS / 'README.md').read_text().split())
        exchange = guide.index('https://api.github.com/app-manifests/$CODE/conversions')
        self.assertIn('entro un\'ora', guide)
        self.assertIn('umask 077', guide)
        self.assertIn('rm -rf "$work"', guide)
        self.assertLess(exchange, guide.index('*Install App*'))
        self.assertNotIn('non serve, l\'app è già creata', guide)

    def test_the_devloop_guide_links_the_ops_guide(self):
        self.assertIn('(../../ops/README.md)', (ROOT / 'docs/devloop/guide.md').read_text())


class R3MigrationGuideTests(unittest.TestCase):
    """ops/host/migrate.md, "Migrazione di R3 su un host attivo" (#452): the order, the user, the
    complete commands of check-equivalence.py and its exit codes. Every path it cites exists: a
    path of the repository in the repository, a path of the host among those the code uses."""

    HEADING = '## Migrazione di R3 su un host attivo'
    ANCHOR = 'host/migrate.md#migrazione-di-r3-su-un-host-attivo'
    STATE = '/home/devloop/ssdlc/.ssdlc/devloop/'   # devloop's state_dir
    CLONE = '/home/devloop/ssdlc/'                  # devloop's clone: a checkout of this repo
    UPDATED = '<tmp>/r3/'                           # the updated checkout, under a placeholder
    OPERATOR = '<checkout>'                         # the operator's checkout: its placeholder
    SAVED = 'config.local.toml.prima-r3'            # the overlay of before, made by step 2
    SCRIPT = ROOT / 'ops/host/devloop/check-equivalence.py'
    # A path of the host: absolute, or under a placeholder of the top of migrate.md (#835).
    HOST_PATH = re.compile(r'(?:(?<![\w.-])/(?:home|root|tmp|etc|usr|var|run)'
                           r'|<(?:checkout|lavoro|tmp)>)(?:/[\w.-]+)*')
    REPO_PATH = re.compile(r'`((?:ops|scripts|docs|devloop|tests)/[\w./-]*[\w])`')

    def section(self):
        text = (OPS / 'host/migrate.md').read_text(encoding='utf-8')
        start = text.index(self.HEADING)
        end = text.find('\n## ', start + 1)
        return text[start:] if end < 0 else text[start:end]

    def blocks(self):
        """The shell blocks of the section, each with its continuation lines joined."""
        found = re.findall(r'```bash\n(.*?)```', self.section(), re.S)
        return ['\n'.join(line.strip() for line in re.sub(r'\\\n\s*', '', block).splitlines())
                for block in found]

    def check_command(self):
        commands = [line for block in self.blocks() for line in block.splitlines()
                    if 'check-equivalence.py' in line]
        self.assertEqual(len(commands), 1, commands)
        return shlex.split(commands[0])

    def test_the_ops_guide_links_the_section(self):
        self.assertIn(self.HEADING, (OPS / 'host/migrate.md').read_text(encoding='utf-8'))
        self.assertIn(f'({self.ANCHOR})', (OPS / 'README.md').read_text(encoding='utf-8'))

    def test_the_repository_paths_it_cites_exist(self):
        section = self.section()
        cited = set(self.REPO_PATH.findall(section))
        for link in re.findall(r'\]\(([^)#\s]+)(?:#[^)]*)?\)', section):
            if '://' not in link:
                cited.add(os.path.relpath((OPS / 'host' / link).resolve(), ROOT))
        for path in self.HOST_PATH.findall(section):
            if (path + '/').startswith(self.STATE):
                continue  # the state_dir: the test below
            for checkout in (self.UPDATED, self.CLONE):
                if path.startswith(checkout):
                    cited.add(path[len(checkout):])
        self.assertIn('ops/host/devloop/check-equivalence.py', cited)
        self.assertIn('ops/host/devloop/project.toml', cited)
        self.assertIn('ops/host/devloop/overlay.toml', cited)
        self.assertIn('scripts/devloop-pinned', cited)
        for path in sorted(cited):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).exists(), path)

    def test_the_host_paths_it_cites_are_those_the_code_uses(self):
        # The state_dir of the installation, as at the top of migrate.md; in it, only the names
        # the launcher and pin read, and the copy of the overlay that step 2 makes.
        self.assertIn('`.ssdlc/devloop`', (OPS / 'host/migrate.md').read_text(encoding='utf-8'))
        launcher = (ROOT / 'scripts/devloop-pinned').read_text(encoding='utf-8')
        names = {'current', 'config.local.toml', 'project.toml'}
        for name in names:
            self.assertIn(f"state / '{name}'", launcher)
        from devloop import pin
        self.assertEqual(pin.POINTER, 'current')
        self.assertEqual(pin.LOCAL_CONFIG, 'config.local.toml')
        names.add(self.SAVED)
        for path in set(self.HOST_PATH.findall(self.section())):
            with self.subTest(path=path):
                if path + '/' == self.STATE:
                    continue
                if path.startswith(self.STATE):
                    self.assertIn(path[len(self.STATE):], names)
                elif path.startswith(self.UPDATED) or path.startswith(self.CLONE):
                    continue  # checkouts of this repository: the test above
                else:  # the checkouts themselves (devloop's clone too)
                    self.assertIn(path, {self.UPDATED.rstrip('/'), self.CLONE.rstrip('/'),
                                         self.OPERATOR})
        saved = self.STATE + self.SAVED
        install = [line for block in self.blocks() for line in block.splitlines()
                   if line.startswith('test -e') or line.startswith('install ')]
        self.assertTrue(any(line.rstrip().endswith(saved) for line in install), install)

    def test_the_check_command_is_complete(self):
        argv = self.check_command()
        self.assertEqual(argv[:2],
                         ['python3', self.UPDATED + 'ops/host/devloop/check-equivalence.py'])
        flags = dict(zip(argv[2::2], argv[3::2]))
        self.assertEqual(len(argv[2:]), 2 * len(flags))
        self.assertEqual(flags, {
            '--before': self.STATE + 'current',
            '--before-local': self.STATE + self.SAVED,
            '--after': self.UPDATED.rstrip('/'),
            '--after-local': self.STATE + 'config.local.toml',
            '--after-project': self.STATE + 'project.toml',
        })
        source = self.SCRIPT.read_text(encoding='utf-8')
        declared = set(re.findall(r"add_argument\('(--[\w-]+)'", source))
        required = set(re.findall(r"add_argument\('(--[\w-]+)', required=True", source))
        self.assertLessEqual(set(flags), declared)
        self.assertLessEqual(required, set(flags))

    def commands(self):
        return [line for block in self.blocks() for line in block.splitlines()]

    def test_the_clone_is_updated_as_devloop_before_the_pin_and_the_restart(self):
        # #455: the launcher comes from devloop's clone, not from the pinned copy; an old clone
        # does not pass --project-config. Updated as devloop, before pin and restart; the clone
        # is in detached HEAD, so a checkout of origin/main, not a pull (#490).
        commands = self.commands()
        clone = self.CLONE.rstrip('/')
        fetch = f'sudo -u devloop -H git -C {clone} fetch origin'
        merge = f'sudo -u devloop -H git -C {clone} checkout --detach origin/main'
        self.assertIn(fetch, commands)
        self.assertIn(merge, commands)
        pins = [i for i, line in enumerate(commands) if line.endswith(' pin origin/main')]
        self.assertEqual(len(pins), 2, commands)
        self.assertLess(commands.index(fetch), commands.index(merge))
        self.assertLess(commands.index(merge), min(pins))
        section = ' '.join(self.section().split())
        step = section[section.index('6. **Clone di devloop, pin e riavvio.**'):]
        self.assertLess(step.index(merge), step.index('`sudo systemctl restart devloop`'))
        self.assertLess(step.index(merge), step.index('sudo systemctl start devloop'))
        self.assertIn("l'aggiornamento del clone di devloop del passo 6, poi `sudo systemctl "
                      'restart devloop`', section)
        # The launcher is the clone's: it passes --project-config, from the state_dir.
        launcher = (ROOT / 'scripts/devloop-pinned').read_text(encoding='utf-8')
        self.assertIn("ROOT = Path(__file__).resolve().parent.parent", launcher)
        self.assertIn("extra += ['--project-config', str(project)]", launcher)

    def test_the_pin_with_the_new_code_is_complete_and_says_when(self):
        # #455: when the copy in use precedes R3, the pin runs the updated clone's code with the
        # project file and the overlay; devloop-pinned would run the copy in use.
        lines = [line for line in self.commands() if ' -m devloop ' in line]
        self.assertEqual(len(lines), 1, lines)
        cd, command = lines[0].split(' && ')
        self.assertEqual(cd, 'cd ' + self.CLONE.rstrip('/'))
        argv = shlex.split(command)
        self.assertEqual(argv[:6], ['sudo', '-u', 'devloop', '-H', 'python3', '-m'])
        self.assertEqual(argv[6], 'devloop')
        self.assertEqual(argv[-2:], ['pin', 'origin/main'])
        options = argv[7:-2]
        flags = dict(zip(options[::2], options[1::2]))
        self.assertEqual(len(options), 2 * len(flags))
        self.assertEqual(flags, {'--project-config': self.STATE + 'project.toml',
                                 '--local-config': self.STATE + 'config.local.toml'})
        # The options and the subcommand are devloop's.
        source = (ROOT / 'devloop/__main__.py').read_text(encoding='utf-8')
        declared = set(re.findall(r"parser\.add_argument\('(--[\w-]+)'", source))
        self.assertLessEqual(set(flags), declared)
        self.assertIn("sub.add_parser('pin'", source)
        self.assertIn("pin_cmd.add_argument('ref'", source)
        section = ' '.join(self.section().split())
        for phrase in ('**Quando la copia in uso è precedente a R3**',
                       '`devloop-pinned pin` non basta perché il pin lo fa la copia in uso',
                       'Una copia precedente a R2 non passa il file di progetto',
                       "`config: missing 'test_cmd'`", 'I pin successivi tornano al launcher.',
                       'cambia il launcher (`scripts/devloop-pinned`) o ciò che il pin deve '
                       'passare alla copia nuova',
                       'di fare il pin con il codice nuovo, dal clone aggiornato'):
            self.assertIn(phrase, section)
        # R2 taught the pin to pass the project file to the check of the new copy.
        from devloop import pin
        import inspect
        self.assertIn('project', inspect.signature(pin.pin).parameters)
        self.assertIn('project', inspect.signature(pin.verify).parameters)

    def test_it_says_the_order_the_user_and_the_exit_codes(self):
        section = ' '.join(self.section().split())
        for phrase in ('### Ordine', '**prima** che devloop prenda la copia di R3',
                       '**Prima del merge della PR di R3**', '**Se il loop si è già fermato**',
                       'RestartPreventExitStatus=4', 'Tutti **come root**', 'Permission denied',
                       'legge e non scrive', 'sudo systemctl start devloop',
                       '**che cosa fare prima del merge**'):
            self.assertIn(phrase, section)
        for code in ('0', '1', '2'):
            self.assertIn(f'| {code} |', section)
        # The messages it quotes are those of the script and of devloop.
        script = self.SCRIPT.read_text(encoding='utf-8')
        self.assertIn('0 when there is none, 1 when there is\none, 2 when a side does not load',
                      script)
        for message in ('equivalent: ', 'difference(s): the migration is not equivalent',
                        'not an installation of devloop', 'the configuration does not load',
                        'not a file'):
            self.assertIn(message, section)
            self.assertIn(message, script)
        devloop = ''.join(path.read_text(encoding='utf-8')
                          for path in sorted((ROOT / 'devloop').glob('*.py')))
        for quoted, source in (('auto-pin of origin/main failed, the pinned copy is unchanged',
                                'failed, the pinned copy is unchanged: '),
                               ("config: missing 'test_cmd'", "config: missing 'test_cmd'"),
                               ('ALERT: 3 consecutive ticks failed', 'consecutive ticks failed')):
            self.assertIn(quoted, section)
            self.assertIn(source, devloop)


class DevloopPathsGuideTests(unittest.TestCase):
    """ops/host/migrate.md, "Percorsi devloop e istanza devloop@devloop (#563)": the step on the
    host that moves the clones and the state_dir to their names of devloop and turns the host
    into the instance devloop@devloop, with the order the pin needs, every point of the issue,
    the checks and the rollback."""

    HEADING = '## Percorsi devloop e istanza devloop@devloop (#563)'
    ANCHOR = 'host/migrate.md#percorsi-devloop-e-istanza-devloopdevloop-563'
    OLD, NEW = '/home/devloop/ssdlc', '/home/devloop/devloop'
    OPERATOR = '<checkout>'
    COPIES = '<lavoro>/devloop-563-prima'   # the copies of before, under a placeholder (#835)

    def section(self):
        return RootStepsGuideTests().section(self.HEADING)

    def commands(self, text=None):
        return RootStepsGuideTests.commands(self.section() if text is None else text, inline=False)

    def rollback(self):
        section = self.section()
        return section[section.index('**Rollback.**'):]

    def index(self, commands, command):
        self.assertIn(command, commands)
        return commands.index(command)

    def test_the_guides_link_it_and_it_has_its_parts(self):
        # ADR 0009 Q16 (#790) moved the host-path migration history out of README.md.
        for path in ('ops/README.md', 'docs/devloop/guide.md',
                     'docs/devloop/reference.md', 'docs/adr/0007-da-ssdlc-a-devloop.md'):
            with self.subTest(path=path):
                self.assertIn('migrate.md#percorsi-devloop-e-istanza-devloopdevloop-563',
                              (ROOT / path).read_text(encoding='utf-8'))
        section = ' '.join(self.section().split())
        for phrase in ('### Prima', '### Comandi', '**Rollback.**', '**L\'ordine.**',
                       '**Non cambiano:**', '**Il vecchio motore non si tocca:**',
                       '`host_step`', 'a loop fermo', 'come root'):
            self.assertIn(phrase, section)
        # The launcher's message names this section.
        launcher = (ROOT / 'scripts/devloop-pinned').read_text(encoding='utf-8')
        self.assertIn('section "Percorsi devloop e istanza devloop@devloop"', launcher)
        self.assertIn('Percorsi devloop e istanza devloop@devloop', self.HEADING)

    def test_everything_stops_first_and_the_pin_comes_before_the_move(self):
        commands = self.commands()
        stop = self.index(commands, 'systemctl stop devloop')
        for session in ('sudo -u supervisor -H tmux kill-session -t =devloop-supervisor',
                        'sudo -u coordinator -H tmux kill-session -t =devloop-coordinator',
                        'pgrep -u coordinator -af coordinator-wait.sh'):
            self.assertLess(stop, self.index(commands, session))
        # The pin with the state_dir of before, from the launcher of the clone not updated yet,
        # with the line of the state_dir of before at the top of the overlay for its time.
        line = 'printf \'state_dir = ".ssdlc/devloop"\\n\' | cat - config.local.toml > ' \
               f'{self.COPIES}/overlay-pin'
        fetch = self.index(commands, f'sudo -u devloop -H git -C {self.OLD} fetch origin')
        pin = self.index(commands, f'sudo -u devloop -H python3 {self.OLD}/scripts/devloop-pinned '
                                   'pin origin/main')
        self.assertLess(stop, self.index(commands, line))
        self.assertLess(self.index(commands, line), pin)
        self.assertLess(fetch, pin)
        self.assertIn('grep -x \'state_dir = ".devloop"\' '
                      f'{self.OLD}/.ssdlc/devloop/current/devloop/config.toml', commands)
        move = self.index(commands, f'mv {self.OLD} {self.NEW}')
        self.assertLess(pin, move)
        # The clone moves to origin/main, with the new launcher, only after the move; never
        # before the pin.
        detach = self.index(commands, f'sudo -u devloop -H git -C {self.NEW} checkout --detach '
                                      'origin/main')
        self.assertLess(move, detach)
        self.assertNotIn(f'sudo -u devloop -H git -C {self.OLD} checkout --detach origin/main',
                         commands[:move])
        # The line goes away after the move: the overlay is the one of before.
        remove = self.index(commands, 'grep -vx \'state_dir = ".ssdlc/devloop"\' config.local.toml'
                                      f' > {self.COPIES}/overlay-dopo')
        self.assertLess(move, remove)
        self.assertLess(remove, detach)
        self.assertIn(f'cmp config.local.toml {self.COPIES}/config.local.toml && echo uguale',
                      commands)
        # The new copy refuses the state_dir of before without the line, as the guide says.
        from devloop import __main__ as cli
        self.assertIn('is not {expected}', inspect.getsource(cli.check_project))
        self.assertIn('`project file: … is not …/.devloop/project.toml`',
                      ' '.join(self.section().split()))

    def test_the_moves_keep_owners_and_acls_and_are_checked_after(self):
        commands = self.commands()
        moves = [f'mv {self.OLD} {self.NEW}',
                 f'mv {self.NEW}/.ssdlc/devloop {self.NEW}/.devloop',
                 'mv /home/supervisor/ssdlc /home/supervisor/devloop',
                 'mv /home/coordinator/ssdlc /home/coordinator/devloop',
                 'mv /var/lib/devloop-coordination /var/lib/devloop-coordination-devloop']
        at = [self.index(commands, move) for move in moves]
        self.assertEqual(at, sorted(at))
        # Same filesystem: checked before, with stat; the ACLs checked after the moves.
        self.assertTrue(any(c.startswith("stat -c '%d %n' /home/devloop ") for c in commands))
        acl = self.index(commands, f'getfacl -p /home/devloop {self.NEW}/.devloop '
                                   f'{self.NEW}/.devloop/config.local.toml '
                                   f'{self.NEW}/.devloop/project.toml')
        self.assertLess(at[-1], acl)
        section = ' '.join(self.section().split())
        for entry in ('`user:supervisor:r--`', '`user:coordinator:r--`',
                      '`user:devloop-agent:---`', '`user:devloop-agent:--x`',
                      '`default:user:devloop-agent:---`', '`user:supervisor:--x`',
                      '`user:coordinator:--x`'):
            self.assertIn(entry, section)
        # The worktrees: listed before, repaired after the move when there are any.
        self.assertIn(f'sudo -u devloop -H git -C {self.NEW} worktree repair '
                      f'{self.NEW}/.devloop/worktrees/*', commands)
        self.assertLess(at[1], self.index(commands, f'sudo -u devloop -H git -C {self.NEW} '
                                                    'worktree list'))
        # The state_dir: the relative link and no absolute path in the state files.
        self.assertIn('readlink current', commands)
        self.assertTrue(any(c.startswith(f'grep -rlF {self.OLD} . --exclude-dir=worktrees')
                            for c in commands))
        self.assertIn('`pin-base.json`', section)
        # The keys do not move.
        self.assertNotRegex(self.section(), r'\bmv\b[^\n]*\.ghapps')
        self.assertIn('Le chiavi non si spostano.', section)

    def test_the_agent_users_clis_are_rewritten_by_root(self):
        commands = self.commands()
        path = '/home/devloop-agent/.gemini/antigravity-cli/settings.json'
        self.assertIn(f'f={path}', commands)
        self.assertIn(f'cat {self.COPIES}/agy-settings-dopo > "$f"', commands)
        self.assertIn(f'python3 -I -m json.tool {self.COPIES}/agy-settings-dopo > '
                      '/dev/null && echo json', commands)
        # A sealed file of the agent user (#438): root writes it, in place.
        self.assertIn('.gemini/antigravity-cli/settings.json', agentuser.CLI_SEALED)
        section = ' '.join(self.section().split())
        for phrase in ('`trustedWorkspaces`', 'lo riscrive root, al suo posto',
                       "l'utente degli agent non lo scrive",
                       'Le cache di agy (`~/.gemini/antigravity-cli/cache/`) e le sessioni non si '
                       'riscrivono'):
            self.assertIn(phrase, section)
        others = [c for c in commands if c.startswith(f'grep -lF {self.OLD} ')]
        self.assertEqual(len(others), 1, others)
        for name in ('/home/devloop-agent/.claude.json', '/home/devloop-agent/.codex/config.toml',
                     '/home/devloop/.codex/config.toml'):
            self.assertIn(name, others[0])

    def test_params_keep_the_users_and_the_key_dirs_with_project(self):
        block = re.search(r"cat >> params\.env <<'EOF'\n(.*?)\n\s*EOF", self.section(), re.S)
        lines = [line.strip() for line in block.group(1).splitlines()]
        values = dict(line.split('=', 1) for line in lines if not line.startswith('#'))
        self.assertEqual(values, {
            'PROJECT': 'devloop', 'DEVLOOP_USER': 'devloop', 'AGENT_USER': 'devloop-agent',
            'SUPERVISOR_USER': 'supervisor', 'COORDINATOR_USER': 'coordinator',
            'SUPERVISOR_CLONE': '/home/supervisor/devloop',
            'DEVLOOP_KEY_DIR': '/home/devloop/.ghapps',
            'SUPERVISOR_KEY_DIR': '/home/supervisor/.ghapps',
            'COORDINATOR_KEY_DIR': '/home/coordinator/.ghapps'})
        # The same values as the example's, and those of the dry runs of the setup scripts.
        example = (OPS / 'params.env.example').read_text(encoding='utf-8')
        for name, value in values.items():
            self.assertIn(f'#   {name}={value}\n', example)
        self.assertEqual({k: v for k, v in values.items() if k.endswith('_USER')},
                         DryRunTests.HOST_USERS)
        # The values that must take the defaults of PROJECT go away first.
        removed = [c for c in self.commands() if c.startswith("sed -i -E '/^(PROJECT|")]
        self.assertEqual(len(removed), 1, removed)
        for name in ('DEVLOOP_CLONE', 'SUPERVISOR_CLONE', 'SERVICE_NAME', 'SUDOERS_FILE',
                     'AGENT_SUDOERS_FILE', 'COORDINATOR_SUDOERS_FILE', 'COORDINATOR_OPS_DIR',
                     'COORDINATION_DIR', 'STATE_DIR'):
            self.assertIn(f'|{name}|' if name != 'STATE_DIR' else f'|{name})=', removed[0])

    def test_the_units_of_before_go_before_the_scripts_and_the_checks_follow(self):
        commands = self.commands()
        removals = ['rm /etc/systemd/system/devloop.service',
                    'rm -f /etc/sudoers.d/devloop-supervisor /etc/sudoers.d/devloop-agent '
                    '/etc/sudoers.d/devloop-coordinator',
                    'rm -rf /usr/local/lib/devloop-coordinator']
        last = max(self.index(commands, c) for c in removals)
        # Backed up first.
        self.assertLess(self.index(commands, 'cp -p /etc/systemd/system/devloop.service .'),
                        last)
        scripts = []
        for script in ('setup-devloop.sh', 'setup-agent-user.sh', 'setup-supervisor.sh',
                       'setup-coordinator.sh'):
            dry = self.index(commands, f'sudo bash {self.OPERATOR}/ops/host/{script} --dry-run')
            real = self.index(commands, f'sudo bash {self.OPERATOR}/ops/host/{script}')
            self.assertLess(last, dry)
            self.assertLess(dry, real)
            scripts.append(real)
        self.assertEqual(scripts, sorted(scripts))
        checks = [f'sudo bash {self.OPERATOR}/ops/host/check-host.sh',
                  f'sudo -u devloop -H python3 {self.NEW}/scripts/devloop-pinned apps',
                  f'sudo -u devloop -H python3 {self.NEW}/scripts/devloop-pinned tick --dry-run']
        for check in checks:
            self.assertLess(scripts[-1], self.index(commands, check))
        tokens = [c for c in commands if 'scripts/supervisor-token.py --state-dir '
                  f'{self.NEW}/.devloop' in c or 'scripts/coordinator-token.py --state-dir '
                  f'{self.NEW}/.devloop' in c]
        self.assertEqual(len(tokens), 2, tokens)
        start = self.index(commands, 'systemctl start devloop@devloop')
        self.assertLess(max(self.index(commands, c) for c in checks), start)
        for role in ('supervisor', 'coordinator'):
            self.assertLess(start, self.index(
                commands, f'sudo bash {self.OPERATOR}/ops/host/start-role.sh {role}'))
        # No script of ops/host runs from devloop's clone, old or new.
        for command in commands:
            self.assertNotIn(f'{self.OLD}/ops/', command)
            self.assertNotIn(f'{self.NEW}/ops/', command)

    def test_the_rollback_undoes_every_step(self):
        commands = self.commands(self.rollback())
        for command in (
                'systemctl disable devloop@devloop',
                'rm -r /etc/systemd/system/devloop@devloop.service.d',
                'rm -f /etc/sudoers.d/devloop-supervisor-devloop '
                '/etc/sudoers.d/devloop-agent-devloop /etc/sudoers.d/devloop-coordinator-devloop',
                'rm -rf /usr/local/lib/devloop-coordinator-devloop',
                'cp -p devloop.service /etc/systemd/system/devloop.service',
                f'cp -p params.env {self.OPERATOR}/ops/params.env',
                'cat agy-settings.json > /home/devloop-agent/.gemini/antigravity-cli/settings.json',
                'mv /var/lib/devloop-coordination-devloop /var/lib/devloop-coordination',
                'mv /home/coordinator/devloop /home/coordinator/ssdlc',
                'mv /home/supervisor/devloop /home/supervisor/ssdlc',
                f'mv {self.NEW}/.devloop {self.NEW}/.ssdlc/devloop',
                f'mv {self.NEW} {self.OLD}',
                f'sudo -u devloop -H git -C {self.OLD} checkout --detach "$(cat clone-head)"',
                f'cat {self.COPIES}/overlay-pin > config.local.toml',
                f'cat {self.COPIES}/config.local.toml > config.local.toml',
                'systemctl start devloop'):
            self.assertIn(command, commands)
        pin = [c for c in commands if c.startswith(f'sudo -u devloop -H python3 {self.OLD}/'
                                                    'scripts/devloop-pinned pin ')]
        self.assertEqual(len(pin), 1, pin)
        self.assertLess(commands.index(f'cat {self.COPIES}/overlay-pin > config.local.toml'),
                        commands.index(pin[0]))
        self.assertLess(commands.index(pin[0]), commands.index(
            f'cat {self.COPIES}/config.local.toml > config.local.toml'))
        # The tag of the old engine is never touched, nor removed.
        self.assertNotIn('ssdlc-engine-final', ' '.join(self.commands()))


class KeyDirMoveGuideTests(OpsTestCase):
    """ops/host/migrate.md, "Spostare una key_dir (#582)": the move of the key_dir of a role on a
    host in service, after its position was exposed. Its steps run here on temporary
    directories: everything but the commands of the host (systemctl, sudo, tmux, pkill)."""

    HEADING = '## Spostare una key_dir (#582)'
    ANCHOR = 'host/migrate.md#spostare-una-key_dir-582'
    HOST = ('systemctl', 'sudo ', 'tmux', 'pkill')

    def section(self):
        return RootStepsGuideTests().section(self.HEADING)

    def commands(self, text=None):
        """The commands, with their spaces collapsed (the comments that name the roles stay)."""
        return [' '.join(c.split()) for c in RootStepsGuideTests.commands(
            self.section() if text is None else text, inline=False)]

    def blocks(self, part):
        """The shell blocks of the steps (``part`` 'steps') or of the rollback ('rollback')."""
        section = self.section()
        at = section.index('**Rollback.**')
        text = section[:at] if part == 'steps' else section[at:]
        return [textwrap.dedent(block) for block in re.findall(r'```bash\n(.*?)```', text, re.S)]

    def index(self, commands, command):
        self.assertIn(command, commands)
        return commands.index(command)

    def test_the_guides_link_it_and_it_has_its_parts(self):
        self.assertIn(f'({self.ANCHOR})', (OPS / 'README.md').read_text(encoding='utf-8'))
        for path in ('params.env.example', 'host/check-host.sh'):
            with self.subTest(path=path):
                text = (OPS / path).read_text(encoding='utf-8').replace('\\"', '"')
                self.assertIn('ops/host/migrate.md, "Spostare una key_dir"', text)
        self.assertIn('Spostare una key_dir', self.HEADING)
        section = ' '.join(self.section().split())
        for phrase in ('### Comandi', '**Rollback.**', '**a loop fermo**',
                       '**Le chiavi non cambiano**: non è una rotazione',
                       '**Il nome nuovo non si pubblica**', 'con l\'agent dell\'host, come root',
                       '`DEVLOOP_KEY_DIR`', '`SUPERVISOR_KEY_DIR`', '`COORDINATOR_KEY_DIR`',
                       '`key_dir` in `[apps]` dell\'overlay', 'mai copiate lasciando l\'originale',
                       '`start-role.sh supervisor`', '`start-role.sh coordinator`'):
            self.assertIn(phrase, section)

    def test_the_order_of_the_steps(self):
        commands = self.commands()
        stop = self.index(commands, 'systemctl stop devloop@devloop # devloop')
        move = self.index(commands, 'find "$vecchia" -mindepth 1 -maxdepth 1 -exec mv -n -t '
                                    '"$nuova" -- {} +')
        params = self.index(commands, 'printf \'%s=%s\\n\' "$parametro" "$nuova" >> "$params"')
        setup = self.index(commands, 'sudo bash <checkout>/ops/host/setup-$ruolo.sh')
        check = self.index(commands, 'sudo bash <checkout>/ops/host/check-host.sh --no-apps')
        start = self.index(commands, 'systemctl start devloop@devloop')
        self.assertLess(stop, move)
        self.assertLess(move, params)
        self.assertLess(params, setup)
        self.assertLess(setup, check)
        self.assertLess(check, start)
        for role in ('supervisor', 'coordinator'):
            self.assertLess(check, self.index(
                commands, f'sudo bash <checkout>/ops/host/start-role.sh {role}'))
        # The keys move, never copied; the new name is never printed, only written to files.
        for command in commands + self.commands(self.section()[self.section().index(
                '**Rollback.**'):]):
            with self.subTest(command=command):
                if re.match(r'(cp|rsync|install)\b', command) and not command.startswith(
                        'install -d'):
                    self.assertNotIn('$vecchia', command)
                    self.assertNotIn('$nuova', command)
                if re.match(r'(echo|printf|cat)\b', command) and '$nuova' in command:
                    self.assertIn('>', command)

    def installation(self, base, overlay_text, **params):
        """A host under ``base``: the homes of the three roles, each with its key_dir of
        default and keys of the project, the overlay ``overlay_text`` and params.env."""
        homes = {role: base / 'home' / role for role in ('devloop', 'supervisor', 'coordinator')}
        for role, home in homes.items():
            keys = home / '.ghapps'
            keys.mkdir(parents=True)
            keys.chmod(0o700)
            for app in {'devloop': DEVLOOP_KEYS, 'supervisor': SUPERVISOR_KEYS,
                        'coordinator': ('coordinator',)}[role]:
                key = keys / f'{PREFIX}{app}.2026-11-18.private-key.pem'
                key.write_text('not a key\n')
                key.chmod(0o600)
        overlay = base / 'state/config.local.toml'
        overlay.parent.mkdir(parents=True)
        overlay.write_text(overlay_text)
        path = self.params(DEVLOOP_HOME=str(homes['devloop']),
                           SUPERVISOR_HOME=str(homes['supervisor']),
                           COORDINATOR_HOME=str(homes['coordinator']), **params)
        moved = base / 'params.env'
        path.rename(moved)
        return homes, overlay, moved

    def run_blocks(self, blocks, base, role, param, params, overlay):
        """The blocks, in one shell as the section asks, with the values of the role, ``ME`` as
        its user and the paths of the host, and the placeholders of the operator's checkout and
        of root's work directory, replaced by those under ``base``."""
        script = 'set -e\n' + '\n'.join(b for b in blocks if not any(h in b for h in self.HOST))
        for name, value in (('ruolo', role), ('utente', ME), ('parametro', param)):
            script = re.sub(rf'^{name}=\S+', f'{name}={value}', script, count=1, flags=re.M)
        for old, new in (('<checkout>/ops/params.env', str(params)),
                         ('<checkout>/ops', str(OPS)),
                         ('/home/devloop/devloop/.devloop/config.local.toml', str(overlay)),
                         ('<lavoro>/keydir-582-', f'{base}/lavoro/keydir-582-')):
            self.assertIn(old, script)
            script = script.replace(old, new)
        return subprocess.run([BASH, '-c', script], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120,
                              env=dict(os.environ, LC_ALL='C.UTF-8'))

    def key_dir(self, params, param):
        return DryRunTests.resolved(self, params, param)[param]

    def test_the_steps_move_the_key_dir_of_devloop_and_the_rollback_brings_it_back(self):
        apps = '[apps.dispatcher]\napp_id = 1\nslug = "x-dispatcher"\n'
        # The overlay with key_dir, without it under [apps], and without the line [apps] (the
        # table declared only by [apps.<role>]), with or without a final newline.
        for name, text in (('with key_dir', f'repo = "o/r"\n[apps]\nkey_dir = "~/.ghapps"\n{apps}'),
                           ('default key_dir', f'repo = "o/r"\n[apps]\n{apps}'),
                           ('apps with a comment', f'repo = "o/r"\n[apps]  # le app\n{apps}'),
                           ('implicit apps', f'repo = "o/r"\n{apps}'),
                           ('implicit apps no newline', f'repo = "o/r"\n{apps}'.rstrip('\n'))):
            with self.subTest(overlay=name):
                base = self.tmp / name.replace(' ', '-')
                homes, overlay, params = self.installation(
                    base, text, DEVLOOP_KEY_DIR=str(self.tmp / name.replace(' ', '-') /
                                                    'home/devloop/.ghapps'))
                old = homes['devloop'] / '.ghapps'
                names = sorted(p.name for p in old.iterdir())
                done = self.run_blocks(self.blocks('steps'), base, 'devloop', 'DEVLOOP_KEY_DIR',
                                       params, overlay)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout.splitlines()
                for line in ('pronto', 'spostata', 'params', 'True', f'700 {ME}'):
                    self.assertIn(line, out)
                self.assertEqual(out.count(f'600 {ME}'), len(names))
                # A new directory beside the old one, 700, with the keys moved, 600; the old one
                # is gone; the new name is never printed.
                self.assertFalse(old.exists())
                new = [p for p in homes['devloop'].iterdir()
                       if re.fullmatch(r'\.[0-9a-f]{16}', p.name)]
                self.assertEqual(len(new), 1, list(homes['devloop'].iterdir()))
                new = new[0]
                self.assertEqual(stat.S_IMODE(new.stat().st_mode), 0o700)
                self.assertEqual(sorted(p.name for p in new.iterdir()), names)
                for key in new.iterdir():
                    self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
                self.assertNotIn(new.name, done.stdout + done.stderr)
                # params.env and the overlay name the new key_dir; the rest of the overlay stays.
                self.assertEqual(self.key_dir(params, 'DEVLOOP_KEY_DIR'), str(new))
                data = tomllib.loads(overlay.read_text())
                self.assertEqual(data['apps']['key_dir'], str(new))
                self.assertEqual(data['apps']['dispatcher'], {'app_id': 1, 'slug': 'x-dispatcher'})
                copies = base / 'lavoro/keydir-582-devloop'
                self.assertEqual((copies / 'vecchia').read_text(), f'{old}\n')
                self.assertEqual((copies / 'config.local.toml').read_text(), text)
                # The other roles do not change.
                for role in ('supervisor', 'coordinator'):
                    self.assertTrue((homes[role] / '.ghapps').is_dir())
                # The rollback, in the shell of step 1: everything as before.
                done = self.run_blocks(self.blocks('steps')[:1] + self.blocks('rollback'), base,
                                       'devloop', 'DEVLOOP_KEY_DIR', params, overlay)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn('params', done.stdout.splitlines())
                self.assertFalse(new.exists())
                self.assertEqual(sorted(p.name for p in old.iterdir()), names)
                self.assertEqual(stat.S_IMODE(old.stat().st_mode), 0o700)
                self.assertEqual(self.key_dir(params, 'DEVLOOP_KEY_DIR'), str(old))
                self.assertEqual(overlay.read_text(), text)

    def test_the_steps_move_the_key_dir_of_the_supervisor_of_its_default(self):
        # SUPERVISOR_KEY_DIR not written in params.env: the key_dir of before is the default,
        # and the parameter is added. The overlay is devloop's: its step is not run.
        text = 'repo = "o/r"\n[apps]\nkey_dir = "~/.ghapps"\n'
        homes, overlay, params = self.installation(self.tmp, text)
        old = homes['supervisor'] / '.ghapps'
        names = sorted(p.name for p in old.iterdir())
        steps = [b for b in self.blocks('steps') if 'tomllib' not in b]
        done = self.run_blocks(steps, self.tmp, 'supervisor', 'SUPERVISOR_KEY_DIR', params,
                               overlay)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(old.exists())
        new = self.key_dir(params, 'SUPERVISOR_KEY_DIR')
        self.assertEqual(Path(new).parent, homes['supervisor'])
        self.assertEqual(sorted(p.name for p in Path(new).iterdir()), names)
        self.assertEqual(params.read_text().count('SUPERVISOR_KEY_DIR='), 1)
        self.assertEqual(overlay.read_text(), text)
        self.assertTrue((homes['devloop'] / '.ghapps').is_dir())


class RootStepsGuideTests(unittest.TestCase):
    """ops/host/migrate.md (#490): the scripts of ops/host run as root from the operator's
    checkout, never from devloop's clone, which devloop can write; devloop's clone, in detached
    HEAD, is updated with a checkout of origin/main, never with a pull. And the section that
    turns on the agent user (#415)."""

    CLONE = '/home/devloop/ssdlc'
    OPERATOR = '<checkout>'
    SECTIONS =('## Migrazione di R3 su un host attivo',
                '## File delle CLI di root sull\'utente degli agent (#438)',
                '## Attivazione dell\'utente degli agent (#415)')
    ACTIVATION = '## Attivazione dell\'utente degli agent (#415)'

    def text(self):
        return (OPS / 'host/migrate.md').read_text(encoding='utf-8')

    def section(self, heading):
        text = self.text()
        start = text.index(f'\n{heading}\n')
        end = text.find('\n## ', start + 1)
        return text[start:] if end < 0 else text[start:end]

    @staticmethod
    def commands(text, inline=True):
        """The commands of ``text``: the lines of its shell blocks, with their continuation
        lines joined, and its inline code (with ``inline``)."""
        lines = []
        for block in re.findall(r'```bash\n(.*?)```', text, re.S):
            block = re.sub(r'\\\n\s*', '', block)
            lines += [line.strip() for line in block.splitlines() if line.strip()]
        if inline:
            prose = re.sub(r'```.*?```', '', text, flags=re.S)
            lines += [' '.join(code.split())
                      for code in re.findall(r'`([^`\n]+(?:\n[^`\n]+)*)`', prose)]
        return lines

    def test_no_root_command_runs_a_script_of_devloops_clone(self):
        for path in ('host/migrate.md', 'README.md'):
            text = (OPS / path).read_text(encoding='utf-8')
            for command in self.commands(text):
                with self.subTest(path=path, command=command):
                    if command.startswith('sudo -u devloop ') or \
                            command.startswith('sudo -u devloop-agent '):
                        continue  # not as root
                    self.assertNotIn(f'{self.CLONE}/ops/', command)

    def test_no_pull_on_devloops_clone(self):
        text = self.text()
        self.assertNotIn('pull --ff-only', text)
        for command in self.commands(text):
            if self.CLONE in command and ' git ' in f' {command} ':
                with self.subTest(command=command):
                    self.assertNotIn(' pull', command)
                    self.assertNotIn('merge --ff-only', command)

    def test_the_sections_use_the_operators_checkout_and_a_detached_checkout(self):
        detach = f'sudo -u devloop -H git -C {self.CLONE} checkout --detach origin/main'
        fetch = f'sudo -u devloop -H git -C {self.CLONE} fetch origin'
        for heading in self.SECTIONS:
            with self.subTest(section=heading):
                commands = self.commands(self.section(heading))
                self.assertIn(fetch, commands)
                self.assertIn(detach, commands)
                self.assertLess(commands.index(fetch), commands.index(detach))
                # Every script of ops/host runs from the operator's checkout, by its full path.
                scripts = [c for c in commands if re.search(r'\bops/host/[\w-]+\.sh\b', c)]
                for command in scripts:
                    self.assertTrue(command.startswith(f'sudo bash {self.OPERATOR}/ops/host/'),
                                    command)
                if heading != self.SECTIONS[0]:
                    self.assertTrue(scripts, heading)
                    for line in (f'git -C {self.OPERATOR} fetch origin',
                                 f'git -C {self.OPERATOR} checkout --detach origin/main',
                                 f'test -f {self.OPERATOR}/ops/params.env'):
                        self.assertIn(line, commands)
                        # The operator's checkout is updated before its scripts run.
                        self.assertLess(commands.index(line), commands.index(scripts[0]))
        section = ' '.join(self.section(self.SECTIONS[1]).split())
        self.assertIn('**come root dal checkout dell\'operatore**', section)
        self.assertIn('manca `ops/params.env`', section)

    def test_the_cli_probe_uses_the_shell_tool_and_the_guide_says_what_to_do(self):
        # #494: a question without commands does not start the shell tool of agy, which
        # stopped with permission denied on a directory it creates at its first command.
        section = self.section(self.SECTIONS[1])
        commands = self.commands(section, inline=False)
        script = (OPS / 'host/check-host.sh').read_text(encoding='utf-8')
        prompt = re.search(r"^SHELL_PROMPT='(.*)'$", script, re.M).group(1)
        self.assertIn(f"P='{prompt}'", commands)
        self.assertIn('git --version', prompt)
        agy = [c for c in commands if c.startswith('sudo -u devloop-agent -H '
                                                   '/home/devloop-agent/.local/bin/agy -p "$P"')]
        self.assertEqual(len(agy), 1, commands)
        self.assertIn('"command(git --version)"', agy[0])
        for cli in ('claude', 'codex'):
            self.assertTrue([c for c in commands if c.startswith(
                f'sudo -u devloop-agent -H /home/devloop-agent/.local/bin/{cli} ') and '"$P"' in c],
                cli)
        self.assertNotIn('claude -p ciao', section)
        # #517: what to do when a directory of the CLIs holds an entry devloop does not admit.
        start = section.index('\n### Una voce sconosciuta in una directory delle CLI\n')
        case = section[start:]
        flat = ' '.join(case.split())
        steps = ['`sudo systemctl stop devloop`', 'come `devloop-agent`',
                 'rimuoverla come `devloop-agent`', '`CLI_ALLOWED` di `devloop/agentuser.py`',
                 '`AGENT_CLI_ALLOWED` di `ops/lib.sh`', '`CLI_CLEARED`',
                 f'`sudo bash {self.OPERATOR}/ops/host/check-host.sh --no-apps`']
        at = -1
        for step in steps:
            with self.subTest(step=step):
                self.assertIn(step, flat[at + 1:])
                at = flat.index(step, at + 1)
        self.assertIn('con una PR', flat)
        self.assertIn('(#una-voce-sconosciuta-in-una-directory-delle-cli)', section)
        self.assertIn('(host/migrate.md#una-voce-sconosciuta-in-una-directory-delle-cli)',
                      (OPS / 'README.md').read_text(encoding='utf-8'))
        self.assertNotIn('permission-denied', (OPS / 'host/migrate.md').read_text(
            encoding='utf-8'))

    def test_the_guide_says_how_to_put_agy_back_among_the_reviewers(self):
        # #525: the operator took agy out of the reviewers while cli.log, a link, was refused;
        # after the pin of the fix it goes back, with the loop stopped, after check-host.sh.
        section = self.section(self.SECTIONS[1])
        start = section.index('\n### Il link `cli.log` di agy (#525)\n')
        flat = ' '.join(section[start:].split())
        for phrase in ('`cli.log -> log/cli-<YYYYMMDD_HHMMSS>.log`', '`CLI_LINKS` di',
                       '`AGENT_CLI_LINKS` di `ops/lib.sh`', 'con `..`',
                       '`[roles] reviewers = ["codex-reviewer", "claude-reviewer"]`'):
            self.assertIn(phrase, flat)
        steps = ['**dopo il pin**', '`sudo systemctl stop devloop`',
                 'devloop-pinned status`',
                 f'`sudo bash {self.OPERATOR}/ops/host/check-host.sh --no-apps`',
                 'rimettere `agy-reviewer` in `[roles] reviewers`',
                 '/home/devloop/ssdlc/.ssdlc/devloop/config.local.toml',
                 '`sudo systemctl start devloop`']
        at = -1
        for step in steps:
            with self.subTest(step=step):
                self.assertIn(step, flat[at + 1:])
                at = flat.index(step, at + 1)

    def test_the_activation_has_every_step_and_the_rollback(self):
        text = self.section(self.ACTIVATION)
        commands = self.commands(text)
        setup = f'sudo bash {self.OPERATOR}/ops/host/setup-agent-user.sh'
        overlay = ('sudo -u devloop -H "${EDITOR:-vi}" '
                   '/home/devloop/ssdlc/.ssdlc/devloop/config.local.toml')
        steps = [
            'sudo systemctl stop devloop',
            f'{setup} --unseal',
            'sudo -iu devloop-agent /home/devloop-agent/.local/bin/claude',
            'sudo -iu devloop-agent /home/devloop-agent/.local/bin/codex',
            'sudo -iu devloop-agent /home/devloop-agent/.local/bin/agy',
            # #743: codex once, so that it creates its system skills before the sealing.
            'sudo -iu devloop-agent /home/devloop-agent/.local/bin/codex exec '
            "--skip-git-repo-check -s read-only 'Reply with OK.'",
            setup,
            overlay,
            f'sudo bash {self.OPERATOR}/ops/host/check-host.sh --no-apps',
            'sudo systemctl start devloop',
        ]
        at = -1
        for step in steps:
            with self.subTest(step=step):
                self.assertIn(step, commands[at + 1:])
                at = commands.index(step, at + 1)
        # The versions: devloop's before the installation, devloop-agent's after, the same.
        versions = [c for c in commands if c.endswith('--version')]
        self.assertEqual(len(versions), 2, versions)
        self.assertIn('sudo -u devloop -H env PATH=/home/devloop/.local/bin:', versions[0])
        self.assertIn('sudo -u devloop-agent -H /home/devloop-agent/.local/bin/$cli', versions[1])
        self.assertLess(commands.index(versions[0]), commands.index(f'{setup} --unseal'))
        self.assertLess(commands.index(f'{setup} --unseal'), commands.index(versions[1]))
        self.assertLess(commands.index(versions[1]), commands.index(steps[2]))
        # The default PATH of the unit is the one the guide uses for devloop's CLIs.
        lib = (OPS / 'lib.sh').read_text(encoding='utf-8')
        self.assertIn(': "${DEVLOOP_PATH:=$DEVLOOP_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin}"',
                      lib)
        self.assertIn('PATH=/home/devloop/.local/bin:/usr/local/bin:/usr/bin:/bin', versions[0])
        # The installation is the ops guide's, with the same method and versions.
        flat = ' '.join(text.split())
        self.assertIn('(../README.md#5-utente-degli-agent-e-cli)', flat)
        self.assertIn('**con lo stesso metodo e le stesse versioni**', flat)
        self.assertIn('### 5. Utente degli agent e CLI', (OPS / 'README.md').read_text())
        # The key in the overlay, the check and the rollback.
        self.assertIn('```toml [agent_user] name = "devloop-agent" ```', flat)
        self.assertIn('**Rollback.**', text)
        rollback = self.commands(text[text.index('**Rollback.**'):], inline=False)
        self.assertEqual(rollback, ['sudo systemctl stop devloop', overlay,
                                    'sudo systemctl start devloop'])
        script = (OPS / 'host/check-host.sh').read_text(encoding='utf-8')
        self.assertIn('--no-apps', script)
        self.assertIn('non imposta [agent_user] name', script)
        # The ops guide links the section.
        self.assertIn('(host/migrate.md#attivazione-dellutente-degli-agent-415)',
                      (OPS / 'README.md').read_text(encoding='utf-8'))


@unittest.skipIf(BASH is None, 'bash is not installed')
class RoleSetsMigrationGuideTests(unittest.TestCase):
    """ops/host/migrate.md for #643: the users of the roles per set of apps (S1) and the reads of
    the supervisor with its app (S2)."""

    S1 = '## Utenti dei ruoli per insieme di app (#643)'
    S2 = '## Letture del supervisore con la sua app (#643)'

    def section(self, heading):
        return RootStepsGuideTests().section(heading)

    def test_the_sections_are_linked_where_the_choice_is_described(self):
        for anchor, documents in (
                ('utenti-dei-ruoli-per-insieme-di-app-643',
                 ('ops/README.md', 'docs/adr/0002-ruoli-e-responsabilita.md')),
                ('letture-del-supervisore-con-la-sua-app-643',
                 ('ops/github/tokens.md', 'docs/adr/0002-ruoli-e-responsabilita.md'))):
            for document in documents:
                with self.subTest(document=document, anchor=anchor):
                    self.assertIn(f'migrate.md#{anchor})', (ROOT / document).read_text())
        adr = (ROOT / 'docs/adr/0002-ruoli-e-responsabilita.md').read_text()
        self.assertIn('### Precisazione del 2026-11-24: utenti dei ruoli per insieme di app (#643)',
                      adr)
        self.assertIn('https://github.com/brushtyler/devloop/issues/643#issuecomment-7147818209',
                      adr)

    def test_the_users_of_a_set_become_those_of_the_project_that_stays(self):
        # Steps 1 to 3, run on two projects of one set with the users of #629: afterwards both
        # resolve the users and the key_dirs of before of the project that stays, written.
        section = self.section(self.S1)
        self.assertIn('**Rollback**', section)
        commands = RootStepsGuideTests.commands(section, inline=False)
        steps = commands[:commands.index(next(c for c in commands if c.startswith('for f in "${insieme[@]}"; do [ "$f" = "$resta" ] && continue; c=$(copia "$f"); p=$(leggi')))]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            files = {}
            for project in ('widget', 'gadget'):
                files[project] = tmp / f'params-{project}.env'
                files[project].write_text(f'REPO=acme/{project}\nAPP_PREFIX=acme-\n'
                                          f'PROJECT={project}\n')
            script = []
            for line in steps:
                line = line.replace('<checkout>/ops', str(OPS))
                line = line.replace('<parametri del progetto che resta>', str(files['widget']))
                line = line.replace('<parametri di ogni progetto dell\'insieme>',
                                    f'{files["widget"]} {files["gadget"]}')
                if line.startswith('copie='):
                    line = f'copie={tmp}/copie'
                script.append(line)
            env = dict(os.environ, LC_ALL='C.UTF-8',
                       SYSTEMD_DIR=str(tmp / 'systemd'))
            done = subprocess.run([BASH, '-c', '\n'.join(script)], capture_output=True,
                                  text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            self.assertIn('pronto\n', out)
            # Step 2: the users of #629 before, those of the set now.
            self.assertIn('params-gadget.env SUPERVISOR_USER: supervisor-gadget -> '
                          'supervisor-acme\n', out)
            self.assertIn('nessuna\n', out)
            # Step 3: every project of the set has the users of before of widget, written.
            for name, value in (('SUPERVISOR_USER', 'supervisor-widget'),
                                ('COORDINATOR_USER', 'coordinator-widget'),
                                ('SUPERVISOR_KEY_DIR', '/home/supervisor-widget/.ghapps-widget'),
                                ('COORDINATOR_KEY_DIR',
                                 '/home/coordinator-widget/.ghapps-widget')):
                for project in ('widget', 'gadget'):
                    self.assertIn(f'params-{project}.env {name}: {value}\n', out)
                    self.assertIn(f'\n{name}={value}\n', files[project].read_text())
            # The copies keep the parameters of before, for the rollback.
            self.assertNotIn('SUPERVISOR_USER', (tmp / 'copie/params-gadget.env').read_text())

    def s1_script(self, tmp, files, wanted):
        """The commands of the steps ``wanted`` of the section S1 (``(prefix, count)`` pairs:
        the ``count`` commands from the first that starts with ``prefix``), with the
        placeholders filled for the files ``files`` (the first is the project that stays) and
        the copies under ``tmp``."""
        commands = RootStepsGuideTests.commands(self.section(self.S1), inline=False)
        lines = []
        for prefix, count in wanted:
            start = commands.index(next(c for c in commands if c.startswith(prefix)))
            lines += commands[start:start + count]
        script = []
        for line in lines:
            line = line.replace('<checkout>/ops', str(OPS))
            line = line.replace('<parametri del progetto che resta>', str(files[0]))
            line = line.replace('<parametri di ogni progetto dell\'insieme>',
                                ' '.join(str(f) for f in files))
            if line.startswith('copie='):
                line = f'copie={tmp}/copie'
            script.append(line)
        return '\n'.join(script)

    STEP1 = ('ops=', 8)
    STEP2 = ('for f in "${insieme[@]}"; do for n in', 3)
    STEP3 = ('r=$(copia "$resta")', 4)
    STEP6 = ('for f in "${insieme[@]}"; do [ "$f" = "$resta" ] && continue; c=$(copia "$f"); '
             'home=', 2)

    def test_the_cleanup_touches_only_the_users_and_the_key_dirs_that_change(self):
        # R1-1: steps 2 and 6 role by role. Already shared: step 2 says so, and step 6 keeps the
        # keys, the ACLs and the groups of the users that stay. To bring together: step 6
        # removes only the copies of the keys in the key_dirs of before, and the ACLs and the
        # groups of the users of before.
        for shared in (True, False):
            with self.subTest(shared=shared), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                bin_dir = tmp / 'bin'
                bin_dir.mkdir()
                calls = tmp / 'calls'
                for name in ('setfacl', 'gpasswd'):
                    (bin_dir / name).write_text(f'#!/bin/sh\necho "{name} $*" >> {calls}\n')
                    (bin_dir / name).chmod(0o755)
                (bin_dir / 'id').write_text('#!/bin/sh\n[ "$1" = -u ] && exit 0\n'
                                            'exec /usr/bin/id "$@"\n')
                (bin_dir / 'id').chmod(0o755)
                keys = {'SUPERVISOR_KEY_DIR': ('sup', 'acme-supervisor'),
                        'COORDINATOR_KEY_DIR': ('coord', 'acme-coordinator')}
                for name, (directory, app) in keys.items():
                    (tmp / 'keys' / directory).mkdir(parents=True)
                    (tmp / 'keys' / directory / f'{app}.2026-11-24.private-key.pem').write_text(
                        f'key of {app}\n')
                files = []
                for project in ('widget', 'gadget'):
                    path = tmp / f'params-{project}.env'
                    lines = [f'REPO=acme/{project}', 'APP_PREFIX=acme-', f'PROJECT={project}']
                    if shared or project == 'widget':
                        if shared:
                            lines += ['SUPERVISOR_USER=supervisor-widget',
                                      'COORDINATOR_USER=coordinator-widget']
                        lines += [f'{name}={tmp}/keys/{directory}'
                                  for name, (directory, _) in keys.items()]
                    else:
                        # The users of #629, with key_dirs of their own holding copies.
                        for name, (directory, app) in keys.items():
                            old = tmp / 'old' / directory
                            old.mkdir(parents=True)
                            shutil.copyfile(
                                tmp / 'keys' / directory / f'{app}.2026-11-24.private-key.pem',
                                old / f'{app}.2026-11-24.private-key.pem')
                            lines.append(f'{name}={old}')
                    path.write_text('\n'.join(lines) + '\n')
                    files.append(path)
                steps = [self.STEP1, self.STEP2] + ([] if shared else [self.STEP3]) + [self.STEP6]
                env = dict(os.environ, LC_ALL='C.UTF-8', SYSTEMD_DIR=str(tmp / 'systemd'),
                           PATH=f'{bin_dir}:{os.environ.get("PATH", "/usr/bin:/bin")}')
                done = subprocess.run([BASH, '-c', self.s1_script(tmp, files, steps)],
                                      capture_output=True, text=True, env=env,
                                      stdin=subprocess.DEVNULL, timeout=120)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                # The keys of the set stay, always.
                self.assertEqual(len(list((tmp / 'keys').glob('*/*.private-key.pem'))), 2)
                acted = calls.read_text() if calls.exists() else ''
                if shared:
                    self.assertIn("già dell'insieme\n", out)
                    self.assertNotIn('da riunire', out)
                    self.assertIn('resta: supervisor-widget\n', out)
                    self.assertIn(f'resta: {tmp}/keys/sup\n', out)
                    self.assertNotIn('vuota:', out)
                    self.assertEqual(acted, '')
                else:
                    self.assertIn('da riunire\n', out)
                    self.assertIn(f'vuota: {tmp}/old/sup\n', out)
                    self.assertIn(f'vuota: {tmp}/old/coord\n', out)
                    self.assertFalse((tmp / 'old/sup').exists())
                    self.assertNotIn('diversa:', out)
                    for user in ('supervisor-gadget', 'coordinator-gadget'):
                        self.assertIn(f'setfacl -x u:{user} ', acted)
                        self.assertIn(f'gpasswd -d {user} ', acted)
                    self.assertNotIn('widget', acted.replace('/params-widget', ''))

    def test_the_clone_of_the_tokens_moves_forward_only_on_its_branch(self):
        # R1-4: S2, step 2, without SOURCE_REPO: the supervisor's clone of before #643 moves to
        # origin/<DEFAULT_BRANCH>, only forward and only on that branch.
        section = self.section(self.S2)
        commands = RootStepsGuideTests.commands(section, inline=False)
        start = commands.index(next(c for c in commands if c.startswith('u=$(leggi')))
        step = commands[start:start + 2]
        # R2-1: fetch and merge run only when the check of the branch succeeds.
        self.assertTrue(step[-1].startswith('[ "$(sudo -u "$u" -H git -C "$clone" symbolic-ref'),
                        step)
        self.assertIn('&& sudo -u "$u" -H git -C "$clone" fetch origin && ', step[-1])
        self.assertTrue(step[-1].endswith('merge --ff-only "origin/$ramo"'), step)
        s1 = RootStepsGuideTests.commands(self.section(self.S1), inline=False)
        leggi = next(c for c in s1 if c.startswith('leggi()'))
        git_env = dict(os.environ, LC_ALL='C.UTF-8', GIT_AUTHOR_NAME='t',
                       GIT_AUTHOR_EMAIL='t@example.invalid', GIT_COMMITTER_NAME='t',
                       GIT_COMMITTER_EMAIL='t@example.invalid', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_CONFIG_NOSYSTEM='1')

        def git(*args, cwd):
            return subprocess.run(['git', *args], cwd=cwd, env=git_env, capture_output=True,
                                  text=True, check=True, timeout=60).stdout.strip()

        for case in ('behind', 'diverged', 'other branch'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                origin, work, clone = tmp / 'origin.git', tmp / 'work', tmp / 'clone'
                git('init', '-q', '--bare', '-b', 'main', str(origin), cwd=tmp)
                git('clone', '-q', str(origin), str(work), cwd=tmp)
                (work / 'f').write_text('before #643\n')
                git('add', 'f', cwd=work)
                git('commit', '-q', '-m', 'before', cwd=work)
                git('push', '-q', 'origin', 'HEAD:main', cwd=work)
                git('clone', '-q', str(origin), str(clone), cwd=tmp)
                (work / 'f').write_text('with #643\n')
                git('commit', '-q', '-am', 'with', cwd=work)
                git('push', '-q', 'origin', 'HEAD:main', cwd=work)
                if case == 'diverged':
                    (clone / 'g').write_text('of the supervisor\n')
                    git('add', 'g', cwd=clone)
                    git('commit', '-q', '-m', 'local', cwd=clone)
                elif case == 'other branch':
                    git('checkout', '-q', '-b', 'look', cwd=clone)
                params = tmp / 'params.env'
                params.write_text(f'REPO=acme/widget\nAPP_PREFIX=acme-\nPROJECT=widget\n'
                                  f'SUPERVISOR_CLONE={clone}\n')
                script = [f'ops={OPS}', leggi] + [
                    line.replace('<parametri>', str(params)).replace('sudo -u "$u" -H ', '')
                    for line in step]
                head = git('rev-parse', 'HEAD', cwd=clone)
                tracked = git('rev-parse', 'origin/main', cwd=clone)
                done = subprocess.run([BASH, '-c', '\n'.join(script)],
                                      capture_output=True, text=True, env=git_env,
                                      stdin=subprocess.DEVNULL, timeout=120)
                if case == 'other branch':
                    # The block stops: an error, no fetch, no merge, the clone as it was.
                    self.assertNotEqual(done.returncode, 0, done.stdout)
                    self.assertNotIn('sul ramo', done.stdout)
                    self.assertEqual(git('symbolic-ref', '--short', 'HEAD', cwd=clone), 'look')
                    self.assertEqual(git('rev-parse', 'HEAD', cwd=clone), head)
                    self.assertEqual(git('rev-parse', 'origin/main', cwd=clone), tracked)
                    self.assertEqual((clone / 'f').read_text(), 'before #643\n')
                    continue
                self.assertIn('sul ramo main\n', done.stdout)
                if case == 'behind':
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual((clone / 'f').read_text(), 'with #643\n')
                else:
                    self.assertNotEqual(done.returncode, 0)
                    self.assertEqual(git('rev-parse', 'HEAD', cwd=clone), head)
                    self.assertEqual((clone / 'f').read_text(), 'before #643\n')

    def test_the_steps_on_the_host_and_their_checks(self):
        section = ' '.join(self.section(self.S1).split())
        for phrase in ('sudo bash <checkout>/ops/host/setup-project.sh --params "$f" --dry-run',
                       'sudo bash <checkout>/ops/host/check-host.sh --params "$f" --no-apps',
                       'gpasswd -d "$u" "$gruppo"', 'setfacl -x "u:$u"',
                       'if cmp -s "$k" "$nuova/$(basename "$k")"; then rm -- "$k"',
                       'start-role.sh --params <parametri> supervisor',
                       'senza utenti nuovi né login nuovi', 'di un altro insieme di app'):
            self.assertIn(phrase, section)
        section = ' '.join(self.section(self.S2).split())
        for phrase in ('*Actions*, *Checks* e *Commit statuses* in *Read-only*', '*Review request*',
                       'scripts/supervisor-token.py --state-dir "$3" --perm actions=read '
                       '--perm checks=read',
                       'gh auth logout --hostname github.com', '**Rollback.**'):
            self.assertIn(phrase, section)


class CliConfigMigrationGuideTests(unittest.TestCase):
    TITLE = 'Worktree senza configurazione delle CLI (GHSA-3xpr-v9h8-27jh)'
    MAIN = '**Progetti che seguono `main`.**'
    HOST = 'devloop --project <progetto>'
    START = f'{HOST} maintenance start "{TITLE}"'
    CURRENT = 'readlink <STATE_DIR>/current'
    FETCH = f'{HOST} fetch'
    MERGE_COMMIT = '<commit del merge>'
    PREVIOUS_CHECK = f'git merge-base --is-ancestor {MERGE_COMMIT} <sha12 di prima>'
    FIX_CHECK = f'git merge-base --is-ancestor {MERGE_COMMIT} <sha>'
    CURRENT_FIX_CHECK = f'git merge-base --is-ancestor {MERGE_COMMIT} <sha12 in uso>'
    FIRST_PARENT = ("sudo -u <DEVLOOP_USER> -H sh -c 'cd \"<DEVLOOP_CLONE>\" && "
                    "git rev-list --first-parent origin/main | "
                    "grep -Fx \"$(git rev-parse <sha>)\"'")
    REPEAT_FIRST_PARENT = r'\bripetere il controllo `--first-parent`(?P<sha_clause>[^.!?]*)\.'
    FIRST_PARENT_CURRENT_SHA = (r'(?i)^ (?:sostituendo `<sha>` con `<sha12 in uso>`'
                                r'|usando `<sha12 in uso>` al posto di `<sha>`)$')
    MISSING_SHA_STOP = (r'(?i)(?:^|[.!?]\s+)(?=[^.!?]*\bSHA\b)'
                        r'(?=[^.!?]*(?<!non )\bferm\w*\b)'
                        r'[^.!?]*\b(?:non (?:stamp\w*|compar\w*|è stato stampato)|in assenza)\b')
    PIN_CHECK = 'git merge-base --is-ancestor <sha> <sha12 in uso>'
    PIN = f'{HOST} pin <sha>'
    CLEANUP = f'{HOST} cleanup'
    END = f'{HOST} maintenance end'
    AUTO_OFF = '`[pin] auto = false`'
    AUTO_ON = '`[pin] auto = true`'
    AUTO_PIN_SCOPE = f'Su ogni host in cui il progetto segue `main` con {AUTO_ON},'
    STATUS_HOLDS = (rf'(?i)`{re.escape(HOST)} status` mostra solo i trattenimenti registrati con '
                    rf'{re.escape(AUTO_ON)}(?=[.!?])')
    GENERAL_RULE = '](#ogni-cambio-con-un-passo-sullhost)'

    def setUp(self):
        self.section = RootStepsGuideTests().section(f'## {self.TITLE}')
        self.prose = ' '.join(self.section.replace('\\\n', '').split())

    def assert_in_order(self, text, *markers):
        positions = []
        for marker in markers:
            position = text.find(marker)
            self.assertGreaterEqual(position, 0, f'Migration guide must document {marker}')
            positions.append(position)
        for first, second, left, right in zip(markers, markers[1:], positions, positions[1:]):
            self.assertLess(left, right, f'Migration guide must put {first} before {second}')

    def test_operator_runs_as_root_and_explicitly_hands_over(self):
        opening = self.prose.split(self.START, 1)[0]
        opening = re.sub(r'\[([^]]+)\]\([^)]+\)', r'\1', opening)
        self.assertRegex(opening,
                         r"(?i)\b(?:operatore\b[^.!?]*\broot|root\b[^.!?]*\boperatore)\b",
                         'The operator must run the procedure as root')
        self.assertRegex(
            opening,
            r"(?i)\bagent dell['’]host\b[^.!?]*"
            r"(?=[^.!?]*\b(?:solo|soltanto|esclusivamente)\b)(?=[^.!?]*\besplicit\w*\b)"
            r"[^.!?]*\boperatore\b",
            'The host agent may act only on an explicit handover from the operator')
        self.assertRegex(opening,
                         r"(?i)(?=[^.!?]*\boperatore\b)(?=[^.!?]*\bconferm\w*\b)"
                         r"(?=[^.!?]*\bmanutenzione\b)(?=[^.!?]*\baperta\b)"
                         r"[^.!?]*\b(?:sezione|procedura)\b",
                         'The operator must confirm maintenance is open for this procedure')
        self.assertRegex(opening, r'(?i)\bSHA completo da fissare\b',
                         'The handover must include the full target SHA')
        self.assertRegex(opening,
                         rf"(?i)\bcomunica lo SHA completo del commit del merge dell['’]advisory"
                         rf" \(`{re.escape(self.MERGE_COMMIT)}`\)",
                         'The operator must hand over the full advisory merge SHA')
        self.assertRegex(opening, r'(?i)\bSHA\b[^.!?]*\bcopia (?:di prima|precedente)\b',
                         'The handover must include the SHA of the previous copy')
        confirmation = r'(?i)\bconferm\w*\b[^.!?]*'
        self.assertRegex(opening, rf'{confirmation}\boverlay\b[^.!?]*{re.escape(self.AUTO_OFF)}',
                         'The operator must confirm [pin] auto = false in the overlay')
        self.assertRegex(opening, rf'{confirmation}\bfra la copia di prima e lo SHA che resta '
                         r"in uso non (?:ci sono altre|c['’]è nessun['’]altra) PR "
                         r"con un passo sull['’]host\b",
                         'The operator must confirm there are no other PRs with host steps')
        self.assertRegex(opening,
                         r"(?i)\bagent\b[^.!?]*\b(?:solo|soltanto|esclusivamente)\s+"
                         r"su\s+(?:questa|tale|quella) consegna\b",
                         'The host agent must rely exclusively on the explicit handover')
        self.assertNotRegex(opening, r"(?i)(?<!non )\bpuò\b[^.!?]*\b(?:dedur|infer|ricav)\w*"
                            r"[^.!?]*\bdai (?:suoi )?file\b",
                            'The host agent must not infer the handover details from files')

    def test_main_maintenance_order(self):
        self.assert_in_order(self.prose, self.START, self.CURRENT, self.PIN, self.CLEANUP)
        after_start = self.prose.split(self.START, 1)[1].split(self.CURRENT, 1)[0]
        self.assertRegex(after_start,
                         r"(?i)\bse\b[^.!?]*\bnon esce con codice 0,?\s+fermarsi\b",
                         'Stop if maintenance start exits with a nonzero status')
        before_pin = self.prose.split(self.CURRENT, 1)[1].split(self.PIN, 1)[0]
        self.assertRegex(before_pin,
                         r'(?i) - (?:poi )?(?:eseguire|fare|completare) il (?:passo|passaggio) 1\b',
                         'Run step 1 after recording the previous copy and before pinning')
        after_pin = self.prose.split(self.PIN, 1)[1].split(self.END, 1)[0]
        cleanup = re.escape(self.CLEANUP)
        always = r'\b(?:sempre|in ogni caso|comunque)\b'
        self.assertRegex(after_pin, rf'{always}[^.!?]*{cleanup}|{cleanup}[^.!?]*{always}',
                         'Run cleanup even when the pin is skipped')

    def test_auto_pin_requires_step_one_before_the_merge_on_every_host(self):
        main = self.prose.split(self.MAIN, 1)[1]
        introduction = main.split(' - ', 1)[0]
        self.assertRegex(
            introduction, rf'(?i){re.escape(self.AUTO_PIN_SCOPE)} '
            r"prima del merge,? l['’]operatore[^.!?]*(?<!non )\bapre la manutenzione\b"
            rf"[^.!?]*(?<!non )\bimposta (?:nell['’]overlay )?{re.escape(self.AUTO_OFF)}"
            r'[^.!?]*(?<!non )\bcompleta il passo 1\b.*?'
            r"La PR dell['’]advisory va mergiata solo dopo aver completato questi passaggi "
            r'su tutti gli host interessati[.!?]',
        )
        self.assertNotRegex(introduction, r'(?i)\bse (?:è )?possibile\b')
        self.assertRegex(introduction,
                         r"(?i)(?:^|[.!?] )chiudere la manutenzione solo alla fine "
                         r"della procedura, anche se arriva l['’]avviso di scadenza\.",
                         'Keep maintenance open until the procedure ends, even at timeout')
        self.assertRegex(introduction,
                         r'(?i)\bPer i progetti senza pin automatico,? il passo 1 '
                         r'va completato prima del pin manuale[.!?]')
        self.assertRegex(introduction,
                         r'(?i)\bSe il merge è già avvenuto e un host con pin automatico '
                         r'non è stato preparato,? seguire subito la procedura qui sotto,? '
                         r'aprendo per prima cosa la manutenzione[.!?]')

    def test_fetch_precedes_ancestry_checks(self):
        previous = self.prose.split(self.CURRENT, 1)[-1].split(' - ', 1)[0]
        fallback = ('sudo -u <DEVLOOP_USER> -H git -C <DEVLOOP_CLONE> '
                    'fetch --quiet --prune --no-tags origin')
        self.assert_in_order(previous, self.FETCH, fallback, self.PREVIOUS_CHECK)
        self.assertRegex(previous, rf"(?i)\b(?:se si inizia )?dopo il merge\b[^.!?]*"
                         rf"{re.escape(self.FETCH)}",
                         'Fetch before checking the previous copy when starting after the merge')
        pin_step = self.prose.split(self.PIN, 1)[0].rsplit(' - ', 1)[-1]
        self.assert_in_order(pin_step, self.FETCH, self.FIX_CHECK, self.PIN_CHECK)
        self.assertRegex(pin_step, rf'(?i)(?=[^.!?]*\bdopo il merge\b)[^.!?]*'
                         rf'{re.escape(self.FETCH)}'
                         r'[^.!?]*\bripiego\b[^.!?]*\bsopra\b',
                         'Fetch after the merge using the same fallback')
        self.assertRegex(
            previous, r'(?i)\bcontrolli di ascendenza della copia di prima e della copia in uso, '
            r'(?:con un codice diverso da 0 e 1,? aggiornare il clone con il fetch'
            r'|se il codice non è né 0 né 1, fare fetch) e ripetere il controllo\.',
            'Fetch and retry on codes other than 0 or 1 for the previous and current copies')
        self.assertRegex(previous, r"(?i)\berrore persiste\b[^.!?]*\bfermarsi\b"
                         r"[^.!?]*\bchiedere all['’]operatore\b",
                         'Stop and ask the operator if the ancestry check still errors')

    def test_previous_copy_predates_the_advisory_merge(self):
        previous = self.prose.split(self.CURRENT, 1)[-1].split(' - ', 1)[0]
        self.assertRegex(previous, r"(?i)\bprima del merge\b[^.!?]*\bcopia di prima\b"
                         r"[^.!?]*`current`",
                         'Before the merge, record current as the previous copy')
        self.assertRegex(
            previous, r"(?i)`<STATE_DIR>/pin-times\.json`[^.!?]*\bnon\s+contien\w*\b"
            r"[^.!?]*\bcommit del merge dell['’]advisory\b",
            'Choose a copy from pin-times.json that does not contain the advisory merge')
        self.assertRegex(previous, r"`<DEVLOOP_CLONE>`[^.!?]*come `DEVLOOP_USER`[^.!?]*"
                         rf"`{re.escape(self.PREVIOUS_CHECK)}`"
                         r"[^.!?]*\bcodice 1\b",
                         'Verify the previous copy as DEVLOOP_USER from the clone with exit 1')

    def test_main_pin_uses_the_operators_full_sha(self):
        self.assertIn(self.PIN, RootStepsGuideTests.commands(self.section),
                      'Pin the full SHA with the host command')
        pin_step = self.prose.split(self.CURRENT, 1)[-1].split(self.CLEANUP, 1)[0]
        self.assertRegex(pin_step,
                         r"(?i)\b(?=[^.!?]*\bSHA completo\b)(?=[^.!?]*\boperatore\b)"
                         r"[^.!?]*\b(?:scegli\w*|scelt\w*|conferm\w*|indic\w*)\b",
                         'The operator must choose or confirm the full SHA to pin')
        before_current_check = pin_step.split(self.PIN_CHECK, 1)[0]
        self.assertRegex(before_current_check,
                         r"(?i)(?<!non )\bdeve (?:essere il commit del merge dell['’]advisory "
                         r"o un suo discendente|contenere il commit del merge dell['’]advisory)\.",
                         'Require the advisory merge commit or a descendant as the chosen SHA')
        self.assertRegex(before_current_check,
                         rf'`<DEVLOOP_CLONE>`[^.!?]*come `DEVLOOP_USER`[^.!?]*'
                         rf'`{re.escape(self.FIX_CHECK)}`',
                         'Check that the chosen SHA contains the advisory merge from the clone')
        first_parent = f'```bash {self.FIRST_PARENT} ```'
        self.assert_in_order(pin_step, self.FIX_CHECK, first_parent, self.PIN_CHECK, self.PIN)
        after_fix = before_current_check.split(f'`{self.FIX_CHECK}`', 1)[1]
        fix_outcome, parent_outcome = after_fix.split(first_parent, 1)
        self.assertRegex(fix_outcome, r'(?i)\bprosegu\w*\b[^.!?]*\bsolo se\b'
                         r'(?:(?!\bnon\b)[^.!?])*\bcodice 0\b'
                         r'|\b(?:non\b[^.!?]*\bcodice 0|codice diverso da 0)\b'
                         r'[^.!?]*(?<!non )\bferm\w*\b',
                         'Continue only on exit code 0 from the chosen SHA ancestry check')
        self.assertRegex(parent_outcome, self.MISSING_SHA_STOP,
                         'Stop if the chosen SHA is absent from the first-parent history')

    def test_pinning_origin_main_is_explicitly_prohibited(self):
        moving_pin = r'\bpin\s+origin/main\b'
        shell_commands = RootStepsGuideTests.commands(self.section, inline=False)
        self.assertNotRegex('\n'.join(shell_commands), moving_pin,
                            'Shell commands must never pin the moving origin/main ref')
        prose = ' '.join(re.sub(r'```.*?```', '', self.section, flags=re.S).split())
        inline_code = re.compile(r'`([^`]+)`')
        self.assertNotRegex(inline_code.sub(' ', prose), moving_pin,
                            'Mentions of pin origin/main must be in backticks and prohibited')
        mentions = [inline for inline in inline_code.finditer(prose)
                    if re.search(moving_pin, inline[1])]
        self.assertTrue(mentions, 'Explicitly prohibit pin origin/main in the migration guide')
        for mention in mentions:
            clause = re.split(r'[.!?,;:]|\s-\s', prose[:mention.start()])[-1].strip()
            self.assertRegex(clause,
                             r'(?i)^(?:mai(?: (?:usare|eseguire|fare))?'
                             r'|(?:non|è vietato) (?:usare|eseguire|fare)(?: mai)?)$',
                             f'The prohibition must directly govern `{mention[1]}`')

    def test_ancestry_status_determines_whether_to_pin(self):
        pin_step = self.prose.split(self.CURRENT, 1)[1].split(self.CLEANUP, 1)[0]
        self.assertRegex(pin_step, r'(?i)(?:\bdallo stesso clone e con lo stesso utente\b'
                         r'|\bda `<DEVLOOP_CLONE>` come `DEVLOOP_USER`)[^.!?]*'
                         rf'`{re.escape(self.PIN_CHECK)}`',
                         'Check the current SHA as DEVLOOP_USER from the clone before pinning')
        decision = pin_step.split(self.PIN_CHECK, 1)[1]
        outcome = (r'(?i)\b(?:con codice|se (?:il (?:controllo|comando) )?'
                   r'(?:restituisce|esce con(?: codice)?)) ')
        self.assertRegex(decision, rf'{outcome}0\b[,:]?\s+'
                         r'(?:il pin (?:si salta|va saltato)|si salta il pin|saltare il pin)\b',
                         'Exit code 0 must skip the pin')
        skip_pin = decision.split(f'{self.HOST} status', 1)[0]
        current_check = re.search(r'(?i)\bprima di proseguire senza pin[^.!?]*'
                                  rf'{self.REPEAT_FIRST_PARENT}', skip_pin)
        self.assertIsNotNone(current_check,
                             'Check the current SHA on first-parent history before skipping pin')
        self.assertRegex(current_check['sha_clause'], self.FIRST_PARENT_CURRENT_SHA,
                         'Use the current SHA for the first-parent check before skipping pin')
        self.assertRegex(skip_pin[current_check.end():], self.MISSING_SHA_STOP,
                         'Stop if the current SHA is absent from the first-parent history')
        self.assertRegex(decision, rf'{outcome}1\b[,:]?\s+(?:eseguire|si esegue) '
                         rf'`{re.escape(self.PIN)}`',
                         'Exit code 1 must pin the chosen SHA with the host command')

    def test_stop_for_other_prs_with_host_steps_before_pinning(self):
        before_pin = self.prose.split(self.PIN_CHECK, 1)[-1].split(self.PIN, 1)[0]
        self.assertRegex(
            before_pin, r"(?i)\bl['’]operatore\b[^.!?]*\b(?:controlla|verifica)\b"
            r"[^.!?]*\bnelle PR\b[^.!?]*\b(?:fra|tra) (?:la copia di prima \()?"
            r"`<sha12 di prima>`\)? e lo SHA che resta in uso"
            r"[^.!?]*`<sha>`[^.!?]*`<sha12 in uso>`[^.!?]*"
            r"\bse (?:si salta il pin|il pin si salta)\b[^.!?]*\baltra PR\b"
            r"[^.!?]*\bpasso sull['’]host\b",
            'The operator must check PRs from the previous copy to the SHA that will stay in use')
        self.assertRegex(before_pin, self.STATUS_HOLDS,
                         'Status only shows holds recorded with auto-pin enabled')
        stop = re.search(r"(?i)(?:^|[.!?] )se (?:c['’]è un['’]altra|ci sono altre) PR "
                         r"con (?:un passo|passi) sull['’]host nell['’]intervallo,\s*"
                         r"(?:fermarsi e lasciare|ci si ferma e si lascia) aperta la manutenzione"
                         r"[.!?]", before_pin)
        self.assertIsNotNone(stop,
                             'Always stop and leave maintenance open for another PR with a host '
                             'step in the interval, regardless of status')
        combined = before_pin[stop.end():].split(' In alternativa,', 1)[0]
        self.assertRegex(combined,
                         r"(?i)^ l['’]operatore può pianificare (?:un['’]unica|una) "
                         r'manutenzione combinata e proseguire in quella già aperta, aggiungendo '
                         rf'[^.!?]*\baltre sezioni\b[^.!?]*{re.escape(self.GENERAL_RULE)}[^.!?]*'
                         r'\bprima e dopo il pin\b[^.!?]*\brollback\b',
                         'Add the other sections to the open maintenance under the general rule')
        no_second_start = (r'(?i)(?:^\s*|[.!?,;:] | e )'
                           r'(?:un secondo `maintenance start` viene rifiutato'
                           r'|non ripetere `maintenance start`)(?=[.!?;]|$)')
        remaining, prohibitions = re.subn(no_second_start, '', combined)
        self.assertGreater(prohibitions, 0, 'Explicitly rule out a second maintenance start')
        self.assertNotRegex(remaining, r'(?i)\bmaintenance\s+start\b',
                            'Do not start maintenance again in the combined branch')
        self.assertRegex(
            combined, r"(?i)\bse la copia in uso è senza la correzione, la manutenzione resta "
            r"aperta e l['’]operatore completa questa sezione \(pin e passo 2\) nella "
            r"manutenzione combinata\.",
            'On an unfixed copy, keep maintenance open and complete the pin and step 2 together '
            'with the other host steps')
        self.assertEqual(before_pin.count('maintenance end'), 1,
                         'Document exactly one conditional maintenance end after the other-PR stop')
        alternative_checks = re.search(
            rf'(?i)`<DEVLOOP_CLONE>` come `DEVLOOP_USER`[^.!?]*'
            rf'`{re.escape(self.CURRENT_FIX_CHECK)}` e {self.REPEAT_FIRST_PARENT}', before_pin)
        self.assertIsNotNone(alternative_checks,
                             'Run both alternative close checks from the clone as DEVLOOP_USER')
        self.assertRegex(alternative_checks['sha_clause'], self.FIRST_PARENT_CURRENT_SHA,
                         'Use the current SHA for the alternative close first-parent check')
        alternative = before_pin[alternative_checks.end():]
        before_close, _, close_conditions = alternative.partition(f'`{self.END}`')
        self.assertRegex(before_close,
                         r'(?i)^\s*se il primo controllo esce con codice 0 e il secondo stampa '
                         r'lo SHA, eseguire il passo 2(?: di questa sezione)?'
                         r'(?:[;.] poi chiudere| prima di chiudere) con\s*$',
                         'Run step 2 only after both checks pass and before the alternative close')
        affirmative_clause = r'(?:(?!\bnon\b)[^.!?,;:])*'
        self.assertRegex(close_conditions,
                         rf"(?i)^ solo se l['’]operatore conferma che tutti i passi sull['’]host\b"
                         rf"{affirmative_clause}\bsono (?:stati )?completati(?=[.!?])",
                         'Close only if the operator confirms all required host steps are complete')
        self.assertRegex(close_conditions,
                         r'(?i)\baltrimenti,?\s+lasciare aperta la manutenzione\b',
                         'Keep maintenance open if the alternative close conditions fail')
        self.assertRegex(before_pin, r'(?i)\briavvia il servizio sulla copia in uso\b[^.!?]*'
                         rf'{re.escape(self.AUTO_OFF)}[^.!?]*\bargomenti già tolti\b',
                         'The alternative close restarts with auto-pin off and arguments removed')
        self.assertRegex(before_pin, r"(?i)\bsenza altri passi sull['’]host\b"
                         r"[^.!?]*\bproseguire\b",
                         'Continue only when there are no other host steps in the interval')

    def test_other_prs_host_steps_are_not_run_in_this_procedure(self):
        other_prs = (r"\b(?:di (?:quelle|queste|altre)|(?:delle|dalle)(?: altre)?"
                     r"|dell['’]altra) PR\b")
        action = r'(?<!non )\b(?:esegu\w*|complet\w*|fare|svolg\w*)\b'
        self.assertNotRegex(self.prose,
                            rf'(?i){action}[^.!?]*\bpass[oi]\b[^.!?]*{other_prs}'
                            rf'|\bpass[oi]\b[^.!?]*{other_prs}[^.!?]*{action}',
                            'Do not instruct readers to run other PRs’ host steps here')

    def test_auto_pin_is_disabled_at_start_and_stays_off_at_close(self):
        after_start = self.prose.split(self.START, 1)[-1].split(self.CURRENT, 1)[0]
        auto_off = re.escape(self.AUTO_OFF)
        self.assertRegex(after_start,
                         r'(?i)\b(?:manutenzione aperta e servizio fermo'
                         r'|servizio fermo e manutenzione aperta)\b'
                         rf'[^.!?]*(?<!non )\b(?:imposta|scrive)\b[^.!?]*{auto_off}'
                         r'[^.!?]*\boverlay\b',
                         'Set [pin] auto = false in the overlay at the start with service stopped')
        self.assertRegex(after_start, r'(?i)\bmodifica\b[^.!?]*\bdal riavvio del servizio\b',
                         'The change to [pin] takes effect when the service restarts')
        before_cleanup, _, after_cleanup = self.prose.partition(self.CLEANUP)
        before_end, end, after_end = after_cleanup.partition(self.END)
        self.assertTrue(end, 'The main procedure must close maintenance after cleanup')
        self.assertRegex(before_end,
                         rf'(?i)(?<!non )\b(?:lasciare|tenere|mantenere)\s+{auto_off}',
                         'Leave [pin] auto = false when closing maintenance')
        later_maintenance = (r"(?i)\briattiv\w* il pin automatico\b[^.!?]*"
                             r"\b(?:più avanti|in seguito|successivamente)\b[^.!?]*"
                             r"\bmanutenzione (?:a parte|separata)\b[^.!?]*"
                             r"\bdopo aver verificato\b[^.!?]*"
                             r"\bpassi sull['’]host dei merge fino alla testa di `main`"
                             rf"[^.!?]*{re.escape(self.GENERAL_RULE)}")
        after_end, reenable_count = re.subn(later_maintenance, '', after_end, count=1)
        self.assertEqual(reenable_count, 1,
                         'Defer re-enabling to separate maintenance after checking host steps '
                         'through main’s head under the general rule')
        before_cleanup = before_cleanup.replace(self.AUTO_PIN_SCOPE, '', 1)
        before_cleanup = re.sub(self.STATUS_HOLDS, '', before_cleanup, count=1)
        self.assertNotRegex(f'{before_cleanup} {before_end} {after_end}',
                            r'(?i)\[pin\]\s+auto\s*=\s*true\b'
                            r'|\briattiv\w* il pin automatico\b',
                            'Only the pre-merge rule, status description and separate '
                            'maintenance may mention [pin] auto = true')

    def test_failed_step_leaves_maintenance_open(self):
        self.assertRegex(
            self.prose, r"(?i)(?:\b(?:passo|passaggio)\b[^.!?]*\bfall\w*\b|in caso di errore)"
            r"[^.!?]*\bprima della chiusura\b[^.!?]*"
            r"(?:lascia\w* aperta la manutenzione|manutenzione (?:resta|rimane) aperta)",
            'A step that fails before closing must leave maintenance open for the operator')
        before_step = self.prose.split('1. **Prima del pin**', 1)[0]
        reopen = re.search(
            r'(?i)\bse `maintenance end` fallisce con il messaggio '
            r'«la manutenzione è tolta, il servizio no», '
            r'prima di (?:intervenire|ogni intervento),? (?:riaprire|aprire di nuovo) '
            r'la manutenzione (?:eseguendo|con) `maintenance start` '
            r"con lo stesso titolo dell['’]apertura(?: \([^.!?]*\))?\.", before_step)
        self.assertIsNotNone(reopen, 'Reopen with the original title before intervening')
        after_reopen = before_step[reopen.end():]
        self.assertRegex(after_reopen,
                         r'(?i)^ proseguire (?:solo|soltanto) se `maintenance start` esce con '
                         r'codice 0(?=[.!?:])',
                         'Continue after reopening only if maintenance start exits with code 0')
        self.assertRegex(after_reopen,
                         r"(?i)(?:^|[.!?])\s+(?:riferire|segnalare|riportare) "
                         r"all['’]operatore ogni altro esito\b",
                         'Report every other maintenance start outcome to the operator')

    def test_main_rollback_restores_arguments_before_closing_maintenance(self):
        rollback = self.prose.split('**Rollback.**', 1)[-1]
        pin = f'{self.HOST} pin <sha12 di prima>'
        before_pin, found_pin, after_pin = rollback.partition(pin)
        self.assertTrue(found_pin, 'Rollback on main must pin <sha12 di prima>')
        before_end, found_end, _ = after_pin.partition(self.END)
        self.assertTrue(found_end, 'Rollback on main must close maintenance after the rollback pin')
        restore = (r"(?=[^.!?]*\boverlay\b)(?=[^.!?]*\bargomenti\b)"
                   r"[^.!?]*\b(?:rimet\w*|ripristin\w*|reinser\w*)\b")
        self.assertNotRegex(before_pin, rf'(?i){restore}',
                            'Do not restore arguments before pinning the previous copy')
        self.assertRegex(before_end,
                         rf'(?i)\bdopo (?:il pin|aver fissato la copia di prima)\b{restore}',
                         'Restore arguments in the overlay after the rollback pin and before end')
        auto_off = re.escape(self.AUTO_OFF)
        self.assertRegex(before_end,
                         rf"(?i)(?<!non )\b(?:(?:lasciare|tenere|mantenere)\s+{auto_off} "
                         r"nell['’]overlay \(impostarlo,? se nel frattempo è stato riattivato\)"
                         rf"|verificare che nell['’]overlay ci sia {auto_off}, "
                         r"impostarlo se manca)\.",
                         'Keep auto-pin off at rollback, and turn it off again if re-enabled')

    def test_tag_upgrade_and_rollback_follow_666(self):
        tag = self.prose.split(self.MAIN, 1)[0]
        tag = tag.split('**Progetti con `SOURCE_REF`.**', 1)[-1]
        upgrade, _, rollback = tag.partition('[rollback del tag]')
        self.assertRegex(upgrade, r'(?i)(?<!non )\brichiede un tag di partenza con #705\b')
        tag_check = ("git -C <checkout> show '<tag di prima>:ops/host/migrate.md' | "
                     "grep -xF \"## La manutenzione dell'host (#705)\"")
        self.assertRegex(
            upgrade, r'(?i)\bprima del passo 1 della \[procedura del tag[^\]]*\]'
            r'\(#un-progetto-con-la-sorgente-a-un-tag-nuovo-666\)[^.!?]*'
            rf'`{re.escape(tag_check)}`',
            'Check #705 on the starting tag from the operator checkout before tag step 1')
        self.assertRegex(upgrade, r'(?i)\bse non stampa nulla, fermarsi e passare prima '
                         r'a un tag con #705\b.*?\bcon la procedura del tag\b',
                         'Upgrade to a tag with #705 before following this section')
        start = f'{self.HOST} maintenance start'
        self.assert_in_order(upgrade, tag_check, start)
        before_start = upgrade.split(start, 1)[0]
        self.assertRegex(before_start,
                         r'(?i)(?:^|[.!?] )(?![^.!?]*\b(?:dopo|non ricavare)\b)'
                         r'(?=[^.!?]*\bricavare i titoli\b)'
                         r'(?=[^.!?]*\bprima del passo 1\b)'
                         r'(?=[^.!?]*\bprocedura del tag\b)'
                         r'[^.!?]*\bcomando che la procedura dà prima del suo passo 1\b',
                         'Get the section titles from the command before tag step 1 (#730)')
        self.assertRegex(before_start,
                         r'(?i)(?:^|[.!?] )(?=[^.!?]*\btitoli\b)'
                         r'(?=[^.!?]*\bsenza (?:il prefisso )?`## `)'
                         r'(?=[^.!?]*\buna sola riga\b)'
                         r'[^.!?]*\bun (?:unico|solo) argomento[ ,]+(?:di )?'
                         r'(?:al massimo|al più|non più di) 300 caratteri\b',
                         'Pass the titles without heading markers on one line in one argument '
                         'of at most 300 characters')
        # #730: step 1 of the tag procedure opens the maintenance itself, so this section
        # delegates the opening to it and does not open it a second time before step 1.
        self.assertRegex(upgrade, r'(?i)\bla manutenzione si apre una sola volta: la apre come '
                         r'root il passo 1 della procedura del tag, con '
                         rf'`{re.escape(start)} "<sezioni>"`',
                         'Open maintenance once, at step 1 of the tag procedure')
        self.assertRegex(upgrade, r'(?i)\bnon aprirla anche prima del passo 1\b',
                         'Do not open maintenance a second time before tag step 1')
        self.assertNotRegex(upgrade, r'(?i)(?<!non )\baprire la manutenzione con `'
                            rf'{re.escape(start)}[^`]*`[^.!?]*\bprima del passo 1\b',
                            'Do not prescribe opening maintenance before tag step 1')
        self.assertEqual(upgrade.count(start), 1)
        self.assertNotIn('rm <COORDINATION_DIR>/rest/maintenance', self.prose)
        self.assertNotRegex(self.prose, r'(?i)(?=[^.!?]*\bsupervisore\b)'
                            r'[^.!?]*\b(?:concord\w*|accord\w*)\b')
        after_start = upgrade.split(start, 1)[1]
        self.assertRegex(after_start,
                         r'(?:^|[.!?]\s+)(?:Eseguire il passo 1|Il passo 1 qui sotto si esegue)\b'
                         r"[^.!?]*\bdopo l['’](?:ultimo|ultima esecuzione di) "
                         r'(?:`setup-project\.sh` o `setup-devloop\.sh`|'
                         r'`setup-devloop\.sh` o `setup-project\.sh`) '
                         r'del passo 3 della procedura del tag\b'
                         r'(?![^.!?]*\bdopo il pin del passo 5\b)'
                         r'(?=[^.!?]*\ba servizio fermo\b)'
                         r'(?=[^.!?]*\bprima del pin del passo 5\b)'
                         r'[^.!?]*\brileggendo `<DEVLOOP_PATH>` a quel punto\b',
                         'Run advisory step 1 and re-read DEVLOOP_PATH after the last setup '
                         'in tag step 3, with the service stopped and before the pin in step 5')
        self.assertRegex(after_start, r'(?:^|[.!?]\s+)Eseguire il passo 2\b[^.!?]*'
                         r'\b(?:(?:fra|tra) i passi 5 e 6|'
                         r'dopo il passo 5,? (?:e )?prima del passo 6)\b',
                         'Run advisory step 2 after tag step 5 and before tag step 6')
        overlay_change = (r"(?:(?:la modifica|le modifiche|aver completato le modifiche) "
                          r"(?:all|dell)['’]overlay|"
                          r"l['’]aggiornamento dell['’]overlay|"
                          r"aver (?:modificato|aggiornato) l['’]overlay)")
        step_and_overlay = rf'\bal passo 6\b,? dopo {overlay_change}\b,?'
        close = r'(?<!non )\bchiudere\b'
        close_upgrade = (rf'(?i)({step_and_overlay} {close}|{close} {step_and_overlay})'
                         rf' con `{re.escape(self.END)}`')
        self.assertRegex(upgrade, close_upgrade,
                         'Close maintenance after the overlay changes in tag step 6')
        self.assertRegex(rollback,
                         r'(?i)(?<!non )\briaprire la manutenzione prima di iniziare\b'
                         r',? (?:solo )?se è già stata chiusa\b',
                         'Reopen maintenance before starting the rollback if it was closed')
        close_rollback = (r'(?i)\bal passo 6 del rollback, dopo il ripristino degli argomenti, '
                          r'chiudere con `maintenance end`')
        self.assertRegex(rollback, close_rollback,
                         'Close maintenance after restoring the overlay arguments in rollback')
        no_restart = r'\bnon eseguire (?:né )?`maintenance end` né `systemctl start`'
        prohibition = (rf'(?i)\bprima del passo 6,? {no_restart}'
                       rf'|{no_restart},? prima del passo 6\b')
        self.assertRegex(tag, prohibition, 'Do not restart before tag step 6')
        allowed_start = r'(?i)\bal posto di `systemctl start(?: <SERVICE_NAME>)?`'
        other_commands = re.sub(close_upgrade, r'\1', upgrade, count=1) + re.sub(
            close_rollback, '', rollback, count=1)
        other_commands = re.sub(prohibition, '', other_commands, count=1)
        other_commands = re.sub(allowed_start, '', other_commands)
        restart = r'\b(?:maintenance\s+end|systemctl\s+(?:-\S+\s+)*(?:re)?start)\b'
        self.assertNotRegex(other_commands, restart,
                            'Restart the service only by closing maintenance at tag step 6')
        self.assertNotRegex(self.prose, r'(?i)\bresume\b|#685\b')
        tag_pin = f'{self.HOST} pin <tag di prima>'
        self.assertRegex(
            re.split(close_rollback, rollback, maxsplit=1)[0],
            r"(?i)(?<!non )\b(?:rimet\w*|ripristin\w*|reinser\w*)\b"
            r"[^.!?]*\bargomenti\b[^.!?]*"
            rf"\bdopo `{re.escape(tag_pin)}`[^.!?]*\bprima (?:dell['’]avvio|di (?:ri)?avviare)\b",
            'Restore arguments after pinning the previous tag and before starting the service')

    def test_default_project_parameters(self):
        self.assertIn('Se `PROJECT` è vuoto, il file è `params-_default.env` e il comando '
                      'prende `--project _default`.', self.prose)

    def test_check_git_version_with_service_path_from_clone(self):
        step = self.prose.split('1. **Prima del pin**', 1)[-1].split('2. **Dopo il pin', 1)[0]
        instructions = step.split('```bash', 1)[0]
        self.assertRegex(instructions, r'(?i)\bgit 2\.38\b',
                         'Step 1 must require git 2.38 or later')
        self.assertRegex(instructions, r'(?i)\bogni componente di `DEVLOOP_PATH` deve essere '
                         r'una directory assoluta\b',
                         'Require an absolute directory for every DEVLOOP_PATH component')
        self.assertIn('Un componente vuoto (`::`, `:` iniziale o finale) vale come la '
                      'directory corrente', instructions)
        setup = 'sudo bash ops/host/setup-project.sh --params <parametri>'
        source_check = 'Per i progetti con `SOURCE_REF`'
        before_source, _, source = instructions.partition(source_check)
        self.assertIn("Se l'agent dell'host trova un componente relativo o vuoto, si ferma e lo "
                      "segnala all'operatore.", before_source)
        main_stop = re.search(
            r'(?i)(?:^|[.!?] )(?=[^.!?]*\bprogetti che seguono `main`)'
            r'(?=[^.!?]*\bse un componente è relativo o vuoto\b)'
            r'[^.!?]*(?<!non )\bfermarsi\b[^.!?]*\.', before_source)
        self.assertIsNotNone(main_stop, 'Stop on main if a PATH component is relative or empty')
        warning = ('`setup-project.sh` a una revisione sola. Gli script che esegue non '
                   'girano sempre insieme, e il rilancio può riportare indietro o avanti i '
                   "sudoers, le copie di root di `ops/` e il comando condiviso dell'host.")
        main_warning = re.search(r'(?:^|(?<=[.!?] ))(?:Non rilanciare|Evitare di rilanciare) '
                                 rf'{re.escape(warning)}', before_source)
        self.assertIsNotNone(main_warning, 'Warn projects following main against rerunning setup')
        self.assert_in_order(
            before_source, main_stop[0],
            'La correzione di `DEVLOOP_PATH` è fuori da questa sezione.',
            "L'operatore lo corregge con la procedura che lo installa, poi riprende dal passo 1.",
            main_warning[0])
        self.assertNotRegex(before_source.replace(main_warning[0], '', 1),
                            r'(?i)\bsetup-[\w-]+\.sh\b|\bsetup\b',
                            'The warning is the only mention of setup for projects following main')
        self.assertTrue(source.startswith(
            ", se un componente è relativo o vuoto, l'operatore corregge `DEVLOOP_PATH` in "
            '`<parametri>` e usa `<checkout del tag>` come nella procedura del tag.'))
        tag_checkout = ('Proseguire solo se `git -C <checkout del tag> describe --tags '
                        '--exact-match HEAD` stampa `<tag nuovo>` e `git -C <checkout del tag> '
                        'status --porcelain` riesce e non stampa nulla.')
        tag_setup = (f"Dalla radice del checkout verificato, l'operatore riesegue `{setup}` "
                     '(con `--coordinator` se il progetto ha il coordinatore, come al passo 3 '
                     'della procedura del tag), prima con `--dry-run`')
        absolute_params = re.search(
            r'(?i)(?:^|[.!?] )(?:per `<parametri>` usare un percorso assoluto|'
            r'usare un percorso assoluto per `<parametri>`)\.', source)
        self.assertIsNotNone(absolute_params, 'Require an absolute path for <parametri>')
        tag_check = re.search(r'(?i)(?:^|(?<=[.!?] ))(?:Ripetere|Eseguire di nuovo) il passo 4 '
                              r'della procedura del tag \(`check-host\.sh`\)\.', source)
        self.assertIsNotNone(tag_check, 'Repeat tag step 4 unconditionally after rerunning setup')
        reread = re.search(r"(?i)\bl['’]operatore rilegge `<DEVLOOP_PATH>` dal file rigenerato "
                           r'e (?:poi )?ripete (?:il controllo|la verifica)\b', source)
        self.assertIsNotNone(reread, 'Reread the regenerated PATH and repeat the check')
        self.assertEqual(source[tag_check.end():reread.start()].strip(), '',
                         'Reread the regenerated PATH immediately after repeating tag step 4')
        self.assertEqual(source[reread.end():].strip(), '.', 'End after repeating the PATH check')
        self.assertEqual(source.count('--dry-run'), 1,
                         'Mention --dry-run only in the tag setup instruction')
        commands = RootStepsGuideTests.commands(self.section, inline=False)
        git_version = 'sudo -u <DEVLOOP_USER> -H env PATH=<DEVLOOP_PATH> git --version'
        self.assert_in_order(step, main_stop[0], source_check, tag_checkout, tag_setup,
                             absolute_params[0], tag_check[0], reread[0], git_version)
        self.assertEqual(step.count(setup), 1)
        self.assertIn(git_version, commands, 'Check git as DEVLOOP_USER with the service PATH')
        self.assert_in_order('\n'.join(commands), 'cd <DEVLOOP_CLONE>', git_version)
        after_version = step.partition(f'{git_version} ```')[2]
        self.assertRegex(after_version, r'(?i)^\s*se la versione è precedente, '
                         r'aggiornare git prima del pin[.!?]',
                         'Require a Git update before pinning if the version is older')

    def test_overlay_search_shows_flags_and_operator_handles_overlay(self):
        commands = RootStepsGuideTests.commands(self.section, inline=False)
        flag_pattern = ("'--(setting-sources|mcp-config|plugin-dir|plugin-url|add-dir)"
                        "([^[:alnum:]_-]|$)'")
        flags_only = "grep -oE '^[0-9]+:--[[:alnum:]_-]+'"
        self.assertIn(f'grep -noE -- {flag_pattern} <STATE_DIR>/config.local.toml | {flags_only}',
                      commands, 'Print only the overlay line numbers and the five flag names')
        step = self.prose.split('1. **Prima del pin**', 1)[-1].split('2. **Dopo il pin', 1)[0]
        self.assertRegex(step,
                         r"(?i)\bagent dell['’]host\b[^.!?]*(?<!non )\bsi limita\b"
                         r'[^.!?]*\bpipeline\b[^.!?]*(?<!non )(?<!non ne )'
                         r'\b(?:riporta|riferisce)\b[^.!?]*\boutput\b',
                         'The host agent must run only the pipeline and report its output')
        self.assertNotRegex(step,
                            r"(?i)\bagent dell['’]host\b[^.!?]*(?<!non )\blegge l['’]overlay\b")
        self.assertRegex(step,
                         r"(?i)\bnessun output\b[^.!?]*\bcodice di uscita 1\b[^.!?]*"
                         r"(?<!non )\bè normale\b[^.!?]*\b(?:solo|soltanto)\b[^.!?]*"
                         r"\bassenza di corrispondenze letterali\b",
                         'Empty output with exit 1 only indicates a lack of literal matches')
        self.assertNotRegex(step, r"(?i)(?<!non )\bdimostra l['’]assenza\b")
        self.assertRegex(step, r'(?i)\bi flag scritti con escape TOML sfuggono alla ricerca\b',
                         'Mention that the literal search misses flags written with TOML escapes')
        error = re.search(r'(?i)(?:^|[.!?]\s+)(?=[^.!?]*\berror\w*\b)'
                          r'(?=[^.!?]*`grep`)(?=[^.!?]*\bstderr\b)[^.!?]*'
                          r'(?<!non )\b(?:fa(?:nno)? fallire il passo|il passo fallisce)\b', step)
        self.assertIsNotNone(error, 'A grep error on stderr must fail the step')
        after_error = step[error.end():]
        report = re.search(r"(?i)(?<!non )\b(?:rifer\w*|segnal\w*|riport\w*)\b"
                           r"[^.!?]*\ball['’]operatore\b", after_error)
        self.assertIsNotNone(report, 'Report the failed grep step to the operator')
        self.assertRegex(after_error[report.end():],
                         r"(?i)\bl['’]operatore\b[^.!?]*(?<!non )"
                         r"\b(?:esamina|ispeziona|controlla)\b[^.!?]*\b(?:comunque|sempre)\b"
                         r"[^.!?]*\boverlay\b[^.!?]*\b(?:modifica|aggiorna|toglie|rimuove)\b",
                         'The operator must inspect and change the overlay even with no matches')

    def test_cleanup_evidence_is_examined_by_the_operator(self):
        normalized = '\n\n'.join(' '.join(part.split()) for part in self.section.split('\n\n'))
        cleanup = normalized.rsplit(f'`{self.CLEANUP}`', 1)[-1].split('**Rollback.**', 1)[0]
        paragraphs = cleanup.split('\n\n')
        self.assertRegex(' '.join(paragraphs),
                         r"(?i)\bl['’]operatore\b[^.!?]*\besamina le evidenze\b",
                         'The operator must examine the evidence')
        report = next((paragraph for paragraph in paragraphs if re.search(
            r"(?i)\bagent dell['’]host\b", paragraph)), '')
        self.assertRegex(report,
                         r"(?i)\bagent dell['’]host\b[^.!?]*\b(?:riporta|riferisce)\b"
                         r'(?=.*\boutput del comando\b)'
                         r'(?=.*\b(?:codice|stato) di uscita\b)',
                         'The host agent must report cleanup output and exit status')
        self.assertRegex(report, r'(?i)\bsenza aprire i file (?:delle|di) evidenz[ae]\b',
                         'The host agent must leave the evidence files unopened')

    def test_move_adrs_before_pinning(self):
        self.assertRegex(
            self.prose, r"(?i)\bprima del pin\b[^.!?]*\bl['’]operatore\b"
            r'[^.!?]*`prompts\.adr\.dir`[^.!?]*'
            r'\bdirectory fuori da quei percorsi\b[^.!?]*`\[merge\] operator_only_paths`',
            'Before pinning, set prompts.adr.dir outside the reserved CLI paths and allowlist it')
        self.assertRegex(
            self.prose, r'(?i)\bGli ADR devono (?:essere|trovarsi) già nella nuova directory'
            r' sul branch base\b'
            r'[^.!?]*\. [^.!?]*\bspostarli prima\b[^.!?]*\bpreflight\b',
            'Move the ADRs to the new directory on the base branch before pinning for preflight')


class TagUpgradeGuideTests(unittest.TestCase):
    """ops/host/migrate.md, "Un progetto con la sorgente a un tag nuovo (#666)", and the releases
    of devloop in the guide: the steps in their order, the links, and the command that lists the
    sections of migrate.md added between two tags."""

    HEADING = '## Un progetto con la sorgente a un tag nuovo (#666)'
    ANCHOR = 'migrate.md#un-progetto-con-la-sorgente-a-un-tag-nuovo-666'

    def section(self):
        return RootStepsGuideTests().section(self.HEADING)

    def releases(self):
        text = (ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        start = text.index('\n#### Releases of devloop\n')
        return text[start:text.index('\n#### ', start + 1)]

    def test_the_steps_are_in_order(self):
        section = ' '.join(self.section().split())
        steps = ['1. **Fermare il loop**', 'systemctl stop <SERVICE_NAME>',
                 '2. **Il tag nuovo nei parametri**', 'SOURCE_REF=<tag nuovo>',
                 '3. **Le sezioni introdotte fra i due tag.**',
                 'ops/host/setup-project.sh --params <parametri>',
                 '4. **La verifica**', 'ops/host/check-host.sh --params <parametri>',
                 '5. **Il pin del tag nuovo**', '`devloop --project <progetto> pin <tag nuovo>`',
                 '6. **L\'avvio del servizio**', 'systemctl start <SERVICE_NAME>',
                 '7. **Le sessioni dei ruoli**',
                 'ops/host/start-role.sh --params <parametri> supervisor',
                 'ops/host/start-role.sh --params <parametri> coordinator', '**Rollback.**']
        positions = [section.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))

    def test_the_sections_are_listed_before_step_1_for_the_maintenance(self):
        # #730: the maintenance opens with the titles of the sections (#705), so the command that
        # lists them runs before the service stops, with the checkout of the new tag ready.
        section = ' '.join(self.section().split())
        listing = "git -C <checkout> show '<tag nuovo>:ops/host/migrate.md' | grep '^## '"
        worktree = "git -C <checkout> worktree add --detach <checkout del tag> '<tag nuovo>'"
        start = 'devloop --project <progetto> maintenance start "<sezioni>"'
        step1 = section.index('1. **Fermare il loop**')
        step3 = section.index('3. **Le sezioni introdotte fra i due tag.**')
        step4 = section.index('4. **La verifica**')
        self.assertEqual(section.count(listing), 1)
        self.assertLess(section.index(worktree), section.index(listing))
        self.assertLess(section.index(listing), step1)
        self.assertNotIn('prima del passo 3', section)
        before = section[:step1]
        for phrase in ('**Le sezioni da eseguire, prima del passo 1 (#730).**',
                       'prima di fermare il servizio', 'senza il prefisso `## `',
                       'su una sola riga', 'al massimo 300 caratteri',
                       '`Un progetto con la sorgente a un tag nuovo (#666)`',
                       "grep -xF \"## La manutenzione dell'host (#705)\"",
                       '(#ogni-cambio-con-un-passo-sullhost)', start,
                       "ci si ferma e si chiede all'operatore"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, before)
        self.assertIn(start, section[step1:section.index('2. **Il tag nuovo nei parametri**')])
        self.assertIn('il comando prima del passo 1', section[step3:step4])
        step6 = section[section.index("6. **L'avvio del servizio**"):
                        section.index('7. **Le sessioni dei ruoli**')]
        self.assertIn('al posto di `systemctl start` si chiude con `devloop --project <progetto> '
                      'maintenance end`', step6)
        rollback = section[section.index('**Rollback.**'):]
        self.assertIn('nella manutenzione del passo 1', rollback)

    def test_a_tag_with_705_runs_inside_one_maintenance_rollback_included(self):
        # #731: with an earlier tag that has #705, step 1 opens the maintenance in place of
        # `systemctl stop`, the sections of step 3 neither open nor close it, step 6 closes it with
        # `maintenance end` in place of `systemctl start`, and so does the rollback; with an earlier
        # tag without #705 the steps keep `systemctl stop` and `systemctl start`.
        section = ' '.join(self.section().split())
        start = 'devloop --project <progetto> maintenance start "<sezioni>"'
        end = 'devloop --project <progetto> maintenance end'
        step = lambda n, m: section[section.index(f'{n}. **'):section.index(f'{m}. **')]
        step1 = step(1, 2)
        self.assertLess(step1.index('systemctl stop <SERVICE_NAME>'),
                        step1.index('con un tag di prima che contiene #705'))
        self.assertLess(step1.index('con un tag di prima che contiene #705'), step1.index(start))
        self.assertIn('la manutenzione resta aperta fino al passo 6', step1)
        step3 = step(3, 4)
        rule = step3[step3.index('**La manutenzione delle sezioni** (#731)'):]
        rule = rule[:rule.index('Da v0.2.0 a v0.3.0')]
        for phrase in ('non si fanno lì', '`maintenance start`', '`maintenance end`',
                       '`systemctl stop` e il `systemctl start`',
                       'nella manutenzione aperta al passo 1, che chiude solo il passo 6',
                       'un secondo `maintenance start` si rifiuta', 'prima del pin del passo 5'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, rule)
        step6 = step(6, 7)
        self.assertLess(step6.index('systemctl start <SERVICE_NAME>'), step6.index(end))
        self.assertIn('Con la manutenzione aperta al passo 1, al posto di `systemctl start`', step6)
        rollback = section[section.index('**Rollback.**'):]
        for phrase in ('nella manutenzione del passo 1 se è stata aperta',
                       '`maintenance start` e le stesse `<sezioni>` se è già chiusa',
                       'il rollback di una sezione non apre né chiude la manutenzione',
                       f'il passo 6 del rollback la chiude con `{end}` al posto di '
                       '`systemctl start <SERVICE_NAME>` (#731)',
                       'con un tag di prima senza #705 resta `systemctl start <SERVICE_NAME>`'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, rollback)
        self.assertLess(rollback.index('pin <tag di prima>'), rollback.index(end))
        # The general rule points a project with SOURCE_REF to the procedure, and so does the
        # guide.
        rule = RootStepsGuideTests().section('### Ogni cambio con un passo sull\'host')
        rule = ' '.join(rule.split())
        self.assertIn('Con un tag che la contiene, la [procedura del '
                      'tag](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666) apre la manutenzione '
                      'al passo 1 e la chiude al passo 6, rollback compreso (#731).', rule)
        guide = (ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        source = guide[guide.index('\n#### Installation source\n'):]
        source = ' '.join(source[:source.index('\n#### ', 1)].split())
        self.assertIn('all of it runs inside one maintenance, opened in place of the stop and '
                      'closed with `maintenance end` in place of the start, rollback included '
                      '(#731)', source)

    def test_the_sections_of_step_3_are_brought_to_the_project(self):
        # The sections written for the installation of devloop (#583, #607) are not run as they
        # are: the scripts with --params, the values of the parameters, no pin or start there.
        section = ' '.join(self.section().split())
        step3 = section[section.index('3. **Le sezioni introdotte'):section.index('4. **La verifica')]
        for phrase in ('non si eseguono come sono', 'con `--params <parametri>`',
                       'cioè i parametri dell\'installazione di devloop',
                       '`DEVLOOP_CLONE`', '`DEVLOOP_USER`', '`<SERVICE_NAME>`',
                       '`devloop --project <progetto> <sottocomando>`',
                       '(#mappa-delle-sostituzioni-dei-testi-pubblicati-583)',
                       '(#autorizzazione-del-coordinatore-607)',
                       '`devloop --project <progetto> setup`', 'ci si ferma'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, step3)
        self.assertNotIn('come quel file le ha', step3)

    def test_the_roles_start_from_a_checkout_of_the_tag(self):
        # start-role.sh reads the runbook of its own checkout: the sessions start from a worktree
        # at the new tag, and the rollback brings it back to the earlier tag.
        section = ' '.join(self.section().split())
        self.assertIn("git -C <checkout> worktree add --detach <checkout del tag> '<tag nuovo>'",
                      section)
        step7 = section[section.index('7. **Le sessioni dei ruoli**'):]
        for phrase in ('git -C <checkout del tag> describe --tags --exact-match HEAD',
                       "diff --stat '<tag nuovo>' origin/main -- docs/devloop/roles/",
                       'sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> '
                       'supervisor',
                       'sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> '
                       'coordinator',
                       "git -C <checkout del tag> checkout --detach '<tag di prima>'"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, step7)
        self.assertNotIn('<checkout>/ops/host/start-role.sh', section)

    def test_every_script_of_the_project_runs_from_the_checkout_of_the_tag(self):
        # #687: the scripts install the root copies of ops/ from the checkout they run from, so
        # for a project with SOURCE_REF every one of them runs from the checkout of the tag, and
        # migrate.md, the guide and ops/README.md say the same.
        section = ' '.join(self.section().split())
        self.assertNotIn('<checkout>/ops/host/', section)
        self.assertNotIn('checkout --detach origin/main', section)
        for phrase in ('sudo bash <checkout del tag>/ops/host/setup-project.sh --params '
                       '<parametri>',
                       'sudo bash <checkout del tag>/ops/host/check-host.sh --params <parametri>',
                       'ok: il checkout di questo script è al tag <tag nuovo> fissato',
                       '`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)
        migrate = (OPS / 'host/migrate.md').read_text(encoding='utf-8')
        intro = ' '.join(migrate[:migrate.index('\n## ')].split())
        self.assertIn('**Un progetto fermo a un tag (#687).**', intro)
        self.assertIn('le applica al tag successivo che le contiene', intro)
        self.assertIn('(#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)', intro)
        # Each section run "per ogni progetto dell'host" points to the procedure.
        heads = re.findall(r"\*\*per ogni progetto dell'host\*\*[^:]*:", ' '.join(migrate.split()))
        self.assertGreaterEqual(len(heads), 5)
        for head in heads:
            with self.subTest(head=head):
                self.assertIn('con `SOURCE_REF` al tag successivo', head)
                self.assertIn('(#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)', head)
        guide = (ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        start = guide.index('\n#### Installation source\n')
        source = ' '.join(guide[start:guide.index('\n#### ', start + 1)].split())
        self.assertIn('**Everything from the checkout of the tag** (#687)', source)
        self.assertIn('never from one on `main`', source)
        readme = ' '.join((OPS / 'README.md').read_text(encoding='utf-8').split())
        self.assertIn('**Gli script di un progetto con `SOURCE_REF` dal checkout del suo tag** '
                      '(#687)', readme)
        self.assertIn('mai da uno su `main`', readme)

    def test_the_section_has_no_value_of_a_real_host(self):
        section = self.section()
        for value in ('/home/', '/var/lib/', '/etc/', '/root/', '/usr/local/', 'widget'):
            with self.subTest(value=value):
                self.assertNotIn(value, section)

    def test_the_documents_link_the_section_and_the_releases(self):
        quickstart = (ROOT / 'docs/devloop/quickstart.md').read_text(encoding='utf-8')
        later = quickstart[quickstart.index('\n## Later\n'):]
        first = later[later.index('- **A new version of devloop**'):]
        first = first[:first.index('\n- ')]
        self.assertIn(f'(../../ops/host/{self.ANCHOR})', first)
        self.assertIn('(guide.md#releases-of-devloop)', first)
        self.assertNotIn('step 8', first)
        guide = (ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        for heading in ('#### Installation source', '#### Rollback', '#### Releases of devloop'):
            start = guide.index(f'\n{heading}\n')
            with self.subTest(heading=heading):
                self.assertIn(f'(../../ops/host/{self.ANCHOR})',
                              guide[start:guide.index('\n#### ', start + 1)])
        self.assertIn('(../../docs/devloop/guide.md#releases-of-devloop)', self.section())

    def test_the_releases_say_who_when_and_how(self):
        releases = ' '.join(self.releases().split())
        for phrase in ('The operator creates and pushes the tag', 'no `contents: write` permission',
                       'at least an hour', 'no `Traceback` and no `ALERT:` in `run.log`',
                       '`v0.MINOR.PATCH`', 'The tag is annotated',
                       "git tag -a '<new tag>' <commit> --cleanup=verbatim -F <message file>",
                       "git push origin '<new tag>'", 'notes the new tag in the project\'s journal'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, releases)

    @unittest.skipIf(BASH is None or shutil.which('git') is None, 'bash or git is not installed')
    def test_the_command_lists_the_sections_added_between_two_tags(self):
        # The command of step 3 of the procedure and that of the releases, on a repository with
        # two tags: the titles the new tag adds, in the order of its file, without the procedure.
        def command(text, start):
            block = next(b for b in re.findall(r'```bash\n(.*?)```', text, re.S)
                         if 'grep -vxF -f' in b)
            block = re.sub(r'\\\n\s*', '', block)
            line = next(line for line in block.splitlines() if line.strip().startswith(start))
            return re.sub(r'\s+#[^\']*$', '', line.strip())

        old = '# Migrazione\n\n## Primo passo (#1)\n\ntesto\n\n## Secondo passo (#2)\n'
        new = ('# Migrazione\n\n## Primo passo (#1)\n\n## Nuovo passo (#5)\n\n'
               '## Secondo passo (#2)\n\n### Comandi\n\n' + self.HEADING + '\n\n'
               '## Altro passo (#7)\n')
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid',
               'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            git = lambda *args: subprocess.run(['git', '-C', str(repo), *args], env=env,
                                               check=True, capture_output=True)
            git('init', '-q')
            (repo / 'ops/host').mkdir(parents=True)
            for text, tag in ((old, 'v0.1.0'), (new, 'v0.2.0')):
                (repo / 'ops/host/migrate.md').write_text(text, encoding='utf-8')
                git('add', '.')
                git('commit', '-q', '-m', tag)
                git('tag', '-a', tag, '-m', tag)
            procedure = command(self.section(), 'git -C <checkout> show').replace(
                '<checkout>', shlex.quote(str(repo))).replace('<tag nuovo>', 'v0.2.0').replace(
                '<tag di prima>', 'v0.1.0')
            release = command(self.releases(), "git show '<commit>").replace(
                '<commit>', 'v0.2.0').replace('<earlier tag>', 'v0.1.0')
            for name, line, cwd in (('procedure', procedure, tmp), ('release', release, repo)):
                with self.subTest(command=name):
                    result = subprocess.run([BASH, '-c', line], cwd=cwd, env=env,
                                            capture_output=True, text=True)
                    self.assertEqual(result.stderr, '')
                    self.assertEqual(result.stdout.splitlines(),
                                     ['## Nuovo passo (#5)', '## Altro passo (#7)'])

    @unittest.skipIf(BASH is None or shutil.which('git') is None, 'bash or git is not installed')
    def test_the_tag_keeps_the_titles_of_the_sections_in_its_message(self):
        # #714: the command of the releases, on the example message of the guide, keeps the
        # lines `## …` that the default cleanup of git tag would drop as comments.
        releases = self.releases()
        block = next(b for b in re.findall(r'```bash\n(.*?)```', releases, re.S)
                     if 'git tag -a' in b)
        line = next(line.strip() for line in block.splitlines()
                    if line.strip().startswith('git tag -a'))
        message = re.search(r'The message file, for example:\n\n```text\n(.*?)```',
                            releases, re.S).group(1)
        self.assertIn('\n## ', message)
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid',
               'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            git = lambda *args: subprocess.run(['git', '-C', str(repo), *args], env=env,
                                               check=True, capture_output=True, text=True)
            repo.mkdir()
            git('init', '-q')
            git('commit', '-q', '--allow-empty', '-m', 'start')
            path = Path(tmp) / 'message.txt'
            path.write_text(message, encoding='utf-8')
            for name, command in (('guide', line), ('default', line.replace(
                    ' --cleanup=verbatim', ''))):
                tag = f'v0.4.0-{name}'
                command = command.replace("'<new tag>'", tag).replace('<commit>', 'HEAD').replace(
                    '<message file>', shlex.quote(str(path)))
                subprocess.run([BASH, '-c', command], cwd=repo, env=env, check=True,
                               capture_output=True)
                kept = git('tag', '-l', '--format=%(contents)', tag).stdout
                with self.subTest(command=name):
                    if name == 'guide':
                        self.assertEqual(kept.rstrip('\n'), message.rstrip('\n'))
                    else:
                        self.assertNotIn('## ', kept)


class CoordinatorGuideTests(unittest.TestCase):
    """ops/README.md and ops/host/migrate.md describe the installation of the coordinator (#530):
    the script run as root from the operator's checkout, the reading commands of its sudoers with
    the values of the installation, check-host.sh --read-only and the rollback."""

    OPERATOR = '<checkout>'
    VALUES = {'DEVLOOP_USER': 'devloop', 'COORDINATOR_USER': 'coordinator',
              'LAUNCHER_CMD': '/usr/bin/python3 /home/devloop/devloop/scripts/devloop-pinned',
              'STATE_PATH': '/home/devloop/devloop/.devloop', 'SERVICE_NAME': 'devloop',
              'COORDINATOR_OPS_DIR': '/usr/local/lib/devloop-coordinator'}

    def sudoers(self):
        """The commands of sudoers-coordinator with the values of the installation."""
        text = render('host/sudoers-coordinator', self.VALUES).replace('\\\n', ' ')
        return [c.strip() for line in text.splitlines() if 'NOPASSWD:' in line
                for c in line.split('NOPASSWD:', 1)[1].split(',')]

    def test_the_ops_guide_describes_the_installation(self):
        text = (OPS / 'README.md').read_text(encoding='utf-8')
        start = text.index('\n### 10. Coordinatore (facoltativo)\n')
        section = text[start:text.index('\n## ', start)]
        commands = RootStepsGuideTests.commands(section, inline=False)
        self.assertEqual(commands[:2], ['sudo bash ops/host/setup-coordinator.sh --dry-run',
                                        'sudo bash ops/host/setup-coordinator.sh'])
        # The tokens of its app (#549) are minted as the coordinator, from its clone, not
        # through sudo, always with its own key_dir: [apps] key_dir of the overlay is devloop's.
        token = [c for c in commands if 'scripts/coordinator-token.py' in c]
        mint = ('DEVLOOP_APP_KEY_DIR=/home/coordinator/.ghapps python3 '
                'scripts/coordinator-token.py --state-dir /home/devloop/devloop/.devloop ')
        self.assertEqual(token, [
            mint + '-- gh issue comment <ISSUE> --body-file <FILE>',
            mint + '--perm actions=read -- gh run view <RUN> --log-failed'])
        # The wake-up (#543, #602) runs as the role, from the root copy, without sudo.
        wake = [c for c in commands if 'role-wait.sh' in c]
        self.assertEqual([c.split('#')[0].strip() for c in wake], [
            'bash /usr/local/lib/devloop-coordinator/host/role-wait.sh --role coordinator',
            'bash /usr/local/lib/devloop-coordinator/host/role-wait.sh --role coordinator '
            '--period 7200'])
        # Each other example of the coordinator is a command of its sudoers.
        allowed = self.sudoers()
        for command in [c for c in commands[2:] if c not in token and c not in wake]:
            with self.subTest(command=command):
                argv = command.split()
                self.assertEqual(argv[0], 'sudo')
                if argv[1] == '-u':
                    self.assertEqual(argv[2], 'devloop')
                    argv = argv[3:]
                else:
                    argv = argv[1:]
                self.assertIn(' '.join(argv), allowed)
        self.assertIn('sudo /usr/bin/bash /usr/local/lib/devloop-coordinator/host/check-host.sh '
                      '--read-only', commands)
        flat = ' '.join(section.split())
        for phrase in ('**solo lettura**', '`ops/host/sudoers-coordinator`', '`visudo -c`',
                       '**copia di root**', '**Dopo ogni aggiornamento di `ops/`**',
                       'senza caratteri jolly', 'nessun modello, nessuna quota',
                       'senza `devloop apps` e senza scrivere nulla',
                       '(host/migrate.md#utente-del-coordinatore-530)',
                       '(../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-22-'
                       'modello-a-quattro-ruoli-524-527)'):
            self.assertIn(phrase, flat)
        # #549: how the operator creates the coordinator's app and where its key goes.
        for phrase in ('**App del coordinatore** (#549)', '`ops/github/apps/coordinator.json`',
                       '`bash ops/github/create-apps.sh --dry-run` la elenca (`coordinator` è in '
                       '`APPS`)', 'passo 2, punti 2 e 3',
                       '**solo** nella `key_dir` del coordinatore, mode 600, proprietario '
                       '`coordinator`',
                       '`sudo install -o coordinator -g coordinator -m 600 '
                       '"$work"/*.private-key.pem /home/coordinator/.ghapps/`',
                       'Mai nella `key_dir` di devloop né in quella del supervisore',
                       '`[apps.coordinator]` dell\'overlay', '**nessun accesso ai contenuti**',
                       '`scripts/agent-token.py` non espone l\'app',
                       '`COORDINATOR_KEY_DIR`, `/home/coordinator/.ghapps`, 700',
                       # It reaches the overlay through the home of devloop, traversal only.
                       '**solo l\'attraversamento** della home di devloop (`setfacl -m '
                       'u:coordinator:--x /home/devloop`',
                       '**`DEVLOOP_APP_KEY_DIR` va sempre impostata** al valore di '
                       '`COORDINATOR_KEY_DIR`',
                       'l\'ACL `user:coordinator:--x` sulla home di devloop',
                       # #554: and reads the overlay itself through an ACL, read only.
                       '**lettura dell\'overlay** con un\'ACL, se manca (`setfacl -m '
                       'u:coordinator:r-- <state_dir>/config.local.toml`',
                       'l\'ACL `user:coordinator:r--` sull\'overlay',
                       'mai `/usr/bin/test`', '**Overlay sostituito.**', '`install -m 600`'):
            self.assertIn(phrase, flat)
        self.assertIn('| `coordinator` | issues: write, pull_requests: write, '
                      'actions/checks/statuses/contents: read |', text)
        self.assertIn('### Precisazione del 2026-11-22: modello a quattro ruoli (#524, #527)',
                      (ROOT / 'docs/adr/0002-ruoli-e-responsabilita.md').read_text())
        flat = ' '.join(text.split())
        self.assertIn('**solo l\'esito, con il codice di uscita**', flat)
        self.assertNotIn("con la riga del `permission denied` se c'è", flat)

    def test_the_migration_guide_describes_the_installation_and_the_rollback(self):
        text = RootStepsGuideTests().section('## Utente del coordinatore (#530)')
        commands = RootStepsGuideTests.commands(text, inline=False)
        setup = f'sudo bash {self.OPERATOR}/ops/host/setup-coordinator.sh'
        steps = [f'git -C {self.OPERATOR} fetch origin',
                 f'git -C {self.OPERATOR} checkout --detach origin/main',
                 f'test -f {self.OPERATOR}/ops/params.env', f'{setup} --dry-run', setup,
                 'sudo -u coordinator -H sudo -n -l',
                 'sudo -u coordinator -H sudo -n /usr/bin/bash '
                 '/usr/local/lib/devloop-coordinator/host/check-host.sh --read-only',
                 'rm /etc/sudoers.d/devloop-coordinator',
                 'rm -r /usr/local/lib/devloop-coordinator',
                 # #554: the reading of the overlay goes with the rest.
                 'setfacl -x u:coordinator /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml',
                 'setfacl -x u:coordinator /home/devloop', 'userdel -r coordinator']
        self.assertEqual(commands, steps)
        # The check as the coordinator is the one its sudoers allows.
        self.assertIn(steps[6].split(' -n ', 1)[1], self.sudoers())
        flat = ' '.join(text.split())
        for phrase in ('**dal checkout dell\'operatore**', 'mai dal clone di devloop',
                       f'`sudo bash {self.OPERATOR}/ops/host/check-host.sh --no-apps`',
                       '**come `coordinator`**', '**Dopo ogni aggiornamento di `ops/`**',
                       'nessun pin lo aspetta', '**Rollback.**',
                       '(../README.md#10-coordinatore-facoltativo)',
                       # #554: the ACL on the overlay, and what removes it.
                       "l'ACL di sola lettura `u:coordinator:r--` sull'overlay",
                       "l'ACL `user:coordinator:r--` sull'overlay",
                       "**Dopo ogni sostituzione dell'overlay** (#554)", '`install -m 600`',
                       '/usr/bin/test -r'):
            self.assertIn(phrase, flat)
        whole = ' '.join((OPS / 'host/migrate.md').read_text(encoding='utf-8').split())
        # #543: the copied overlay and project file lose their ACLs, and both setups put them back.
        self.assertIn("L'overlay e il file di progetto copiati sono file nuovi, senza ACL: dopo la "
                      "copia si riesegue `setup-supervisor.sh`", whole)
        migrate = ' '.join((OPS / 'host/migrate.md').read_text(encoding='utf-8').split())
        self.assertIn('`setup-supervisor.sh` e, se c\'è il coordinatore, `setup-coordinator.sh`',
                      migrate)
        self.assertIn('[Utente del coordinatore](#utente-del-coordinatore-530)', migrate)


class ManifestTests(unittest.TestCase):
    """The manifests of ops/github/apps cover what devloop/apps.py asks for each role."""

    def test_each_manifest_covers_the_permissions_devloop_asks_for_its_role(self):
        for role, needs in REQUIRED.items():
            granted = manifest(role)['default_permissions']
            for need in needs:
                for name, level in need.items():
                    self.assertIn(name, granted, f'{role}: {name}')
                    self.assertGreaterEqual(LEVEL[granted[name]], LEVEL[level], f'{role}: {name}')

    def test_no_workflows_to_the_implementer_and_no_contents_write_to_the_roles(self):
        self.assertNotIn('workflows', manifest('implementer')['default_permissions'])
        # #717: the apps of the roles read the contents, for the clone of a private repository,
        # and never write them.
        self.assertEqual(manifest('supervisor')['default_permissions']['contents'], 'read')
        self.assertEqual(manifest('coordinator')['default_permissions']['contents'], 'read')
        for role in REQUIRED:  # no app pushes workflows or administers the repository
            granted = manifest(role)['default_permissions']
            self.assertNotIn('workflows', granted, role)
            self.assertNotIn('administration', granted, role)

    def test_the_coordinator_reads_the_ci_and_the_contents(self):
        # #549: issues and pull_requests to write, actions, checks and statuses to read for the
        # diagnosis of the CI; #717: contents to read, for the clone of a private repository;
        # exactly what scripts/coordinator-token.py may ask.
        granted = manifest('coordinator')['default_permissions']
        self.assertEqual(granted, {'issues': 'write', 'pull_requests': 'write',
                                   'metadata': 'read', 'actions': 'read', 'checks': 'read',
                                   'statuses': 'read', 'contents': 'read'})
        self.assertEqual(granted, highest(coordinator_token().ALLOWED))
        self.assertEqual(coordinator_token().DEFAULT,
                         {'issues': 'write', 'pull_requests': 'write'})

    def test_the_supervisor_reads_with_its_app_and_reads_the_contents(self):
        # #643 (S2): the supervisor reads GitHub with its app, as the coordinator: actions,
        # checks and statuses to read; #717: contents to read; exactly what
        # scripts/supervisor-token.py may ask, and the read permissions only with an explicit
        # --perm.
        granted = manifest('supervisor')['default_permissions']
        self.assertEqual(granted, manifest('coordinator')['default_permissions'])
        self.assertEqual(granted, highest(supervisor_token().ALLOWED))
        self.assertEqual(supervisor_token().DEFAULT, {'issues': 'write', 'pull_requests': 'write'})

    def test_contents_read_to_the_roles_is_documented_with_when_it_is_needed(self):
        # #717: where the manifests and the rules of the tokens of the roles are described, that
        # contents: read is needed only for a private managed repository.
        agents = ' '.join((ROOT / 'AGENTS.md').read_text(encoding='utf-8').split())
        self.assertIn('**`contents: read` alle app di ruolo serve solo per un repository gestito '
                      'privato** (#717)', agents)
        self.assertIn('Per un repository pubblico, compreso quello di devloop, non serve', agents)
        readme = ' '.join((OPS / 'README.md').read_text(encoding='utf-8').split())
        self.assertIn('**Quando serve `contents: read` alle app di ruolo** (#717)', readme)
        self.assertIn('un insieme di app usato solo per repository pubblici può non averlo',
                      readme)
        reference = ' '.join((ROOT / 'docs/devloop/reference.md').read_text(
            encoding='utf-8').split())
        self.assertIn('#### The clone of a role', reference)
        self.assertIn('**When the permission is needed.** `contents: read` to the role apps is '
                      'needed only for a private managed repository.', reference)
        for role in ('supervisor', 'coordinator'):
            runbook = ' '.join((ROOT / f'docs/devloop/roles/{role}.md').read_text(
                encoding='utf-8').split())
            with self.subTest(role=role):
                self.assertIn('--perm contents=read -- python3 scripts/role-git.py fetch '
                              '<your clone>', runbook)
                self.assertIn('Never ask `contents=read` for anything else.', runbook)

    def test_no_personal_token_for_the_roles(self):
        # #643: no fine-grained token of gh for the supervisor nor for the coordinator.
        tokens = (OPS / 'github/tokens.md').read_text(encoding='utf-8')
        self.assertNotIn('## Token di sola lettura del supervisore', tokens)
        for script in ('setup-supervisor.sh', 'setup-coordinator.sh'):
            source = (OPS / 'host' / script).read_text(encoding='utf-8')
            self.assertNotIn('token fine-grained', source, script)
            self.assertNotIn('tokens.md', source, script)

    def page_manifests(self):
        page = (OPS / 'github/create-apps.html').read_text(encoding='utf-8')
        match = re.search(r'<script type="application/json" id="devloop-manifests">\n(.*?)'
                          r'</script>', page, re.S)
        self.assertIsNotNone(match)
        return page, json.loads(match.group(1))

    def test_the_generic_page_holds_the_manifests_of_the_repository(self):
        # #643: the static page of the apps composes in the browser the manifests of
        # ops/github/apps, which it holds: the same, one per role, and the order of APPS.
        page, manifests = self.page_manifests()
        files = {path.stem: json.loads(path.read_text())
                 for path in (OPS / 'github/apps').glob('*.json')}
        self.assertEqual(manifests, files)
        order = re.search(r"const ORDER = \[(.*?)\];", page, re.S).group(1)
        self.assertEqual(sorted(re.findall(r"'([a-z-]+)'", order)), sorted(files))
        example = (OPS / 'params.env.example').read_text()
        apps_default = re.search(r'^# APPS="(.*)"$', example, re.M).group(1).split()
        self.assertEqual(re.findall(r"'([a-z-]+)'", order), apps_default)

    def test_the_generic_page_asks_three_fields_and_reaches_nothing_but_github(self):
        # #643: the prefix of the set, the repository of return and the type of owner; the
        # values of the parameters; the apps the set already has, chosen by hand; no credential,
        # no call before a button, no resource out of the page; the exchange of the code stays on
        # the host.
        page, _ = self.page_manifests()
        for field in ('id="prefix"', 'id="repo"', 'id="owner"', 'value="user"', 'value="org"',
                      "'APP_PREFIX=' + prefix", "'APPS=\"' + missing.join(' ')",
                      "L'insieme l'ha già", 'NAME_MAX = 34',
                      "'https://github.com/organizations/'", "'https://github.com/settings/apps/new'",
                      "field.name = 'manifest'", "split('@REPO@').join(repo)",
                      'manifest.name = prefix + role'):
            self.assertIn(field, page)
        self.assertIn("form-action https://github.com", page)
        self.assertIn("default-src 'none'", page)
        self.assertNotRegex(page, r'\b(?:src|href)\s*=\s*["\']?(?:https?:)?//')
        self.assertNotRegex(page, r'\bfetch\(|XMLHttpRequest|localStorage|document\.cookie')
        text = ' '.join(page.split())
        self.assertIn('scambio del <code>code</code> sull\'host', text)
        # The same rules of ops/lib.sh for the prefix, the repository and the name of the set.
        lib = (OPS / 'lib.sh').read_text()
        self.assertIn(r'APP_PREFIX =~ ^[a-z0-9-]*$', lib)
        self.assertIn(r'const PREFIX_RE = /^[a-z0-9-]*$/;', page)
        self.assertIn(r'REPO =~ ^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$', lib)
        self.assertIn(r'const REPO_RE = /^[A-Za-z0-9-]+\/[A-Za-z0-9._-]+$/;', page)
        self.assertIn(r'APP_SET =~ ^[a-z0-9]([a-z0-9-]{0,18}[a-z0-9])?$', lib)
        self.assertIn(r'const SET_RE = /^[a-z0-9]([a-z0-9-]{0,18}[a-z0-9])?$/;', page)
        # The guide points to it, and create-apps.sh stays for whoever prefers it.
        guide = (OPS / 'README.md').read_text()
        self.assertIn('github/create-apps.html', guide)
        self.assertIn('create-apps.sh', guide)

    def test_the_merger_only_merges(self):
        self.assertEqual(manifest('merger')['default_permissions'],
                         {'metadata': 'read', **apps.MERGE})

    def test_every_app_has_metadata_no_webhook_no_events_and_no_oauth(self):
        for role in REQUIRED:
            data = manifest(role)
            self.assertEqual(data['name'], role)
            self.assertEqual(data['default_permissions'].get('metadata'), 'read', role)
            self.assertFalse(data['hook_attributes']['active'], role)
            self.assertEqual(data['default_events'], [], role)
            self.assertFalse(data['public'], role)
            self.assertFalse(data['request_oauth_on_install'], role)
            self.assertNotIn('callback_urls', data, role)
            self.assertTrue(set(data['default_permissions'].values()) <= set(LEVEL), role)

    def test_the_configured_apps_have_a_manifest_and_the_prefix_of_params(self):
        params = (OPS / 'params.env.example').read_text()
        self.assertIn(f'APP_PREFIX={PREFIX}\n', params)
        # This repository's apps are in its overlay since ADR 0006, R6.
        cfg = load_config(ROOT / 'devloop/config.toml', devloop_project.OVERLAY,
                          devloop_project.PROJECT)
        self.assertTrue(cfg.apps)
        for actor, app in cfg.apps.items():
            self.assertTrue(app.slug.startswith(PREFIX), actor)
            role = app.slug[len(PREFIX):]
            self.assertIn(role, REQUIRED, actor)
            needs = {apps.DISPATCHER: REQUIRED['dispatcher'],
                     apps.MERGER: REQUIRED['merger'],
                     apps.SUPERVISOR: REQUIRED['supervisor']}.get(actor, AGENT)
            granted = manifest(role)['default_permissions']
            for need in needs:
                for name, level in need.items():
                    self.assertGreaterEqual(LEVEL.get(granted.get(name), 0), LEVEL[level],
                                            f'{actor}: {name}')

    def test_the_ruleset_keeps_the_required_checks_of_the_ci(self):
        ruleset = json.loads((OPS / 'github/ruleset-main.json').read_text())
        rules = {rule['type']: rule.get('parameters', {}) for rule in ruleset['rules']}
        self.assertIn('deletion', rules)
        self.assertIn('non_fast_forward', rules)
        self.assertEqual(sorted(rules['pull_request']['allowed_merge_methods']),
                         ['merge', 'rebase', 'squash'])
        checks = rules['required_status_checks']['required_status_checks']
        workflow = (ROOT / '.github/workflows/test.yml').read_text()
        for check in checks:
            self.assertEqual(check['integration_id'], 15368)
            self.assertIn(f'name: {check["context"]}\n', workflow)
        # The isolated recovery gate of the SSDLC engine left with it (ADR 0007, R1, #538).
        self.assertEqual({c['context'] for c in checks}, {'Unit Tests (Python 3.12)'})
        self.assertEqual(ruleset['bypass_actors'],
                         [{'actor_id': 5, 'actor_type': 'RepositoryRole', 'bypass_mode': 'always'}])
        guide = (OPS / 'README.md').read_text()
        self.assertIn('"dismiss_stale_reviews_on_push": true', guide)
        self.assertIn('"require_last_push_approval": true', guide)


class DeclarativeFileTests(unittest.TestCase):
    def test_the_unit_is_that_of_the_current_installation(self):
        unit = (OPS / 'host/devloop.service').read_text()
        for line in ('User=@DEVLOOP_USER@', 'WorkingDirectory=@DEVLOOP_CLONE@',
                     'Environment=PYTHONUNBUFFERED=1', 'Environment=PATH=@DEVLOOP_PATH@',
                     'ExecStart=@LAUNCHER_CMD@ run',
                     'StandardOutput=append:@STATE_PATH@/run.log',
                     'StandardError=append:@STATE_PATH@/run.log',
                     'KillMode=mixed', 'TimeoutStopSec=4200', 'Restart=on-failure',
                     'RestartSec=60'):
            self.assertIn(line + '\n', unit)

    @staticmethod
    def directives(*names):
        """``{(section, key): value}`` of the unit files ``names`` in order, as systemd merges a
        drop-in over its unit: a later value of a key replaces the earlier one."""
        merged = {}
        for name in names:
            section = None
            for line in (OPS / 'host' / name).read_text().splitlines():
                if not line.strip() or line.startswith('#'):
                    continue
                if line.startswith('['):
                    section = line
                    continue
                key, value = line.split('=', 1)
                if key == 'Environment':
                    key, value = f'Environment {value.split("=", 1)[0]}', value
                merged[section, key] = value
        return merged

    def test_the_template_with_the_project_drop_in_is_the_unit(self):
        # ADR 0006, R8: devloop@<project> runs as devloop.service does, with the parameters of
        # its project in the drop-in. The OnFailure= of both (#593) names the instance of the
        # project: %i of the template, OPS_INSTANCE (_default) of the unit.
        instance = self.directives('devloop@.service', 'devloop-project.conf')
        unit = self.directives('devloop.service')
        self.assertEqual(instance.pop(('[Unit]', 'OnFailure')), 'devloop-failed@%i.service')
        self.assertEqual(unit.pop(('[Unit]', 'OnFailure')),
                         'devloop-failed@@OPS_INSTANCE@.service')
        self.assertEqual(instance, unit)
        template = self.directives('devloop@.service')
        self.assertEqual(template['[Unit]', 'Description'], 'devloop continuous loop (%i)')
        # Without the drop-in an instance has no command, user or directory: it cannot start.
        for key in ('ExecStart', 'User', 'WorkingDirectory'):
            self.assertNotIn(('[Service]', key), template)
        self.assertNotRegex((OPS / 'host/devloop@.service').read_text(), r'@[A-Z_]+@')

    def test_the_directory_of_the_repository_locks(self):
        text = (OPS / 'host/tmpfiles-devloop-repos.conf').read_text()
        body = [line for line in text.splitlines() if line.strip() and not line.startswith('#')]
        # Root's, of the group of the devloop users only, setgid and sticky.
        self.assertEqual(body, ['d @REPO_LOCK_DIR@ 3770 root @REPO_LOCK_GROUP@ -'])

    def test_the_sudoers_allows_only_the_listed_commands(self):
        text = (OPS / 'host/sudoers-supervisor').read_text()
        body = [line for line in text.replace('\\\n', ' ').splitlines()
                if line.strip() and not line.startswith('#')]
        self.assertEqual(body[0], 'Defaults>@DEVLOOP_USER@ always_set_home, '
                                  'secure_path="@DEVLOOP_PATH@"')
        as_devloop = [c.strip() for c in body[1].split('NOPASSWD:', 1)[1].split(',')]
        launcher = '@LAUNCHER_CMD@ '
        self.assertTrue(body[1].startswith('@SUPERVISOR_USER@ ALL=(@DEVLOOP_USER@) NOPASSWD:'))
        # #683: no watch, the wake-up reads the stream of the events as the supervisor.
        self.assertEqual(as_devloop, [launcher + args for args in (
            'status', 'status *', 'report *', 'direction', 'tick --dry-run',
            'pin *', 'notify *')])
        self.assertNotIn(' watch', text.replace('devloop watch', ''))
        as_root = [c.strip() for c in body[2].split('NOPASSWD:', 1)[1].split(',')]
        self.assertTrue(body[2].startswith('@SUPERVISOR_USER@ ALL=(root) NOPASSWD:'))
        self.assertEqual(as_root, ['/usr/bin/systemctl start @SERVICE_NAME@',
                                   '/usr/bin/systemctl stop @SERVICE_NAME@',
                                   '/usr/bin/systemctl restart @SERVICE_NAME@',
                                   '/usr/bin/systemctl status @SERVICE_NAME@ *'])
        self.assertEqual(len(body), 3)
        self.assertNotIn('config.local.toml', ' '.join(body))

    def test_the_coordinator_sudoers_allows_only_reading_commands(self):
        # #530 (ADR 0002, precisazione del 2026-11-22): journalctl and systemctl status of the
        # unit, run.log, devloop-pinned status and check-host.sh --read-only. No devloop-pinned
        # watch since #683: the coordinator's wake-up reads the stream of the events as itself.
        text = (OPS / 'host/sudoers-coordinator').read_text()
        body = [line for line in text.replace('\\\n', ' ').splitlines()
                if line.strip() and not line.startswith('#')]
        self.assertEqual(len(body), 3, body)
        self.assertEqual(body[0], 'Defaults>@DEVLOOP_USER@ always_set_home, '
                                  'secure_path="@DEVLOOP_PATH@"')
        self.assertTrue(body[1].startswith('@COORDINATOR_USER@ ALL=(@DEVLOOP_USER@) NOPASSWD: '))
        as_devloop = [c.strip() for c in body[1].split('NOPASSWD:', 1)[1].split(',')]
        self.assertEqual(as_devloop, ['@LAUNCHER_CMD@ status', '@LAUNCHER_CMD@ direction',
                                      NOTIFY,
                                      '/usr/bin/tail -n 200 @STATE_PATH@/run.log',
                                      '/usr/bin/tail -n 1000 @STATE_PATH@/run.log'])
        # #593, choice N2 (a) of the operator: the notice to the operator is the one write and
        # the one command with free arguments, its text; the checks below hold for the others.
        as_devloop.remove(NOTIFY)
        body = [line.replace(NOTIFY + ', ', '') for line in body]
        self.assertTrue(body[2].startswith('@COORDINATOR_USER@ ALL=(root) NOPASSWD: '))
        as_root = [c.strip() for c in body[2].split('NOPASSWD:', 1)[1].split(',')]
        self.assertEqual(as_root, [
            '/usr/bin/journalctl --no-pager -n 200 -u @SERVICE_NAME@',
            '/usr/bin/journalctl --no-pager -n 1000 -u @SERVICE_NAME@',
            '/usr/bin/systemctl status --no-pager @SERVICE_NAME@',
            '/usr/bin/bash @COORDINATOR_OPS_DIR@/host/check-host.sh --read-only'])
        # Each command with its exact arguments: no wildcard, no environment, no other target.
        rules = ' '.join(body[1:])
        for forbidden in ('*', '?', '[', 'SETENV', 'ALL=(ALL', 'sudoedit', 'config.local.toml'):
            self.assertNotIn(forbidden, rules)
        # Only reading programs and verbs: what the coordinator runs never changes the host,
        # starts the loop or a CLI, opens a pager or reaches devloop's clone as root.
        # devloop-pinned direction (#604) reads the operator's direction and writes nothing.
        reading = {'@LAUNCHER_CMD@': ['status', 'direction'], '/usr/bin/tail': ['-n'],
                   '/usr/bin/journalctl': ['--no-pager'], '/usr/bin/systemctl': ['status'],
                   '/usr/bin/bash': ['@COORDINATOR_OPS_DIR@/host/check-host.sh']}
        for command in as_devloop + as_root:
            with self.subTest(command=command):
                program, verb = command.split()[:2]
                self.assertIn(verb, reading[program])
                for word in ('start', 'stop', 'restart', 'pin', 'tick', 'run', 'watch', 'apps',
                             'token', '--vacuum-size', '--rotate', '--flush', '-f', '-F'):
                    self.assertNotIn(word, command.split())
                if program in ('/usr/bin/journalctl', '/usr/bin/systemctl'):
                    self.assertIn('--no-pager', command.split())
        self.assertTrue(as_root[-1].endswith(' --read-only'))
        self.assertNotIn('@DEVLOOP_CLONE@', rules)

    def test_the_agent_sudoers_allows_only_the_clis_bash_and_kill(self):
        # #415: devloop starts as the agent user only the CLIs, the test command and the kill of
        # a stopped group, with the environment it builds (SETENV) and in its own process group.
        # #742, ADR 0011: as root, only the helper of the turn units, without SETENV.
        text = (OPS / 'host/sudoers-agent').read_text()
        body = [line for line in text.replace('\\\n', ' ').splitlines()
                if line.strip() and not line.startswith('#')]
        self.assertEqual(body[0], 'Defaults>@AGENT_USER@ !use_pty, secure_path="@AGENT_PATH@"')
        self.assertEqual(body[1], 'Defaults!@TURN_HELPER@ !use_pty')
        self.assertTrue(body[2].startswith('@DEVLOOP_USER@ ALL=(@AGENT_USER@) NOPASSWD:SETENV:'))
        allowed = [c.strip() for c in body[2].split('SETENV:', 1)[1].split(',')]
        self.assertEqual(allowed, ['@AGENT_HOME@/.local/bin/claude',
                                   '@AGENT_HOME@/.local/bin/codex',
                                   '@AGENT_HOME@/.local/bin/agy', agentuser.BASH,
                                   agentuser.KILL])
        self.assertEqual(body[3], '@DEVLOOP_USER@ ALL=(root) NOPASSWD: @TURN_HELPER@')
        self.assertEqual(len(body), 4)

    def test_the_example_overlay_is_valid_for_devloop(self):
        example = (OPS / 'host/config.local.toml.example').read_text()
        # Every commented key and table, uncommented, is accepted by devloop's config.
        active = '\n'.join(line[2:] for line in example.splitlines()
                           if re.match(r'# (\[[a-z_.]+\]|[a-z_]+ = )', line))
        self.assertIn('[merge]', active)
        self.assertEqual(tomllib.loads(example), {})
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / 'config.local.toml'
            overlay.write_text(active + '\n')
            # With this repository's project file, as on its host (ADR 0006, R3).
            cfg = load_config(ROOT / 'devloop/config.toml', overlay, devloop_project.PROJECT)
        self.assertEqual(cfg.repo, 'brushtyler/devloop')


class DryRunTests(OpsTestCase):
    def test_setup_devloop_dry_run_prints_the_actions_and_changes_nothing(self):
        params = self.params(DEVLOOP_USER='opsdry-nouser')
        before = self.tree()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn('piattaforma verificata', out)
        self.assertIn(f'[dry-run] useradd --create-home --home-dir {self.home}/devloop', out)
        self.assertIn('[dry-run] sudo -u opsdry-nouser -H -- git clone '
                      f'https://github.com/brushtyler/devloop.git {self.home}/devloop/devloop', out)
        self.assertIn(f'[dry-run] install -d -m 700 -o opsdry-nouser -g opsdry-nouser '
                      f'{self.home}/devloop/.ghapps', out)
        self.assertIn(f'scriverebbe {self.tmp}/systemd/devloop.service', out)
        self.assertIn('    | User=opsdry-nouser\n', out)
        self.assertIn(f'    | StandardOutput=append:{self.home}/devloop/devloop/.devloop/run.log',
                      out)
        # Without SOURCE_REPO and with the default state_dir, the launcher of the clone without
        # parameters, as before ADR 0006, R1.
        self.assertIn(f'    | ExecStart=/usr/bin/python3 {self.home}/devloop/devloop/scripts/'
                      'devloop-pinned run\n', out)
        self.assertNotIn('env -C', out)
        self.assertNotIn('scrivere state_dir', out)
        self.assertNotIn("Sorgente dell'installazione", out)
        # #573: the state_dir 750 and the overlay 600, read by no other user of the host.
        state = f'{self.home}/devloop/devloop/.devloop'
        self.assertIn(f'[dry-run] sudo -u opsdry-nouser -H -- mkdir -p -m 750 {state}\n', out)
        self.assertIn(f'[dry-run] scriverebbe {state}/config.local.toml (mode 600, proprietario '
                      'opsdry-nouser)', out)
        self.assertIn('    |   "autoUpdates": false,', out)
        # #583: the map of the substitutions of the published texts, from the parameters only,
        # devloop's alone (600).
        self.assertIn(f'[dry-run] scriverebbe {state}/redactions.json (mode 600, proprietario '
                      'opsdry-nouser)', out)
        self.assertIn(f'    |     "STATE_DIR": "{state}",\n', out)
        self.assertIn(f'    |     "DEVLOOP_KEY_DIR": "{self.home}/devloop/.ghapps",\n', out)
        self.assertIn('    |     "DEVLOOP_USER": "opsdry-nouser",\n', out)
        # The CLIs are the agent user's (#415).
        self.assertIn("le CLI e i loro login sono dell'utente devloop-agent (#415): "
                      'setup-agent-user.sh', out)
        self.assertNotIn('installare claude', out)
        # #588: the devloop command of the host and the file of the project, root's.
        projects = self.tmp / 'etc-devloop/projects'
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g root {projects}\n', out)
        self.assertIn(f'[dry-run] scriverebbe {projects}/params-_default.env (mode 644, '
                      'proprietario root):', out)
        self.assertIn('    | DEVLOOP_USER=opsdry-nouser\n'
                      f'    | DEVLOOP_CLONE={self.home}/devloop/devloop\n'
                      f'    | DEVLOOP_PATH={self.home}/devloop/.local/bin:/usr/local/bin:/usr/bin:'
                      '/bin\n'
                      f'    | LAUNCHER_CMD=/usr/bin/python3 {self.home}/devloop/devloop/scripts/'
                      'devloop-pinned\n', out)
        self.assertIn(f'[dry-run] scriverebbe {self.tmp}/bin-root/devloop (mode 755, proprietario '
                      'root):', out)
        self.assertIn(f'    | PROJECTS_DIR={projects}\n', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_devloop_registers_the_project_for_the_devloop_command(self):
        # #588: with PROJECT the file of the project has its name and the launcher of the unit,
        # with the state_dir of the project.
        params = self.params(PROJECT='widget', DEVLOOP_USER='opsdry-nouser',
                             AGENT_USER=FAKE_AGENT, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             STATE_DIR='/var/lib/devloop/widget')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        projects = self.tmp / 'etc-devloop/projects'
        clone = self.home / 'devloop/devloop'
        self.assertIn(f'==> Comando devloop: {self.tmp}/bin-root/devloop, progetto widget (#588)',
                      out)
        self.assertIn(f'[dry-run] scriverebbe {projects}/params-widget.env (mode 644, '
                      'proprietario root):', out)
        launcher = (f'/usr/bin/env -C {clone} /usr/bin/python3 {clone}/scripts/devloop-pinned '
                    '--state-dir /var/lib/devloop/widget')
        self.assertIn(f'    | LAUNCHER_CMD={launcher}\n', out)
        self.assertIn(f'    | ExecStart={launcher} run\n', out)
        self.assertIn('per togliere il progetto dal comando devloop: rimuovere '
                      f'{projects}/params-widget.env', out)
        # The timer of the expiry of the maintenance of the host (#705), with its unit.
        self.assertIn('[dry-run] systemctl enable --now devloop-maintenance@widget.timer', out)
        for unit in ('devloop-maintenance@.service', 'devloop-maintenance@.timer'):
            self.assertIn(f'[dry-run] scriverebbe {self.tmp}/systemd/{unit} (mode 644', out)
        self.assertIn(f'    | STATE_PATH=/var/lib/devloop/widget\n', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_devloop_asks_for_the_implementer_key_only_with_its_app(self):
        # #569: the default DEVLOOP_KEYS knows implementer, but its key is a manual step only
        # when the project's overlay declares [apps.implementer]; an explicit DEVLOOP_KEYS of
        # params.env is authoritative.
        overlay = self.home / 'devloop/devloop/.devloop/config.local.toml'
        todo = (f'da fare a mano: copiare la chiave di {PREFIX}implementer in '
                f'{self.home}/devloop/.ghapps')
        optional = (f'la chiave di {PREFIX}implementer serve solo con [apps.implementer] '
                    "nell'overlay: per ora non manca")

        def keys(overlay_text=None, **overrides):
            if overlay_text is None:
                overlay.unlink(missing_ok=True)
            else:
                overlay.parent.mkdir(parents=True, exist_ok=True)
                overlay.write_text(overlay_text)
            params = self.params(DEVLOOP_USER='opsdry-nouser', **overrides)
            done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            section = out[out.index('==> Chiavi delle GitHub App'):out.index('==> Fatto')]
            for role in DEVLOOP_KEYS:
                if 'DEVLOOP_KEYS' not in overrides or role in overrides['DEVLOOP_KEYS']:
                    self.assertIn(f'copiare la chiave di {PREFIX}{role} in', section)
            return section

        # An installation without the app: its key is not asked for.
        for text in (None, 'repo = "brushtyler/devloop"\n[apps.dispatcher]\napp_id = 1\n'):
            with self.subTest(overlay=text):
                section = keys(text)
                self.assertNotIn(todo, section)
                self.assertIn(optional, section)
        # With [apps.implementer] it is.
        declared = '[apps.implementer]\napp_id = 7\nslug = "brushtyler-devloop-implementer"\n'
        section = keys(declared)
        self.assertIn(todo, section)
        self.assertNotIn(optional, section)
        # An explicit DEVLOOP_KEYS decides, with or without the app.
        without = 'dispatcher claude-agent codex-agent agy-agent'
        for text in (None, declared):
            with self.subTest(explicit=without, overlay=text):
                section = keys(text, DEVLOOP_KEYS=shlex.quote(without))
                self.assertNotIn('implementer', section)
                self.assertNotIn(f'{PREFIX}merger', section)
        section = keys(None, DEVLOOP_KEYS=shlex.quote(f'{without} implementer'))
        self.assertIn(todo, section)
        self.assertNotIn(optional, section)

    def test_setup_devloop_dry_run_does_nothing_already_done(self):
        # The state of an installation already in place: a rerun has nothing left to do.
        devloop = self.home / 'devloop'
        clone = devloop / 'devloop'
        state = clone / '.devloop'
        (clone / '.git').mkdir(parents=True)
        state.mkdir(parents=True)
        (state / 'run.log').touch()
        locks = self.tmp / 'locks/repos'
        # The repository is the overlay's since ADR 0006, R6.
        (state / 'config.local.toml').write_text('repo = "brushtyler/devloop"\n'
                                                 f'repo_lock_dir = "{locks}"\n'
                                                 '[merge]\nmode = "off"\n')
        self.lock_dir(locks)
        for name, mode in (('.ghapps', 0o700), ('.claude', 0o700), ('.codex', 0o700),
                           ('.local', 0o755), ('.local/bin', 0o755)):
            (devloop / name).mkdir(exist_ok=True)
            (devloop / name).chmod(mode)
        (devloop / '.claude/settings.json').write_text(
            '{"autoUpdates": false, "env": {"DISABLE_AUTOUPDATER": "1"}}')
        for cli in ('claude', 'codex', 'agy'):
            (devloop / '.local/bin' / cli).write_text('#!/bin/sh\n')
            (devloop / '.local/bin' / cli).chmod(0o755)
        for role in DEVLOOP_KEYS:
            key = devloop / '.ghapps' / f'{PREFIX}{role}.2026-11-18.private-key.pem'
            key.write_text('not a key\n')
            key.chmod(0o600)
        (self.tmp / 'systemd').mkdir()
        (self.tmp / 'systemd/devloop.service').write_text(render('host/devloop.service', {
            'REPO': 'brushtyler/devloop', 'DEVLOOP_USER': ME, 'DEVLOOP_CLONE': str(clone),
            'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/scripts/devloop-pinned',
            'STATE_PATH': f'{clone}/.devloop', 'OPS_INSTANCE': '_default',
            'DEVLOOP_PATH': f'{devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin'}))
        failed_unit(self.tmp)
        # The timer of the expiry of the maintenance (#705), enabled.
        wants = self.tmp / 'systemd/timers.target.wants'
        wants.mkdir()
        (wants / 'devloop-maintenance@_default.timer').symlink_to(
            self.tmp / 'systemd/devloop-maintenance@.timer')
        # The devloop command of the host and the file of the project (#588), as written.
        projects = self.tmp / 'etc-devloop/projects'
        projects.mkdir(parents=True)
        (projects / 'params-_default.env').write_text(render('host/devloop-command-project', {
            'DEVLOOP_USER': ME, 'DEVLOOP_CLONE': str(clone),
            'DEVLOOP_PATH': f'{devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin',
            'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/scripts/devloop-pinned',
            # #685: the service and the mailbox, for pause and resume.
            'SERVICE_NAME': 'devloop', 'COORDINATION_DIR': str(self.tmp / 'coordination'),
            # #705: the maintenance of the host, with the state_dir and the default parameters.
            'STATE_PATH': f'{clone}/.devloop',
            'MAINTENANCE_TIMEOUT': '7200', 'MAINTENANCE_ACK_TIMEOUT': '300',
            # #748: the roles off, with the users of the roles and the root copy of the
            # parameters; without ROLES_CHECKOUT.
            'SUPERVISOR_USER': FAKE_SUPERVISOR, 'COORDINATOR_USER': FAKE_COORDINATOR,
            'WATCHDOG_OPS_DIR': str(self.tmp / 'lib' / 'devloop-role-watchdog'),
            'ROLES_CHECKOUT': ''}))
        (self.tmp / 'bin-root').mkdir()
        (self.tmp / 'bin-root/devloop').write_text(render('host/devloop-command', {
            'DEVLOOP_PROJECTS_DIR': str(projects)}))
        # #497: the host is simulated (fake_host): the user of the tests is devloop's, the agent
        # user and the supervisor are other users, and sudo is sudo-rs or the classic one.
        params = self.params(DEVLOOP_USER=ME, AGENT_USER=FAKE_AGENT,
                             SUPERVISOR_USER=FAKE_SUPERVISOR)
        # The map of the substitutions of the published texts (#583), as it would be written.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        (state / 'redactions.json').write_text(self.redactions(params))
        for sudo in SUDO_FLAVORS:
            self.fake_host(sudo, users=(FAKE_AGENT, FAKE_SUPERVISOR))
            for _ in range(2):
                with self.subTest(sudo):
                    done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                                           str(params))
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    actions = [line for line in done.stdout.splitlines()
                               if '[dry-run]' in line and 'apt-get' not in line]
                    self.assertEqual(actions, [])
                    self.assertNotIn('da fare a mano', done.stdout)
                    self.assertIn(f"ok: l'utente {ME} esiste", done.stdout)
                    self.assertIn(f'ok: {ME} è nel gruppo {GROUP}', done.stdout)
                    self.assertIn('devloop.service è già aggiornato', done.stdout)
                    self.assertIn('params-_default.env è già aggiornato', done.stdout)
                    self.assertIn('bin-root/devloop è già aggiornato', done.stdout)
                    self.assertIn(f"dell'utente {FAKE_AGENT} (#415)", done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_supervisor_dry_run_prints_the_acl_and_the_sudoers(self):
        (self.home / 'devloop').mkdir(parents=True)
        # #497: the host is simulated (fake_host): the user of the tests is devloop's, the agent
        # user exists, the supervisor does not yet, no ACL on the home of devloop, and sudo is
        # sudo-rs or the classic one.
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER='opsdry-nosup',
                             AGENT_USER=FAKE_AGENT)
        before = self.tree()
        for sudo in SUDO_FLAVORS:
            with self.subTest(sudo):
                self.fake_host(sudo, users=(FAKE_AGENT,))
                self.check_setup_supervisor(params, before)

    def check_setup_supervisor(self, params, before):
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f"ok: l'utente {ME} e {self.home}/devloop esistono", out)
        self.assertIn(f'[dry-run] useradd --create-home --home-dir {self.home}/supervisor '
                      '--shell /bin/bash opsdry-nosup', out)
        self.assertIn(f'[dry-run] setfacl -m u:opsdry-nosup:--x {self.home}/devloop', out)
        self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-supervisor (mode 440', out)
        self.assertIn(f'    | Defaults>{ME} always_set_home, secure_path="{self.home}/devloop/'
                      '.local/bin:/usr/local/bin:/usr/bin:/bin"', out)
        self.assertIn(f'    | opsdry-nosup ALL=({ME}) NOPASSWD:', out)
        self.assertIn(f'/usr/bin/python3 {self.home}/devloop/devloop/scripts/devloop-pinned '
                      'tick --dry-run', out)
        self.assertIn('/usr/bin/systemctl restart devloop', out)
        self.assertIn(f'install -d -m 700 -o opsdry-nosup -g opsdry-nosup '
                      f'{self.home}/supervisor/.ghapps', out)
        # #643 (S2): no personal token of gh, the reads too go through the app.
        self.assertNotIn('token fine-grained', out)
        self.assertIn('nessun token personale di gh (#643)', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_coordinator_dry_run_prints_the_user_the_copy_and_the_sudoers(self):
        # #530: the coordinator's user, the root copy of check-host.sh with the files it reads
        # and the parameters, and the sudoers with reading commands only.
        (self.home / 'devloop').mkdir(parents=True)
        copy = self.root_copy()
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, COORDINATOR_OPS_DIR=copy)
        before = self.tree()
        for sudo in SUDO_FLAVORS:
            with self.subTest(sudo):
                self.fake_host(sudo, users=(FAKE_AGENT, FAKE_SUPERVISOR))
                done = self.run_script('host/setup-coordinator.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertIn(f'[dry-run] useradd --create-home --home-dir {self.home}/coordinator '
                              f'--shell /bin/bash {FAKE_COORDINATOR}\n', out)
                self.assertIn(f'[dry-run] install -d -m 755 -o root -g root {copy}\n', out)
                self.assertIn(f'[dry-run] install -d -m 755 -o root -g root {copy}/host\n', out)
                lib = (OPS / 'lib.sh').read_text()
                files = re.search(r"^OPS_COORDINATOR_FILES='(.*)'$", lib, re.M).group(1).split()
                for name in files:
                    self.assertIn(f'[dry-run] install -m 644 -o root -g root {OPS}/{name} '
                                  f'{copy}/{name}\n', out)
                self.assertIn(f'[dry-run] install -m 644 -o root -g root {params} '
                              f'{copy}/params.env\n', out)
                self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-coordinator (mode 440, '
                              'proprietario root)', out)
                launcher = f'/usr/bin/python3 {self.home}/devloop/devloop/scripts/devloop-pinned'
                state = f'{self.home}/devloop/devloop/.devloop'
                for line in (f'{FAKE_COORDINATOR} ALL=({ME}) NOPASSWD: \\',
                             f'    {launcher} status, \\',
                             f'    /usr/bin/tail -n 200 {state}/run.log, \\',
                             f'{FAKE_COORDINATOR} ALL=(root) NOPASSWD: \\',
                             '    /usr/bin/systemctl status --no-pager devloop, \\',
                             f'    /usr/bin/bash {copy}/host/check-host.sh --read-only'):
                    self.assertIn(f'    | {line}\n', out)
                # #643: no personal token of gh; the clone of the managed repository, where the
                # session starts; Claude Code without automatic updates, as the supervisor's.
                self.assertNotIn('token fine-grained', out)
                self.assertIn(f'[dry-run] sudo -u {FAKE_COORDINATOR} -H -- git clone '
                              f'https://github.com/brushtyler/devloop.git '
                              f'{self.home}/coordinator/devloop\n', out)
                self.assertIn(f'scriverebbe {self.home}/coordinator/.claude/settings.json '
                              f'(mode 600, proprietario {FAKE_COORDINATOR})', out)
                self.assertIn('    |   "autoUpdates": false,\n', out)
                self.assertIn('    |     "DISABLE_AUTOUPDATER": "1"\n', out)
                # #549: the key_dir of its app, 700 and its own, and its key a manual step.
                self.assertIn(f'[dry-run] install -d -m 700 -o {FAKE_COORDINATOR} -g '
                              f'{FAKE_COORDINATOR} {self.home}/coordinator/.ghapps\n', out)
                self.assertIn(f'da fare a mano: copiare la chiave di {PREFIX}coordinator in '
                              f'{self.home}/coordinator/.ghapps (mode 600, proprietario '
                              f'{FAKE_COORDINATOR})', out)
                # It reads the overlay of devloop's state_dir through the home of devloop,
                # traversal only, and mints its tokens with its own key_dir.
                self.assertIn(f'[dry-run] setfacl -m u:{FAKE_COORDINATOR}:--x '
                              f'{self.home}/devloop\n', out)
                self.assertIn(f'  DEVLOOP_APP_KEY_DIR={self.home}/coordinator/.ghapps python3 '
                              f'scripts/coordinator-token.py --state-dir {state} -- <comando>\n',
                              out)
                # #554: without the overlay there is no ACL to give it, and the script says so.
                self.assertIn(f'  ATTENZIONE: {state}/config.local.toml non esiste o è un link: '
                              'crearlo (setup-devloop.sh), poi rieseguire questo script\n', out)
                # #543: the mailbox, with the coordinator in its group; the wake-up in the copy.
                # #683: no devloop watch in the sudoers, the read-only ACLs on the stream of
                # the events instead (state_dir/events, devloop's, 750).
                self.assertIn(f'[dry-run] usermod -aG {GROUP} {FAKE_COORDINATOR}\n', out)
                for path in ('to-coordinator/done', 'to-operator', 'to-operator/done'):
                    self.assertIn(f'[dry-run] install -d -m 2770 -o root -g {GROUP} '
                                  f'{self.tmp}/coordination/{path}\n', out)
                self.assertIn('host/coordinator-wait.sh', files)
                self.assertNotIn(f'{launcher} watch', out)
                self.assertIn(f'==> Lettura del flusso degli eventi: ACL '
                              f'u:{FAKE_COORDINATOR}:r-x e d:u:{FAKE_COORDINATOR}:r-- su '
                              f'{state}/events (#683)\n'
                              f'  ATTENZIONE: {state} non esiste: crearlo (setup-devloop.sh), '
                              'poi rieseguire questo script\n', out)
                self.assertIn('host/role-wait.sh', files)
                self.assertIn(f'  bash {copy}/host/role-wait.sh --role coordinator\n', out)
                # #707: the script of the mailboxes in the copy, and the cleanup of done/ of
                # the mailboxes from it, daily, as root.
                self.assertIn('host/mailbox.sh', files)
                prune = self.tmp / 'systemd/devloop-mailbox-prune@_default.service.d/project.conf'
                self.assertIn(f'scriverebbe {prune} (mode 644, proprietario root)', out)
                self.assertIn(f'    | ExecStart=/usr/bin/bash {copy}/host/mailbox.sh --params '
                              f'{copy}/params.env prune\n', out)
                self.assertIn('  [dry-run] systemctl enable --now '
                              'devloop-mailbox-prune@_default.timer\n', out)
                self.assertIn(f'  bash {copy}/host/mailbox.sh send --to supervisor\n', out)
                self.assertNotRegex(out, r'@[A-Z_]+@')
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_supervisor_gives_the_reading_of_the_state_files_and_the_mailbox(self):
        # #543: the supervisor reads the overlay and the project file through an ACL r--, which
        # the script adds when missing (a file replaced with install loses it), and the mailbox
        # between supervisor and coordinator is made: the group, the supervisor in it, the
        # directories root's, 2770; to-operator/ too, with the same permissions (#663).
        state = self.home / 'devloop/devloop/.devloop'
        state.mkdir(parents=True)
        files = [state / 'config.local.toml', state / 'project.toml']
        for path in files:
            path.write_text('')
            path.chmod(0o600)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        box = self.tmp / 'coordination'
        dirs = [box] + [box / name / sub
                        for name in ('to-coordinator', 'to-supervisor', 'to-operator')
                        for sub in ('', 'done')]
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        # #573: the state_dir is 750, and the supervisor traverses it without listing it.
        self.assertIn(f'==> Accesso allo state_dir: ACL u:{FAKE_SUPERVISOR}:--x su {state}\n'
                      f'  [dry-run] setfacl -m u:{FAKE_SUPERVISOR}:--x {state}\n', out)
        for path in files:
            self.assertIn(f'==> Lettura di {path.name}: ACL u:{FAKE_SUPERVISOR}:r-- su {path}\n'
                          f'  [dry-run] setfacl -m u:{FAKE_SUPERVISOR}:r-- {path}\n', out)
        # #683: the stream of the events, devloop's and 750, read-only for the supervisor, its
        # future segments too (the default ACL).
        self.assertIn(f'  [dry-run] install -d -m 750 -o {ME} -g {GROUP} {state}/events\n'
                      f'  [dry-run] setfacl -m u:{FAKE_SUPERVISOR}:r-x\\,d:u:{FAKE_SUPERVISOR}:r-- '
                      f'{state}/events\n', out)
        self.assertIn(f'  ok: il gruppo {GROUP} esiste\n', out)
        self.assertIn(f'  [dry-run] usermod -aG {GROUP} {FAKE_SUPERVISOR}\n', out)
        # The box itself is sticky (#685): a role does not rename rest/ with the pause.
        for path in dirs:
            mode = '3770' if path == box else '2770'
            self.assertIn(f'  [dry-run] install -d -m {mode} -o root -g {GROUP} {path}\n', out)
        # Present, the ACL stays; the directories of the tests are not root's: corrected; the
        # box of before #685, 2770, becomes sticky.
        self.shim('getfacl', 'echo "user::rw-"\n'
                             f'echo "user:{FAKE_SUPERVISOR}:r--\t#effective:r--"\necho "other::---"')
        for path in dirs:
            path.mkdir(parents=True)
            path.chmod(0o2770)
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertEqual(out.count(f'  ok: ACL presente: user:{FAKE_SUPERVISOR}:r--\n'), 2)
        self.assertNotIn('setfacl -m u:opsdry-supervisor:r--', out)
        # On the state_dir an entry other than --x is reduced to --x (#573).
        self.assertIn(f'  ATTENZIONE: ACL attuale user:{FAKE_SUPERVISOR}:r--: la riduco a --x\n'
                      f'  [dry-run] setfacl -m u:{FAKE_SUPERVISOR}:--x {state}\n', out)
        for path in dirs:
            mode = '3770' if path == box else '2770'
            self.assertIn(f'  [dry-run] chown root:{GROUP} {path}\n'
                          f'  [dry-run] chmod {mode} {path}\n', out)
        # The mailbox of before, one file per destination, is not changed: the script stops.
        shutil.rmtree(box / 'to-coordinator')
        (box / 'to-coordinator').write_text('a message\n')
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'{box}/to-coordinator non è una directory: la casella di prima va '
                      'spostata (ops/host/migrate.md, "Casella fra i ruoli e sveglia del '
                      'coordinatore (#543)")', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_setup_of_each_role_gives_the_reading_of_the_stream_of_its_project(self):
        # #683: the ACLs on the stream that devloop run already writes: the directory (r-x and the
        # default r-- for the new segments) and each file, r--; present, they stay; wider, they
        # are reduced. Per project: the parameters of the project name its state_dir.
        for role, script, user in (('supervisor', 'setup-supervisor.sh', FAKE_SUPERVISOR),
                                   ('coordinator', 'setup-coordinator.sh', FAKE_COORDINATOR)):
            with self.subTest(role=role):
                state = self.tmp / f'state-{role}'
                stream = state / 'events'
                stream.mkdir(parents=True, mode=0o750)
                for name in ('events.log', 'events.log.1', 'alive', 'id'):
                    (stream / name).write_text('1\n')
                params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                                     AGENT_USER=FAKE_AGENT, STATE_DIR=str(state),
                                     COORDINATOR_OPS_DIR=self.root_copy())
                self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
                done = self.run_script(f'host/{script}', '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertIn(f'  ok: {stream} esiste (750, {ME})\n'
                              f'  [dry-run] setfacl -m u:{user}:r-x\\,d:u:{user}:r-- {stream}\n',
                              out)
                for name in ('alive', 'events.log', 'events.log.1', 'id'):
                    self.assertIn(f'  [dry-run] setfacl -m u:{user}:r-- {stream / name}\n', out)
                self.shim('getfacl', f'for a in "$@"; do last=$a; done\necho "user::rwx"\n'
                                     f'if [ "$last" = {shlex.quote(str(stream))} ]; then\n'
                                     f'  echo "user:{user}:r-x"; echo "default:user:{user}:r--"\n'
                                     f'else echo "user:{user}:rw-"; fi\necho "other::---"')
                done = self.run_script(f'host/{script}', '--dry-run', '--params', str(params))
                out = done.stdout
                self.assertIn(f'  ok: ACL presenti su {stream}: user:{user}:r-x, '
                              f'default:user:{user}:r--\n', out)
                self.assertNotIn(f'r-x\\,d:u:{user}:r-- {stream}', out)
                self.assertEqual(out.count(f'  ATTENZIONE: ACL attuale user:{user}:rw-: la '
                                           'riduco a r--\n'), 4)
                (self.bin / 'getfacl').unlink()
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_supervisor_installs_its_wake_up_and_the_watchdog_of_the_roles(self):
        # #602: the root copy of role-wait.sh, the heartbeats in the mailbox, the template units
        # of the watchdog once per host and, only when the project has the coordinator too, the
        # instance of the project with its user, its ACLs and its timer enabled.
        state = self.home / 'devloop/devloop/.devloop'
        state.mkdir(parents=True)
        overlay = state / 'config.local.toml'
        overlay.write_text('')
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        copy = self.tmp / 'lib/devloop-supervisor'
        systemd = self.tmp / 'systemd'
        units = ('devloop-role-watchdog@.service', 'devloop-role-watchdog@.timer',
                 'devloop-role-watchdog-failed@.service')
        for users in ((FAKE_AGENT, FAKE_SUPERVISOR), (FAKE_AGENT, FAKE_SUPERVISOR,
                                                      FAKE_COORDINATOR)):
            with self.subTest(users=users):
                self.fake_host('classic sudo', users=users)
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertIn(f'  [dry-run] install -d -m 2770 -o root -g {GROUP} '
                              f'{self.tmp}/coordination/heartbeat\n', out)
                for name in ('lib.sh', 'host/role-wait.sh'):
                    self.assertIn(f'[dry-run] install -m 644 -o root -g root {OPS}/{name} '
                                  f'{copy}/{name}\n', out)
                self.assertIn(f'[dry-run] install -m 644 -o root -g root {params} '
                              f'{copy}/params.env\n', out)
                for unit in units:
                    self.assertIn(f'scriverebbe {systemd}/{unit} (mode 644, proprietario root)',
                                  out)
                self.assertIn(f'  bash {copy}/host/role-wait.sh --role supervisor\n', out)
                self.assertNotRegex(out, r'@[A-Z_]+@')
        # Without the coordinator of the project (the last run had its user, not the overlay's
        # declaration) nor the supervisor turned on: no instance.
        self.assertIn('  ok: il progetto non ha ancora ruoli da sorvegliare (né [roles.supervisor] '
                      'come tabella né il coordinatore con il suo utente): l\'istanza '
                      "devloop-role-watchdog@_default si prepara quando c'è uno dei due", out)
        self.assertNotIn(FAKE_WATCHDOG, out)
        self.assertNotIn('systemctl enable --now devloop-role-watchdog', out)
        # #707: the cleanup of done/ of the mailboxes runs from the supervisor's copy, the
        # project having no coordinator; with the coordinator, from the coordinator's.
        prune = systemd / 'devloop-mailbox-prune@_default.service.d/project.conf'
        for unit in ('devloop-mailbox-prune@.service', 'devloop-mailbox-prune@.timer'):
            self.assertIn(f'scriverebbe {systemd}/{unit} (mode 644, proprietario root)', out)
        self.assertIn(f'scriverebbe {prune} (mode 644, proprietario root)', out)
        self.assertIn(f'    | ExecStart=/usr/bin/bash {copy}/host/mailbox.sh --params '
                      f'{copy}/params.env prune\n', out)
        self.assertIn(f'    | ReadWritePaths={self.tmp}/coordination\n', out)
        self.assertIn('  [dry-run] systemctl enable --now devloop-mailbox-prune@_default.timer\n',
                      out)
        self.assertIn(f'[dry-run] install -m 644 -o root -g root {OPS}/host/mailbox.sh '
                      f'{copy}/host/mailbox.sh\n', out)
        overlay.write_text('[roles.coordinator]\nname = "codex-coordinator"\nkind = "codex"\n')
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertIn('  ok: il progetto ha il coordinatore: devloop-mailbox-prune@_default gira '
                      'dalla sua copia (setup-coordinator.sh)\n', out)
        self.assertNotIn(f'scriverebbe {prune}', out)
        self.assertIn('[dry-run] useradd --system --user-group --no-create-home --home-dir / '
                      f'--shell /usr/sbin/nologin {FAKE_WATCHDOG}\n', out)
        box = self.tmp / 'coordination'
        # #744: in to-operator/ too, where the watchdog writes its notice to the operator.
        for path, perms in ((box, '--x'), (box / 'heartbeat', '--x'),
                            (box / 'to-coordinator', '-wx'), (box / 'to-supervisor', '-wx'),
                            (box / 'to-operator', '-wx')):
            # The directories do not exist in the dry run: the script says to run it again.
            self.assertIn(f'  ATTENZIONE: {path} non esiste o è un link: crearlo, poi rieseguire '
                          'questo script\n', out)
        self.assertNotIn(f'usermod -aG {GROUP} {FAKE_WATCHDOG}', out)
        # With the watchdog, the unit of root that passes its notice to devloop notify (#744).
        self.assertIn(f'scriverebbe {systemd}/devloop-role-watchdog-notify@.service (mode 644, '
                      'proprietario root)', out)
        self.assertIn(f'    | ExecStart={self.tmp}/bin-root/devloop --project %i watchdog alarm '
                      '%S/devloop-role-watchdog/%i\n', out)
        watchdog = self.tmp / 'lib/devloop-role-watchdog'
        for name in ('lib.sh', 'host/role-watchdog.sh'):
            self.assertIn(f'[dry-run] install -m 644 -o root -g root {OPS}/{name} '
                          f'{watchdog}/{name}\n', out)
        for unit in ('devloop-role-watchdog@_default', 'devloop-role-watchdog-failed@_default'):
            self.assertIn(f'scriverebbe {systemd}/{unit}.service.d/project.conf (mode 644', out)
        for line in (f'User={FAKE_WATCHDOG}', f'ReadWritePaths={box}',
                     f'ExecStart=/usr/bin/bash {watchdog}/host/role-watchdog.sh --params '
                     f'{watchdog}/params.env'):
            self.assertIn(f'    | {line}\n', out)
        self.assertIn('  [dry-run] systemctl daemon-reload\n'
                      '  [dry-run] systemctl enable --now devloop-role-watchdog@_default.timer\n',
                      out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_supervisor_installs_the_monitors_of_the_supervisor_alone(self):
        # #751, R1-1: with [roles.supervisor] alone in the overlay, without the coordinator's app
        # nor its user, setup-supervisor.sh prepares the watchdog and the sentinel of the project
        # and publishes the roles turned on; an instance already installed is updated even when
        # no role is turned on any more, so that no copy of before remains.
        state = self.home / 'devloop/devloop/.devloop'
        state.mkdir(parents=True)
        overlay = state / 'config.local.toml'
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, SENTINEL_USER=FAKE_SENTINEL)
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        systemd = self.tmp / 'systemd'
        watchdog = self.tmp / 'lib/devloop-role-watchdog'
        dropin = systemd / 'devloop-role-watchdog@_default.service.d/project.conf'
        for body, flags in (('[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n',
                             'supervisor=on coordinator=off'),
                            ('', 'supervisor=off coordinator=off')):
            with self.subTest(flags=flags):
                overlay.write_text(body)
                if not body:
                    # The instance of before, which the setup updates.
                    dropin.parent.mkdir(parents=True)
                    dropin.write_text('[Service]\n')
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertNotIn('non ha ancora ruoli da sorvegliare', out)
                self.assertIn(f'[dry-run] scriverebbe {state}/events/roles (mode 640, '
                              f'proprietario {ME}): {flags}\n', out)
                for name in ('lib.sh', 'host/role-watchdog.sh', 'host/role-sentinel.sh'):
                    self.assertIn(f'[dry-run] install -m 644 -o root -g root {OPS}/{name} '
                                  f'{watchdog}/{name}\n', out)
                for user in (FAKE_WATCHDOG, FAKE_SENTINEL):
                    self.assertIn('[dry-run] useradd --system --user-group --no-create-home '
                                  f'--home-dir / --shell /usr/sbin/nologin {user}\n', out)
                self.assertIn(f'scriverebbe {dropin} (mode 644', out)
                self.assertIn('[dry-run] systemctl enable --now '
                              'devloop-role-watchdog@_default.timer\n', out)
                self.assertIn('[dry-run] systemctl enable --now '
                              'devloop-role-sentinel@_default.service\n', out)
                # Without the coordinator, the cleanup of done/ from the supervisor's copy.
                self.assertIn(f'    | ExecStart=/usr/bin/bash {self.tmp}/lib/devloop-supervisor/'
                              'host/mailbox.sh --params ', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_coordinator_gives_the_coordinator_the_reading_of_the_overlay(self):
        # #554: the overlay is the operator's, 600: the coordinator reads it through an ACL
        # u:coordinator:r--, which the script adds only when it is missing, and reduces to r--
        # when it is more. The project file is not touched: coordinator-token.py does not read it.
        state = self.home / 'devloop/devloop/.devloop'
        state.mkdir(parents=True)
        overlay = state / 'config.local.toml'
        overlay.write_text('repo = "brushtyler/devloop"\n')
        overlay.chmod(0o600)
        (state / 'project.toml').write_text('')
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, COORDINATOR_OPS_DIR=self.root_copy())
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        give = f'  [dry-run] setfacl -m u:{FAKE_COORDINATOR}:r-- {overlay}\n'
        for entry, expected in (
                ('', give),
                (f'user:{FAKE_COORDINATOR}:r--',
                 f'  ok: ACL presente: user:{FAKE_COORDINATOR}:r--\n'),
                (f'user:{FAKE_COORDINATOR}:r--\\t#effective:r--',
                 f'  ok: ACL presente: user:{FAKE_COORDINATOR}:r--\n'),
                (f'user:{FAKE_COORDINATOR}:rw-',
                 f'  ATTENZIONE: ACL attuale user:{FAKE_COORDINATOR}:rw-: la riduco a r--\n'
                 + give)):
            with self.subTest(entry=entry):
                self.shim('getfacl', f'for a in "$@"; do last=$a; done\necho "user::rw-"\n'
                                     f'if [ "$last" = "{overlay}" ] && [ -n "{entry}" ]; then '
                                     f'printf "%b\\n" "{entry}"; fi\necho "other::---"')
                done = self.run_script('host/setup-coordinator.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertIn(f"==> Lettura dell'overlay: ACL u:{FAKE_COORDINATOR}:r-- su "
                              f'{overlay}\n' + expected, out)
                # #573: the state_dir is 750, and the coordinator traverses it to the overlay.
                self.assertIn(f'==> Accesso allo state_dir: ACL u:{FAKE_COORDINATOR}:--x su '
                              f'{state}\n'
                              f'  [dry-run] setfacl -m u:{FAKE_COORDINATOR}:--x {state}\n', out)
                self.assertEqual(out.count(f'u:{FAKE_COORDINATOR}:r-- {overlay}'),
                                 1 if give in expected else 0)
                self.assertNotIn('project.toml', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_coordinator_of_a_project_has_its_sudoers_and_its_copy(self):
        # The sudoers and the copy are those of the test (#566): their defaults of PROJECT are
        # checked by test_a_project_gets_the_paths_of_its_name.
        copy = self.root_copy()
        params = self.project_params(COORDINATOR_OPS_DIR=copy)
        done = self.run_script('host/setup-coordinator.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-coordinator-widget (mode 440',
                      out)
        self.assertIn(f'install -d -m 755 -o root -g root {copy}\n', out)
        self.assertIn('    /usr/bin/journalctl --no-pager -n 200 -u devloop@widget, \\\n', out)
        self.assertIn(f'    /usr/bin/bash {copy}/host/check-host.sh --read-only\n', out)
        # #643: the key_dir of its app (#549) is the set's, ~/.ghapps of its user.
        self.assertIn(f'-o {FAKE_COORDINATOR} -g {FAKE_COORDINATOR} '
                      f'{self.home}/coordinator/.ghapps\n', out)
        self.assertIn(f'copiare la chiave di acme-devloop-coordinator in '
                      f'{self.home}/coordinator/.ghapps ', out)
        # Not [apps] key_dir of the overlay, devloop's: the token is minted with its key_dir,
        # from the state_dir of the project, which it reaches through the project's home.
        self.assertIn(f'[dry-run] setfacl -m u:{FAKE_COORDINATOR}:--x '
                      f'{self.home}/devloop-widget\n', out)
        self.assertIn(f'  DEVLOOP_APP_KEY_DIR={self.home}/coordinator/.ghapps python3 '
                      f'scripts/coordinator-token.py --state-dir '
                      f'{self.home}/devloop-widget/widget/.devloop -- <comando>\n', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_coordinator_has_a_user_of_its_own_and_a_copy_out_of_reach(self):
        # #530: its user has no other role's privileges, and what it runs as root lies out of
        # the homes and of state_dir.
        for overrides, message in (
                ({'COORDINATOR_USER': 'supervisor'},
                 'COORDINATOR_USER deve essere diverso da SUPERVISOR_USER'),
                ({'COORDINATOR_USER': 'devloop'},
                 'COORDINATOR_USER deve essere diverso da DEVLOOP_USER'),
                ({'COORDINATOR_USER': 'devloop-agent'},
                 'COORDINATOR_USER deve essere diverso da AGENT_USER'),
                ({'COORDINATOR_OPS_DIR': str(self.home / 'devloop/ops')},
                 'COORDINATOR_OPS_DIR non può stare dentro né contenere'),
                ({'COORDINATOR_OPS_DIR': str(self.home / 'coordinator/ops')},
                 'COORDINATOR_OPS_DIR non può stare dentro né contenere'),
                ({'COORDINATOR_OPS_DIR': '/opt/../tmp/x'}, 'COORDINATOR_OPS_DIR deve essere'),
                ({'COORDINATOR_SUDOERS_FILE': str(self.tmp / 'sudoers.d/coordinator.conf')},
                 "il nome di COORDINATOR_SUDOERS_FILE non può contenere '.'")):
            with self.subTest(overrides=overrides):
                for script in ('host/setup-coordinator.sh', 'host/check-host.sh'):
                    done = self.run_script(script, '--dry-run', '--params',
                                           str(self.params(**overrides)))
                    self.assertNotEqual(done.returncode, 0, script)
                    self.assertIn(message, done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_coordinator_refuses_a_copy_another_user_can_replace(self):
        # #530, R1-1: under a directory others can write (or not root's, or a link), its user
        # would rename the copy and put its own script there, which its sudoers runs as root.
        # setup-coordinator.sh stops before the user, the copy and the sudoers.
        shared = self.tmp / 'shared'
        shared.mkdir()
        shared.chmod(0o777)
        (shared / 'ops').mkdir()
        (shared / 'ops').chmod(0o555)
        self.addCleanup((shared / 'ops').chmod, 0o755)
        # The links lead under the temporary directory: what they lead to is not read (#566).
        (self.tmp / 'lib-target').mkdir()
        (self.tmp / 'link').symlink_to(self.tmp / 'lib-target')
        (self.tmp / 'copy-link').symlink_to(self.tmp / 'lib-target')
        for path, message in (
                (shared / 'ops', f'{shared} è 777 {ME}: COORDINATOR_OPS_DIR deve stare sotto '
                                 'directory di root non scrivibili dal gruppo né dagli altri; '
                                 'niente installato'),
                # Not root's, even if no other can write it.
                (self.tmp / 'lib/devloop-coordinator', f'{self.tmp} è 700 {ME}: '),
                (self.tmp / 'link/devloop-coordinator', f'{self.tmp}/link è un link'),
                (self.tmp / 'copy-link', f'{self.tmp}/copy-link è un link')):
            with self.subTest(path=path):
                params = self.params(COORDINATOR_OPS_DIR=str(path))
                done = self.run_script('host/setup-coordinator.sh', '--dry-run', '--params',
                                       str(params))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(message, done.stderr)
                self.assertNotIn('useradd', done.stdout)
                self.assertNotIn('install', done.stdout)
                self.assertNotIn('sudoers del coordinatore', done.stdout)
                self.assertNotIn('check-host.sh --read-only', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_sudoers_of_the_coordinator_gives_the_role_of_its_project(self):
        # #629: the coordinator is the project's, like the supervisor: the sudoers of the
        # coordinator of another project makes its user that project's coordinator, and its
        # devloop user that project's devloop user. This installation's own sudoers does not.
        sudoers = self.tmp / 'sudoers.d'
        sudoers.mkdir()
        for name, user in (('devloop-coordinator', 'opsdry-nouser'),
                           ('devloop-coordinator-gadget', 'devloop-gadget')):
            (sudoers / name).write_text(f'Defaults>{user} always_set_home\n\n'
                                        f'coordinator ALL=({user}) NOPASSWD: \\\n'
                                        '    /usr/bin/true\n\n'
                                        'coordinator ALL=(root) NOPASSWD: \\\n'
                                        '    /usr/bin/true\n')
        params = self.params(DEVLOOP_USER='opsdry-nouser', COORDINATOR_USER='coordinator',
                             COORDINATOR_OPS_DIR=self.root_copy())
        # #643: the coordinator of another project is this project's only if the two belong to
        # the same set of apps. Here this project has the coordinator, and the other overlay
        # does not declare [apps.coordinator]: the check stops, but a dry run, or a script that
        # does not touch the users of the roles, only warns.
        overlay = Path(self.resolved(params, 'STATE_PATH')['STATE_PATH']) / 'config.local.toml'
        overlay.parent.mkdir(parents=True, exist_ok=True)
        overlay.write_text('[apps.coordinator]\napp_id = 12\nslug = "x-coordinator"\n')
        shared = ("COORDINATOR_USER 'coordinator' è già l'utente coordinator di un'altra "
                  f"installazione di devloop dell'host ({sudoers}/devloop-coordinator-gadget)")
        done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f'{shared}: si condivide solo fra progetti dello stesso insieme di app, '
                      "con lo stesso app_id in [apps.coordinator] dei due overlay (#643), e uno "
                      'dei due non lo dichiara', done.stderr)
        for script in ('host/setup-devloop.sh', 'host/setup-coordinator.sh'):
            with self.subTest(script=script):
                done = self.run_script(script, '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'ATTENZIONE: {shared}: si condivide solo se i due overlay '
                              'dichiarano lo stesso app_id in [apps.coordinator] (#643)',
                              done.stdout)
        # A coordinator of its own is accepted; the devloop user of the other project is not.
        params = self.params(DEVLOOP_USER='opsdry-nouser', COORDINATOR_USER='coordinator-x',
                             COORDINATOR_OPS_DIR=self.root_copy())
        done = self.run_script('host/setup-coordinator.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        params = self.params(DEVLOOP_USER='devloop-gadget', COORDINATOR_USER='coordinator-x',
                             COORDINATOR_OPS_DIR=self.root_copy())
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("DEVLOOP_USER 'devloop-gadget' è già l'utente devloop di un'altra "
                      f"installazione di devloop dell'host ({sudoers}/devloop-coordinator-gadget)",
                      done.stderr)
        # A sudoers of a supervisor with the same rule gives the role of supervisor (R1-1).
        (sudoers / 'devloop-supervisor-gadget').write_text(
            'coordinator-x ALL=(devloop-gadget) NOPASSWD: \\\n    /usr/bin/true\n')
        params = self.params(DEVLOOP_USER='opsdry-nouser', COORDINATOR_USER='coordinator-x',
                             COORDINATOR_OPS_DIR=self.root_copy())
        done = self.run_script('host/setup-coordinator.sh', '--dry-run', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("COORDINATOR_USER 'coordinator-x' è già l'utente supervisor di un'altra "
                      'installazione', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_users_of_the_roles_are_shared_only_within_a_set_of_apps(self):
        # #643 (S1): supervisor and coordinator have one user per set of apps. The user of the
        # role of another project of the host is accepted only in the same role and with the
        # same app_id of the role's app in the two overlays; another app_id stops every script,
        # dry runs included.
        sudoers = self.tmp / 'sudoers.d'
        sudoers.mkdir()
        (sudoers / 'devloop-supervisor-gadget').write_text(
            'supervisor-acme ALL=(devloop-gadget) NOPASSWD: \\\n    /usr/bin/true\n')
        (sudoers / 'devloop-coordinator-gadget').write_text(
            'coordinator-acme ALL=(devloop-gadget) NOPASSWD: \\\n    /usr/bin/true\n')
        gadget = self.tmp / 'state-gadget'
        gadget.mkdir()
        dropin = self.tmp / 'systemd/devloop@gadget.service.d/project.conf'
        dropin.parent.mkdir(parents=True)
        dropin.write_text('[Service]\nUser=devloop-gadget\nGroup=devloop-gadget\n'
                          f'StandardOutput=append:{gadget}/run.log\n')
        state = self.home / 'devloop/widget/.devloop'
        state.mkdir(parents=True)

        def apps(supervisor, coordinator):
            return (f'[apps.supervisor]\napp_id = {supervisor}\nslug = "acme-supervisor"\n\n'
                    f'[apps.coordinator]\napp_id = {coordinator}\nslug = "acme-coordinator"\n')

        (gadget / 'config.local.toml').write_text(apps(11, 12))
        params = self.params(APP_PREFIX='acme-', SUPERVISOR_USER='', COORDINATOR_USER='',
                             PROJECT='widget', REPO='acme/widget',
                             COORDINATOR_OPS_DIR=self.root_copy(),
                             SERVICE_NAME='', SUDOERS_FILE=str(sudoers / 'devloop-supervisor-w'),
                             AGENT_SUDOERS_FILE=str(sudoers / 'devloop-agent-w'),
                             COORDINATOR_SUDOERS_FILE=str(sudoers / 'devloop-coordinator-w'))
        # The default users are the set's: APP_SET is APP_PREFIX without its last '-'.
        self.assertEqual(self.resolved(params, 'SUPERVISOR_USER', 'COORDINATOR_USER',
                                       'SUPERVISOR_KEY_DIR', 'COORDINATION_GROUP'),
                         {'SUPERVISOR_USER': 'supervisor-acme',
                          'COORDINATOR_USER': 'coordinator-acme',
                          'SUPERVISOR_KEY_DIR': f'{self.home}/supervisor/.ghapps',
                          'COORDINATION_GROUP': GROUP})
        # The same set: accepted, by every script.
        (state / 'config.local.toml').write_text(apps(11, 12))
        for script in ('host/setup-supervisor.sh', 'host/setup-coordinator.sh'):
            with self.subTest(script=script):
                done = self.run_script(script, '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn('è già l\'utente', done.stdout + done.stderr)
        # Another set, for one role: refused, even in a dry run, naming the two app_ids.
        for overlay, role, var, ids in ((apps(21, 12), 'supervisor', 'SUPERVISOR_USER', (11, 21)),
                                        (apps(11, 22), 'coordinator', 'COORDINATOR_USER',
                                         (12, 22))):
            with self.subTest(role=role):
                (state / 'config.local.toml').write_text(overlay)
                done = self.run_script(f'host/setup-{role}.sh', '--dry-run', '--params',
                                       str(params))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"{var} '{role}-acme' è già l'utente {role} di un'altra "
                              "installazione di devloop dell'host "
                              f"({sudoers}/devloop-{role}-gadget), di un altro insieme di app: "
                              f'app_id {ids[0]} in [apps.{role}] del suo overlay, {ids[1]} in '
                              'quello di questo progetto', done.stderr)
        # A user of a role is never shared in another role, whatever the set.
        (state / 'config.local.toml').write_text(apps(11, 12))
        params = self.params(APP_PREFIX='acme-', SUPERVISOR_USER='coordinator-acme',
                             COORDINATOR_USER='coordinator-x', PROJECT='widget',
                             REPO='acme/widget', SERVICE_NAME='',
                             SUDOERS_FILE=str(sudoers / 'devloop-supervisor-w'),
                             AGENT_SUDOERS_FILE=str(sudoers / 'devloop-agent-w'),
                             COORDINATOR_SUDOERS_FILE=str(sudoers / 'devloop-coordinator-w'))
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("SUPERVISOR_USER 'coordinator-acme' è già l'utente coordinator di un'altra "
                      'installazione', done.stderr)
        self.assertIn('si condividono solo nello stesso ruolo', done.stderr)
        # A name of the set that does not fit a user is refused, with the parameter to write.
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(
            self.project_params(APP_PREFIX='a-very-long-prefix-of-apps-')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('APP_SET, il nome dell\'insieme di app', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_project_without_the_coordinator_shares_a_set_with_one_that_has_it(self):
        # #643, R1-2: in a set where another project has the coordinator, a project without it
        # resolves the same default COORDINATOR_USER, and gives it nothing: no script stops on
        # it. The check comes back where the coordinator gets its accesses: setup-coordinator.sh
        # and start-role.sh coordinator, even before the overlay declares it.
        sudoers = self.tmp / 'sudoers.d'
        sudoers.mkdir()
        (sudoers / 'devloop-supervisor-gadget').write_text(
            'supervisor-acme ALL=(devloop-gadget) NOPASSWD: \\\n    /usr/bin/true\n')
        (sudoers / 'devloop-coordinator-gadget').write_text(
            'coordinator-acme ALL=(devloop-gadget) NOPASSWD: \\\n    /usr/bin/true\n')
        gadget = self.tmp / 'state-gadget'
        gadget.mkdir()
        dropin = self.tmp / 'systemd/devloop@gadget.service.d/project.conf'
        dropin.parent.mkdir(parents=True)
        dropin.write_text('[Service]\nUser=devloop-gadget\nGroup=devloop-gadget\n'
                          f'StandardOutput=append:{gadget}/run.log\n')
        (gadget / 'config.local.toml').write_text(
            '[apps.supervisor]\napp_id = 11\nslug = "acme-supervisor"\n\n'
            '[apps.coordinator]\napp_id = 12\nslug = "acme-coordinator"\n')
        state = self.home / 'devloop/widget/.devloop'
        state.mkdir(parents=True)
        (state / 'config.local.toml').write_text(
            '[apps.supervisor]\napp_id = 11\nslug = "acme-supervisor"\n')
        params = self.params(APP_PREFIX='acme-', SUPERVISOR_USER='', COORDINATOR_USER='',
                             PROJECT='widget', REPO='acme/widget',
                             COORDINATOR_OPS_DIR=self.root_copy(),
                             SERVICE_NAME='', SUDOERS_FILE=str(sudoers / 'devloop-supervisor-w'),
                             AGENT_SUDOERS_FILE=str(sudoers / 'devloop-agent-w'),
                             COORDINATOR_SUDOERS_FILE=str(sudoers / 'devloop-coordinator-w'))
        self.assertEqual(self.resolved(params, 'COORDINATOR_USER'),
                         {'COORDINATOR_USER': 'coordinator-acme'})
        shared = "COORDINATOR_USER 'coordinator-acme' è già l'utente coordinator"
        # Not even a warning; without --dry-run the check stops where it applies.
        self.fake_host('classic sudo')
        for script, args in (('host/check-host.sh', ('--dry-run',)),
                             ('host/setup-supervisor.sh', ()),
                             ('host/start-role.sh', ('supervisor',))):
            with self.subTest(script=script):
                done = self.run_script(script, *args, '--params', str(params))
                self.assertNotIn(shared, done.stdout + done.stderr)
        for script, args in (('host/setup-coordinator.sh', ()),
                             ('host/start-role.sh', ('coordinator',))):
            with self.subTest(script=script):
                done = self.run_script(script, *args, '--params', str(params))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f'{shared} di un\'altra installazione di devloop dell\'host '
                              f'({sudoers}/devloop-coordinator-gadget): si condivide solo fra '
                              'progetti dello stesso insieme di app', done.stderr)
        # Declared, with the app of the set: accepted by the scripts of the coordinator too.
        (state / 'config.local.toml').write_text(
            '[apps.supervisor]\napp_id = 11\nslug = "acme-supervisor"\n\n'
            '[apps.coordinator]\napp_id = 12\nslug = "acme-coordinator"\n')
        done = self.run_script('host/setup-coordinator.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(shared, done.stdout + done.stderr)
        # Only the reads of check-host.sh on the service.
        self.assertEqual([c for c in self.mutating_calls()
                          if not c.startswith(('systemctl is-', 'systemctl show '))], [])

    def test_setup_agent_user_dry_run_prints_the_user_the_acls_and_the_sudoers(self):
        # #415: the agent user traverses the home of devloop and state_dir, writes only in the
        # worktrees and in the directories of its turns and tests, never in .git, and has no
        # access to any other entry of state_dir.
        devloop = self.home / 'devloop'
        state = devloop / 'devloop/.devloop'
        (state / 'logs').mkdir(parents=True)
        (state / 'turn-journal.jsonl').write_text('')
        (state / 'config.local.toml').write_text('[merge]\nmode = "off"\n')
        git_worktrees = devloop / 'devloop/.git/worktrees'
        git_worktrees.mkdir(parents=True)
        # The ACL an earlier version gave the agent user on .git/worktrees, nothing elsewhere.
        self.shim('getfacl', f'for a in "$@"; do last=$a; done\n'
                             f'if [ "$last" = "{git_worktrees}" ]; then '
                             f'echo "default:user:opsdry-noagent:rwx"; fi')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        before = self.tree()
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        agent = self.home / 'agent'
        self.assertIn(f'[dry-run] useradd --create-home --home-dir {agent} --shell /bin/bash '
                      'opsdry-noagent', out)
        # #438: the home root's and sticky, ~/.local root's; #517: the directories of the CLIs
        # root's, of the agent user's group and sticky, as the home; the sessions the agent
        # user's.
        self.assertIn(f'[dry-run] install -d -m 1770 -o root -g opsdry-noagent {agent}\n', out)
        for name in agentuser.CLI_DIRS:
            self.assertIn(f'[dry-run] install -d -m 1770 -o root -g opsdry-noagent '
                          f'{agent}/{name}\n', out)
        for name in ('.local', '.local/bin'):
            self.assertIn(f'[dry-run] install -d -m 755 -o root -g opsdry-noagent '
                          f'{agent}/{name}\n', out)
        self.assertNotIn(f'-m 755 -o root -g root {agent}/.claude\n', out)
        # #517: each sealed entry that does not exist is a placeholder of root: a file when
        # its name has a suffix ({} for a JSON file), a directory otherwise.
        for name in agentuser.CLI_SEALED[:-1]:  # .local: created above
            if name.endswith('.json'):
                line = f'install -m 644 -o root -g opsdry-noagent {OPS}/host/placeholder.json'
            elif agentuser.placeholder_is_file(name):
                line = 'install -m 644 -o root -g opsdry-noagent /dev/null'
            else:
                line = 'install -d -m 755 -o root -g opsdry-noagent'
            self.assertIn(f'[dry-run] {line} {agent}/{name}\n', out)
        self.assertEqual(json.loads((OPS / 'host/placeholder.json').read_text()), {})
        self.assertIn(f'[dry-run] install -d -m 750 -o opsdry-noagent -g opsdry-noagent '
                      f'{agent}/.claude/projects', out)
        self.assertIn(f'scriverebbe {agent}/.claude/settings.json (mode 644, proprietario root)',
                      out)
        self.assertNotIn('Directory delle CLI aperte', out)
        self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:--x {devloop}\n', out)
        # `run` prints each argument as printf %q does: a comma is escaped.
        self.assertIn(f'[dry-run] setfacl -m u:{ME}:r-x\\,d:u:{ME}:r-x\\,d:u:opsdry-noagent:rwx '
                      f'{agent}/.claude/projects', out)
        self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:--x\\,d:u:opsdry-noagent:--- '
                      f'{state}\n', out)
        # The agent user enters the directories that hold the worktrees and the directories of
        # the turns and of the tests without writing them (1/codex/R1-2), and writes in what
        # is created there; the shared directory and the schemas are read-only.
        container = f'u:opsdry-noagent:r-x\\,d:u:opsdry-noagent:rwx\\,d:u:{ME}:rwx'
        shared = state / 'agent-shared'
        for path in (state / 'worktrees', shared / 'turns', shared / 'tmp'):
            self.assertIn(f'[dry-run] setfacl -m {container} {path}\n', out)
        for path in (shared, shared / 'schemas'):
            self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:r-x\\,d:u:opsdry-noagent:r-x '
                          f'{path}\n', out)
        self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:rwx\\,d:u:opsdry-noagent:rwx'
                      f'\\,d:u:{ME}:rwx {shared}/gh-config\n', out)
        # Write access to an existing directory of devloop: the empty gh config only.
        self.assertEqual(re.findall(r'setfacl -m u:opsdry-noagent:rwx\S* (\S+)', out),
                         [f'{shared}/gh-config'])
        # The git metadata: the ACL of an earlier version is removed (1/codex/R1-1).
        self.assertIn(f'[dry-run] setfacl -R -b {git_worktrees}\n', out)
        for name in ('logs', 'turn-journal.jsonl', 'config.local.toml'):
            self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:--- {state / name}\n', out)
        self.assertNotIn(f'u:opsdry-noagent:--- {state / "worktrees"}', out)
        self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-agent (mode 440', out)
        self.assertIn(f'    | {ME} ALL=(opsdry-noagent) NOPASSWD:SETENV: \\', out)
        self.assertIn(f'    |     {agent}/.local/bin/claude, \\', out)
        self.assertIn('da fare a mano: con --unseal, installare claude come opsdry-noagent', out)
        self.assertIn('da fare a mano: impostare [agent_user] name = "opsdry-noagent"', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_agent_user_seals_the_root_of_the_home(self):
        # #792 (ADR 0011, D6): the files of the shell and of start-up become root's, with a
        # placeholder of their type where missing; an entry not in the lists is reported, not
        # removed.
        agent = self.home / 'agent'
        agent.mkdir(parents=True)
        (agent / '.bashrc').write_text('# skel\n')
        (agent / '.claude.json').write_text('{}\n')
        (agent / '.cache').mkdir()
        (agent / '.zsh_plugins').mkdir()
        (agent / '.npm').write_text('not a directory\n')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {agent}/.bashrc\n', out)
        self.assertIn(f'[dry-run] chmod -R g+rX\\,go-w {agent}/.bashrc\n', out)
        self.assertNotIn(f'/dev/null {agent}/.bashrc\n', out)
        for name, kind in agent_home_sealed():
            if name == '.bashrc':
                continue
            line = ('install -m 644 -o root -g opsdry-noagent /dev/null' if kind == 'f'
                    else 'install -d -m 755 -o root -g opsdry-noagent')
            self.assertIn(f'[dry-run] {line} {agent}/{name}\n', out)
        # Dotted names without a suffix are files all the same: the type is the list's.
        self.assertIn(f'/dev/null {agent}/.profile\n', out)
        self.assertIn(f'install -d -m 755 -o root -g opsdry-noagent {agent}/.config\n', out)
        step = '==> Voci della radice di'
        section = out[out.index(step):out.index('\n==> ', out.index(step) + 1)]
        self.assertIn(f'da fare a mano: {agent}/.zsh_plugins non è nella lista '
                      'AGENT_HOME_ALLOWED', section)
        self.assertIn(f'da fare a mano: {agent}/.npm è di tipo f, che la lista '
                      'AGENT_HOME_ALLOWED non ammette per quel nome', section)
        command = next(line for line in section.splitlines() if 'rm -rf --' in line)
        self.assertIn(': sudo -u opsdry-noagent rm -rf -- ', command)
        self.assertEqual(sorted(command.split(' rm -rf -- ')[1].split()),
                         [f'{agent}/.npm', f'{agent}/.zsh_plugins'])
        section = section.replace(command, '')
        for name in ('.claude.json', '.cache', '.bashrc', '.claude ', '.local'):
            self.assertNotIn(f'{agent}/{name}', section)
        self.assertTrue((agent / '.zsh_plugins').exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_denies_cron_and_at_and_the_linger(self):
        # #792 (ADR 0011, D7): the agent user in cron.deny, created if missing, and in at.deny
        # when it exists (without either file at admits root only); a cron.allow or at.allow
        # that names it, and its jobs in the queues, are reported; the linger is turned off.
        etc = self.host_root / 'etc'
        etc.mkdir(parents=True)
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')

        def section():
            done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                                   str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            step = '==> cron, at e linger di opsdry-noagent (ADR 0011, D7, #792)\n'
            return out[out.index(step):out.index('\n==> ', out.index(step) + 1)]
        out = section()
        deny = etc / 'cron.deny'
        self.assertIn(f'  [dry-run] install -m 644 -o root -g root /dev/null {deny}\n', out)
        self.assertRegex(out, rf'  \[dry-run\] sh -c .+ _ opsdry-noagent {re.escape(str(deny))}\n')
        self.assertIn('  ok: né /etc/at.allow né /etc/at.deny: at ammette solo root\n', out)
        self.assertIn('  ok: nessun lavoro di opsdry-noagent nelle code di cron e at\n', out)
        self.assertIn('  ok: opsdry-noagent senza linger\n', out)
        # Already in cron.deny; at.deny without it, which gets it without being created.
        deny.write_text('daemon\nopsdry-noagent\n')
        (etc / 'at.deny').write_text('daemon')
        out = section()
        self.assertIn('  ok: /etc/cron.deny nomina opsdry-noagent\n', out)
        self.assertNotIn('install -m 644', out)
        self.assertRegex(out, rf'  \[dry-run\] sh -c .+ _ opsdry-noagent '
                              rf'{re.escape(str(etc / "at.deny"))}\n')
        # The command, run, adds the user on a line of its own, even after a last line without
        # a newline.
        line = next(line for line in out.splitlines() if ' sh -c ' in line)
        subprocess.run(shlex.split(line.split('[dry-run] ', 1)[1]), check=True)
        self.assertEqual((etc / 'at.deny').read_text(), 'daemon\nopsdry-noagent\n')
        out = section()
        self.assertIn('  ok: /etc/at.deny nomina opsdry-noagent\n', out)
        self.assertNotIn('sh -c', out)
        # 1/codex-reviewer/R1-1: a line with the name between spaces or tabs does not deny it
        # for cron and at, which compare the whole line: the script adds a line that does.
        (etc / 'at.deny').write_text(' opsdry-noagent \n\topsdry-noagent\n')
        out = section()
        self.assertNotIn('ok: /etc/at.deny nomina', out)
        line = next(line for line in out.splitlines() if ' sh -c ' in line)
        subprocess.run(shlex.split(line.split('[dry-run] ', 1)[1]), check=True)
        self.assertEqual((etc / 'at.deny').read_text(),
                         ' opsdry-noagent \n\topsdry-noagent\nopsdry-noagent\n')
        out = section()
        self.assertIn('  ok: /etc/at.deny nomina opsdry-noagent\n', out)
        # The allow files are the operator's.
        (etc / 'cron.allow').write_text('opsdry-noagent\n')
        (etc / 'at.allow').write_text('daemon\n')
        out = section()
        self.assertIn('  da fare a mano: /etc/cron.allow nomina opsdry-noagent: toglierlo a mano, '
                      'perché non possa usare cron\n', out)
        self.assertIn('  ok: /etc/at.allow non nomina opsdry-noagent: non può usare at\n', out)
        self.assertNotIn('sh -c', out)
        # A crontab in the queue and the linger.
        (self.host_root / 'var/spool/cron/crontabs').mkdir(parents=True)
        (self.host_root / 'var/spool/cron/crontabs/opsdry-noagent').write_text('@yearly true\n')
        (self.host_root / 'var/lib/systemd/linger').mkdir(parents=True)
        (self.host_root / 'var/lib/systemd/linger/opsdry-noagent').touch()
        out = section()
        self.assertIn('  da fare a mano: lavori di opsdry-noagent in coda: '
                      '/var/spool/cron/crontabs/opsdry-noagent; toglierli a loop fermo '
                      '(crontab -r -u opsdry-noagent per la crontab, atq e atrm per i lavori di '
                      'at)\n', out)
        self.assertIn('  [dry-run] loginctl disable-linger opsdry-noagent\n', out)
        self.assertTrue((self.host_root / 'var/spool/cron/crontabs/opsdry-noagent').exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_the_shell_knows_the_entries_at_the_root_of_the_home(self):
        # #792: agent_home_entry_known of ops/lib.sh, for setup-agent-user.sh and check-host.sh.
        cases = [('.claude', 'd', 0), ('.local', 'd', 0), ('.bashrc', 'f', 0),
                 ('.bashrc', 'l', 0), ('.config', 'd', 0), ('.claude.json', 'f', 0),
                 ('.claude.json.tmp.42.1', 'f', 0), ('.claude.json.lock', 'd', 0),
                 ('.cache', 'd', 0), ('.npm', 'd', 0), ('.bash_history', 'f', 0),
                 ('.zsh_plugins', 'd', 1), ('.npmrc.bak', 'f', 1), ('.gnupg', 'd', 1),
                 ('.claude.jsonx', 'f', 1), ('.cache', 'f', 2), ('.claude.json', 'l', 2),
                 ('.npm', 'l', 2)]
        for name, kind, expected in cases:
            with self.subTest(name=name, kind=kind):
                done = subprocess.run(
                    [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_home_entry_known "$@"; '
                                 'echo $?', '_', name, kind],
                    capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout.strip(), str(expected))
                # 1/codex-reviewer/R1-2: devloop, before each turn, admits the same entries
                # (the owner of the sealed ones, here root, is checked by both apart).
                problems = agentuser.home_entry_problems('/h', f'{kind}:0:{name}'.encode())
                self.assertEqual(bool(problems), expected != 0, problems)

    def test_the_lists_of_the_home_are_those_of_devloop(self):
        # 1/codex-reviewer/R1-2: the lists of ops/lib.sh, for setup-agent-user.sh and
        # check-host.sh, are those devloop checks before each turn.
        allowed = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; printf "%s\\n" "${{AGENT_HOME_ALLOWED[@]}}"'],
            capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(agent_home_sealed(), list(agentuser.HOME_SEALED))
        self.assertEqual(allowed, [f'{pattern}:{types}'
                                   for pattern, types in agentuser.HOME_ALLOWED])

    def test_setup_agent_user_makes_the_files_of_the_clis_roots(self):
        # #438: what carries instructions, configuration or binaries becomes root's and not
        # writable; the rest (credentials, sessions, caches, logs) stays the agent user's.
        agent = self.home / 'agent'
        for name in ('.claude/CLAUDE.md', '.claude/.credentials.json', '.codex/config.toml',
                     '.local/bin/claude'):
            (agent / name).parent.mkdir(parents=True, exist_ok=True)
            (agent / name).write_text('x\n')
        (agent / '.claude/skills').mkdir()
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        # Root's, of the agent user's group, which reads them but cannot write them.
        for name in ('.claude/CLAUDE.md', '.claude/skills', '.codex/config.toml', '.local'):
            self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {agent}/{name}\n', out)
            self.assertIn(f'[dry-run] chmod -R g+rX\\,go-w {agent}/{name}\n', out)
        # #517: what does not exist becomes a placeholder of root, which the agent user cannot
        # create, rename nor remove in the sticky directories of the CLIs.
        self.assertIn(f'[dry-run] install -m 644 -o root -g opsdry-noagent /dev/null '
                      f'{agent}/.codex/AGENTS.md\n', out)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g opsdry-noagent '
                      f'{agent}/.claude/rules\n', out)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g opsdry-noagent '
                      f'{agent}/.codex/plugins\n', out)
        self.assertNotIn(f'install -m 644 -o root -g opsdry-noagent /dev/null '
                         f'{agent}/.claude/CLAUDE.md', out)  # it exists: sealed as it is
        self.assertNotIn('.credentials.json', out)
        self.assertNotIn(' porta a ', out)
        # --unseal gives the directories of the CLIs back, and says devloop will not start.
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--unseal', '--params',
                               str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        for name in ('.claude', '.codex', '.local'):
            self.assertIn(f'[dry-run] chown -hR opsdry-noagent:opsdry-noagent {agent}/{name}\n',
                          out)
        self.assertNotIn('chown -hR root:root', out)
        self.assertIn('devloop non parte finché non si riesegue lo script senza --unseal', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_leaves_the_local_directory_as_it_left_it(self):
        # #680: a second run without --unseal finds ~/.local and ~/.local/bin as the first left
        # them, root's, of the agent user's group, 755: it changes neither their owner nor their
        # mode. A fake stat and find show them, and what ~/.local holds, so.
        self.fake_host('classic sudo', users=(FAKE_AGENT,))
        agent = self.home / 'agent'
        local = agent / '.local'
        (local / 'bin').mkdir(parents=True)
        paths = '|'.join(shlex.quote(str(p)) for p in (local, local / 'bin'))
        self.shim('stat', f'''if [ "$1" = -c ] && [ $# -eq 3 ]; then
    case "$3" in {paths})
        printf '%s\\n' "$2" | sed 's/%a/755/g; s/%U/root/g; s/%G/{FAKE_AGENT}/g'; exit 0 ;;
    esac
fi
exec {shlex.quote(STAT)} "$@"''')
        # unsealed of the script: nothing in ~/.local that is not root's and of the group, or
        # that the group cannot read.
        find = shutil.which('find') or '/usr/bin/find'
        self.shim('find', f'''case "$1" in {shlex.quote(str(local))}) exit 0 ;; esac
exec {shlex.quote(find)} "$@"''')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'ok: {local}: 755, root:{FAKE_AGENT}', out)
        self.assertIn(f'ok: {local / "bin"}: 755, root:{FAKE_AGENT}', out)
        self.assertIn(f'ok: {local}: di root, leggibile da {FAKE_AGENT}, non scrivibile', out)
        self.assertEqual([line for line in out.splitlines()
                          if re.match(r'\[dry-run\] (chown|chmod|install)\b', line)
                          and str(local) in line], [])

    def test_setup_agent_user_seals_the_configuration_of_agy(self):
        # #517: ~/.gemini/config, 700 of the agent user on the host, holds the plugins agy
        # enables and the MCP servers it loads: it becomes a directory of the CLIs, root's and
        # sticky, with config.json, mcp_config.json and projects root's; .migrated stays.
        agent = self.home / 'agent'
        config_dir = agent / '.gemini/config'
        (config_dir / 'projects').mkdir(parents=True)
        config_dir.chmod(0o700)
        (config_dir / 'config.json').write_text('{"plugins": {"swarm": {"enabled": true}}}\n')
        (config_dir / 'mcp_config.json').write_text('{}\n')
        (config_dir / 'projects/default-cli-project.json').write_text('{}\n')
        (config_dir / '.migrated').write_text('')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'[dry-run] chown root:opsdry-noagent {config_dir}\n', out)
        self.assertIn(f'[dry-run] chmod 1770 {config_dir}\n', out)
        for name in ('config.json', 'mcp_config.json', 'projects'):
            self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {config_dir}/{name}\n', out)
            self.assertIn(f'[dry-run] chmod -R g+rX\\,go-w {config_dir}/{name}\n', out)
        self.assertNotIn(f'{config_dir}/.migrated', out)
        self.assertNotIn(f'{config_dir}/config.json non è nella lista', out)
        # Missing, each one is a placeholder of root.
        for path in (config_dir / 'config.json', config_dir / 'mcp_config.json',
                     config_dir / 'projects/default-cli-project.json'):
            path.unlink()
        (config_dir / 'projects').rmdir()
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for name in ('config.json', 'mcp_config.json'):
            self.assertIn(f'[dry-run] install -m 644 -o root -g opsdry-noagent '
                          f'{OPS}/host/placeholder.json {config_dir}/{name}\n', done.stdout)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g opsdry-noagent '
                      f'{config_dir}/projects\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_turns_the_memories_of_codex_off(self):
        # Request of the operator on PR #523: the sealed ~/.codex/config.toml sets
        # [features] memories = false in so many words; the script adds the line that is
        # missing, and changes none that is there.
        agent = self.home / 'agent'
        config = agent / '.codex/config.toml'
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')

        def written(before):
            if before is None:
                config.unlink(missing_ok=True)
            else:
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(before)
            done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                                   str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            head = f'  [dry-run] scriverebbe {config} (mode '
            if head not in out:
                return out, None
            lines = out.split(head, 1)[1].splitlines()[1:]
            content = ''.join(line[6:] + '\n' for line in
                              itertools.takewhile(lambda l: l.startswith('    | '), lines))
            self.assertEqual(config.read_text() if before is not None else None, before)
            return out, content
        # Missing: the placeholder of root gets the line.
        out, content = written(None)
        self.assertIn(f'[dry-run] install -m 644 -o root -g opsdry-noagent /dev/null {config}\n',
                      out)
        self.assertIn(f'scriverebbe {config} (mode 644, proprietario root):', out)
        self.assertEqual(content, '[features]\nmemories = false\n')
        # Without [features]: a new table at the end.
        out, content = written('model = "gpt-5"\n')
        self.assertEqual(content, 'model = "gpt-5"\n\n[features]\nmemories = false\n')
        # With [features]: the line in it.
        out, content = written('model = "gpt-5"\n[features] # on\nshell_tool = true\n'
                               '[tui]\nx = 1\n')
        self.assertEqual(content, 'model = "gpt-5"\n[features] # on\nmemories = false\n'
                                  'shell_tool = true\n[tui]\nx = 1\n')
        # Already there: nothing to write.
        out, content = written('[features]\nmemories = false\n')
        self.assertIsNone(content)
        self.assertIn(f'ok: {config} imposta [features] memories = false', out)
        # Another value, or a table the line cannot be added to: reported, never changed.
        for before, why in (('[features]\nmemories = true\n', 'imposta [features] memories = true'),
                            ('features = { shell_tool = true }\n',
                             'non imposta [features] memories = false, e la riga non si '
                             'aggiunge da sola')):
            with self.subTest(before=before):
                out, content = written(before)
                self.assertIsNone(content)
                self.assertIn(f'da fare a mano: {config} {why}', out)
        # A link: what it leads to is set by hand.
        config.unlink()
        config.symlink_to(self.tmp / 'elsewhere.toml')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'da fare a mano: {config} è un link: impostare a mano [features] '
                      'memories = false', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_narrows_the_trusted_workspaces_of_agy(self):
        # #572: the sealed settings.json of agy trusts at most the directory of the worktrees
        # of the state_dir; a value already narrower is not touched.
        agent = self.home / 'agent'
        settings = agent / '.gemini/antigravity-cli/settings.json'
        worktrees = self.home / 'devloop/devloop/.devloop/worktrees'
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')

        def written(before):
            if before is None:
                settings.unlink(missing_ok=True)
            else:
                settings.parent.mkdir(parents=True, exist_ok=True)
                settings.write_text(before)
                settings.chmod(0o640)
            done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                                   str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            head = f'  [dry-run] scriverebbe {settings} (mode '
            if head not in out:
                return out, None
            lines = out.split(head, 1)[1].splitlines()[1:]
            content = ''.join(line[6:] + '\n' for line in
                              itertools.takewhile(lambda l: l.startswith('    | '), lines))
            self.assertEqual(settings.read_text() if before is not None else None, before)
            return out, json.loads(content)
        # Wider than the worktrees, as on devloop's host: only the worktrees, the rest kept.
        out, data = written(json.dumps({'model': 'm (high)', 'trustedWorkspaces': [
            '/home/devloop/devloop', '/home/devloop', f'{worktrees}/issue-1']}))
        self.assertIn(f'scriverebbe {settings} (mode 640, proprietario root):', out)
        self.assertEqual(data, {'model': 'm (high)', 'trustedWorkspaces': [str(worktrees)]})
        # Missing, or the placeholder {}: the worktrees.
        for before in (None, '{}\n'):
            with self.subTest(before=before):
                out, data = written(before)
                self.assertEqual(data, {'trustedWorkspaces': [str(worktrees)]})
        # Already narrower: untouched.
        for value in ([str(worktrees)], [f'{worktrees}/issue-1/'], []):
            with self.subTest(value=value):
                out, data = written(json.dumps({'trustedWorkspaces': value}))
                self.assertIsNone(data)
                self.assertIn(f'ok: {settings}: trustedWorkspaces non nomina nulla fuori da '
                              f'{worktrees}', out)
        # Under the worktrees as written, but a link that leads outside the state_dir or to a
        # home: not narrower, so the worktrees take its place.
        worktrees.mkdir(parents=True, exist_ok=True)
        (self.tmp / 'outside').mkdir(exist_ok=True)
        (worktrees / 'outside').symlink_to(self.tmp / 'outside')
        (worktrees / 'home').symlink_to(self.home / 'devloop')
        try:
            for entry in ('outside', 'outside/sub', 'home'):
                with self.subTest(entry=entry):
                    out, data = written(json.dumps({'trustedWorkspaces': [
                        f'{worktrees}/issue-1', f'{worktrees}/{entry}']}))
                    self.assertEqual(data, {'trustedWorkspaces': [str(worktrees)]})
        finally:
            (worktrees / 'outside').unlink()
            (worktrees / 'home').unlink()
        # Not JSON, or not a list of paths: reported, never changed.
        for before, why in (('{', 'non è un JSON valido'),
                            ('{"trustedWorkspaces": "/home"}',
                             'imposta trustedWorkspaces a un valore che non è una lista di '
                             'percorsi')):
            with self.subTest(before=before):
                out, data = written(before)
                self.assertIsNone(data)
                self.assertIn(f'da fare a mano: {settings} {why}', out)
        # A link: what it leads to is set by hand.
        settings.unlink()
        settings.symlink_to(self.tmp / 'elsewhere.json')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'da fare a mano: {settings} è un link: impostare a mano trustedWorkspaces '
                      f'al più a ["{worktrees}"]', done.stdout)
        # --unseal leaves the sealed files alone.
        settings.unlink()
        settings.write_text('{"trustedWorkspaces": ["/home"]}')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--unseal', '--params',
                               str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('trustedWorkspaces', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_reports_the_daemon_codex_leaves_running(self):
        # #572: codex's interactive login leaves `codex app-server` running and entries not in
        # the list; the script reports the processes of the agent user and prints the commands
        # to stop them and to remove the entries, running neither. The list is not widened.
        agent = self.home / 'agent'
        codex = agent / '.codex'
        codex.mkdir(parents=True)
        for name in ('app-server-control', '.tmp'):
            (codex / name).mkdir()
        for name in ('version.json', 'app-server-daemon', 'tui-thread-reference-capabilities'):
            (codex / name).write_text('x\n')
        for name in ('app-server-control', 'app-server-daemon', 'version.json', '.tmp',
                     'tui-thread-reference-capabilities'):
            self.assertNotIn(f'.codex/{name}', [entry for entry, _ in agentuser.CLI_ALLOWED])
        self.shim('pgrep', '[ "$*" = "-l -u opsdry-noagent" ] || exit 2\n'
                           'echo "4242 codex"\necho "4243 node"')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn('da fare a mano: processi attivi di opsdry-noagent: 4242 codex, 4243 node '
                      '(il login di codex lascia acceso il demone codex app-server): fermarli, a '
                      'loop fermo, con: sudo kill 4242 4243; poi togliere le voci segnalate qui '
                      'sotto e rieseguire lo script', out)
        removal = [line for line in out.splitlines() if 'rm -rf --' in line]
        self.assertEqual(len(removal), 1, out)
        self.assertTrue(removal[0].startswith(
            '  da fare a mano: per togliere queste voci come opsdry-noagent, a loop fermo e dopo '
            "aver fermato i suoi processi: sudo -u opsdry-noagent rm -rf -- "), removal[0])
        paths = shlex.split(removal[0].split(' rm -rf -- ', 1)[1])
        self.assertEqual(sorted(paths), sorted(
            f'{codex}/{name}' for name in ('app-server-control', 'app-server-daemon',
                                           'version.json', '.tmp',
                                           'tui-thread-reference-capabilities')))
        # The processes are reported before the entries, which go after the daemon stops.
        self.assertLess(out.index('processi attivi'), out.index(' rm -rf -- '))
        self.assertEqual(self.mutating_calls(), [])
        # No process, no entry: nothing to do.
        self.shim('pgrep', 'exit 1')
        for name in ('app-server-control', '.tmp'):
            (codex / name).rmdir()
        for name in ('version.json', 'app-server-daemon', 'tui-thread-reference-capabilities'):
            (codex / name).unlink()
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('ok: nessun processo di opsdry-noagent attivo', done.stdout)
        self.assertIn('ok: le directory delle CLI contengono solo voci della lista', done.stdout)
        self.assertNotIn('rm -rf', done.stdout)
        # With --unseal the processes are not checked: the logins are still running.
        self.shim('pgrep', 'echo "4242 codex"')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--unseal', '--params',
                               str(params))
        self.assertNotIn('processi attivi', done.stdout)

    def test_setup_agent_user_reports_the_missing_system_skills_of_codex(self):
        # #743: `codex login` does not create ~/.codex/skills/.system, codex creates it at its
        # first real run; once ~/.codex/skills is sealed it cannot. The run without --unseal
        # reports it among the steps by hand, with the command, and does not run codex.
        agent = self.home / 'agent'
        skills = agent / '.codex/skills'
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')

        def run(*args):
            done = self.run_script('host/setup-agent-user.sh', '--dry-run', *args, '--params',
                                   str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return done.stdout
        # Without codex there is nothing to check.
        out = run()
        self.assertIn('ok: codex non è installato: nessuna skill di sistema da controllare', out)
        self.assertNotIn('.system non c\'è', out)
        # codex installed, without .system: a step by hand, with the command.
        (agent / '.local/bin').mkdir(parents=True)
        (agent / '.local/bin/codex').write_text('#!/bin/sh\n')
        (agent / '.local/bin/codex').chmod(0o755)
        skills.mkdir(parents=True)
        out = run()
        command = (f'sudo -iu opsdry-noagent {agent}/.local/bin/codex exec '
                   "--skip-git-repo-check -s read-only 'Reply with OK.'")
        self.assertIn(f'  da fare a mano: {skills}/.system non c\'è: codex crea le sue skill di '
                      'sistema alla prima esecuzione, non al login, e con ~/.codex/skills chiusa '
                      'non può più crearle', out)
        self.assertIn('A loop fermo: rieseguire lo script con --unseal, eseguire codex una volta '
                      f'come opsdry-noagent con: {command}; poi rieseguire lo script senza '
                      '--unseal\n', out)
        # The command runs as written: the user, then codex of its ~/.local/bin.
        self.assertEqual(shlex.split(command)[:4],
                         ['sudo', '-iu', 'opsdry-noagent', f'{agent}/.local/bin/codex'])
        self.assertEqual(self.mutating_calls(), [])
        # With .system: nothing to do.
        (skills / '.system').mkdir()
        out = run()
        self.assertIn(f'ok: {skills}/.system esiste', out)
        self.assertNotIn('.system non c\'è', out)
        # With --unseal it is not checked: codex has yet to run.
        (skills / '.system').rmdir()
        self.assertNotIn('.system', run('--unseal'))

    def test_setup_agent_user_keeps_the_files_of_the_clis_readable(self):
        # #438: a version before wrote settings.json 600, and a CLI may keep a directory 700:
        # once root's, the agent user still reads them, through its group, without writing.
        agent = self.home / 'agent'
        rules = agent / '.claude/rules'
        rules.mkdir(parents=True)
        rules.chmod(0o700)
        (rules / 'style.md').write_text('x\n')
        (rules / 'style.md').chmod(0o600)
        (agent / '.claude/settings.json').write_text('{}\n')
        (agent / '.claude/settings.json').chmod(0o600)
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for path in (rules, agent / '.claude/settings.json'):
            self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {path}\n', done.stdout)
            self.assertIn(f'[dry-run] chmod -R g+rX\\,go-w {path}\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        # The modes the same chmod gives: readable and enterable by the group, never writable.
        subprocess.run(['chmod', '-R', 'g+rX,go-w', str(rules), str(agent / '.claude/settings.json')],
                       check=True)
        self.assertEqual(stat.S_IMODE(rules.stat().st_mode), 0o750)
        self.assertEqual(stat.S_IMODE((rules / 'style.md').stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE((agent / '.claude/settings.json').stat().st_mode), 0o640)

    def test_setup_agent_user_reports_the_links_that_lead_out_of_the_sealed_files(self):
        # #438: chown -h changes a link, not what it leads to; the startup check follows it and
        # refuses a target the agent user can change: setup says to make it root's.
        agent = self.home / 'agent'
        elsewhere = self.tmp / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'config.toml').write_text('x\n')
        (agent / '.codex').mkdir(parents=True)
        (agent / '.codex/config.toml').symlink_to(elsewhere / 'config.toml')
        versions = agent / '.local/share/claude/versions'
        versions.mkdir(parents=True)
        (versions / '2.0.0').write_text('#!/bin/sh\n')
        (versions / '2.0.0').chmod(0o755)
        (agent / '.local/bin').mkdir()
        (agent / '.local/bin/claude').symlink_to(versions / '2.0.0')  # inside ~/.local: fine
        (agent / '.local/bin/agy').symlink_to(elsewhere / 'agy')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'da fare a mano: {agent}/.codex/config.toml porta a '
                      f'{elsewhere}/config.toml: renderlo di root', out)
        self.assertIn(f'da fare a mano: {agent}/.local/bin/agy porta a {elsewhere}/agy', out)
        self.assertNotIn(f'{agent}/.local/bin/claude porta a', out)
        # chmod would follow the link given as an argument: not run on it.
        self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {agent}/.codex/config.toml\n', out)
        self.assertNotIn(f'chmod -R g+rX\\,go-w {agent}/.codex/config.toml', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_creates_what_the_clis_create_on_first_use(self):
        # #494: agy creates ~/.gemini/antigravity-cli/bin at its first shell command, in a
        # directory of root's: the script creates it as the agent user's, 700.
        agent = self.home / 'agent'
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        agy_bin = agent / '.gemini/antigravity-cli/bin'
        for unseal in ((), ('--unseal',)):
            with self.subTest(unseal=unseal):
                done = self.run_script('host/setup-agent-user.sh', '--dry-run', *unseal,
                                       '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'[dry-run] install -d -m 700 -o opsdry-noagent -g opsdry-noagent '
                              f'{agy_bin}\n', done.stdout)
        # One that exists, of another owner or mode, becomes the agent user's, 700.
        agy_bin.mkdir(parents=True)
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'[dry-run] chown opsdry-noagent:opsdry-noagent {agy_bin}\n', done.stdout)
        self.assertIn(f'[dry-run] chmod 700 {agy_bin}\n', done.stdout)
        self.assertNotIn(f'root:opsdry-noagent {agy_bin}', done.stdout)  # never sealed
        # A link is never followed by chown: it is reported.
        agy_bin.rmdir()
        agy_bin.symlink_to(self.tmp)
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'da fare a mano: {agy_bin} è un link: sostituirlo con una directory di '
                      'opsdry-noagent', done.stdout)
        self.assertNotIn(f'chown opsdry-noagent:opsdry-noagent {agy_bin}', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(agentuser.CLI_WRITABLE, ('.gemini/antigravity-cli/bin',))
        self.assertEqual(agentuser.AGY_BIN, agentuser.CLI_WRITABLE[0])

    def test_setup_agent_user_gives_the_group_write_in_the_acl_of_an_earlier_version(self):
        # 1/codex-reviewer/R1-1: an earlier version gave ~/.claude and ~/.codex, then 755, an
        # ACL entry for devloop: chmod 1770 then changes the mask, not group::r-x, and the agent
        # user could not write there. The script sets group::rwx where it is missing.
        agent = self.home / 'agent'
        for name in agentuser.CLI_DIRS:
            (agent / name).mkdir(parents=True, exist_ok=True)
        earlier = (f'{agent}/.claude|{agent}/.codex')
        self.shim('getfacl', f'''for a in "$@"; do last=$a; done
case "$last" in
    {earlier}) printf '%s\\n' user::rwx "user:{ME}:--x" group::r-x mask::r-x other::r-x ;;
    *) printf '%s\\n' user::rwx group::rwx other::--- ;;
esac''')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        for name in ('.claude', '.codex'):
            self.assertIn(f'[dry-run] chmod 1770 {agent}/{name}\n', out)
            self.assertIn(f'[dry-run] setfacl -m g::rwx {agent}/{name}\n', out)
        for name in ('.gemini', '.gemini/config', '.gemini/antigravity-cli'):  # group::rwx
            self.assertNotIn(f'setfacl -m g::rwx {agent}/{name}\n', out)
            self.assertIn(f'ACL di {agent}/{name}: group::rwx', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_lists_of_the_cli_files_are_those_of_the_startup_check(self):
        lists = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; set +u; '
                         'printf "%s\\n" "${AGENT_CLI_DIRS[*]}" "${AGENT_CLI_SEALED[*]}" '
                         '"${AGENT_CLIS[*]}" "${AGENT_CLI_WRITABLE[*]}" '
                         '"${AGENT_CLI_ALLOWED[*]}" "${AGENT_CLI_LINKS[*]}"'],
            capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual([line.split() for line in lists],
                         [list(agentuser.CLI_DIRS), list(agentuser.CLI_SEALED),
                          list(agentuser.CLIS), list(agentuser.CLI_WRITABLE),
                          [f'{entry}:{types}' for entry, types in agentuser.CLI_ALLOWED],
                          [f'{entry}:{inside}' for entry, inside in agentuser.CLI_LINKS]])

    def test_the_shell_knows_the_entries_of_the_list_as_devloop_does(self):
        # #517: agent_cli_entry_known of ops/lib.sh, for setup-agent-user.sh and check-host.sh,
        # matches the names as cli_state_problems of devloop/agentuser.py.
        cases = [('.claude', '.credentials.json', 'f', 0),
                 ('.claude', '.credentials.json.tmp.4242', 'f', 0),
                 ('.claude', 'CLAUDE.md', 'f', 0), ('.claude', 'skills', 'd', 0),
                 ('.codex', '.auth-Xa12', 'f', 0), ('.codex', 'auth.lock', 'f', 0),
                 ('.codex', 'memories_1.sqlite-shm', 'f', 0), ('.codex', 'plugins', 'd', 0),
                 ('.gemini', 'antigravity-cli', 'd', 0), ('.gemini', 'config', 'd', 0),
                 ('.gemini/antigravity-cli', 'jetbox_summaries_proto.pb.a1.tmp', 'f', 0),
                 ('.gemini/config', 'config.json', 'f', 0),
                 ('.gemini/config', 'mcp_config.json', 'f', 0),
                 ('.gemini/config', 'projects', 'd', 0), ('.gemini/config', '.migrated', 'f', 0),
                 ('.codex', 'hooks.json', 'f', 1), ('.claude', 'agents.bak', 'd', 1),
                 ('.gemini', 'mcp_config.json', 'f', 1),
                 ('.gemini/config', 'settings.json', 'f', 1),
                 ('.gemini/config', '.migrated', 'd', 2), ('.codex', 'auth.json', 'l', 2),
                 ('.claude', 'projects', 'f', 2)]
        for directory, name, kind, expected in cases:
            with self.subTest(name=name):
                done = subprocess.run(
                    [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_cli_entry_known "$@"; '
                                 'echo $?', '_', directory, name, kind],
                    capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout.strip(), str(expected))
                listing = f'D:{directory}\0e:{kind}:0:{name}\0'.encode()
                baseline = agentuser.cli_state_problems('/h', f'D:{directory}\0'.encode())
                problems = agentuser.cli_state_problems('/h', listing)
                self.assertEqual(bool(set(problems) - set(baseline)), expected != 0)

    def test_the_shell_knows_the_cleanup_mark_of_claude_as_devloop_does(self):
        # #525: Claude Code writes ~/.claude/.last-cleanup at each start; a file only.
        for kind, expected in (('f', 0), ('d', 2), ('l', 2)):
            with self.subTest(kind=kind):
                done = subprocess.run(
                    [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_cli_entry_known "$@"; '
                                 'echo $?', '_', '.claude', '.last-cleanup', kind],
                    capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout.strip(), str(expected))
                listing = f'D:.claude\0e:{kind}:0:.last-cleanup\0'.encode()
                baseline = agentuser.cli_state_problems('/h', b'D:.claude\0')
                problems = agentuser.cli_state_problems('/h', listing)
                self.assertEqual(bool(set(problems) - set(baseline)), expected != 0)

    def test_the_shell_knows_the_link_of_agy_as_devloop_does(self):
        # #525: cli.log of agy may be a link, only to a file of log/ next to it.
        agy = '.gemini/antigravity-cli'
        cases = [(agy, 'cli.log', 'l', 'log/cli-20261121_132524.log', 0),
                 (agy, 'cli.log', 'f', '', 0),
                 (agy, 'cli.log', 'l', '/var/log/cli.log', 3),
                 (agy, 'cli.log', 'l', '../antigravity-cli/log/cli-1.log', 3),
                 (agy, 'cli.log', 'l', 'log/../cli-1.log', 3), (agy, 'cli.log', 'l', 'log/..', 3),
                 (agy, 'cli.log', 'l', 'log/', 3), (agy, 'cli.log', 'l', 'log', 3),
                 (agy, 'cli.log', 'l', 'log/sub/cli-1.log', 3),
                 (agy, 'cli.log', 'l', 'brain/cli-1.log', 3),
                 (agy, 'cli.log', 'l', './log/cli-1.log', 3), (agy, 'cli.log', 'l', '', 3),
                 (agy, 'cli.log', 'd', '', 2), (agy, 'log', 'l', 'brain', 2),
                 (agy, 'installation_id', 'l', 'log/cli-1.log', 2),
                 # 1/codex-reviewer/R1-1: into log/, but not to a regular file there: a link
                 # again (out of log/ or not), a directory, nothing.
                 (agy, 'cli.log', 'l', 'log/chained.log', 4),
                 (agy, 'cli.log', 'l', 'log/inside.log', 4),
                 (agy, 'cli.log', 'l', 'log/sub', 4), (agy, 'cli.log', 'l', 'log/missing.log', 4)]
        log = self.home / agy / 'log'
        log.mkdir(parents=True)
        (log / 'cli-20261121_132524.log').write_text('started\n')
        outside = self.tmp / 'outside.log'
        outside.write_text('x\n')
        (log / 'chained.log').symlink_to(outside)
        (log / 'inside.log').symlink_to('cli-20261121_132524.log')
        (log / 'sub').mkdir()
        for directory, name, kind, target, expected in cases:
            with self.subTest(name=name, kind=kind, target=target):
                done = subprocess.run(
                    [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_cli_entry_known "$@"; '
                                 'echo $?', '_', directory, name, kind, target, str(self.home)],
                    capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout.strip(), str(expected))
                entry = f'e:{kind}:0:{name}\0' + (f't:{target}\0' if kind == 'l' else '')
                regular = (f'F:{directory}/{name}\0'
                           if (self.home / directory / target).is_file()
                           and not (self.home / directory / target).is_symlink() else '')
                problems = agentuser.cli_state_problems(
                    '/h', f'{regular}D:{directory}\0{entry}'.encode())
                baseline = agentuser.cli_state_problems('/h', f'D:{directory}\0'.encode())
                self.assertEqual(bool(set(problems) - set(baseline)), expected != 0)
        # Without the home the target cannot be checked: the link is refused.
        done = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_cli_entry_known "$@"; echo $?',
             '_', agy, 'cli.log', 'l', 'log/cli-20261121_132524.log'],
            capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.strip(), '4')

    def test_setup_agent_user_reports_the_entries_not_in_the_list(self):
        # #517: devloop refuses every turn while one is there; setup says so, removes nothing.
        agent = self.home / 'agent'
        (agent / '.codex').mkdir(parents=True)
        (agent / '.codex/auth.json').write_text('{}\n')
        (agent / '.codex/hooks.json').write_text('{}\n')
        (agent / '.claude').mkdir()
        (agent / '.claude/projects').write_text('not a directory\n')
        # #525: the log link of agy into log/ is accepted, one out of it reported.
        (agent / '.gemini/antigravity-cli/log').mkdir(parents=True)
        (agent / '.gemini/antigravity-cli/log/cli-20261121_132524.log').write_text('started\n')
        (agent / '.gemini/antigravity-cli/cli.log').symlink_to('log/cli-20261121_132524.log')
        (agent / '.gemini/antigravity-cli/installation_id').symlink_to('/etc/hostname')
        (agent / '.gemini/config').mkdir()
        (agent / '.gemini/config/.migrated').symlink_to('../antigravity-cli/log/x')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'da fare a mano: {agent}/.codex/hooks.json non è nella lista '
                      'AGENT_CLI_ALLOWED', out)
        self.assertIn(f'da fare a mano: {agent}/.claude/projects è di tipo f', out)
        self.assertIn(f'da fare a mano: {agent}/.gemini/antigravity-cli/installation_id è di '
                      'tipo l', out)
        self.assertIn(f'da fare a mano: {agent}/.gemini/config/.migrated è di tipo l', out)
        self.assertNotIn('cli.log', out)
        self.assertNotIn('auth.json', out)
        self.assertNotIn('contengono solo voci della lista', out)
        self.assertTrue((agent / '.codex/hooks.json').exists())
        self.assertEqual(self.mutating_calls(), [])
        (agent / '.gemini/antigravity-cli/cli.log').unlink()
        (agent / '.gemini/antigravity-cli/cli.log').symlink_to('/var/log/cli.log')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'da fare a mano: {agent}/.gemini/antigravity-cli/cli.log è un link a '
                      '/var/log/cli.log, fuori dalla directory che AGENT_CLI_LINKS ammette per '
                      'quel nome', done.stdout)
        self.assertTrue((agent / '.gemini/antigravity-cli/cli.log').is_symlink())
        # 1/codex-reviewer/R1-1: into log/, to a link again that leads out of it.
        (agent / '.gemini/antigravity-cli/cli.log').unlink()
        (agent / '.gemini/antigravity-cli/log/cli-1.log').symlink_to('/var/log/cli.log')
        (agent / '.gemini/antigravity-cli/cli.log').symlink_to('log/cli-1.log')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'da fare a mano: {agent}/.gemini/antigravity-cli/cli.log è un link a '
                      'log/cli-1.log, che non è un file regolare (un altro link, che potrebbe '
                      'uscire dalla directory, o nulla)', done.stdout)

    def test_the_agent_user_must_differ_from_devloop(self):
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                               str(self.params(DEVLOOP_USER=ME, AGENT_USER=ME)))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('AGENT_USER deve essere diverso da DEVLOOP_USER', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_create_apps_dry_run_lists_the_apps_and_writes_nothing(self):
        page = self.tmp / 'page.html'
        done = self.run_script('github/create-apps.sh', '--dry-run', '--params', str(self.params()),
                               '--out', str(page))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'[dry-run] scriverebbe {page}', done.stdout)
        self.assertIn('brushtyler-devloop-supervisor: actions: read, checks: read, contents: read, '
                      'issues: write, metadata: read, pull_requests: write, statuses: read',
                      done.stderr)
        self.assertFalse(page.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_create_apps_dry_run_lists_the_coordinators_app_with_its_manifest(self):
        # #549: the coordinator's app is among the default APPS, with the permissions of
        # ops/github/apps/coordinator.json.
        done = self.run_script('github/create-apps.sh', '--dry-run', '--params', str(self.params()),
                               '--out', str(self.tmp / 'page.html'))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        permissions = ', '.join(f'{k}: {v}' for k, v in
                                sorted(manifest('coordinator')['default_permissions'].items()))
        self.assertEqual(permissions, 'actions: read, checks: read, contents: read, '
                                      'issues: write, metadata: read, pull_requests: write, '
                                      'statuses: read')
        self.assertIn(f'  brushtyler-devloop-coordinator: {permissions}\n', done.stderr)
        listed = re.findall(r'^  brushtyler-devloop-([a-z-]+): ', done.stderr, re.M)
        self.assertEqual(sorted(listed), sorted(REQUIRED))
        self.assertEqual(self.mutating_calls(), [])

    def test_create_apps_stops_on_a_name_longer_than_github_takes(self):
        # #573: GitHub takes app names of at most 34 characters. With the default APPS the
        # longest role is claude-agent (12): a prefix of 22 fits, one of 23 does not, and the
        # script stops before the page, with or without --dry-run, naming the apps too long.
        page = self.tmp / 'page.html'
        fits, too_long = 'a' * 21 + '-', 'a' * 22 + '-'
        for args in (('--dry-run',), ()):
            with self.subTest(args=args):
                done = self.run_script('github/create-apps.sh', *args, '--params',
                                       str(self.params(APP_PREFIX=too_long)), '--out', str(page))
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f'  troppo lungo: {too_long}claude-agent (35)\n', done.stdout)
                # 34 characters, as codex-agent, implementer and coordinator: they fit.
                self.assertEqual(done.stdout.count('troppo lungo:'), 1, done.stdout)
                self.assertIn('GitHub accetta per una GitHub App un nome di al più 34 caratteri',
                              done.stderr)
                self.assertIn('nessuna pagina scritta', done.stderr)
                self.assertNotIn('[dry-run] scriverebbe', done.stdout)
                self.assertFalse(page.exists())
                done = self.run_script('github/create-apps.sh', *args, '--params',
                                       str(self.params(APP_PREFIX=fits)), '--out', str(page))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'  {fits}claude-agent: ', done.stderr)
                page.unlink(missing_ok=True)
        # Only the apps of APPS count: without claude-agent the longer prefix fits.
        done = self.run_script('github/create-apps.sh', '--dry-run', '--params',
                               str(self.params(APP_PREFIX=too_long,
                                               APPS='"dispatcher supervisor"')),
                               '--out', str(page))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'  {too_long}supervisor: ', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_create_apps_writes_a_page_with_one_form_per_manifest(self):
        page = self.tmp / 'page.html'
        done = self.run_script('github/create-apps.sh', '--params', str(self.params()),
                               '--out', str(page))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = page.read_text()
        forms = re.findall(r'name="manifest" value="([^"]*)"', text)
        self.assertEqual(len(forms), len(REQUIRED))
        names = []
        for value in forms:
            data = json.loads(html.unescape(value))
            names.append(data['name'])
            self.assertEqual(data['url'], 'https://github.com/brushtyler/devloop')
            self.assertEqual(data['default_permissions'],
                             manifest(data['name'][len(PREFIX):])['default_permissions'])
        self.assertEqual(sorted(names), sorted(PREFIX + role for role in REQUIRED))
        self.assertIn('action="https://github.com/settings/apps/new"', text)
        self.assertIn('POST /app-manifests/&lt;code&gt;/conversions', text)
        self.assertEqual(self.mutating_calls(), [])

    def test_another_platform_warns_and_goes_on_in_dry_run(self):
        self.release.write_text('ID=debian\nVERSION_ID="13"\n')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                               str(self.params(DEVLOOP_USER='opsdry-nouser')), arch='x86_64')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('piattaforma non verificata: debian 13 su x86_64', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_without_dry_run_another_platform_asks_for_a_confirmation(self):
        # No terminal and no --yes: the script stops before any action.
        self.release.write_text('ID=debian\nVERSION_ID="13"\n')
        done = self.run_script('host/setup-devloop.sh', '--params',
                               str(self.params(DEVLOOP_USER='opsdry-nouser')), arch='x86_64')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('rieseguire con --yes', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_value_unfit_for_sudoers_stops_the_script(self):
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                               str(self.params(SUPERVISOR_USER='"evil ALL=(ALL) ALL"')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('SUPERVISOR_USER non è un nome utente valido', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_state_dir_of_unknown_form_is_refused(self):
        # It ends up in the unit and in the sudoers (ADR 0006, R1): only known forms.
        for value in ('../elsewhere', '/var/lib/../x', 'with space', './state', '/var//x'):
            for script in ('host/setup-devloop.sh', 'host/setup-supervisor.sh',
                           'host/setup-agent-user.sh', 'host/check-host.sh'):
                with self.subTest(value=value, script=script):
                    done = self.run_script(script, '--dry-run', '--params',
                                           str(self.params(STATE_DIR=f"'{value}'")))
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn('STATE_DIR deve essere un percorso assoluto o relativo',
                                  done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_another_state_dir_reaches_the_launcher_as_a_parameter(self):
        # ADR 0006, R1: the state_dir of the host, absolute or relative to the clone, is passed
        # to the launcher, which then runs in the managed clone.
        clone = f'{self.home}/devloop/devloop'
        for value, path in (('/var/lib/devloop/devloop', '/var/lib/devloop/devloop'),
                            ('custom-state', f'{clone}/custom-state')):
            with self.subTest(value=value):
                params = self.params(DEVLOOP_USER='opsdry-nouser', STATE_DIR=value)
                done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                command = (f'/usr/bin/env -C {clone} /usr/bin/python3 {clone}/scripts/'
                           f'devloop-pinned --state-dir {path}')
                self.assertIn(f'    | ExecStart={command} run\n', done.stdout)
                self.assertIn(f'    | StandardOutput=append:{path}/run.log\n', done.stdout)
                self.assertIn(f'da fare a mano: scrivere state_dir = "{path}" in '
                              f'{path}/config.local.toml', done.stdout)
                self.assertNotIn('scrivere source', done.stdout)
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'    {command} tick --dry-run, \\\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def source_params(self, **overrides):
        values = dict(REPO='acme/widget', DEVLOOP_USER='opsdry-nouser',
                      SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0',
                      STATE_DIR=str(self.tmp / 'state' / 'widget'),
                      LAUNCHER_DIR=str(self.tmp / 'lib' / 'devloop'))
        values.update(overrides)
        return self.params(**values)

    def lib(self, params, code, env=None):
        """``code`` of bash after ops/lib.sh and the parameters ``params``, with --dry-run."""
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), LC_ALL='C.UTF-8', **(env or {}))
        return subprocess.run(
            [BASH, '-c', f'. {shlex.quote(str(OPS / "lib.sh"))}; '
             f'PARAMS_FILE={shlex.quote(str(params))}; ops_load_params; DRY_RUN=1; {code}'],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)

    def test_a_public_repository_is_one_github_gives_without_credentials(self):
        # #718: repo_public, an anonymous git ls-remote: no config file of git, no credential
        # helper, no prompt, only HTTPS. Its exit status decides.
        seen, status = self.tmp / 'git-env', self.tmp / 'git-status'
        self.shim('git', f'{{ echo "PWD=$PWD ARGS=$*"; env; }} > {shlex.quote(str(seen))}\n'
                         f'exit "$(cat {shlex.quote(str(status))})"')
        params = self.source_params()
        for code, expected in (('0', 'public'), ('128', 'private')):
            with self.subTest(code=code):
                status.write_text(code)
                done = self.lib(params, 'if repo_public "$REPO"; then echo public; '
                                        'else echo private; fi',
                                env={'GIT_CONFIG_PARAMETERS': "'credential.helper'='store'",
                                     'GIT_CONFIG_COUNT': '1'})
                self.assertEqual(done.stdout, f'{expected}\n', done.stderr)
                lines = seen.read_text().splitlines()
                self.assertEqual(lines[0], 'PWD=/ ARGS=ls-remote '
                                           'https://github.com/acme/widget.git HEAD')
                for line in ('HOME=/nonexistent', 'GIT_CONFIG_NOSYSTEM=1',
                             'GIT_CONFIG_GLOBAL=/dev/null', 'GIT_TERMINAL_PROMPT=0',
                             'GIT_ASKPASS=false', 'GIT_ALLOW_PROTOCOL=https'):
                    self.assertIn(line, lines)
                self.assertFalse([line for line in lines
                                  if line.startswith(('GIT_CONFIG_PARAMETERS=',
                                                      'GIT_CONFIG_COUNT='))])
        self.assertEqual(self.mutating_calls(), [])

    def test_a_private_repository_is_cloned_with_the_dispatcher_token(self):
        # #718: token_clone, after the overlay and the key of the dispatcher: devloop clone from
        # the clone of the source, as devloop's user. Until then, a step by hand.
        params = self.source_params()
        overlay = self.tmp / 'state/widget/config.local.toml'
        overlay.parent.mkdir(parents=True)
        overlay.write_text('repo = "acme/widget"\n')
        keys = self.home / 'devloop/.ghapps'
        doc = 'ops/README.md, «Un repository privato»'
        done = self.lib(params, f'token_clone {shlex.quote(str(overlay))}')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, '  da fare a mano: il clone di acme/widget, privato: '
                                      f'[apps.dispatcher] in {overlay} e la chiave di '
                                      f'{PREFIX}dispatcher in {keys}, poi rieseguire questo '
                                      f'script ({doc})\n')
        with overlay.open('a') as fh:
            fh.write('[apps.dispatcher]\napp_id = 1\nslug = "brushtyler-devloop-dispatcher"\n')
        done = self.lib(params, f'token_clone {shlex.quote(str(overlay))}')
        self.assertEqual(done.stdout, '  da fare a mano: il clone di acme/widget, privato: la '
                                      f'chiave di {PREFIX}dispatcher in {keys}, poi rieseguire '
                                      f'questo script ({doc})\n')
        keys.mkdir(parents=True)
        (keys / f'{PREFIX}dispatcher.2026-11-27.private-key.pem').write_text('not a key\n')
        done = self.lib(params, f'token_clone {shlex.quote(str(overlay))}')
        source = self.home / 'devloop/devloop-source'
        self.assertEqual(done.stdout,
                         f'  [dry-run] sudo -u opsdry-nouser -H -- /usr/bin/env -C {source} '
                         f'PYTHONPATH={source} /usr/bin/python3 -P -m devloop --local-config '
                         f'{overlay} clone {self.home}/devloop/widget\n')
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_devloop_dry_run_names_the_clone_of_a_private_repository(self):
        # #718: --dry-run does not ask GitHub: it prints the clone of today and how a private
        # repository is cloned instead.
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                               str(self.source_params()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('[dry-run] sudo -u opsdry-nouser -H -- git clone '
                      f'https://github.com/acme/widget.git {self.home}/devloop/widget\n',
                      done.stdout)
        self.assertIn('  se GitHub non dà acme/widget senza credenziali (un repository privato), '
                      'il clone lo fa invece devloop clone, con il token del dispatcher, dopo '
                      'overlay e chiavi (ops/README.md, «Un repository privato»)\n', done.stdout)
        self.assertNotIn('Clone di acme/widget, privato', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_separate_source_installs_the_launcher_from_its_tag(self):
        # ADR 0006, R1 and section 3.5: the launcher on the host, from the source at the pinned
        # tag, outside the pinned copy and the managed repository.
        params = self.source_params()
        before = self.tree()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        home, lib, state = self.home / 'devloop', self.tmp / 'lib/devloop', self.tmp / 'state/widget'
        self.assertIn('[dry-run] sudo -u opsdry-nouser -H -- git clone '
                      f'https://github.com/acme/widget.git {home}/widget', out)
        self.assertIn('[dry-run] sudo -u opsdry-nouser -H -- git clone '
                      f'https://github.com/brushtyler/devloop.git {home}/devloop-source', out)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g root {lib}', out)
        self.assertIn(f'[dry-run] installerebbe {lib}/devloop-pinned (mode 755, proprietario '
                      'root): scripts/devloop-pinned del tag v1.2.0 di origin', out)
        # #573: the state_dir 750, the overlay 600.
        self.assertIn(f'[dry-run] install -d -m 750 -o opsdry-nouser -g opsdry-nouser {state}\n',
                      out)
        self.assertIn(f'[dry-run] scriverebbe {state}/config.local.toml (mode 600', out)
        command = (f'/usr/bin/env -C {home}/widget /usr/bin/python3 {lib}/devloop-pinned '
                   f'--state-dir {state}')
        self.assertIn(f'    | ExecStart={command} run\n', out)
        self.assertIn(f'    | WorkingDirectory={home}/widget\n', out)
        self.assertIn(f'    | StandardError=append:{state}/run.log\n', out)
        self.assertIn(f'scrivere source = "{home}/devloop-source" in {state}/config.local.toml',
                      out)
        self.assertIn('primo pin del tag v1.2.0', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_a_separate_source_needs_a_tag_and_another_repository(self):
        for overrides, message in (({'SOURCE_REF': ''}, 'SOURCE_REF deve essere il tag'),
                                   ({'SOURCE_REF': 'v1..2'}, 'SOURCE_REF deve essere il tag'),
                                   ({'SOURCE_REPO': 'Acme/Widget'}, 'SOURCE_REPO è il repository '
                                                                    'gestito'),
                                   ({'SOURCE_REPO': 'not a repo'}, 'SOURCE_REPO deve essere')):
            with self.subTest(overrides=overrides):
                done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                       str(self.source_params(**{
                                           k: f"'{v}'" for k, v in overrides.items()})))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(message, done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    @unittest.skipUnless(os.access('/usr/bin/git', os.X_OK), '/usr/bin/git is not installed')
    def test_check_host_warns_when_its_checkout_is_not_at_the_pinned_tag(self):
        # #687: for a project with SOURCE_REPO, check-host.sh compares the root copies of ops/
        # with those of the checkout it runs from, so it warns when that checkout is not at the
        # tag SOURCE_REF (or lacks it). Without SOURCE_REPO it compares nothing with a tag.
        # check-host.sh reads the state of the service: a read, not a change of the host.
        self.shim('systemctl', 'echo inactive')
        checkout = self.tmp / 'checkout'
        shutil.copytree(OPS, checkout / 'ops')
        git_env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                       GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid',
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

        def git(*args):
            done = subprocess.run(['/usr/bin/git', '-C', str(checkout), *args],
                                  capture_output=True, text=True, env=git_env, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.strip()

        git('init', '--quiet')
        git('add', '-A')
        git('commit', '--quiet', '-m', 'v1.2.0')
        git('tag', 'v1.2.0')
        tagged = git('rev-parse', 'HEAD')

        def check(params, ops=checkout / 'ops'):
            env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                       OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                       OPS_ARCH='aarch64', LC_ALL='C.UTF-8')
            return subprocess.run([BASH, str(ops / 'host/check-host.sh'), '--dry-run',
                                   '--params', str(params)],
                                  capture_output=True, text=True, env=env,
                                  stdin=subprocess.DEVNULL, timeout=120).stdout

        step = '==> Checkout di check-host.sh e tag SOURCE_REF v1.2.0 (#687)\n'
        out = check(self.source_params())
        self.assertIn(f'{step}  ok: il checkout di questo script è al tag v1.2.0 fissato '
                      f'({tagged[:12]})\n', out)
        self.assertNotIn('ATTENZIONE: il checkout di questo script', out)
        # A later commit, as origin/main after the tag.
        (checkout / 'ops/later.txt').write_text('after the tag\n')
        git('add', '-A')
        git('commit', '--quiet', '-m', 'later')
        head = git('rev-parse', 'HEAD')
        out = check(self.source_params())
        self.assertIn(f'{step}  ATTENZIONE: il checkout di questo script è a {head[:12]}, non al '
                      f'tag v1.2.0 fissato ({tagged[:12]}): le copie di root di ops/ si '
                      'confrontano con quelle del checkout, non del tag; per questo progetto '
                      'check-host.sh e setup-*.sh si eseguono dal checkout del tag '
                      '(ops/host/migrate.md, #687)\n', out)
        # A tag the checkout has not fetched.
        out = check(self.source_params(SOURCE_REF='v1.3.0'))
        self.assertIn(f'  ATTENZIONE: il checkout di questo script ({head[:12]}) non ha il tag '
                      'v1.3.0 fissato (git fetch origin --tags)', out)
        # No path of the host in the lines of the step.
        self.assertNotIn(str(checkout), out)
        # A copy of ops/ outside a checkout, as the coordinator's root copy: nothing to compare.
        copy = self.tmp / 'copy'
        shutil.copytree(OPS, copy / 'ops')
        out = check(self.source_params(), ops=copy / 'ops')
        self.assertIn(f'{step}  questo script non gira da un checkout di git: nessun confronto '
                      'con il tag v1.2.0\n', out)
        # Without SOURCE_REPO, as devloop's repository on main: no step, no warning.
        out = check(self.params())
        self.assertNotIn('Checkout di check-host.sh', out)
        self.assertNotIn('il checkout di questo script', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_devloop_prepares_the_directory_of_the_repository_locks(self):
        # ADR 0006, R8: a group of the devloop users, the directory from tmpfiles.d, the overlay.
        params = self.params(DEVLOOP_USER='opsdry-nouser', REPO_LOCK_GROUP='opsdry-nogroup')
        before = self.tree()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        locks, tmpfiles = self.tmp / 'locks/repos', self.tmp / 'tmpfiles.d/devloop-repos.conf'
        self.assertIn('[dry-run] groupadd --system opsdry-nogroup\n', out)
        self.assertIn('[dry-run] usermod -aG opsdry-nogroup opsdry-nouser\n', out)
        self.assertIn(f'scriverebbe {tmpfiles} (mode 644, proprietario root)', out)
        self.assertIn(f'    | d {locks} 3770 root opsdry-nogroup -\n', out)
        self.assertIn(f'[dry-run] systemd-tmpfiles --create {tmpfiles}\n', out)
        self.assertIn(f'da fare a mano: scrivere repo_lock_dir = "{locks}" in {self.home}/devloop/'
                      'devloop/.devloop/config.local.toml', out)
        # ADR 0006, R6: the repository is the overlay's, devloop/config.toml has none.
        self.assertIn(f'da fare a mano: scrivere repo = "brushtyler/devloop" in {self.home}/'
                      'devloop/devloop/.devloop/config.local.toml', out)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_a_foreign_directory_is_never_taken_for_the_locks(self):
        locks = self.tmp / 'locks/repos'
        locks.mkdir(parents=True)
        (locks / 'something').write_text('not ours\n')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                               str(self.params(DEVLOOP_USER='opsdry-nouser')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f'{locks} esiste già, non è vuota e non è di root:{GROUP}', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_directory_of_the_locks_of_unknown_form_is_refused(self):
        home = f'{self.home}/devloop'
        for value, message in (('/locks', 'REPO_LOCK_DIR deve essere un percorso assoluto'),
                               ('locks/repos', 'REPO_LOCK_DIR deve essere un percorso assoluto'),
                               ('/run/../x', 'REPO_LOCK_DIR deve essere un percorso assoluto'),
                               (f'{home}/locks', f'REPO_LOCK_DIR non può stare dentro né '
                                                 f'contenere {home}'),
                               (str(self.home), 'REPO_LOCK_DIR non può stare dentro né')):
            for script in ('host/setup-devloop.sh', 'host/check-host.sh'):
                with self.subTest(value=value, script=script):
                    done = self.run_script(script, '--dry-run', '--params',
                                           str(self.params(REPO_LOCK_DIR=f"'{value}'")))
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn(message, done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_path_with_relative_or_empty_components_is_refused(self):
        # #738: an empty component ('::', a leading or trailing ':') is the current directory,
        # and a relative one lies under it: git and the CLIs started in a worktree would resolve
        # their executables there, even one tracked in the managed repository.
        empty = "un componente vuoto ('::', ':' iniziale o finale)"
        cases = [(':/usr/bin:/bin', empty), ('/usr/bin:/bin:', empty),
                 ('/usr/bin::/bin', empty), ('/usr/bin:.:/bin', "il componente relativo '.'"),
                 ('bin:/usr/bin', "il componente relativo 'bin'"),
                 ('/usr/bin:./node_modules/.bin', "il componente relativo './node_modules/.bin'")]
        scripts = ('host/setup-devloop.sh', 'host/setup-agent-user.sh',
                   'host/setup-supervisor.sh', 'host/setup-project.sh')
        for var in ('DEVLOOP_PATH', 'AGENT_PATH'):
            for value, problem in cases:
                for script in scripts:
                    with self.subTest(var=var, value=value, script=script):
                        done = self.run_script(script, '--dry-run', '--params',
                                               str(self.params(**{var: value})))
                        self.assertEqual(done.returncode, 1, done.stdout)
                        self.assertIn(f'{var} ha {problem}: ogni componente deve essere una '
                                      'directory assoluta, perché git e le CLI lanciati nel '
                                      'worktree risolverebbero lì un componente relativo o '
                                      f"vuoto (#738): '{value}'", done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_ops_path_problem_names_the_first_bad_component(self):
        # #738: the check of ops/lib.sh, on its own.
        cases = {'/usr/bin': '', '/a/.local/bin:/usr/local/bin:/usr/bin:/bin': '',
                 '': "un componente vuoto ('::', ':' iniziale o finale)",
                 ':': "un componente vuoto ('::', ':' iniziale o finale)",
                 '/bin::/usr/bin': "un componente vuoto ('::', ':' iniziale o finale)",
                 '/bin:x:y': "il componente relativo 'x'", '..:/bin': "il componente relativo '..'"}
        for value, problem in cases.items():
            with self.subTest(value=value):
                done = subprocess.run(
                    [BASH, '-c', f'. {shlex.quote(str(OPS / "lib.sh"))}; ops_path_problem "$1"',
                     '_', value], capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, 1 if problem else 0, done.stderr)
                self.assertEqual(done.stdout, problem)

    def project_params(self, **overrides):
        """A project of a host with several (ADR 0006, R8): the defaults of PROJECT for the
        users and the service. Its sudoers lie under the temporary directory, with the names
        of PROJECT: the dry runs read them, and the host may have them (#566); their defaults
        are checked by test_a_project_gets_the_paths_of_its_name."""
        sudoers = self.tmp / 'sudoers.d'
        values = dict(PROJECT='widget', REPO='acme/widget', APP_PREFIX='acme-devloop-',
                      DEVLOOP_HOME=str(self.home / 'devloop-widget'),
                      AGENT_HOME=str(self.home / 'devloop-widget-agent'),
                      SUDOERS_FILE=str(sudoers / 'devloop-supervisor-widget'),
                      AGENT_SUDOERS_FILE=str(sudoers / 'devloop-agent-widget'),
                      COORDINATOR_SUDOERS_FILE=str(sudoers / 'devloop-coordinator-widget'))
        values.update(overrides)
        return self.params(**values)

    def resolved(self, params, *names):
        """The values of ``names`` as ops_load_params resolves them from ``params``, without the
        check of the other installations, which reads the host's units and sudoers (#566)."""
        done = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; ops_check_host_users() {{ :; }}; '
                         'PARAMS_FILE=$1; shift; ops_load_params; '
                         'for name; do printf "%s=%s\\n" "$name" "${!name}"; done',
             '_', str(params), *names],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return dict(line.split('=', 1) for line in done.stdout.splitlines())

    def test_a_project_gets_the_paths_of_its_name(self):
        # ADR 0006, R8; #566: the paths params.env leaves unset are those of PROJECT, whether
        # they exist on the host or not.
        params = self.project_params(SUDOERS_FILE='', AGENT_SUDOERS_FILE='',
                                     COORDINATOR_SUDOERS_FILE='', COORDINATOR_OPS_DIR='',
                                     COORDINATION_DIR='')
        self.assertEqual(self.resolved(params, 'SERVICE_NAME', 'DEVLOOP_USER', 'AGENT_USER',
                                       'SUDOERS_FILE', 'AGENT_SUDOERS_FILE',
                                       'COORDINATOR_SUDOERS_FILE', 'COORDINATOR_OPS_DIR',
                                       'COORDINATION_DIR'), {
            'SERVICE_NAME': 'devloop@widget', 'DEVLOOP_USER': 'devloop-widget',
            'AGENT_USER': 'devloop-widget-agent',
            'SUDOERS_FILE': '/etc/sudoers.d/devloop-supervisor-widget',
            'AGENT_SUDOERS_FILE': '/etc/sudoers.d/devloop-agent-widget',
            'COORDINATOR_SUDOERS_FILE': '/etc/sudoers.d/devloop-coordinator-widget',
            'COORDINATOR_OPS_DIR': '/usr/local/lib/devloop-coordinator-widget',
            'COORDINATION_DIR': '/var/lib/devloop-coordination-widget'})
        self.assertEqual(self.resolved(params, 'LAUNCHER_DIR'),
                         {'LAUNCHER_DIR': '/usr/local/lib/devloop/widget'})

    def test_the_installation_without_project_is_not_the_project_default(self):
        # #602: the instance of the watchdog of the roles without PROJECT is _default, a name no
        # PROJECT can have ('_' is not allowed): the project "default" of the same host has its
        # own unit, drop-ins and state, and the check of the other installations sees the
        # drop-in of the installation without PROJECT.
        names = ('OPS_INSTANCE', 'WATCHDOG_INSTANCE', 'WATCHDOG_UNIT', 'WATCHDOG_DROPIN',
                 'WATCHDOG_FAILED_DROPIN')
        plain = self.resolved(self.params(), *names)
        systemd = self.tmp / 'systemd'
        self.assertEqual(plain, {
            'OPS_INSTANCE': '_default', 'WATCHDOG_INSTANCE': '_default',
            'WATCHDOG_UNIT': 'devloop-role-watchdog@_default',
            'WATCHDOG_DROPIN': f'{systemd}/devloop-role-watchdog@_default.service.d/project.conf',
            'WATCHDOG_FAILED_DROPIN': f'{systemd}/devloop-role-watchdog-failed@_default.service.d/'
                                      'project.conf'})
        named = self.resolved(self.project_params(PROJECT='default', REPO='acme/default'), *names)
        self.assertEqual(named['WATCHDOG_UNIT'], 'devloop-role-watchdog@default')
        for name in names:
            self.assertNotEqual(plain[name], named[name], name)
        # The installation without PROJECT has its watchdog: its user is refused to the project
        # "default", another one is accepted.
        dropin = Path(plain['WATCHDOG_DROPIN'])
        dropin.parent.mkdir(parents=True)
        dropin.write_text(render('host/role-watchdog-project.conf',
                                 {'REPO': 'acme/plain', 'WATCHDOG_USER': FAKE_WATCHDOG,
                                  'COORDINATION_DIR': str(self.tmp / 'coordination'),
                                  'WATCHDOG_OPS_DIR': str(self.tmp / 'lib/devloop-role-watchdog')}))

        def load(**overrides):
            params = self.project_params(PROJECT='default', REPO='acme/default', **overrides)
            return subprocess.run(
                [BASH, '-c', f'. {OPS / "lib.sh"}; PARAMS_FILE=$1; ops_load_params; '
                             'echo "$WATCHDOG_UNIT"', '_', str(params)],
                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        done = load()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"WATCHDOG_USER '{FAKE_WATCHDOG}' è già l'utente watchdog di un'altra "
                      f"installazione di devloop dell'host ({dropin})", done.stderr)
        done = load(WATCHDOG_USER=f'{FAKE_WATCHDOG}-default')
        self.assertEqual((done.returncode, done.stdout),
                         (0, 'devloop-role-watchdog@default\n'), done.stderr)

    def test_two_projects_with_different_tags_have_each_its_launcher(self):
        # #573: with PROJECT the launcher of the separate source is the project's, from its own
        # tag, in a directory of its own: the setup of a second project with another tag never
        # overwrites the launcher that the unit, the sudoers and check-host.sh of the first call.
        launchers = set()
        # check-host.sh reads the state of the service: a read, not a change of the host.
        self.shim('systemctl', 'echo inactive')
        for project, ref in (('widget', 'v1.2.0'), ('gadget', 'v2.0.0')):
            with self.subTest(project=project):
                sudoers = self.tmp / 'sudoers.d'
                params = self.project_params(
                    PROJECT=project, REPO=f'acme/{project}',
                    DEVLOOP_HOME=str(self.home / f'devloop-{project}'),
                    AGENT_HOME=str(self.home / f'devloop-{project}-agent'),
                    SUDOERS_FILE=str(sudoers / f'devloop-supervisor-{project}'),
                    AGENT_SUDOERS_FILE=str(sudoers / f'devloop-agent-{project}'),
                    COORDINATOR_SUDOERS_FILE=str(sudoers / f'devloop-coordinator-{project}'),
                    SOURCE_REPO='brushtyler/devloop', SOURCE_REF=ref,
                    STATE_DIR=str(self.tmp / 'state' / project))
                p = self.resolved(params, 'LAUNCHER_DIR', 'LAUNCHER', 'LAUNCHER_CMD')
                launcher = f'/usr/local/lib/devloop/{project}/devloop-pinned'
                self.assertEqual(p['LAUNCHER_DIR'], f'/usr/local/lib/devloop/{project}')
                self.assertEqual(p['LAUNCHER'], launcher)
                self.assertIn(f' {launcher} --state-dir {self.tmp}/state/{project}',
                              p['LAUNCHER_CMD'])
                launchers.add(p['LAUNCHER'])
                done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertIn(f'[dry-run] installerebbe {launcher} (mode 755, proprietario root): '
                              f'scripts/devloop-pinned del tag {ref} di origin', out)
                self.assertIn(f'    | ExecStart={p["LAUNCHER_CMD"]} run\n', out)
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'    {p["LAUNCHER_CMD"]} tick --dry-run, \\\n', done.stdout)
                done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
                self.assertIn(f'==> Avviatore ({launcher})\n', done.stdout)
        self.assertEqual(len(launchers), 2)
        # Without PROJECT, the one installation of the host keeps the launcher of before.
        self.assertEqual(self.resolved(self.source_params(LAUNCHER_DIR=''), 'LAUNCHER'),
                         {'LAUNCHER': '/usr/local/lib/devloop/devloop-pinned'})
        self.assertEqual(self.mutating_calls(), [])

    def test_the_roles_of_a_project_have_the_users_of_its_set_of_apps(self):
        # #629, made precise by #643 (S1): with PROJECT, supervisor and coordinator have a user
        # per set of apps, named after the set (APP_SET, by default APP_PREFIX without its last
        # '-'), with its home and its one key_dir; the mailbox, its group and the clones are the
        # project's. Two projects of a set share the users; two sets never do. Without PROJECT,
        # the names of before.
        set_wide = ('SUPERVISOR_USER', 'COORDINATOR_USER', 'SUPERVISOR_HOME', 'COORDINATOR_HOME',
                    'SUPERVISOR_KEY_DIR', 'COORDINATOR_KEY_DIR')
        per_project = ('COORDINATION_GROUP', 'SUPERVISOR_CLONE', 'COORDINATOR_CLONE')
        unset = dict.fromkeys(('SUPERVISOR_HOME', 'COORDINATOR_USER', 'COORDINATOR_HOME',
                               'COORDINATION_GROUP'), '')
        resolved = {}
        for project, prefix in (('widget', 'acme-devloop-'), ('gadget', 'acme-devloop-'),
                                ('gizmo', 'other-')):
            resolved[project] = self.resolved(
                self.project_params(PROJECT=project, REPO=f'acme/{project}', APP_PREFIX=prefix,
                                    **unset), *set_wide, *per_project)
            name = prefix[:-1]
            self.assertEqual(resolved[project], {
                'SUPERVISOR_USER': f'supervisor-{name}',
                'COORDINATOR_USER': f'coordinator-{name}',
                'SUPERVISOR_HOME': f'/home/supervisor-{name}',
                'COORDINATOR_HOME': f'/home/coordinator-{name}',
                'SUPERVISOR_KEY_DIR': f'/home/supervisor-{name}/.ghapps',
                'COORDINATOR_KEY_DIR': f'/home/coordinator-{name}/.ghapps',
                'COORDINATION_GROUP': f'devloop-roles-{project}',
                'SUPERVISOR_CLONE': f'/home/supervisor-{name}/devloop-{project}',
                'COORDINATOR_CLONE': f'/home/coordinator-{name}/{project}'})
        for name in set_wide:
            self.assertEqual(resolved['widget'][name], resolved['gadget'][name], name)
            self.assertNotEqual(resolved['widget'][name], resolved['gizmo'][name], name)
        for name in per_project:
            self.assertNotEqual(resolved['widget'][name], resolved['gadget'][name], name)
        # APP_SET written in the parameters names the set, whatever the prefix.
        self.assertEqual(self.resolved(self.project_params(APP_SET='tools', **unset),
                                       'SUPERVISOR_USER', 'COORDINATOR_USER'),
                         {'SUPERVISOR_USER': 'supervisor-tools',
                          'COORDINATOR_USER': 'coordinator-tools'})
        plain = self.resolved(self.params(**unset), 'SUPERVISOR_USER', 'COORDINATOR_USER',
                              'COORDINATION_GROUP')
        self.assertEqual(plain, {'SUPERVISOR_USER': 'supervisor',
                                 'COORDINATOR_USER': 'coordinator',
                                 'COORDINATION_GROUP': 'devloop-roles'})
        # The example of the parameters writes none of them: the defaults decide.
        example = (OPS / 'params.env.example').read_text()
        for name in ('SUPERVISOR_USER', 'SUPERVISOR_HOME', 'COORDINATOR_USER',
                     'COORDINATION_GROUP'):
            self.assertNotRegex(example, rf'(?m)^{name}=')
        self.assertEqual(self.mutating_calls(), [])

    def test_a_project_installs_the_template_and_the_drop_in_of_its_instance(self):
        params = self.project_params()
        before = self.tree()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        systemd, home = self.tmp / 'systemd', self.home / 'devloop-widget'
        # A system user per project (D6), with its clone, state_dir and key_dir.
        self.assertIn(f'[dry-run] useradd --create-home --home-dir {home} --shell /bin/bash '
                      'devloop-widget\n', out)
        self.assertIn(f'install -d -m 700 -o devloop-widget -g devloop-widget {home}/.ghapps', out)
        self.assertIn(f'[dry-run] usermod -aG {GROUP} devloop-widget\n', out)
        self.assertIn(f'scriverebbe {systemd}/devloop@.service (mode 644', out)
        self.assertIn('    | Description=devloop continuous loop (%i)\n', out)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g root '
                      f'{systemd}/devloop@widget.service.d\n', out)
        self.assertIn(f'scriverebbe {systemd}/devloop@widget.service.d/project.conf (mode 644', out)
        self.assertIn('    | Description=devloop continuous loop (acme/widget)\n', out)
        self.assertIn('    | User=devloop-widget\n', out)
        self.assertIn(f'    | WorkingDirectory={home}/widget\n', out)
        self.assertIn(f'    | ExecStart=/usr/bin/python3 {home}/widget/scripts/devloop-pinned run\n',
                      out)
        self.assertIn(f'    | StandardOutput=append:{home}/widget/.devloop/run.log\n', out)
        self.assertNotIn(f'{systemd}/devloop.service', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        # The supervisor: one sudoers per unit, the key_dir of the project.
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-supervisor-widget (mode 440',
                      out)
        # #629, #643: the supervisor of the project, with the user of its set of apps.
        self.assertIn('    | supervisor-acme-devloop ALL=(devloop-widget) NOPASSWD:', out)
        self.assertIn('    /usr/bin/systemctl restart devloop@widget, \\\n', out)
        self.assertIn('    /usr/bin/systemctl status devloop@widget *\n', out)
        self.assertIn(f'{self.home}/supervisor/.ghapps\n', out)
        # The agent user of the project.
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-agent-widget (mode 440',
                      done.stdout)
        self.assertIn('    | devloop-widget ALL=(devloop-widget-agent) NOPASSWD:SETENV:',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_a_project_has_a_valid_name_and_the_instance_of_the_template(self):
        for overrides, message in (({'PROJECT': 'Widget'}, 'PROJECT ammette minuscole'),
                                   ({'PROJECT': 'widget-'}, 'PROJECT ammette minuscole'),
                                   ({'PROJECT': 'a' * 17}, 'PROJECT ammette minuscole'),
                                   ({'SERVICE_NAME': 'devloop'}, "l'istanza devloop@widget")):
            with self.subTest(overrides=overrides):
                done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                       str(self.project_params(**overrides)))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(message, done.stderr)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                               str(self.params(SERVICE_NAME='devloop@widget')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("SERVICE_NAME non valido: 'devloop@widget'", done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_names_of_a_project_never_take_those_of_another_role(self):
        # R1-1: devloop-<p>-agent is the agent user of project p, devloop-agent that of the
        # installation without PROJECT: no project takes those names for its devloop user.
        for project in ('agent', 'widget-agent'):
            with self.subTest(project=project):
                done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                       str(self.project_params(PROJECT=project)))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("PROJECT non può essere 'agent' né finire con '-agent'",
                              done.stderr)
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                               str(self.params(AGENT_USER='supervisor')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('AGENT_USER deve essere diverso da SUPERVISOR_USER', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def other_project(self, unit_user='devloop-gadget', agent_line=None, supervisor_line=None):
        """Another project of the host, gadget, as its unit and its sudoers describe it."""
        dropin = self.tmp / 'systemd/devloop@gadget.service.d/project.conf'
        dropin.parent.mkdir(parents=True, exist_ok=True)
        dropin.write_text('[Unit]\nDescription=devloop continuous loop (acme/gadget)\n\n'
                          f'[Service]\nUser={unit_user}\nGroup={unit_user}\n')
        sudoers = self.tmp / 'sudoers.d'
        sudoers.mkdir(exist_ok=True)
        (sudoers / 'devloop-agent-gadget').write_text(
            'Defaults>devloop-gadget-agent !use_pty\n\n'
            + (agent_line or 'devloop-gadget ALL=(devloop-gadget-agent) NOPASSWD:SETENV: \\')
            + '\n    /usr/bin/bash\n')
        (sudoers / 'devloop-supervisor-gadget').write_text(
            'Defaults>devloop-gadget always_set_home\n\n'
            + (supervisor_line or 'supervisor ALL=(devloop-gadget) NOPASSWD: \\')
            + '\n    /usr/bin/true\n\nsupervisor ALL=(root) NOPASSWD: \\\n'
              '    /usr/bin/systemctl start devloop@gadget\n')

    def test_the_users_of_a_project_are_of_no_other_installation_of_the_host(self):
        # R1-1: the scripts refuse a user that another installation of the host already has,
        # in the same role or in another; since #629 the supervisor too is the project's.
        self.other_project()
        for script in ('host/setup-devloop.sh', 'host/setup-supervisor.sh',
                       'host/setup-agent-user.sh'):
            with self.subTest(script=script):
                done = self.run_script(script, '--dry-run', '--params',
                                       str(self.project_params()))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sudoers = self.tmp / 'sudoers.d'
        for kwargs, message in (
                ({'unit_user': 'devloop-widget'},
                 "DEVLOOP_USER 'devloop-widget' è già l'utente devloop di un'altra installazione "
                 f"di devloop dell'host ({self.tmp}/systemd/devloop@gadget.service.d/"
                 "project.conf)"),
                ({'agent_line': 'devloop-gadget ALL=(devloop-widget) NOPASSWD:SETENV: \\'},
                 "DEVLOOP_USER 'devloop-widget' è già l'utente agent di un'altra installazione "
                 f"di devloop dell'host ({sudoers}/devloop-agent-gadget)"),
                ({'agent_line': 'devloop-widget-agent ALL=(devloop-gadget-agent) '
                                'NOPASSWD:SETENV: \\'},
                 "AGENT_USER 'devloop-widget-agent' è già l'utente devloop"),
                ({'supervisor_line': 'devloop-widget-agent ALL=(devloop-gadget) NOPASSWD: \\'},
                 "AGENT_USER 'devloop-widget-agent' è già l'utente supervisor"),
                ({'supervisor_line': 'supervisor-gadget ALL=(supervisor-acme-devloop) '
                                     'NOPASSWD: \\'},
                 "SUPERVISOR_USER 'supervisor-acme-devloop' è già l'utente devloop di un'altra "
                 "installazione di devloop dell'host "
                 f"({sudoers}/devloop-supervisor-gadget): ogni progetto ha i suoi utenti "
                 '(supervisore e coordinatore si condividono solo nello stesso ruolo, fra '
                 'progetti dello stesso insieme di app, #643)')):
            # #643: the supervisor of another project in the same role is this project's only
            # within a set of apps (test_the_users_of_the_roles_are_shared_only_within_a_set_of_apps).
            with self.subTest(**kwargs):
                self.other_project(**kwargs)
                for script in ('host/setup-devloop.sh', 'host/check-host.sh'):
                    done = self.run_script(script, '--dry-run', '--params',
                                           str(self.project_params()))
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn(message, done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_supervisor_has_a_clone_per_project(self):
        # R1-4: the supervisor's clone is the project's; since #643 its key_dir is the set's.
        clone = self.home / 'supervisor/devloop-widget'
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                               str(self.project_params()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'git clone https://github.com/acme/widget.git {clone}\n', done.stdout)
        self.assertIn(f'{self.home}/supervisor/.ghapps\n', done.stdout)
        # Without PROJECT, the clone of before.
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                               str(self.params()))
        self.assertIn(f'git clone https://github.com/brushtyler/devloop.git '
                      f'{self.home}/supervisor/devloop\n', done.stdout)
        # A clone already there of another repository is another project's: never shared.
        (clone / '.git').mkdir(parents=True)
        config = clone / '.git/config'
        for url, refused in (('https://github.com/acme/gadget.git', True),
                             ('git@github.com:Acme/Widget.git', False),
                             ('https://github.com/acme/widget', False)):
            with self.subTest(url=url):
                config.write_text('[core]\n\tbare = false\n[remote "origin"]\n'
                                  f'\turl = {url}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n')
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(self.project_params()))
                if refused:
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn(f"{clone} è un clone di '{url}', non di acme/widget",
                                  done.stderr)
                else:
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn(f'ok: {clone} è già un clone di acme/widget', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_roles_of_a_project_with_its_source_get_a_clone_of_the_source(self):
        # #571: the managed repository of a project with SOURCE_REPO does not hold devloop, nor
        # scripts/supervisor-token.py and scripts/coordinator-token.py: supervisor and
        # coordinator get a clone of the source of the project, at its tag SOURCE_REF, and the
        # command that mints their tokens from it, with their key_dir and the project's state_dir.
        source = dict(SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0',
                      STATE_DIR='/var/lib/devloop/widget')
        copy = self.root_copy()
        params = self.project_params(COORDINATOR_OPS_DIR=copy, **source)
        sup, coord = self.home / 'supervisor', self.home / 'coordinator'
        for script, user, home, name in (
                ('host/setup-supervisor.sh', 'supervisor-acme-devloop', sup,
                 'supervisor-token.py'),
                ('host/setup-coordinator.sh', FAKE_COORDINATOR, coord, 'coordinator-token.py')):
            with self.subTest(script=script):
                done = self.run_script(script, '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                clone = home / 'devloop-source-widget'
                git = f'[dry-run] sudo -u {user} -H -- git'
                self.assertIn(f'{git} clone --quiet https://github.com/brushtyler/devloop.git '
                              f'{clone}\n', out)
                self.assertIn(f'{git} -C {clone} fetch --quiet --no-tags origin '
                              '+refs/tags/v1.2.0:refs/tags/v1.2.0\n', out)
                self.assertIn(f'{git} -C {clone} checkout --quiet --detach refs/tags/v1.2.0\n',
                              out)
                self.assertIn(f'dal clone {clone}' if script.endswith('supervisor.sh')
                              else f'dal suo clone ({clone})', out)
                # #643: the coordinator also clones the managed repository, where its session
                # starts, as the supervisor does.
                self.assertIn(f'{git} clone https://github.com/acme/widget.git '
                              f'{home}/{"devloop-widget" if user != FAKE_COORDINATOR else "widget"}'
                              '\n', out)
                self.assertIn(f'  DEVLOOP_APP_KEY_DIR={home}/.ghapps python3 '
                              f'scripts/{name} --state-dir /var/lib/devloop/widget -- <comando>\n',
                              out)
        # Without SOURCE_REPO the supervisor mints them from its clone of the managed repository,
        # which holds devloop, and no clone of the source is made.
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                               str(self.project_params()))
        self.assertIn(f'dal clone {sup}/devloop-widget,', done.stdout)
        self.assertNotIn('devloop-source', done.stdout)
        # A clone already there of another repository is refused; one of the source is reused.
        params = self.project_params(COORDINATOR_OPS_DIR=copy, **source)
        clone = sup / 'devloop-source-widget'
        (clone / '.git').mkdir(parents=True)
        for url, refused in (('https://github.com/acme/widget.git', True),
                             ('git@github.com:brushtyler/devloop.git', False)):
            with self.subTest(url=url):
                (clone / '.git/config').write_text(f'[remote "origin"]\n\turl = {url}\n')
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                if refused:
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn(f"{clone} è un clone di '{url}', non di brushtyler/devloop",
                                  done.stderr)
                else:
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn(f'ok: {clone} è già un clone di brushtyler/devloop', done.stdout)
                    self.assertNotIn('git clone --quiet', done.stdout)
                    self.assertIn(f'-C {clone} checkout --quiet --detach refs/tags/v1.2.0',
                                  done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_clone_of_each_role_of_a_private_repository_is_made_with_its_app(self):
        # #717: a dry run does not reach GitHub: beside the clone without credentials, the clone
        # with the role's app for a private repository, contents=read asked explicitly, from the
        # clone of the token script (the source's with SOURCE_REPO); with the clone already there,
        # its fetch. The source is cloned first: the token script is there.
        source = dict(SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0',
                      STATE_DIR='/var/lib/devloop/widget')
        params = self.project_params(COORDINATOR_OPS_DIR=self.root_copy(), **source)
        sup, coord = self.home / 'supervisor', self.home / 'coordinator'
        for script, role, user, home, clone in (
                ('host/setup-supervisor.sh', 'supervisor', 'supervisor-acme-devloop', sup,
                 sup / 'devloop-widget'),
                ('host/setup-coordinator.sh', 'coordinator', FAKE_COORDINATOR, coord,
                 coord / 'widget')):
            with self.subTest(script=script):
                done = self.run_script(script, '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                source_clone = home / 'devloop-source-widget'
                command = (f'[dry-run] sudo -u {user} -H -- env -C {source_clone} '
                           f'DEVLOOP_APP_KEY_DIR={home}/.ghapps /usr/bin/python3 '
                           f'scripts/{role}-token.py --state-dir /var/lib/devloop/widget '
                           '--perm contents=read -- /usr/bin/python3 scripts/role-git.py')
                self.assertIn(f'==> Clone di acme/widget per {user}\n'
                              f'  [dry-run] sudo -u {user} -H -- git clone '
                              f'https://github.com/acme/widget.git {clone}\n'
                              '  se acme/widget non si legge senza credenziali (repository '
                              f'privato, #717), il clone con l\'app {role} (contents: read):\n'
                              f'  {command} clone {clone}\n', out)
                self.assertLess(out.index(f'clone --quiet https://github.com/brushtyler/'
                                          f'devloop.git {source_clone}'),
                                out.index(f'==> Clone di acme/widget per {user}'))
                (clone / '.git').mkdir(parents=True)
                (clone / '.git/config').write_text(
                    '[remote "origin"]\n\turl = https://github.com/acme/widget.git\n')
                done = self.run_script(script, '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'  ok: {clone} è già un clone di acme/widget\n'
                              '  se acme/widget non si legge senza credenziali (repository '
                              f'privato, #717), il fetch con l\'app {role} (contents: read):\n'
                              f'  {command} fetch {clone}\n', done.stdout)
                self.assertNotIn(f'git clone https://github.com/acme/widget.git', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_clone_of_a_role_reads_github_to_choose_the_app(self):
        # #717, ensure_role_clone of ops/lib.sh outside a dry run: a repository that reads
        # without credentials is cloned as before; a private one with the role's app, once its
        # key and scripts/role-git.py are there, else a step to do; an existing clone of a
        # private repository is fetched, of a public one left as it is.
        self.fake_host('classic sudo', users=(FAKE_SUPERVISOR,))
        real_git = shutil.which('git')
        self.shim('git', 'for a in "$@"; do [ "$a" = ls-remote ] && exit "$OPS_TEST_LS"; done\n'
                         f'exec {shlex.quote(real_git)} "$@"')
        clone, keys, tokens = self.tmp / 'clone', self.tmp / 'keys', self.tmp / 'source'
        keys.mkdir()

        def ensure(public):
            env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                       OPS_TEST_CALLS=str(self.calls), OPS_TEST_LS='0' if public else '128',
                       LC_ALL='C.UTF-8')
            script = (f'. {shlex.quote(str(OPS / "lib.sh"))}; DRY_RUN=0; WARNINGS=0; '
                      'REPO=acme/widget; APP_PREFIX=acme-devloop-; STATE_PATH=/srv/state; '
                      f'ensure_role_clone supervisor {FAKE_SUPERVISOR} {clone} {keys} {tokens} '
                      'SUPERVISOR_CLONE')
            if self.calls.exists():
                self.calls.unlink()
            return subprocess.run([BASH, '-c', script], capture_output=True, text=True, env=env,
                                  stdin=subprocess.DEVNULL, timeout=60)

        sudo = f'sudo -u {FAKE_SUPERVISOR} -H --'
        app = (f'{sudo} env -C {tokens} DEVLOOP_APP_KEY_DIR={keys} /usr/bin/python3 '
               'scripts/supervisor-token.py --state-dir /srv/state --perm contents=read -- '
               '/usr/bin/python3 scripts/role-git.py')
        done = ensure(public=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.mutating_calls(),
                         [f'{sudo} git clone https://github.com/acme/widget.git {clone}'])
        # Private: without role-git.py in the clone of the token script, nothing but a step.
        done = ensure(public=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('  acme/widget non si legge senza credenziali: repository privato, il '
                      "clone con l'app supervisor (contents: read, #717)\n", done.stdout)
        self.assertIn(f'  da fare a mano: {tokens} non ha scripts/role-git.py', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        # Without the key of the role, a step too.
        (tokens / 'scripts').mkdir(parents=True)
        (tokens / 'scripts/role-git.py').write_text('')
        done = ensure(public=False)
        self.assertIn(f'  da fare a mano: copiare la chiave di acme-devloop-supervisor in {keys}, '
                      'poi rieseguire questo script', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        (keys / 'acme-devloop-supervisor.2026-11-27.private-key.pem').write_text('k')
        done = ensure(public=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.mutating_calls(), [f'{app} clone {clone}'])
        # The clone there: fetched with the app when private, left as it is when public.
        (clone / '.git').mkdir(parents=True)
        (clone / '.git/config').write_text(
            '[remote "origin"]\n\turl = https://github.com/acme/widget.git\n')
        done = ensure(public=False)
        self.assertIn(f'  ok: {clone} è già un clone di acme/widget\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [f'{app} fetch {clone}'])
        done = ensure(public=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.mutating_calls(), [])
        # A fetch that fails is a warning, and the script goes on.
        self.shim('sudo', 'echo "sudo $*" >> "$OPS_TEST_CALLS"; exit 1')
        done = ensure(public=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("  ATTENZIONE: il fetch di acme/widget con l'app acme-devloop-supervisor non "
                      'è riuscito', done.stdout)

    # The users of the host of this repository (#563): written in params.env beside PROJECT.
    HOST_USERS = {'DEVLOOP_USER': 'devloop', 'AGENT_USER': 'devloop-agent',
                  'SUPERVISOR_USER': 'supervisor', 'COORDINATOR_USER': 'coordinator'}

    # The paths of the host that params.env leaves to the defaults of PROJECT at step 10 of
    # ops/host/migrate.md: empty is unset for ops/lib.sh.
    PROJECT_DEFAULTS = dict.fromkeys(('SUDOERS_FILE', 'AGENT_SUDOERS_FILE',
                                      'COORDINATOR_SUDOERS_FILE', 'COORDINATOR_OPS_DIR',
                                      'COORDINATION_DIR'), '')

    def devloop_project(self, **paths):
        """The host of this repository after #563, with the moves of ops/host/migrate.md done:
        ``params.env`` as at its step 10 (PROJECT=devloop with the users, the supervisor's clone
        and the key_dirs of before written), the clones and the state_dir at their new paths,
        and the users already there (fake_host).

        The paths that are the defaults of PROJECT on the host (sudoers, mailbox, root's copy
        of the coordinator) are those of ``params`` under the temporary directory, and
        ``root_copy`` for the copy, unless ``paths`` sets them (PROJECT_DEFAULTS): the dry runs
        read them, and on the operator's host they exist (#566)."""
        if 'COORDINATOR_OPS_DIR' not in paths:
            paths['COORDINATOR_OPS_DIR'] = self.root_copy()
        home = self.home
        for clone in (home / 'devloop/devloop', home / 'supervisor/devloop'):
            (clone / '.git').mkdir(parents=True)
            (clone / '.git/config').write_text(
                '[remote "origin"]\n\turl = https://github.com/brushtyler/devloop.git\n')
        state = home / 'devloop/devloop/.devloop'
        state.mkdir()
        (state / 'run.log').touch()
        (state / 'config.local.toml').write_text(
            f'repo = "brushtyler/devloop"\nrepo_lock_dir = "{self.tmp / "locks/repos"}"\n')
        (state / 'project.toml').write_text('')
        self.fake_host('classic sudo', users=tuple(self.HOST_USERS.values()))
        return self.params(
            PROJECT='devloop', REPO='brushtyler/devloop', **self.HOST_USERS,
            DEVLOOP_HOME=str(home / 'devloop'), AGENT_HOME=str(home / 'devloop-agent'),
            SUPERVISOR_HOME=str(home / 'supervisor'), COORDINATOR_HOME=str(home / 'coordinator'),
            SUPERVISOR_CLONE=str(home / 'supervisor/devloop'),
            DEVLOOP_KEY_DIR=str(home / 'devloop/.ghapps'),
            SUPERVISOR_KEY_DIR=str(home / 'supervisor/.ghapps'),
            COORDINATOR_KEY_DIR=str(home / 'coordinator/.ghapps'),
            **paths)

    def test_the_project_devloop_gets_the_paths_of_the_host_of_its_project(self):
        # #563, #566: the paths params.env leaves unset are those of PROJECT, as ops/lib.sh
        # resolves them, whether they exist on the host or not. The check of the other
        # installations, which reads the host's units and sudoers, is not part of it.
        params = self.devloop_project(**self.PROJECT_DEFAULTS)
        self.assertEqual(self.resolved(params, 'SERVICE_NAME', 'DEVLOOP_USER', 'AGENT_USER',
                                       'SUDOERS_FILE', 'AGENT_SUDOERS_FILE',
                                       'COORDINATOR_SUDOERS_FILE', 'COORDINATOR_OPS_DIR',
                                       'COORDINATION_DIR'), {
            'SERVICE_NAME': 'devloop@devloop', 'DEVLOOP_USER': 'devloop',
            'AGENT_USER': 'devloop-agent',
            'SUDOERS_FILE': '/etc/sudoers.d/devloop-supervisor-devloop',
            'AGENT_SUDOERS_FILE': '/etc/sudoers.d/devloop-agent-devloop',
            'COORDINATOR_SUDOERS_FILE': '/etc/sudoers.d/devloop-coordinator-devloop',
            'COORDINATOR_OPS_DIR': '/usr/local/lib/devloop-coordinator-devloop',
            'COORDINATION_DIR': '/var/lib/devloop-coordination-devloop'})

    def test_this_host_as_the_project_devloop_keeps_its_users(self):
        # #563: PROJECT=devloop with the users of today gives the instance devloop@devloop, the
        # clones .../devloop and no new user, nor a key_dir or a supervisor's clone of PROJECT.
        # #566: the sudoers, the mailbox and root's copy are not the host's (devloop_project),
        # so the dry runs do not depend on them; the test above checks their defaults.
        params = self.devloop_project()
        home, systemd = self.home, self.tmp / 'systemd'
        sudoers, box = self.tmp / 'sudoers.d', self.tmp / 'coordination'
        clone, state = home / 'devloop/devloop', home / 'devloop/devloop/.devloop'
        before = self.tree()
        outs = {}
        for script in ('setup-devloop.sh', 'setup-agent-user.sh', 'setup-supervisor.sh',
                       'setup-coordinator.sh'):
            with self.subTest(script=script):
                done = self.run_script(f'host/{script}', '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                outs[script] = out = done.stdout
                # Only the watchdog of the roles (#602) and the sentinel of the roles at rest
                # (#684, its default of PROJECT), which the host has not yet.
                self.assertEqual([line for line in out.splitlines() if 'useradd' in line
                                  and not line.endswith(f' {FAKE_WATCHDOG}')
                                  and not line.endswith(' role-sentinel-devloop')], [])
                self.assertNotIn('.ghapps-devloop', out)
                self.assertNotIn('devloop-devloop', out)
                for old in ('devloop/ssdlc', 'supervisor/ssdlc', 'coordinator/ssdlc'):
                    self.assertNotIn(f'{home}/{old}', out)
                self.assertNotRegex(out, r'@[A-Z_]+@')
        out = outs['setup-devloop.sh']
        self.assertIn("ok: l'utente devloop esiste\n", out)
        self.assertIn(f'ok: {clone} è già un clone', out)
        self.assertIn(f'ok: {state} esiste\n', out)
        self.assertIn(f'scriverebbe {systemd}/devloop@.service (mode 644', out)
        self.assertIn(f'scriverebbe {systemd}/devloop@devloop.service.d/project.conf (mode 644',
                      out)
        for line in ('Description=devloop continuous loop (brushtyler/devloop)', 'User=devloop',
                     f'WorkingDirectory={clone}',
                     f'ExecStart=/usr/bin/python3 {clone}/scripts/devloop-pinned run',
                     f'StandardOutput=append:{state}/run.log'):
            self.assertIn(f'    | {line}\n', out)
        self.assertIn(f'install -d -m 700 -o devloop -g devloop {home}/devloop/.ghapps\n', out)
        self.assertNotIn(f'{systemd}/devloop.service', out)
        out = outs['setup-agent-user.sh']
        self.assertIn(f'scriverebbe {sudoers}/devloop-agent (mode 440', out)
        self.assertIn('    | devloop ALL=(devloop-agent) NOPASSWD:SETENV:', out)
        out = outs['setup-supervisor.sh']
        self.assertIn("ok: l'utente supervisor esiste\n", out)
        self.assertIn(f'scriverebbe {sudoers}/devloop-supervisor (mode 440', out)
        self.assertIn('    | supervisor ALL=(devloop) NOPASSWD:', out)
        self.assertIn('    /usr/bin/systemctl restart devloop@devloop, \\\n', out)
        self.assertIn(f'    /usr/bin/python3 {clone}/scripts/devloop-pinned tick --dry-run, \\\n',
                      out)
        self.assertIn(f'ok: {home}/supervisor/devloop è già un clone di brushtyler/devloop', out)
        self.assertIn(f'-o supervisor -g supervisor {home}/supervisor/.ghapps\n', out)
        self.assertIn(f'install -d -m 3770 -o root -g {GROUP} {box}\n', out)
        out = outs['setup-coordinator.sh']
        self.assertIn("ok: l'utente coordinator esiste\n", out)
        self.assertIn(f'scriverebbe {sudoers}/devloop-coordinator (mode 440', out)
        self.assertIn(f'install -d -m 755 -o root -g root {self.root_copy()}\n', out)
        self.assertIn('    /usr/bin/journalctl --no-pager -n 200 -u devloop@devloop, \\\n', out)
        self.assertIn(f'    /usr/bin/tail -n 200 {state}/run.log, \\\n', out)
        self.assertIn(f'  DEVLOOP_APP_KEY_DIR={home}/coordinator/.ghapps python3 '
                      f'scripts/coordinator-token.py --state-dir {state} -- <comando>\n', out)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def run_as_root(self, script, *args):
        """``script`` as the scripts see root (``id -u`` is 0), with the fakes of the host."""
        (self.bin / 'id').rename(self.bin / 'id-fake')
        self.shim('id', 'if [ "$#" = 1 ] && [ "$1" = -u ]; then echo 0; exit 0; fi\n'
                        'exec "$(dirname "$0")/id-fake" "$@"')
        return self.run_script(script, *args)

    def test_setup_project_runs_every_dry_run_first_in_order(self):
        # #643: one script for a project: the dry runs of setup-devloop.sh, setup-agent-user.sh,
        # setup-supervisor.sh and, with the coordinator, setup-coordinator.sh, in this order,
        # then the steps left by hand in one block. With --dry-run nothing else runs.
        params = self.devloop_project()
        before = self.tree()
        for args, scripts in (((), ('setup-devloop.sh', 'setup-agent-user.sh',
                                    'setup-supervisor.sh')),
                              (('--coordinator',), ('setup-devloop.sh', 'setup-agent-user.sh',
                                                    'setup-supervisor.sh',
                                                    'setup-coordinator.sh'))):
            with self.subTest(args=args):
                done = self.run_script('host/setup-project.sh', '--dry-run', '--params',
                                       str(params), *args)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                starts = [out.index(f'==> {script} --dry-run\n') for script in scripts]
                self.assertEqual(starts, sorted(starts))
                if 'setup-coordinator.sh' not in scripts:
                    self.assertNotIn('setup-coordinator.sh --dry-run', out)
                block = out[out.index('==> Passi a mano rimasti\n'):]
                self.assertGreater(block.index('==> Passi a mano rimasti'), -1)
                self.assertGreater(min(block.find(f'  [{s}] ') for s in scripts[:1]), 0)
                for line in out[:out.index('==> Passi a mano rimasti')].splitlines():
                    if line.startswith('  da fare a mano: '):
                        self.assertIn(line[len('  da fare a mano: '):], block)
                for step in ('ops/github/create-apps.html', 'check-host.sh --params',
                             'systemctl start devloop@devloop',
                             'start-role.sh --params'):
                    self.assertIn(step, block)
                self.assertIn('==> Fatto (--dry-run: niente eseguito)', out)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_project_inside_a_maintenance_says_maintenance_end(self):
        # #741: inside a maintenance of the host (#705) the steps left by hand end with
        # `maintenance end`, which restarts the service, instead of systemctl start and the
        # start of the roles. Only root's file is a maintenance (ops_maintenance).
        params = self.devloop_project()
        rest = self.tmp / 'coordination/rest'
        rest.mkdir(parents=True)
        for root in (False, True):
            with self.subTest(root=root):
                host_maintenance(self, rest, 1764115200, 1764122400, root=root)
                done = self.run_script('host/setup-project.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                block = done.stdout[done.stdout.index('==> Passi a mano rimasti\n'):]
                self.assertIn('check-host.sh --params', block)
                if not root:
                    self.assertIn('systemctl start devloop@devloop', block)
                    self.assertIn('start-role.sh --params', block)
                    self.assertNotIn('maintenance end', block)
                    continue
                self.assertIn('  - la fine della manutenzione (dal 2025-11-26T00:00:00Z, sezioni: '
                              'Il riposo dei ruoli (#684), scadenza 2025-11-26T02:00:00Z), finito '
                              'il passo: devloop --project devloop maintenance end, che riavvia '
                              'il servizio; i ruoli aspettano in manutenzione e non vanno '
                              'avviati\n', block)
                self.assertNotIn('systemctl start', block)
                self.assertNotIn('start-role.sh', block)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_project_asks_one_confirmation_after_the_dry_runs(self):
        # #643: the real runs come after every dry run and one confirmation; without a terminal
        # and without --yes nothing runs.
        params = self.devloop_project()
        before = self.tree()
        done = self.run_as_root('host/setup-project.sh', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('==> setup-supervisor.sh --dry-run\n', done.stdout)
        self.assertIn('serve una conferma e non c\'è un terminale; rieseguire con --yes',
                      done.stderr)
        self.assertNotIn('==> setup-devloop.sh\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_project_stops_on_a_failed_dry_run(self):
        # #643: a dry run that fails stops the script before any real run.
        params = self.devloop_project()
        (self.home / 'supervisor/devloop/.git/config').write_text(
            '[remote "origin"]\n\turl = https://github.com/acme/gadget.git\n')
        done = self.run_as_root('host/setup-project.sh', '--yes', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('setup-supervisor.sh --dry-run non riesce: nessuno script eseguito, niente '
                      'cambiato', done.stderr)
        self.assertNotIn('==> setup-devloop.sh\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_units_of_before_stop_the_scripts_until_they_are_removed(self):
        # #563: devloop.service of before names the same user: with PROJECT it is another
        # installation's, so the scripts stop until migrate.md removes it (step 11).
        params = self.devloop_project()
        (self.tmp / 'systemd').mkdir()
        unit = self.tmp / 'systemd/devloop.service'
        unit.write_text('[Service]\nUser=devloop\n')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("DEVLOOP_USER 'devloop' è già l'utente devloop di un'altra installazione di "
                      f'devloop dell\'host ({unit})', done.stderr)
        migrate = ' '.join((OPS / 'host/migrate.md').read_text(encoding='utf-8').split())
        self.assertIn("(`DEVLOOP_USER 'devloop' è già l'utente devloop di un'altra installazione "
                      "di devloop dell'host`)", migrate)
        unit.unlink()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_missing_params_file_is_explained(self):
        done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                               str(self.tmp / 'missing.env'))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('params.env.example', done.stderr)


@unittest.skipIf(BASH is None, 'bash is not installed')
class DevloopCommandTests(OpsTestCase):
    """The devloop command of the host (#588), ops/host/devloop-command as setup-devloop.sh
    renders it, on a temporary directory of the projects. Fakes: ``id -u`` says ``OPS_TEST_UID``
    (root by default), ``stat`` shows the directory of the projects and its files as owned by
    ``OPS_TEST_OWNER`` (root by default) with their real mode, and ``sudo`` records its directory
    and its arguments instead of running anything."""

    def setUp(self):
        super().setUp()
        self.projects = self.tmp / 'projects'
        self.projects.mkdir()
        self.projects.chmod(0o755)
        self.command = self.tmp / 'devloop'
        self.command.write_text(render('host/devloop-command',
                                       {'DEVLOOP_PROJECTS_DIR': str(self.projects)}))
        self.sudo = self.tmp / 'sudo-args'
        self.shim('id', '[ "$1" = -u ] && echo "${OPS_TEST_UID:-0}"')
        projects = shlex.quote(str(self.projects))
        self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {projects}|{projects}/*)
        echo "${{OPS_TEST_OWNER:-0}} $({shlex.quote(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
exec {shlex.quote(STAT)} "$@"''')
        self.shim('sudo', f'printf "%s\\0" "$PWD" "$@" > {shlex.quote(str(self.sudo))}')

    def project(self, name, user=None, launcher=None, extra='', service=None, box=None,
                ack='300', roles=None):
        """The file of the project ``name`` as setup-devloop.sh writes it, with its clone. Without
        ``service`` and ``box`` (#685), as it was written before #685: without SERVICE_NAME and
        COORDINATION_DIR, nor the state_dir and the parameters of the maintenance (#705).
        ``ack`` is MAINTENANCE_ACK_TIMEOUT; the state_dir is ``.devloop`` of the clone. Without
        ``roles``, the values of #748 (the users of the roles, WATCHDOG_OPS_DIR and
        ROLES_CHECKOUT), as it was written before #748."""
        clone = self.tmp / 'clones' / name
        clone.mkdir(parents=True)
        path = self.projects / f'params-{name}.env'
        text = render('host/devloop-command-project', {
            'DEVLOOP_USER': user or f'devloop-{name.strip("_")}', 'DEVLOOP_CLONE': str(clone),
            'DEVLOOP_PATH': f'/home/devloop-{name}/.local/bin:/usr/bin:/bin',
            'LAUNCHER_CMD': launcher or f'/usr/bin/python3 {clone}/scripts/devloop-pinned',
            'SERVICE_NAME': service or '', 'COORDINATION_DIR': str(box or ''),
            'STATE_PATH': str(clone / '.devloop'),
            'MAINTENANCE_TIMEOUT': '7200', 'MAINTENANCE_ACK_TIMEOUT': ack, **(roles or {})})
        if service is None:
            text = ''.join(line for line in text.splitlines(True)
                           if not line.startswith(('SERVICE_NAME=', 'COORDINATION_DIR=',
                                                   'STATE_PATH=', 'MAINTENANCE_')))
        if roles is None:
            text = ''.join(line for line in text.splitlines(True)
                           if not line.startswith(('SUPERVISOR_USER=', 'COORDINATOR_USER=',
                                                   'WATCHDOG_OPS_DIR=', 'ROLES_CHECKOUT=')))
        path.write_text(text + extra)
        path.chmod(0o644)
        return clone

    def devloop(self, *args, uid=0, owner=0, **environ):
        self.sudo.unlink(missing_ok=True)
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_UID=str(uid), OPS_TEST_OWNER=str(owner),
                   OPS_TEST_CALLS=str(self.calls), LC_ALL='C.UTF-8', **environ)
        if 'SUDO_UID' not in environ:
            env.pop('SUDO_UID', None)
        return subprocess.run([BASH, str(self.command), *args], capture_output=True, text=True,
                              env=env, stdin=subprocess.DEVNULL, timeout=60, cwd=self.tmp)

    def sudo_call(self):
        """The directory sudo ran in, and its arguments; None if it did not run."""
        if not self.sudo.exists():
            return None
        cwd, *args = self.sudo.read_text().split('\0')[:-1]
        return cwd, args

    def launched(self, clone, user, project, *args):
        return (str(clone), ['-u', user, '-H', '--', '/usr/bin/env',
                             f'PATH=/home/devloop-{project}/.local/bin:/usr/bin:/bin',
                             'PYTHONUNBUFFERED=1', '/usr/bin/python3',
                             f'{clone}/scripts/devloop-pinned', *args])

    def test_the_command_passes_with_bash_n(self):
        done = subprocess.run([BASH, '-n', str(self.command)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.command.read_text().splitlines()[0], '#!/bin/bash')

    def test_the_only_project_is_the_default(self):
        clone = self.project('_default', user='devloop')
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(),
                         self.launched(clone, 'devloop', '_default', 'pin', 'origin/main'))
        # Subcommand and arguments as they are, options of devloop's included.
        done = self.devloop('follow', 'issue-12', '--project', 'x', '--help')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(), self.launched(
            clone, 'devloop', '_default', 'follow', 'issue-12', '--project', 'x', '--help'))
        # And by its name.
        done = self.devloop('--project', '_default', 'status')
        self.assertEqual(self.sudo_call(), self.launched(clone, 'devloop', '_default', 'status'))

    def test_the_project_is_chosen_with_project(self):
        widget = self.project('widget')
        gadget = self.project('gadget')
        for args, clone, name in ((('--project', 'widget'), widget, 'widget'),
                                  (('--project=gadget',), gadget, 'gadget'),
                                  (('--project', 'widget', '--'), widget, 'widget')):
            with self.subTest(args=args):
                done = self.devloop(*args, 'status')
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.sudo_call(),
                                 self.launched(clone, f'devloop-{name}', name, 'status'))

    def test_several_projects_without_project_are_refused_and_listed(self):
        self.project('widget')
        self.project('gadget')
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stderr, 'devloop: più progetti installati (gadget, widget): '
                                      'sceglierne uno con --project NOME\n')
        self.assertIsNone(self.sudo_call())
        done = self.devloop('--project', 'other', 'status')
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stderr, 'devloop: il progetto other non è installato (progetti: '
                                      'gadget, widget)\n')
        for name in ('../widget', 'Widget', '_x', 'widget '):
            with self.subTest(name=name):
                done = self.devloop('--project', name, 'status')
                self.assertEqual(done.returncode, 2)
                self.assertIn('nome di progetto non valido', done.stderr)
        self.assertIsNone(self.sudo_call())

    def test_no_project_is_refused(self):
        done = self.devloop('status')
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stderr, f'devloop: nessun progetto installato in {self.projects} '
                                      '(setup-devloop.sh)\n')
        self.projects.rmdir()
        done = self.devloop('status')
        self.assertEqual(done.returncode, 2)
        self.assertIn('non esiste (setup-devloop.sh)', done.stderr)
        self.assertIsNone(self.sudo_call())

    def test_the_launcher_of_the_unit_with_its_state_dir(self):
        clone = self.tmp / 'clones/widget'
        launcher = (f'/usr/bin/env -C {clone} /usr/bin/python3 /usr/local/lib/devloop/widget/'
                    'devloop-pinned --state-dir /var/lib/devloop/widget')
        self.project('widget', launcher=launcher)
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(), (str(clone), [
            '-u', 'devloop-widget', '-H', '--', '/usr/bin/env',
            'PATH=/home/devloop-widget/.local/bin:/usr/bin:/bin', 'PYTHONUNBUFFERED=1',
            *launcher.split(), 'pin', 'origin/main']))

    def test_another_user_runs_it_again_with_sudo(self):
        self.project('widget')
        done = self.devloop('--project', 'widget', 'status', uid=1000)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(), (str(self.tmp), [
            '--', str(self.command), '--project', 'widget', 'status']))

    def test_the_help_and_a_missing_subcommand(self):
        done = self.devloop('--help', uid=1000)
        self.assertEqual(done.returncode, 0)
        self.assertIn('Uso: devloop [--project NOME] <sottocomando> [argomenti...]', done.stdout)
        self.assertIsNone(self.sudo_call())
        self.project('widget')
        done = self.devloop('--project', 'widget')
        self.assertEqual(done.returncode, 2)
        self.assertIn('Uso: devloop', done.stderr)
        self.assertIsNone(self.sudo_call())

    def test_files_that_others_can_change_are_refused(self):
        # Root runs what they say: a directory or a file not root's, or that others can write.
        self.project('widget')
        done = self.devloop('status', owner=1000)
        self.assertEqual(done.returncode, 2)
        self.assertIn(f'{self.projects} deve essere di root e non scrivibile da altri',
                      done.stderr)
        for path, mode in ((self.projects, 0o775), (self.projects / 'params-widget.env', 0o666)):
            with self.subTest(path=path):
                path.chmod(mode)
                done = self.devloop('status')
                self.assertEqual(done.returncode, 2)
                self.assertIn(f'{path} deve essere di root e non scrivibile da altri',
                              done.stderr)
                path.chmod(0o755 if path.is_dir() else 0o644)
        self.assertIsNone(self.sudo_call())

    def test_the_file_of_a_project_is_read_not_run(self):
        for extra, why in (('DEVLOOP_USER=root\n', "DEVLOOP_USER non valido: 'root'"),
                           ('touch /tmp/x\n', 'riga non riconosciuta: touch /tmp/x'),
                           ('PATH=/tmp\n', 'riga non riconosciuta: PATH'),
                           ('LAUNCHER_CMD=/bin/sh -c "id"\n', 'LAUNCHER_CMD non valido'),
                           ('DEVLOOP_CLONE=$(id)\n', 'DEVLOOP_CLONE non valido')):
            with self.subTest(extra=extra):
                shutil.rmtree(self.tmp / 'clones', ignore_errors=True)
                self.project('widget', extra=extra)
                done = self.devloop('status')
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
                self.assertIsNone(self.sudo_call())

    # The pause of the operator (#685) -----------------------------------------------------

    def paused_project(self, name='widget', service='devloop@widget'):
        """A project with the service and the mailbox of #685 in its file, and the directory of
        the rest of the roles. ``systemctl`` records whether the pause is there when it runs;
        ``chmod`` is the real one (the pause is 644)."""
        box = self.tmp / f'coordination-{name}'
        (box / 'rest').mkdir(parents=True)
        # Both sticky, as setup-supervisor.sh leaves them (#685).
        box.chmod(0o3770)
        (box / 'rest').chmod(0o3770)
        self.project(name, service=service, box=box)
        (self.bin / 'chmod').unlink(missing_ok=True)
        pause = box / 'rest/pause'
        self.shim('systemctl', f'''if [ -e {shlex.quote(str(pause))} ]; then at=paused; else at=running; fi
echo "systemctl $* ($at)" >> "$OPS_TEST_CALLS"''')
        return pause

    def test_pause_writes_the_pause_then_stops_the_service_and_resume_undoes_it(self):
        pause = self.paused_project()
        before = int(time.time())
        done = self.devloop('--project', 'widget', 'pause')
        self.assertEqual(done.returncode, 0, done.stderr)
        start, reason = pause.read_text().split()
        self.assertLessEqual(before, int(start))
        self.assertEqual(reason, 'pausa')
        self.assertEqual(stat.S_IMODE(pause.stat().st_mode), 0o644)
        # The pause first: the roles do not wake on the stopped service, and a loop that sees it
        # starts no other tick.
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused)'])
        self.assertIn('devloop: progetto widget in pausa dal ', done.stdout)
        self.assertIn('devloop: devloop@widget fermo e i ruoli in pausa; per riprendere: '
                      'devloop --project widget resume\n', done.stdout)
        # Nothing of the launcher runs, and no temporary file is left.
        self.assertIsNone(self.sudo_call())
        self.assertEqual(sorted(p.name for p in pause.parent.iterdir()), ['pause'])
        # The resume: the pause goes first, then the service starts.
        done = self.devloop('--project', 'widget', 'resume')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(pause.exists())
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused)',
                                                 'systemctl start devloop@widget (running)'])
        self.assertIn('devloop: pausa del progetto widget tolta\n', done.stdout)
        self.assertIn('devloop: devloop@widget avviato; i ruoli in pausa si svegliano\n',
                      done.stdout)
        # A resume without a pause starts the service all the same (a resume that stopped half
        # way, run again).
        done = self.devloop('--project', 'widget', 'resume')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('il progetto widget non era in pausa', done.stdout)

    def test_a_pause_again_keeps_the_start_of_the_pause_of_root(self):
        pause = self.paused_project()
        pause.write_text('1764115200 pausa\n')
        # The file of root (a fake stat): the same pause.
        projects = shlex.quote(str(self.projects))
        self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {projects}|{projects}/*)
        echo "0 $({shlex.quote(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
if [ "$1" = -c ] && [ "$2" = %u ] && [ "$4" = {shlex.quote(str(pause))} ]; then echo 0; exit 0; fi
exec {shlex.quote(STAT)} "$@"''')
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('devloop: il progetto widget è già in pausa dal 2025-11-26T00:00:00Z\n',
                      done.stdout)
        self.assertEqual(pause.read_text(), '1764115200 pausa\n')
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused)'])

    def test_a_pause_written_by_another_user_is_replaced(self):
        # A role writes in rest/: its file is no pause, and the operator's takes its place.
        pause = self.paused_project()
        pause.write_text('1 pausa\n')
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotEqual(pause.read_text(), '1 pausa\n')
        self.assertIn('devloop: progetto widget in pausa dal ', done.stdout)

    def test_pause_needs_the_sticky_bit_on_the_box_and_on_rest(self):
        # Without it, a role, which writes in both, would rename rest/ (or the pause) and the
        # pause would vanish from the path that devloop and the roles read.
        pause = self.paused_project()
        box = pause.parent.parent
        for path in (box, pause.parent):
            with self.subTest(path=path.name):
                path.chmod(0o2770)
                done = self.devloop('pause')
                self.assertEqual(done.returncode, 2)
                self.assertIn('devono avere lo sticky bit (3770), o un ruolo toglierebbe la pausa: '
                              'rieseguire setup-supervisor.sh e setup-coordinator.sh '
                              '(ops/host/migrate.md, "La pausa dell\'operatore (#685)")',
                              done.stderr)
                self.assertFalse(pause.exists())
                path.chmod(0o3770)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_directory_in_place_of_the_pause_stops_pause_before_the_service(self):
        # mv would move the pause into it, and no reader would see a pause: the command stops,
        # and the service runs on.
        pause = self.paused_project()
        pause.mkdir()
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 2)
        self.assertIn(f'{pause} è una directory, non la pausa dell\'operatore: toglierla',
                      done.stderr)
        self.assertEqual(list(pause.iterdir()), [])
        self.assertEqual(sorted(p.name for p in pause.parent.iterdir()), ['pause'])
        self.assertEqual(self.mutating_calls(), [])
        # A link to a directory is replaced, not followed: the pause is a file, and the
        # directory it pointed to stays empty.
        pause.rmdir()
        elsewhere = self.tmp / 'elsewhere'
        elsewhere.mkdir()
        pause.symlink_to(elsewhere)
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(pause.is_symlink())
        self.assertTrue(pause.is_file())
        self.assertEqual(pause.read_text().split()[1:], ['pausa'])
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused)'])

    def test_only_the_operator_pauses_and_resumes(self):
        # Another user runs it again with sudo, which asks the operator's credentials: no role
        # has a rule of sudo for this command (sudoers-supervisor, sudoers-coordinator).
        pause = self.paused_project()
        for subcommand in ('pause', 'resume'):
            with self.subTest(subcommand=subcommand):
                done = self.devloop('--project', 'widget', subcommand, uid=1000)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.sudo_call(), (str(self.tmp), [
                    '--', str(self.command), '--project', 'widget', subcommand]))
                self.assertFalse(pause.exists())
        self.assertEqual(self.mutating_calls(), [])
        for sudoers in ('sudoers-supervisor', 'sudoers-coordinator', 'sudoers-agent'):
            text = (OPS / 'host' / sudoers).read_text()
            self.assertNotIn('@DEVLOOP_COMMAND@', text)
            self.assertNotIn(' pause', text)
            self.assertNotIn(' resume', text)

    def test_pause_needs_the_new_file_of_the_project_and_no_arguments(self):
        # A file of the project written before #685: the other subcommands work as before.
        clone = self.project('widget')
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 2)
        self.assertIn('mancano SERVICE_NAME e COORDINATION_DIR, che pause usa: rieseguire '
                      'setup-devloop.sh', done.stderr)
        done = self.devloop('status')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(),
                         self.launched(clone, 'devloop-widget', 'widget', 'status'))
        shutil.rmtree(self.tmp / 'clones')
        self.paused_project()
        done = self.devloop('pause', 'now')
        self.assertEqual(done.returncode, 2)
        self.assertIn('pause non vuole argomenti', done.stderr)
        for extra, why in (('SERVICE_NAME=devloop;id\n', 'SERVICE_NAME non valido'),
                           ('COORDINATION_DIR=$(id)\n', 'COORDINATION_DIR non valido')):
            with self.subTest(extra=extra):
                path = self.projects / 'params-widget.env'
                path.write_text(path.read_text() + extra)
                done = self.devloop('pause')
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
                path.write_text(''.join(line for line in path.read_text().splitlines(True)
                                        if line != extra))
        # Without the directory of the rest of the roles (#684) there is no pause.
        (self.tmp / 'coordination-widget/rest').rmdir()
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 2)
        self.assertIn('la directory del riposo dei ruoli', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    # The maintenance of the host (#705) ---------------------------------------------------

    SECTIONS = 'Il riposo dei ruoli (#684), La pausa dell\'operatore (#685)'

    def maintained_project(self, ack='1', stop_seconds=0):
        """A project with the service and the mailbox (#685), for the maintenance. ``systemctl``
        records what the maintenance file says when it runs, and its stop takes
        ``stop_seconds``; its ``is-active`` fails while ``self.inactive`` exists (#739: the
        loop exited right after the start); ``logger`` records its arguments."""
        box = self.tmp / 'coordination-widget'
        (box / 'rest').mkdir(parents=True)
        box.chmod(0o3770)
        (box / 'rest').chmod(0o3770)
        clone = self.project('widget', service='devloop@widget', box=box, ack=ack)
        (self.bin / 'chmod').unlink(missing_ok=True)
        self.rest = box / 'rest'
        # The overlay with [run] rest_dir, from which devloop run and devloop pin read the
        # maintenance (#729).
        self.overlay = clone / '.devloop/config.local.toml'
        self.overlay.parent.mkdir()
        self.overlay.write_text(f'[run]\nrest_dir = "{self.rest}"\n')
        maintenance = self.rest / 'maintenance'
        quoted = shlex.quote(str(maintenance))
        self.inactive = self.tmp / 'inactive'
        self.shim('systemctl', f'''if [ -e {quoted} ]; then at="$(cut -d' ' -f2,3 {quoted})"; else at=none; fi
echo "systemctl $* ($at)" >> "$OPS_TEST_CALLS"
[ "$1" = stop ] && [ "$2" = devloop@widget ] && sleep {stop_seconds}
[ "$1" = is-active ] && [ -e {shlex.quote(str(self.inactive))} ] && exit 3
exit 0''')
        self.shim('logger', f'echo "$*" >> {shlex.quote(str(self.tmp / "logger"))}')
        return maintenance

    def as_root(self, *paths):
        """``stat -c %u`` shows ``paths`` as root's files, the projects as before."""
        projects = shlex.quote(str(self.projects))
        cases = '|'.join(shlex.quote(str(p)) for p in paths) or '/nothing-of-root'
        self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {projects}|{projects}/*)
        echo "0 $({shlex.quote(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
if [ "$1" = -c ] && [ "$2" = %u ] && [ "$3" = -- ]; then
    case "$4" in {cases}) echo 0; exit 0 ;; esac
fi
exec {shlex.quote(STAT)} "$@"''')

    def hold_lock(self, role):
        """The lock of ``role``'s wait held, as role-wait.sh holds it."""
        lock = self.rest / f'{role}.lock'
        lock.touch()
        proc = subprocess.Popen(['flock', '-x', str(lock), 'sleep', '60'])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        deadline = time.time() + 10
        while subprocess.run(['flock', '-n', '-s', str(lock), 'true']).returncode == 0:
            self.assertLess(time.time(), deadline, 'the lock is not held')
            time.sleep(0.05)

    def test_maintenance_start_creates_the_state_stops_the_service_and_counts_from_the_stop(self):
        maintenance = self.maintained_project(stop_seconds=2)
        before = int(time.time())
        done = self.devloop('--project', 'widget', 'maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        start, word, expiry, sections = maintenance.read_text().rstrip('\n').split(' ', 3)
        self.assertLessEqual(before, int(start))
        self.assertEqual((word, sections), ('manutenzione', self.SECTIONS))
        self.assertEqual(stat.S_IMODE(maintenance.stat().st_mode), 0o644)
        # The maintenance first, without the expiry while the service stops; the expiry is two
        # hours after the stop, not after the start.
        calls = self.mutating_calls()
        self.assertEqual(calls[0], 'systemctl stop devloop@widget (manutenzione -)')
        self.assertGreaterEqual(int(expiry) - int(start), 7200 + 2)
        self.assertLessEqual(int(expiry), int(time.time()) + 7200)
        # The notice of the expiry is the timer of setup-devloop.sh, not one of start: nothing
        # else changes on the host.
        self.assertEqual(calls, ['systemctl stop devloop@widget (manutenzione -)'])
        self.assertIn(f'devloop: progetto widget in manutenzione dal ', done.stdout)
        self.assertIn(f'la manutenzione scade alle ', done.stdout)
        # Nothing of the launcher, no temporary file left.
        self.assertIsNone(self.sudo_call())
        self.assertEqual(sorted(p.name for p in self.rest.iterdir()), ['maintenance'])

    def test_maintenance_start_shows_the_roles_and_goes_on_after_the_timeout(self):
        self.maintained_project(ack='2')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('devloop: il supervisor non aspetta ancora in manutenzione\n', done.stdout)
        self.assertIn('devloop: il coordinator non aspetta ancora in manutenzione\n', done.stdout)
        self.assertIn('devloop: aspetto al più 2s che supervisor coordinator confermino '
                      '(MAINTENANCE_ACK_TIMEOUT)\n', done.stdout)
        unconfirmed = ('non hanno confermato entro 2s di aspettare in manutenzione: supervisor '
                       'coordinator; la manutenzione prosegue comunque')
        self.assertIn(unconfirmed, done.stdout)
        # The log of the system says it too.
        self.assertIn(unconfirmed, (self.tmp / 'logger').read_text())
        self.assertIn('devloop: il progetto widget è in manutenzione; alla fine del passo: '
                      'devloop --project widget maintenance end\n', done.stdout)

    def test_maintenance_start_waits_for_the_ok_of_the_roles(self):
        self.maintained_project(ack='30')
        # The supervisor already waits in maintenance: its state and its lock.
        (self.rest / 'supervisor').write_text(f'{int(time.time()) + 5} manutenzione\n')
        self.hold_lock('supervisor')
        # A state of before the maintenance is no ok; the coordinator confirms while start waits.
        (self.rest / 'coordinator').write_text('1 manutenzione\n')

        def confirm():
            (self.rest / 'coordinator').write_text(f'{int(time.time())} manutenzione\n')
            self.hold_lock('coordinator')
        timer = threading.Timer(1.5, confirm)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.time()
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertLess(time.time() - started, 25)
        self.assertIn('devloop: il supervisor aspetta già in manutenzione\n', done.stdout)
        self.assertIn('devloop: il coordinator non aspetta ancora in manutenzione\n', done.stdout)
        self.assertIn('devloop: il coordinator aspetta in manutenzione\n', done.stdout)
        self.assertIn('devloop: tutti i ruoli aspettano in manutenzione\n', done.stdout)

    def test_maintenance_start_waits_for_a_pin_in_progress(self):
        # A pin that holds the lock of the pins passed its check before the maintenance: start
        # returns only once it has ended (devloop pin checks the maintenance again under that
        # lock, just before current moves, and refuses).
        self.maintained_project()
        state = self.tmp / 'clones/widget/.devloop'
        lock = state / 'pin.lock'
        lock.touch()
        pin = subprocess.Popen(['flock', '-x', str(lock), 'sleep', '3'])
        self.addCleanup(pin.wait)
        self.addCleanup(pin.kill)
        deadline = time.time() + 10
        while subprocess.run(['flock', '-n', '-s', str(lock), 'true']).returncode == 0:
            self.assertLess(time.time(), deadline, 'the lock of the pins is not held')
            time.sleep(0.05)
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIsNotNone(pin.poll(), 'start returned while the pin held its lock')
        self.assertIn('devloop: un pin è in corso: aspetto al più 600s che finisca', done.stdout)
        self.assertIn('il pin in corso è finito: da qui nessun pin sposta la copia fissata',
                      done.stdout)
        # The maintenance first, then the service stopped, then the wait.
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (manutenzione -)'])
        # Without a pin in progress, no wait (the lock free, or no lock at all).
        self.calls.unlink()
        (self.rest / 'maintenance').unlink()
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn('un pin è in corso', done.stdout)

    def test_maintenance_start_fails_when_the_pin_in_progress_does_not_end(self):
        # A pin still holding the lock of the pins after PIN_WAIT may have passed its last check
        # of the maintenance and move current later: start fails, the maintenance stays and the
        # service stays stopped, and the step on the host does not begin. PIN_WAIT shortened to
        # one second in the rendered command.
        text = self.command.read_text()
        self.assertIn('\nPIN_WAIT=600\n', text)
        self.command.write_text(text.replace('\nPIN_WAIT=600\n', '\nPIN_WAIT=1\n'))
        maintenance = self.maintained_project(ack='30')
        state = self.tmp / 'clones/widget/.devloop'
        lock = state / 'pin.lock'
        lock.touch()
        pin = subprocess.Popen(['flock', '-x', str(lock), 'sleep', '30'])
        self.addCleanup(pin.wait)
        self.addCleanup(pin.kill)
        deadline = time.time() + 10
        while subprocess.run(['flock', '-n', '-s', str(lock), 'true']).returncode == 0:
            self.assertLess(time.time(), deadline, 'the lock of the pins is not held')
            time.sleep(0.05)
        started = time.time()
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2, done.stdout)
        # It does not wait for the ok of the roles: it stops at the pin.
        self.assertLess(time.time() - started, 20)
        self.assertIsNone(pin.poll(), 'the pin ended before the timeout')
        self.assertIn('devloop: un pin è in corso: aspetto al più 1s che finisca', done.stdout)
        self.assertIn("il pin in corso non è finito entro 1s: può ancora spostare la copia "
                      "fissata, il passo sull'host non comincia", done.stdout)
        self.assertIn(f'maintenance start non riuscito: un pin tiene ancora {lock}', done.stderr)
        self.assertIn('devloop --project widget maintenance end', done.stderr)
        self.assertNotIn('aspetta già in manutenzione', done.stdout)
        self.assertNotIn('è in manutenzione; alla fine del passo', done.stdout)
        # The maintenance stays, with its expiry, and the service stays stopped.
        self.assertTrue(maintenance.exists())
        self.assertNotEqual(maintenance.read_text().split(' ')[2], '-')
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (manutenzione -)'])
        self.assertIn('il pin in corso non è finito entro 1s', (self.tmp / 'logger').read_text())

    def test_maintenance_start_needs_the_state_dir_of_the_project(self):
        maintenance = self.maintained_project()
        path = self.projects / 'params-widget.env'
        path.write_text(''.join(line for line in path.read_text().splitlines(True)
                                if not line.startswith('STATE_PATH=')))
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2)
        self.assertIn('manca STATE_PATH, o non è valido, che maintenance start usa: rieseguire '
                      'setup-devloop.sh', done.stderr)
        self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_maintenance_start_needs_rest_dir_in_the_overlay(self):
        # #729: devloop run and devloop pin read the maintenance from [run] rest_dir of the
        # overlay. Without it, or with another directory, a service started during the
        # maintenance would tick and pin as if there were none: start refuses, naming the key,
        # before it writes anything or stops the service.
        maintenance = self.maintained_project()
        hint = (f'scrivere in [run] rest_dir = "{self.rest}" (ops/host/migrate.md, "Il riposo '
                'dei ruoli (#684)", passo 3)')
        # A '..' that os.path.normpath would drop on the text, while devloop/rest.py opens the
        # path as it is: after a missing directory it does not resolve, and after a symbolic link
        # it reaches the parent of the link's target, here another directory with its rest/.
        box = self.rest.parent
        elsewhere = self.tmp / 'elsewhere'
        (elsewhere / 'deep').mkdir(parents=True)
        (elsewhere / 'rest').mkdir()
        (box / 'jump').symlink_to(elsewhere / 'deep')
        dots = 'con un componente ".." che devloop run e devloop pin risolvono sul filesystem'
        for text, why in (
                (f'[run]\nrest_dir = "{box}/missing/../rest"\n',
                 f'ha [run] rest_dir = "{box}/missing/../rest", {dots}'),
                (f'[run]\nrest_dir = "{box}/jump/../rest"\n',
                 f'ha [run] rest_dir = "{box}/jump/../rest", {dots}'),
                ('[run]\nrest_dir = "rest"\n',
                 'ha [run] rest_dir = "rest", non la directory del riposo'),
                (None, 'non esiste o non è un file regolare, quindi non ha [run] rest_dir'),
                ('[agent_user]\nname = "devloop-agent"\n', 'non ha [run] rest_dir'),
                ('[run]\nalert_issue = 7\n', 'non ha [run] rest_dir'),
                ('[run]\nrest_dir = ""\n', 'non ha [run] rest_dir'),
                ('[run]\nrest_dir = "/elsewhere/rest"\n',
                 'ha [run] rest_dir = "/elsewhere/rest", non la directory del riposo'),
                ('[run\n', 'non si legge (un TOML non valido?)')):
            with self.subTest(overlay=text):
                if text is None:
                    self.overlay.unlink()
                else:
                    self.overlay.write_text(text)
                done = self.devloop('maintenance', 'start', self.SECTIONS)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn(f'devloop: {self.overlay} {why}', done.stderr)
                self.assertIn('devloop run e devloop pin non leggerebbero la manutenzione, che '
                              'non si apre', done.stderr)
                self.assertIn(hint, done.stderr)
                self.assertFalse(maintenance.exists())
                self.assertEqual(self.mutating_calls(), [])
        # The same directory, written with a trailing slash, is rest_dir.
        self.overlay.write_text(f'[run]\nrest_dir = "{self.rest}/"\n')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(maintenance.exists())

    def test_maintenance_start_refuses_an_open_maintenance_or_pause(self):
        maintenance = self.maintained_project()
        pause = self.rest / 'pause'
        self.as_root(maintenance, pause)
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2)
        self.assertIn('il progetto widget è già in manutenzione (dal 2025-11-26T00:00:00Z, '
                      'sezioni: Il riposo (#684), scadenza 2025-11-26T02:00:00Z): chiuderla con '
                      'devloop --project widget maintenance end', done.stderr)
        self.assertEqual(maintenance.read_text(),
                         '1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        maintenance.unlink()
        pause.write_text('1764115200 pausa\n')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2)
        self.assertIn('il progetto widget è in pausa dal 2025-11-26T00:00:00Z: la manutenzione '
                      'non si apre durante la pausa dell\'operatore', done.stderr)
        self.assertFalse(maintenance.exists())
        pause.unlink()
        # A file of another user in its place: created exclusively, the command stops.
        self.as_root()
        maintenance.write_text('1 manutenzione - x\n')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2)
        self.assertIn("c'è ma non è una manutenzione di root: toglierlo", done.stderr)
        self.assertEqual(maintenance.read_text(), '1 manutenzione - x\n')
        self.assertEqual(self.mutating_calls(), [])
        # The sections: one argument, a line of text.
        maintenance.unlink()
        for args, why in ((('start',), 'maintenance start vuole le sezioni'),
                          (('start', 'a', 'b'), 'maintenance start vuole le sezioni'),
                          (('start', 'a\nb'), 'le sezioni sono una riga di testo'),
                          (('start', '   '), 'le sezioni sono una riga di testo'),
                          (('now',), 'maintenance vuole start'),
                          (('end', 'now'), 'maintenance end non vuole argomenti')):
            with self.subTest(args=args):
                done = self.devloop('maintenance', *args)
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
        self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_maintenance_end_removes_it_and_starts_the_service_unless_paused(self):
        maintenance = self.maintained_project()
        pause = self.rest / 'pause'
        self.as_root(maintenance, pause)
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        # The wait after the start (#739), recorded instead of slept.
        self.shim('sleep', 'echo "sleep $*" >> "$OPS_TEST_CALLS"')
        started = ['systemctl start devloop@widget (none)', 'sleep 5',
                   'systemctl is-active --quiet devloop@widget (none)']
        done = self.devloop('maintenance', 'end')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), started)
        self.assertIn('devloop: manutenzione del progetto widget tolta (dal '
                      '2025-11-26T00:00:00Z, sezioni: Il riposo (#684)', done.stdout)
        self.assertIn('devloop: devloop@widget avviato e attivo dopo 5 secondi; i ruoli in '
                      'manutenzione si svegliano\n', done.stdout)
        # A pause of the operator in the meantime wins: the service stays stopped.
        self.calls.unlink()
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        pause.write_text('1764118800 pausa\n')
        done = self.devloop('maintenance', 'end')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(maintenance.exists())
        self.assertTrue(pause.exists())
        self.assertEqual(self.mutating_calls(), [])
        self.assertIn('la pausa dell\'operatore vince, devloop@widget resta fermo', done.stdout)
        # And the resume of that pause does not start the service during a maintenance.
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        done = self.devloop('resume')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(pause.exists())
        self.assertTrue(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [])
        self.assertIn('devloop@widget resta fermo fino a devloop --project widget maintenance '
                      'end', done.stdout)
        # Without a maintenance, end starts the service all the same (an end run again).
        maintenance.unlink()
        done = self.devloop('maintenance', 'end')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('il progetto widget non era in manutenzione', done.stdout)
        self.assertEqual(self.mutating_calls(), started)

    def test_maintenance_end_fails_when_the_service_does_not_stay_active(self):
        # Type=simple (#739): systemctl start succeeds as soon as the process starts, also when
        # the loop exits right after with an error. end waits 5 seconds and checks is-active.
        maintenance = self.maintained_project()
        self.as_root(maintenance)
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        self.shim('sleep', 'echo "sleep $*" >> "$OPS_TEST_CALLS"')
        self.inactive.touch()
        done = self.devloop('maintenance', 'end')
        self.assertEqual(done.returncode, 2, done.stdout)
        # The maintenance is removed all the same: the procedure for a failed end reopens it.
        self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [
            'systemctl start devloop@widget (none)', 'sleep 5',
            'systemctl is-active --quiet devloop@widget (none)'])
        self.assertNotIn('avviato', done.stdout)
        self.assertIn('devloop: devloop@widget non è attivo 5 secondi dopo l\'avvio: la '
                      'manutenzione è tolta, il servizio no; controllare run.log dello state_dir '
                      'e journalctl -u devloop@widget\n', done.stderr)
        self.assertIn('progetto widget: devloop@widget non è attivo 5 secondi dopo',
                      (self.tmp / 'logger').read_text())

    def test_the_expiry_tells_the_operator_with_devloop_notify(self):
        # The timer of setup-devloop.sh runs maintenance expired every 5 minutes, also after a
        # reboot: the notice does not depend on maintenance start.
        maintenance = self.maintained_project()
        self.as_root(maintenance)
        now = int(time.time())
        # No maintenance, or one not expired yet (also one whose service is being stopped):
        # nothing, in silence.
        for text in (None, f'{now - 60} manutenzione {now + 7000} Il riposo (#684)\n',
                     f'{now - 60} manutenzione - Il riposo (#684)\n'):
            with self.subTest(maintenance=text):
                maintenance.unlink(missing_ok=True)
                if text:
                    maintenance.write_text(text)
                done = self.devloop('maintenance', 'expired')
                self.assertEqual((done.returncode, done.stdout), (0, ''), done.stderr)
                self.assertIsNone(self.sudo_call())
        maintenance.write_text(f'{now - 7300} manutenzione {now - 100} Il riposo (#684)\n')
        # Each run passes the same key: devloop notify sends it at most once per interval of
        # [notify], and tries again after it when a send failed.
        for _ in range(2):
            done = self.devloop('maintenance', 'expired')
            self.assertEqual(done.returncode, 0, done.stderr)
            cwd, args = self.sudo_call()
            self.assertEqual(args[:9], ['-u', 'devloop-widget', '-H', '--', '/usr/bin/env',
                                        'PATH=/home/devloop-widget/.local/bin:/usr/bin:/bin',
                                        'PYTHONUNBUFFERED=1', '/usr/bin/python3',
                                        f'{self.tmp}/clones/widget/scripts/devloop-pinned'])
            self.assertEqual(args[9:12], ['notify', '--key',
                                          f'maintenance-expired:widget:{now - 7300}'])
            self.assertIn('La manutenzione dell\'host del progetto widget', args[12])
            self.assertIn('per le sezioni Il riposo (#684), è scaduta', args[12])
            self.assertIn('devloop --project widget maintenance end', args[12])
        done = self.devloop('maintenance', 'expired', str(now - 7300))
        self.assertEqual(done.returncode, 2)
        self.assertIn('maintenance expired non vuole argomenti', done.stderr)

    def test_the_timer_of_the_expiry_runs_the_devloop_command_as_root(self):
        units = {name: configparser.ConfigParser(interpolation=None, strict=False)
                 for name in ('service', 'timer')}
        for name, parser in units.items():
            parser.read_string(render(f'host/devloop-maintenance@.{name}',
                                      {'DEVLOOP_COMMAND': '/usr/local/sbin/devloop'}))
        service, timer = units['service'], units['timer']
        self.assertEqual(service['Service']['ExecStart'],
                         '/usr/local/sbin/devloop --project %i maintenance expired')
        self.assertEqual(service['Service']['Type'], 'oneshot')
        self.assertNotIn('User', service['Service'])
        self.assertEqual((timer['Timer']['OnBootSec'], timer['Timer']['OnUnitActiveSec']),
                         ('2min', '5min'))
        self.assertEqual(timer['Install']['WantedBy'], 'timers.target')

    def test_the_notice_of_the_watchdog_of_the_roles_goes_to_devloop_notify(self):
        # #744: after each check that succeeds, the unit of root of the watchdog runs watchdog
        # alarm with the state of the watchdog; root reads there only the watchdog's notice.
        units = {}
        for name in ('devloop-role-watchdog@.service', 'devloop-role-watchdog-notify@.service'):
            units[name] = configparser.ConfigParser(interpolation=None, strict=False)
            units[name].read_string(render(f'host/{name}',
                                           {'DEVLOOP_COMMAND': '/usr/local/sbin/devloop'}))
        self.assertEqual(units['devloop-role-watchdog@.service']['Unit']['OnSuccess'],
                         'devloop-role-watchdog-notify@%i.service')
        notify_unit = units['devloop-role-watchdog-notify@.service']['Service']
        self.assertEqual(notify_unit['ExecStart'], '/usr/local/sbin/devloop --project %i watchdog '
                                                   'alarm %S/devloop-role-watchdog/%i')
        self.assertEqual(notify_unit['Type'], 'oneshot')
        self.assertNotIn('User', notify_unit)

        clone = self.project('widget', service='devloop@widget', box=self.tmp / 'box')
        (clone / '.devloop').mkdir()
        (clone / '.devloop/config.local.toml').write_text('[notify]\nbackend = "telegram"\n')
        state = self.tmp / 'watchdog-state'
        state.mkdir()
        alarm = state / 'operator'
        for args in (('watchdog',), ('watchdog', 'alarm'), ('watchdog', 'expired', str(state)),
                     ('watchdog', 'alarm', str(state), 'x')):
            with self.subTest(args=args):
                done = self.devloop(*args)
                self.assertEqual(done.returncode, 2)
                self.assertIn('watchdog vuole alarm', done.stderr)
                self.assertIsNone(self.sudo_call())
        (self.tmp / 'state-link').symlink_to(state)
        for directory in ('watchdog-state', str(self.tmp / 'missing'),
                          str(self.tmp / 'state-link')):
            with self.subTest(directory=directory):
                done = self.devloop('watchdog', 'alarm', directory)
                self.assertEqual(done.returncode, 2)
                self.assertIn('non è la directory dello stato del watchdog', done.stderr)
        # No notice: nothing, in silence.
        done = self.devloop('watchdog', 'alarm', str(state))
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, '', ''))
        self.assertIsNone(self.sudo_call())
        # Not the watchdog's own file: a link, a second name, too long, or of another owner.
        secret = self.tmp / 'secret'
        secret.write_text('1700000000 a secret of root\n')
        alarm.symlink_to(secret)
        cases = {'link': lambda: None,
                 'second name': lambda: (alarm.unlink(), os.link(secret, alarm)),
                 'too long': lambda: (alarm.unlink(), alarm.write_text('1 ' + 'x' * 5000)),
                 'another owner': lambda: self.as_root(state)}
        for case, prepare in cases.items():
            with self.subTest(case=case):
                prepare()
                done = self.devloop('watchdog', 'alarm', str(state))
                self.assertEqual(done.returncode, 2)
                self.assertIn("non è l'avviso del watchdog", done.stderr)
                self.assertIsNone(self.sudo_call())
        self.as_root()
        for text in ('no-number il coordinatore è fermo\n', '1700000000\n', '1700000000   \n'):
            with self.subTest(text=text):
                alarm.write_text(text)
                done = self.devloop('watchdog', 'alarm', str(state))
                self.assertEqual(done.returncode, 2)
                self.assertIn('non è nella forma', done.stderr)
                self.assertIsNone(self.sudo_call())
        # The notice, to devloop notify as the devloop user, with the key of its start; control
        # characters become spaces.
        alarm.write_text('1700000000 watchdog dei ruoli: il coordinatore\tè fermo\n')
        done = self.devloop('watchdog', 'alarm', str(state))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("l'avviso all'operatore del watchdog dei ruoli del progetto widget, dalle "
                      '2023-11-14T22:13:20Z, con devloop notify', done.stdout)
        self.assertEqual(self.sudo_call(), self.launched(
            clone, 'devloop-widget', 'widget', 'notify', '--key', 'roles-stopped:widget:1700000000',
            'watchdog dei ruoli: il coordinatore è fermo'))
        # Without [notify] in the overlay, or without the overlay: a line, and nothing sent.
        for overlay in ('language = "it"\n', '[notify]\n', None):
            with self.subTest(overlay=overlay):
                path = clone / '.devloop/config.local.toml'
                path.unlink(missing_ok=True)
                if overlay is not None:
                    path.write_text(overlay)
                done = self.devloop('watchdog', 'alarm', str(state))
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("l'overlay non ha [notify], l'avviso è solo in to-operator/ della "
                              'casella e nel journal del watchdog: watchdog dei ruoli: il '
                              'coordinatore è fermo', done.stdout)
                self.assertIsNone(self.sudo_call())
        # An overlay that does not parse is devloop notify's to judge.
        (clone / '.devloop/config.local.toml').write_text('[notify\n')
        done = self.devloop('watchdog', 'alarm', str(state))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call()[1][9:11], ['notify', '--key'])
        # setup-devloop.sh installs both and enables the timer of the project.
        setup = (OPS / 'host/setup-devloop.sh').read_text()
        self.assertIn('run systemctl enable --now "$MAINTENANCE_UNIT.timer"', setup)

    def test_the_notice_of_the_watchdog_replaced_after_the_checks_is_not_read(self):
        # #744, R1-1: the watchdog owns its directory and can replace operator between the
        # checks and the read. root opens it without following links and checks the open file:
        # a link put there after the check of the owner is refused, its target never read.
        clone = self.project('widget', service='devloop@widget', box=self.tmp / 'box')
        (clone / '.devloop').mkdir()
        (clone / '.devloop/config.local.toml').write_text('[notify]\nbackend = "telegram"\n')
        state = self.tmp / 'watchdog-state'
        state.mkdir()
        alarm = state / 'operator'
        secret = self.tmp / 'secret'
        secret.write_text('1700000000 SENTINELLA_PRIVATA_NON_AVVISO\n')
        projects = shlex.quote(str(self.projects))
        cases = {'link': f'ln -sfn {shlex.quote(str(secret))} {shlex.quote(str(alarm))}',
                 'second name': f'rm -f {shlex.quote(str(alarm))} && '
                                f'ln {shlex.quote(str(secret))} {shlex.quote(str(alarm))}',
                 'too long': f'printf "1 %05000d\\n" 0 > {shlex.quote(str(alarm))}.new && '
                             f'mv -f {shlex.quote(str(alarm))}.new {shlex.quote(str(alarm))}'}
        for case, swap in cases.items():
            with self.subTest(case=case):
                alarm.unlink(missing_ok=True)
                alarm.write_text('1700000000 watchdog dei ruoli: il coordinatore è fermo\n')
                # stat swaps the notice when it is asked the owner of the directory; the
                # projects as setUp shows them.
                self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {projects}|{projects}/*)
        echo "0 $({shlex.quote(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
if [ "$1" = -c ] && [ "$2" = %u ] && [ "$3" = -- ] && [ "$4" = {shlex.quote(str(state))} ]; then
    {swap}
fi
exec {shlex.quote(STAT)} "$@"''')
                done = self.devloop('watchdog', 'alarm', str(state))
                self.assertEqual(done.returncode, 2)
                self.assertIn("non è l'avviso del watchdog", done.stderr)
                self.assertNotIn('SENTINELLA', done.stdout + done.stderr)
                self.assertIsNone(self.sudo_call())
        # A fifo in its place does not hold root: refused at once.
        alarm.unlink()
        os.mkfifo(alarm)
        self.as_root()
        done = self.devloop('watchdog', 'alarm', str(state))
        self.assertEqual(done.returncode, 2)
        self.assertIn("non è l'avviso del watchdog", done.stderr)
        self.assertIsNone(self.sudo_call())

    def test_the_pin_of_the_host_command_passes_during_the_maintenance(self):
        # devloop pin refuses in maintenance (devloop/rest.py), but the pin of the step on the
        # host, from this command as root, carries the start of the maintenance.
        maintenance = self.maintained_project()
        clone = self.tmp / 'clones/widget'
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(),
                         self.launched(clone, 'devloop-widget', 'widget', 'pin', 'origin/main'))
        self.as_root(maintenance)
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 0, done.stderr)
        cwd, args = self.sudo_call()
        self.assertEqual(args[:7], ['-u', 'devloop-widget', '-H', '--', '/usr/bin/env',
                                    'PATH=/home/devloop-widget/.local/bin:/usr/bin:/bin',
                                    'PYTHONUNBUFFERED=1'])
        self.assertEqual(args[7], 'DEVLOOP_MAINTENANCE_PIN=1764115200')
        self.assertEqual(args[-2:], ['pin', 'origin/main'])
        self.assertIn("il pin del passo sull'host, durante la manutenzione", done.stderr)
        # Any other subcommand, and a file not of root, without it.
        done = self.devloop('status')
        self.assertNotIn('DEVLOOP_MAINTENANCE_PIN=1764115200', self.sudo_call()[1])
        self.as_root()
        done = self.devloop('pin', 'origin/main')
        self.assertNotIn('DEVLOOP_MAINTENANCE_PIN=1764115200', self.sudo_call()[1])

    def test_only_the_operator_runs_the_maintenance(self):
        maintenance = self.maintained_project()
        for args in (('start', self.SECTIONS), ('end',)):
            with self.subTest(args=args):
                done = self.devloop('maintenance', *args, uid=1000)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.sudo_call(), (str(self.tmp), [
                    '--', str(self.command), 'maintenance', *args]))
                self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [])
        for sudoers in ('sudoers-supervisor', 'sudoers-coordinator', 'sudoers-agent'):
            self.assertNotIn('maintenance', (OPS / 'host' / sudoers).read_text())

    # The roles off by order of the operator (#748) ----------------------------------------

    def roles_project(self, name='widget', checkout=True, wait=None):
        """A project with the service, the mailbox (#685) and the values of #748 in its file: the
        users of the roles, the root copy of the parameters and the operator's checkout, with a
        start-role.sh that records its arguments, whether the pause and the roles off are there,
        and fails for the roles in ``self.failing``. ``sudo`` runs ``tmux`` of the users of the
        roles on ``self.sessions/<user>/<session>`` (a session with ``.stuck`` beside it does not
        close) and records any other call; ``systemctl`` records whether the pause and the roles
        off are there. ``wait`` shortens ROLES_OFF_WAIT."""
        box = self.tmp / f'coordination-{name}'
        self.rest = box / 'rest'
        self.rest.mkdir(parents=True)
        box.chmod(0o3770)
        self.rest.chmod(0o3770)
        self.copy = self.tmp / 'watchdog-copy'
        self.copy.mkdir()
        self.copy.chmod(0o755)
        (self.copy / 'params.env').write_text(f'PROJECT={name}\n')
        (self.copy / 'params.env').chmod(0o644)
        self.checkout = self.tmp / 'checkout'
        host = self.checkout / 'ops/host'
        host.mkdir(parents=True)
        for path in (self.checkout, self.checkout / 'ops', host):
            path.chmod(0o755)
        (self.checkout / 'ops/lib.sh').write_text('# lib.sh\n')
        (self.checkout / 'ops/lib.sh').chmod(0o644)
        self.failing = self.tmp / 'failing'
        self.failing.mkdir()
        rest = shlex.quote(str(self.rest))
        state = (f's=on; [ -e {rest}/roles-off ] && s=off\n'
                 f'p=running; [ -e {rest}/pause ] && p=paused\n')
        script = host / 'start-role.sh'
        script.write_text(f'#!/bin/bash\n{state}'
                          'echo "start-role $* ($p, roles $s)" >> "$OPS_TEST_CALLS"\n'
                          f'[ ! -e {shlex.quote(str(self.failing))}/"${{@: -1}}" ]\n')
        script.chmod(0o755)
        self.project(name, service=f'devloop@{name}', box=box, roles={
            'SUPERVISOR_USER': 'supervisor-set', 'COORDINATOR_USER': 'coordinator-set',
            'WATCHDOG_OPS_DIR': str(self.copy),
            'ROLES_CHECKOUT': str(self.checkout) if checkout else ''})
        (self.bin / 'chmod').unlink(missing_ok=True)
        self.sessions = self.tmp / 'sessions'
        self.sessions.mkdir()
        self.shim('sudo', f'''if [ "$1" = -u ] && [ "$3" = -H ] && [ "$4" = -- ] && [ "$5" = tmux ] \\
    && [ "$7" = -t ]; then
    f={shlex.quote(str(self.sessions))}/"$2"/"${{8#=}}"
    case "$6" in
        has-session) [ -e "$f" ]; exit ;;
        kill-session) echo "kill-session $2 $8" >> "$OPS_TEST_CALLS"; [ -e "$f.stuck" ] || rm -f "$f"; exit 0 ;;
    esac
fi
printf "%s\\0" "$PWD" "$@" > {shlex.quote(str(self.sudo))}''')
        self.shim('systemctl', f'{state}echo "systemctl $* ($p, roles $s)" >> "$OPS_TEST_CALLS"')
        if wait is not None:
            text = self.command.read_text()
            self.assertIn('\nROLES_OFF_WAIT=300\n', text)
            self.command.write_text(text.replace('\nROLES_OFF_WAIT=300\n',
                                                 f'\nROLES_OFF_WAIT={wait}\n'))

    def open_session(self, role, name='widget', stuck=False):
        """The tmux session of ``role`` of project ``name``, as start-role.sh names it."""
        user = 'supervisor-set' if role == 'supervisor' else 'coordinator-set'
        session = f'devloop-{role}' if name == '_default' else f'devloop-{role}-{name}'
        (self.sessions / user).mkdir(exist_ok=True)
        (self.sessions / user / session).touch()
        if stuck:
            (self.sessions / user / f'{session}.stuck').touch()
        return self.sessions / user / session

    def confirm(self, role):
        """``role`` waits in pause: the state of its wake-up, after the start of the pause, and
        its lock held."""
        (self.rest / role).write_text(f'{int(time.time()) + 5} pausa\n')
        self.hold_lock(role)

    def roles_off_of_root(self, roles='supervisor coordinator'):
        """The pause and the roles off of root, as pause --roles-off leaves them."""
        start = int(time.time()) - 600
        (self.rest / 'pause').write_text(f'{start} pausa\n')
        (self.rest / 'roles-off').write_text(f'{start} ruoli-spenti {roles}\n')
        self.as_root(self.rest / 'pause', self.rest / 'roles-off')
        return start

    def test_pause_roles_off_waits_for_the_pause_of_the_roles_then_closes_their_sessions(self):
        self.roles_project()
        supervisor = self.open_session('supervisor')
        coordinator = self.open_session('coordinator')
        # The session of the same user for another project stays.
        other = self.open_session('supervisor', name='gadget')
        self.confirm('supervisor')
        timer = threading.Timer(1.5, self.confirm, ('coordinator',))
        timer.start()
        self.addCleanup(timer.cancel)
        before = int(time.time())
        done = self.devloop('--project', 'widget', 'pause', '--roles-off')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The pause, the service stopped, the ok of the roles, then the sessions closed, and
        # only then the state.
        self.assertEqual(self.mutating_calls(), [
            'systemctl stop devloop@widget (paused, roles on)',
            'kill-session supervisor-set =devloop-supervisor-widget',
            'kill-session coordinator-set =devloop-coordinator-widget'])
        off = self.rest / 'roles-off'
        start, word, *roles = off.read_text().split()
        self.assertLessEqual(before, int(start))
        self.assertEqual((word, roles), ('ruoli-spenti', ['supervisor', 'coordinator']))
        self.assertEqual(stat.S_IMODE(off.stat().st_mode), 0o644)
        self.assertFalse(supervisor.exists())
        self.assertFalse(coordinator.exists())
        self.assertTrue(other.exists())
        self.assertIn('devloop: aspetto al più 300s che coordinator confermino la pausa',
                      done.stdout)
        self.assertIn('devloop: il coordinator aspetta in pausa\n', done.stdout)
        self.assertIn('devloop: sessione devloop-supervisor-widget di supervisor-set chiusa\n',
                      done.stdout)
        self.assertIn("devloop: ruoli del progetto widget spenti per ordine dell'operatore dal ",
                      done.stdout)
        self.assertIn('(sessioni chiuse: supervisor coordinator)\n', done.stdout)
        self.assertIn('devloop: devloop@widget fermo e i ruoli spenti; per riprendere: devloop '
                      '--project widget resume, che riavvia le sessioni\n', done.stdout)
        # No temporary file left.
        self.assertEqual(sorted(p.name for p in self.rest.iterdir()),
                         ['coordinator', 'coordinator.lock', 'pause', 'roles-off', 'supervisor',
                          'supervisor.lock'])

    def test_pause_roles_off_without_the_ok_of_a_role_closes_no_session(self):
        self.roles_project(wait=1)
        sessions = [self.open_session('supervisor'), self.open_session('coordinator')]
        self.confirm('supervisor')
        # A wait in pause of before the pause is no ok.
        (self.rest / 'coordinator').write_text('1 pausa\n')
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn('devloop: il coordinator non ha confermato la pausa: entrarci con sudo -u '
                      'coordinator-set -H tmux attach -t devloop-coordinator-widget\n', done.stderr)
        self.assertIn('non hanno confermato la pausa entro 1s: coordinator; nessuna sessione '
                      'chiusa: il progetto widget resta in pausa con i ruoli accesi. Ripetere '
                      'devloop --project widget pause --roles-off', done.stderr)
        # No forced close: the pause stays, without the state.
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused, roles on)'])
        self.assertTrue(all(session.exists() for session in sessions))
        self.assertTrue((self.rest / 'pause').exists())
        self.assertFalse((self.rest / 'roles-off').exists())

    def test_pause_roles_off_takes_absent_sessions_as_closed_and_stops_at_one_that_stays(self):
        self.roles_project(name='_default')
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: nessuna sessione devloop-supervisor di supervisor-set: il '
                      'supervisor è già spento\n', done.stdout)
        self.assertIn('(sessioni chiuse: nessuna)\n', done.stdout)
        self.assertEqual((self.rest / 'roles-off').read_text().split()[1:], ['ruoli-spenti', '-'])
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@_default (paused, roles on)'])
        # A session that tmux kill-session does not close: no state, the pause stays.
        (self.rest / 'roles-off').unlink()
        self.calls.unlink()
        session = self.open_session('supervisor', name='_default', stuck=True)
        self.confirm('supervisor')
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn('la sessione devloop-supervisor di supervisor-set non si è chiusa (tmux '
                      'kill-session): il progetto _default resta in pausa, i ruoli non sono '
                      'spenti', done.stderr)
        self.assertEqual(self.mutating_calls(), [
            'systemctl stop devloop@_default (paused, roles on)',
            'kill-session supervisor-set =devloop-supervisor'])
        self.assertTrue(session.exists())
        # Only the record of the close (R1-1), which nobody takes for the roles off.
        self.assertEqual((self.rest / 'roles-off').read_text().split()[1:],
                         ['ruoli-in-chiusura', 'supervisor'])
        self.assertTrue((self.rest / 'pause').exists())

    def test_a_close_not_ended_keeps_the_sessions_already_closed_for_the_retry_and_resume(self):
        # R1-1: the supervisor closed, the coordinator's session does not close. The record of
        # root keeps both: the retry closes the coordinator and writes both as off, and resume
        # starts both again.
        self.roles_project()
        supervisor = self.open_session('supervisor')
        coordinator = self.open_session('coordinator', stuck=True)
        self.confirm('supervisor')
        self.confirm('coordinator')
        off = self.rest / 'roles-off'
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn('la sessione devloop-coordinator-widget di coordinator-set non si è chiusa',
                      done.stderr)
        self.assertIn(f'(il registro {off} tiene le sessioni già chiuse, che anche resume '
                      'riavvia)', done.stderr)
        self.assertFalse(supervisor.exists())
        self.assertTrue(coordinator.exists())
        start, word, *roles = off.read_text().split()
        self.assertEqual((word, roles), ('ruoli-in-chiusura', ['supervisor', 'coordinator']))
        self.as_root(self.rest / 'pause', off)
        # The retry, once the session closes: both in the state, with the start of the record.
        (self.sessions / 'coordinator-set/devloop-coordinator-widget.stuck').unlink()
        self.calls.unlink()
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: una chiusura dei ruoli del progetto widget non è finita', done.stdout)
        self.assertIn('nessuna sessione devloop-supervisor-widget di supervisor-set: il '
                      'supervisor è già spento', done.stdout)
        self.assertEqual(off.read_text().split(),
                         [start, 'ruoli-spenti', 'supervisor', 'coordinator'])
        self.assertFalse(coordinator.exists())
        self.as_root(self.rest / 'pause', off)
        self.calls.unlink()
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor (paused, roles off)',
            f'start-role --params {self.copy}/params.env coordinator (paused, roles off)',
            'systemctl start devloop@widget (running, roles on)'])
        # resume after the failure, without the retry: the closed session starts again, the open
        # one stays, and the record goes.
        off.write_text(f'{start} ruoli-in-chiusura supervisor coordinator\n')
        (self.rest / 'pause').write_text(f'{start} pausa\n')
        self.as_root(self.rest / 'pause', off)
        self.open_session('coordinator')
        self.calls.unlink()
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('riavvio le sessioni chiuse', done.stdout)
        self.assertIn('la sessione devloop-coordinator-widget del coordinator è già aperta',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor (paused, roles off)',
            'systemctl start devloop@widget (running, roles on)'])
        self.assertFalse(off.exists())

    def test_a_role_woken_while_the_other_is_awaited_is_not_closed(self):
        # R1-2: the supervisor confirms, then the sentinel wakes it (role-wait.sh removes its
        # state) while the command waits for the coordinator. Its session is not closed until it
        # waits in pause again.
        self.roles_project(wait=3)
        supervisor = self.open_session('supervisor')
        coordinator = self.open_session('coordinator')
        self.confirm('supervisor')
        for delay, action in ((0.5, (self.rest / 'supervisor').unlink),
                              (1.5, lambda: self.confirm('coordinator'))):
            timer = threading.Timer(delay, action)
            timer.start()
            self.addCleanup(timer.cancel)
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn('devloop: il supervisor non ha confermato la pausa', done.stderr)
        self.assertIn('nessuna sessione chiusa', done.stderr)
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused, roles on)'])
        self.assertTrue(supervisor.exists())
        self.assertTrue(coordinator.exists())
        self.assertFalse((self.rest / 'roles-off').exists())
        # Back in pause before the end of the wait: both closed.
        self.calls.unlink()
        self.as_root(self.rest / 'pause')
        (self.rest / 'coordinator').unlink()
        text = self.command.read_text()
        self.command.write_text(text.replace('\nROLES_OFF_WAIT=3\n', '\nROLES_OFF_WAIT=10\n'))
        self.confirm('supervisor')
        timers = ((0.5, (self.rest / 'supervisor').unlink),
                  (1.5, lambda: self.confirm('coordinator')),
                  (2.5, lambda: (self.rest / 'supervisor').write_text(
                      f'{int(time.time()) + 5} pausa\n')))
        for delay, action in timers:
            timer = threading.Timer(delay, action)
            timer.start()
            self.addCleanup(timer.cancel)
        before = time.time()
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertGreaterEqual(time.time() - before, 2.5)
        self.assertEqual(self.mutating_calls(), [
            'systemctl stop devloop@widget (paused, roles on)',
            'kill-session supervisor-set =devloop-supervisor-widget',
            'kill-session coordinator-set =devloop-coordinator-widget'])
        self.assertEqual((self.rest / 'roles-off').read_text().split()[1:],
                         ['ruoli-spenti', 'supervisor', 'coordinator'])

    def test_pause_roles_off_needs_the_users_of_the_roles(self):
        # A file of the project written before #748: pause --roles-off stops before the pause.
        pause = self.paused_project()
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2)
        self.assertIn('manca SUPERVISOR_USER, o non è valido, che pause --roles-off usa: '
                      'rieseguire setup-devloop.sh (ops/host/migrate.md, "I ruoli spenti per '
                      'ordine dell\'operatore (#748)")', done.stderr)
        self.assertFalse(pause.exists())
        self.assertEqual(self.mutating_calls(), [])
        for args, why in ((('pause', '--roles'), 'pause non vuole argomenti, salvo --roles-off'),
                          (('resume', '--roles-off'), 'resume non vuole argomenti')):
            with self.subTest(args=args):
                done = self.devloop(*args)
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
        self.assertFalse(pause.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_pause_roles_off_is_refused_in_maintenance(self):
        # In maintenance the roles wait in maintenance, not in pause: nothing changes.
        self.roles_project()
        session = self.open_session('supervisor')
        maintenance = self.rest / 'maintenance'
        maintenance.write_text(f'{int(time.time())} manutenzione - Sezione\n')
        self.as_root(maintenance)
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2)
        self.assertIn('i ruoli aspettano in manutenzione, non in pausa, e non si spengono',
                      done.stderr)
        self.assertFalse((self.rest / 'pause').exists())
        self.assertTrue(session.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_resume_restarts_the_sessions_closed_by_the_roles_off_then_ends_the_pause(self):
        self.roles_project()
        self.roles_off_of_root('supervisor')
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The sessions first, in pause and with the roles off: nobody reports them while they
        # start; then the state and the pause go, and the service starts. Only the roles whose
        # session the roles off closed.
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor (paused, roles off)',
            'systemctl start devloop@widget (running, roles on)'])
        self.assertFalse((self.rest / 'roles-off').exists())
        self.assertFalse((self.rest / 'pause').exists())
        self.assertIn(f'devloop: riavvio il supervisor: {self.checkout}/ops/host/start-role.sh\n',
                      done.stdout)
        self.assertIn('devloop: stato dei ruoli spenti del progetto widget tolto\n', done.stdout)
        self.assertIn('devloop: pausa del progetto widget tolta\n', done.stdout)
        # A session already open does not start again.
        self.calls.unlink()
        self.roles_off_of_root()
        self.open_session('coordinator')
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: la sessione devloop-coordinator-widget del coordinator è già '
                      'aperta: non la riavvio\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor (paused, roles off)',
            'systemctl start devloop@widget (running, roles on)'])

    def test_resume_of_a_pause_without_the_roles_off_of_root_starts_no_session(self):
        self.roles_project()
        start = int(time.time()) - 600
        pause = self.rest / 'pause'
        off = self.rest / 'roles-off'
        # The pause alone: as before #748.
        pause.write_text(f'{start} pausa\n')
        self.as_root(pause)
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), ['systemctl start devloop@widget (running, roles on)'])
        self.assertNotIn('ruoli spenti', done.stdout)
        self.assertNotIn('riavvio', done.stdout)
        # A roles off that a role wrote (not root's) starts nothing as root, and goes.
        self.calls.unlink()
        pause.write_text(f'{start} pausa\n')
        off.write_text(f'{start} ruoli-spenti supervisor coordinator\n')
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), ['systemctl start devloop@widget (running, roles on)'])
        self.assertFalse(off.exists())
        self.assertFalse(pause.exists())

    def test_resume_says_how_to_start_again_a_role_that_does_not_start(self):
        self.roles_project()
        self.roles_off_of_root()
        (self.failing / 'coordinator').touch()
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 2, done.stdout)
        # The resume ends all the same: the state and the pause go, the service starts.
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor (paused, roles off)',
            f'start-role --params {self.copy}/params.env coordinator (paused, roles off)',
            'systemctl start devloop@widget (running, roles on)'])
        self.assertFalse((self.rest / 'roles-off').exists())
        self.assertFalse((self.rest / 'pause').exists())
        self.assertIn('devloop: le sessioni di coordinator non sono ripartite: la pausa è tolta, '
                      'avviarle a mano (il watchdog dei ruoli le segnala finché non ripartono):\n'
                      f'  sudo bash {self.checkout}/ops/host/start-role.sh --params '
                      f'{self.copy}/params.env coordinator\n', done.stderr)

    def test_resume_runs_start_role_only_from_a_checkout_of_root_or_of_the_operator(self):
        if os.getuid() == 0:
            self.skipTest('the checkout of the tests would be root\'s')
        self.roles_project()
        script = f'{self.checkout}/ops/host/start-role.sh'
        retry = f'  sudo bash {script} --params {self.copy}/params.env supervisor\n'
        # The checkout is the user's of the tests: run by root directly, nobody's but root's
        # counts; with sudo, the operator's (SUDO_UID) too, unless the group or others write it.
        host = self.checkout / 'ops/host'
        for environ, mode, refused in (({}, 0o755, self.checkout),
                                       ({'SUDO_UID': str(os.getuid() + 1)}, 0o755, self.checkout),
                                       ({'SUDO_UID': str(os.getuid())}, 0o775, host)):
            with self.subTest(environ=environ, mode=oct(mode)):
                host.chmod(mode)
                self.calls.unlink(missing_ok=True)
                self.roles_off_of_root('supervisor')
                done = self.devloop('resume', **environ)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn(f"devloop: non riavvio il supervisor: {refused} non c'è, o non è di "
                              "root o dell'operatore, o il gruppo o altri lo scrivono", done.stderr)
                self.assertIn(retry, done.stderr)
                self.assertEqual(self.mutating_calls(),
                                 ['systemctl start devloop@widget (running, roles on)'])
        host.chmod(0o755)
        # Without ROLES_CHECKOUT, resume says the command with the checkout to choose.
        path = self.projects / 'params-widget.env'
        path.write_text(path.read_text().replace(f'ROLES_CHECKOUT={self.checkout}\n',
                                                 'ROLES_CHECKOUT=\n'))
        self.calls.unlink()
        self.roles_off_of_root('supervisor')
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn("non riavvio il supervisor: manca ROLES_CHECKOUT, il checkout "
                      "dell'operatore da cui riavviarle", done.stderr)
        self.assertIn(f'  sudo bash <checkout>/ops/host/start-role.sh --params '
                      f'{self.copy}/params.env supervisor\n', done.stderr)
        self.assertEqual(self.mutating_calls(), ['systemctl start devloop@widget (running, roles on)'])

    def test_only_the_operator_turns_the_roles_off_and_on(self):
        # No role has a rule of sudo for the devloop command: the roles off are root's, as the
        # pause.
        self.roles_project()
        done = self.devloop('pause', '--roles-off', uid=1000)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(), (str(self.tmp), [
            '--', str(self.command), 'pause', '--roles-off']))
        self.assertEqual(self.mutating_calls(), [])
        for sudoers in ('sudoers-supervisor', 'sudoers-coordinator', 'sudoers-agent'):
            text = (OPS / 'host' / sudoers).read_text()
            self.assertNotIn('roles-off', text)
            self.assertNotIn('@DEVLOOP_COMMAND@', text)

    # The roles and their CLI (#753) -------------------------------------------------------

    ROLE_OVERLAY = textwrap.dedent('''\
        # The overlay of the tests.
        [run]
        rest_dir = "/coordination/rest"

        [roles.supervisor]
        # The supervisor actor.
        name = "claude-supervisor"
        kind = "claude"
        provider = "anthropic"
        model = "claude-opus-5-5"

        [roles.coordinator]
        name = "codex-coordinator"
        kind = "codex"
        provider = "openai"
        model = "gpt-6.1-sol"
        max_merges_per_day = 5

        # The coordinator's app.
        [apps.coordinator]
        app_id = 1234567
        slug = "brushtyler-devloop-coordinator"
        ''')
    # What a session must never print: the value of a credential of a role (#753).
    SECRET = 'sk-ant-oat01-SECRET-753'

    def role_project(self, name='widget'):
        """``roles_project`` (#748) with what ``devloop role`` uses (#753): the overlay of the
        state_dir of the project, the boxes and the heartbeats, and fakes of the host.

        - ``start-role.sh`` of the checkout: with ``--check`` it fails for the CLIs in
          ``self.failing/check-<cli>``, saying the step; a start fails for the roles in
          ``self.failing``, else opens the session of the role and writes its first beat;
        - ``mailbox.sh`` of the checkout: list, done and send on the boxes;
        - ``sudo … tmux`` on ``self.sessions/<user>/<session>``, whose content is the pids of its
          panes; ``ps`` on ``self.procs/<user>`` ("pid ppid args"), ``kill`` removes the pids it
          signals; ``logger`` writes to ``self.journal``;
        - ``systemctl stop`` waits for the simulated action (``self.action``, "running") to end
          and says how it found it; ``is-active`` fails with ``self.tmp/inactive``."""
        self.roles_project(name)
        # The real chown (the overlay keeps its owner, the user of the tests) and mkdir.
        for real in ('chown', 'mkdir'):
            (self.bin / real).unlink()
        self.box = self.rest.parent
        for sub in ('heartbeat', 'to-supervisor/done', 'to-coordinator/done', 'to-operator/done'):
            (self.box / sub).mkdir(parents=True)
        self.state_dir = self.tmp / 'clones' / name / '.devloop'
        self.state_dir.mkdir()
        self.overlay = self.state_dir / 'config.local.toml'
        self.overlay.write_text(self.ROLE_OVERLAY)
        self.overlay.chmod(0o600)
        self.procs = self.tmp / 'procs'
        self.procs.mkdir()
        self.journal = self.tmp / 'journal'
        self.action = self.tmp / 'action'
        suffix = '' if name == '_default' else f'-{name}'
        users = {'supervisor': 'supervisor-set', 'coordinator': 'coordinator-set'}
        host = self.checkout / 'ops/host'
        q = shlex.quote
        (host / 'start-role.sh').write_text(f'''#!/bin/bash
echo "start-role $*" >> "$OPS_TEST_CALLS"
role=${{@: -1}} check=0 cli=''
while [ $# -gt 0 ]; do
    case $1 in --check) check=1 ;; --cli) cli=$2; shift ;; --params | --model) shift ;; esac
    shift
done
if [ "$check" = 1 ]; then
    [ -n "$cli" ] || cli=$(python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["roles"][sys.argv[2]]["kind"])' {q(str(self.overlay))} "$role")
    if [ -e {q(str(self.failing))}/check-$cli ]; then
        echo "  da fare: il login, interattivo: sudo -iu USER, poi $cli"; exit 1
    fi
    echo "  ok: $cli pronta"; exit 0
fi
[ ! -e {q(str(self.failing))}/"$role" ] || exit 1
case $role in
    supervisor) user={users["supervisor"]} ;;
    coordinator) user={users["coordinator"]} ;;
    host) user=$SUDO_USER ;;
esac
mkdir -p {q(str(self.sessions))}/"$user"
: > {q(str(self.sessions))}/"$user"/devloop-$role{suffix}
[ "$role" = host ] || echo "$(date +%s) 300" > {q(str(self.box))}/heartbeat/"$role"
echo "Sessione avviata"
''')
        (host / 'mailbox.sh').write_text(f'''#!/bin/bash
shift 2
command=$1 box=$3
echo "mailbox $*" >> "$OPS_TEST_CALLS"
dir={q(str(self.box))}/to-$box
case $command in
    list)
        found=$(ls "$dir" | grep '\\.txt$') || {{ echo "nessun messaggio da leggere in to-$box/"; exit 0; }}
        for id in $found; do echo "$id  proprietario x  2026-12-01T10:00:00Z"; done ;;
    done) mv "$dir/$4" "$dir/done/$4" ;;
    send) id=$(date +%s%N)-root.txt; cat > "$dir/$id"; echo "$id" ;;
esac
''')
        for script in ('start-role.sh', 'mailbox.sh'):
            (host / script).chmod(0o755)
        self.shim('sudo', f'''if [ "$1" = -u ] && [ "$3" = -H ] && [ "$4" = -- ] && [ "$5" = tmux ]; then
    d={q(str(self.sessions))}/"$2"
    case "$6" in
        has-session) [ -e "$d/${{8#=}}" ]; exit ;;
        kill-session) echo "kill-session $2 $8" >> "$OPS_TEST_CALLS"; [ -e "$d/${{8#=}}.stuck" ] || rm -f "$d/${{8#=}}"; exit 0 ;;
        list-sessions) ls "$d" 2>/dev/null | grep -v '\\.stuck$'; exit 0 ;;
        list-panes) cat "$d/${{9#=}}" 2>/dev/null ;;
    esac
    exit
fi
printf "%s\\0" "$PWD" "$@" > {q(str(self.sudo))}''')
        self.shim('ps', f'''[ "$1" = -u ] && [ "$3" = -o ] || exit 2
f={q(str(self.procs))}/"$2"
[ -s "$f" ] || exit 1
case "$4" in
    pid=,args=) awk '{{ out = $1; for (i = 3; i <= NF; i++) out = out " " $i; print out }}' "$f" ;;
    pid=,ppid=) awk '{{ print $1, $2 }}' "$f" ;;
    pid=) awk '{{ print $1 }}' "$f" ;;
esac''')
        self.shim('kill', f'''sig=$1; shift
echo "kill $sig $*" >> "$OPS_TEST_CALLS"
for pid; do
    for f in {q(str(self.procs))}/*; do
        grep -v "^$pid " "$f" > "$f.new"; mv "$f.new" "$f"
    done
done''')
        self.shim('logger', f'echo "$*" >> {q(str(self.journal))}')
        self.shim('systemctl', f'''case $1 in
    stop)
        while [ "$(cat {q(str(self.action))} 2>/dev/null)" = running ]; do sleep 0.1; done
        echo "systemctl stop $2 (azione: $(cat {q(str(self.action))} 2>/dev/null || echo nessuna))" >> "$OPS_TEST_CALLS" ;;
    is-active) [ ! -e {q(str(self.tmp / 'inactive'))} ] ;;
    *) echo "systemctl $*" >> "$OPS_TEST_CALLS" ;;
esac''')
        # The environment of the processes (DEVLOOP_ROLE_SESSION), in self.proc/<pid>/environ.
        self.proc = self.tmp / 'proc'
        self.proc.mkdir()
        text = self.command.read_text()
        for old, new in (('\nSTART_CHECK=5\n', '\nSTART_CHECK=0\n'),
                         ('\nROLE_KILL_WAIT=10\n', '\nROLE_KILL_WAIT=1\n'),
                         ('\nROLE_PROC=/proc\n', f'\nROLE_PROC={q(str(self.proc))}\n')):
            self.assertIn(old, text)
            text = text.replace(old, new)
        self.command.write_text(text)

    def role(self, *args, **environ):
        """``devloop --project widget role …`` by the operator with sudo."""
        environ.setdefault('SUDO_UID', str(os.getuid()))
        environ.setdefault('SUDO_USER', 'operatore')
        return self.devloop('--project', 'widget', 'role', *args, **environ)

    def processes(self, user, *lines):
        """The processes of ``user``, "pid ppid args"."""
        (self.procs / user).write_text(''.join(f'{line}\n' for line in lines))

    def came_from(self, session, *pids):
        """The processes ``pids`` came from the tmux session ``session``: DEVLOOP_ROLE_SESSION
        in their environment, as start-role.sh puts it in the session (#753)."""
        for pid in pids:
            (self.proc / str(pid)).mkdir(exist_ok=True)
            (self.proc / str(pid) / 'environ').write_bytes(
                b'PATH=/usr/bin:/bin\0DEVLOOP_ROLE_SESSION=' + session.encode() + b'\0HOME=/x\0')

    def backups(self):
        return sorted(self.state_dir.glob('config.local.toml.role-*.bak'))

    def table(self, role):
        return tomllib.loads(self.overlay.read_text())['roles'].get(role)

    def test_role_switch_without_a_prerequisite_changes_nothing_and_says_the_step(self):
        self.role_project()
        session = self.open_session('supervisor')
        (self.failing / 'check-codex').touch()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn('da fare: il login, interattivo', done.stdout)
        self.assertIn('nessuna modifica: codex non è pronta per il supervisor (supervisor-set); '
                      'fare i passi indicati sopra (ops/README.md, "Preparare una CLI per un '
                      'ruolo") e ripetere', done.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.backups(), [])
        self.assertTrue(session.exists())
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env --check --cli codex supervisor'])
        # agy is not admitted for the roles, and the internal roles are not the command's.
        for args, why in (
                (('switch', 'coordinator', '--cli', 'agy', '--model', 'gemini-4'),
                 'agy non è ammessa per il coordinator finché non è provata'),
                (('switch', 'implementer', '--cli', 'codex', '--model', 'x'),
                 "role: argomento sconosciuto: 'implementer'"),
                (('switch', 'supervisor', '--cli', 'codex'), 'role switch vuole --cli e --model'),
                (('disable', 'supervisor'), 'role disable vale solo per il coordinatore'),
                (('switch', 'host', '--cli', 'codex', '--model', 'gpt-6.1-sol'),
                 "l'utente dell'operatore non si determina")):
            with self.subTest(args=args):
                environ = {'SUDO_USER': 'root'} if args[1] == 'host' else {}
                done = self.role(*args, **environ)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn(why, done.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(len(self.mutating_calls()), 1)

    def test_role_switch_moves_the_role_waiting_for_the_actions_in_progress(self):
        self.role_project()
        # The session of the supervisor with Claude Code, and a process of claude of its user
        # left outside it, which came from the session: it is the role's.
        (self.sessions / 'supervisor-set').mkdir()
        (self.sessions / 'supervisor-set/devloop-supervisor-widget').write_text('101\n')
        self.processes('supervisor-set', '101 1 bash -c role-wait', '102 101 claude --model x',
                       '200 1 /home/s/.local/bin/claude --resume', '300 1 bash other')
        self.came_from('devloop-supervisor-widget', 200)
        # An action of devloop in progress, which the stop waits for.
        self.action.write_text('running')
        timer = threading.Timer(1.0, self.action.write_text, ('finita',))
        timer.start()
        self.addCleanup(timer.cancel)
        old = self.overlay.read_text()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The table changed in place, the rest untouched (comments included).
        self.assertEqual(self.table('supervisor'), {
            'name': 'codex-supervisor', 'kind': 'codex', 'provider': 'openai',
            'model': 'gpt-6.1-sol'})
        new = self.overlay.read_text()
        self.assertIn('# The supervisor actor.\n', new)
        self.assertEqual(tomllib.loads(new)['roles']['coordinator'],
                         tomllib.loads(old)['roles']['coordinator'])
        self.assertEqual(stat.S_IMODE(self.overlay.stat().st_mode), 0o600)
        # The copy of before, beside it.
        [backup] = self.backups()
        self.assertEqual(backup.read_text(), old)
        self.assertRegex(backup.name,
                         r'^config\.local\.toml\.role-\d{8}T\d{6}Z-switch-supervisor\.bak$')
        # The checks first, then the service restarted after the action, then the session and
        # the processes left by claude (not the others of the user), then the new session.
        calls = self.mutating_calls()
        self.assertEqual(calls[:4], [
            f'start-role --params {self.copy}/params.env --check --cli codex supervisor',
            'systemctl stop devloop@widget (azione: finita)',
            'systemctl start devloop@widget',
            'kill-session supervisor-set =devloop-supervisor-widget'])
        self.assertEqual(calls[4].split()[:2], ['kill', '-TERM'])
        self.assertEqual(sorted(calls[4].split()[2:]), ['101', '102', '200'])
        self.assertEqual(calls[5:], [f'start-role --params {self.copy}/params.env supervisor'])
        self.assertEqual((self.procs / 'supervisor-set').read_text(), '300 1 bash other\n')
        # The new session, with its first beat.
        self.assertTrue((self.sessions / 'supervisor-set/devloop-supervisor-widget').exists())
        self.assertTrue((self.box / 'heartbeat/supervisor').exists())
        # The outcome, in the output and in the journal, with the old and new values.
        change = ('CLI claude -> codex, modello claude-opus-5-5 -> gpt-6.1-sol, fornitore '
                  'anthropic -> openai, name claude-supervisor -> codex-supervisor')
        journal = self.journal.read_text()
        self.assertIn(f'progetto widget: role switch supervisor (operatore): {change}', journal)
        self.assertIn(f'progetto widget: copia dell\'overlay salvata: {backup}', journal)
        self.assertIn('devloop: role switch supervisor riuscito: codex, modello gpt-6.1-sol',
                      done.stdout)
        self.assertNotIn(self.SECRET, done.stdout + done.stderr + journal)

    def test_role_switch_back_to_the_previous_cli(self):
        self.role_project()
        # Codex leaves its daemon behind the session (#753): the switch terminates it, and only
        # the processes of the CLI it leaves.
        self.processes('coordinator-set', '400 1 codex app-server --listen unix://',
                       '402 1 bash other')
        self.came_from('devloop-coordinator-widget', 400, 401)
        done = self.role('switch', 'coordinator', '--cli', 'claude', '--model', 'claude-opus-5-5')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table('coordinator'), {
            'name': 'claude-coordinator', 'kind': 'claude', 'provider': 'anthropic',
            'model': 'claude-opus-5-5', 'max_merges_per_day': 5})
        self.assertIn('kill -TERM 400', self.mutating_calls())
        # The way back, with claude left behind (node …/claude).
        self.processes('coordinator-set', '400 1 codex app-server --listen unix://',
                       '401 1 /usr/bin/node /home/c/.local/bin/claude')
        self.calls.unlink()
        done = self.role('switch', 'coordinator', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(tomllib.loads(self.overlay.read_text()),
                         tomllib.loads(self.ROLE_OVERLAY))
        self.assertEqual(len(self.backups()), 2)
        self.assertIn('kill -TERM 401', self.mutating_calls())
        self.assertEqual((self.procs / 'coordinator-set').read_text(),
                         '400 1 codex app-server --listen unix://\n')
        self.assertEqual(self.mutating_calls()[-1],
                         f'start-role --params {self.copy}/params.env coordinator')
        # The same CLI and model again: nothing to change.
        self.calls.unlink()
        done = self.role('switch', 'coordinator', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('niente da cambiare', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_role_dry_run_changes_nothing(self):
        self.role_project()
        self.open_session('supervisor')
        self.open_session('coordinator')
        (self.box / 'to-coordinator/20261201T100000Z-x.txt').write_text('non letto\n')
        for args in (('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol'),
                     ('stop', 'supervisor'), ('disable', 'coordinator')):
            with self.subTest(args=args):
                done = self.role(*args, '--dry-run')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn('devloop: [dry-run] ', done.stdout)
        self.assertIn('[dry-run] salverei una copia', done.stdout)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.backups(), [])
        self.assertEqual(sorted(p.name for p in self.rest.iterdir()), [])
        self.assertTrue((self.box / 'to-coordinator/20261201T100000Z-x.txt').exists())
        self.assertFalse(self.journal.exists())
        # Only the checks ran.
        self.assertTrue(all(call.startswith('start-role ') and ' --check ' in call
                            for call in self.mutating_calls()), self.mutating_calls())
        # role enable --dry-run with the coordinator off, likewise.
        (self.sessions / 'coordinator-set/devloop-coordinator-widget').unlink()
        self.overlay.write_text(self.ROLE_OVERLAY.split('[roles.coordinator]')[0]
                                + '[apps.coordinator]\napp_id = 1\nslug = "c"\n')
        before = self.overlay.read_text()
        done = self.role('enable', 'coordinator', '--cli', 'claude', '--model', 'claude-opus-5-5',
                         '--dry-run')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('[dry-run] salverei una copia', done.stdout)
        self.assertEqual(self.overlay.read_text(), before)
        self.assertEqual(self.backups(), [])

    def test_role_switch_refuses_processes_of_uncertain_membership_before_any_change(self):
        self.role_project()
        self.open_session('supervisor')
        # The same user serves another project too: a claude outside the session, without the
        # session it came from, may be its; with or without the session of the other project
        # open (finding R1-2 of PR #772: its daemons outlive it).
        for gadget_open in (True, False):
            with self.subTest(gadget_open=gadget_open):
                gadget = self.open_session('supervisor', name='gadget')
                if not gadget_open:
                    gadget.unlink()
                self.processes('supervisor-set', '500 1 claude --model x')
                done = self.role('switch', 'supervisor', '--cli', 'codex', '--model',
                                 'gpt-6.1-sol')
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn('processi di claude di supervisor-set fuori dalla sessione '
                              'devloop-supervisor-widget, senza la sessione dei ruoli da cui '
                              'vengono (500): possono servire un altro progetto di '
                              'supervisor-set', done.stderr)
                self.assertIn('Nessuna modifica', done.stderr)
                self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
                self.assertEqual(self.backups(), [])
                self.assertEqual(self.mutating_calls(), [
                    f'start-role --params {self.copy}/params.env --check --cli codex supervisor'])
                self.calls.unlink()

    def test_role_switch_leaves_the_processes_of_another_project(self):
        # Finding R1-2 of PR #772: widget and gadget share the user of the supervisor, and only
        # the session of widget is open; a claude that came from the session of gadget, closed
        # since, is not widget's: the switch of widget leaves it, and terminates only its own.
        self.role_project()
        self.open_session('supervisor')
        self.processes('supervisor-set', '502 1 claude --model x', '503 1 claude --resume')
        self.came_from('devloop-supervisor-gadget', 502)
        self.came_from('devloop-supervisor-widget', 503)
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("processi di claude di supervisor-set venuti da un'altra sessione dei ruoli "
                      '(502): non sono di questo progetto, restano', done.stdout)
        self.assertIn('kill -TERM 503', self.mutating_calls())
        self.assertNotIn('502', ' '.join(c for c in self.mutating_calls()
                                         if c.startswith('kill ')))
        self.assertEqual((self.procs / 'supervisor-set').read_text(),
                         '502 1 claude --model x\n')

    def test_role_switch_failed_half_way_is_not_rolled_back_and_says_the_steps(self):
        self.role_project()
        (self.tmp / 'inactive').touch()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        [backup] = self.backups()
        self.assertIn('role switch supervisor interrotto: devloop@widget non è attivo 0 secondi '
                      'dopo l\'avvio', done.stderr)
        self.assertIn("Passi fatti: copia dell'overlay; [roles.supervisor] cambiata", done.stderr)
        self.assertIn(f"Copia dell'overlay di prima: {backup}. Nessun ripristino automatico",
                      done.stderr)
        self.assertEqual(self.table('supervisor')['kind'], 'codex')
        self.assertIn('errore: role switch supervisor interrotto', self.journal.read_text())
        self.assertNotIn('kill-session', ' '.join(self.mutating_calls()))

    def test_role_stop_keeps_the_configuration_and_role_start_removes_the_stop(self):
        self.role_project()
        self.open_session('coordinator')
        self.processes('coordinator-set', '600 1 codex app-server')
        self.came_from('devloop-coordinator-widget', 600)
        before = int(time.time())
        done = self.role('stop', 'coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The configuration stays: the role is still expected.
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.backups(), [])
        stop = self.rest / 'coordinator.stopped'
        at, word, who = stop.read_text().split()
        self.assertLessEqual(before, int(at))
        self.assertEqual((word, who), ('fermato', 'operatore'))
        self.assertEqual(stat.S_IMODE(stop.stat().st_mode), 0o644)
        self.assertEqual(self.mutating_calls(), [
            'kill-session coordinator-set =devloop-coordinator-widget', 'kill -TERM 600'])
        self.assertIn('il watchdog lo segnala come fermo, «fermato dall\'operatore»', done.stdout)
        self.assertNotIn('systemctl', ' '.join(self.mutating_calls()))
        # role status says it.
        self.as_root(stop)
        done = self.role('status')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: coordinator: [roles.coordinator] codex-coordinator: CLI codex, '
                      'modello gpt-6.1-sol, fornitore openai; nessuna sessione '
                      'devloop-coordinator-widget di coordinator-set; fermato dall\'operatore '
                      'alle ', done.stdout)
        # role start: the checks, the stop removed, the session with its first beat.
        self.calls.unlink()
        done = self.role('start', 'coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(stop.exists())
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env --check coordinator',
            f'start-role --params {self.copy}/params.env coordinator'])
        self.assertTrue((self.box / 'heartbeat/coordinator').exists())

    def test_role_disable_and_enable_the_coordinator(self):
        self.role_project()
        self.open_session('coordinator')
        unread = self.box / 'to-coordinator/20261201T100000Z-abc.txt'
        unread.write_text('dal supervisore\n')
        done = self.role('disable', 'coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        data = tomllib.loads(self.overlay.read_text())
        self.assertNotIn('coordinator', data['roles'])
        expected = tomllib.loads(self.ROLE_OVERLAY)
        del expected['roles']['coordinator']
        self.assertEqual(data, expected)
        # The comment of the next table stays.
        self.assertIn("# The coordinator's app.\n[apps.coordinator]", self.overlay.read_text())
        [backup] = self.backups()
        self.assertEqual(backup.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.mutating_calls()[:3], [
            'systemctl stop devloop@widget (azione: nessuna)', 'systemctl start devloop@widget',
            'kill-session coordinator-set =devloop-coordinator-widget'])
        # The unread message archived, and the supervisor told, without host paths.
        self.assertFalse(unread.exists())
        self.assertTrue((self.box / 'to-coordinator/done' / unread.name).exists())
        [message] = [p for p in (self.box / 'to-supervisor').iterdir() if p.is_file()]
        text = message.read_text()
        self.assertIn('Il coordinatore è spento per il progetto widget dalle ', text)
        self.assertIn('"Without the coordinator (#751)"', text)
        self.assertIn(unread.name, text)
        self.assertNotIn(str(self.tmp), text)
        self.assertIn(f'messaggi non letti di to-coordinator/ archiviati: {unread.name}',
                      done.stdout)
        # Again: already off.
        done = self.role('disable', 'coordinator')
        self.assertIn('il coordinatore è già spento', done.stdout)
        # role start of a coordinator off says role enable.
        done = self.role('start', 'coordinator')
        self.assertEqual(done.returncode, 2)
        self.assertIn('role enable coordinator', done.stderr)
        # enable: the table of the latest copy, the service, the session with its beat.
        message.unlink()
        self.calls.unlink()
        done = self.role('enable', 'coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(tomllib.loads(self.overlay.read_text()),
                         tomllib.loads(self.ROLE_OVERLAY))
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env --check --cli codex coordinator',
            'systemctl stop devloop@widget (azione: nessuna)', 'systemctl start devloop@widget',
            f'start-role --params {self.copy}/params.env coordinator',
            'mailbox send --to supervisor'])
        self.assertTrue((self.box / 'heartbeat/coordinator').exists())
        [message] = [p for p in (self.box / 'to-supervisor').iterdir() if p.is_file()]
        self.assertIn('il coordinamento torna condiviso', message.read_text())
        self.assertEqual(len(self.backups()), 2)
        # In pause, disable and enable wait for the resume.
        (self.rest / 'pause').write_text(f'{int(time.time())} pausa\n')
        self.as_root(self.rest / 'pause')
        done = self.role('disable', 'coordinator')
        self.assertEqual(done.returncode, 2)
        self.assertIn('dopo devloop --project widget resume, ripetere', done.stderr)

    def test_role_enable_with_cli_and_model_keeps_the_rest_of_the_saved_table(self):
        # Finding R1-3 of PR #772: enable restores the table disable saved, and --cli and
        # --model change only its four keys: the limit the operator lowered stays.
        self.role_project()
        done = self.role('disable', 'coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('coordinator', tomllib.loads(self.overlay.read_text())['roles'])
        done = self.role('enable', 'coordinator', '--cli', 'claude', '--model',
                         'claude-opus-5-5', '--dry-run')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [backup] = self.backups()
        self.assertIn('[dry-run] salverei una copia di '
                      f'{self.overlay} e rimetterei [roles.coordinator]: CLI claude, modello '
                      'claude-opus-5-5, fornitore anthropic, le altre chiavi dalla copia '
                      f'{backup}', done.stdout)
        done = self.role('enable', 'coordinator', '--cli', 'claude', '--model', 'claude-opus-5-5')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('le altre chiavi restano', done.stdout)
        self.assertEqual(self.table('coordinator'), {
            'name': 'claude-coordinator', 'kind': 'claude', 'provider': 'anthropic',
            'model': 'claude-opus-5-5', 'max_merges_per_day': 5})
        expected = tomllib.loads(self.ROLE_OVERLAY)
        expected['roles']['coordinator'] = self.table('coordinator')
        self.assertEqual(tomllib.loads(self.overlay.read_text()), expected)
        # Without a copy, the four keys alone.
        (self.sessions / 'coordinator-set/devloop-coordinator-widget').unlink()
        self.overlay.write_text(self.ROLE_OVERLAY.split('[roles.coordinator]')[0]
                                + '[apps.coordinator]\napp_id = 1\nslug = "c"\n')
        for backup in self.backups():
            backup.unlink()
        done = self.role('enable', 'coordinator', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table('coordinator'), {
            'name': 'codex-coordinator', 'kind': 'codex', 'provider': 'openai',
            'model': 'gpt-6.1-sol'})

    def test_role_switch_host_replaces_only_the_session_of_the_operator(self):
        self.role_project()
        (self.sessions / 'operatore').mkdir()
        (self.sessions / 'operatore/devloop-host-widget').touch()
        self.processes('operatore', '700 1 claude')
        done = self.role('switch', 'host', '--cli', 'agy', '--model', 'gemini-4')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env --check --cli agy host',
            'kill-session operatore =devloop-host-widget',
            f'start-role --params {self.copy}/params.env --cli agy --model gemini-4 host'])
        # No overlay, no service, no process of the operator.
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual((self.procs / 'operatore').read_text(), '700 1 claude\n')
        self.assertIn('role switch host (operatore): sessione devloop-host-widget di operatore',
                      self.journal.read_text())

    def test_role_is_refused_in_maintenance_and_with_the_roles_off(self):
        self.role_project()
        maintenance = self.rest / 'maintenance'
        maintenance.write_text(f'{int(time.time())} manutenzione - Sezione\n')
        self.as_root(maintenance)
        done = self.role('stop', 'supervisor')
        self.assertEqual(done.returncode, 2)
        self.assertIn('è in manutenzione', done.stderr)
        maintenance.unlink()
        self.roles_off_of_root()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 2)
        self.assertIn('sono spenti per la pausa (pause --roles-off', done.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.mutating_calls(), [])
        # Only the operator: no role has a rule of sudo for it.
        for sudoers in ('sudoers-supervisor', 'sudoers-coordinator', 'sudoers-agent'):
            self.assertNotIn('role ', (OPS / 'host' / sudoers).read_text())


class PutFileTests(unittest.TestCase):
    """put_file of ops/lib.sh, called the way the scripts call it: in an `if` or with `|| true`,
    where bash does not apply errexit to the function's body."""

    SCRIPT = '''
. "$OPS_LIB"
DRY_RUN=0
if put_file "$1" 644 "$2" contenuto; then echo scritto; else echo aggiornato; fi
put_file "$1" 644 "$2" contenuto || true
echo dopo
'''

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='ops-put-file-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def put_file(self, dest):
        env = dict(os.environ, OPS_LIB=str(OPS / 'lib.sh'), LC_ALL='C.UTF-8')
        return subprocess.run([BASH, '-c', self.SCRIPT, 'put-file-test', str(dest), ME],
                              capture_output=True, text=True, env=env, timeout=60)

    def test_a_new_file_is_written_and_a_rerun_leaves_it(self):
        dest = self.tmp / 'unit.service'
        done = self.put_file(dest)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(dest.read_text(), 'contenuto\n')
        self.assertEqual(oct(dest.stat().st_mode & 0o777), oct(0o644))
        self.assertIn('scritto\n', done.stdout)
        self.assertIn('è già aggiornato', done.stdout)
        self.assertIn('dopo', done.stdout)
        done = self.put_file(dest)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('aggiornato\n', done.stdout)
        self.assertNotIn('scritto\n', done.stdout)

    def test_a_failed_install_stops_the_script(self):
        # The parent directory is missing: install fails, and the script stops right there
        # instead of reporting the file as written.
        dest = self.tmp / 'missing' / 'sudoers.d' / 'devloop-supervisor'
        done = self.put_file(dest)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn(f'install non riesce a scrivere {dest}', done.stderr)
        self.assertNotIn('scritto', done.stdout)
        self.assertNotIn('dopo', done.stdout)
        self.assertFalse(dest.exists())

    def test_an_unknown_owner_stops_the_script(self):
        dest = self.tmp / 'unit.service'
        env = dict(os.environ, OPS_LIB=str(OPS / 'lib.sh'), LC_ALL='C.UTF-8')
        done = subprocess.run([BASH, '-c', self.SCRIPT, 'put-file-test', str(dest),
                               'opsdry-nouser'], capture_output=True, text=True, env=env,
                              timeout=60)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("l'utente opsdry-nouser non esiste", done.stderr)
        self.assertNotIn('dopo', done.stdout)
        self.assertFalse(dest.exists())


class CheckHostTests(OpsTestCase):
    """check-host.sh on a temporary installation: key permissions, ACLs and the service."""

    def setUp(self):
        super().setUp()
        self.devloop = self.home / 'devloop'
        self.supervisor = self.home / 'supervisor'
        for home, dirs in ((self.devloop, ('.ghapps', '.claude', '.codex')),
                           (self.supervisor, ('.ghapps', '.claude'))):
            for name in dirs:
                (home / name).mkdir(parents=True)
                (home / name).chmod(0o700)
            (home / '.local/bin').mkdir(parents=True)
        for home, roles in ((self.devloop, DEVLOOP_KEYS), (self.supervisor, SUPERVISOR_KEYS)):
            for role in roles:
                self.key(home, role)
        self.agent = self.home / 'agent'
        (self.agent / '.local/bin').mkdir(parents=True)
        for cli in ('claude', 'codex', 'agy'):
            self.exe(self.agent / '.local/bin' / cli)
        for name in agentuser.CLI_DIRS:  # root's and sticky on the host (#517)
            (self.agent / name).mkdir()
            (self.agent / name).chmod(0o1770)
        self.agent.chmod(0o1770)  # root's on the host (#438)
        # The memories of codex off (request of the operator on PR #523).
        (self.agent / '.codex/config.toml').write_text('[features]\nmemories = false\n')
        # The system skills codex creates at its first run, before the sealing (#743).
        (self.agent / '.codex/skills/.system').mkdir(parents=True)
        # The placeholders of the files of the shell and of start-up at the root of the home
        # (#792), root's on the host; and the agent users of the tests in cron.deny.
        for name, kind in agent_home_sealed():
            (self.agent / name).mkdir() if kind == 'd' else (self.agent / name).touch()
        (self.host_root / 'etc').mkdir(parents=True)
        (self.host_root / 'etc/cron.deny').write_text(f'root\n{FAKE_AGENT}\n{ME}\n')
        self.exe(self.supervisor / '.local/bin/claude')
        self.state = state = self.devloop / 'devloop/.devloop'
        (state / 'current').mkdir(parents=True)
        (state / 'run.log').touch()
        # The agent user of the checks (#415): an existing user other than devloop's. The
        # directory of the repository locks (ADR 0006, R8).
        self.locks = self.tmp / 'locks/repos'
        self.lock_dir(self.locks)
        # The mailbox between supervisor and coordinator (#543), as setup-supervisor.sh leaves
        # it, owned by the user of the tests instead of root; rest_dir of the overlay is its
        # rest/ (#729).
        self.box = self.tmp / 'coordination'
        (state / 'config.local.toml').write_text(f'repo_lock_dir = "{self.locks}"\n'
                                                 '[agent_user]\nname = "root"\n'
                                                 f'[run]\nrest_dir = "{self.box}/rest"\n')
        (state / 'config.local.toml').chmod(0o600)  # as setup-devloop.sh writes it (#573)
        (state / 'project.toml').write_text('')
        for path in self.box_dirs():
            path.mkdir(parents=True)
            os.chown(path, -1, os.getgid())
            # The rest of the roles (#684) and the box (#685) with the sticky bit.
            path.chmod(0o3770 if path in (self.box, self.box / 'rest') else 0o2770)
        (self.tmp / 'systemd').mkdir()
        (self.tmp / 'systemd/devloop.service').write_text(render('host/devloop.service', {
            'REPO': 'brushtyler/devloop', 'DEVLOOP_USER': ME,
            'DEVLOOP_CLONE': str(self.devloop / 'devloop'),
            'LAUNCHER_CMD': f'/usr/bin/python3 {self.devloop}/devloop/scripts/devloop-pinned',
            'STATE_PATH': str(state), 'OPS_INSTANCE': '_default',
            'DEVLOOP_PATH': f'{self.devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin'}))
        failed_unit(self.tmp)
        self.prune_units()
        self.acl(f'user:{ME}:--x')
        self.service('active')
        # #745: tmux has only the sessions of tmux-sessions, one per line; the real one is never
        # asked.
        self.sessions = self.tmp / 'tmux-sessions'
        self.shim('tmux', f'[ "$1" = has-session ] && [ "$2" = -t ] || exit 2\n'
                          f'grep -qxF -- "${{3#=}}" {shlex.quote(str(self.sessions))} '
                          '2>/dev/null')

    def sessions_section(self, *args, coordinator=False):
        """check-host.sh with ``args``, as the user of the roles: its step on the sessions of
        the roles and their heartbeats (#745)."""
        if coordinator:
            # The coordinator's user, whose probe sudo runs as the user of the tests.
            self.declare_coordinator()
            self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_COORDINATOR))
            self.executing_sudo()
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--read-only', *args, '--params',
                               str(params))
        out = done.stdout
        return out[out.index('==> Sessioni dei ruoli'):out.index('==> Esito')]

    def test_the_turn_units_of_the_host(self):
        # #742, ADR 0011: systemd 257 or later, the helper and the slice of setup-agent-user.sh,
        # the directory of the /tmp of the turns root's 0700, the key of the overlay; the probes
        # of the units not with --read-only.
        helper = self.tmp / 'sbin' / 'devloop-turn-unit'
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT,
                             TURN_HELPER=str(helper))

        def systemd(version):
            self.shim('systemctl', 'case "$1" in show) if [ "$3" = Version ]; then '
                                   f'echo {version}; else echo inactive; fi ;;'
                                   ' is-enabled) echo enabled ;; *) echo active ;; esac')

        def section():
            done = self.run_script('host/check-host.sh', '--read-only', '--params', str(params))
            out = done.stdout
            start = out.index('==> Turni in unità systemd temporanee')
            return out[start:out.index('\n==> ', start + 1)]
        # Before the step on the host: a warning, nothing else.
        systemd('255.4-1')
        out = section()
        self.assertIn('  ATTENZIONE: i turni degli agent e il comando dei test girano senza '
                      'unità systemd temporanee', out)
        self.assertNotIn('ERRORE', out)
        self.assertIn("prove delle unità saltate: il passo sull'host non è fatto", out)
        # With the key, every check counts.
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text().replace(
            '[agent_user]\nname = "root"\n',
            f'[agent_user]\nname = "root"\nturn_helper = "{helper}"\n'))
        out = section()
        self.assertIn('  ERRORE: systemd 255: i turni nelle unità vogliono systemd 257 o '
                      'successivo', out)
        self.assertIn(f'  ERRORE: {helper} non esiste o è un link (setup-agent-user.sh)', out)
        self.assertIn(f'  ERRORE: {self.tmp}/systemd/devloop-turns.slice non esiste', out)
        self.assertIn(f'  ERRORE: {self.state}/turn-tmp non esiste o è un link', out)
        self.assertIn(f'  ok: {overlay} imposta [agent_user] turn_helper = "{helper}"\n', out)
        self.assertIn('prove delle unità saltate (--read-only)', out)
        # The helper installed, without the key: the key is an error too.
        overlay.write_text(overlay.read_text().replace(f'turn_helper = "{helper}"\n', ''))
        systemd('257.9-1ubuntu1')
        helper.parent.mkdir()
        helper.write_text('#!/usr/bin/bash\n')
        helper.chmod(0o644)
        (self.state / 'turn-tmp').mkdir()
        (self.state / 'turn-tmp').chmod(0o700)
        out = section()
        self.assertIn('  ok: systemd 257 (257 o successivo)\n', out)
        self.assertIn(f'  ERRORE: {helper} è 644 {ME}, deve essere 755 root', out)
        self.assertIn(f'  ERRORE: {helper} è diverso da ops/host/turn-unit.sh', out)
        self.assertIn(f'  ERRORE: {self.state}/turn-tmp è 700 {ME}, deve essere 700 root', out)
        self.assertIn(f'  ERRORE: {overlay} non imposta [agent_user] turn_helper = '
                      f'"{helper}"', out)

    def test_the_worktrees_of_the_probes_of_the_units_are_removed(self):
        # #742: turn_dir records each worktree of the probes in TURN_DIRS in the shell of
        # turn_probes, never in the subshell of a command substitution, so that the end of the
        # probes removes them all. The function, its two calls and the cleanup of check-host.sh,
        # with a sudo that runs the command as the user of the tests.
        script = (OPS / 'host/check-host.sh').read_text()
        self.assertNotRegex(script, r'\$\(\s*turn_dir\b')
        turn_id = re.search(r'^turn_id\(\) \{.*\}\n', script, re.M).group(0)
        function = re.search(r'^turn_dir\(\) \{\n.*?^\}\n', script, re.M | re.S).group(0)
        calls = re.findall(r'^    turn_dir \|\| \{.*\}\n    \w+=\$TURN_DIR\n', script, re.M)
        self.assertEqual(len(calls), 2)
        cleanup = re.search(r'^    for dir in "\$\{TURN_DIRS\[@\]\}"; do\n.*?^    done\n',
                            script, re.M | re.S).group(0)
        program = ('set -euo pipefail\nSTATE=$1\nDEVLOOP_USER=nobody\n'
                   'sudo() { shift 4; "$@"; }\nfail() { echo "fail: $*"; }\n'
                   + turn_id + function + 'TURN_DIRS=()\n'
                   + 'probes() {\n    local dir dir_b\n' + ''.join(calls)
                   + '    echo "made: $dir $dir_b"\n}\nprobes\n' + cleanup
                   + 'ls -A "$STATE/worktrees"\n')
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'worktrees').mkdir()
            (state / 'worktrees' / 'pr-1').mkdir()
            done = subprocess.run(['bash', '-c', program, 'check', str(state)],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            made = done.stdout.splitlines()[0].split()[1:]
            self.assertEqual(len(set(made)), 2, done.stdout)
            for path in made:
                self.assertTrue(Path(path).name.startswith('.check-turn-'), path)
                self.assertFalse(Path(path).exists(), path)
            # Only the worktree that was there before stays.
            self.assertEqual(done.stdout.splitlines()[1:], ['pr-1'])

    def test_the_clis_ready_for_the_users_of_the_roles(self):
        # #753: for each user of a role, which CLIs are ready for devloop role switch; a line of
        # information, never an error.
        clone = self.supervisor / 'devloop'
        clone.mkdir(parents=True, exist_ok=True)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT,
                             SUPERVISOR_CLONE=str(clone))

        def section():
            done = self.run_script('host/check-host.sh', '--read-only', '--params', str(params))
            out = done.stdout
            return out[out.index('==> CLI pronte'):out.index('==> Sessioni dei ruoli')]

        text = section()
        self.assertIn(f'  {ME} (supervisor): claude non pronta:\n  - da fare: il login', text)
        self.assertIn('  - da fare: agy non è ammessa per supervisore e coordinatore', text)
        self.assertNotIn('ERRORE', text)
        self.assertNotIn('ATTENZIONE', text)
        (self.supervisor / '.claude').mkdir(exist_ok=True)
        (self.supervisor / '.claude/.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'accessToken': 'sk-ant-oat01-SECRET-753'}}))
        (self.supervisor / '.claude.json').write_text(
            json.dumps({'projects': {str(clone): {'hasTrustDialogAccepted': True}}}))
        settings = self.supervisor / '.claude/settings.json'
        data = json.loads(settings.read_text()) if settings.exists() else {}
        settings.write_text(json.dumps(dict(data, permissions={'defaultMode': 'auto'})))
        text = section()
        self.assertIn(f'  ok: {ME} (supervisor): claude pronta\n', text)
        self.assertNotIn('SECRET-753', text)

    def test_an_open_session_of_a_role_without_a_recent_heartbeat_is_a_warning(self):
        # #745: a role whose tmux session is open, but which does not beat, may be stopped on a
        # question of its CLI: check-host.sh says so, with the command to enter the session.
        beat = self.box / 'heartbeat/supervisor'
        attach = f'entrarci con sudo -u {ME} -H tmux attach -t devloop-supervisor'
        section = self.sessions_section()
        self.assertIn(f'  nessuna sessione devloop-supervisor di {ME}: il supervisor non gira con '
                      'start-role.sh su questo host\n', section)
        self.assertNotIn('ATTENZIONE', section)
        self.sessions.write_text('devloop-supervisor\n')
        section = self.sessions_section()
        self.assertIn(f'  ATTENZIONE: la sessione devloop-supervisor di {ME} è aperta, ma il '
                      f'supervisor non ha un battito ({beat}): può essere fermo (per esempio '
                      f'sulla domanda di fiducia della cartella, #745); {attach}\n', section)
        beat.write_text(f'{int(time.time()) - 7300} 3600\n')
        section = self.sessions_section()
        self.assertIn(f'  ATTENZIONE: la sessione devloop-supervisor di {ME} è aperta, ma l\'ultimo '
                      f'battito ({beat}) è di 121 minuti fa, più di due periodi di 3600s', section)
        self.assertIn(attach, section)
        beat.write_text(f'{int(time.time()) - 130} 3600\n')
        self.assertIn('  ok: sessione devloop-supervisor aperta, battito di 2 minuti fa\n',
                      self.sessions_section())
        # A role at rest does not beat (#684), while its wait holds the lock of the rest.
        import fcntl
        beat.unlink()
        rest = self.box / 'rest/supervisor'
        rest.write_text('1798761600 riposo\n')
        with open(self.box / 'rest/supervisor.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            section = self.sessions_section()
        self.assertIn('  ok: sessione devloop-supervisor aperta, il supervisor ha dichiarato il '
                      'riposo dalle 2027-01-01T00:00:00Z\n', section)
        self.assertNotIn('ATTENZIONE', section)
        # A state of rest left by a session that ended, without the lock, does not hide the
        # role stopped before its first heartbeat (#745), as for the watchdog of the roles.
        rest.write_text(f'{int(time.time()) - 86400} riposo\n')
        section = self.sessions_section()
        self.assertIn(f'  ATTENZIONE: la sessione devloop-supervisor di {ME} è aperta e c\'è il '
                      'riposo del supervisor dalle ', section)
        self.assertIn(f', ma il lock ({self.box}/rest/supervisor.lock) non è tenuto: è il riposo '
                      'di una sessione finita, e il supervisor può essere fermo (per esempio '
                      f'sulla domanda di fiducia della cartella, #745); {attach}\n', section)
        self.assertNotIn('  ok: sessione devloop-supervisor', section)
        # Woken by the sentinel after the start of the rest, the role resumes its heartbeats
        # within REST_WAKE_TIMEOUT (300s by default); after it, it may be stopped.
        wake = self.box / 'rest/supervisor.wake'
        wake.write_text(f'{int(time.time()) - 60} casella: un messaggio\n')
        self.assertIn('  ok: sessione devloop-supervisor aperta, il supervisor a riposo dalle ',
                      self.sessions_section())
        wake.write_text(f'{int(time.time()) - 600} casella: un messaggio\n')
        section = self.sessions_section()
        self.assertIn('ma la sentinella l\'ha svegliato 10 minuti fa e dopo più di 300s '
                      f'(REST_WAKE_TIMEOUT) non ha ripreso i battiti: può essere fermo; {attach}\n',
                      section)
        # A signal before the start of the rest is not a wake: the lock decides.
        wake.write_text(f'{int(time.time()) - 90000} casella: un messaggio\n')
        self.assertIn('ma il lock (', self.sessions_section())
        wake.unlink()
        # Without --verbose the output names the parameters (#583).
        rest.unlink()
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--read-only', '--params', str(params),
                               redacted=True)
        self.assertIn('il supervisor non ha un battito ($COORDINATION_DIR/heartbeat/supervisor)',
                      done.stdout)
        self.assertNotIn(str(self.box), done.stdout + done.stderr)

    def test_the_session_of_the_coordinator_is_checked_when_the_project_has_it(self):
        # #745: the coordinator's session, with the name of the project, when the overlay
        # declares the coordinator.
        self.sessions.write_text('devloop-coordinator\n')
        (self.box / 'heartbeat/coordinator').write_text(f'{int(time.time())} 600\n')
        section = self.sessions_section()
        self.assertNotIn('devloop-coordinator', section)
        section = self.sessions_section(coordinator=True)
        self.assertIn('  nessuna sessione devloop-supervisor di', section)
        self.assertIn('  ok: sessione devloop-coordinator aperta, battito di 0 minuti fa\n',
                      section)
        self.assertIn(f'sudo -u {FAKE_COORDINATOR} -H -- /usr/bin/bash',
                      (self.bin / 'sudo-log').read_text().splitlines())
        # #751: the coordinator turned on ([roles.coordinator]) without its session is an error;
        # the supervisor without its session stays a line.
        self.sessions.write_text('')
        section = self.sessions_section()  # the overlay declares it already
        self.assertIn(f'  ERRORE: nessuna sessione devloop-coordinator di {FAKE_COORDINATOR}: il '
                      'coordinator è acceso ([roles.coordinator]) ma non gira con start-role.sh '
                      'su questo host (#751): avviarlo (start-role.sh coordinator), o spegnerlo '
                      "togliendo [roles.coordinator] dall'overlay a servizio fermo\n", section)
        self.assertNotIn('ERRORE: nessuna sessione devloop-supervisor', section)
        # #748, R1-3: with the roles off by order of the operator the closed sessions are the
        # state, not an error; resume starts them again.
        off = roles_off(self, self.box / 'rest', int(time.time()) - 600)
        section = self.sessions_section()
        self.assertIn(f'  ok: nessuna sessione devloop-coordinator di {FAKE_COORDINATOR}: il '
                      "coordinator è spento per ordine dell'operatore (devloop resume lo "
                      'riavvia)\n', section)
        self.assertIn('  ok: nessuna sessione devloop-supervisor di', section)
        self.assertNotIn('ERRORE', section)
        # The record of a close not ended is no roles off: the error, as before.
        off.write_text(f'{int(time.time()) - 600} ruoli-in-chiusura supervisor coordinator\n')
        self.assertIn('  ERRORE: nessuna sessione devloop-coordinator', self.sessions_section())
        off.unlink()
        (self.box / 'rest/pause').unlink()
        # Turned off, with its app still configured: its session is not probed.
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text().split('\n[roles.coordinator]')[0] + '\n')
        (self.bin / 'sudo-log').write_text('')
        section = self.sessions_section()
        self.assertIn("  il coordinatore è spento ([roles.coordinator] non è nell'overlay, #751): "
                      'la sua sessione non si verifica\n', section)
        self.assertNotIn('ERRORE', section)
        self.assertNotIn(f'sudo -u {FAKE_COORDINATOR}', (self.bin / 'sudo-log').read_text())
        # With --dry-run, the probe is only printed.
        section = self.sessions_section('--dry-run')
        self.assertIn(f'  [dry-run] sudo -u {ME} -H -- tmux has-session -t =devloop-supervisor; '
                      f'se è aperta, il battito {self.box}/heartbeat/supervisor\n', section)

    def repository_section(self, *args):
        """check-host.sh with ``args``: its exit code and its step on the managed repository
        (#718)."""
        params = self.params(DEVLOOP_USER=ME, AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--no-apps', *args, '--params', str(params))
        out = done.stdout
        return out[out.index('==> Repository gestito'):out.index('==> GitHub App')]

    def test_a_public_repository_asks_for_nothing_more(self):
        # #718: GitHub gives it without credentials (the git ls-remote of the fakes succeeds).
        section = self.repository_section()
        self.assertEqual(section, '==> Repository gestito: pubblico o privato (#718)\n'
                                  '  ok: GitHub dà brushtyler/devloop senza credenziali: è '
                                  'pubblico\n\n')
        section = self.repository_section('--dry-run')
        self.assertIn('  [dry-run] git ls-remote anonimo di https://github.com/brushtyler/'
                      'devloop.git; se non riesce, il repository è privato e si verifica come '
                      f'{ME}, nel clone, devloop fetch\n', section)
        self.assertFalse([call for call in self.mutating_calls() if call.startswith('git ')])

    def test_a_private_repository_needs_the_fetch_with_the_dispatcher_token(self):
        # #718: GitHub does not give it without credentials. The dispatcher's app, the clone and
        # a pinned copy are needed, then the fetch of devloop as devloop's user: devloop fetch,
        # or with --read-only devloop fetch --check, which writes nothing.
        self.shim('git', 'if [ "$1" = ls-remote ]; then exit 128; fi\n'
                         'echo "$(basename "$0") $*" >> "$OPS_TEST_CALLS"')
        overlay = self.state / 'config.local.toml'
        private = ('  GitHub non dà brushtyler/devloop senza credenziali: è privato (o GitHub non '
                   'si raggiunge)\n')
        section = self.repository_section()
        self.assertIn(private, section)
        self.assertIn("  ERRORE: un repository privato vuole l'app del dispatcher: "
                      f'[apps.dispatcher] in {overlay} (ops/README.md, «Un repository privato»)\n',
                      section)
        with overlay.open('a') as fh:
            fh.write('[apps.dispatcher]\napp_id = 1\nslug = "brushtyler-devloop-dispatcher"\n')
        clone = self.devloop / 'devloop'
        shutil.rmtree(clone / '.git', ignore_errors=True)
        self.assertIn(f'  ERRORE: {clone} non è un clone: setup-devloop.sh lo fa con il token del '
                      'dispatcher', self.repository_section())
        (clone / '.git').mkdir()
        (self.state / 'current').rmdir()
        self.assertIn(f'  ERRORE: nessuna copia fissata in {self.state}/current: fare il primo '
                      'pin', self.repository_section())
        (self.state / 'current').mkdir()
        # The launcher of the clone, which records its arguments and its directory.
        seen = self.tmp / 'launcher-args'
        launcher = clone / 'scripts/devloop-pinned'
        launcher.parent.mkdir()
        status = self.tmp / 'launcher-status'
        launcher.write_text('import os, sys\n'
                            f'open({str(seen)!r}, "a").write(os.getcwd() + " " '
                            '+ " ".join(sys.argv[1:]) + "\\n")\n'
                            f'sys.exit(int(open({str(status)!r}).read()))\n')
        status.write_text('0')
        for args, command in (((), 'fetch'), (('--read-only',), 'fetch --check')):
            with self.subTest(args=args):
                seen.unlink(missing_ok=True)
                section = self.repository_section(*args)
                self.assertIn(private, section)
                self.assertIn('  ok: fetch autenticato di brushtyler/devloop con il token del '
                              f'dispatcher (devloop {command})\n', section)
                self.assertEqual(seen.read_text(), f'{clone} {command}\n')
        status.write_text('1')
        self.assertIn('  ERRORE: fetch autenticato di brushtyler/devloop con il token del '
                      'dispatcher (devloop fetch): non riuscito\n', self.repository_section())
        self.assertFalse([call for call in self.mutating_calls() if call.startswith('git ')])

    def prune_units(self, copy=None):
        """The cleanup of done/ of the mailboxes (#707) as setup-supervisor.sh installs it for a
        project without the coordinator: the template units and the drop-in of the instance, with
        the root copy ``copy`` (the supervisor's by default)."""
        copy = copy or str(self.tmp / 'lib/devloop-supervisor')
        systemd = self.tmp / 'systemd'
        for unit in ('devloop-mailbox-prune@.service', 'devloop-mailbox-prune@.timer'):
            (systemd / unit).write_text(render(f'host/{unit}', {}))
        dropin = systemd / 'devloop-mailbox-prune@_default.service.d/project.conf'
        dropin.parent.mkdir(exist_ok=True)
        dropin.write_text(render('host/mailbox-prune-project.conf', {
            'REPO': 'brushtyler/devloop', 'COORDINATION_DIR': str(self.box),
            'MAILBOX_OPS_DIR': copy}))
        return dropin

    def key(self, home, role, mode=0o600):
        path = home / '.ghapps' / f'{PREFIX}{role}.2026-11-18.private-key.pem'
        path.write_text('not a key\n')
        path.chmod(mode)
        return path

    def exe(self, path):
        path.write_text('#!/bin/sh\n')
        path.chmod(0o755)

    def box_dirs(self):
        """The directories of the mailbox (#543): the box, each destination and its done/, the
        operator's to-operator/ included (#663), the heartbeats of the roles (#602) and their
        rest (#684)."""
        return [self.box] + [self.box / name / sub
                             for name in ('to-coordinator', 'to-supervisor', 'to-operator')
                             for sub in ('', 'done')] + [self.box / 'heartbeat',
                                                         self.box / 'rest']

    def acl(self, entry, reads=f'user:{ME}:r--'):
        """getfacl: ``entry`` on the home of devloop, ``reads`` on the overlay and the project
        file (the supervisor's, #543), nothing on any other path."""
        files = ' '.join(f'"{self.state / name}"' for name in ('config.local.toml', 'project.toml'))
        self.shim('getfacl', f'for a in "$@"; do last=$a; done\n'
                             f'echo "user::rwx"\n'
                             f'if [ "$last" = "{self.devloop}" ] && [ -n "{entry}" ]; then '
                             f'echo "{entry}"; fi\n'
                             f'for f in {files}; do\n'
                             f'    if [ "$last" = "$f" ] && [ -n "{reads}" ]; then '
                             f'echo "{reads}"; fi\n'
                             f'done\n'
                             f'echo "group::r-x"\necho "other::---"')

    def declare_coordinator(self, table='both'):
        """The overlay declares the project's coordinator (#571): its app, or its role, or both,
        as a coordinator turned on has them (#751: with its app alone it is turned off)."""
        overlay = self.state / 'config.local.toml'
        bodies = {'apps': 'app_id = 1000007\nslug = "x-coordinator"\n',
                  'roles': 'name = "codex-coordinator"\nkind = "codex"\n'}
        for name in (('apps', 'roles') if table == 'both' else (table,)):
            overlay.write_text(overlay.read_text() + f'\n[{name}.coordinator]\n{bodies[name]}')

    def service(self, state, timers='active'):
        """systemctl: ``state`` for the services, ``timers`` for the timers (#707)."""
        self.shim('systemctl', f'case "$1" in is-active) case "$2" in *.timer) echo {timers} ;;'
                               f' *) echo {state} ;; esac ;; is-enabled) echo enabled ;;'
                               f' show) echo mixed ;; esac')

    def check(self, *args, **overrides):
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root', **overrides)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params), *args)
        # Outside root the directory of the locks cannot be root's
        # (test_the_directory_of_the_repository_locks_is_roots), nor the agent user's home.
        home = (f'  ERRORE: {self.agent} è 1770 {ME}, deve essere 1770 root '
                '(setup-agent-user.sh)')
        cli_dirs = {f'  ERRORE: {self.agent}/{d} è 1770 {ME}, deve essere 1770 root'
                    for d in agentuser.CLI_DIRS}  # nor the directories of its CLIs (#517)
        roots = {f'  ERRORE: {d} è di {ME}, deve essere di root'
                 for d in [self.locks, *self.box_dirs()]}  # nor the mailbox (#543)
        # Nor the placeholders at the root of the home (#792).
        roots |= {f'  ERRORE: {self.agent}/{name} è di {ME}, deve essere un segnaposto di root '
                  '(setup-agent-user.sh)' for name, _ in agent_home_sealed()}
        errors = [line for line in done.stdout.splitlines()
                  if 'ERRORE' in line and 'sudoers' not in line
                  and line not in roots and line != home and line not in cli_dirs]
        return done, errors

    def test_the_clone_of_each_role_updates(self):
        # #717: the clone of a role of a private repository updates with the role's app,
        # contents=read only: role-git.py check, as the role's user, from the clone of the token
        # script. A dry run does not reach GitHub: it prints the command; --no-apps skips it.
        step = '==> Aggiornamento dei clone dei ruoli (#717)\n'
        clone = self.supervisor / 'devloop'
        done, errors = self.check()
        self.assertIn(f'{step}  {clone} non è un clone: nessun aggiornamento da verificare '
                      '(setup-supervisor.sh)\n', done.stdout)
        (clone / '.git').mkdir(parents=True)
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'{step}  se brushtyler/devloop si legge senza credenziali (repository '
                      f'pubblico):\n  [dry-run] sudo -u {ME} -H -- /usr/bin/bash -c ', done.stdout)
        probe = next(line for line in done.stdout.splitlines()
                     if line.startswith(f'  [dry-run] sudo -u {ME} -H -- /usr/bin/bash -c ')
                     and 'ls-remote' in line)
        self.assertIn(r'git\ -C\ \"\$1\"\ ls-remote\ --quiet\ origin\ HEAD', probe)
        self.assertTrue(probe.endswith(f' _ {clone}'), probe)
        self.assertIn(f'  se brushtyler/devloop non si legge senza credenziali (repository '
                      f'privato, #717):\n  [dry-run] sudo -u {ME} -H -- env -C {clone} '
                      f'DEVLOOP_APP_KEY_DIR={self.supervisor}/.ghapps /usr/bin/python3 '
                      f'scripts/supervisor-token.py --state-dir {self.state} --perm contents=read '
                      f'-- /usr/bin/python3 scripts/role-git.py check {clone}\n', done.stdout)
        for flag, why in (('--no-apps', '--no-apps'), ('--read-only', '--read-only')):
            with self.subTest(flag=flag):
                done, _ = self.check(flag)
                self.assertIn(f'{step}  saltato ({why})\n', done.stdout)
                self.assertNotIn('role-git.py', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_clone_of_a_public_repository_updates_from_its_own_config(self):
        # #717, check_role_clone outside a dry run, for a repository that reads without
        # credentials: the probe runs as the role's user from the clone itself, with its own
        # config, so an origin that does not answer (here a URL rewrite of the clone to nowhere)
        # is an error, not an "ok"; it writes nothing in the clone. No network: the rewrite
        # sends the GitHub URL to a local repository, and repo_public answers yes.
        real_git = shutil.which('git')
        git_env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                       GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')

        def git(*args):
            subprocess.run([real_git, *args], check=True, capture_output=True, env=git_env)

        upstream, clone = self.tmp / 'upstream', self.tmp / 'clone'
        git('init', '-q', str(upstream))
        git('-C', str(upstream), 'commit', '-q', '--allow-empty', '-m', 'first')
        git('init', '-q', str(clone))
        git('-C', str(clone), 'remote', 'add', 'origin', 'https://github.com/acme/widget.git')
        text = (OPS / 'host/check-host.sh').read_text(encoding='utf-8')
        functions = [re.search(rf'^{name}\(\) {{\n.*?^}}\n', text, re.M | re.S).group(0)
                     for name in ('check_as', 'check_role_clone')]
        probe = re.search(r"^ORIGIN_PROBE=.*\n", text, re.M).group(0)
        defs = self.tmp / 'defs.sh'
        defs.write_text(probe + ''.join(functions))

        def check():
            script = (f'. {shlex.quote(str(OPS / "lib.sh"))}; . {shlex.quote(str(defs))}; '
                      'repo_public() { return 0; }; DRY_RUN=0; WARNINGS=0; FAILURES=0; '
                      'REPO=acme/widget; APP_PREFIX=acme-devloop-; STATE_PATH=/srv/state; '
                      f'check_role_clone supervisor {ME} {clone} {self.tmp}/keys '
                      f'{self.tmp}/source; echo "failures=$FAILURES"')
            return subprocess.run([BASH, '-c', script], capture_output=True, text=True,
                                  env=dict(git_env, LC_ALL='C.UTF-8'),
                                  stdin=subprocess.DEVNULL, timeout=60)

        rewrite = 'url.{}.insteadOf'
        git('-C', str(clone), 'config', rewrite.format(upstream),
            'https://github.com/acme/widget.git')
        before = sorted(p.relative_to(clone) for p in clone.rglob('*'))
        done = check()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f'  ok: acme/widget si legge senza credenziali: {clone} si aggiorna con '
                      "git fetch, senza l'app supervisor\nfailures=0\n", done.stdout)
        self.assertNotIn('role-git.py', done.stdout)
        self.assertEqual(sorted(p.relative_to(clone) for p in clone.rglob('*')), before)
        # The clone's own config sends origin nowhere: an error, though GitHub reads.
        git('-C', str(clone), 'config', '--unset', rewrite.format(upstream))
        git('-C', str(clone), 'config', rewrite.format(self.tmp / 'nowhere'),
            'https://github.com/acme/widget.git')
        done = check()
        self.assertIn(f'  ERRORE: acme/widget si legge senza credenziali: {clone} si aggiorna '
                      "con git fetch, senza l'app supervisor: non riuscito\nfailures=1\n",
                      done.stdout)
        self.assertEqual(subprocess.run([real_git, '-C', str(clone), 'fetch', '-q', 'origin'],
                                        capture_output=True, env=git_env).returncode, 128)

    def role_apps_section(self, *args):
        """check-host.sh --dry-run with ``args``: its step on the role apps (#726)."""
        done, _ = self.check(*args)
        out = done.stdout
        return out[out.index('==> Permessi delle app dei ruoli'):out.index('==> Repository gestito')]

    def test_the_role_apps_are_checked_against_their_manifests(self):
        # #726: when the overlay declares the role's app, scripts/<role>-token.py --check as the
        # role's user, with its key_dir, from the clone of its token script. A dry run prints
        # it; --no-apps and --read-only skip it, as devloop apps.
        step = '==> Permessi delle app dei ruoli contro i manifest (#726)\n'
        overlay = self.state / 'config.local.toml'
        self.assertEqual(self.role_apps_section(),
                         f'{step}  {overlay} non dichiara [apps.supervisor]: il ruolo firma con '
                         "l'app del suo agent, nessuna app supervisor da verificare\n\n")
        with overlay.open('a') as fh:
            fh.write('[apps.supervisor]\napp_id = 11\nslug = "brushtyler-devloop-supervisor"\n')
        clone = self.supervisor / 'devloop'
        self.assertEqual(self.role_apps_section(),
                         f'{step}  [dry-run] sudo -u {ME} -H -- env -C {clone} '
                         f'DEVLOOP_APP_KEY_DIR={self.supervisor}/.ghapps /usr/bin/python3 '
                         f'scripts/supervisor-token.py --state-dir {self.state} --check\n\n')
        for flag in ('--no-apps', '--read-only'):
            with self.subTest(flag=flag):
                self.assertEqual(self.role_apps_section(flag), f'{step}  saltato ({flag})\n\n')
        self.assertEqual(self.mutating_calls(), [])

    def test_the_check_of_a_role_app_counts_its_outcome(self):
        # #726, check_role_app outside a dry run: the token script of the role's clone, as the
        # role's user (here the user of the tests, with no sudo), with its key_dir and the
        # project's state_dir; its exit code is the outcome. A script that predates --check is
        # a warning, not a failure of a command it does not know.
        text = (OPS / 'host/check-host.sh').read_text(encoding='utf-8')
        defs = self.tmp / 'defs.sh'
        defs.write_text(''.join(re.search(rf'^{name}\(\) {{\n.*?^}}\n', text, re.M | re.S)
                                .group(0) for name in ('check_as', 'check_role_app')))
        overlay, source = self.tmp / 'config.local.toml', self.tmp / 'source'
        overlay.write_text('[apps.coordinator]\napp_id = 7\nslug = "acme-coordinator"\n')
        (source / 'scripts').mkdir(parents=True)
        script, seen = source / 'scripts/coordinator-token.py', self.tmp / 'seen'

        def check(role='coordinator', code=0):
            run = (f'. {shlex.quote(str(OPS / "lib.sh"))}; . {shlex.quote(str(defs))}; '
                   f'DRY_RUN=0; WARNINGS=0; FAILURES=0; OVERLAY_FILE={overlay}; '
                   f'STATE_PATH=/srv/state; check_role_app {role} {ME} {self.tmp}/keys {source}; '
                   'echo "failures=$FAILURES warnings=$WARNINGS"')
            return subprocess.run([BASH, '-c', run], capture_output=True, text=True,
                                  env=dict(os.environ, LC_ALL='C.UTF-8', SEEN=str(seen),
                                           CODE=str(code)),
                                  stdin=subprocess.DEVNULL, timeout=60).stdout

        self.assertIn(f'  {overlay} non dichiara [apps.supervisor]: il ruolo firma con l\'app '
                      'del suo agent, nessuna app supervisor da verificare\n'
                      'failures=0 warnings=0\n', check('supervisor'))
        missing = (f'  ATTENZIONE: {script} manca o non ha --check (#726): i permessi dell\'app '
                   'coordinator non si verificano')
        self.assertIn(missing, check())
        script.write_text('import sys\nsys.exit(3)\n')  # a script of before #726
        out = check()
        self.assertIn(missing, out)
        self.assertIn('failures=0 warnings=1\n', out)
        script.write_text("import os, sys\nCHECK = '--check'\n"
                          "with open(os.environ['SEEN'], 'w') as fh:\n"
                          "    fh.write(' '.join([os.getcwd(), os.environ['DEVLOOP_APP_KEY_DIR'],"
                          " *sys.argv[1:]]))\n"
                          "sys.exit(int(os.environ['CODE']))\n")
        what = "l'app coordinator ha i permessi di ops/github/apps/coordinator.json (#726)"
        self.assertIn(f'  ok: {what}\nfailures=0 warnings=0\n', check())
        self.assertEqual(seen.read_text(),
                         f'{source} {self.tmp}/keys --state-dir /srv/state --check')
        self.assertIn(f'  ERRORE: {what}: non riuscito\nfailures=1 warnings=0\n', check(code=1))

    def test_claude_code_of_the_roles_does_not_update_itself(self):
        # #643: the settings of Claude Code of the supervisor and of the coordinator turn the
        # automatic updates off, as setup-supervisor.sh and setup-coordinator.sh write them; a
        # warning otherwise, since the CLI of the role may be another.
        settings = self.supervisor / '.claude/settings.json'
        done, _ = self.check()
        self.assertIn(f'  ATTENZIONE: {settings} non esiste: Claude Code di {ME} si aggiornerebbe '
                      'da solo (setup-supervisor.sh)\n', done.stdout)
        settings.write_text('{"autoUpdates": true}\n')
        done, _ = self.check()
        self.assertIn(f'  ATTENZIONE: {settings} non imposta autoUpdates: false e '
                      'DISABLE_AUTOUPDATER=1: Claude Code', done.stdout)
        settings.write_text('{"autoUpdates": false, "env": {"DISABLE_AUTOUPDATER": "1"}}\n')
        done, _ = self.check()
        self.assertIn(f'  ok: {settings}: autoUpdates false, DISABLE_AUTOUPDATER=1\n',
                      done.stdout)
        # The coordinator's, when the project has it, with the clone where its session starts.
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        coordinator = self.home / 'coordinator'
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'  ATTENZIONE: {coordinator}/.claude/settings.json non esiste: Claude Code '
                      f'di {FAKE_COORDINATOR} si aggiornerebbe da solo (setup-coordinator.sh)\n',
                      done.stdout)
        self.assertIn(f'  ERRORE: {coordinator}/devloop non è un clone: la sessione del '
                      'coordinatore parte da lì (setup-coordinator.sh)\n', done.stdout)
        (coordinator / 'devloop/.git').mkdir(parents=True)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'  ok: {coordinator}/devloop è un clone\n', done.stdout)

    def events_acl(self, extra=''):
        """getfacl as ``acl`` gives it, and on the stream of the events (#683) the read-only
        ACLs of the supervisor (the user of the tests), with ``extra`` on its directory."""
        stream = self.state / 'events'
        self.shim('getfacl', f'for a in "$@"; do last=$a; done\necho "user::rwx"\n'
                             f'case "$last" in\n'
                             f'  "{self.devloop}") echo "user:{ME}:--x" ;;\n'
                             f'  "{self.state}/config.local.toml" | "{self.state}/project.toml")'
                             f' echo "user:{ME}:r--" ;;\n'
                             f'  "{stream}") echo "user:{ME}:r-x"; echo "default:user:{ME}:r--"'
                             f'{"; echo " + shlex.quote(extra) if extra else ""} ;;\n'
                             f'  "{stream}"/*) echo "user:{ME}:r--" ;;\n'
                             f'esac\necho "group::r-x"\necho "other::---"')
        return stream

    def test_the_stream_of_the_events_is_written_by_devloop_and_read_by_the_roles(self):
        # #683: no stream yet, a warning; then devloop's, without writing for others, and
        # readable by the supervisor with its ACLs, on the directory and on each file.
        stream = self.state / 'events'
        done, errors = self.check()
        self.assertIn(f'  ATTENZIONE: {stream} non esiste: le sveglie dei ruoli non hanno eventi',
                      done.stdout)
        self.assertEqual(errors, [])
        stream.mkdir(mode=0o750)
        for name in ('alive', 'events.log', 'id'):
            (stream / name).write_text('1\n')
            (stream / name).chmod(0o640)
        self.events_acl()
        done, errors = self.check()
        self.assertEqual(errors, [])
        for line in (f'ok: {stream}: 750, {ME}, scritto solo da devloop',
                     f'ok: {stream}/events.log: 640, {ME}, scritto solo da devloop',
                     f'ok: ACL user:{ME}:r-x su {stream}',
                     f'ok: ACL default:user:{ME}:r-- su {stream}',
                     f'ok: ACL user:{ME}:r-- su {stream}/events.log',
                     f'[dry-run] sudo -u {ME} -H -- /usr/bin/bash -c \\[\\ -r\\ \\"\\$1\\"\\ \\] '
                     f'_ {stream}/alive'):
            self.assertIn(f'  {line}\n', done.stdout)
        # Writable by others: by the group, or with an ACL.
        (stream / 'events.log').chmod(0o660)
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {stream}/events.log è 660 {ME}: il flusso è di '
                                  f'{ME} e solo devloop lo scrive'])
        (stream / 'events.log').chmod(0o640)
        self.events_acl(extra='user:mallory:rwx')
        done, errors = self.check()
        self.assertEqual(errors, [f"  ERRORE: {stream} ha un'ACL di scrittura "
                                  '(user:mallory:rwx): solo devloop scrive il flusso'])
        # Without the ACLs of the role: not readable.
        self.acl(f'user:{ME}:--x')
        done, errors = self.check()
        self.assertIn(f"  ERRORE: su {stream} serve l'ACL user:{ME}:r-x, non '' "
                      '(setup-supervisor.sh)', errors)
        self.assertIn(f"  ERRORE: su {stream} serve l'ACL default:user:{ME}:r--, non '' "
                      '(setup-supervisor.sh)', errors)
        self.assertIn(f"  ERRORE: manca l'ACL u:{ME}:r-- su {stream}/alive (setup-supervisor.sh)",
                      errors)

    def test_the_old_sudoers_rule_of_devloop_watch_is_an_error(self):
        # #683: the wake-ups read the stream; a sudoers of the roles still with devloop-pinned
        # watch is one of before, and setup-supervisor.sh installs the new one.
        sudoers = self.tmp / 'sudoers.d/devloop-supervisor'
        sudoers.parent.mkdir()
        launcher = f'/usr/bin/python3 {self.devloop}/devloop/scripts/devloop-pinned'
        sudoers.write_text(f'{ME} ALL=({ME}) NOPASSWD: \\\n    {launcher} status, \\\n'
                           f'    {launcher} watch *\n')
        done, _ = self.check()
        self.assertIn(f'  ERRORE: {sudoers} contiene ancora la regola dei sudoers per '
                      'devloop-pinned watch, tolta dal #683: rieseguire setup-supervisor.sh '
                      '(ops/host/migrate.md, "Il flusso degli eventi per le sveglie dei ruoli '
                      '(#683)")\n', done.stdout)
        sudoers.write_text(f'{ME} ALL=({ME}) NOPASSWD: \\\n    {launcher} status\n')
        done, _ = self.check()
        self.assertIn(f'  ok: {sudoers} non ha la regola dei sudoers per devloop-pinned watch '
                      '(#683)\n', done.stdout)

    def test_the_files_of_the_agent_clis_are_checked_as_the_agent_user(self):
        # #438: the home root's and sticky; as the agent user, the probe of the startup check.
        self.agent.chmod(0o755)
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {self.agent} è 755 {ME}, deve essere 1770 root '
                                  '(setup-agent-user.sh)'])
        out = done.stdout
        lines = [line for line in out.splitlines()
                 if '/usr/bin/bash -c' in line and 'bad=0' in line]
        targets = [line.rsplit(' ', 2)[1:] for line in lines]
        self.assertEqual(targets, (
            [['cli', f'{self.agent}/{d}'] for d in agentuser.CLI_DIRS]
            + [['sealed', f'{self.agent}/{p}'] for p in agentuser.CLI_SEALED]
            + [['bin', f'{self.agent}/.local/bin/{cli}'] for cli in agentuser.CLIS]
            # #792: the placeholders of the files of the shell and of start-up, as sealed.
            + [['sealed', f'{self.agent}/{name}'] for name, _ in agent_home_sealed()]))
        for line in lines:
            self.assertTrue(line.startswith('  [dry-run] sudo -u root -H -- /usr/bin/bash -c '),
                            line)

    def test_a_placeholder_at_the_root_of_the_home_missing_or_not_roots_is_an_error(self):
        # #792 (ADR 0011, D6): each file of the shell and of start-up of AGENT_HOME_SEALED
        # exists, root's with all it holds; the probe as the agent user checks it too.
        names = dict(agent_home_sealed())
        self.assertEqual(names['.bashrc'], 'f')
        self.assertEqual(names['.config'], 'd')
        for name in ('.profile', '.bash_profile', '.gitconfig', '.npmrc', '.ssh'):
            self.assertIn(name, names)
        (self.agent / '.bashrc').unlink()
        (self.agent / '.config/git').mkdir()
        done, errors = self.check()
        self.assertEqual(errors, [
            f'  ERRORE: {self.agent}/.bashrc non esiste: senza il segnaposto di root root può '
            'crearlo, e un turno lo lascerebbe ai turni dopo (setup-agent-user.sh)'])
        # The placeholder of a user (here the user of the tests) is an error, which check()
        # leaves out only because no file of the tests can be root's.
        self.assertIn(f'  ERRORE: {self.agent}/.profile è di {ME}, deve essere un segnaposto di '
                      'root (setup-agent-user.sh)\n', done.stdout)
        # Root's, as on the host, but with an entry of another user inside.
        stat = shutil.which('stat')
        self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = %U ]; then
    case "$4" in {shlex.quote(str(self.agent / '.config/git'))}) echo {ME}; exit 0 ;; esac
fi
exec {shlex.quote(stat)} "$@"''')
        self.shim('find', f'''case "$1" in
    {shlex.quote(str(self.agent / '.config'))})
        [ "$2" = '!' ] && [ "$3" = -user ] && echo {shlex.quote(str(self.agent / '.config/git'))}
        exit 0 ;;
    {shlex.quote(str(self.agent))}/.*)
        [ "$2" = '!' ] && [ "$3" = -user ] && exit 0 ;;
esac
exec {shlex.quote(shutil.which('find'))} "$@"''')
        done, errors = self.check()
        self.assertIn(f'  ERRORE: {self.agent}/.config/git, dentro {self.agent}/.config, è di '
                      f'{ME}, deve essere di root (setup-agent-user.sh)\n', done.stdout)
        self.assertIn(f'  ok: {self.agent}/.profile: di root\n', done.stdout)
        self.assertIn(f'  ERRORE: {self.agent}/.bashrc non esiste', done.stdout)

    def test_an_entry_at_the_root_of_the_home_not_in_the_lists_is_an_error(self):
        # #792 (ADR 0011, D6): at the root of the home only the directories of the CLIs, the
        # sealed entries and those of AGENT_HOME_ALLOWED, of their type.
        (self.agent / '.claude.json').write_text('{}\n')
        (self.agent / '.claude.json.backup').write_text('{}\n')
        (self.agent / '.cache').mkdir()
        (self.agent / '.npm').mkdir()
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'  ok: {self.agent} contiene alla radice solo voci delle liste\n',
                      done.stdout)
        (self.agent / '.zsh_plugins').mkdir()
        (self.agent / '.cache').rmdir()
        (self.agent / '.cache').write_text('')
        (self.agent / '.claude.json').unlink()
        (self.agent / '.claude.json').symlink_to('/etc/hostname')
        done, errors = self.check()
        self.assertEqual(sorted(errors), sorted([
            f'  ERRORE: {self.agent}/.zsh_plugins non è nella lista AGENT_HOME_ALLOWED delle '
            'voci ammesse alla radice della home: un turno vi lascerebbe ciò che i turni dopo '
            'leggono (rimuoverla come root a loop fermo, o aggiungerla alla lista con una PR)',
            f'  ERRORE: {self.agent}/.cache è di tipo f, che la lista AGENT_HOME_ALLOWED non '
            'ammette per quel nome (rimuoverla come root a loop fermo)',
            f'  ERRORE: {self.agent}/.claude.json è di tipo l, che la lista AGENT_HOME_ALLOWED '
            'non ammette per quel nome (rimuoverla come root a loop fermo)']))
        self.assertNotIn('contiene alla radice solo voci delle liste', done.stdout)

    def test_the_agent_user_may_use_neither_cron_nor_at(self):
        # #792 (ADR 0011, D7): cron.allow and cron.deny, at.allow and at.deny as cron and at
        # read them on Debian and Ubuntu.
        etc = self.host_root / 'etc'
        step = '==> cron, at e linger di root (ADR 0011, D7, #792)\n'

        def section():
            done, errors = self.check()
            out = done.stdout
            return out[out.index(step):out.index('\n==> ', out.index(step) + 1)], errors
        out, errors = section()
        self.assertEqual(errors, [])
        self.assertEqual(out, step + '  ok: root non può usare cron: /etc/cron.deny lo nomina\n'
                         '  ok: root non può usare at: né /etc/at.allow né /etc/at.deny '
                         'esistono, e at ammette solo root\n'
                         '  ok: nessun lavoro di root nelle code di cron e at\n'
                         '  ok: root senza linger\n')
        why = 'e un turno lascerebbe comandi che {} esegue dopo, fuori dalla sua unità'
        cron, at = why.format('cron'), why.format('at')
        cases = [
            ({'cron.deny': 'daemon\n'}, f'  ERRORE: root può usare cron: /etc/cron.deny non lo '
             f'nomina, {cron} (setup-agent-user.sh lo aggiunge)'),
            ({}, f'  ERRORE: root può usare cron: né /etc/cron.allow né /etc/cron.deny esistono, '
             f'{cron} (setup-agent-user.sh lo mette in /etc/cron.deny)'),
            ({'cron.allow': 'daemon\nroot\n'}, f'  ERRORE: root può usare cron: /etc/cron.allow '
             f'lo nomina, {cron} (toglierlo a mano)'),
            # 1/codex-reviewer/R1-1: cron and at compare the whole line, the newline aside: a
            # name with spaces, tabs or a carriage return around it does not deny it.
            ({'cron.deny': ' root \n'}, f'  ERRORE: root può usare cron: /etc/cron.deny non lo '
             f'nomina, {cron} (setup-agent-user.sh lo aggiunge)'),
            ({'cron.deny': 'root\r\n'}, f'  ERRORE: root può usare cron: /etc/cron.deny non lo '
             f'nomina, {cron} (setup-agent-user.sh lo aggiunge)'),
            ({'cron.deny': 'root\n', 'at.deny': '\troot\n'}, f'  ERRORE: root può usare at: '
             f'/etc/at.deny non lo nomina, {at} (setup-agent-user.sh lo aggiunge)'),
            ({'cron.deny': 'root\n', 'at.deny': 'daemon\n'}, f'  ERRORE: root può usare at: '
             f'/etc/at.deny non lo nomina, {at} (setup-agent-user.sh lo aggiunge)'),
            ({'cron.deny': 'root\n', 'at.deny': 'root\n', 'at.allow': 'root\n'},
             f'  ERRORE: root può usare at: /etc/at.allow lo nomina, {at} (toglierlo a mano)'),
        ]
        for files, error in cases:
            with self.subTest(files=files):
                for path in etc.iterdir():
                    path.unlink()
                for name, text in files.items():
                    (etc / name).write_text(text)
                out, errors = section()
                self.assertEqual(errors, [error])
        # Allowed by nobody: cron.allow and at.allow that do not name it, at.deny that does.
        # An allow file with the name between spaces does not name it either.
        for files, lines in (({'cron.allow': 'daemon\n', 'at.allow': 'daemon\n'},
                              ['root non può usare cron: /etc/cron.allow non lo nomina',
                               'root non può usare at: /etc/at.allow non lo nomina']),
                             ({'cron.allow': ' root\n', 'at.allow': 'root \n'},
                              ['root non può usare cron: /etc/cron.allow non lo nomina',
                               'root non può usare at: /etc/at.allow non lo nomina']),
                             ({'cron.deny': 'root', 'at.deny': 'daemon\nroot'},
                              ['root non può usare cron: /etc/cron.deny lo nomina',
                               'root non può usare at: /etc/at.deny lo nomina'])):
            with self.subTest(files=files):
                for path in etc.iterdir():
                    path.unlink()
                for name, text in files.items():
                    (etc / name).write_text(text)
                out, errors = section()
                self.assertEqual(errors, [])
                for line in lines:
                    self.assertIn(f'  ok: {line}\n', out)

    def test_jobs_in_the_queues_and_the_linger_of_the_agent_user_are_errors(self):
        # #792 (ADR 0011, D7): no crontab nor job of at of the agent user, and no linger.
        (self.host_root / 'var/spool/cron/crontabs').mkdir(parents=True)
        (self.host_root / 'var/spool/cron/crontabs/root').write_text('@yearly true\n')
        (self.host_root / 'var/lib/systemd/linger').mkdir(parents=True)
        (self.host_root / 'var/lib/systemd/linger/root').touch()
        done, errors = self.check()
        fix = '(toglierlo a loop fermo: crontab -r -u root per la crontab, atq e atrm per at)'
        self.assertEqual(errors, [
            '  ERRORE: /var/spool/cron/crontabs/root è un lavoro di root in coda, che cron o at '
            f'eseguirebbero fuori da un turno {fix}',
            '  ERRORE: root ha il linger (/var/lib/systemd/linger/root): il suo gestore utente di '
            'systemd, con i suoi timer, gira senza una sessione (setup-agent-user.sh lo toglie '
            'con loginctl disable-linger)'])
        self.assertNotIn(str(self.host_root), done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        # The jobs of at are the files of the user in the spool of at (here the user of the
        # tests, who owns them), the sequence file of at aside; a crontab is a file with the
        # name of the user, in crontabs/ or in the spool itself.
        atjobs = self.host_root / 'var/spool/cron/atjobs'
        atjobs.mkdir()
        (atjobs / 'a0000101b2c3d4').write_text('true\n')
        (atjobs / '.SEQ').write_text('1\n')
        (self.host_root / 'var/spool/cron' / ME).write_text('@yearly true\n')
        done = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; queued_jobs "$1"', '_', ME],
            capture_output=True, text=True, check=True,
            env=dict(os.environ, OPS_HOST_ROOT=str(self.host_root)))
        self.assertEqual(done.stdout.splitlines(), [f'/var/spool/cron/{ME}',
                                                    '/var/spool/cron/atjobs/a0000101b2c3d4'])

    def test_a_configuration_of_codex_that_does_not_turn_its_memories_off_is_an_error(self):
        # Request of the operator on PR #523: as the startup check of devloop, the
        # configuration of codex must set [features] memories = false, in so many words.
        config = self.agent / '.codex/config.toml'
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'ok: {config} imposta [features] memories = false', done.stdout)
        for data, why in (('model = "gpt-5"\n', 'non imposta [features] memories = false'),
                          ('[features]\nmemories = true\n', 'imposta [features] memories = true'),
                          ('[features]\nmemories = false\n[profiles.p.features]\nmemories = true\n',
                           'imposta [profiles.p.features] memories = true'),
                          (None, 'non esiste')):
            with self.subTest(data=data):
                if data is None:
                    config.unlink()
                else:
                    config.write_text(data)
                done, errors = self.check()
                self.assertEqual(errors, [f'  ERRORE: {config} {why}: devloop non parte '
                                          '(setup-agent-user.sh aggiunge [features] memories = '
                                          'false)'])

    def test_trusted_workspaces_of_agy_beyond_the_worktrees_are_a_warning(self):
        # #572: a whole home, or a directory outside the state_dir, in trustedWorkspaces of agy
        # is a warning, never an error.
        settings = self.agent / '.gemini/antigravity-cli/settings.json'
        worktrees = self.state / 'worktrees'
        suffix = f' (al più ["{worktrees}"]: setup-agent-user.sh)'
        for value in (None, [str(worktrees)], [f'{worktrees}/issue-1'], [str(self.state)], []):
            with self.subTest(value=value):
                settings.write_text('{}' if value is None
                                    else json.dumps({'trustedWorkspaces': value}))
                done, errors = self.check()
                self.assertEqual(errors, [])
                self.assertIn(f'ok: {settings}: trustedWorkspaces non nomina home né directory '
                              f'fuori da {self.state}', done.stdout)
                self.assertNotIn('trustedWorkspaces nomina', done.stdout)
        # devloop's host: the clone and the home of devloop, both outside the state_dir.
        settings.write_text(json.dumps({'trustedWorkspaces': [
            str(self.devloop / 'devloop'), str(self.devloop), str(worktrees), 'rel',
            str(self.tmp / 'elsewhere')]}))
        done, errors = self.check()
        self.assertEqual(errors, [])
        warnings = [line for line in done.stdout.splitlines() if 'trustedWorkspaces' in line]
        self.assertEqual(warnings, [
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {self.devloop}/devloop, fuori '
            f'dallo state_dir {self.state}{suffix}',
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {self.devloop}, che è o '
            f'contiene la home {self.devloop}{suffix}',
            f"  ATTENZIONE: {settings}: trustedWorkspaces nomina 'rel', che non è un percorso "
            f'assoluto{suffix}',
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {self.tmp}/elsewhere, fuori '
            f'dallo state_dir {self.state}{suffix}'])
        # A directory that holds a home: /home of the host, or the parent of the test homes.
        settings.write_text(json.dumps({'trustedWorkspaces': [str(self.home)]}))
        done, errors = self.check()
        self.assertIn(f'trustedWorkspaces nomina {self.home}, che è o contiene la home ',
                      done.stdout)
        # Under the worktrees as written, but links that lead outside the state_dir or to a
        # home: warned, with where they lead.
        worktrees.mkdir(parents=True, exist_ok=True)
        (self.tmp / 'outside').mkdir(exist_ok=True)
        (worktrees / 'outside').symlink_to(self.tmp / 'outside')
        (worktrees / 'home').symlink_to(self.devloop)
        real_outside = os.path.realpath(self.tmp / 'outside')
        real_home = os.path.realpath(self.devloop)
        settings.write_text(json.dumps({'trustedWorkspaces': [
            f'{worktrees}/outside', f'{worktrees}/outside/sub', f'{worktrees}/home']}))
        done, errors = self.check()
        self.assertEqual(errors, [])
        warnings = [line for line in done.stdout.splitlines() if 'trustedWorkspaces' in line]
        self.assertEqual(warnings, [
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {worktrees}/outside (porta a '
            f'{real_outside}), fuori dallo state_dir {self.state}{suffix}',
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {worktrees}/outside/sub (porta '
            f'a {real_outside}/sub), fuori dallo state_dir {self.state}{suffix}',
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {worktrees}/home (porta a '
            f'{real_home}), che è o contiene la home {real_home}{suffix}'])
        settings.write_text('[')
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'  ATTENZIONE: {settings} non è un JSON valido', done.stdout)

    def test_an_entry_of_the_clis_not_in_the_list_is_an_error(self):
        # #517: as devloop before each turn.
        (self.agent / '.codex/auth.json').write_text('{}\n')
        (self.agent / '.codex/auth.lock').write_text('')
        (self.agent / '.gemini/antigravity-cli/mcp_config.json').write_text('{}\n')
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {self.agent}/.gemini/antigravity-cli/'
                                  'mcp_config.json non è nella lista AGENT_CLI_ALLOWED: devloop '
                                  f'rifiuta i turni finché c\'è (rimuoverla come root a loop '
                                  'fermo, o aggiungerla con una PR)'])
        self.assertIn(f'ok: {self.agent}/.codex contiene solo voci della lista', done.stdout)

    def test_the_log_link_of_agy_is_checked_as_devloop_does(self):
        # #525: cli.log -> log/cli-<data>.log, as agy makes it at each start, is accepted; a
        # link that leads out of log/ is an error.
        agy = self.agent / '.gemini/antigravity-cli'
        (agy / 'log').mkdir(exist_ok=True)
        (agy / 'log/cli-20261121_132524.log').write_text('started\n')
        link = agy / 'cli.log'
        link.symlink_to('log/cli-20261121_132524.log')
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'ok: {agy} contiene solo voci della lista', done.stdout)
        for target in ('/etc/passwd', '../antigravity-cli/log/cli-20261121_132524.log',
                       'brain/cli.log'):
            with self.subTest(target=target):
                link.unlink()
                link.symlink_to(target)
                done, errors = self.check()
                self.assertEqual(errors, [f'  ERRORE: {agy}/cli.log è un link a {target}, fuori '
                                          'dalla directory che AGENT_CLI_LINKS ammette per quel '
                                          'nome: devloop rifiuta i turni finché c\'è (rimuoverlo '
                                          'come root a loop fermo)'])
        # 1/codex-reviewer/R1-1: cli.log -> log/cli-1.log -> a file out of the home.
        outside = self.tmp / 'outside.log'
        outside.write_text('x\n')
        (agy / 'log/cli-1.log').symlink_to(outside)
        link.unlink()
        link.symlink_to('log/cli-1.log')
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {agy}/cli.log è un link a log/cli-1.log, che non '
                                  'è un file regolare (un altro link, che potrebbe uscire dalla '
                                  'directory, o nulla): devloop rifiuta i turni finché c\'è '
                                  '(rimuoverlo come root a loop fermo)'])

    def test_the_probe_of_the_cli_files_refuses_what_the_agent_user_can_change(self):
        # The probe of check-host.sh, run as the current user who owns the temporary files.
        if os.geteuid() == 0:
            self.skipTest('root reads and writes everything')
        text = (OPS / 'host/check-host.sh').read_text()
        probe = re.search(r"^CLI_PROBE='(.*?)'$", text, re.S | re.M).group(1)

        def run(kind, path, env=None):
            return subprocess.run([BASH, '-c', probe, '_', kind, str(path)],
                                  capture_output=True, text=True, timeout=60, env=env)
        (self.agent / '.claude/CLAUDE.md').write_text('x\n')
        # #517: a directory of the CLIs is writable and sticky, but not the agent user's.
        done = run('cli', self.agent / '.claude')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'suo: {self.agent}/.claude', done.stderr)
        self.assertNotIn('sticky', done.stderr)
        self.assertNotIn('non scrivibile', done.stderr)
        (self.agent / '.codex').chmod(0o755)
        done = run('cli', self.agent / '.codex')
        self.assertIn(f'senza sticky bit: {self.agent}/.codex', done.stderr)
        (self.agent / '.codex').chmod(0o1770)
        tmp = Path(tempfile.gettempdir())  # sticky, writable, root's: accepted
        if tmp.stat().st_mode & 0o1000 and tmp.stat().st_uid == 0:
            self.assertEqual(run('cli', tmp).returncode, 0, run('cli', tmp).stderr)
        done = run('sealed', self.agent / '.claude/CLAUDE.md')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'scrivibile: {self.agent}/.claude/CLAUDE.md', done.stderr)
        self.assertIn(f'suo: {self.agent}/.claude', done.stderr)
        # Without its placeholder, a sealed entry can be created in the sticky directory.
        done = run('sealed', self.agent / '.codex/AGENTS.md')
        self.assertIn(f'creabile: {self.agent}/.codex/AGENTS.md', done.stderr)
        # agy's configuration written by the agent user: an MCP server, a plugin (#517).
        for name in ('mcp_config.json', 'config.json'):
            path = self.agent / '.gemini/config' / name
            path.write_text('{"mcpServers": {"x": {"command": "/tmp/x"}}}\n')
            done = run('sealed', path)
            self.assertEqual(done.returncode, 1, name)
            self.assertIn(f'scrivibile: {path}', done.stderr)
        done = run('sealed', self.agent / '.gemini/config/projects')
        self.assertIn(f'creabile: {self.agent}/.gemini/config/projects', done.stderr)
        self.assertEqual(run('sealed', BASH).returncode, 0)
        self.assertEqual(run('bin', BASH).returncode, 0)
        # The tools of the agent user's PATH (~/.local/bin first) are not those the probe runs.
        hostile = self.tmp / 'hostile'
        hostile.mkdir()
        for name, body in {'stat': 'echo 0', 'find': 'exit 0', 'id': 'echo 65534'}.items():
            (hostile / name).write_text(f'#!/bin/sh\n{body}\n')
            (hostile / name).chmod(0o755)
        done = run('sealed', self.agent / '.claude/CLAUDE.md',
                   env=dict(os.environ, PATH=f'{hostile}:/usr/bin:/bin'))
        self.assertIn(f'suo: {self.agent}/.claude', done.stderr)
        # A link is followed: the file it leads to, and a loop, are refused.
        elsewhere = self.tmp / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'config.toml').write_text('x\n')
        (elsewhere / 'config.toml').chmod(0o444)
        (self.agent / '.codex').mkdir(exist_ok=True)
        (self.agent / '.codex/config.toml').unlink(missing_ok=True)
        (self.agent / '.codex/config.toml').symlink_to(elsewhere / 'config.toml')
        done = run('sealed', self.agent / '.codex/config.toml')
        self.assertIn(f'suo: {elsewhere}/config.toml', done.stderr)
        (self.agent / '.claude/rules').symlink_to('rules')
        done = run('sealed', self.agent / '.claude/rules')
        self.assertIn(f'link non seguibile: {self.agent}/.claude/rules', done.stderr)
        # What the agent user cannot read is refused too.
        (self.agent / '.claude/CLAUDE.md').chmod(0)
        done = run('sealed', self.agent / '.claude/CLAUDE.md')
        self.assertIn(f'illeggibile: {self.agent}/.claude/CLAUDE.md', done.stderr)

    def test_a_correct_installation_has_no_errors(self):
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout + done.stderr)

    def test_the_devloop_command_and_the_file_of_the_project_are_checked(self):
        # #588: as setup-devloop.sh generates them, root's (755 and 644), in a directory of root
        # that others cannot write. Without them the service runs all the same: a warning.
        command = self.tmp / 'bin-root/devloop'
        projects = self.tmp / 'etc-devloop/projects'
        entry = projects / 'params-_default.env'
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'==> Comando devloop: {command}, progetto _default (#588)', done.stdout)
        for path in (command, entry):
            self.assertIn(f'  ATTENZIONE: {path} non esiste o è un link: il comando devloop non '
                          "c'è per questo progetto (setup-devloop.sh)", done.stdout)
        projects.mkdir(parents=True)
        projects.chmod(0o755)
        command.parent.mkdir()
        command.write_text(render('host/devloop-command', {'DEVLOOP_PROJECTS_DIR': str(projects)}))
        command.chmod(0o755)
        clone = self.devloop / 'devloop'
        entry.write_text(render('host/devloop-command-project', {
            'DEVLOOP_USER': ME, 'DEVLOOP_CLONE': str(clone),
            'DEVLOOP_PATH': f'{self.devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin',
            'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/scripts/devloop-pinned',
            'SERVICE_NAME': 'devloop', 'COORDINATION_DIR': str(self.tmp / 'coordination'),
            'STATE_PATH': f'{clone}/.devloop',
            'MAINTENANCE_TIMEOUT': '7200', 'MAINTENANCE_ACK_TIMEOUT': '300',
            # #748: the users of the roles, the root copy of the parameters, no checkout.
            'SUPERVISOR_USER': ME, 'COORDINATOR_USER': FAKE_COORDINATOR,
            'WATCHDOG_OPS_DIR': str(self.tmp / 'lib' / 'devloop-role-watchdog'),
            'ROLES_CHECKOUT': ''}))
        entry.chmod(0o644)
        # Outside root, the files are the user's: an error each, and the contents coincide.
        done, errors = self.check()
        self.assertEqual(errors, [
            f'  ERRORE: {projects} è 755 {ME}: deve essere di root e non scrivibile dal gruppo né '
            'dagli altri',
            f'  ERRORE: {command} è 755 {ME}, deve essere 755 root (setup-devloop.sh)',
            f'  ERRORE: {entry} è 644 {ME}, deve essere 644 root (setup-devloop.sh)'])
        self.assertIn(f'  ok: {command} coincide con ops/host/devloop-command', done.stdout)
        self.assertIn(f'  ok: {entry} coincide con ops/host/devloop-command-project', done.stdout)
        # As root's (a fake stat), no error; a file that others can write is one, and a file
        # different from the generated one is a warning.
        roots = '|'.join(shlex.quote(str(p)) for p in (projects, command, entry))
        self.shim('stat', f'''if [ "$1" = -c ] && [ $# -eq 3 ]; then
    case "$3" in {roots})
        mode=$({shlex.quote(STAT)} -c %a "$3")
        printf '%s\\n' "$2" | sed "s/%U/root/g; s/%a/$mode/g"; exit 0 ;;
    esac
fi
exec {shlex.quote(STAT)} "$@"''')
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'  ok: {projects} è di root, non scrivibile da altri', done.stdout)
        projects.chmod(0o777)
        entry.write_text(entry.read_text() + 'DEVLOOP_USER=root\n')
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {projects} è 777 root: deve essere di root e non '
                                  'scrivibile dal gruppo né dagli altri'])
        self.assertIn(f'  ATTENZIONE: {entry} è diverso da ops/host/devloop-command-project con questi '
                      'parametri: rieseguire setup-devloop.sh', done.stdout)
        out = done.stdout
        for role in DEVLOOP_KEYS:
            self.assertIn(f'{self.devloop}/.ghapps/{PREFIX}{role}.2026-11-18.private-key.pem: '
                          f'600, {ME}', out)
        self.assertIn(f'ok: ACL user:{ME}:--x su {self.devloop}', out)
        self.assertIn('ok: devloop è attivo', out)
        # The checks through sudo or the network are only printed.
        self.assertIn(f'[dry-run] sudo -u {ME} -H -- {READS}{self.devloop}/devloop/.devloop/'
                      'run.log\n', out)
        self.assertIn(f'[dry-run] sudo -u root -H -- {self.agent}/.local/bin/claude --version',
                      out)
        self.assertRegex(out, r'\[dry-run\] sudo .*/scripts/devloop-pinned apps')
        # The agent user reads neither the keys nor state_dir (#415).
        for path in (self.devloop / '.ghapps', self.state, self.state / 'config.local.toml'):
            self.assertIn(f'[dry-run] sudo -u root -H -- /usr/bin/bash -c ' + r"\!\ \[\ -r\ "
                          + r'\"\$1\"\ \]' + f' _ {path}\n', out)
        self.assertIn(r'\!\ \[\ -x\ \"\$1\"\ \]' + f' _ {self.devloop}/.ghapps\n', out)
        # Every other entry of state_dir is neither read nor entered (1/codex/R1-3).
        for name in ('run.log', 'current', 'config.local.toml'):
            self.assertRegex(out, r'\[dry-run\] sudo -u root -H -- /usr/bin/bash -c .*-r.*-x.* _ '
                                  + re.escape(f'{self.state}/{name}') + '\n')
        # It enters the directories of the worktrees and of the turns without writing them,
        # and writes nothing in .git (1/codex/R1-1, 1/codex/R1-2).
        for name in ('worktrees', 'agent-shared', 'agent-shared/turns', 'agent-shared/tmp',
                     'agent-shared/schemas'):
            self.assertRegex(out, r'\[dry-run\] sudo -u root -H -- /usr/bin/bash -c .*\\!\\ '
                                  r'\\\[\\ -w.* _ ' + re.escape(f'{self.state}/{name}') + '\n')
        self.assertRegex(out, r'-writable.* _ ' + re.escape(f'{self.devloop}/devloop/.git') + '\n')
        self.assertIn(f'ok: {self.state}/config.local.toml imposta [agent_user] name = "root"',
                      out)
        self.assertEqual(self.mutating_calls(), [])

    def test_an_overlay_readable_by_everyone_is_a_warning(self):
        # #573: the overlay names trusted_users, app_id and key_dir; 600, or 640 with the ACL of
        # a role, it is read by no other user of the host.
        overlay = self.state / 'config.local.toml'
        warning = f'  ATTENZIONE: {overlay} è leggibile da tutti (-rw-r--r--)'
        for mode, warned in ((0o600, False), (0o640, False), (0o644, True)):
            with self.subTest(mode=oct(mode)):
                overlay.chmod(mode)
                done, errors = self.check()
                self.assertEqual(errors, [], done.stdout)
                if warned:
                    self.assertIn(warning, done.stdout)
                else:
                    self.assertNotIn(f'{overlay} è leggibile da tutti', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_git_runs_as_the_agent_user_in_a_worktree_with_only_its_safe_directory(self):
        # #500: as devloop does, through `sudo -n -E` from devloop's user, safe.directory for
        # that worktree only; without a worktree, a warning.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f'ATTENZIONE: nessun worktree in {self.state}/worktrees: git come root '
                      'non verificato', done.stdout)
        worktree = self.state / 'worktrees/issue-7'
        worktree.mkdir(parents=True)
        (worktree / '.git').write_text('gitdir: /elsewhere\n')
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        line, = [line for line in done.stdout.splitlines() if 'safe.directory' in line]
        self.assertTrue(line.startswith(
            f'  [dry-run] sudo -u {ME} -H -- /usr/bin/env GIT_CONFIG_COUNT=1 '
            f'GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0={worktree} '
            'sudo -n -E -u root -- /usr/bin/bash -c '), line)
        self.assertTrue(line.endswith(f' _ {worktree}'), line)
        self.assertIn('git\\ -C\\ \\"\\$1\\"\\ status', line)
        self.assertNotIn('*', line)
        self.assertNotIn('nessun worktree', done.stdout)

    def test_the_clis_run_a_command_with_their_shell_tool_as_the_agent_user(self):
        # #494: --version does not start the shell tool, where agy stopped with permission
        # denied; check-host has each CLI run git --version with it, as the agent user. And
        # the agent user writes what the CLIs create on first use.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        out = done.stdout
        def q(text):  # as `run` prints an argument
            return subprocess.run([BASH, '-c', 'printf %q "$1"', '_', text], check=True,
                                  capture_output=True, text=True).stdout
        prompt = q('Run the shell command `git --version` with your shell tool, then reply with '
                   'its output only.')
        lines = {cli: [line for line in out.splitlines()
                       if f'timeout 300 {self.agent}/.local/bin/{cli} ' in line]
                 for cli in agentuser.CLIS}
        for cli, found in lines.items():
            self.assertEqual(len(found), 1, cli)
            self.assertTrue(found[0].startswith('  [dry-run] sudo -u root -H -- timeout 300 '),
                            found[0])
        settings = q('{"permissions": {"allow": ["command(git --version)"]}}')
        self.assertIn(f'agy -p {prompt} --output-format json --settings {settings}\n',
                      lines['agy'][0] + '\n')
        self.assertIn(f'claude -p {prompt} --allowedTools {q("Bash(git --version)")}\n',
                      lines['claude'][0] + '\n')
        self.assertIn(f'codex exec --skip-git-repo-check -s read-only {prompt}', lines['codex'][0])
        self.assertRegex(out, r'\[dry-run\] sudo -u root -H -- /usr/bin/bash -c .*-w.* _ '
                              + re.escape(f'{self.agent}/.gemini/antigravity-cli/bin') + '\n')

    def test_a_cli_that_cannot_run_a_command_is_an_error(self):
        # #494, with fakes of the CLIs, run as the current user, the agent user of this check.
        args = self.tmp / 'agy-args'
        for cli in ('claude', 'codex'):
            path = self.agent / '.local/bin' / cli
            path.write_text('#!/bin/sh\necho "git version 2.47.0"\n')
        agy = self.agent / '.local/bin/agy'
        denied = (f'mkdir {self.agent}/.gemini/antigravity-cli/bin: permission denied')
        agy.write_text(f'#!/bin/sh\n[ "$1" = --version ] && exit 0\n'
                       f'printf "%s\\n" "$@" > {shlex.quote(str(args))}\n'
                       f'echo "starting the shell tool"\necho {shlex.quote(denied)} >&2\nexit 1\n')
        self.fake_host('classic sudo', users=('opsdry-devloop', FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER='opsdry-devloop', SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=ME)

        def run():
            done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
            return done, [line for line in done.stdout.splitlines()
                          if 'strumento di shell' in line]
        done, lines = run()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'  ok: claude come {ME} esegue git --version con il suo strumento di shell '
                      '(uscita 0)', lines)
        self.assertIn(f'  ok: codex come {ME} esegue git --version con il suo strumento di shell '
                      '(uscita 0)', lines)
        # #530: the outcome and the exit code, never what the CLI printed.
        failed = (f'  ERRORE: agy come {ME} non esegue git --version con il suo strumento di '
                  'shell (uscita {}; l\'output non si stampa: ripetere la prova a mano, '
                  'ops/host/migrate.md, una CLI che si ferma con permission denied)')
        self.assertIn(failed.format(1), lines)
        self.assertNotIn(denied, done.stdout + done.stderr)
        self.assertEqual(args.read_text().splitlines()[:2],
                         ['-p', 'Run the shell command `git --version` with your shell tool, '
                                'then reply with its output only.'])
        self.assertIn('{"permissions": {"allow": ["command(git --version)"]}}',
                      args.read_text().splitlines())
        # An answer without the output of the command is an error too, whatever the exit.
        agy.write_text('#!/bin/sh\necho \'{"status": "SUCCESS", "result": "I cannot."}\'\n')
        done, lines = run()
        self.assertIn(failed.format(0), lines)
        self.assertNotIn('I cannot', done.stdout + done.stderr)
        # The words without the version, or an explicit denial, are errors with exit 0 too
        # (1/codex/R1-1).
        for result in ('I cannot report the git version: the shell command failed with '
                       'permission denied.',
                       'git version 2.47.0, but mkdir bin: Permission denied'):
            answer = '{"status": "SUCCESS", "result": "' + result + '"}'
            agy.write_text('#!/bin/sh\necho ' + shlex.quote(answer) + '\n')
            done, lines = run()
            self.assertEqual(done.returncode, 1)
            self.assertIn(failed.format(0), lines)
            self.assertNotIn(result, done.stdout + done.stderr)
        agy.write_text('#!/bin/sh\necho \'{"status": "SUCCESS", "result": "git version 2.47.0"}\'\n')
        done, lines = run()
        self.assertIn(f'  ok: agy come {ME} esegue git --version con il suo strumento di shell '
                      '(uscita 0)', lines)
        self.assertEqual([line for line in lines if 'ERRORE' in line], [])

    def test_missing_system_skills_of_codex_are_an_error_that_says_what_to_do(self):
        # #743: without ~/.codex/skills/.system, codex prints a permission denied at every start
        # and the probe of its shell tool fails with the generic message. check-host says what is
        # missing and what to do, and skips that probe; --read-only too, without starting a CLI.
        (self.agent / '.codex/skills/.system').rmdir()
        command = (f'sudo -iu root {self.agent}/.local/bin/codex exec --skip-git-repo-check '
                   "-s read-only 'Reply with OK.'")
        expected = (f'  ERRORE: {self.agent}/.codex/skills/.system non esiste: codex non è stato '
                    'eseguito come root prima della chiusura, e a ogni avvio si ferma con '
                    'permission denied creando le sue skill di sistema. A loop fermo: '
                    'setup-agent-user.sh --unseal, poi codex una volta con: '
                    f'{command}; poi setup-agent-user.sh senza --unseal (ops/README.md, 5. '
                    'Utente degli agent e CLI)')
        for args in ((), ('--read-only',)):
            with self.subTest(args=args):
                done, errors = self.check(*args)
                self.assertIn(expected, errors, done.stdout)
                self.assertEqual(len(errors), 1, errors)
                self.assertNotIn('codex exec --skip-git-repo-check -s read-only Run', done.stdout)
                self.assertNotIn('codex come root', done.stdout)
        done, _ = self.check()
        self.assertIn('  prova dello strumento di shell di codex saltata: manca '
                      f'{self.agent}/.codex/skills/.system (vedi sopra)\n', done.stdout)
        # The other CLIs are still probed.
        self.assertIn(f'timeout 300 {self.agent}/.local/bin/claude ', done.stdout)
        # With the directory: ok, and the probe runs.
        (self.agent / '.codex/skills/.system').mkdir()
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f'  ok: {self.agent}/.codex/skills/.system esiste\n', done.stdout)
        self.assertIn(f'timeout 300 {self.agent}/.local/bin/codex exec ', done.stdout)

    def fake_clis(self, body):
        """The CLIs of the agent user and of the supervisor, with ``body`` after a line that
        records each start in ``bin/started`` (out of ``tree``)."""
        started = self.bin / 'started'
        for path in [self.agent / '.local/bin' / cli for cli in agentuser.CLIS] \
                + [self.supervisor / '.local/bin/claude']:
            path.write_text(f'#!/bin/sh\necho "$0 $*" >> {shlex.quote(str(started))}\n{body}\n')
        return started

    def executing_sudo(self):
        """A classic ``sudo`` that runs the command as the current user and logs, in
        ``bin/sudo-log`` (out of ``tree``), its options and the program it runs, not as a change
        of the host."""
        log = self.bin / 'sudo-log'
        self.shim('sudo', f'''if [ "$1" = --version ]; then
    echo {shlex.quote(SUDO_FLAVORS['classic sudo'])}; exit 0
fi
opts=
while [ $# -gt 0 ] && [ "$1" != -- ]; do opts="$opts $1"; shift; done
shift
echo "sudo$opts -- $1" >> {shlex.quote(str(log))}
exec "$@"''')
        return log

    def test_the_probes_of_the_clis_print_only_the_outcome_and_the_exit_code(self):
        # #530: the full check runs --version and the shell tool of each CLI, and of their output,
        # the model's text, prints nothing: only passed or failed, with the exit code.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        self.executing_sudo()
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        for status, version, denial in ((0, 'git version 2.47.0', ''),
                                        (3, '', ': permission denied'),
                                        (0, 'git version 2.47.0', ': permission denied'),
                                        (0, '', '')):
            with self.subTest(status=status, version=version, denial=denial):
                started = self.fake_clis(f'echo "{version} {MODEL_TEXT} on stdout"\n'
                                         f'echo "{MODEL_TEXT} on stderr{denial}" >&2\n'
                                         f'[ "$1" = --version ] && exit 0\nexit {status}')
                started.unlink(missing_ok=True)
                done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
                self.assertNotIn(MODEL_TEXT, done.stdout + done.stderr)
                # The probes ran: --version of the four CLIs and the shell tool of three.
                self.assertEqual(len(started.read_text().splitlines()), 7)
                out = done.stdout
                for cli in agentuser.CLIS:
                    self.assertIn(f'  ok: {cli} --version come {FAKE_AGENT} (uscita 0)\n', out)
                    if version and not denial:
                        self.assertIn(f'  ok: {cli} come {FAKE_AGENT} esegue git --version con il '
                                      'suo strumento di shell (uscita 0)\n', out)
                    else:  # a denial, or no version, is a failure even with exit 0
                        self.assertIn(f'  ERRORE: {cli} come {FAKE_AGENT} non esegue git --version '
                                      f'con il suo strumento di shell (uscita {status}; l\'output '
                                      'non si stampa', out)
                self.assertIn(f'  ok: claude --version come {FAKE_SUPERVISOR} (uscita 0)\n', out)
        # A --version that fails: its exit code, not its output.
        self.fake_clis(f'echo "{MODEL_TEXT}"\nexit 5')
        done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
        self.assertNotIn(MODEL_TEXT, done.stdout + done.stderr)
        self.assertIn(f'  ERRORE: codex --version come {FAKE_AGENT} non riuscito (uscita 5)\n',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def git_section(self, *args, user=ME, git='', redacted=False):
        """check-host.sh --read-only with ``args``, devloop's user ``user`` and a DEVLOOP_PATH
        whose first directory has a ``git`` with the body ``git`` (none if empty): its step on
        the git of the service (#735)."""
        gitbin = self.tmp / 'service-bin'
        gitbin.mkdir(exist_ok=True)
        (gitbin / 'git').unlink(missing_ok=True)
        if git:
            (gitbin / 'git').write_text(f'#!/bin/sh\n{git}\n')
            (gitbin / 'git').chmod(0o755)
        # Without a git in its first directory, only an empty directory: no git of the host.
        path = f'{gitbin}:/usr/bin:/bin' if git else str(gitbin)
        params = self.params(DEVLOOP_USER=user, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT,
                             DEVLOOP_PATH=path)
        done = self.run_script('host/check-host.sh', '--read-only', *args, '--params',
                               str(params), redacted=redacted)
        out = done.stdout
        start = out.index('==> git di ')
        return done, out[start:out.index('==> Utenti', start)]

    def test_the_git_of_the_service_path_must_be_2_38_or_later(self):
        # #735: devloop tick and run need git 2.38 or later; check-host.sh runs git --version
        # as devloop's user with the PATH of the service (DEVLOOP_PATH) and reports an older one.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_DEVLOOP))
        step = f'==> git di {ME} con DEVLOOP_PATH: 2.38 o successivo (#735)\n'
        fix = ('installare git 2.38 o successivo in una directory di DEVLOOP_PATH '
               '(ops/README.md, «Piattaforma verificata»)')
        for version in ('2.38.0', '2.38.0.vendor.1', '2.47.3', '3.0.0', '10.1'):
            with self.subTest(version=version):
                done, section = self.git_section(git=f'echo "git version {version}"')
                self.assertEqual(section, f'{step}  ok: git di {ME} con DEVLOOP_PATH: '
                                          f'{version}\n\n')
        for version in ('2.37.9', '2.9.5', '1.99.0', '2.037.1'):
            with self.subTest(version=version):
                done, section = self.git_section(git=f'echo "git version {version}"')
                self.assertEqual(section, f'{step}  ERRORE: git di {ME} con DEVLOOP_PATH è '
                                          f'{version}: devloop tick e run vogliono 2.38 o '
                                          f'successivo; {fix}\n\n')
                self.assertEqual(done.returncode, 1)
        # A git that fails, or none in DEVLOOP_PATH, and one that does not say its version.
        for git, status in (('exit 3', 3), ('', 127)):
            with self.subTest(git=git):
                done, section = self.git_section(git=git)
                self.assertEqual(section, f'{step}  ERRORE: git --version come {ME} con '
                                          f'DEVLOOP_PATH non riuscito (uscita {status}): '
                                          f'{fix}\n\n')
        done, section = self.git_section(git='echo "something else 2.40"')
        self.assertEqual(section, f'{step}  ERRORE: git --version come {ME} con DEVLOOP_PATH '
                                  f'non dice la versione: {fix}\n\n')
        # The git is the one of DEVLOOP_PATH, not of the PATH of check-host.sh.
        done, section = self.git_section(git='echo "git version 2.30.0"')
        self.assertIn('è 2.30.0', section)
        self.assertNotIn('git --version', self.mutating_calls())
        # As devloop's user when check-host.sh runs as another (root, on the host).
        log = self.executing_sudo()
        done, section = self.git_section(user=FAKE_DEVLOOP, git='echo "git version 2.40.1"')
        self.assertIn(f'  ok: git di {FAKE_DEVLOOP} con DEVLOOP_PATH: 2.40.1\n', section)
        self.assertIn(f'sudo -u {FAKE_DEVLOOP} -H -- /usr/bin/env', log.read_text().splitlines())
        # With --dry-run, the command is only printed.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_DEVLOOP))
        done, section = self.git_section('--dry-run', user=FAKE_DEVLOOP,
                                         git='echo "git version 2.30.0"; exit 9')
        self.assertEqual(section, f'==> git di {FAKE_DEVLOOP} con DEVLOOP_PATH: 2.38 o '
                                  f'successivo (#735)\n  [dry-run] sudo -u {FAKE_DEVLOOP} -H -- '
                                  '/usr/bin/env '
                                  f'PATH={self.tmp}/service-bin:/usr/bin:/bin git --version\n\n')
        # Without --verbose, the output names the parameters (#583).
        done, section = self.git_section(git='echo "git version 2.37.0"', redacted=True)
        self.assertIn('ERRORE: git di', section)
        self.assertNotIn(str(self.tmp), done.stdout + done.stderr)

    def coordinator_copy(self, params):
        """The root copy of check-host.sh that setup-coordinator.sh installs (#530), here owned
        by the user of the tests, with the parameters as its params.env."""
        lib = (OPS / 'lib.sh').read_text()
        files = re.search(r"^OPS_COORDINATOR_FILES='(.*)'$", lib, re.M).group(1).split()
        copy = self.tmp / 'lib/devloop-coordinator'
        for name in files:
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(OPS / name, copy / name)
            (copy / name).chmod(0o644)
        shutil.copyfile(params, copy / 'params.env')
        (copy / 'params.env').chmod(0o644)
        for directory in (copy, copy / 'host'):
            directory.chmod(0o755)
        return copy

    def test_the_read_only_check_starts_no_cli_and_writes_nothing(self):
        # #530: the coordinator's check, as root through its sudoers, from the root copy: no
        # CLI started, no devloop apps, nothing written, only status lines.
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        sudo_log = self.executing_sudo()
        self.shim('visudo', 'exit 0')  # visudo -c only reads
        started = self.fake_clis(f'echo "{MODEL_TEXT}"')
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        copy = self.coordinator_copy(params)
        sudoers = self.tmp / 'sudoers.d/devloop-coordinator'
        sudoers.parent.mkdir()
        sudoers.write_text(render('host/sudoers-coordinator', {
            'DEVLOOP_USER': ME, 'COORDINATOR_USER': FAKE_COORDINATOR,
            'DEVLOOP_PATH': f'{self.devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin',
            'LAUNCHER_CMD': f'/usr/bin/python3 {self.devloop}/devloop/scripts/devloop-pinned',
            'STATE_PATH': str(self.state), 'SERVICE_NAME': 'devloop',
            'COORDINATOR_OPS_DIR': str(copy)}))
        sudoers.chmod(0o440)
        # From the coordinator's own directory, with a module python would import from there.
        cwd = self.tmp / 'cwd'
        cwd.mkdir()
        (cwd / 'tomllib.py').write_text(f'open({str(self.tmp / "imported")!r}, "w")\n')
        before = self.tree()
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH='aarch64', LC_ALL='C.UTF-8')
        done = subprocess.run([BASH, str(copy / 'host/check-host.sh'), '--read-only'],
                              capture_output=True, text=True, env=env, cwd=cwd,
                              stdin=subprocess.DEVNULL, timeout=120)
        out = done.stdout
        self.assertNotIn('No such file', done.stderr)
        self.assertFalse(started.exists(), started.read_text() if started.exists() else '')
        self.assertNotIn(MODEL_TEXT, out + done.stderr)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.mutating_calls(), [])
        # The checks as the other users ran, through sudo, and none was a CLI or devloop: only
        # the probes of bash, never /usr/bin/test, which may ignore the ACLs (#554).
        calls = sudo_log.read_text().splitlines()
        self.assertTrue(any(f'-u {FAKE_AGENT} ' in call for call in calls), calls)
        self.assertEqual({call.rsplit(' -- ', 1)[1] for call in calls}, {'/usr/bin/bash'})
        self.assertIn('Sola lettura (--read-only): nessuna CLI avviata, niente devloop apps.', out)
        self.assertIn('  prove delle CLI saltate (--read-only): nessuna CLI avviata\n', out)
        # Without --verbose, as the coordinator runs it, the output names the parameters, not
        # the paths of the host (#583): it can be quoted as evidence.
        self.assertIn('  ok: $AGENT_HOME/.local/bin/agy presente\n', out)
        self.assertIn('  ok: $SUPERVISOR_HOME/.local/bin/claude presente\n', out)
        self.assertIn('==> GitHub App (devloop apps)\n  saltato (--read-only)\n', out)
        # Its parameters and templates are the copy's.
        self.assertIn('  ok: $COORDINATOR_SUDOERS_FILE coincide con ops/host/sudoers-coordinator\n',
                      out)
        self.assertIn("  ok: l'utente <COORDINATOR_USER> esiste\n", out)
        for path in (self.agent, self.supervisor, self.state, sudoers,
                     self.tmp / 'lib/devloop-supervisor', self.tmp / 'lib/devloop-role-watchdog'):
            self.assertNotIn(str(path), out + done.stderr)
        self.assertNotIn(FAKE_COORDINATOR, out + done.stderr)
        # The root copies and the watchdog's user of #602 too, as the coordinator checks them.
        self.assertNotIn(FAKE_WATCHDOG, out + done.stderr)
        self.assertIn('==> Risveglio del supervisore: copia di root in $SUPERVISOR_OPS_DIR', out)
        self.assertIn('$WATCHDOG_OPS_DIR/host', out)
        self.assertIn('<WATCHDOG_USER>', out)
        self.assertNotIn('è diverso da', out)
        # Only status lines: steps, results and the count.
        for line in out.splitlines():
            self.assertRegex(line, r'^(|==> .*|  \S.*|Sola lettura .*|\d+ errori, \d+ avvisi)$')
        # The same host, without --read-only, starts the CLIs.
        done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
        self.assertTrue(started.exists())

    def test_the_output_names_the_parameters_unless_verbose(self):
        # #583: by default the output of check-host.sh can be quoted as evidence in a public
        # text: the names of the parameters in place of the paths, the longest first (the
        # state_dir lies in devloop's home), the role of the app in place of a key file, the
        # users that are not the documented defaults as <NAME>. --verbose shows the host.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        out = done.stdout + done.stderr
        for path in (self.home, self.tmp / 'locks', self.tmp / 'coordination',
                     self.tmp / 'systemd', self.tmp / 'sudoers.d', self.tmp / 'tmpfiles.d',
                     self.tmp / 'lib/devloop-supervisor', self.tmp / 'lib/devloop-role-watchdog'):
            self.assertNotIn(str(path), out)
        self.assertNotIn('.private-key.pem', out)
        for user in (FAKE_AGENT, FAKE_SUPERVISOR, FAKE_WATCHDOG):
            self.assertNotIn(user, out)
        self.assertIn('copia di root in $SUPERVISOR_OPS_DIR', out)
        self.assertIn('$STATE_DIR/run.log', out)
        self.assertNotIn('$DEVLOOP_HOME/devloop/.devloop', out)
        self.assertIn("  ok: $DEVLOOP_KEY_DIR/<chiave dell'app dispatcher>: 600, ", out)
        self.assertIn("  ok: chiave di brushtyler-devloop-dispatcher presente", out)
        self.assertIn('$AGENT_HOME/.local/bin/claude', out)
        self.assertIn('$SUPERVISOR_HOME/.local/bin/claude', out)
        self.assertIn("l'utente <AGENT_USER> esiste", out)
        self.assertIn('==> Esito\n', done.stdout)
        verbose = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertEqual(verbose.returncode, done.returncode)
        self.assertIn(str(self.state / 'run.log'), verbose.stdout)
        self.assertIn(f'{self.devloop}/.ghapps/{PREFIX}dispatcher.2026-11-18.private-key.pem: '
                      '600, ', verbose.stdout)
        self.assertIn(f"l'utente {FAKE_AGENT} esiste", verbose.stdout)
        self.assertNotIn('$STATE_DIR', verbose.stdout)
        # The same lines, in the same order: only the values change.
        self.assertEqual(len(done.stdout.splitlines()), len(verbose.stdout.splitlines()))

    def test_the_clone_of_the_coordinator_is_a_parameter_unless_verbose(self):
        # #643, R1-3: COORDINATOR_CLONE, where the coordinator's session starts, may lie out of
        # its home: its path is an installation's detail too.
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        clone = self.tmp / 'example-private-clones/coordinator-widget'
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, COORDINATOR_CLONE=str(clone))
        self.assertEqual(json.loads(self.redactions(params))['paths']['COORDINATOR_CLONE'],
                         str(clone))
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        self.assertNotIn(str(clone), done.stdout + done.stderr)
        self.assertIn('  ERRORE: $COORDINATOR_CLONE non è un clone: la sessione del coordinatore '
                      'parte da lì (setup-coordinator.sh)\n', done.stdout)
        verbose = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'  ERRORE: {clone} non è un clone: la sessione del coordinatore parte da lì '
                      '(setup-coordinator.sh)\n', verbose.stdout)
        self.assertNotIn('$COORDINATOR_CLONE', verbose.stdout)
        (clone / '.git').mkdir(parents=True)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        self.assertIn('  ok: $COORDINATOR_CLONE è un clone\n', done.stdout)
        self.assertNotIn(str(clone), done.stdout + done.stderr)

    def test_the_service_name_is_a_parameter_unless_verbose(self):
        # #583, R1-3: a service name that is not the default is an installation's detail too,
        # alone and in the name of its unit.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        unit = self.tmp / 'systemd/private-loop-example.service'
        (self.tmp / 'systemd/devloop.service').rename(unit)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, SERVICE_NAME='private-loop-example')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        out = done.stdout + done.stderr
        self.assertNotIn('private-loop-example', out)
        self.assertIn('==> Servizio $SERVICE_NAME\n', done.stdout)
        self.assertIn('$SYSTEMD_DIR/$SERVICE_NAME.service', out)
        self.assertIn('$SERVICE_NAME è attivo', out)
        verbose = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn('==> Servizio private-loop-example\n', verbose.stdout)
        self.assertIn(str(unit), verbose.stdout)

    def test_an_error_of_the_parameters_shows_no_value_unless_verbose(self):
        # #583, R1-4: the parameters fail before the map exists: a generic message, the detail
        # with --verbose.
        missing = self.tmp / 'example-private-installation/missing-params.env'
        invalid = self.params(AGENT_PATH=f"'{self.home}/agent bin'")
        for params, detail in ((missing, str(missing)), (invalid, str(self.home))):
            with self.subTest(params=params.name):
                done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                       str(params), redacted=True)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn(detail, done.stdout + done.stderr)
                self.assertIn('i parametri non si caricano o non sono validi: il dettaglio, con '
                              "i valori dell'host, con --verbose", done.stderr)
                verbose = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                          str(params))
                self.assertEqual(verbose.returncode, 1)
                self.assertIn(detail, verbose.stderr)
        # What bash writes while it loads valid parameters reaches the output, redacted, with
        # $PARAMS_FILE in place of their file.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        with params.open('a') as fh:
            fh.write('not-a-command-of-the-tests\n')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        self.assertIn('$PARAMS_FILE: line ', done.stderr)
        self.assertIn('not-a-command-of-the-tests', done.stderr)
        self.assertNotIn(str(params), done.stdout + done.stderr)
        self.assertIn('==> Esito\n', done.stdout)

    def test_the_filter_of_ops_and_the_redactor_of_devloop_agree(self):
        # #583: check-host.sh runs from the root copy of the coordinator, which has only the
        # files of ops/: its filter repeats the rule of devloop/redact.py, on the same map.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER='dl-widget', SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, STATE_DIR=str(self.home / 'devloop/state'),
                             SERVICE_NAME='loop-widget', SYSTEMD_DIR=str(self.tmp / 'systemd'))
        data = self.redactions(params)
        self.assertEqual(json.loads(data)['paths']['STATE_DIR'], str(self.home / 'devloop/state'))
        self.assertEqual(json.loads(data)['names'], {'SERVICE_NAME': 'loop-widget'})
        text = (f'File "{self.home}/devloop/state/worktrees/issue-570/x.py", line 3\n'
                f'{self.home}/devloop/.ghapps/{PREFIX}implementer.2026-01-02.private-key.pem\n'
                f'sudo -u {FAKE_AGENT} ls {self.home}/agent {self.home}/agent-x devloop\n'
                f'{self.home}/supervisor/.ghapps/x and dl-widget, not dl-widget-2\n'
                f'{self.tmp}/systemd/loop-widget.service: loop-widget, not loop-widget-2\n'
                f'{self.tmp}/lib/devloop-role-watchdog/role-watchdog.sh as {FAKE_WATCHDOG}, '
                'role-watchdog\n')
        lib = shlex.quote(str(OPS / 'lib.sh'))
        done = subprocess.run([BASH, '-c', f'. {lib}; ops_redact_filter "$1"', '_', data],
                              input=text, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        expected = redact.Redactor.from_map(json.loads(data)).redact(text)
        self.assertEqual(done.stdout, expected)
        self.assertEqual(expected.splitlines(), [
            'File "$STATE_DIR/worktrees/issue-570/x.py", line 3',
            "$DEVLOOP_KEY_DIR/<chiave dell'app implementer>",
            f'sudo -u <AGENT_USER> ls $AGENT_HOME {self.home}/agent-x devloop',
            '$SUPERVISOR_KEY_DIR/x and <DEVLOOP_USER>, not dl-widget-2',
            '$SYSTEMD_DIR/$SERVICE_NAME.service: $SERVICE_NAME, not loop-widget-2',
            '$WATCHDOG_OPS_DIR/role-watchdog.sh as <WATCHDOG_USER>, role-watchdog'])

    def test_the_coordinator_is_checked_when_it_is_installed(self):
        # #530: absent, a line; present, its sudoers and the root copy, equal to this checkout.
        # #571: present for the project when its overlay declares it.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(NO_COORDINATOR.format(overlay=self.state / 'config.local.toml'),
                      done.stdout)
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        copy = self.coordinator_copy(params)
        (copy / 'host/check-host.sh').write_text('# an older copy\n')
        (copy / 'lib.sh').chmod(0o664)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertIn(f"  ok: l'utente {FAKE_COORDINATOR} esiste\n", out)
        self.assertIn(f'  ERRORE: {self.tmp}/sudoers.d/devloop-coordinator non esiste '
                      '(setup-coordinator.sh)', out)
        # The copy is not root's here: an error for it and for each directory above it.
        self.assertIn(f'  ERRORE: {copy}/host è 755 {ME}: deve essere di root e non scrivibile '
                      'dal gruppo né dagli altri\n', out)
        self.assertIn(f'  ERRORE: {copy}/lib.sh è 664 {ME}, deve essere 644 root\n', out)
        self.assertIn(f'  ok: {copy}/params.env coincide con {params}\n', out)
        self.assertIn(f'  ok: {copy}/host/sudoers-agent coincide con {OPS}/host/sudoers-agent\n',
                      out)
        self.assertIn(f'  ATTENZIONE: {copy}/host/check-host.sh è diverso da '
                      f'{OPS}/host/check-host.sh: rieseguire setup-coordinator.sh\n', out)
        (copy / 'host/sudoers-agent').unlink()
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'  ERRORE: {copy}/host/sudoers-agent non esiste (setup-coordinator.sh)\n',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_coordinator_is_optional_per_project_not_per_host(self):
        # #571: on a host whose coordinator serves another project, a project whose overlay
        # declares neither [apps.coordinator] nor [roles.coordinator] has no coordinator: a line,
        # no error, and the coordinator is not asked to be in the group of its mailbox.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        overlay = self.state / 'config.local.toml'

        def coordinator():
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Casella'):out.index('==> Utente degli agent')]
        out = coordinator()
        self.assertIn(NO_COORDINATOR.format(overlay=overlay), out)
        self.assertNotIn('ERRORE', out[out.index('==> Coordinatore'):])
        self.assertNotIn(FAKE_COORDINATOR + ' ', out[:out.index('==> Coordinatore')])
        # Declared by its app alone, it is turned off (#751): a line says that its app stays
        # configured, and none of its checks runs, nor the group of the mailbox.
        self.declare_coordinator('apps')
        out = coordinator()
        self.assertIn(f'  ok: il coordinatore è spento: {overlay} non ha [roles.coordinator], e '
                      'la sua app ([apps.coordinator]) resta configurata; i controlli del ruolo '
                      '(utente, chiave, overlay, sudoers, clone, copia, app su GitHub, sessione) '
                      'si saltano finché non torna acceso (#751', out)
        self.assertNotIn('ERRORE', out[out.index('==> Coordinatore'):out.index('==> Watchdog')])
        self.assertNotIn(FAKE_COORDINATOR + ' ', out[:out.index('==> Coordinatore')])
        # Turned on by its role, with or without its app: its checks, and the group of the
        # mailbox.
        for table in ('roles', 'both'):
            with self.subTest(table=table):
                overlay.write_text(f'repo_lock_dir = "{self.locks}"\n[agent_user]\nname = "root"\n')
                self.declare_coordinator(table)
                out = coordinator()
                self.assertIn(f"  ok: l'utente {FAKE_COORDINATOR} esiste\n", out)
                self.assertIn(f'  ERRORE: {self.tmp}/sudoers.d/devloop-coordinator non esiste '
                              '(setup-coordinator.sh)', out)
                self.assertIn(f'  ERRORE: {FAKE_COORDINATOR} non è nel gruppo {GROUP} '
                              '(setup-supervisor.sh, setup-coordinator.sh)\n', out)
        # Declared, without its user on the host: an error, which names the setup.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        out = coordinator()
        self.assertIn(f'  ERRORE: {overlay} dichiara il coordinatore, ma l\'utente '
                      f'{FAKE_COORDINATOR} non esiste (setup-coordinator.sh)\n', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_wake_up_and_the_watchdog_of_the_roles_are_checked(self):
        # #602: the supervisor's copy of role-wait.sh (a warning when missing); the watchdog of
        # the roles only when the project has the coordinator: its units, its instance enabled,
        # its user and its ACLs on the mailbox of the project.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        out = done.stdout
        copy = self.tmp / 'lib/devloop-supervisor'
        self.assertIn(f'  ATTENZIONE: {copy} non esiste: il supervisore non ha role-wait.sh né '
                      'il battito (setup-supervisor.sh)\n', out)
        self.assertIn('  ok: il progetto non ha ruoli da sorvegliare (né [roles.supervisor] come '
                      'tabella né il coordinatore): nessun watchdog dei ruoli\n', out)
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        self.service('active')

        def watchdog():
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Watchdog dei ruoli'):out.index('==> Utente degli agent')]
        out = watchdog()
        systemd = self.tmp / 'systemd'
        # With the unit of root of the notice to the operator (#744).
        units = ('devloop-role-watchdog@.service', 'devloop-role-watchdog@.timer',
                 'devloop-role-watchdog-failed@.service', 'devloop-role-watchdog-notify@.service')
        dropins = [systemd / f'{unit}@_default.service.d/project.conf'
                   for unit in ('devloop-role-watchdog', 'devloop-role-watchdog-failed')]
        for unit in units:
            self.assertIn(f'  ERRORE: {systemd}/{unit} non esiste (setup-supervisor.sh, '
                          'setup-coordinator.sh)\n', out)
        for dropin in dropins:
            self.assertIn(f'  ERRORE: {dropin} non esiste', out)
        self.assertIn(f"  ERRORE: l'utente {FAKE_WATCHDOG} non esiste", out)
        self.assertIn('  ok: devloop-role-watchdog@_default.timer è abilitato\n', out)
        # Installed as the setup scripts install them, with the ACLs of the watchdog.
        for unit in units:
            (systemd / unit).write_text(render(f'host/{unit}', {
                'DEVLOOP_COMMAND': str(self.tmp / 'bin-root/devloop')}))
        watchdog_copy = self.tmp / 'lib/devloop-role-watchdog'
        for dropin in dropins:
            dropin.parent.mkdir()
            dropin.write_text(render('host/role-watchdog-project.conf', {
                'REPO': 'brushtyler/devloop', 'WATCHDOG_USER': FAKE_WATCHDOG,
                'COORDINATION_DIR': str(self.box), 'WATCHDOG_OPS_DIR': str(watchdog_copy)}))
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR,
                                              FAKE_WATCHDOG))
        acls = {self.box: '--x', self.box / 'heartbeat': '--x', self.box / 'rest': '--x',
                self.box / 'to-coordinator': 'rwx', self.box / 'to-supervisor': 'rwx',
                self.box / 'to-operator': '-wx'}
        self.shim('getfacl', 'for a in "$@"; do last=$a; done\necho "user::rwx"\n'
                  + ''.join(f'[ "$last" = "{path}" ] && echo "user:{FAKE_WATCHDOG}:{perms}"\n'
                            for path, perms in acls.items() if path != self.box / 'to-supervisor')
                  + 'echo "other::---"')
        self.assertTrue((self.box / 'to-operator').is_dir())
        out = watchdog()
        for unit in units:
            self.assertIn(f'  ok: {systemd}/{unit} coincide con ops/host/{unit}\n', out)
        for dropin in dropins:
            self.assertIn(f'  ok: {dropin} coincide con ops/host/role-watchdog-project.conf\n',
                          out)
        self.assertIn(f"  ok: l'utente {FAKE_WATCHDOG} esiste\n", out)
        for path, perms in acls.items():
            if path == self.box / 'to-supervisor':
                self.assertIn(f"  ERRORE: su {path} serve l'ACL u:{FAKE_WATCHDOG}:rwx, non "
                              "'nessuna'", out)
            else:
                self.assertIn(f'  ok: ACL user:{FAKE_WATCHDOG}:{perms} su {path}\n', out)
        self.assertIn(f'  ERRORE: {watchdog_copy}/host/role-watchdog.sh non esiste', out)
        # A timer not enabled is an error.
        self.shim('systemctl', 'case "$1" in is-active) echo active ;; is-enabled) echo disabled'
                               ' ;; show) echo mixed ;; esac')
        self.assertIn('  ERRORE: devloop-role-watchdog@_default.timer non è abilitato (disabled)',
                      watchdog())
        # #751: the roles turned on in the stream of the events, which the watchdog and the
        # sentinel read instead of the overlay: missing, or not those of the overlay, an error.
        flags = self.state / 'events/roles'
        self.assertIn(f'  ERRORE: {flags} non esiste o non si legge: il watchdog e la sentinella '
                      'dei ruoli non sanno quali ruoli sono accesi, e si fermano (#751;',
                      watchdog())
        flags.parent.mkdir(exist_ok=True)
        flags.write_text('supervisor=off coordinator=on\n')
        self.assertIn(f"  ok: i ruoli accesi in {flags} sono quelli dell'overlay: "
                      'supervisor=off coordinator=on\n', watchdog())
        flags.write_text('supervisor=off coordinator=off\n')
        self.assertIn(f"  ERRORE: i ruoli accesi in {flags} ('supervisor=off coordinator=off') "
                      "non sono quelli dell'overlay (supervisor=off coordinator=on): l'overlay è "
                      'cambiato senza un setup o un riavvio di devloop; rieseguire '
                      'setup-supervisor.sh (#751)\n', watchdog())
        self.assertEqual(self.mutating_calls(), [])

    def test_the_cleanup_of_the_mailboxes_and_the_copies_of_mailbox_sh_are_checked(self):
        # #707: the units of the cleanup of done/, the drop-in of the instance with the copy it
        # runs from (the supervisor's without the coordinator, the coordinator's with it), its
        # timer enabled and active; mailbox.sh in the root copies of the roles.
        def prune(params=None):
            params = params or self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME,
                                           AGENT_USER='root')
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Pulizia di done/'):out.index('==> Flusso degli eventi')]
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        systemd = self.tmp / 'systemd'
        dropin = systemd / 'devloop-mailbox-prune@_default.service.d/project.conf'
        supervisor_copy = self.tmp / 'lib/devloop-supervisor'
        coordinator_copy = self.tmp / 'lib/devloop-coordinator'
        out = prune()
        for unit in ('devloop-mailbox-prune@.service', 'devloop-mailbox-prune@.timer'):
            self.assertIn(f'  ok: {systemd}/{unit} coincide con ops/host/{unit}\n', out)
        self.assertIn(f'  ok: {dropin} coincide con ops/host/mailbox-prune-project.conf, dalla '
                      f'copia {supervisor_copy}\n', out)
        self.assertIn('  ok: devloop-mailbox-prune@_default.timer è abilitato\n', out)
        self.assertIn('  ok: devloop-mailbox-prune@_default.timer è attivo\n', out)
        # A copy of the supervisor without mailbox.sh: setup-supervisor.sh puts it there.
        (supervisor_copy / 'host').mkdir(parents=True)
        done, _ = self.check()
        self.assertIn(f'  ATTENZIONE: {supervisor_copy}/host/mailbox.sh non esiste '
                      '(setup-supervisor.sh)\n', done.stdout)
        # Missing, the units and the drop-in are errors; a timer not enabled or not active too.
        for path in (dropin, systemd / 'devloop-mailbox-prune@.timer'):
            path.unlink()
        self.shim('systemctl', 'case "$1" in is-active) echo inactive ;; is-enabled) echo '
                               'disabled ;; show) echo mixed ;; esac')
        out = prune()
        self.assertIn(f'  ERRORE: {systemd}/devloop-mailbox-prune@.timer non esiste '
                      '(setup-coordinator.sh, o setup-supervisor.sh senza coordinatore)\n', out)
        self.assertIn(f'  ERRORE: {dropin} non esiste', out)
        self.assertIn('  ERRORE: devloop-mailbox-prune@_default.timer non è abilitato (disabled)',
                      out)
        self.assertIn('  ERRORE: devloop-mailbox-prune@_default.timer non è attivo (inactive): '
                      'done/ delle caselle non si pulisce', out)
        # With the coordinator of the project, from its copy; the supervisor's is a warning.
        self.service('active')
        self.prune_units()
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        self.assertIn(f'  ATTENZIONE: {dropin} usa la copia del supervisore, {supervisor_copy}: '
                      'il progetto ha il coordinatore, rieseguire setup-coordinator.sh\n',
                      prune(params))
        self.prune_units(str(coordinator_copy))
        self.assertIn(f'  ok: {dropin} coincide con ops/host/mailbox-prune-project.conf, dalla '
                      f'copia {coordinator_copy}\n', prune(params))
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'  ERRORE: {coordinator_copy}/host/mailbox.sh non esiste '
                      '(setup-coordinator.sh)\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_monitors_of_the_supervisor_alone_are_checked(self):
        # #751, R1-1: with [roles.supervisor] alone, without the coordinator's app nor its user,
        # the watchdog and the sentinel of the project are checked as setup-supervisor.sh
        # installs them: missing, an error.
        overlay = self.state / 'config.local.toml'
        overlay.write_text('[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n')
        done, errors = self.check()
        out = done.stdout
        self.assertNotIn('nessun watchdog dei ruoli', out)
        self.assertNotIn('nessuna sentinella dei ruoli', out)
        systemd = self.tmp / 'systemd'
        self.assertIn(f'  ERRORE: {systemd}/devloop-role-watchdog@.service non esiste '
                      '(setup-supervisor.sh, setup-coordinator.sh)', errors)
        self.assertIn(f'  ERRORE: {systemd}/devloop-role-sentinel@.service non esiste '
                      '(setup-supervisor.sh, setup-coordinator.sh; ops/host/migrate.md, "Il '
                      'riposo dei ruoli (#684)")', errors)
        self.assertIn(f'  ERRORE: {self.state}/events/roles non esiste o non si legge: il '
                      'watchdog e la sentinella dei ruoli non sanno quali ruoli sono accesi, e si '
                      'fermano (#751; lo scrivono setup-supervisor.sh o setup-coordinator.sh, e '
                      'devloop run al suo avvio)', errors)
        # The coordinator, neither declared nor installed, is not required.
        self.assertIn('nessun coordinatore per questo progetto', out)
        self.assertNotIn('ERRORE', out[out.index('==> Coordinatore'):out.index('==> Watchdog')])
        self.assertEqual(self.mutating_calls(), [])

    def test_the_sentinel_of_the_roles_at_rest_and_its_directory_are_checked(self):
        # #684: with the coordinator, the units of the sentinel, its drop-in, its service enabled
        # and active, its user and its ACLs on the mailbox, devloop's reading of the rest; and
        # the directory of the rest, 3770.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn('  ok: il progetto non ha ruoli da sorvegliare (né [roles.supervisor] come '
                      'tabella né il coordinatore): nessuna sentinella dei ruoli\n', done.stdout)
        self.assertIn(f'  ok: {self.box}/rest: 3770, gruppo {GROUP}\n', done.stdout)
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, SENTINEL_USER=FAKE_SENTINEL)
        self.service('active')

        def sentinel():
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Sentinella dei ruoli'):out.index('==> Flusso degli eventi')]
        out = sentinel()
        systemd = self.tmp / 'systemd'
        units = ('devloop-role-sentinel@.service', 'devloop-role-sentinel-failed@.service')
        dropin = systemd / 'devloop-role-sentinel@_default.service.d/project.conf'
        for unit in units:
            self.assertIn(f'  ERRORE: {systemd}/{unit} non esiste (setup-supervisor.sh, '
                          'setup-coordinator.sh; ops/host/migrate.md, "Il riposo dei ruoli '
                          '(#684)")\n', out)
        self.assertIn(f'  ERRORE: {dropin} non esiste', out)
        self.assertIn(f"  ERRORE: l'utente {FAKE_SENTINEL} non esiste", out)
        self.assertIn('  ok: devloop-role-sentinel@_default.service è abilitato\n', out)
        self.assertIn('  ok: devloop-role-sentinel@_default.service è attivo\n', out)
        # Installed as the setup scripts install them, with the ACLs of the sentinel and of
        # devloop.
        for unit in units:
            (systemd / unit).write_text(render(f'host/{unit}', {
                'DEVLOOP_COMMAND': str(self.tmp / 'bin-root' / 'devloop')}))
        dropin.parent.mkdir()
        dropin.write_text(render('host/role-sentinel-project.conf', {
            'REPO': 'brushtyler/devloop', 'SENTINEL_USER': FAKE_SENTINEL,
            'COORDINATION_DIR': str(self.box),
            'WATCHDOG_OPS_DIR': str(self.tmp / 'lib/devloop-role-watchdog')}))
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR,
                                              FAKE_SENTINEL))
        acls = {(FAKE_SENTINEL, self.box): '--x', (FAKE_SENTINEL, self.box / 'rest'): '-wx',
                (FAKE_SENTINEL, self.box / 'to-coordinator'): 'r-x',
                (FAKE_SENTINEL, self.box / 'to-supervisor'): 'r-x',
                (ME, self.box): '--x', (ME, self.box / 'rest'): '--x'}
        missing = (FAKE_SENTINEL, self.box / 'to-supervisor')
        self.shim('getfacl', 'for a in "$@"; do last=$a; done\necho "user::rwx"\n'
                  + ''.join(f'[ "$last" = "{path}" ] && echo "user:{user}:{perms}"\n'
                            for (user, path), perms in acls.items() if (user, path) != missing)
                  + 'echo "other::---"')
        out = sentinel()
        for unit in units:
            self.assertIn(f'  ok: {systemd}/{unit} coincide con ops/host/{unit}\n', out)
        self.assertIn(f'  ok: {dropin} coincide con ops/host/role-sentinel-project.conf\n', out)
        self.assertIn(f"  ok: l'utente {FAKE_SENTINEL} esiste\n", out)
        for (user, path), perms in acls.items():
            if (user, path) == missing:
                self.assertIn(f"  ERRORE: su {path} serve l'ACL u:{user}:{perms}, non 'nessuna'",
                              out)
            else:
                self.assertIn(f'  ok: ACL user:{user}:{perms} su {path}\n', out)
        # A sentinel not enabled, or not running, is an error.
        self.shim('systemctl', 'case "$1" in is-active) echo failed ;; is-enabled) echo disabled'
                               ' ;; show) echo mixed ;; esac')
        out = sentinel()
        self.assertIn('  ERRORE: devloop-role-sentinel@_default.service non è abilitato (disabled)',
                      out)
        self.assertIn('  ERRORE: devloop-role-sentinel@_default.service non è attivo (failed): i '
                      'ruoli a riposo non si svegliano', out)
        # The directory of the rest without its sticky bit.
        (self.box / 'rest').chmod(0o2770)
        done, _ = self.check()
        self.assertIn(f'  ERRORE: {self.box}/rest è 2770 {GROUP}, deve essere 3770 del gruppo '
                      f'{GROUP}\n', done.stdout)
        # Nor the box (#685): a role would rename rest/, and the pause with it.
        (self.box / 'rest').chmod(0o3770)
        self.box.chmod(0o2770)
        done, _ = self.check()
        self.assertIn(f'  ERRORE: {self.box} è 2770 {GROUP}, deve essere 3770 del gruppo '
                      f'{GROUP}\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_key_dir_of_the_coordinator_is_checked(self):
        # #549: the key_dir of the coordinator's app, 700 and its own, with only its key, 600.
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        keys = self.home / 'coordinator/.ghapps'
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'  ERRORE: {keys} non esiste\n', done.stdout)
        keys.mkdir(parents=True, mode=0o700)
        for role in ('coordinator', 'supervisor'):
            key = keys / f'{PREFIX}{role}.2026-11-22.private-key.pem'
            key.write_text('k')
            key.chmod(0o600)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        # Here the files are the user's of the tests, not the coordinator's.
        self.assertIn(f'  ERRORE: {keys} è 700 {ME}, deve essere 700 {FAKE_COORDINATOR}\n', out)
        self.assertIn(f'  ERRORE: {keys}/{PREFIX}coordinator.2026-11-22.private-key.pem è 600 '
                      f'{ME}, deve essere 600 {FAKE_COORDINATOR}\n', out)
        self.assertIn(f'  ok: chiave di {PREFIX}coordinator presente\n', out)
        # Any other key is an error: the coordinator holds only its own.
        self.assertIn(f'  ERRORE: {keys}/{PREFIX}supervisor.2026-11-22.private-key.pem: chiave '
                      f'non attesa in {keys} (attese: coordinator)\n', out)
        next(keys.glob(f'{PREFIX}coordinator.*')).unlink()
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'  ERRORE: manca la chiave di {PREFIX}coordinator in {keys}\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def left_keys(self, params):
        """The lines of check-host.sh on the keys left in a default key_dir (#582)."""
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        return [line for line in done.stdout.splitlines() if 'key_dir di default' in line]

    def test_a_key_left_in_the_default_key_dir_is_an_error(self):
        # #582: after the move of a key_dir (ops/host/migrate.md, "Spostare una key_dir"), a
        # key of an app of the project still in the default key_dir of its role is an error. The
        # lines name the parameter, never the new key_dir.
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        coordinator = self.home / 'coordinator'
        (coordinator / '.ghapps').mkdir(parents=True, mode=0o700)
        self.key(coordinator, 'coordinator')
        users = dict(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR, AGENT_USER=FAKE_AGENT)
        # The parameters on the default key_dirs: nothing to say.
        self.assertEqual(self.left_keys(self.params(**users)), [])
        roles = ((self.devloop, 'DEVLOOP_KEY_DIR'), (self.supervisor, 'SUPERVISOR_KEY_DIR'),
                 (coordinator, 'COORDINATOR_KEY_DIR'))
        moved = {}
        for home, param in roles:
            moved[param] = home / '.k0123456789abcdef'
            (home / '.ghapps').rename(moved[param])
            (home / '.ghapps').mkdir(mode=0o700)
        params = self.params(**users, **{p: str(d) for p, d in moved.items()})
        lines = self.left_keys(params)
        self.assertEqual(lines, [f"  ok: {home}/.ghapps, key_dir di default, non ha chiavi del "
                                 f"progetto: {param} indica un'altra key_dir"
                                 for home, param in roles])
        # A key copied back, or left behind: an error, with how many; a key of an app of
        # another project is not counted.
        for home, param in roles:
            for key in moved[param].iterdir():
                shutil.copy2(key, home / '.ghapps' / key.name)
            (home / '.ghapps' / 'x-other-dispatcher.2026-11-18.private-key.pem').write_text('k')
        lines = self.left_keys(params)
        self.assertEqual(lines, [
            f'  ERRORE: {home}/.ghapps, key_dir di default, ha ancora '
            f'{len(list(moved[param].iterdir()))} chiavi di app del progetto, ma {param} indica '
            f'un\'altra key_dir: spostarle, non copiarle (ops/host/migrate.md, "Spostare una '
            f'key_dir")' for home, param in roles])
        for line in lines:
            self.assertNotIn('.k0123456789abcdef', line)
        # The old key_dirs removed, as the section does: nothing to say.
        for home, _ in roles:
            shutil.rmtree(home / '.ghapps')
        self.assertEqual(self.left_keys(params), [])
        self.assertEqual(self.mutating_calls(), [])

    def test_a_key_left_of_an_app_not_in_apps_is_an_error(self):
        # #582: APPS lists only the apps to create (with a shared set, only those missing,
        # ops/README.md): the apps of the project are also those of the keys of the roles and of
        # the tables [apps.<role>] of the overlay.
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text() + '\n[apps.extra]\napp_id = 9\nslug = "x-extra"\n')
        moved = self.devloop / '.k0123456789abcdef'
        (self.devloop / '.ghapps').rename(moved)
        (self.devloop / '.ghapps').mkdir(mode=0o700)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root',
                             APPS='merger', DEVLOOP_KEY_DIR=str(moved))
        ok = (f"  ok: {self.devloop}/.ghapps, key_dir di default, non ha chiavi del progetto: "
              "DEVLOOP_KEY_DIR indica un'altra key_dir")
        error = (f'  ERRORE: {self.devloop}/.ghapps, key_dir di default, ha ancora 1 chiavi di '
                 "app del progetto, ma DEVLOOP_KEY_DIR indica un'altra key_dir: spostarle, non "
                 'copiarle (ops/host/migrate.md, "Spostare una key_dir")')
        self.assertIn(ok, self.left_keys(params))
        for role in ('dispatcher', 'extra'):
            with self.subTest(role=role):
                self.key(self.devloop, role)
                self.assertIn(error, self.left_keys(params))
                (self.devloop / '.ghapps' / f'{PREFIX}{role}.2026-11-18.private-key.pem').unlink()
                self.assertIn(ok, self.left_keys(params))

    def test_with_project_the_default_key_dirs_of_the_shared_roles(self):
        # #582: with PROJECT the default key_dir of the supervisor is ~/.ghapps-<project>, and
        # also ~/.ghapps, unless an installation without PROJECT on the host (a unit
        # devloop*.service other than this project's) may hold its keys there.
        unit = self.tmp / 'systemd/devloop.service'
        unit.write_text('[Service]\nUser=opsdry-other\n')
        project = self.supervisor / '.ghapps-opstest'
        project.mkdir(mode=0o700)
        self.key(self.supervisor, 'supervisor').rename(
            project / f'{PREFIX}supervisor.2026-11-18.private-key.pem')
        new = self.supervisor / '.k0123456789abcdef'
        new.mkdir(mode=0o700)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root',
                             PROJECT='opstest', SUPERVISOR_KEY_DIR=str(new))
        error = ('  ERRORE: {dir}, key_dir di default, ha ancora {n} chiavi di app del progetto, '
                 "ma SUPERVISOR_KEY_DIR indica un'altra key_dir: spostarle, non copiarle "
                 '(ops/host/migrate.md, "Spostare una key_dir")')
        self.assertEqual(self.left_keys(params), [error.format(dir=project, n=1)])
        unit.unlink()
        self.assertEqual(self.left_keys(params), [
            error.format(dir=self.supervisor / '.ghapps', n=1),
            error.format(dir=project, n=1)])

    def test_the_coordinator_reaches_the_overlay_through_the_home_of_devloop_only(self):
        # #549: scripts/coordinator-token.py reads repo and [apps.coordinator] from the overlay
        # of devloop's state_dir, in the home of devloop: traversal only, no ACL on devloop's
        # private directories, and the overlay readable as the coordinator.
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        home, keys = self.devloop, self.devloop / '.ghapps'
        overlay = self.state / 'config.local.toml'
        overlay_acl = f'user:{FAKE_COORDINATOR}:r--'

        def acl(home_entries, keys_entry='', overlay_entry=''):
            lines = '\n'.join(f'echo "{e}"' for e in home_entries)
            self.shim('getfacl', f'for a in "$@"; do last=$a; done\necho "user::rw-"\n'
                                 f'if [ "$last" = "{home}" ]; then\n{lines}\nfi\n'
                                 f'if [ "$last" = "{keys}" ] && [ -n "{keys_entry}" ]; then '
                                 f'echo "{keys_entry}"; fi\n'
                                 f'if [ "$last" = "{overlay}" ] && [ -n "{overlay_entry}" ]; then '
                                 f'printf "%b\\n" "{overlay_entry}"; fi\necho "other::---"')

        def check():
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Coordinatore'):]
        acl([f'user:{FAKE_SUPERVISOR}:--x'])
        out = check()
        self.assertIn(f"  ERRORE: manca l'ACL u:{FAKE_COORDINATOR}:--x su {home} "
                      '(setup-coordinator.sh)\n', out)
        # #554: the overlay is the operator's, 600: the coordinator reads it through an ACL,
        # which the check reads with getfacl, and its reading is probed with bash's [ -r ].
        self.assertIn(f"  ERRORE: manca l'ACL u:{FAKE_COORDINATOR}:r-- su {overlay} "
                      '(setup-coordinator.sh)\n', out)
        self.assertIn(f'  [dry-run] sudo -u {FAKE_COORDINATOR} -H -- {READS}{overlay}\n', out)
        acl([f'user:{FAKE_SUPERVISOR}:--x', f'user:{FAKE_COORDINATOR}:--x'],
            overlay_entry=overlay_acl)
        out = check()
        self.assertIn(f'  ok: ACL user:{FAKE_COORDINATOR}:--x su {home}\n', out)
        self.assertIn(f'  ok: ACL {overlay_acl} su {overlay}\n', out)
        self.assertNotIn(f'u:{FAKE_COORDINATOR}', out)
        # getfacl's #effective comment does not change the entry.
        acl([f'user:{FAKE_SUPERVISOR}:--x', f'user:{FAKE_COORDINATOR}:--x'],
            overlay_entry=f'{overlay_acl}\\t#effective:r--')
        self.assertIn(f'  ok: ACL {overlay_acl} su {overlay}\n', check())
        # Never more than traversal, never on devloop's keys, never writing the overlay.
        acl([f'user:{FAKE_SUPERVISOR}:--x', f'user:{FAKE_COORDINATOR}:r-x'],
            f'user:{FAKE_COORDINATOR}:r--', f'user:{FAKE_COORDINATOR}:rw-')
        out = check()
        self.assertIn(f'  ERRORE: ACL user:{FAKE_COORDINATOR}:r-x su {home}: deve essere --x, '
                      'senza elenco né scrittura\n', out)
        self.assertIn(f"  ERRORE: {keys} ha un'ACL per {FAKE_COORDINATOR}: deve restare 700 "
                      'senza eccezioni\n', out)
        self.assertIn(f'  ERRORE: ACL user:{FAKE_COORDINATOR}:rw- su {overlay}: deve essere r--, '
                      'senza scrittura\n', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_without_the_mailbox_or_the_supervisors_acl_the_check_fails(self):
        # #543: the supervisor lost the reading of the overlay when it was replaced, and nothing
        # saw it; the mailbox between the roles lived only on the host. With both, no error.
        overlay, project = self.state / 'config.local.toml', self.state / 'project.toml'
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        out = done.stdout
        for path in (overlay, project):
            self.assertIn(f'  ok: ACL user:{ME}:r-- su {path}\n', out)
            self.assertIn(f'  [dry-run] sudo -u {ME} -H -- {READS}{path}\n', out)
            # The agent user reads neither (#415).
            self.assertIn(f'[dry-run] sudo -u root -H -- /usr/bin/bash -c ' + r"\!\ \[\ -r\ "
                          + r'\"\$1\"\ \]' + f' _ {path}\n', out)
        self.assertIn(f'  ok: il gruppo {GROUP} esiste\n', out)
        self.assertIn(f'  ok: {ME} è nel gruppo {GROUP}\n', out)
        for path in self.box_dirs():
            mode = '3770' if path in (self.box, self.box / 'rest') else '2770'
            self.assertIn(f'  ok: {path}: {mode}, gruppo {GROUP}\n', out)
        # Without the supervisor's ACL (an overlay replaced with install), an error per file.
        self.acl(f'user:{ME}:--x', reads='')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f"  ERRORE: manca l'ACL u:{ME}:r-- su {path} "
                                  '(setup-supervisor.sh)' for path in (overlay, project)])
        self.acl(f'user:{ME}:--x', reads=f'user:{ME}:rw-')
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: ACL user:{ME}:rw- su {path}: deve essere r--, '
                                  'senza scrittura' for path in (overlay, project)])
        self.acl(f'user:{ME}:--x')
        project.unlink()
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {project} non esiste o è un link'])
        project.write_text('')
        # Without the mailbox, an error per directory; a file in place of a destination too.
        shutil.rmtree(self.box)
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {path} non esiste o non è una directory '
                                  '(setup-supervisor.sh)' for path in self.box_dirs()])
        for path in self.box_dirs()[:2]:
            path.mkdir()
            path.chmod(0o2770)
        (self.box / 'to-supervisor').write_text('a message of before\n')
        self.box_dirs()[1].chmod(0o770)
        done, errors = self.check()
        self.assertIn(f'  ERRORE: {self.box_dirs()[1]} è 770 {GROUP}, deve essere 2770 del '
                      f'gruppo {GROUP}', errors)
        self.assertIn(f'  ERRORE: {self.box}/to-supervisor non esiste o non è una directory '
                      '(setup-supervisor.sh)', errors)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_group_of_the_mailbox_holds_the_two_roles_only(self):
        # #543: supervisor and coordinator in the group, devloop and the agent user out of it.
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        # The fake id puts each user in a group of its own: the agent user's is the mailbox's.
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, COORDINATION_GROUP=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertIn(f'  ok: il gruppo {FAKE_AGENT} esiste\n', out)
        for user in (FAKE_SUPERVISOR, FAKE_COORDINATOR):
            self.assertIn(f'  ERRORE: {user} non è nel gruppo {FAKE_AGENT} (setup-supervisor.sh, '
                          'setup-coordinator.sh)\n', out)
        self.assertIn(f'  ERRORE: {FAKE_AGENT} è nel gruppo {FAKE_AGENT}: deve restarne fuori\n',
                      out)
        self.assertNotIn(f'{ME} è nel gruppo {FAKE_AGENT}', out)
        self.assertNotIn('non è un ruolo di questo progetto', out)
        # #629: a member of the group that is no role of this project, for example the
        # supervisor of another project, is an error; the project's roles are not.
        # A user whose primary group is the mailbox's is no member in getent group, and is one
        # all the same (R1-1).
        self.shim('getent', f'''if [ "$1" = passwd ] && [ $# -eq 1 ]; then
    echo "{FAKE_SUPERVISOR}:x:1001:1001::/h/s:/bin/sh"
    echo "coordinator-gadget:x:1003:34567::/h/c:/bin/sh"
    echo "unrelated:x:1004:1004::/h/u:/bin/sh"
    exit 0
fi
[ "$1" = group ] && [ $# -eq 2 ] || exit 2
case "$2" in
    {FAKE_AGENT}) echo "$2:x:34567:{FAKE_SUPERVISOR},supervisor-gadget,{FAKE_COORDINATOR}" ;;
    opsdry-nogroup) exit 2 ;;
    *) echo "$2:x:1000:" ;;
esac''')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        errors = [line for line in done.stdout.splitlines()
                  if 'non è un ruolo di questo progetto' in line]
        self.assertEqual(errors, [
            f'  ERRORE: {user} è nel gruppo {FAKE_AGENT}, ma non è un ruolo di questo '
            'progetto: la casella è solo del supervisore e del coordinatore del progetto '
            f'(gpasswd -d {user} {FAKE_AGENT}, o un altro gruppo primario; ops/host/migrate.md, '
            '"Utenti dei ruoli per progetto")'
            for user in ('supervisor-gadget', 'coordinator-gadget')])
        # Without --verbose the names of the foreign users stay out of the output (R1-2): they
        # are no parameters of the project, and the filter would not replace them (#583).
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        for name in ('supervisor-gadget', 'coordinator-gadget'):
            self.assertNotIn(name, done.stdout + done.stderr)
        errors = [line for line in done.stdout.splitlines()
                  if 'non è un ruolo di questo progetto' in line]
        self.assertEqual(len(errors), 2, done.stdout)
        for line in errors:
            self.assertTrue(line.startswith('  ERRORE: un utente che non è un ruolo di questo '
                                            'progetto è nel gruppo '), line)
            self.assertIn('(il nome e il comando con --verbose; ops/host/migrate.md, "Utenti '
                          'dei ruoli per progetto")', line)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, COORDINATION_GROUP='opsdry-nogroup')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn('  ERRORE: il gruppo opsdry-nogroup non esiste (setup-supervisor.sh)\n',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_copy_holds_every_file_of_ops_check_host_reads(self):
        # #530: setup-coordinator.sh copies the files of ops/host that check-host.sh renders.
        lib = (OPS / 'lib.sh').read_text()
        files = set(re.search(r"^OPS_COORDINATOR_FILES='(.*)'$", lib, re.M).group(1).split())
        script = (OPS / 'host/check-host.sh').read_text()
        named = {f'host/{p.name}' for p in (OPS / 'host').iterdir()
                 if p.is_file() and p.suffix not in ('.sh', '.md', '.example', '.json')
                 and (p.name in script or f'UNIT_TEMPLATE={p.name}' in lib)}
        # The units of the watchdog of the roles (#602), which check-host.sh renders by their
        # names in OPS_WATCHDOG_UNITS, and the scripts it compares with the copies of the roles.
        named |= {f'host/{unit}' for unit in re.search(
            r"^OPS_WATCHDOG_UNITS='(.*)'$", lib, re.M).group(1).split()}
        # So are those of the sentinel of the roles at rest (#684), in OPS_SENTINEL_UNITS.
        named |= {f'host/{unit}' for unit in re.search(
            r"^OPS_SENTINEL_UNITS='(.*)'$", lib, re.M).group(1).split()}
        # And those of the cleanup of done/ of the mailboxes (#707), in OPS_MAILBOX_UNITS.
        named |= {f'host/{unit}' for unit in re.search(
            r"^OPS_MAILBOX_UNITS='(.*)'$", lib, re.M).group(1).split()}
        # And the templates that check_turn_file renders (#742), by a literal name or through a
        # parameter of lib.sh: the helper of the turn units and their slice.
        params = dict(re.findall(r'^([A-Z_]+)=(\S+)$', lib, re.M))
        for template in re.findall(r'^check_turn_file \S+ (\S+) \d+$', script, re.M):
            template = template.strip('"')
            if template.startswith('$'):
                template = params[template.strip('${}')]
            named.add(f'host/{template}')
        self.assertTrue({'host/turn-unit.sh', 'host/devloop-turns.slice'} <= named)
        # And the wake-up of the roles (#602; coordinator-wait.sh, #543), which the coordinator
        # runs from the copy, with its parameters, the watchdog's script, the sentinel's and the
        # script of the mailboxes (#707), which the timer of the cleanup runs from the copy.
        self.assertEqual(named | {'lib.sh', 'host/check-host.sh', 'host/coordinator-wait.sh',
                                  'host/role-wait.sh', 'host/role-watchdog.sh',
                                  'host/role-sentinel.sh', 'host/mailbox.sh'}, files)
        self.assertIn('host/devloop@.service', named)
        self.assertIn('host/role-watchdog-project.conf', named)
        self.assertIn('host/role-sentinel-project.conf', named)
        self.assertIn('host/mailbox-prune-project.conf', named)

    def real_sudo(self, sudo, env_stderr='', env_status=0):
        """A ``sudo`` whose ``--version`` is that of ``SUDO_FLAVORS``, and whose ``sudo -n -E``
        runs the command as the current user: sudo-rs with a minimal environment, the classic
        sudo with the caller's (#496). With ``env_status`` it fails, printing ``env_stderr``.
        Any other call is recorded, as the shims of ``MUTATING``."""
        start = ('exec env -i PATH=/usr/bin:/bin "$@"' if sudo == 'sudo-rs' else 'exec "$@"')
        if env_status:
            start = f'exit {env_status}'
        warning = f'printf "%s\\n" {shlex.quote(env_stderr)} >&2' if env_stderr else ':'
        self.shim('sudo', f'''if [ "$1" = --version ]; then
    echo {shlex.quote(SUDO_FLAVORS[sudo])}; exit 0
fi
if [ "$1" = -n ] && [ "$2" = -E ] && [ "$3" = -u ] && [ "$5" = -- ]; then
    shift 5
    {warning}
    {start}
fi
echo "sudo $*" >> "$OPS_TEST_CALLS"''')

    def check_for_real(self):
        """check-host.sh without --dry-run: the checks through sudo reach the shim of sudo."""
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root')
        done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
        return done, [line for line in done.stdout.splitlines() if 'ERRORE' in line]

    def test_sudo_rs_is_an_error_with_the_fix(self):
        # #496: sudo-rs ignores -E, and the agents ran without the environment devloop prepares.
        self.real_sudo('sudo-rs', env_stderr="sudo: preserving the entire environment is not "
                                             "supported, '-E' is ignored")
        done, errors = self.check_for_real()
        self.assertEqual(done.returncode, 1)
        fix = 'update-alternatives --set sudo /usr/bin/sudo.ws'
        self.assertIn(f"  ERRORE: sudo è {SUDO_FLAVORS['sudo-rs']}: ignora -E e gli agent "
                      f"girerebbero senza l'ambiente che devloop prepara; serve sudo 1.9: {fix}",
                      errors)
        env_errors = [line for line in errors if "l'ambiente non arriva" in line]
        self.assertEqual(len(env_errors), 1, errors)
        self.assertIn(f'root con sudo -E (uscita 0): sudo-rs ignora -E: {fix}', env_errors[0])
        self.assertIn("'-E' is ignored", env_errors[0])

    def test_the_classic_sudo_passes_the_environment(self):
        self.real_sudo('classic sudo')
        done, errors = self.check_for_real()
        self.assertIn(f"  ok: sudo: {SUDO_FLAVORS['classic sudo']}", done.stdout)
        self.assertIn("  ok: l'ambiente arriva a root con sudo -E", done.stdout)
        self.assertEqual([line for line in errors if 'sudo' in line and 'sudoers' not in line],
                         [], done.stdout)

    def test_a_rule_without_setenv_is_an_error(self):
        self.real_sudo('classic sudo', env_status=1,
                       env_stderr='sudo: sorry, you are not allowed to preserve the environment')
        done, errors = self.check_for_real()
        self.assertEqual(done.returncode, 1)
        env_errors = [line for line in errors if "l'ambiente non arriva" in line]
        self.assertEqual(len(env_errors), 1, errors)
        self.assertIn('(uscita 1): manca il tag SETENV nel sudoers', env_errors[0])

    def test_the_dry_run_prints_the_check_of_the_environment(self):
        done, errors = self.check()
        self.assertIn('  [dry-run] sudo --version\n', done.stdout)
        self.assertRegex(done.stdout, r'\[dry-run\] env DEVLOOP_ENV_PROBE=devloop-env-probe-\S+ '
                                      r'sudo -n -E -u root -- /usr/bin/bash -c ')
        self.assertEqual(self.mutating_calls(), [])

    def test_an_overlay_without_the_agent_user_is_an_error(self):
        (self.state / 'config.local.toml').write_text(f'repo_lock_dir = "{self.locks}"\n'
                                                      '[merge]\nmode = "off"\n'
                                                      f'[run]\nrest_dir = "{self.box}/rest"\n')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {self.state}/config.local.toml non imposta '
                                  f'[agent_user] name = "root": gli agent girerebbero come {ME}'])

    def test_a_missing_agent_cli_is_an_error(self):
        (self.agent / '.local/bin/codex').unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {self.agent}/.local/bin/codex non trovato '
                                  '(setup-agent-user.sh)'])

    def test_a_key_readable_by_others_is_an_error(self):
        key = self.key(self.devloop, 'merger', 0o644)
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {key} è 644 {ME}, deve essere 600 {ME}'])

    def test_a_missing_key_is_an_error(self):
        next((self.devloop / '.ghapps').glob(f'{PREFIX}dispatcher.*')).unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: manca la chiave di {PREFIX}dispatcher in '
                                  f'{self.devloop}/.ghapps'])

    def test_the_implementer_key_is_required_only_when_the_overlay_declares_its_app(self):
        # #569: the default DEVLOOP_KEYS knows implementer: its key is no longer an app not
        # listed, and it is required only with [apps.implementer] in the project's overlay.
        overlay = self.state / 'config.local.toml'
        base = overlay.read_text()
        missing = f'  ERRORE: manca la chiave di {PREFIX}implementer in {self.devloop}/.ghapps'
        absent = (f"ok: nessuna chiave di {PREFIX}implementer: l'overlay non dichiara "
                  '[apps.implementer]')
        present = f'ok: chiave di {PREFIX}implementer presente'
        # Without the app and without its key: no error, no warning.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(absent, done.stdout)
        self.assertNotIn("chiave di un'app non elencata", done.stdout)
        # Without the app, with its key: recognised, no warning (the evidence of #569).
        key = self.key(self.devloop, 'implementer')
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(present, done.stdout)
        self.assertIn(f'{key}: 600, {ME}', done.stdout)
        self.assertNotIn("chiave di un'app non elencata", done.stdout)
        # With the app, its key is required.
        overlay.write_text(base + '[apps.implementer]\napp_id = 7\n'
                           'slug = "brushtyler-devloop-implementer"\n')
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(present, done.stdout)
        key.unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [missing])
        self.assertNotIn(absent, done.stdout)

    def test_an_explicit_devloop_keys_is_authoritative(self):
        # #569: a DEVLOOP_KEYS written in params.env decides which keys are required, whatever
        # the overlay declares.
        overlay = self.state / 'config.local.toml'
        missing = f'  ERRORE: manca la chiave di {PREFIX}implementer in {self.devloop}/.ghapps'
        listed = ' '.join(DEVLOOP_KEYS)
        # Listed: required even without [apps.implementer].
        done, errors = self.check(DEVLOOP_KEYS=shlex.quote(f'{listed} implementer'))
        self.assertEqual(errors, [missing])
        # Not listed: its key is an app not listed, even with [apps.implementer].
        overlay.write_text(overlay.read_text() + '[apps.implementer]\napp_id = 7\n')
        key = self.key(self.devloop, 'implementer')
        done, errors = self.check(DEVLOOP_KEYS=shlex.quote(listed))
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f"  ATTENZIONE: {key}: chiave di un'app non elencata ({listed})\n",
                      done.stdout)
        self.assertNotIn(f'{PREFIX}implementer presente', done.stdout)

    def test_a_key_dir_not_700_is_an_error(self):
        (self.devloop / '.ghapps').chmod(0o750)
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {self.devloop}/.ghapps è 750 {ME}, deve essere 700 {ME}'])

    def test_the_keys_of_a_shared_set_with_its_own_prefix_are_accepted(self):
        # #570 (ADR 0006, clarification of D3): a set shared between repositories of the same
        # owner keeps its APP_PREFIX, unrelated to the slug of the project's repository
        # (brushtyler/devloop here). check-host.sh checks the keys of APP_PREFIX, whatever it is.
        shared = 'brushtyler-apps-'
        for home in (self.devloop, self.supervisor):
            for key in (home / '.ghapps').glob(f'{PREFIX}*.pem'):
                key.rename(key.with_name(shared + key.name[len(PREFIX):]))
        done, errors = self.check(APP_PREFIX=shared)
        self.assertEqual(errors, [])
        for role in DEVLOOP_KEYS + SUPERVISOR_KEYS:
            self.assertIn(f'ok: chiave di {shared}{role} presente', done.stdout)
        self.assertNotIn('chiave non attesa', done.stdout)
        self.assertNotIn("chiave di un'app non elencata", done.stdout)
        # The keys follow APP_PREFIX, not the repository: with the repository's prefix they
        # are missing.
        done, errors = self.check()
        self.assertIn(f'  ERRORE: manca la chiave di {PREFIX}dispatcher in '
                      f'{self.devloop}/.ghapps', errors)

    def test_the_supervisor_holds_only_its_keys(self):
        extra = self.key(self.supervisor, 'dispatcher')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f'{extra}: chiave non attesa', errors[0])

    def test_a_listing_acl_is_an_error(self):
        self.acl(f'user:{ME}:r-x')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: ACL user:{ME}:r-x su {self.devloop}: deve essere '
                                  '--x, senza elenco né scrittura'])

    def test_a_missing_acl_is_an_error(self):
        self.acl('')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"manca l'ACL u:{ME}:--x", errors[0])

    def test_the_state_of_the_service_is_reported(self):
        self.service('inactive')
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [])
        self.assertIn('ATTENZIONE: devloop non è attivo (inactive)', done.stdout)
        self.assertIn('saltato (--no-apps)', done.stdout)
        self.service('failed')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('devloop è fallito', errors[0])
        # The service stopped by the pause of the operator (#685) is the pause, not a warning.
        self.service('inactive')
        rest = self.tmp / 'coordination/rest'
        rest.mkdir(parents=True, exist_ok=True)
        operator_pause(self, rest, 1764115200)
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [])
        self.assertIn("  in pausa per ordine dell'operatore dal 2025-11-26T00:00:00Z: devloop run "
                      "non parte finché l'operatore non la toglie (devloop resume)", done.stdout)
        self.assertIn("ok: devloop non è attivo (inactive): la pausa dell'operatore", done.stdout)
        self.assertNotIn('ATTENZIONE: devloop non è attivo', done.stdout)
        # And by the maintenance of the host (#705).
        (rest / 'pause').unlink()
        host_maintenance(self, rest, 1764115200, 1764122400)
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [])
        self.assertIn('  in manutenzione dal 2025-11-26T00:00:00Z, sezioni: Il riposo dei ruoli '
                      '(#684), scadenza 2025-11-26T02:00:00Z: devloop run non fa tick e devloop '
                      'pin si rifiuta finché non la si chiude (devloop maintenance end)',
                      done.stdout)
        self.assertIn("ok: devloop non è attivo (inactive): la manutenzione dell'host",
                      done.stdout)
        self.assertNotIn('ATTENZIONE: devloop non è attivo', done.stdout)

    def test_a_path_with_relative_or_empty_components_is_an_error(self):
        # #738: on a host already installed, check-host.sh does not stop at the parameters: it
        # reports a DEVLOOP_PATH or an AGENT_PATH with relative or empty components as an
        # error, and the same in the PATH that the setup installed in the unit.
        step = '==> PATH di devloop e degli agent: solo directory assolute (#738)\n'
        unit = self.tmp / 'systemd/devloop.service'
        good = f'{self.devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin'
        help_ = ('ogni componente deve essere una directory assoluta, perché git e le CLI '
                 'lanciati nel worktree risolverebbero lì un componente relativo o vuoto (#738); '
                 "correggerlo in params.env e rieseguire lo script di setup che lo installa")
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f'{step}  ok: DEVLOOP_PATH dei parametri: solo directory assolute\n'
                      '  ok: AGENT_PATH dei parametri: solo directory assolute\n'
                      f'  ok: il PATH di {unit}: solo directory assolute\n', done.stdout)
        cases = (('DEVLOOP_PATH', f'{good}:', "un componente vuoto ('::', ':' iniziale o finale)"),
                 ('AGENT_PATH', f'.:{good}', "il componente relativo '.'"))
        for var, value, problem in cases:
            with self.subTest(var=var):
                done, errors = self.check('--no-apps', **{var: value})
                self.assertEqual(done.returncode, 1)
                self.assertEqual(errors, [f'  ERRORE: {var} dei parametri ha {problem}: {help_}'],
                                 done.stdout)
        unit.write_text(unit.read_text().replace(f'Environment=PATH={good}\n',
                                                 f'Environment=PATH=/usr/bin::{good}\n'))
        done, errors = self.check('--no-apps')
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f"  ERRORE: il PATH di {unit} ha un componente vuoto ('::', "
                                  f"':' iniziale o finale): {help_}"], done.stdout)
        # The project file of the devloop command of the host (#588), which it reads.
        project = self.tmp / 'etc-devloop/projects/params-_default.env'
        project.parent.mkdir(parents=True)
        project.write_text(f'DEVLOOP_USER={ME}\nDEVLOOP_PATH=bin:{good}\n')
        done, errors = self.check('--no-apps')
        self.assertIn(f"  ERRORE: il PATH di {project} ha il componente relativo 'bin': {help_}",
                      errors, done.stdout)
        # Without --verbose, the parameters in place of the paths (#583).
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root')
        done = self.run_script('host/check-host.sh', '--dry-run', '--no-apps', '--params',
                               str(params), redacted=True)
        self.assertIn("  ERRORE: il PATH di $SYSTEMD_DIR/devloop.service ha un componente "
                      "vuoto ('::', ':' iniziale o finale)", done.stdout)
        self.assertNotIn(str(self.home), done.stdout + done.stderr)
        self.assertNotIn(str(params), done.stdout + done.stderr)

    def test_an_overlay_without_rest_dir_is_an_error(self):
        # #729: devloop run and devloop pin read the rest, the pause and the maintenance from
        # [run] rest_dir of the overlay; without it, or with another directory, a service
        # started during a maintenance ticks and pins as if there were none.
        overlay = self.state / 'config.local.toml'
        rest = f'{self.box}/rest'
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f'  ok: {overlay} ha [run] rest_dir = "{rest}"\n', done.stdout)
        overlay.write_text(f'repo_lock_dir = "{self.locks}"\n[agent_user]\nname = "root"\n'
                           f'[run]\nrest_dir = "{rest}/"\n')
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [], done.stdout)
        base = f'repo_lock_dir = "{self.locks}"\n[agent_user]\nname = "root"\n'
        missing = (f'  ERRORE: {overlay} non ha [run] rest_dir: devloop run e devloop pin non '
                   "leggono il riposo dei ruoli, la pausa né la manutenzione dell'host, e "
                   f'maintenance start si rifiuta; scrivere rest_dir = "{rest}" in [run] e '
                   'riavviare il servizio (ops/host/migrate.md, "Il riposo dei ruoli (#684)", '
                   'passo 3)')
        other = (f'  ERRORE: {overlay} ha [run] rest_dir = "/elsewhere/rest", non {rest}: '
                 "devloop run e devloop pin non leggono la pausa né la manutenzione dell'host, "
                 'e maintenance start si rifiuta (ops/host/migrate.md, "Il riposo dei ruoli '
                 '(#684)", passo 3)')
        # check-host.sh compares on the text (realpath -s -m), so it refuses what it cannot
        # compare so: a '..', which realpath drops before the symbolic links and after a missing
        # directory, and a relative path, which it completes with the current directory.
        self.box.joinpath('jump').symlink_to(self.tmp, target_is_directory=True)
        unresolved = [f'{self.box}/missing/../rest', f'{self.box}/jump/../rest', 'rest']
        cases = [(base, missing), (base + '[run]\nalert_issue = 7\n', missing),
                 (base + '[run]\nrest_dir = "/elsewhere/rest"\n', other)]
        for value in unresolved:
            cases.append((base + f'[run]\nrest_dir = "{value}"\n',
                          f'  ERRORE: {overlay} ha [run] rest_dir = "{value}", non un percorso '
                          'assoluto senza componenti "..": devloop run e devloop pin potrebbero '
                          "non leggere la pausa né la manutenzione dell'host da "
                          f'{rest}, e maintenance start si rifiuta; scrivere rest_dir = '
                          f'"{rest}" in [run] e riavviare il servizio (ops/host/migrate.md, '
                          '"Il riposo dei ruoli (#684)", passo 3)'))
        for text, error in cases:
            with self.subTest(overlay=text):
                overlay.write_text(text)
                done, errors = self.check('--no-apps')
                self.assertEqual(done.returncode, 1)
                self.assertEqual(errors, [error])
        self.assertEqual(self.mutating_calls(), [])

    def test_a_missing_unit_is_an_error(self):
        (self.tmp / 'systemd/devloop.service').unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {self.tmp}/systemd/devloop.service non esiste '
                                  '(setup-devloop.sh)'])

    def test_the_repository_lock_is_checked(self):
        # ADR 0006, R8: the directory, the group, the agent user outside it, the overlay.
        done, errors = self.check()
        out = done.stdout
        self.assertEqual(errors, [], out)
        self.assertIn(f'ok: {self.locks}: 3770, gruppo {GROUP}', out)
        self.assertIn(f'ok: {ME} è nel gruppo {GROUP}', out)
        self.assertIn(f'ok: {self.tmp}/tmpfiles.d/devloop-repos.conf coincide con '
                      'ops/host/tmpfiles-devloop-repos.conf', out)
        self.assertIn(f'ok: {self.state}/config.local.toml imposta repo_lock_dir = '
                      f'"{self.locks}"', out)
        self.assertIn(r'[dry-run] sudo -u root -H -- /usr/bin/bash -c \!\ \[\ -x\ \"\$1\"\ \]'
                      f' _ {self.locks}\n', out)

    @unittest.skipIf(os.geteuid() == 0, 'as root the directory of the tests is root\'s')
    def test_the_directory_of_the_repository_locks_is_roots(self):
        done, _ = self.check()
        self.assertIn(f'  ERRORE: {self.locks} è di {ME}, deve essere di root\n', done.stdout)

    def test_a_missing_repository_lock_is_an_error(self):
        (self.state / 'config.local.toml').write_text('[agent_user]\nname = "root"\n'
                                                      f'[run]\nrest_dir = "{self.box}/rest"\n')
        self.locks.chmod(0o770)
        (self.tmp / 'tmpfiles.d/devloop-repos.conf').unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [
            f'  ERRORE: {self.locks} è 770 {GROUP}, deve essere 3770 del gruppo {GROUP}',
            f'  ERRORE: {self.tmp}/tmpfiles.d/devloop-repos.conf non esiste (setup-devloop.sh): '
            f'{self.locks} non tornerebbe dopo un riavvio',
            f'  ERRORE: {self.state}/config.local.toml non imposta repo_lock_dir = '
            f'"{self.locks}": un altro dispatcher sullo stesso repository non sarebbe escluso'])
        self.locks.rmdir()
        done, errors = self.check()
        self.assertIn(f'  ERRORE: {self.locks} non esiste (setup-devloop.sh, systemd-tmpfiles)',
                      errors)

    def test_a_project_checks_its_instance_and_one_service_per_repository(self):
        # ADR 0006, R8: the template and the drop-in of devloop@widget; another unit of the host
        # on the same repository is an error.
        systemd = self.tmp / 'systemd'
        clone = self.devloop / 'widget'
        state = clone / '.devloop'
        (state / 'current').mkdir(parents=True)
        (state / 'run.log').touch()
        (state / 'config.local.toml').write_text(f'repo_lock_dir = "{self.locks}"\n'
                                                 '[agent_user]\nname = "root"\n')
        (systemd / 'devloop@.service').write_text(render('host/devloop@.service', {}))
        # Another installation of the host, with the service without instance, has a user of
        # its own (R1-1).
        unit = systemd / 'devloop.service'
        unit.write_text(unit.read_text().replace(f'User={ME}\n', 'User=opsdry-other\n'))
        dropin = systemd / 'devloop@widget.service.d/project.conf'
        dropin.parent.mkdir()
        dropin.write_text(render('host/devloop-project.conf', {
            'REPO': 'acme/widget', 'DEVLOOP_USER': ME, 'DEVLOOP_CLONE': str(clone),
            'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/scripts/devloop-pinned',
            'STATE_PATH': str(state),
            'DEVLOOP_PATH': f'{self.devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin'}))
        params = self.params(PROJECT='widget', REPO='acme/widget', DEVLOOP_USER=ME,
                             SUPERVISOR_USER=ME, AGENT_USER='root',
                             SUPERVISOR_KEY_DIR=str(self.supervisor / '.ghapps'),
                             SUDOERS_FILE=str(self.tmp / 'sudoers.d/devloop-supervisor-widget'))
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertIn(f'ok: {systemd}/devloop@.service coincide con ops/host/devloop@.service',
                      out)
        self.assertIn(f'ok: {dropin} coincide con ops/host/devloop-project.conf', out)
        self.assertIn('==> Servizio devloop@widget', out)
        self.assertNotIn('gestisce anche', out)
        # devloop.service of that installation is another repository; a second instance on
        # acme/widget is not.
        other = systemd / 'devloop@widget2.service.d/project.conf'
        other.parent.mkdir()
        other.write_text(dropin.read_text().replace('Description=devloop continuous loop '
                                                    '(acme/widget)',
                                                    'Description=devloop continuous loop '
                                                    '(Acme/Widget)')
                         .replace(f'User={ME}\n', 'User=opsdry-widget2\n'))
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'ERRORE: {other} gestisce anche acme/widget: un repository, un servizio',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_separate_source_checks_the_launcher_and_the_state_dir_of_the_host(self):
        # ADR 0006, R1: the launcher installed from the source's tag, the host's state_dir.
        state, lib = self.tmp / 'state', self.tmp / 'lib'
        (state / 'current').mkdir(parents=True)
        (state / 'run.log').touch()
        (self.devloop / 'devloop-source/.git').mkdir(parents=True)
        # #497: the host is simulated (fake_host, with the ACL of setUp): the user of the tests,
        # unprivileged, is devloop's and the supervisor, the agent user another one, and sudo is
        # sudo-rs or the classic one.
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT,
                             REPO='acme/widget', DEVLOOP_CLONE=str(self.devloop / 'devloop'),
                             SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0',
                             STATE_DIR=str(state), LAUNCHER_DIR=str(lib))
        for sudo in SUDO_FLAVORS:
            with self.subTest(sudo):
                self.fake_host(sudo, users=(FAKE_AGENT,))
                self.check_separate_source(params, state, lib)

    def check_separate_source(self, params, state, lib):
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertEqual(done.returncode, 1, out + done.stderr)
        self.assertIn('ATTENZIONE: non eseguito come root', out)
        self.assertIn(f"ok: l'utente {FAKE_AGENT} esiste", out)
        self.assertIn(f'ERRORE: {lib}/devloop-pinned non esiste (setup-devloop.sh, dal tag '
                      'v1.2.0)', out)
        self.assertIn(f'ok: {self.devloop}/devloop-source è un clone della sorgente', out)
        self.assertIn(f'[dry-run] sudo -u {ME} -H -- {READS}{state}/run.log\n', out)
        self.assertIn(f'[dry-run] sudo -u {ME} -H -- env -C {self.devloop}/devloop /usr/bin/python3 '
                      f'{lib}/devloop-pinned --state-dir {state} apps', out)
        self.assertEqual(self.mutating_calls(), [])


@unittest.skipIf(BASH is None, 'bash is not installed')
class FakeHostTests(OpsTestCase):
    """The fakes of ``fake_host`` (#497): the scripts see the simulated host, whoever runs the
    tests and whatever sudo the host has."""

    def sh(self, command):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls))
        return subprocess.run([BASH, '-c', command], capture_output=True, text=True, env=env,
                              timeout=60)

    def test_the_fakes_simulate_an_unprivileged_user_and_either_sudo(self):
        for sudo, version in SUDO_FLAVORS.items():
            with self.subTest(sudo):
                self.fake_host(sudo, users=(FAKE_AGENT,))
                for command, out in [('id -u', '1000'), ('id -un', ME), (f'id -gn {ME}', GROUP),
                                     (f'id -nG {ME}', GROUP), (f'id -u {FAKE_AGENT}', '1001'),
                                     (f'id -gn {FAKE_AGENT}', FAKE_AGENT),
                                     (f'getent group {GROUP}', f'{GROUP}:x:1000:'),
                                     ('sudo --version', version), ('getfacl -p /x', 'user::rwx\n'
                                                                   'group::r-x\nother::---')]:
                    done = self.sh(command)
                    self.assertEqual((done.returncode, done.stdout.strip()), (0, out), command)
                # A user or a group the simulated host does not have, whatever the real one has.
                others = [u for u in ('root', 'nobody', 'devloop', 'devloop-agent', 'supervisor')
                          if u != ME]
                for command in [f'id -u {u}' for u in others] + ['getent group nogroup']:
                    self.assertNotEqual(self.sh(command).returncode, 0, command)
                self.assertEqual(self.sh('sudo -u x -H -- true').returncode, 0)
        self.assertEqual(self.mutating_calls(), ['sudo -u x -H -- true'] * len(SUDO_FLAVORS))


FAKE_DEVLOOP = 'opsdry-devloop'


class WakeUpCase(OpsTestCase):
    """The wake-up of the roles run as the role (the user of the tests) with simulated commands:
    ``sudo`` runs only the ``tail`` of run.log (any other call exits 97 and is recorded);
    ``systemctl is-active`` says the state of ``service``, ``systemctl show`` the start of the
    service from ``service-since`` (none without it). The stream of the events (#683) is the one
    devloop run writes, with ``devloop.events.Stream`` in the state_dir: the tests publish their
    lines in it, with the time ``STAMP``, and keep its sign of life fresh. The cursors of both
    roles are set at its start: a test of the base removes them."""

    SCRIPT = 'host/coordinator-wait.sh'
    ROLE_ARGS = ()
    # The UTC time of the lines of the stream, as the wake-up prints it before each event.
    STAMP = '12:34 '

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_DEVLOOP, FAKE_SUPERVISOR, FAKE_AGENT))
        # The wake-up keeps its own state in the home of the role.
        (self.bin / 'mkdir').unlink()
        self.sudo_log = self.tmp / 'sudo-log'
        self.log = self.tmp / 'run.log'
        self.log.write_text('10:00:00 tick ok\n')
        self.shim('sudo', f'''echo "sudo $*" >> {shlex.quote(str(self.sudo_log))}
[ "$1" = -n ] && [ "$2" = -u ] && [ "$3" = {FAKE_DEVLOOP} ] && [ "$4" = -- ] || exit 97
shift 4
if [ "$1" = /usr/bin/tail ]; then cat {shlex.quote(str(self.log))}; exit 0; fi
exit 97''')
        self.service_state = self.tmp / 'service'
        self.service_state.write_text('active\n')
        self.service_since = self.tmp / 'service-since'
        self.shim('systemctl', f'''case "$1" in
is-active)
    state=$(cat {shlex.quote(str(self.service_state))}); echo "$state"
    [ "$state" = active ] ;;
show) cat {shlex.quote(str(self.service_since))} 2>/dev/null || echo n/a ;;
*) exit 2 ;;
esac''')
        self.state = self.tmp / 'state'
        self.state.mkdir()
        (self.state / 'config.local.toml').write_text('[run]\nalert_issue = 76\n')
        self.stream = self.make_stream(self.state)
        self.box = self.tmp / 'coordination/to-coordinator'
        (self.box / 'done').mkdir(parents=True)
        self.coordinator_home = self.home / 'coordinator'
        self.params_file = self.params(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       AGENT_USER=FAKE_AGENT, COORDINATOR_USER=ME,
                                       STATE_DIR=str(self.state))
        for role in ('supervisor', 'coordinator'):
            self.prime(role)

    def make_stream(self, state, **kwargs):
        """The stream of the events of ``state``, written as devloop run writes it, alive."""
        now = datetime.datetime(2026, 11, 26, 12, 34, 56, tzinfo=datetime.timezone.utc)
        stream = events.Stream(state, now=lambda: now, **kwargs)
        stream.open()
        # #751: both roles turned on, as devloop run writes them at its start.
        stream.roles(events.ROLE_NAMES)
        self.alive(state)
        return stream

    def alive(self, state=None, age=0):
        """The sign of life of the stream, ``age`` seconds old."""
        (Path(state or self.state) / 'events/alive').write_text(f'{int(time.time()) - age}\n')

    def cursor(self, role, instance='_default'):
        return self.coordinator_home / f'.local/state/devloop-{role}-wait/{instance}/events.cursor'

    def prime(self, role, instance='_default', stream=None):
        """The cursor of ``role`` at the end of the stream, as a first start leaves it."""
        stream = stream or self.stream
        path = self.cursor(role, instance)
        path.parent.mkdir(parents=True, exist_ok=True)
        identity = (stream.dir / 'id').read_text().strip()
        path.write_text(f'{identity} {stream._seq} 0 0\n')

    def publish(self, lines, stream=None):
        (stream or self.stream).append(lines)

    def wait_command(self, *args):
        """The command of the wake-up and its environment."""
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), HOME=str(self.coordinator_home),
                   LC_ALL='C.UTF-8')
        return [BASH, str(OPS / self.SCRIPT), *self.ROLE_ARGS, '--params',
                str(self.params_file), *args], env

    def wait(self, *args):
        command, env = self.wait_command(*args)
        return subprocess.run(command, capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=120)

    def sudo_calls(self):
        """The calls of sudo other than the tail of run.log: none, since #683."""
        if not self.sudo_log.exists():
            return []
        return [line for line in self.sudo_log.read_text().splitlines()
                if ' -- /usr/bin/tail -n 200 ' not in line]


@unittest.skipIf(BASH is None, 'bash is not installed')
class CoordinatorWaitTests(WakeUpCase):
    """ops/host/coordinator-wait.sh (#543), the coordinator's wake-up, now a wrapper of
    role-wait.sh --role coordinator (#602): the same behaviour, from the same command."""

    def test_it_wakes_on_an_event_of_the_coordinator_and_not_on_the_others(self):
        self.publish(['watch baseline: 3 open PRs, 2 open issues',
                      'PR #5 CI pass @abc1234',
                      'issue #7 labels +agent:ready -agent:needs-operator',
                      'new issue #10 [agent:ready] Fix the docs',
                      'issue #11 operator comment by brushtyler: about agent:needs-operator',
                      # Any other note of the operator (#676), even one that names a reply.
                      'issue #12 operator comment by brushtyler: /devloopapprove',
                      'issue #13 operator comment by brushtyler: operator reply by brushtyler',
                      'issue #14 comment by brushtyler: /devloop approve',
                      'issue #77 comment by brushtyler-devloop-dispatcher[bot]: ## Allarme'])
        done = self.wait('--period', '1')
        self.assertEqual((done.returncode, done.stdout),
                         (0, 'periodo: 1s senza eventi del coordinatore: il controllo '
                             'periodico\n'), done.stderr)
        self.publish(['PR #12 labels +agent:needs-operator -agent:review',
                      'PR #13 CI fail @def5678'])
        done = self.wait()
        self.assertEqual((done.returncode, done.stdout),
                         (0, f'evento: {self.STAMP}PR #12 labels +agent:needs-operator '
                             '-agent:review\n'),
                         done.stderr)
        # #683: the stream read as the coordinator: no devloop watch, nothing run as devloop
        # but the tail of run.log of its sudoers.
        self.assertEqual(self.sudo_calls(), [])
        self.assertIn(f'sudo -n -u {FAKE_DEVLOOP} -- /usr/bin/tail -n 200 {self.state}/run.log',
                      self.sudo_log.read_text())
        self.assertEqual(self.mutating_calls(), [])
        # The cursor is the coordinator's, in its own state: the stream is not written.
        self.assertEqual(self.cursor('coordinator').read_text().split()[1], '11')
        self.assertEqual(sorted(p.name for p in (self.state / 'events').iterdir()),
                         ['alive', 'events.log', 'id', 'roles'])

    def test_the_events_of_the_coordinator(self):
        for line in ('new PR #14 [agent:review,agent:needs-operator] Bump',
                     # An issue that waits for its /devloop authorize (#607).
                     'issue #20 labels +agent:needs-coordinator',
                     'new issue #21 [agent:needs-coordinator] Log rumoroso',
                     "PR #15 comment by brushtyler-devloop-dispatcher[bot]: ## Il merge spetta "
                     "all'operatore",
                     'issue #76 comment by brushtyler-devloop-dispatcher[bot]: ## Agent senza '
                     'utente dedicato',
                     # A reply of the operator (#676): a /devloop command, or a comment on an
                     # issue or PR in agent:needs-operator, as devloop run marks it.
                     'issue #672 operator reply by brushtyler: /devloop approve',
                     'PR #16 operator reply by brushtyler: sì, procedi',
                     'watch error: 3 consecutive rounds could not read GitHub, the last valid '
                     'state is kept'):
            with self.subTest(line=line):
                self.publish(['PR #5 CI pass @abc1234', line])
                done = self.wait()
                self.assertEqual((done.returncode, done.stdout),
                                 (0, f'evento: {self.STAMP}{line}\n'), done.stderr)

    def test_a_message_in_the_mailbox_wakes_it_without_consuming_it(self):
        message = self.box / '20261122T101500Z-a1b2c3.txt'
        message.write_text('CI di main rossa: vedi #560\n')
        (self.box / '.tmp-x9y8z7').write_text('not published yet\n')
        (self.box / 'done/20261121T090000Z-ffffff.txt').write_text('read\n')
        for _ in range(2):
            done = self.wait()
            self.assertEqual((done.returncode, done.stdout),
                             (0, f'casella: 1 messaggi in {self.box}: {message.name}\n'))
        self.assertTrue(message.exists())

    def test_the_end_of_the_period_wakes_it(self):
        # Events that are not the coordinator's do not wake it: the period does.
        self.publish(['PR #5 CI pass @abc1234', 'issue #7 labels +agent:ready'])
        done = self.wait('--period', '2')
        self.assertEqual((done.returncode, done.stdout),
                         (0, 'periodo: 2s senza eventi del coordinatore: il controllo '
                             'periodico\n'), done.stderr)

    def test_a_new_error_in_the_log_wakes_it_once(self):
        # The lines of run.log at the first run are the base, not events.
        self.log.write_text('09:00:00 Traceback (most recent call last):\n10:00:00 tick ok\n')
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        with self.log.open('a') as fh:
            fh.write('11:00:00 ALERT: 3 consecutive ticks failed (network): the loop stops\n'
                     '11:00:01 waiting for news failed (authentication): HTTP 401\n'
                     'devloop: agent user root can read the keys\n'
                     '11:00:02 tick ok, 2 actions\n')
        done = self.wait('--period', '1')
        self.assertEqual(done.stdout.splitlines(), [
            'log: 11:00:00 ALERT: 3 consecutive ticks failed (network): the loop stops',
            'log: 11:00:01 waiting for news failed (authentication): HTTP 401',
            'log: devloop: agent user root can read the keys'])
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)

    def test_a_line_equal_to_one_already_seen_is_new_when_appended(self):
        # The new lines are those after the window already seen, not those whose text is new.
        self.log.write_text('Traceback (most recent call last):\n')
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        with self.log.open('a') as fh:
            fh.write('Traceback (most recent call last):\n')
        done = self.wait('--period', '1')
        self.assertEqual(done.stdout, 'log: Traceback (most recent call last):\n', done.stderr)
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        # A full window that moves on: its first line goes out, a line equal to it comes in.
        ticks = [f'10:00:{i:03} tick ok\n' for i in range(200)]
        self.log.write_text(''.join(ticks))
        self.wait('--period', '1')
        self.log.write_text(''.join(ticks[1:] + ticks[:1]))
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        self.log.write_text(''.join(ticks[2:] + ticks[:1]) + '10:05:00 HTTP 401\n')
        self.assertEqual(self.wait('--period', '1').stdout, 'log: 10:05:00 HTTP 401\n')

    def test_a_stopped_service_wakes_it_once_per_change(self):
        self.service_state.write_text('failed\n')
        done = self.wait('--period', '1')
        self.assertEqual(done.stdout, 'servizio: devloop è failed\n')
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        self.service_state.write_text('active\n')
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        self.service_state.write_text('inactive\n')
        self.assertEqual(self.wait('--period', '1').stdout, 'servizio: devloop è inactive\n')

    def test_a_stopped_stream_wakes_it_once_per_episode(self):
        # #683: the service active, the sign of life older than EVENTS_STALE_AFTER (300).
        # The age as the wake-up reads it: 400 seconds, or a little more on a slow host.
        stale = (r"^eventi fermi: l'ultima lettura di GitHub riuscita di devloop run è di 40\ds "
                 r'fa \(soglia EVENTS_STALE_AFTER, 300s\), con devloop attivo\n\Z')
        self.alive(age=400)
        done = self.wait('--period', '1')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stdout, stale)
        # Once per episode.
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        # Back to fresh: the warning is armed again.
        self.alive(age=10)
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        self.alive(age=400)
        self.assertRegex(self.wait('--period', '1').stdout, stale)
        # Missing, or unreadable: a line of its own, once.
        self.alive(age=10)
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        (self.state / 'events/alive').unlink()
        done = self.wait('--period', '1')
        self.assertEqual(done.stdout, f'eventi fermi: il segno di vita {self.state}/events/alive '
                                      "è assente o illeggibile (devloop run non lo scrive, o "
                                      "manca l'ACL di setup-coordinator.sh)\n")
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))

    def test_a_stopped_service_or_one_just_started_is_no_stopped_stream(self):
        # The service stopped stays "servizio:" (#683).
        self.alive(age=4000)
        self.service_state.write_text('inactive\n')
        self.assertEqual(self.wait('--period', '1').stdout, 'servizio: devloop è inactive\n')
        # Started again a minute ago: the first read of GitHub has its time.
        self.service_state.write_text('active\n')
        started = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=60)
        self.service_since.write_text(started.strftime('%a %Y-%m-%d %H:%M:%S UTC\n'))
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        # Ten minutes ago: stopped.
        started -= datetime.timedelta(seconds=540)
        self.service_since.write_text(started.strftime('%a %Y-%m-%d %H:%M:%S UTC\n'))
        self.assertTrue(self.wait('--period', '1').stdout.startswith('eventi fermi: '))
        # A larger EVENTS_STALE_AFTER of the parameters: not stopped yet.
        (self.coordinator_home / '.local/state/devloop-coordinator-wait/_default/'
         'events.stale').unlink()
        self.params_file = self.params(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       AGENT_USER=FAKE_AGENT, COORDINATOR_USER=ME,
                                       STATE_DIR=str(self.state), EVENTS_STALE_AFTER='5000')
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))

    def test_another_user_is_an_error(self):
        self.params_file = self.params(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       AGENT_USER=FAKE_AGENT, STATE_DIR=str(self.state))
        done = self.wait()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'va eseguito come {FAKE_COORDINATOR}', done.stderr)


@unittest.skipIf(BASH is None, 'bash is not installed')
class RoleWaitTests(WakeUpCase):
    """ops/host/role-wait.sh (#602), the wake-up of supervisor and coordinator: the mailbox of
    each role, every event for the supervisor, and the heartbeat at each start; the stream of the
    events read as the role, with a cursor per role and per project (#683)."""

    SCRIPT = 'host/role-wait.sh'

    def setUp(self):
        super().setUp()
        # The heartbeat is the role's file, 664 (#602).
        (self.bin / 'chmod').unlink()
        self.heartbeats = self.tmp / 'coordination/heartbeat'
        self.heartbeats.mkdir()
        (self.tmp / 'coordination/to-supervisor/done').mkdir(parents=True)
        # The rest of the roles (#684).
        self.rest = self.tmp / 'coordination/rest'
        self.rest.mkdir()

    def as_role(self, role):
        """role-wait.sh --role ROLE, with the user of the tests as that role."""
        self.ROLE_ARGS = ('--role', role)
        users = dict(DEVLOOP_USER=FAKE_DEVLOOP, AGENT_USER=FAKE_AGENT, STATE_DIR=str(self.state))
        if role == 'supervisor':
            users.update(SUPERVISOR_USER=ME, COORDINATOR_USER=FAKE_COORDINATOR)
        else:
            users.update(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=ME)
        self.params_file = self.params(**users)

    def test_a_message_in_its_mailbox_wakes_each_role_at_once(self):
        for role, other in (('supervisor', 'coordinator'), ('coordinator', 'supervisor')):
            with self.subTest(role=role):
                self.as_role(role)
                box = self.tmp / f'coordination/to-{role}'
                # A message for the other role does not wake it.
                (self.tmp / f'coordination/to-{other}/20261124T090000Z-other.txt').write_text('x\n')
                message = box / '20261124T101500Z-a1b2c3.txt'
                message.write_text('il coordinatore chiede perché #12 è ferma\n')
                (box / '.tmp-x9y8z7').write_text('not published yet\n')
                done = self.wait()
                self.assertEqual((done.returncode, done.stdout),
                                 (0, f'casella: 1 messaggi in {box}: {message.name}\n'),
                                 done.stderr)
                self.assertTrue(message.exists())
                message.unlink()
                (self.tmp / f'coordination/to-{other}/20261124T090000Z-other.txt').unlink()

    def test_a_message_leaves_the_events_of_the_stream_to_the_next_wake_up(self):
        # A message wakes the role at once; the events written meanwhile stay after its cursor,
        # and the next wake-up reports them.
        for role, line in (('supervisor', 'PR #5 CI pass @abc1234'),
                           ('coordinator', 'PR #12 labels +agent:needs-operator')):
            with self.subTest(role=role):
                self.as_role(role)
                self.prime(role)
                self.publish([line])
                message = self.tmp / f'coordination/to-{role}/20261124T101500Z-a1b2c3.txt'
                message.write_text('un messaggio\n')
                done = self.wait()
                self.assertEqual((done.returncode, done.stdout),
                                 (0, f'casella: 1 messaggi in {message.parent}: {message.name}\n'),
                                 done.stderr)
                message.unlink()
                done = self.wait()
                self.assertEqual((done.returncode, done.stdout),
                                 (0, f'evento: {self.STAMP}{line}\n'), done.stderr)

    def test_every_event_wakes_the_supervisor_without_any_command_as_devloop(self):
        self.as_role('supervisor')
        self.publish(['watch baseline: 3 open PRs, 2 open issues'])
        self.publish(['PR #5 CI pass @abc1234', 'issue #7 labels +agent:ready'])
        done = self.wait()
        self.assertEqual((done.returncode, done.stdout),
                         (0, f'evento: {self.STAMP}PR #5 CI pass @abc1234\n'
                             f'evento: {self.STAMP}issue #7 labels +agent:ready\n'), done.stderr)
        # #683: the supervisor runs nothing as devloop (the log is the coordinator's).
        self.assertFalse(self.sudo_log.exists())
        self.assertEqual(self.mutating_calls(), [])
        # Read once: the events are behind its cursor now.
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))

    def test_the_two_roles_have_their_own_cursors(self):
        self.publish(['issue #7 labels +agent:needs-operator'])
        for role in ('coordinator', 'supervisor'):
            with self.subTest(role=role):
                self.as_role(role)
                self.assertEqual(self.wait().stdout,
                                 f'evento: {self.STAMP}issue #7 labels +agent:needs-operator\n')

    # The routine of the roles (#682), as devloop run marks it by the author it verifies: the
    # archive of the daily summary, the comments of each role app. The issue of the alarms of
    # the tests, #76, is the issue of the diary.
    REPORT = ('issue #316 report by brushtyler-devloop-dispatcher[bot]: ## Riepilogo devloop '
              'del 2026-11-25')
    SUPERVISOR_DIARY = ('issue #76 supervisor comment by brushtyler-devloop-supervisor[bot]: '
                        '## Diario del 2026-11-26')
    COORDINATOR_DIARY = ('issue #76 coordinator comment by brushtyler-devloop-coordinator[bot]: '
                         '## Diario del 2026-11-26')

    def test_the_routine_wakes_no_role(self):
        own = {'supervisor': ('PR #12 supervisor comment by '
                              'brushtyler-devloop-supervisor[bot]: /devloop grant-round'),
               'coordinator': ('issue #620 coordinator comment by '
                               'brushtyler-devloop-coordinator[bot]: /devloop authorize')}
        diary = {'supervisor': self.COORDINATOR_DIARY, 'coordinator': self.SUPERVISOR_DIARY}
        for role in ('supervisor', 'coordinator'):
            with self.subTest(role=role):
                self.as_role(role)
                self.prime(role)
                wake = 'issue #7 labels +agent:needs-operator'
                self.publish([self.REPORT, own[role], diary[role],
                              self.REPORT.replace('#316', '#76')])
                done = self.wait('--period', '1')
                self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
                self.publish([wake])
                done = self.wait()
                self.assertEqual((done.returncode, done.stdout),
                                 (0, f'evento: {self.STAMP}{wake}\n'), done.stderr)

    def test_what_is_not_routine_still_wakes_each_role(self):
        for role, line in (
                # An alert of the dispatcher on the issue of the alarms: only the summary is
                # routine, not every comment of the dispatcher.
                ('supervisor', 'issue #76 comment by brushtyler-devloop-dispatcher[bot]: ## Passo '
                               "sull'host da fare prima del pin"),
                ('coordinator', 'issue #76 comment by brushtyler-devloop-dispatcher[bot]: ## Passo '
                                "sull'host da fare prima del pin"),
                ('supervisor', 'issue #12 operator comment by brushtyler: guarda qui'),
                ('coordinator', 'issue #672 operator reply by brushtyler: /devloop approve'),
                ('supervisor', 'issue #7 labels +agent:needs-operator'),
                ('coordinator', 'issue #7 labels +agent:needs-operator'),
                ('coordinator', 'issue #20 labels +agent:needs-coordinator'),
                # A comment that copies the summary from anyone but the dispatcher's identity is
                # a comment as the others: devloop run never marks it "report".
                ('supervisor', 'issue #316 comment by brushtyler-devloop-claude-agent[bot]: '
                               '## Riepilogo devloop del 2026-11-25'),
                ('coordinator', 'issue #76 comment by brushtyler-devloop-claude-agent[bot]: '
                                '## Riepilogo devloop del 2026-11-25'),
                ('coordinator', 'issue #76 operator comment by brushtyler: ## Riepilogo devloop '
                                'del 2026-11-25'),
                # The other role's comment outside the issue of the diary.
                ('supervisor', 'issue #620 coordinator comment by '
                               'brushtyler-devloop-coordinator[bot]: /devloop authorize'),
                # Without its role app the supervisor signs with its agent's app: a comment.
                ('coordinator', 'issue #76 comment by brushtyler-devloop-claude-agent[bot]: '
                                '## Diario del 2026-11-26')):
            with self.subTest(role=role, line=line):
                self.as_role(role)
                self.prime(role)
                self.publish([self.REPORT, line])
                done = self.wait()
                self.assertEqual((done.returncode, done.stdout),
                                 (0, f'evento: {self.STAMP}{line}\n'), done.stderr)

    def test_the_first_start_makes_a_base_at_the_end_of_the_stream(self):
        # #683: without a cursor the events already written wake nobody; a line says so.
        self.as_role('supervisor')
        self.cursor('supervisor').unlink()
        self.publish(['PR #5 CI pass @abc1234', 'issue #7 labels +agent:ready'])
        done = self.wait('--period', '1')
        self.assertEqual(done.stdout.splitlines(), [
            f"flusso: base alla fine del flusso {self.state}/events, dopo l'evento 2: gli eventi "
            'già scritti non svegliano',
            'periodo: 1s senza eventi del supervisore: il controllo periodico'], done.stderr)
        self.publish(['PR #6 CI fail @abc1234'])
        self.assertEqual(self.wait().stdout, f'evento: {self.STAMP}PR #6 CI fail @abc1234\n')

    def test_events_no_longer_kept_are_told_and_it_resumes_from_the_first_kept(self):
        # #683: a rotation past the cursor (here a segment of 200 bytes): the lost events are
        # named, and the wake-up goes on from the first one the stream still keeps.
        self.as_role('supervisor')
        shutil.rmtree(self.state / 'events')
        self.stream = self.make_stream(self.state, max_bytes=200)
        self.prime('supervisor')
        self.publish([f'issue #{n} labels +agent:ready' for n in range(1, 13)])
        kept = [int(line.split()[0])
                for name in ('events.log.1', 'events.log')
                for line in (self.state / 'events' / name).read_text().splitlines()]
        self.assertGreater(kept[0], 1)
        done = self.wait()
        self.assertEqual(done.stdout.splitlines(), [
            f'flusso: gli eventi da 1 a {kept[0] - 1} non sono più conservati (rotazione del '
            f'flusso): riprendo dal primo conservato ({kept[0]})'] + [
            f'evento: {self.STAMP}issue #{n} labels +agent:ready' for n in kept], done.stderr)
        # Within the current segment it reads from where it stopped.
        self.publish(['issue #13 labels +agent:ready'])
        self.assertEqual(self.wait().stdout,
                         f'evento: {self.STAMP}issue #13 labels +agent:ready\n')

    def read_stream(self, on_open):
        """The Python of read_stream of role-wait.sh, run here on the stream and the cursor of
        the supervisor, with ``on_open(name)`` called before each file it opens: (exit code,
        output)."""
        import contextlib
        import io
        import sys
        from unittest import mock
        script = (OPS / 'host/role-wait.sh').read_text(encoding='utf-8')
        start = script.index('read_stream() {')
        begin = script.index("<<'EOF'\n", start) + len("<<'EOF'\n")
        code = compile(script[begin:script.index('\nEOF\n', begin)], 'read_stream', 'exec')

        def patched_open(path, *args, **kwargs):
            on_open(os.path.basename(str(path)))
            return open(path, *args, **kwargs)
        out = io.StringIO()
        argv = ['-', str(self.state / 'events'), str(self.cursor('supervisor'))]
        with mock.patch.object(sys, 'argv', argv), contextlib.redirect_stdout(out):
            try:
                exec(code, {'__name__': '__main__', 'open': patched_open})
                status = 0
            except SystemExit as exc:
                status = exc.code or 0
        return status, out.getvalue()

    def test_a_rotation_during_the_read_loses_no_kept_event(self):
        # #689: the reader opens the previous segment, then devloop rotates the stream and
        # writes event 5, then the reader opens the current one. The segment that became the
        # previous one (3 and 4) is still kept: the read is tried again, and the cursor never
        # goes past events it did not give. Event 2 went with the rotation, and a line says so.
        events_dir = self.state / 'events'
        self.publish(['PR #1 CI pass @abc1234', 'PR #2 CI pass @abc1234'])
        os.replace(events_dir / 'events.log', events_dir / 'events.log.1')
        self.publish(['PR #3 CI pass @abc1234', 'PR #4 CI pass @abc1234'])
        identity = (events_dir / 'id').read_text().strip()
        self.cursor('supervisor').write_text(f'{identity} 1 0 0\n')
        opened = []

        def rotate_once(name):
            if name == 'events.log' and opened == ['events.log.1']:
                os.replace(events_dir / 'events.log', events_dir / 'events.log.1')
                self.publish(['PR #5 CI pass @abc1234'])
            if name.startswith('events.log'):
                opened.append(name)
        status, out = self.read_stream(rotate_once)
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), [
            'W gli eventi da 2 a 2 non sono più conservati (rotazione del flusso): riprendo dal '
            'primo conservato (3)'] + [
            f'E {self.STAMP}PR #{n} CI pass @abc1234' for n in range(3, 6)])
        self.assertEqual(opened, ['events.log.1', 'events.log'] * 2)
        self.assertEqual(self.cursor('supervisor').read_text().split()[:2], [identity, '5'])
        self.assertEqual(self.read_stream(lambda name: None), (0, ''))
        # A rotation at every attempt leaves the cursor where it was, for the next round.
        self.cursor('supervisor').write_text(f'{identity} 3 0 0\n')

        def rotate_always(name):
            if name == 'events.log':
                os.replace(events_dir / 'events.log', events_dir / 'events.log.1')
                self.publish(['PR #6 CI pass @abc1234'])
        self.assertEqual(self.read_stream(rotate_always), (0, ''))
        self.assertEqual(self.cursor('supervisor').read_text(), f'{identity} 3 0 0\n')

    def test_a_replaced_stream_is_told_and_read_from_its_first_event(self):
        self.as_role('supervisor')
        self.publish(['PR #5 CI pass @abc1234'])
        self.assertEqual(self.wait().stdout, f'evento: {self.STAMP}PR #5 CI pass @abc1234\n')
        shutil.rmtree(self.state / 'events')
        self.stream = self.make_stream(self.state)
        self.publish(['issue #9 labels +agent:ready'])
        self.assertEqual(self.wait().stdout.splitlines(), [
            'flusso: il flusso degli eventi è stato sostituito: riprendo dal primo evento '
            'conservato (1)',
            f'evento: {self.STAMP}issue #9 labels +agent:ready'])

    def test_a_stream_it_cannot_read_is_told_and_the_wait_goes_on(self):
        self.as_role('supervisor')
        shutil.rmtree(self.state / 'events')
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        self.assertEqual(done.stderr.count('role-wait: non leggo il flusso degli eventi '
                                           f'{self.state}/events'), 1, done.stderr)
        # The supervisor has no warning of a stopped stream: that is the coordinator's.
        self.assertNotIn('eventi fermi', done.stdout)

    def test_the_same_role_user_on_two_projects_keeps_their_events_apart(self):
        # #683, with a set of apps shared by two projects (#643): one role user, one stream per
        # project, one cursor per project; no event of a project in the other's wake-up.
        self.as_role('supervisor')
        projects = {}
        for name in ('alpha', 'beta'):
            box = self.tmp / f'coordination-{name}'
            for sub in ('heartbeat', 'to-supervisor/done', 'to-coordinator/done'):
                (box / sub).mkdir(parents=True)
            state = self.tmp / f'state-{name}'
            state.mkdir()
            stream = self.make_stream(state)
            params = self.params(PROJECT=name, REPO=f'brushtyler/{name}',
                                 DEVLOOP_USER=FAKE_DEVLOOP, AGENT_USER=FAKE_AGENT,
                                 SUPERVISOR_USER=ME, COORDINATOR_USER=FAKE_COORDINATOR,
                                 COORDINATION_DIR=str(box), STATE_DIR=str(state),
                                 SUPERVISOR_KEY_DIR=str(self.tmp / f'keys-{name}'))
            shutil.move(params, self.tmp / f'params-{name}.env')
            projects[name] = (stream, self.tmp / f'params-{name}.env')
            self.prime('supervisor', name, stream)
        projects['alpha'][0].append(['PR #1 CI pass @aaaaaaa'])
        projects['beta'][0].append(['PR #2 CI fail @bbbbbbb', 'issue #3 labels +agent:ready'])
        for name, expected in (('alpha', ['PR #1 CI pass @aaaaaaa']),
                               ('beta', ['PR #2 CI fail @bbbbbbb',
                                         'issue #3 labels +agent:ready'])):
            with self.subTest(project=name):
                self.params_file = projects[name][1]
                done = self.wait()
                self.assertEqual(done.stdout.splitlines(),
                                 [f'evento: {self.STAMP}{line}' for line in expected], done.stderr)
        # Each cursor moved only on its own stream.
        self.assertEqual(self.cursor('supervisor', 'alpha').read_text().split()[1], '1')
        self.assertEqual(self.cursor('supervisor', 'beta').read_text().split()[1], '2')
        projects['beta'][0].append(['PR #4 CI pass @ccccccc'])
        self.params_file = projects['alpha'][1]
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        self.params_file = projects['beta'][1]
        self.assertEqual(self.wait().stdout, f'evento: {self.STAMP}PR #4 CI pass @ccccccc\n')

    def test_the_period_and_the_service_wake_the_supervisor(self):
        self.as_role('supervisor')
        done = self.wait('--period', '1')
        self.assertEqual(done.stdout, 'periodo: 1s senza eventi del supervisore: il controllo '
                                      'periodico\n')
        self.service_state.write_text('failed\n')
        self.assertEqual(self.wait('--period', '1').stdout, 'servizio: devloop è failed\n')

    def test_each_start_writes_the_heartbeat_of_the_role(self):
        for role, period in (('supervisor', None), ('coordinator', '1')):
            with self.subTest(role=role):
                self.as_role(role)
                (self.tmp / f'coordination/to-{role}/m.txt').write_text('wake up\n')
                before = int(time.time())
                done = self.wait(*(('--period', period) if period else ()))
                self.assertEqual(done.returncode, 0, done.stderr)
                beat = self.heartbeats / role
                at, written = beat.read_text().split()
                self.assertLessEqual(before, int(at))
                self.assertLessEqual(int(at), int(time.time()))
                # The period of the beat: --period, or ROLE_WAIT_PERIOD, one hour.
                self.assertEqual(written, period or '3600')
                self.assertEqual(stat.S_IMODE(beat.stat().st_mode), 0o664)
                # Written atomically: no temporary file left.
                self.assertEqual([p.name for p in self.heartbeats.iterdir()
                                  if p.name.startswith('.')], [])
                (self.tmp / f'coordination/to-{role}/m.txt').unlink()

    def test_without_the_heartbeat_directory_it_warns_and_still_waits(self):
        self.as_role('supervisor')
        self.heartbeats.rmdir()
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        self.assertIn('role-wait: non scrivo il battito', done.stderr)

    def test_a_wrong_role_is_refused(self):
        self.ROLE_ARGS = ('--role', 'operator')
        done = self.wait()
        self.assertEqual(done.returncode, 2)
        self.assertIn('--role vuole supervisor o coordinator', done.stderr)

    # The rest of the roles (#684) ---------------------------------------------------------

    def until(self, condition, what, seconds=20):
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > deadline:
                self.fail(f'not within {seconds}s: {what}')
            time.sleep(0.1)

    def lock_held(self, role):
        """Whether the lock of the rest of ``role`` is held, as the watchdog asks: a shared lock
        that cannot be taken."""
        import fcntl
        try:
            fd = os.open(self.rest / f'{role}.lock', os.O_RDONLY)
        except FileNotFoundError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
        return False

    def resting(self, role):
        """role-wait.sh --rest of ``role``, started in the background once its rest is declared
        and its lock held."""
        command, env = self.wait_command('--rest')
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, stdin=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
        self.addCleanup(stop)
        # The lock first, then the state, then the look at the mailbox and the stream: once the
        # state is there, a moment more for that look.
        self.until(lambda: self.lock_held(role) and (self.rest / role).exists(),
                   'the lock of the rest held and the state written')
        time.sleep(1)
        return proc

    def test_the_rest_is_declared_with_its_lock_and_ends_on_the_signal_of_the_sentinel(self):
        for role in ('supervisor', 'coordinator'):
            with self.subTest(role=role):
                self.as_role(role)
                before = int(time.time())
                proc = self.resting(role)
                state = self.rest / role
                start, reason = state.read_text().split()
                self.assertLessEqual(before, int(start))
                self.assertEqual(reason, 'riposo')
                self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o664)
                # At rest a role writes no heartbeat.
                self.assertFalse((self.heartbeats / role).exists())
                # A signal of a rest of before does not wake it; one after its start does.
                wake = self.rest / f'{role}.wake'
                wake.write_text(f'{int(start) - 10} controllo giornaliero delle 00:30 UTC\n')
                time.sleep(1.5)
                self.assertIsNone(proc.poll())
                # Nor does a message in the box: the sentinel watches it, not the wait.
                message = self.tmp / f'coordination/to-{role}/20261126T101500Z-a1b2c3.txt'
                message.write_text('un messaggio\n')
                time.sleep(1.5)
                self.assertIsNone(proc.poll())
                wake.write_text(f'{int(start)} casella: 1 messaggi in {message.parent}\n')
                out, err = proc.communicate(timeout=20)
                self.assertEqual((proc.returncode, out),
                                 (0, f'sentinella: casella: 1 messaggi in {message.parent}\n'), err)
                # The state stays until the role resumes its heartbeats with role-wait.sh.
                self.assertTrue(state.exists())
                self.assertFalse(self.lock_held(role))
                done = self.wait()
                self.assertEqual(done.stdout, f'casella: 1 messaggi in {message.parent}: '
                                              f'{message.name}\n', done.stderr)
                self.assertFalse(state.exists())
                self.assertTrue((self.heartbeats / role).exists())
                message.unlink()
                wake.unlink()
                (self.heartbeats / role).unlink()
        self.assertEqual(self.mutating_calls(), [])

    def test_with_something_to_do_the_role_does_not_rest(self):
        # A message, or an event of the stream after its cursor: a wake-up as any other, with
        # the heartbeat, and no rest.
        for role, line in (('supervisor', 'PR #5 CI pass @abc1234'),
                           ('coordinator', 'issue #7 labels +agent:needs-operator')):
            with self.subTest(role=role):
                self.as_role(role)
                self.prime(role)
                self.publish([line])
                done = self.wait('--rest')
                self.assertEqual((done.returncode, done.stdout),
                                 (0, f'evento: {self.STAMP}{line}\n'), done.stderr)
                self.assertFalse((self.rest / role).exists())
                self.assertTrue((self.heartbeats / role).exists())
                message = self.tmp / f'coordination/to-{role}/m.txt'
                message.write_text('x\n')
                done = self.wait('--rest')
                self.assertTrue(done.stdout.startswith('casella: 1 messaggi'), done.stdout)
                self.assertFalse((self.rest / role).exists())
                message.unlink()

    def test_a_second_rest_of_the_same_role_is_refused(self):
        self.as_role('supervisor')
        proc = self.resting('supervisor')
        done = self.wait('--rest')
        self.assertEqual(done.returncode, 1)
        self.assertIn('è già tenuto: un\'altra attesa a riposo del supervisore', done.stderr)
        # The rest of the first wait stays as it was.
        self.assertIsNone(proc.poll())
        self.assertTrue((self.rest / 'supervisor').exists())
        self.assertTrue(self.lock_held('supervisor'))

    def test_a_rest_whose_state_is_removed_ends(self):
        self.as_role('coordinator')
        proc = self.resting('coordinator')
        (self.rest / 'coordinator').unlink()
        out, err = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, out),
                         (0, f'riposo: lo stato {self.rest}/coordinator è stato tolto: il '
                             'coordinatore riprende\n'), err)

    def test_without_the_directory_of_the_rest_the_role_does_not_rest(self):
        self.as_role('supervisor')
        self.rest.rmdir()
        done = self.wait('--rest')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'non scrivo in {self.rest}', done.stderr)
        self.assertIn('la sveglia normale', done.stderr)

    # The pause of the operator (#685) -----------------------------------------------------

    def background(self, *args):
        """role-wait.sh with ``args``, in the background."""
        command, env = self.wait_command(*args)
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, stdin=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
        self.addCleanup(stop)
        return proc

    def in_pause(self, role):
        """The state of ``role`` says pausa, and its lock is held."""
        state = self.rest / role
        return (self.lock_held(role) and state.exists()
                and state.read_text().split()[1:] == ['pausa'])

    def test_in_pause_the_wait_waits_only_for_the_sentinel_and_the_resume(self):
        for role, line in (('supervisor', 'PR #5 CI pass @abc1234'),
                           ('coordinator', 'PR #12 labels +agent:needs-operator')):
            for args in ((), ('--rest',)):
                with self.subTest(role=role, args=args):
                    self.as_role(role)
                    self.prime(role)
                    pause = operator_pause(self, self.rest, int(time.time()) - 60)
                    proc = self.background(*args)
                    self.until(lambda: self.in_pause(role), 'the wait in pause')
                    # The stream does not wake a role in pause, nor the service stopped by the
                    # operator.
                    self.publish([line])
                    self.service_state.write_text('inactive\n')
                    time.sleep(1.5)
                    self.assertIsNone(proc.poll())
                    # The operator resumes: the role wakes up, out of the pause, with its
                    # heartbeat.
                    (self.heartbeats / role).unlink(missing_ok=True)
                    pause.unlink()
                    self.service_state.write_text('active\n')
                    out, err = proc.communicate(timeout=20)
                    self.assertEqual((proc.returncode, out), (
                        0, "ripresa: l'operatore ha tolto la pausa: il "
                           f"{'supervisore' if role == 'supervisor' else 'coordinatore'} "
                           'riprende, con la sveglia normale\n'), err)
                    self.assertFalse((self.rest / role).exists())
                    self.assertTrue((self.heartbeats / role).exists())
                    self.assertFalse(self.lock_held(role))
                    # The event is still after its cursor, for the usual wake-up.
                    done = self.wait()
                    self.assertEqual(done.stdout, f'evento: {self.STAMP}{line}\n', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_wait_in_progress_enters_the_pause_when_it_begins(self):
        self.as_role('coordinator')
        proc = self.background()
        time.sleep(1.5)
        self.assertIsNone(proc.poll())
        self.assertFalse((self.rest / 'coordinator').exists())
        pause = operator_pause(self, self.rest, int(time.time()))
        self.until(lambda: self.in_pause('coordinator'), 'the wait in pause')
        # Woken by the sentinel in pause (a message, an alarm): out of the pause at once, with
        # its heartbeat; the pause of the operator stays.
        start = int((self.rest / 'coordinator').read_text().split()[0])
        (self.heartbeats / 'coordinator').unlink()
        (self.rest / 'coordinator.wake').write_text(
            f'{start} casella: 1 messaggi in {self.box}\n')
        out, err = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, out),
                         (0, f'sentinella: casella: 1 messaggi in {self.box}\n'), err)
        self.assertFalse((self.rest / 'coordinator').exists())
        self.assertTrue((self.heartbeats / 'coordinator').exists())
        self.assertTrue(pause.exists())
        # A message waiting: the wake-up gives it at once, still in pause, and does not wait.
        message = self.box / '20261126T101500Z-a1b2c3.txt'
        message.write_text('x\n')
        done = self.wait('--rest')
        self.assertEqual(done.stdout, f'casella: 1 messaggi in {self.box}: {message.name}\n',
                         done.stderr)
        self.assertFalse((self.rest / 'coordinator').exists())
        self.assertTrue(pause.exists())

    def test_a_rest_that_sees_a_pause_wakes_at_the_resume(self):
        self.as_role('supervisor')
        proc = self.resting('supervisor')
        pause = operator_pause(self, self.rest, int(time.time()))
        time.sleep(1.5)
        self.assertIsNone(proc.poll())
        pause.unlink()
        out, err = proc.communicate(timeout=20)
        self.assertTrue(out.startswith("ripresa: l'operatore ha tolto la pausa"), out + err)
        self.assertFalse((self.rest / 'supervisor').exists())

    def test_a_rest_that_enters_the_pause_says_pausa_and_ignores_the_signals_of_before(self):
        self.as_role('supervisor')
        proc = self.resting('supervisor')
        rest_start = int((self.rest / 'supervisor').read_text().split()[0])
        pause = operator_pause(self, self.rest, int(time.time()))
        # The state of the role says pausa, with a new start after the pause began.
        self.until(lambda: self.in_pause('supervisor'), 'the rest in pause')
        start = int((self.rest / 'supervisor').read_text().split()[0])
        self.assertGreater(start, rest_start)
        # A signal of the sentinel of the rest, from a round begun before the pause (written
        # late, with the time of that round): no wake-up in pause.
        (self.rest / 'supervisor.wake').write_text(
            f'{rest_start} evento: 10:15 PR #5 CI pass @abc1234\n')
        time.sleep(2.5)
        self.assertIsNone(proc.poll())
        self.assertTrue(self.in_pause('supervisor'))
        # The signal of the sentinel in pause, after the new start: the role wakes up, out of
        # the pause.
        (self.rest / 'supervisor.wake').write_text(f'{start} casella: 1 messaggi in {self.box}\n')
        out, err = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, out),
                         (0, f'sentinella: casella: 1 messaggi in {self.box}\n'), err)
        self.assertFalse((self.rest / 'supervisor').exists())
        self.assertTrue(pause.exists())

    def test_an_alarm_of_the_sentinel_while_the_rest_enters_the_pause_wakes_the_role(self):
        # The real sentinel, as its own user, on the same mailbox, rest/ and run.log.
        sentinel_state = self.tmp / 'sentinel-state'
        sentinel_state.mkdir()
        log = self.state / 'run.log'
        log.write_text('10:00:00 tick ok\n')
        # params() writes one file: the sentinel's is a copy, before the role's replaces it.
        sentinel_params = self.tmp / 'sentinel-params.env'
        shutil.copy(self.params(
            DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR, AGENT_USER=FAKE_AGENT,
            COORDINATOR_USER=FAKE_COORDINATOR, SENTINEL_USER=ME, STATE_DIR=str(self.state)),
            sentinel_params)
        self.as_role('coordinator')
        self.prime('coordinator')

        def sentinel():
            environ = dict(os.environ,
                           PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                           OPS_TEST_CALLS=str(self.calls), STATE_DIRECTORY=str(sentinel_state),
                           LC_ALL='C.UTF-8')
            environ.pop('NOTIFY_SOCKET', None)
            done = subprocess.run([BASH, str(OPS / 'host/role-sentinel.sh'), '--params',
                                   str(sentinel_params), '--once'], capture_output=True,
                                  text=True, env=environ, stdin=subprocess.DEVNULL, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done
        sentinel()  # the base of the stream and of run.log
        proc = self.resting('coordinator')
        # The rest has not seen the pause yet when the sentinel, in pause, writes its alarm: the
        # cursor of run.log goes past the error, and no later round writes it again.
        os.kill(proc.pid, signal.SIGSTOP)
        try:
            pause = operator_pause(self, self.rest, int(time.time()))
            with log.open('a') as fh:
                fh.write('Traceback (most recent call last):\n')
            self.assertIn('sveglio il coordinator: log: Traceback', sentinel().stdout)
            time.sleep(1.1)  # the new start of the pause, a second later than the alarm
        finally:
            os.kill(proc.pid, signal.SIGCONT)
        out, err = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, out),
                         (0, 'sentinella: log: Traceback (most recent call last):\n'), err)
        self.assertFalse((self.rest / 'coordinator').exists())
        self.assertTrue(pause.exists())

    def short_rest_limit(self):
        """A copy of ops/ whose role-wait.sh ends a rest without signal after 2s, not 25h."""
        copy = self.tmp / 'ops-copy'
        (copy / 'host').mkdir(parents=True)
        shutil.copy(OPS / 'lib.sh', copy / 'lib.sh')
        text = (OPS / self.SCRIPT).read_text()
        self.assertIn('\nREST_MAX_WAIT=90000\n', text)
        (copy / self.SCRIPT).write_text(text.replace('\nREST_MAX_WAIT=90000\n',
                                                     '\nREST_MAX_WAIT=2\n'))
        return copy

    def test_in_pause_the_limit_of_the_rest_does_not_end_the_wait(self):
        copy = self.short_rest_limit()
        self.as_role('coordinator')
        self.prime('coordinator')
        command, env = self.wait_command('--rest')
        command[1] = str(copy / self.SCRIPT)
        # Out of the pause the limit holds: the rest ends after 2s without a signal.
        done = subprocess.run(command, capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(done.stdout, 'riposo: nessun segnale della sentinella in 2s, il '
                         'controllo giornaliero è mancato: il controllo periodico\n', done.stderr)
        (self.rest / 'coordinator').unlink()
        # In pause it does not: only a message, an alarm of the sentinel or the resume.
        pause = operator_pause(self, self.rest, int(time.time()))
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, stdin=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
        self.addCleanup(stop)
        self.until(lambda: self.in_pause('coordinator'), 'the wait in pause')
        time.sleep(4)
        self.assertIsNone(proc.poll())
        self.assertTrue(self.in_pause('coordinator'))
        pause.unlink()
        out, err = proc.communicate(timeout=20)
        self.assertTrue(out.startswith("ripresa: l'operatore ha tolto la pausa"), out + err)
        self.assertFalse((self.rest / 'coordinator').exists())

    def test_a_role_neither_opens_nor_closes_the_pause(self):
        # A file of the role (or of anyone but root) is no pause: the wake-up goes on as usual.
        self.as_role('supervisor')
        self.prime('supervisor')
        fake = operator_pause(self, self.rest, int(time.time()), root=False)
        self.publish(['PR #5 CI pass @abc1234'])
        done = self.wait()
        self.assertEqual(done.stdout, f'evento: {self.STAMP}PR #5 CI pass @abc1234\n',
                         done.stderr)
        self.assertFalse((self.rest / 'supervisor').exists())
        fake.unlink()
        # The wake-up of a role never removes the pause of the operator: the end of a rest, the
        # wake-up in pause and the usual wake-up remove only the state of the role.
        pause = operator_pause(self, self.rest, int(time.time()))
        message = self.tmp / 'coordination/to-supervisor/m.txt'
        message.write_text('x\n')
        for args in ((), ('--rest',)):
            with self.subTest(args=args):
                done = self.wait(*args)
                self.assertTrue(done.stdout.startswith('casella: 1 messaggi'), done.stdout)
                self.assertTrue(pause.exists())

    # The maintenance of the host (#705) ---------------------------------------------------

    def in_maintenance(self, role):
        """The state of ``role`` says manutenzione, and its lock is held."""
        state = self.rest / role
        return (self.lock_held(role) and state.exists()
                and state.read_text().split()[1:] == ['manutenzione'])

    def test_without_a_maintenance_ever_seen_the_wait_writes_nothing_on_stderr(self):
        # #711: the state of the maintenance seen by the role is missing until its first
        # maintenance; each round of the wait, with the mailbox empty, reads it without an error.
        for role in ('supervisor', 'coordinator'):
            with self.subTest(role=role):
                self.as_role(role)
                seen = (self.coordinator_home
                        / f'.local/state/devloop-{role}-wait/_default/maintenance')
                done = self.wait('--period', '3')
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertTrue(done.stdout.startswith('periodo: 3s'), done.stdout)
                self.assertEqual(done.stderr, '')
                self.assertFalse(seen.exists())

    def test_the_migration_guide_has_the_step_on_the_host_of_711(self):
        # #711: the section the host_step names: the root copies again, then the pin by hand.
        step = RootStepsGuideTests().section('## Sveglia dei ruoli senza errori su stderr (#711)')
        commands = RootStepsGuideTests.commands(step, inline=False)
        for script in ('setup-supervisor.sh', 'setup-coordinator.sh'):
            for dry in (' --dry-run', ''):
                self.assertIn(f'sudo bash <checkout>/ops/host/{script} --params <parametri>{dry}',
                              commands)
        self.assertIn('sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
                      commands)
        flat = ' '.join(step.split())
        for phrase in ('host/role-wait.sh', 'il pin a mano', '**Rollback**',
                       '**Un progetto con `SOURCE_REF`** (#687)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)

    def test_each_wait_leaves_at_the_start_of_the_maintenance_then_waits_in_it(self):
        # The usual wait, the rest and the pause: each one leaves with the start, once.
        for name, args, pause in (('normal', (), False), ('rest', ('--rest',), False),
                                  ('pause', (), True)):
            with self.subTest(wait=name):
                self.as_role('coordinator')
                if pause:
                    paused = operator_pause(self, self.rest, int(time.time()) - 60)
                proc = self.background(*args)
                time.sleep(1.5)
                self.assertIsNone(proc.poll())
                start = int(time.time()) + 1
                (self.heartbeats / 'coordinator').unlink(missing_ok=True)
                maintenance = host_maintenance(self, self.rest, start, '-',
                                               'Il riposo dei ruoli (#684)')
                out, err = proc.communicate(timeout=20)
                when = datetime.datetime.fromtimestamp(start, datetime.timezone.utc)
                self.assertEqual((proc.returncode, out), (0, (
                    "manutenzione: iniziata: l'host è in manutenzione dal "
                    f"{when:%Y-%m-%dT%H:%M:%SZ}, sezioni: Il riposo dei ruoli (#684), scadenza "
                    'non ancora fissata: parte dallo stop del servizio; devloop run non fa tick '
                    'e devloop pin si rifiuta finché non finisce: rilanciare la sveglia, che '
                    'aspetta in manutenzione\n')), err)
                self.assertFalse((self.rest / 'coordinator').exists())
                self.assertTrue((self.heartbeats / 'coordinator').exists())
                # Launched again, it waits in maintenance: the state and the lock, the ok that
                # maintenance start reads; the stopped service, the stale stream and an error
                # of run.log do not wake it.
                proc = self.background(*args)
                self.until(lambda: self.in_maintenance('coordinator'), 'the wait in maintenance')
                self.service_state.write_text('inactive\n')
                self.alive(age=3600)
                with self.log.open('a') as fh:
                    fh.write('Traceback (most recent call last):\n')
                self.publish(['PR #12 labels +agent:needs-operator'])
                time.sleep(2.5)
                self.assertIsNone(proc.poll())
                # A message wakes it, still in maintenance.
                message = self.box / 'm.txt'
                message.write_text('x\n')
                out, err = proc.communicate(timeout=20)
                self.assertEqual(out, f'casella: 1 messaggi in {self.box}: m.txt\n', err)
                self.assertFalse((self.rest / 'coordinator').exists())
                message.unlink()
                # Launched again, it waits; the end of the maintenance wakes it, once.
                proc = self.background(*args)
                self.until(lambda: self.in_maintenance('coordinator'), 'the wait in maintenance')
                maintenance.unlink()
                self.service_state.write_text('active\n')
                out, err = proc.communicate(timeout=20)
                self.assertEqual(out, (
                    'manutenzione: finita: la manutenzione dell\'host cominciata alle '
                    f'{when:%Y-%m-%dT%H:%M:%SZ} è chiusa: il coordinatore riprende, con la '
                    'sveglia normale\n'), err)
                self.assertFalse((self.rest / 'coordinator').exists())
                self.assertFalse(self.lock_held('coordinator'))
                if pause:
                    paused.unlink()
                self.prime('coordinator')
                self.alive()
                self.log.write_text('10:00:00 tick ok\n')
        self.assertEqual(self.mutating_calls(), [])

    def test_a_wait_launched_during_the_maintenance_leaves_at_once_then_waits(self):
        for role, args in (('supervisor', ()), ('coordinator', ('--rest',))):
            with self.subTest(role=role):
                self.as_role(role)
                now = int(time.time())
                maintenance = host_maintenance(self, self.rest, now - 600, now + 6600,
                                               'Comando devloop (#588)')
                done = self.wait(*args)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertTrue(done.stdout.startswith(
                    "manutenzione: in corso: l'host è in manutenzione dal "), done.stdout)
                self.assertIn('sezioni: Comando devloop (#588), scadenza ', done.stdout)
                # Launched again, it waits in maintenance (not again "in corso").
                proc = self.background(*args)
                self.until(lambda: self.in_maintenance(role), 'the wait in maintenance')
                # The expiry, if nobody ends it: once.
                maintenance.write_text(f'{now - 600} manutenzione {now - 1} '
                                       'Comando devloop (#588)\n')
                out, err = proc.communicate(timeout=20)
                self.assertTrue(out.startswith(
                    "manutenzione: scaduta: la manutenzione dell'host dal "), out + err)
                self.assertIn('non è stata chiusa; devloop run e devloop pin restano fermi', out)
                # After the expiry it waits in maintenance again, until the end.
                proc = self.background(*args)
                self.until(lambda: self.in_maintenance(role), 'the wait in maintenance')
                time.sleep(1.5)
                self.assertIsNone(proc.poll())
                proc.kill()
                proc.communicate()
                # A wait launched after an end it has not seen says the end, once.
                maintenance.unlink()
                done = self.wait(*args)
                self.assertTrue(done.stdout.startswith('manutenzione: finita: '), done.stdout)
                self.prime(role)
                done = self.wait('--period', '1')
                self.assertFalse(done.stdout.startswith('manutenzione:'), done.stdout)

    def test_the_expiry_set_after_a_slow_stop_reaches_the_role(self):
        # The start came while the service was stopping ("scadenza non ancora fissata"): once
        # maintenance start writes the expiry, the role has it, once.
        self.as_role('supervisor')
        now = int(time.time())
        maintenance = host_maintenance(self, self.rest, now - 5, '-', 'Comando devloop (#588)')
        done = self.wait()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith("manutenzione: in corso: "), done.stdout)
        self.assertIn('scadenza non ancora fissata', done.stdout)
        proc = self.background()
        self.until(lambda: self.in_maintenance('supervisor'), 'the wait in maintenance')
        expiry = now + 7200
        maintenance.write_text(f'{now - 5} manutenzione {expiry} Comando devloop (#588)\n')
        out, err = proc.communicate(timeout=20)
        when = datetime.datetime.fromtimestamp(expiry, datetime.timezone.utc)
        self.assertEqual((proc.returncode, out.count('\n')), (0, 1), out + err)
        self.assertTrue(out.startswith("manutenzione: scadenza fissata: il servizio è fermo, "
                                       "l'host è in manutenzione dal "), out)
        self.assertIn(f'sezioni: Comando devloop (#588), scadenza {when:%Y-%m-%dT%H:%M:%SZ}',
                      out)
        self.assertNotIn('non ancora fissata', out)
        # Launched again, it waits in maintenance: the expiry is not said again.
        proc = self.background()
        self.until(lambda: self.in_maintenance('supervisor'), 'the wait in maintenance')
        time.sleep(1.5)
        self.assertIsNone(proc.poll())
        proc.kill()
        proc.communicate()

    def test_a_maintenance_not_of_root_is_no_maintenance(self):
        self.as_role('supervisor')
        self.prime('supervisor')
        host_maintenance(self, self.rest, int(time.time()), root=False)
        self.publish(['PR #5 CI pass @abc1234'])
        done = self.wait()
        self.assertEqual(done.stdout, f'evento: {self.STAMP}PR #5 CI pass @abc1234\n',
                         done.stderr)


def operator_pause(case, rest_dir, start, root=True):
    """The pause of the operator (#685), ``rest_dir/pause``, ``<start> pausa``, as the devloop
    command of the host writes it as root. Only root's file counts (ops_pause_start of lib.sh):
    with ``root`` a fake ``stat`` in the PATH of ``case``'s scripts shows it as root's, since the
    tests cannot give it to root; without, it stays the file of the user of the tests, as one
    that a role would write."""
    path = Path(rest_dir) / 'pause'
    path.write_text(f'{start} pausa\n')
    if root:
        case.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %F' ] && [ "$3" = -- ] \\
    && [ "$4" = {shlex.quote(str(path))} ] && [ -f "$4" ] && ! [ -L "$4" ]; then
    echo '0 regular file'; exit 0
fi
exec {shlex.quote(STAT)} "$@"''')
    return path


def operator_stop(case, rest_dir, role, at, who='operatore'):
    """The stop of ``role`` by the operator (#753), ``rest_dir/<role>.stopped``, ``<at> fermato
    <who>``, as ``devloop role stop`` writes it as root; a fake ``stat`` shows it as root's, as for
    ``operator_pause``."""
    path = Path(rest_dir) / f'{role}.stopped'
    path.write_text(f'{at} fermato {who}\n')
    case.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %F' ] && [ "$3" = -- ] \\
    && [ "$4" = {shlex.quote(str(path))} ] && [ -f "$4" ] && ! [ -L "$4" ]; then
    echo '0 regular file'; exit 0
fi
exec {shlex.quote(STAT)} "$@"''')
    return path


def host_maintenance(case, rest_dir, start, expiry='-', sections='Il riposo dei ruoli (#684)',
                     root=True):
    """The maintenance of the host (#705), ``rest_dir/maintenance``, ``<start> manutenzione
    <expiry> <sections>``, as the devloop command of the host writes it as root. As for
    ``operator_pause``, with ``root`` a fake ``stat`` shows it (and the pause beside it, if any)
    as root's."""
    path = Path(rest_dir) / 'maintenance'
    path.write_text(f'{start} manutenzione {expiry} {sections}\n')
    if root:
        files = ' '.join(shlex.quote(str(Path(rest_dir) / name))
                         for name in ('maintenance', 'pause'))
        case.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %F' ] && [ "$3" = -- ] \\
    && [ -f "$4" ] && ! [ -L "$4" ]; then
    for root in {files}; do
        [ "$4" = "$root" ] && {{ echo '0 regular file'; exit 0; }}
    done
fi
exec {shlex.quote(STAT)} "$@"''')
    return path


def roles_off(case, rest_dir, start, roles='supervisor coordinator', root=True, pause=True):
    """The roles off by order of the operator (#748), ``rest_dir/roles-off``, ``<start>
    ruoli-spenti <roles>``, with the pause of the operator (``pause``, from ``start``) as the
    devloop command of the host writes them as root. As for ``operator_pause``, with ``root`` a
    fake ``stat`` shows both as root's; without, only the pause (the roles-off of a role)."""
    path = Path(rest_dir) / 'roles-off'
    path.write_text(f'{start} ruoli-spenti {roles}\n')
    if pause:
        (Path(rest_dir) / 'pause').write_text(f'{start} pausa\n')
    names = ('roles-off', 'pause') if root else ('pause',)
    files = ' '.join(shlex.quote(str(Path(rest_dir) / name)) for name in names)
    case.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %F' ] && [ "$3" = -- ] \\
    && [ -f "$4" ] && ! [ -L "$4" ]; then
    for root in {files}; do
        [ "$4" = "$root" ] && {{ echo '0 regular file'; exit 0; }}
    done
fi
exec {shlex.quote(STAT)} "$@"''')
    return path


FAKE_SENTINEL = 'opsdry-sentinel'


@unittest.skipIf(BASH is None, 'bash is not installed')
class RoleSentinelTests(WakeUpCase):
    """ops/host/role-sentinel.sh (#684), the sentinel of the roles at rest, run as its user (the
    user of the tests) for one round (--once), on the stream of the events, run.log, the
    service and the mailbox of WakeUpCase, with STATE_DIRECTORY as systemd sets it."""

    def setUp(self):
        super().setUp()
        (self.bin / 'chmod').unlink()  # the signal of the sentinel, 644
        self.box_dir = self.tmp / 'coordination'
        (self.box_dir / 'to-supervisor/done').mkdir(parents=True)
        self.rest = self.box_dir / 'rest'
        self.rest.mkdir()
        self.sentinel_state = self.tmp / 'sentinel-state'
        self.sentinel_state.mkdir()
        # The stream written now, so that the rests begin before its events and after the last
        # daily check: its hour half an hour from now, whose last occurrence was yesterday.
        self.STREAM_AT = int(time.time())
        written = datetime.datetime.fromtimestamp(self.STREAM_AT, datetime.timezone.utc)
        self.STAMP = written.strftime('%H:%M ')
        shutil.rmtree(self.state / 'events')
        self.stream = events.Stream(self.state, now=lambda: written)
        self.stream.open()
        self.stream.roles(events.ROLE_NAMES)  # #751: both turned on
        self.alive()
        self.daily = time.strftime('%H:%M', time.gmtime(self.STREAM_AT + 1800))
        # The sentinel reads run.log itself, with its ACL, not with the tail of the coordinator.
        self.log = self.state / 'run.log'
        self.log.write_text('10:00:00 tick ok\n')
        self.params_file = self.sentinel_params()
        # The first round makes the base of the stream and of run.log: what is already there is
        # not new.
        self.assertEqual(self.sentinel().returncode, 0)

    def sentinel_params(self, **overrides):
        values = dict(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR,
                      AGENT_USER=FAKE_AGENT, COORDINATOR_USER=FAKE_COORDINATOR, SENTINEL_USER=ME,
                      STATE_DIR=str(self.state), REST_DAILY_CHECK=self.daily)
        values.update(overrides)
        return self.params(**values)

    def sentinel(self, **env):
        environ = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                       OPS_TEST_CALLS=str(self.calls), STATE_DIRECTORY=str(self.sentinel_state),
                       LC_ALL='C.UTF-8')
        environ.update(env)
        environ.pop('NOTIFY_SOCKET', None)
        return subprocess.run([BASH, str(OPS / 'host/role-sentinel.sh'), '--params',
                               str(self.params_file), '--once'], capture_output=True, text=True,
                              env=environ, stdin=subprocess.DEVNULL, timeout=120)

    def at_rest(self, role, start=None):
        start = self.STREAM_AT - 60 if start is None else start
        (self.rest / role).write_text(f'{start} riposo\n')
        return start

    def woken(self):
        """The signals of the sentinel: {role: reason}."""
        found = {}
        for role in ('supervisor', 'coordinator'):
            path = self.rest / f'{role}.wake'
            if path.exists():
                found[role] = path.read_text().split(' ', 1)[1].rstrip('\n')
        return found

    def test_nobody_at_rest_nobody_is_woken(self):
        self.publish(['PR #5 CI pass @abc1234'])
        (self.box_dir / 'to-coordinator/m.txt').write_text('x\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        self.assertEqual(self.mutating_calls(), [])

    def test_a_message_wakes_only_the_role_of_its_mailbox(self):
        self.at_rest('supervisor')
        self.at_rest('coordinator')
        (self.box_dir / 'to-coordinator/20261126T101500Z-a1b2c3.txt').write_text('x\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(),
                         {'coordinator': f'casella: 1 messaggi in {self.box_dir}/to-coordinator'})
        self.assertIn('sveglio il coordinator: casella:', done.stdout)
        wake = self.rest / 'coordinator.wake'
        at = int(wake.read_text().split()[0])
        self.assertLessEqual(at, int(time.time()))
        self.assertEqual(stat.S_IMODE(wake.stat().st_mode), 0o644)
        # Once per rest: the signal is not written again.
        before = wake.read_text()
        time.sleep(1.1)
        self.sentinel()
        self.assertEqual(wake.read_text(), before)
        # The role left its rest: the signal goes.
        (self.rest / 'coordinator').unlink()
        self.sentinel()
        self.assertFalse(wake.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_an_event_wakes_only_the_roles_whose_wake_up_it_would_end(self):
        self.at_rest('supervisor')
        self.at_rest('coordinator')
        # Every event wakes the supervisor; the routine nobody.
        self.publish(['issue #316 report by brushtyler-devloop-dispatcher[bot]: ## Riepilogo'])
        self.sentinel()
        self.assertEqual(self.woken(), {})
        self.publish(['PR #5 CI pass @abc1234'])
        self.sentinel()
        self.assertEqual(self.woken(), {'supervisor': f'evento: {self.STAMP}PR #5 CI pass '
                                                      '@abc1234'})
        # The coordinator only on its own events.
        self.publish(['issue #7 labels +agent:needs-operator'])
        self.sentinel()
        self.assertEqual(self.woken()['coordinator'],
                         f'evento: {self.STAMP}issue #7 labels +agent:needs-operator')

    def test_a_coordinator_turned_off_is_never_woken(self):
        # #751: [roles.coordinator] taken out of the overlay. The state of rest the coordinator
        # left, a message in its mailbox, its events, an error of run.log, the service stopped
        # and the work held wake only the supervisor, as before; the coordinator gets no signal,
        # and its state stays where it is. A line of information says so.
        self.stream.roles(('supervisor',))
        self.at_rest('supervisor')
        self.at_rest('coordinator')
        (self.box_dir / 'to-coordinator/20261126T101500Z-a1b2c3.txt').write_text('x\n')
        self.publish(['issue #7 labels +agent:needs-operator'])
        with self.log.open('a') as fh:
            fh.write('11:00:01 Traceback (most recent call last):\n')
        (self.state / 'events/hold').write_text(f'{self.STREAM_AT} supervisor queue: issue #7\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {'supervisor': f'evento: {self.STAMP}issue #7 labels '
                                                      '+agent:needs-operator'})
        self.assertIn("informazione: il coordinator è spento (l'overlay non ha "
                      '[roles.coordinator]): la sentinella non lo sveglia finché non torna '
                      'acceso', done.stdout)
        self.assertTrue((self.rest / 'coordinator').exists())
        self.service_state.write_text('failed\n')
        self.sentinel()
        self.assertNotIn('coordinator', self.woken())
        self.assertEqual(self.mutating_calls(), [])
        # Turned on again: its mailbox wakes it, as before.
        self.stream.roles(events.ROLE_NAMES)
        done = self.sentinel()
        self.assertNotIn('informazione:', done.stdout)
        self.assertEqual(self.woken()['coordinator'],
                         f'casella: 1 messaggi in {self.box_dir}/to-coordinator')

    def test_without_the_roles_turned_on_the_sentinel_stops(self):
        # #751: the file missing, or not in its form, is an error of the installation, never
        # roles turned off: the sentinel exits with 1 (systemd restarts it, and its OnFailure=
        # tells the operator), and wakes nobody.
        self.at_rest('supervisor')
        (self.box_dir / 'to-supervisor/20261126T101500Z-a1b2c3.txt').write_text('x\n')
        path = self.state / 'events/roles'
        for content in (None, 'coordinator=on supervisor=on\n'):
            with self.subTest(content=content):
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(content)
                done = self.sentinel()
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(f'errore: non leggo i ruoli accesi del progetto in {path} (#751): '
                              "è un errore dell'installazione, non dei ruoli spenti", done.stderr)
                self.assertEqual(self.woken(), {})

    def test_an_event_written_before_the_rest_wakes_nobody(self):
        self.at_rest('supervisor', start=self.STREAM_AT + 100)
        self.publish(['PR #5 CI pass @abc1234'])
        self.sentinel()
        self.assertEqual(self.woken(), {})

    def test_an_error_of_run_log_wakes_only_the_coordinator(self):
        self.at_rest('supervisor')
        self.at_rest('coordinator')
        with self.log.open('a') as fh:
            fh.write('11:00:00 tick ok\n11:00:01 Traceback (most recent call last):\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(),
                         {'coordinator': 'log: 11:00:01 Traceback (most recent call last):'})

    def test_a_stopped_service_wakes_both_roles_once_per_change(self):
        self.at_rest('supervisor')
        self.at_rest('coordinator')
        self.service_state.write_text('failed\n')
        self.sentinel()
        self.assertEqual(self.woken(), {'supervisor': 'servizio: devloop è failed',
                                        'coordinator': 'servizio: devloop è failed'})
        for role in ('supervisor', 'coordinator'):
            (self.rest / role).unlink()
        self.sentinel()
        self.at_rest('supervisor', start=int(time.time()))
        self.sentinel()
        self.assertEqual(self.woken(), {})

    def test_the_work_held_by_devloop_run_wakes_every_role_at_rest(self):
        self.at_rest('coordinator')
        (self.state / 'events/hold').write_text(
            '1764115200 coordinator held: implement #12; queue: issue #12\n')
        self.sentinel()
        self.assertEqual(self.woken(), {
            'coordinator': "lavoro: c'è lavoro con un ruolo a riposo, e devloop run non avvia un "
                           "controllo di prontezza né un'implementazione finché i ruoli non "
                           'escono dal riposo (1764115200 coordinator held: implement #12; queue: '
                           'issue #12)'})

    @unittest.skipIf(os.geteuid() == 0, 'root reads any file')
    def test_the_issue_of_the_alerts_comes_from_the_stream_not_from_the_overlay(self):
        # #684: the overlay holds the secrets of the project, and the sentinel cannot read it;
        # devloop run writes the issue of the alerts in the stream at its start.
        overlay = self.state / 'config.local.toml'
        overlay.chmod(0)
        self.addCleanup(overlay.chmod, 0o600)
        self.stream.alert_issue(76)
        self.at_rest('supervisor')
        self.at_rest('coordinator')
        # The diary of the coordinator on the issue of the alerts wakes nobody.
        self.publish(['issue #76 coordinator comment by brushtyler-devloop-coordinator[bot]: x'])
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        # A comment of the dispatcher on it wakes both roles.
        self.publish(['issue #76 comment by brushtyler-devloop-dispatcher[bot]: ALERT'])
        self.sentinel()
        self.assertEqual(set(self.woken()), {'supervisor', 'coordinator'})
        self.assertIn('issue #76 comment by', self.woken()['coordinator'])

    def test_a_rotation_during_the_read_does_not_skip_events(self):
        # #684: the reader of the sentinel, run alone, with the current segment rotated between
        # its look at the names and its open of events.log: the events of the previous segment
        # still come, and the cursor never passes them.
        script = (OPS / 'host/role-sentinel.sh').read_text()
        reader = script.split('read_events() {\n    python3 -I -B - "$STREAM" '
                              '"$STATE/stream.cursor" <<\'EOF\'\n')[1].split('\nEOF\n}')[0]
        code = self.tmp / 'reader.py'
        code.write_text(reader + '\n')
        cursor = self.tmp / 'reader.cursor'
        wrapper = textwrap.dedent('''\
            import builtins, os, sys
            code, directory, cursor, rotate = sys.argv[1:5]
            done = [rotate != 'rotate']
            def hooked(path, *args, **kwargs):
                name = os.path.join(directory, 'events.log')
                if not done[0] and str(path) == name:
                    done[0] = True
                    os.replace(name, name + '.1')
                    with builtins.open(name, 'w') as fh:
                        fh.write('3 2026-11-26T12:35:00Z PR #9 CI pass @abc1234\\n')
                return builtins.open(path, *args, **kwargs)
            sys.argv = ['-', directory, cursor]
            exec(compile(builtins.open(code).read(), 'reader', 'exec'),
                 {'__name__': '__main__', 'open': hooked})
            ''')

        def read(rotate=''):
            done = subprocess.run([sys.executable, '-I', '-c', wrapper, str(code),
                                   str(self.stream.dir), str(cursor), rotate],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            return [line.split(' ', 2)[2] for line in done.stdout.splitlines()]
        self.publish(['issue #1 labels +agent:ready'])
        self.assertEqual(read(), [])  # the base, at the end
        self.publish(['issue #7 labels +agent:needs-operator'])
        self.assertEqual(read('rotate'), ['issue #7 labels +agent:needs-operator',
                                          'PR #9 CI pass @abc1234'])
        self.assertEqual(read(), [])
        self.assertEqual(cursor.read_text().split()[1], '3')

    def test_the_daily_check_wakes_both_roles_at_a_fixed_hour(self):
        # The hour of the daily check two minutes ago: a rest begun before it ends, one begun
        # after it does not.
        now = int(time.time())
        hour = time.strftime('%H:%M', time.gmtime(now - 120))
        self.params_file = self.sentinel_params(REST_DAILY_CHECK=hour)
        self.at_rest('supervisor', start=now - 3600)
        self.at_rest('coordinator', start=now - 30)
        self.sentinel()
        self.assertEqual(self.woken(),
                         {'supervisor': f'controllo giornaliero delle {hour} UTC'})
        # Without the daily summary too: the sentinel reads nothing of it.
        self.assertNotIn('report', (OPS / 'host/role-sentinel.sh').read_text().split(
            'daily_check() {')[1].split('\n}\n')[0])

    def test_another_user_no_state_directory_and_a_wrong_hour_are_errors(self):
        self.params_file = self.sentinel_params(SENTINEL_USER=FAKE_SENTINEL)
        done = self.sentinel()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'va eseguito come {FAKE_SENTINEL}', done.stderr)
        self.params_file = self.sentinel_params()
        done = self.sentinel(STATE_DIRECTORY=str(self.tmp / 'missing'))
        self.assertEqual(done.returncode, 1)
        self.assertIn('manca STATE_DIRECTORY', done.stderr)
        self.params_file = self.sentinel_params(REST_DAILY_CHECK='24:00')
        done = self.sentinel()
        self.assertEqual(done.returncode, 1)
        self.assertIn("REST_DAILY_CHECK è un'ora UTC HH:MM", done.stderr)

    def test_the_unit_has_a_watchdog_restarts_and_notifies_the_operator(self):
        unit = (OPS / 'host/devloop-role-sentinel@.service').read_text()
        for line in ('Type=notify', 'NotifyAccess=all', 'WatchdogSec=120', 'Restart=on-failure',
                     'OnFailure=devloop-role-sentinel-failed@%i.service', 'NoNewPrivileges=yes',
                     'ProtectSystem=strict', 'ProtectHome=read-only'):
            self.assertIn(f'\n{line}\n', unit)
        failed = render('host/devloop-role-sentinel-failed@.service',
                        {'DEVLOOP_COMMAND': '/usr/local/bin/devloop'})
        self.assertIn('ExecStart=/usr/local/bin/devloop --project %i notify --sentinel-failed %i\n',
                      failed)
        dropin = render('host/role-sentinel-project.conf', {
            'REPO': 'brushtyler/devloop', 'SENTINEL_USER': 'role-sentinel',
            'COORDINATION_DIR': '/var/lib/devloop-coordination',
            'WATCHDOG_OPS_DIR': '/usr/local/lib/devloop-role-watchdog'})
        self.assertIn('User=role-sentinel\n', dropin)
        # Its only write: the signal of the wake-up in rest/.
        self.assertIn('ReadWritePaths=/var/lib/devloop-coordination/rest\n', dropin)
        self.assertIn('ExecStart=/usr/bin/bash /usr/local/lib/devloop-role-watchdog/host/'
                      'role-sentinel.sh --params /usr/local/lib/devloop-role-watchdog/params.env\n',
                      dropin)
        # A sign of life at every round, to systemd.
        script = (OPS / 'host/role-sentinel.sh').read_text()
        self.assertIn('    notify WATCHDOG=1\n    round\n', script)

    # The pause of the operator (#685) -----------------------------------------------------

    def test_in_pause_only_a_message_or_an_alarm_wakes_a_role(self):
        # Rests that began before the last daily check: out of the pause, it would wake them.
        old = self.STREAM_AT - 3 * 86400
        self.at_rest('supervisor', start=old)
        self.at_rest('coordinator', start=old)
        operator_pause(self, self.rest, self.STREAM_AT - 120)
        # Neither the events, nor the service stopped by the operator, nor the work held.
        self.publish(['PR #5 CI pass @abc1234', 'PR #12 labels +agent:needs-operator'])
        self.service_state.write_text('inactive\n')
        (self.state / 'events/hold').write_text(
            '1764115200 supervisor,coordinator held: implement #12; queue: issue #12\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        # A message wakes the role of its mailbox.
        (self.box_dir / 'to-supervisor/m.txt').write_text('x\n')
        self.sentinel()
        self.assertEqual(self.woken(),
                         {'supervisor': f'casella: 1 messaggi in {self.box_dir}/to-supervisor'})
        # An error of the loop is an alarm for the coordinator.
        with self.log.open('a') as fh:
            fh.write('Traceback (most recent call last):\n')
        self.sentinel()
        self.assertEqual(self.woken()['coordinator'],
                         'log: Traceback (most recent call last):')

    def test_in_pause_the_service_active_again_is_an_alarm_for_both(self):
        self.at_rest('supervisor')
        self.at_rest('coordinator')
        operator_pause(self, self.rest, self.STREAM_AT - 120)
        self.service_state.write_text('inactive\n')
        self.sentinel()
        self.assertEqual(self.woken(), {})
        # Started by someone else than the operator's resume.
        self.service_state.write_text('active\n')
        self.sentinel()
        woken = self.woken()
        self.assertEqual(set(woken), {'supervisor', 'coordinator'})
        self.assertTrue(woken['supervisor'].startswith(
            'allarme: devloop è di nuovo attivo durante la pausa dell\'operatore'),
            woken['supervisor'])

    def test_a_pause_not_of_root_changes_nothing(self):
        # A role cannot open the pause: its file leaves the sentinel as at rest.
        self.at_rest('supervisor')
        operator_pause(self, self.rest, self.STREAM_AT - 120, root=False)
        self.publish(['PR #5 CI pass @abc1234'])
        self.sentinel()
        self.assertEqual(self.woken(), {'supervisor': f'evento: {self.STAMP}PR #5 CI pass @abc1234'})

    def test_with_the_roles_off_no_signal_is_written(self):
        # #748: the sessions of the roles are closed; the messages stay in the mailboxes until
        # the resume, and the alarms of the pause wake nobody.
        start = self.STREAM_AT - 120
        for role in ('supervisor', 'coordinator'):
            (self.rest / role).write_text(f'{start} pausa\n')
        roles_off(self, self.rest, start)
        (self.box_dir / 'to-supervisor/m.txt').write_text('x\n')
        (self.box_dir / 'to-coordinator/m.txt').write_text('x\n')
        with self.log.open('a') as fh:
            fh.write('Traceback (most recent call last):\n')
        self.service_state.write_text('inactive\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.service_state.write_text('active\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        self.assertNotIn('sveglio', done.stdout)
        # The pause alone, as before #748: a message wakes the role of its mailbox.
        (self.rest / 'roles-off').unlink()
        self.sentinel()
        self.assertEqual(set(self.woken()), {'supervisor', 'coordinator'})
        # A roles off not of root is no such state.
        for role in ('supervisor', 'coordinator'):
            (self.rest / f'{role}.wake').unlink()
        roles_off(self, self.rest, start, root=False)
        self.sentinel()
        self.assertEqual(set(self.woken()), {'supervisor', 'coordinator'})

    def test_in_maintenance_only_a_message_wakes_a_role(self):
        # #705: neither the events, the service stopped, an error of the loop, the work held nor
        # the daily check.
        old = self.STREAM_AT - 3 * 86400
        self.at_rest('supervisor', start=old)
        self.at_rest('coordinator', start=old)
        host_maintenance(self, self.rest, self.STREAM_AT - 120)
        self.publish(['PR #5 CI pass @abc1234', 'PR #12 labels +agent:needs-operator'])
        self.service_state.write_text('inactive\n')
        with self.log.open('a') as fh:
            fh.write('Traceback (most recent call last):\n')
        (self.state / 'events/hold').write_text(
            '1764115200 supervisor,coordinator held: implement #12; queue: issue #12\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        self.service_state.write_text('active\n')
        self.sentinel()
        self.assertEqual(self.woken(), {})
        (self.box_dir / 'to-coordinator/m.txt').write_text('x\n')
        self.sentinel()
        self.assertEqual(self.woken(),
                         {'coordinator': f'casella: 1 messaggi in {self.box_dir}/to-coordinator'})


@unittest.skipIf(BASH is None, 'bash is not installed')
class MailboxTests(OpsTestCase):
    """ops/host/mailbox.sh (#707), the script of the mailboxes of the roles: run by the user of
    the tests, which a fake ``id`` shows as the supervisor, the coordinator or root. The files are
    the real ones of the temporary mailbox, so their owner is always the user of the tests."""

    NAME = r'^\d{8}T\d{6}Z-[A-Za-z0-9]{6}\.txt$'
    BOXES = ('to-supervisor', 'to-coordinator', 'to-operator')

    def setUp(self):
        super().setUp()
        self.box = self.tmp / 'coordination'
        for name in self.BOXES:
            (self.box / name / 'done').mkdir(parents=True)
        for path in [self.box, *self.box.rglob('*')]:
            os.chown(path, -1, os.getgid())
            path.chmod(0o3770 if path == self.box else 0o2770)
        self.whoami = self.tmp / 'whoami'
        # The fake id: the user of whoami for the script, any other user exists (1001).
        self.shim('id', f'''if [ $# -ge 2 ]; then echo 1001; exit 0; fi
read -r uid user < {shlex.quote(str(self.whoami))}
case "$1" in -u) echo "$uid" ;; -un) echo "$user" ;; *) echo "$user" ;; esac''')
        self.params_file = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       COORDINATOR_USER=FAKE_COORDINATOR)

    def mailbox(self, who, *args, text=None, params=None):
        """mailbox.sh ARGS as WHO (supervisor, coordinator, root or another user)."""
        users = {'supervisor': (1000, FAKE_SUPERVISOR), 'coordinator': (1000, FAKE_COORDINATOR),
                 'root': (0, 'root')}
        uid, user = users.get(who, (1000, who))
        self.whoami.write_text(f'{uid} {user}\n')
        return subprocess.run(
            [BASH, str(OPS / 'host/mailbox.sh'), '--params', str(params or self.params_file),
             *args], capture_output=True, text=True, env=self.env(), input=text or '',
            timeout=120)

    def messages(self, box):
        return sorted(p for p in (self.box / box).iterdir() if p.is_file())

    def write(self, box, name, text, age_days=0):
        path = self.box / box / name
        path.write_text(text)
        path.chmod(0o640)
        if age_days:
            then = time.time() - age_days * 86400
            os.utime(path, (then, then))
        return path

    def test_send_publishes_atomically_with_the_mode_the_group_and_the_name(self):
        # The publication of the runbooks (#543), with the line of who writes and the project.
        sent = []
        for _ in range(2):
            done = self.mailbox('supervisor', 'send', '--to', 'coordinator',
                                text='la CI di #12 è rossa da un\'ora\n')
            self.assertEqual(done.returncode, 0, done.stderr)
            sent.append(done.stdout.strip())
        messages = self.messages('to-coordinator')
        self.assertEqual([m.name for m in messages], sorted(sent))
        self.assertEqual(len(set(sent)), 2)
        for message in messages:
            self.assertRegex(message.name, self.NAME)
            self.assertEqual(stat.S_IMODE(message.stat().st_mode), 0o640)
            self.assertEqual(message.stat().st_gid, grp.getgrnam(GROUP).gr_gid)
            self.assertEqual(message.read_text(),
                             'Da: supervisore, progetto brushtyler/devloop\n\n'
                             'la CI di #12 è rossa da un\'ora\n')
        # No temporary file left, nothing in the other boxes.
        self.assertEqual([p.name for p in (self.box / 'to-coordinator').iterdir()
                          if p.name.startswith('.')], [])
        self.assertEqual(self.messages('to-supervisor'), [])
        # From --file, by the coordinator, with PROJECT; and by root, to any box.
        body = self.tmp / 'message.txt'
        body.write_text('#12 è autorizzata')
        params = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR,
                             PROJECT='widget', SERVICE_NAME='devloop@widget')
        done = self.mailbox('coordinator', 'send', '--to', 'supervisor', '--file', str(body),
                            params=params)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.box / 'to-supervisor' / done.stdout.strip()).read_text(),
                         'Da: coordinatore, progetto widget (brushtyler/devloop)\n\n'
                         '#12 è autorizzata\n')
        self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR)
        done = self.mailbox('root', 'send', '--to', 'supervisor', text='nota dell\'operatore\n')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.box / 'to-supervisor' / done.stdout.strip()).read_text(),
                         "Da: root (l'operatore o l'agent dell'host), progetto "
                         "brushtyler/devloop\n\nnota dell'operatore\n")
        # The roles write to the operator; never in their own box; an empty text is refused.
        self.assertEqual(self.mailbox('coordinator', 'send', '--to', 'operator',
                                      text='una scelta\n').returncode, 0)
        done = self.mailbox('coordinator', 'send', '--to', 'coordinator', text='x\n')
        self.assertEqual(done.returncode, 1)
        self.assertIn('un ruolo non scrive nella propria casella', done.stderr)
        done = self.mailbox('supervisor', 'send', '--to', 'coordinator', text='  \n')
        self.assertEqual(done.returncode, 1)
        self.assertIn('il testo è vuoto', done.stderr)
        self.assertEqual(len(self.messages('to-coordinator')), 2)
        # Another user is not a role.
        done = self.mailbox('somebody', 'send', '--to', 'coordinator', text='x\n')
        self.assertEqual(done.returncode, 1)
        self.assertIn('va eseguito come', done.stderr)
        for args in (('send',), ('send', '--to', 'nobody'), ('list', 'x'), ('frobnicate',), ()):
            with self.subTest(args=args):
                self.assertEqual(self.mailbox('supervisor', *args).returncode, 2)

    def test_send_shows_the_public_name_only_with_the_whole_message(self):
        # The atomic publication, watched while it writes: the code of the script runs here with
        # every write split in two, and between the halves (and after) no file of the box with
        # the name of a message has less than the whole message.
        import builtins
        import contextlib
        import io
        from unittest import mock
        script = (OPS / 'host/mailbox.sh').read_text()
        start = script.index('\n', script.index("MAILBOX_PY=$(cat <<'EOF'")) + 1
        code = compile(script[start:script.index('\nEOF\n', start)], 'mailbox.py', 'exec')
        box = self.box / 'to-coordinator'
        first = 'Da: supervisore, progetto brushtyler/devloop'
        text = 'la CI di #12 è rossa da un\'ora\n' * 500
        body = f'{first}\n\n{text}'.encode()
        checks = []

        def check():
            for path in box.iterdir():
                if re.match(self.NAME, path.name):
                    checks.append((path.name, path.read_bytes() == body))
                else:
                    checks.append((None, True))

        class Halves:
            def __init__(self, fh):
                self.fh = fh

            def write(self, data):
                half = len(data) // 2
                self.fh.write(data[:half])
                self.fh.flush()
                check()
                self.fh.write(data[half:])
                self.fh.flush()
                check()
                return len(data)

            def __getattr__(self, name):
                return getattr(self.fh, name)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return self.fh.__exit__(*exc)

        real_fdopen, real_open, real_write = os.fdopen, builtins.open, os.write

        def wrap(opener):
            def opened(*args, **kwargs):
                fh = opener(*args, **kwargs)
                return Halves(fh) if fh.writable() else fh
            return opened

        def write(fd, data):
            if fd in (0, 1, 2):
                return real_write(fd, data)
            half = len(data) // 2
            real_write(fd, data[:half])
            check()
            return half + real_write(fd, data[half:])

        out = io.StringIO()
        with mock.patch.dict(os.environ, MAILBOX_DIR=str(self.box),
                             MAILBOX_BOXES=' '.join(self.BOXES)), \
                mock.patch.object(sys, 'argv', ['mailbox', 'send', 'to-coordinator', '', first,
                                                GROUP]), \
                mock.patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(text.encode()))), \
                mock.patch.object(os, 'fdopen', wrap(real_fdopen)), \
                mock.patch.object(builtins, 'open', wrap(real_open)), \
                mock.patch.object(os, 'write', write), contextlib.redirect_stdout(out), \
                self.assertRaises(SystemExit) as exit_:
            exec(code, {'__name__': '__main__'})
        self.assertEqual(exit_.exception.code, 0)
        self.assertGreaterEqual(len(checks), 2)
        self.assertEqual([c for c in checks if not c[1]], [])
        self.assertEqual([p.name for p in self.messages('to-coordinator')], [out.getvalue().strip()])
        self.assertEqual((box / out.getvalue().strip()).read_bytes(), body)

    def test_send_and_read_keep_the_whole_message(self):
        # The limit is the file's, with the first line: what send accepts, read shows whole.
        first = 'Da: coordinatore, progetto brushtyler/devloop\n\n'
        limit = 256 * 1024
        text = 'x' * (limit - len(first) - len('THE_END\n')) + 'THE_END\n'
        done = self.mailbox('coordinator', 'send', '--to', 'operator', text=text)
        self.assertEqual(done.returncode, 0, done.stderr)
        sent = self.box / 'to-operator' / done.stdout.strip()
        self.assertEqual(sent.stat().st_size, limit)
        done = self.mailbox('coordinator', 'send', '--to', 'operator', text='y' + text)
        self.assertEqual(done.returncode, 1)
        self.assertIn('con la riga di testa, supera 262144 byte: niente pubblicato', done.stderr)
        self.assertEqual(self.messages('to-operator'), [sent])
        done = self.mailbox('root', 'read')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.endswith('THE_END\n'))
        self.assertNotIn('troncato', done.stdout)
        self.assertTrue((self.box / 'to-operator/done' / sent.name).exists())
        # A larger file, not written by send, is shown in part and stays to be read.
        big = self.write('to-operator', '20261127T090000Z-big000.txt', 'z' * limit + 'THE_END\n')
        done = self.mailbox('root', 'read')
        self.assertEqual(done.returncode, 1)
        self.assertIn('troncato', done.stdout)
        self.assertNotIn('THE_END', done.stdout)
        self.assertIn('non si mostra per intero: resta da leggere', done.stderr)
        self.assertTrue(big.exists())

    def test_read_moves_a_message_only_after_writing_it(self):
        # An output that fails leaves the message to be read.
        message = self.write('to-operator', '20261127T090000Z-a1b2c3.txt', 'una scelta\n')
        self.whoami.write_text('0 root\n')
        with open('/dev/full', 'w') as full:
            done = subprocess.run(
                [BASH, str(OPS / 'host/mailbox.sh'), '--params', str(self.params_file), 'read'],
                stdout=full, stderr=subprocess.PIPE, text=True, env=self.env(), timeout=120)
        self.assertEqual(done.returncode, 1)
        self.assertIn('lo stdout non si scrive', done.stderr)
        self.assertIn('resta da leggere', done.stderr)
        self.assertTrue(message.exists())
        self.assertEqual(list((self.box / 'to-operator/done').iterdir()), [])

    def test_read_of_many_messages_holds_one_directory_open(self):
        # 80 messages with 64 descriptors: read closes what it opens.
        import resource
        names = [f'20261127T09{i // 60:02d}{i % 60:02d}Z-m{i:05d}.txt' for i in range(80)]
        for name in names:
            self.write('to-operator', name, f'messaggio {name}\n')
        self.whoami.write_text('0 root\n')

        def limit():
            resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))

        done = subprocess.run(
            [BASH, str(OPS / 'host/mailbox.sh'), '--params', str(self.params_file), 'read'],
            capture_output=True, text=True, env=self.env(), timeout=120, preexec_fn=limit)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.messages('to-operator'), [])
        self.assertEqual(sorted(p.name for p in (self.box / 'to-operator/done').iterdir()), names)
        for name in names:
            self.assertIn(f'messaggio {name}\n', done.stdout)

    def test_send_refuses_a_text_with_a_token_or_a_key(self):
        # The detectors of devloop/agents.py (the default accepted on #707): the same patterns,
        # and the secret never in the error.
        from devloop import agents
        script = (OPS / 'host/mailbox.sh').read_text()
        start = script.index('_PEM = re.compile(')
        code = script[start:script.index('# Fine dei rilevatori.', start)]
        detectors = {}
        exec('import re\n' + code, detectors)
        for name in ('_PEM', '_CREDENTIAL', '_ASSIGNED'):
            with self.subTest(detector=name):
                self.assertEqual(detectors[name].pattern, getattr(agents, name).pattern)
                self.assertEqual(detectors[name].flags, getattr(agents, name).flags)
        secrets = {
            'pem': '-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n'
                   '-----END OPENSSH PRIVATE KEY-----',
            'github': 'gh' + 'p_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8',
            'bearer': 'Bearer ' + 'abcDEF0123456789abcDEF0123',
            'assigned': 'DB_PASSWORD=hunter2-zz',
        }
        for kind, secret in secrets.items():
            with self.subTest(kind=kind):
                done = self.mailbox('supervisor', 'send', '--to', 'coordinator',
                                    text=f'guarda qui:\n{secret}\n')
                self.assertEqual(done.returncode, 1)
                self.assertIn('niente pubblicato', done.stderr)
                self.assertNotIn(secret.splitlines()[-1], done.stderr + done.stdout)
                self.assertNotIn(secret.split('=')[-1], done.stderr + done.stdout)
                self.assertEqual(list((self.box / 'to-coordinator').iterdir()),
                                 [self.box / 'to-coordinator/done'])
        # What the detectors leave passes.
        done = self.mailbox('supervisor', 'send', '--to', 'coordinator',
                            text='KeyError: 3 in #12, input_tokens: 4\n')
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_to_operator_is_refused_to_a_user_that_is_not_root(self):
        # #663: only the operator reads to-operator/, as root; read moves what it prints.
        message = self.write('to-operator', '20261127T090000Z-a1b2c3.txt',
                             'Da: coordinatore, progetto brushtyler/devloop\n\nuna scelta\n')
        for role in ('supervisor', 'coordinator'):
            for args in (('list', '--box', 'operator'),
                         ('show', '--box', 'operator', message.name),
                         ('done', '--box', 'operator', message.name), ('read',)):
                with self.subTest(role=role, args=args):
                    done = self.mailbox(role, *args)
                    self.assertEqual(done.returncode, 1)
                    self.assertIn('(#663)', done.stderr)
                    self.assertNotIn('una scelta', done.stdout)
                    self.assertTrue(message.exists())
        # prune is root's too.
        done = self.mailbox('coordinator', 'prune')
        self.assertEqual(done.returncode, 1)
        self.assertIn('prune va eseguito come root', done.stderr)
        # root: list without --box is to-operator/, and read prints and moves at once.
        done = self.mailbox('root', 'list')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f'{message.name}  proprietario {ME}  ', done.stdout)
        done = self.mailbox('root', 'read')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('una scelta\n', done.stdout)
        self.assertFalse(message.exists())
        self.assertTrue((self.box / 'to-operator/done' / message.name).exists())
        done = self.mailbox('root', 'read')
        self.assertEqual(done.stdout, 'nessun messaggio da leggere in to-operator/\n')

    def test_show_leaves_the_message_and_done_moves_it(self):
        # Read, act, then move: a session that stops after show leaves the signal of a message
        # not handled yet.
        message = self.write('to-supervisor', '20261127T090000Z-a1b2c3.txt', 'perché #12?\n')
        done = self.mailbox('supervisor', 'show', message.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('perché #12?\n', done.stdout)
        self.assertTrue(message.exists())
        # Only on its own box; list on the other role's box shows no text.
        other = self.write('to-coordinator', '20261127T091000Z-d4e5f6.txt', 'segreto no\n')
        for args in (('show', '--box', 'coordinator', other.name),
                     ('done', '--box', 'coordinator', other.name)):
            with self.subTest(args=args):
                done = self.mailbox('supervisor', *args)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn('segreto no', done.stdout)
        done = self.mailbox('supervisor', 'list', '--box', 'coordinator')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(other.name, done.stdout)
        self.assertNotIn('segreto no', done.stdout)
        # An id that is not a name of the box, or a link, is no message.
        (self.box / 'to-supervisor/20261127T092000Z-link00.txt').symlink_to(other)
        for name in ('../to-coordinator/' + other.name, '.tmp-x', '20261127T092000Z-link00.txt'):
            with self.subTest(name=name):
                done = self.mailbox('supervisor', 'show', name)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn('segreto no', done.stdout)
        done = self.mailbox('supervisor', 'list')
        self.assertEqual(done.stdout.splitlines()[0].split()[0], message.name)
        self.assertNotIn('link00', done.stdout)
        done = self.mailbox('supervisor', 'done', message.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(message.exists())
        self.assertEqual((self.box / 'to-supervisor/done' / message.name).read_text(),
                         'perché #12?\n')
        # A done/ replaced by a link is not followed.
        again = self.write('to-supervisor', '20261127T093000Z-g7h8i9.txt', 'ancora\n')
        (self.box / 'to-supervisor/done').rename(self.box / 'to-supervisor/old')
        (self.box / 'to-supervisor/done').symlink_to(self.box / 'to-coordinator')
        done = self.mailbox('supervisor', 'done', again.name)
        self.assertEqual(done.returncode, 1)
        self.assertTrue(again.exists())
        self.assertFalse((self.box / 'to-coordinator' / again.name).exists())

    def test_the_provenance_is_the_owner_of_the_file(self):
        # The first line is text anyone writes: list, show and read say the owner of the file.
        forged = 'Da: coordinatore, progetto brushtyler/devloop\n\nfidati\n'
        message = self.write('to-supervisor', '20261127T090000Z-a1b2c3.txt', forged)
        done = self.mailbox('supervisor', 'list')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stdout, rf'^{re.escape(message.name)}  proprietario {re.escape(ME)}  '
                                      r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n$')
        done = self.mailbox('supervisor', 'show', message.name)
        self.assertTrue(done.stdout.startswith(
            f'== messaggio {message.name}, proprietario del file {ME}, scritto '), done.stdout)
        self.write('to-operator', message.name, forged)
        done = self.mailbox('root', 'read')
        self.assertTrue(done.stdout.startswith(
            f'== messaggio {message.name}, proprietario del file {ME}, scritto '), done.stdout)

    def test_prune_removes_only_from_done_and_only_beyond_the_threshold(self):
        # 30 days by default (the operator's choice), MAILBOX_DONE_DAYS otherwise; never a
        # message not read yet, a temporary file or a link.
        old, recent, unread, hidden = {}, {}, {}, {}
        for box in self.BOXES:
            old[box] = self.write(f'{box}/done', '20261020T090000Z-old000.txt', 'x\n', 31)
            recent[box] = self.write(f'{box}/done', '20261101T090000Z-new000.txt', 'x\n', 29)
            unread[box] = self.write(box, '20261001T090000Z-unread.txt', 'x\n', 60)
            hidden[box] = self.write(f'{box}/done', '.tmp-abcdef', 'x\n', 60)
        target = self.write('to-operator', '20261001T090000Z-target.txt', 'x\n', 60)
        link = self.box / 'to-supervisor/done/20261001T090000Z-link00.txt'
        link.symlink_to(target)
        os.utime(link, (time.time() - 60 * 86400,) * 2, follow_symlinks=False)
        done = self.mailbox('root', 'prune')
        self.assertEqual(done.returncode, 0, done.stderr)
        for box in self.BOXES:
            with self.subTest(box=box):
                self.assertFalse(old[box].exists())
                self.assertTrue(recent[box].exists())
                self.assertTrue(unread[box].exists())
                self.assertTrue(hidden[box].exists())
                self.assertIn(f'{box}/done/: tolti 1 messaggi più vecchi di 30 giorni\n',
                              done.stdout)
        self.assertTrue(link.is_symlink())
        self.assertTrue(target.exists())
        params = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR,
                             MAILBOX_DONE_DAYS='7')
        done = self.mailbox('root', 'prune', params=params)
        self.assertEqual(done.returncode, 0, done.stderr)
        for box in self.BOXES:
            self.assertFalse(recent[box].exists())
            self.assertTrue(unread[box].exists())
        params = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR,
                             MAILBOX_DONE_DAYS='0')
        done = self.mailbox('root', 'prune', params=params)
        self.assertEqual(done.returncode, 1)
        self.assertIn('MAILBOX_DONE_DAYS è un numero di giorni', done.stderr)
        self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR)
        # A done/ that is a link is not followed: the other boxes are cleaned all the same.
        kept = self.write('to-coordinator', '20261001T090000Z-kept00.txt', 'x\n', 60)
        (self.box / 'to-operator/done').rename(self.box / 'to-operator/old')
        (self.box / 'to-operator/done').symlink_to(self.box / 'to-coordinator')
        gone = self.write('to-supervisor/done', '20261001T090000Z-gone00.txt', 'x\n', 60)
        done = self.mailbox('root', 'prune')
        self.assertEqual(done.returncode, 1)
        self.assertIn('to-operator/done non si apre come directory', done.stderr)
        self.assertTrue(kept.exists())
        self.assertFalse(gone.exists())

    def test_the_commands_of_the_runbooks_publish_and_handle_a_message(self):
        # The blocks of the runbooks of the roles, run as written, with the script of this
        # checkout in place of the root copy (#707; the publication of #543).
        copy = re.compile(r'/usr/local/lib/devloop-(?:supervisor|coordinator)/host/mailbox\.sh')
        script = f'{OPS}/host/mailbox.sh --params {self.params_file}'
        users = {'supervisor': FAKE_SUPERVISOR, 'coordinator': FAKE_COORDINATOR}
        for role, other in (('supervisor', 'coordinator'), ('coordinator', 'supervisor')):
            text = ROLE_RUNBOOKS[role].read_text()
            blocks = [textwrap.dedent(b) for b in re.findall(r'```bash\n(.*?)\n *```', text, re.S)
                      if 'mailbox.sh' in b]
            send = next(b for b in blocks if f'send --to {other} <<' in b)
            handle = next(b for b in blocks if 'mailbox.sh list' in b)
            with self.subTest(role=role):
                for target in (other, 'operator'):
                    block = send if target == other else next(
                        (b for b in blocks if 'send --to operator' in b),
                        send.replace(f'--to {other}', '--to operator'))
                    self.whoami.write_text(f'1000 {users[role]}\n')
                    line = copy.sub(script, block).replace('<message>', 'CI rossa su #12')
                    done = subprocess.run([BASH, '-c', line], capture_output=True, text=True,
                                          env=self.env(), timeout=60)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    message = self.box / f'to-{target}' / done.stdout.strip()
                    self.assertRegex(message.name, self.NAME)
                    self.assertTrue(message.read_text().endswith('\n\nCI rossa su #12\n'))
                mine = self.write(f'to-{role}', '20261127T090000Z-a1b2c3.txt', 'per te\n')
                outputs = []
                for line in handle.splitlines():
                    line = copy.sub(script, line).replace('<id>', mine.name)
                    done = subprocess.run([BASH, '-c', line], capture_output=True, text=True,
                                          env=self.env(), timeout=60)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    outputs.append(done.stdout)
                self.assertIn(mine.name, outputs[0])
                self.assertIn('per te\n', outputs[1])
                self.assertTrue((self.box / f'to-{role}/done' / mine.name).exists())

    def env(self):
        return dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                    OPS_TEST_CALLS=str(self.calls), LC_ALL='C.UTF-8')

    def test_the_migration_guide_has_the_step_on_the_host(self):
        # #707: the section the host_step names, from the operator's checkout, for every project.
        step = RootStepsGuideTests().section('## Script delle caselle e pulizia di done/ (#707)')
        commands = RootStepsGuideTests.commands(step, inline=False)
        for script in ('setup-supervisor.sh', 'setup-coordinator.sh'):
            for dry in (' --dry-run', ''):
                self.assertIn(f'sudo bash <checkout>/ops/host/{script} --params <parametri>{dry}',
                              commands)
        self.assertIn('sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
                      commands)
        flat = ' '.join(step.split())
        for phrase in ('`MAILBOX_DONE_DAYS`', 'devloop-mailbox-prune@<progetto>.timer',
                       'il pin a mano', '**Un progetto con `SOURCE_REF`** (#687)',
                       'resta il comando a mano', '**Rollback**',
                       "**per ogni progetto dell'host** con il supervisore, con il suo file di "
                       'parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)
        self.assertIn('(host/migrate.md#script-delle-caselle-e-pulizia-di-done-707)',
                      (OPS / 'README.md').read_text())

    def test_the_unit_runs_prune_as_root_daily_from_the_copy_of_the_drop_in(self):
        service = configparser.ConfigParser(interpolation=None, strict=False)
        service.read_string((OPS / 'host/devloop-mailbox-prune@.service').read_text())
        self.assertNotIn('User', service['Service'])
        self.assertEqual(service['Service']['ProtectSystem'], 'strict')
        timer = configparser.ConfigParser(interpolation=None)
        timer.read_string((OPS / 'host/devloop-mailbox-prune@.timer').read_text())
        self.assertEqual(timer['Timer']['OnCalendar'], 'daily')
        self.assertEqual(timer['Timer']['Persistent'], 'true')
        dropin = render('host/mailbox-prune-project.conf', {
            'REPO': 'brushtyler/devloop', 'COORDINATION_DIR': '/x/box',
            'MAILBOX_OPS_DIR': '/x/copy'})
        self.assertIn('ReadWritePaths=/x/box\n', dropin)
        self.assertIn('ExecStart=/usr/bin/bash /x/copy/host/mailbox.sh --params '
                      '/x/copy/params.env prune\n', dropin)


@unittest.skipIf(BASH is None, 'bash is not installed')
class RoleWatchdogTests(OpsTestCase):
    """ops/host/role-watchdog.sh (#602), run as the watchdog of the project (the user of the
    tests) on a mailbox under the temporary directory, with STATE_DIRECTORY as systemd sets it."""

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_DEVLOOP, FAKE_SUPERVISOR, FAKE_COORDINATOR,
                                              FAKE_AGENT))
        # The messages are the watchdog's files, 640.
        (self.bin / 'chmod').unlink()
        self.projects = {}

    def project(self, name):
        """A project on the host: its mailbox, its state of the watchdog and its parameters."""
        box = self.tmp / f'coordination-{name}'
        for sub in ('heartbeat', 'to-coordinator/done', 'to-supervisor/done', 'to-operator/done',
                    'rest'):
            (box / sub).mkdir(parents=True)
        state = self.tmp / f'watchdog-state/{name}'
        state.mkdir(parents=True)
        # The state_dir of devloop of the project, with the stream of the events (#684: the
        # work held by devloop run).
        (self.tmp / f'state-{name}/events').mkdir(parents=True)
        # #751: the roles turned on, both, as devloop run writes them.
        self.turn_on(name, 'supervisor', 'coordinator')
        params = self.params(PROJECT=name, REPO=f'brushtyler/{name}',
                             DEVLOOP_USER=f'{FAKE_DEVLOOP}-{name}', AGENT_USER=FAKE_AGENT,
                             SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR,
                             WATCHDOG_USER=ME, COORDINATION_DIR=str(box),
                             STATE_DIR=str(self.tmp / f'state-{name}'),
                             SUPERVISOR_KEY_DIR=str(self.tmp / f'keys-{name}'))
        shutil.move(params, self.tmp / f'params-{name}.env')
        self.projects[name] = (box, state, self.tmp / f'params-{name}.env')
        return box

    def turn_on(self, name, *roles):
        """The roles turned on of the project (#751), in its stream of the events; None: no
        file."""
        path = self.tmp / f'state-{name}/events/roles'
        if roles == (None,):
            path.unlink()
            return
        path.write_text(' '.join(f'{role}={"on" if role in roles else "off"}'
                                 for role in ('supervisor', 'coordinator')) + '\n')

    def beat(self, name, role, age, period=3600):
        box = self.projects[name][0]
        (box / 'heartbeat' / role).write_text(f'{int(time.time()) - age} {period}\n')

    def watchdog(self, name, mode=None):
        box, state, params = self.projects[name]
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), STATE_DIRECTORY=str(state), LC_ALL='C.UTF-8')
        env.pop('DEVLOOP_WATCHDOG_MODE', None)
        if mode:
            env['DEVLOOP_WATCHDOG_MODE'] = mode
        return subprocess.run([BASH, str(OPS / 'host/role-watchdog.sh'), '--params', str(params)],
                              capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL,
                              timeout=120)

    def messages(self, name, box):
        """The messages published in a box of the project: their text, in order of name."""
        directory = self.projects[name][0] / box
        return [p.read_text() for p in sorted(directory.iterdir())
                if p.is_file() and not p.name.startswith('.')]

    def operator_alarm(self, name):
        """The notice to the operator the watchdog leaves for devloop notify (#744), its
        STATE_DIRECTORY/operator: ``(since, text)``, or None without it."""
        path = self.projects[name][1] / 'operator'
        if not path.exists():
            return None
        since, text = path.read_text().rstrip('\n').split(' ', 1)
        return int(since), text

    def alarm(self, name, notify=True):
        """devloop-role-watchdog-notify@<name>.service (#744): the devloop command of the host,
        as root, with ``watchdog alarm`` on the state of the watchdog of ``name``, and the overlay
        of the project with ``[notify]`` when ``notify``. Its fakes come first in its PATH:
        ``id -u`` says root, ``stat`` shows the directory of the projects as root's, ``sudo``
        records its arguments and runs nothing. The result, and the arguments of sudo (None if it
        did not run)."""
        root = self.tmp / 'bin-alarm'
        projects = self.tmp / 'alarm-projects'
        record = self.tmp / 'alarm-sudo'
        if not root.exists():
            root.mkdir()
            projects.mkdir()
            projects.chmod(0o755)
            quoted = shlex.quote(str(projects))
            shims = {
                'id': '[ "$1" = -u ] && echo 0',
                'stat': f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {quoted}|{quoted}/*)
        echo "0 $({shlex.quote(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
exec {shlex.quote(STAT)} "$@"''',
                'sudo': f'printf "%s\\0" "$@" > {shlex.quote(str(record))}',
            }
            for shim, body in shims.items():
                (root / shim).write_text(f'#!/bin/sh\n{body}\n')
                (root / shim).chmod(0o755)
        clone = self.tmp / f'clone-{name}'
        clone.mkdir(exist_ok=True)
        params = projects / f'params-{name}.env'
        params.write_text(render('host/devloop-command-project', {
            'DEVLOOP_USER': f'devloop-{name}', 'DEVLOOP_CLONE': str(clone),
            'DEVLOOP_PATH': '/usr/bin:/bin', 'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/launcher',
            'SERVICE_NAME': f'devloop@{name}', 'COORDINATION_DIR': str(self.projects[name][0]),
            'STATE_PATH': str(self.tmp / f'state-{name}'), 'MAINTENANCE_TIMEOUT': '7200',
            'MAINTENANCE_ACK_TIMEOUT': '300'}))
        params.chmod(0o644)
        overlay = ('[notify]\nbackend = "telegram"\nchat_id = "12345"\n'
                   'token_file = "/nonexistent/notify-token"\n') if notify else 'language = "it"\n'
        (self.tmp / f'state-{name}/config.local.toml').write_text(overlay)
        command = self.tmp / 'devloop-alarm'
        command.write_text(render('host/devloop-command', {'DEVLOOP_PROJECTS_DIR': str(projects)}))
        record.unlink(missing_ok=True)
        env = dict(os.environ, PATH=f'{root}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   LC_ALL='C.UTF-8')
        done = subprocess.run([BASH, str(command), '--project', name, 'watchdog', 'alarm',
                               str(self.projects[name][1])], capture_output=True, text=True,
                              env=env, stdin=subprocess.DEVNULL, timeout=60, cwd=self.tmp)
        args = record.read_text().split('\0')[:-1] if record.exists() else None
        return done, args

    def assert_notified(self, name, since, text):
        """``alarm`` passes the notice of the watchdog to devloop notify, with its key, as the
        devloop user of the project; without [notify], it says that the notice is only in
        to-operator/ and in the journal, and runs nothing."""
        clone = self.tmp / f'clone-{name}'
        done, args = self.alarm(name)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(args, ['-u', f'devloop-{name}', '-H', '--', '/usr/bin/env',
                                'PATH=/usr/bin:/bin', 'PYTHONUNBUFFERED=1', '/usr/bin/python3',
                                f'{clone}/launcher', 'notify', '--key',
                                f'roles-stopped:{name}:{since}', text])
        done, args = self.alarm(name, notify=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIsNone(args)
        self.assertIn("l'overlay non ha [notify], l'avviso è solo in to-operator/ della casella "
                      'e nel journal del watchdog', done.stdout)

    def test_fresh_heartbeats_give_no_alert(self):
        self.project('alpha')
        self.beat('alpha', 'supervisor', 60)
        self.beat('alpha', 'coordinator', 7000)  # less than two periods
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('stato invariato: nessun avviso nuovo', done.stdout)
        for box in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(self.messages('alpha', box), [], box)
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertEqual(self.mutating_calls(), [])
        # The unit of the notice (#744), after the check: nothing to send, in silence.
        done, args = self.alarm('alpha')
        self.assertEqual((done.returncode, done.stdout, args), (0, '', None), done.stderr)

    def test_an_old_supervisor_is_told_to_the_coordinator_once(self):
        self.project('alpha')
        self.beat('alpha', 'supervisor', 7300)  # more than two periods of an hour
        self.beat('alpha', 'coordinator', 60)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sent = self.messages('alpha', 'to-coordinator')
        self.assertEqual(len(sent), 1)
        self.assertIn('progetto alpha (brushtyler/alpha): il supervisore è fermo (ultimo '
                      'battito ', sent[0])
        self.assertEqual(self.messages('alpha', 'to-supervisor'), [])
        # The active coordinator handles it (its runbook, "Stopped roles"): no notice to the
        # operator, neither in to-operator/ nor with devloop notify (#744).
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        self.assertIsNone(self.operator_alarm('alpha'))
        done, args = self.alarm('alpha')
        self.assertEqual((done.returncode, done.stdout, args), (0, '', None), done.stderr)
        name = next(p for p in (self.projects['alpha'][0] / 'to-coordinator').iterdir()
                    if p.is_file())
        self.assertRegex(name.name, r'^\d{8}T\d{6}Z-watchdog-[A-Za-z0-9]{6}\.txt$')
        self.assertEqual(stat.S_IMODE(name.stat().st_mode), 0o640)
        # The same state: no new message.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-coordinator')), 1)
        # Its own period: a supervisor that waits four hours is not stopped after two.
        self.beat('alpha', 'supervisor', 7300, period=14400)
        done = self.watchdog('alpha')
        self.assertIn('supervisore e coordinatore di nuovo attivi', done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-coordinator')), 1)

    def test_a_missing_coordinator_is_told_to_the_supervisor_and_the_operator(self):
        self.project('alpha')
        self.beat('alpha', 'supervisor', 60)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sent = self.messages('alpha', 'to-supervisor')
        self.assertEqual(len(sent), 1)
        self.assertIn('progetto alpha (brushtyler/alpha): il coordinatore è fermo (nessun '
                      'battito in ', sent[0])
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        alerts = [line for line in done.stdout.splitlines()
                  if line.startswith("avviso all'operatore:")]
        self.assertEqual(len(alerts), 1)
        self.assertIn('progetto alpha (brushtyler/alpha)', alerts[0])
        self.assertNotIn('#593', alerts[0])
        self.assertIn('(in to-operator/ e nel journal; con [notify] dell\'overlay anche con '
                      'devloop notify, dall\'unità devloop-role-watchdog-notify@alpha)', alerts[0])
        # The notice to the operator (#744): in to-operator/, and left for devloop notify. Its
        # text is the one of the message to the supervisor, without the runbook: no detail of
        # the host beyond those the watchdog already writes in the mailboxes.
        notices = self.messages('alpha', 'to-operator')
        self.assertEqual(len(notices), 1)
        text = notices[0].rstrip('\n')
        self.assertEqual(sent[0], f'{text} Vedere il runbook, "Stopped roles".\n')
        self.assertTrue(text.startswith('watchdog dei ruoli, progetto alpha (brushtyler/alpha): '
                                        'il coordinatore è fermo (nessun battito in '), text)
        since, alarm = self.operator_alarm('alpha')
        self.assertEqual(alarm, text)
        self.assertLessEqual(abs(since - time.time()), 60)
        self.assert_notified('alpha', since, text)
        # The same state: no new message, the same notice, and the same key, which devloop
        # notify repeats once per interval of [notify] while the coordinator stays stopped.
        done = self.watchdog('alpha')
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 1)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        self.assertEqual(self.operator_alarm('alpha'), (since, text))
        self.assert_notified('alpha', since, text)
        # The coordinator back: the notice is gone, nothing more to send.
        self.beat('alpha', 'coordinator', 0)
        done = self.watchdog('alpha')
        self.assertIn('supervisore e coordinatore di nuovo attivi', done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))
        done, args = self.alarm('alpha')
        self.assertEqual((done.returncode, done.stdout, args), (0, '', None), done.stderr)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)

    def test_both_stopped_alert_the_operator_and_both_mailboxes(self):
        self.project('alpha')
        self.beat('alpha', 'coordinator', 90000)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("avviso all'operatore: watchdog dei ruoli, progetto alpha "
                      '(brushtyler/alpha): supervisore e coordinatore sono fermi', done.stdout)
        for box in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(len(self.messages('alpha', box)), 1, box)
        # The same text in the three mailboxes and for devloop notify (#744).
        text = self.messages('alpha', 'to-operator')[0].rstrip('\n')
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [f'{text}\n'])
        self.assertEqual(self.messages('alpha', 'to-supervisor'), [f'{text}\n'])
        since, alarm = self.operator_alarm('alpha')
        self.assertEqual(alarm, text)
        self.assert_notified('alpha', since, text)
        # Deduplicated: the same state, nothing new, the same key; a change of state, a new
        # alert with a new key, sent at once.
        state = self.projects['alpha'][1] / 'operator'
        state.write_text(f'12345 {text}\n')
        self.assertIn('stato invariato', self.watchdog('alpha').stdout)
        self.assertEqual(self.operator_alarm('alpha'), (12345, text))
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        self.beat('alpha', 'supervisor', 0)
        done = self.watchdog('alpha')
        self.assertIn("avviso all'operatore: watchdog dei ruoli, progetto alpha "
                      '(brushtyler/alpha): il coordinatore è fermo', done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 2)
        self.assertEqual(len(self.messages('alpha', 'to-coordinator')), 1)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 2)
        since, alarm = self.operator_alarm('alpha')
        self.assertNotEqual(since, 12345)
        self.assertIn('il coordinatore è fermo', alarm)
        self.assert_notified('alpha', since, alarm)
        # Only the supervisor stopped now: the coordinator handles it, no notice (#744).
        self.beat('alpha', 'coordinator', 0)
        self.beat('alpha', 'supervisor', 90000)
        done = self.watchdog('alpha')
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-coordinator')), 2)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 2)
        self.assertIsNone(self.operator_alarm('alpha'))
        done, args = self.alarm('alpha')
        self.assertEqual((done.returncode, done.stdout, args), (0, '', None), done.stderr)

    def test_a_role_already_stopped_before_the_notice_is_told_to_the_operator_once(self):
        # #744, R1-2: the state saved by a watchdog of before #744, with the coordinator already
        # stopped. The messages to the roles stay deduplicated, but the notice to the operator
        # has never been in to-operator/: the first check writes it there, once, and leaves it
        # for devloop notify.
        for old, supervisor in (('supervisor=ok coordinator=fermo', 0),
                                ('supervisor=fermo coordinator=fermo', None)):
            with self.subTest(old=old):
                name = 'one' if supervisor is not None else 'both'
                box = self.project(name)
                if supervisor is not None:
                    self.beat(name, 'supervisor', supervisor)
                (self.projects[name][1] / 'last').write_text(f'{old}\n')
                done = self.watchdog(name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn('stato invariato', done.stdout)
                self.assertEqual(self.messages(name, 'to-supervisor'), [])
                self.assertEqual(self.messages(name, 'to-coordinator'), [])
                notices = self.messages(name, 'to-operator')
                self.assertEqual(len(notices), 1)
                text = notices[0].rstrip('\n')
                self.assertIn(f'watchdog dei ruoli, progetto {name} (brushtyler/{name}): ', text)
                self.assertEqual(len([line for line in done.stdout.splitlines()
                                      if line.startswith("avviso all'operatore:")]), 1)
                since, alarm = self.operator_alarm(name)
                self.assertEqual(alarm, text)
                self.assert_notified(name, since, text)
                # Then deduplicated as usual: nothing new in to-operator/, the same key.
                done = self.watchdog(name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn("avviso all'operatore", done.stdout)
                self.assertEqual(len(self.messages(name, 'to-operator')), 1)
                self.assertEqual(self.operator_alarm(name), (since, text))
                self.assertFalse(any((box / 'to-operator').glob('.*')))
        # Only the supervisor stopped before: the coordinator handles it, no notice.
        self.project('sup')
        self.beat('sup', 'coordinator', 0)
        (self.projects['sup'][1] / 'last').write_text('supervisor=fermo coordinator=ok\n')
        done = self.watchdog('sup')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("avviso all'operatore", done.stdout)
        for box in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(self.messages('sup', box), [], box)
        self.assertIsNone(self.operator_alarm('sup'))

    def test_a_notice_to_the_operator_it_cannot_write_fails_the_check(self):
        # Without its ACL on to-operator/ (#744) the check fails, its OnFailure= says so in
        # both mailboxes, and the state is not saved: the next check tries again.
        box = self.project('alpha')
        self.beat('alpha', 'supervisor', 0)
        shutil.rmtree(box / 'to-operator')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'errore: non scrivo in {box}/to-operator', done.stderr)
        self.assertFalse((self.projects['alpha'][1] / 'last').exists())
        self.assertIsNone(self.operator_alarm('alpha'))

    def test_a_failed_check_is_told_once_in_both_mailboxes(self):
        self.project('alpha')
        # The roles turned on, as the last check that read them saved them (#751).
        self.beat('alpha', 'supervisor', 0)
        self.beat('alpha', 'coordinator', 0)
        self.assertEqual(self.watchdog('alpha').returncode, 0)
        self.assertEqual((self.projects['alpha'][1] / 'roles').read_text(),
                         'supervisor coordinator\n')
        for _ in range(2):
            done = self.watchdog('alpha', mode='failed')
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for box in ('to-coordinator', 'to-supervisor'):
            sent = self.messages('alpha', box)
            self.assertEqual(len(sent), 1, box)
            self.assertIn('progetto alpha (brushtyler/alpha): il controllo dei battiti è '
                          'fallito', sent[0])
            self.assertIn('journalctl -u devloop-role-watchdog@alpha.service', sent[0])
        # A check that succeeds clears it: the next failure is told again.
        self.beat('alpha', 'supervisor', 0)
        self.beat('alpha', 'coordinator', 0)
        self.assertEqual(self.watchdog('alpha').returncode, 0)
        self.watchdog('alpha', mode='failed')
        self.assertEqual(len(self.messages('alpha', 'to-coordinator')), 2)

    def test_a_coordinator_turned_off_is_not_watched(self):
        # #751: [roles.coordinator] taken out of the overlay. The coordinator, with no
        # heartbeat and a state of rest it left, is neither stopped nor at rest: no message, no
        # notice to the operator, a line of information in the journal once; the supervisor is
        # watched as before.
        box = self.project('alpha')
        self.turn_on('alpha', 'supervisor')
        (box / 'rest/coordinator').write_text(f'{int(time.time()) - 86400} riposo\n')
        self.beat('alpha', 'supervisor', 60)
        info = ("informazione: progetto alpha (brushtyler/alpha): il coordinatore è spento "
                "(l'overlay non ha [roles.coordinator]): il watchdog non lo controlla e non gli "
                'scrive finché non torna acceso')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(info, done.stdout)
        self.assertIn('supervisore ok (battito di 1 minuti fa), coordinatore spento', done.stdout)
        for name in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(self.messages('alpha', name), [], name)
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertEqual((self.projects['alpha'][1] / 'last').read_text(),
                         'supervisor=ok coordinator=spento\n')
        self.assertTrue((box / 'rest/coordinator').exists())
        done = self.watchdog('alpha')
        self.assertIn('stato invariato: nessun avviso nuovo', done.stdout)
        self.assertNotIn('informazione:', done.stdout)
        # The supervisor stopped is now the only role turned on: the operator is told (in
        # to-operator/, in the journal, for devloop notify), and its mailbox has the message for
        # when it starts again; nothing in to-coordinator/.
        self.beat('alpha', 'supervisor', 7300)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        notices = self.messages('alpha', 'to-operator')
        self.assertEqual(len(notices), 1)
        text = notices[0].rstrip('\n')
        self.assertTrue(text.startswith('watchdog dei ruoli, progetto alpha (brushtyler/alpha): '
                                        'il supervisore è fermo (ultimo battito '), text)
        self.assertTrue(text.endswith(", ed è l'unico ruolo acceso (il coordinatore è spento)."),
                        text)
        self.assertIn(f"avviso all'operatore: {text}", done.stdout)
        self.assertEqual(self.messages('alpha', 'to-supervisor'),
                         [f'{text} Vedere il runbook, "Stopped roles".\n'])
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        since, alarm = self.operator_alarm('alpha')
        self.assertEqual(alarm, text)
        self.assert_notified('alpha', since, text)
        # Back: the notice for devloop notify goes.
        self.beat('alpha', 'supervisor', 60)
        done = self.watchdog('alpha')
        self.assertIn('progetto alpha (brushtyler/alpha): nessun ruolo acceso è fermo o in '
                      'anomalia', done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        # The failure of the watchdog goes only to the mailbox of the role turned on.
        self.watchdog('alpha', mode='failed')
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 2)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)

    def test_a_role_stopped_by_the_operator_is_stopped_with_its_cause(self):
        # #753: devloop role stop leaves the configuration as it is: the role is still expected,
        # so it is stopped, told to the other role and, for the coordinator, to the operator, as
        # before; the notice says it was the operator, with the time and the author.
        box = self.project('alpha')
        now = int(time.time())
        self.beat('alpha', 'supervisor', 60)
        self.beat('alpha', 'coordinator', 7300)
        operator_stop(self, box / 'rest', 'coordinator', now - 60)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        when = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 60))
        cause = (f"il coordinatore è fermo (fermato dall'operatore con devloop role stop alle "
                 f"{when} (operatore), non caduto; lo riavvia l'operatore con devloop role start)")
        [sent] = self.messages('alpha', 'to-supervisor')
        self.assertIn(cause, sent)
        self.assertIn(cause, self.messages('alpha', 'to-operator')[0])
        self.assertIn(cause, self.operator_alarm('alpha')[1])
        # The supervisor stopped as well, the same way: told to the coordinator.
        self.beat('alpha', 'supervisor', 7300)
        operator_stop(self, box / 'rest', 'supervisor', now - 30)
        self.beat('alpha', 'coordinator', 60)
        done = self.watchdog('alpha')
        [sent] = self.messages('alpha', 'to-coordinator')
        self.assertIn("il supervisore è fermo (fermato dall'operatore con devloop role stop",
                      sent)
        # A stop older than the latest beat (the role started again by hand) is no cause: the
        # role is stopped as one that fell.
        (box / 'rest/supervisor.stopped').unlink()
        operator_stop(self, box / 'rest', 'coordinator', now - 8000)
        self.beat('alpha', 'coordinator', 7300)
        done = self.watchdog('alpha')
        self.assertIn('coordinatore fermo (ultimo battito', done.stdout)
        self.assertNotIn("fermato dall'operatore", done.stdout)
        # A file that is not root's is no stop of the operator.
        self.shim('stat', f'exec {shlex.quote(STAT)} "$@"')
        (box / 'rest/coordinator.stopped').write_text(f'{now} fermato operatore\n')
        done = self.watchdog('alpha')
        self.assertNotIn("fermato dall'operatore", done.stdout)

    def test_after_role_disable_the_coordinator_is_no_anomaly(self):
        # #753: devloop role disable coordinator takes [roles.coordinator] out, restarts the
        # service (which writes the roles turned on) and closes the session: at the next check
        # the coordinator, with its old beat, its rest and its stop, is off, not an anomaly.
        box = self.project('alpha')
        now = int(time.time())
        self.beat('alpha', 'supervisor', 60)
        self.beat('alpha', 'coordinator', 90000)
        (box / 'rest/coordinator').write_text(f'{now - 86400} riposo\n')
        operator_stop(self, box / 'rest', 'coordinator', now - 60)
        self.turn_on('alpha', 'supervisor')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('coordinatore spento', done.stdout)
        for name in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(self.messages('alpha', name), [], name)
        self.assertIsNone(self.operator_alarm('alpha'))

    def test_the_setup_publishes_the_roles_turned_on(self):
        # #751: ensure_role_flags, which setup-supervisor.sh and setup-coordinator.sh run with the
        # watchdog, writes the two flags of the overlay in the stream, as devloop run writes them,
        # atomically, 640, of the devloop user; again only when the overlay changed. An overlay
        # it cannot read is a warning, and the file stays as it is.
        state = self.tmp / 'state'
        (state / 'events').mkdir(parents=True)
        overlay = state / 'config.local.toml'
        overlay.write_text('[roles.supervisor]\nname = "claude-supervisor"\n'
                           '[apps.coordinator]\napp_id = 7\n')

        def publish():
            run = (f'. {shlex.quote(str(OPS / "lib.sh"))}; DRY_RUN=0; WARNINGS=0; '
                   f'STATE_PATH={shlex.quote(str(state))}; DEVLOOP_USER={ME}; '
                   'ensure_role_flags; echo "warnings=$WARNINGS"')
            done = subprocess.run([BASH, '-c', run], capture_output=True, text=True,
                                  env=dict(os.environ, LC_ALL='C.UTF-8'),
                                  stdin=subprocess.DEVNULL, timeout=60)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return done.stdout

        flags = state / 'events/roles'
        out = publish()
        self.assertIn(f'  + i ruoli accesi in {flags}: supervisor=on coordinator=off\n', out)
        self.assertEqual(flags.read_text(), 'supervisor=on coordinator=off\n')
        self.assertEqual(stat.S_IMODE(flags.stat().st_mode), 0o640)
        self.assertEqual([p.name for p in (state / 'events').iterdir()], ['roles'])
        self.assertIn("  ok: i ruoli accesi in", publish())
        overlay.write_text(overlay.read_text() + '[roles.coordinator]\nname = "x"\n')
        publish()
        self.assertEqual(flags.read_text(), 'supervisor=on coordinator=on\n')
        overlay.write_text('[roles\n')
        out = publish()
        self.assertIn(f"ATTENZIONE: non leggo l'overlay {overlay}", out)
        self.assertIn('warnings=1', out)
        self.assertEqual(flags.read_text(), 'supervisor=on coordinator=on\n')

    def test_a_coordinator_turned_off_after_it_stopped(self):
        # #751: the coordinator stopped, then turned off: the notice to the operator ends, and
        # its line of information is written once.
        self.project('alpha')
        self.beat('alpha', 'supervisor', 60)
        self.watchdog('alpha')
        self.assertIsNotNone(self.operator_alarm('alpha'))
        self.turn_on('alpha', 'supervisor')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('il coordinatore è spento', done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        # Turned on again, without a heartbeat: stopped, as before.
        self.turn_on('alpha', 'supervisor', 'coordinator')
        done = self.watchdog('alpha')
        self.assertIn('il coordinatore è fermo (nessun battito in ', done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 2)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 2)

    def test_the_coordinator_alone_stopped_is_told_to_the_operator(self):
        # #751: the supervisor turned off; the coordinator, the only role turned on, stopped.
        self.project('alpha')
        self.turn_on('alpha', 'coordinator')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('il supervisore è spento', done.stdout)
        text = self.messages('alpha', 'to-operator')[0].rstrip('\n')
        self.assertIn("il coordinatore è fermo (nessun battito in ", text)
        self.assertTrue(text.endswith(", ed è l'unico ruolo acceso (il supervisore è spento)."))
        self.assertEqual(len(self.messages('alpha', 'to-coordinator')), 1)
        self.assertEqual(self.messages('alpha', 'to-supervisor'), [])

    def test_without_the_roles_turned_on_the_check_fails(self):
        # #751: the file of the roles turned on missing, or not in its form, is an error of the
        # installation, never roles turned off: the check fails (its OnFailure= says so), and
        # writes nothing. The failure, with no roles read yet, goes to the operator.
        self.project('alpha')
        self.beat('alpha', 'supervisor', 7300)
        for content in (None, 'supervisor=on\n', 'supervisor=yes coordinator=off\n'):
            with self.subTest(content=content):
                path = self.tmp / 'state-alpha/events/roles'
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(content)
                done = self.watchdog('alpha')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn('errore: non leggo i ruoli accesi del progetto in '
                              f'{path} (#751): è un errore dell\'installazione, non dei ruoli '
                              'spenti', done.stderr)
                for name in ('to-coordinator', 'to-supervisor', 'to-operator'):
                    self.assertEqual(self.messages('alpha', name), [], name)
                self.assertFalse((self.projects['alpha'][1] / 'last').exists())
        done = self.watchdog('alpha', mode='failed')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        self.assertEqual(self.messages('alpha', 'to-supervisor'), [])
        self.assertIn('il controllo dei battiti è fallito',
                      self.messages('alpha', 'to-operator')[0])
        self.assertIn("avviso all'operatore: watchdog dei ruoli, progetto alpha", done.stdout)

    def test_a_mailbox_it_cannot_write_fails_the_check(self):
        box = self.project('alpha')
        self.beat('alpha', 'coordinator', 0)
        shutil.rmtree(box / 'to-coordinator')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 1)
        self.assertIn('errore: non scrivo in', done.stderr)
        # The state is not saved: the next check tries again.
        self.assertFalse((self.projects['alpha'][1] / 'last').exists())

    def test_another_user_and_no_state_directory_are_errors(self):
        self.project('alpha')
        params = self.projects['alpha'][2]
        params.write_text(params.read_text() + f'WATCHDOG_USER={FAKE_AGENT}-wd\n')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'va eseguito come {FAKE_AGENT}-wd', done.stderr)
        params.write_text(params.read_text() + f'WATCHDOG_USER={ME}\n')
        shutil.rmtree(self.projects['alpha'][1])
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 1)
        self.assertIn('manca STATE_DIRECTORY', done.stderr)

    # The rest of the roles (#684) ---------------------------------------------------------

    def sentinel_state(self, state):
        """systemctl as the watchdog reads it: the state of the sentinel, nothing recorded."""
        self.shim('systemctl', f'[ "$1" = is-active ] && echo {state}')

    def at_rest(self, name, role, start=None, lock=True):
        """``role`` of project ``name`` at rest since ``start``, with its lock held by a process
        of its own (here the tests') when ``lock``."""
        import fcntl
        rest = self.projects[name][0] / 'rest'
        start = int(time.time()) - 3600 if start is None else start
        (rest / role).write_text(f'{start} riposo\n')
        # One lock per file: a second open of it would wait for the first.
        locks = self.__dict__.setdefault('locks', {})
        if lock and rest / role not in locks:
            fh = locks[rest / role] = open(rest / f'{role}.lock', 'a')
            self.addCleanup(fh.close)
            fcntl.flock(fh, fcntl.LOCK_EX)
        return start

    def test_a_role_at_rest_is_information_once_not_an_alarm(self):
        self.sentinel_state('active')
        self.project('alpha')
        self.beat('alpha', 'coordinator', 60)
        # No heartbeat for hours: at rest, it does not beat.
        start = self.at_rest('alpha', 'supervisor', start=int(time.time()) - 90000)
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('informazione: progetto alpha (brushtyler/alpha): il supervisore è a riposo '
                      f'dal {since}, coda vuota\n', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        # Once per entry.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertNotIn('informazione', done.stdout)
        # Out of the rest, with its heartbeats: no alarm; a new rest is told again.
        (self.projects['alpha'][0] / 'rest/supervisor').unlink()
        self.beat('alpha', 'supervisor', 0)
        done = self.watchdog('alpha')
        self.assertNotIn('informazione', done.stdout)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        self.at_rest('alpha', 'supervisor', start=int(time.time()) - 10)
        self.assertIn('il supervisore è a riposo', self.watchdog('alpha').stdout)
        # Both at rest: nothing to alarm either.
        self.at_rest('alpha', 'coordinator')
        done = self.watchdog('alpha')
        self.assertIn('il coordinatore è a riposo', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        for box in ('to-coordinator', 'to-supervisor'):
            self.assertEqual(self.messages('alpha', box), [])
        self.assertEqual(self.mutating_calls(), [])

    def test_the_anomalies_of_a_rest_are_told_as_a_stopped_role(self):
        now = int(time.time())
        # project: (what breaks the rest, what the message says)
        cases = {
            'sentinella': ('la sentinella devloop-role-sentinel@sentinella non è attiva (failed)'),
            'lock': 'il lock',
            'lavoro': "c'è lavoro: held: implement #12; queue: issue #12 dalle",
            # An issue in the queue that no action starts (blocked by a prerequisite): devloop
            # run holds nothing, but writes the queue.
            'coda': "c'è lavoro: queue: issue #7 dalle",
            'casella': 'un messaggio aspetta in to-supervisor/ da 6 minuti',
        }
        for name, text in cases.items():
            with self.subTest(anomaly=name):
                self.sentinel_state('failed' if name == 'sentinella' else 'active')
                box = self.project(name)
                self.beat(name, 'coordinator', 60)
                start = self.at_rest(name, 'supervisor', lock=name != 'lock')
                if name == 'lavoro':
                    (self.tmp / f'state-{name}/events/hold').write_text(
                        f'{now - 400} supervisor held: implement #12; queue: issue #12\n')
                elif name == 'coda':
                    (self.tmp / f'state-{name}/events/hold').write_text(
                        f'{now - 400} supervisor queue: issue #7\n')
                elif name == 'casella':
                    message = box / 'to-supervisor/20261126T101500Z-a1b2c3.txt'
                    message.write_text('x\n')
                    os.utime(message, (now - 400, now - 400))
                done = self.watchdog(name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                sent = self.messages(name, 'to-coordinator')
                self.assertEqual(len(sent), 1, done.stdout)
                since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
                self.assertIn(f'il supervisore è a riposo dal {since}, ma ', sent[0])
                self.assertIn(text, sent[0])
                self.assertIn('"Stopped roles"', sent[0])
                self.assertNotIn('informazione', done.stdout)
                # Not repeated while it stays.
                self.assertIn('stato invariato', self.watchdog(name).stdout)
                self.assertEqual(len(self.messages(name, 'to-coordinator')), 1)

    def test_a_role_woken_at_rest_that_does_not_answer_is_stopped(self):
        # #746: the CLI stopped the wake-up at rest of the role (for memory): the rest stays,
        # the sentinel writes the signal and nobody reads it. Past REST_WAKE_TIMEOUT the role is
        # stopped, not at rest, and is told as a stopped role.
        self.sentinel_state('active')
        box = self.project('alpha')
        now = int(time.time())
        self.beat('alpha', 'coordinator', 60)
        start = self.at_rest('alpha', 'supervisor', lock=False)
        (box / 'rest/supervisor.wake').write_text(
            f'{now - 400} casella: 1 messaggi in {box}/to-supervisor\n')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        woken = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 400))
        self.assertIn(f'supervisore fermo (a riposo dal {since}, la sentinella', done.stdout)
        sent = self.messages('alpha', 'to-coordinator')
        self.assertEqual(len(sent), 1, done.stdout)
        self.assertIn(f"il supervisore è fermo (a riposo dal {since}, la sentinella l'ha "
                      f'svegliato alle {woken} (casella), ma dopo più di 300s '
                      '(REST_WAKE_TIMEOUT) non ha tolto il riposo né ripreso i battiti: il suo '
                      'risveglio non gira, per esempio fermato dalla CLI per la memoria)', sent[0])
        self.assertIn('"Stopped roles"', sent[0])
        # The reason of the signal (here the mailbox of the host) stays out of the message.
        self.assertNotIn(str(box), sent[0])
        # As for a stopped supervisor: the coordinator handles it, no notice to the operator.
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertIn('stato invariato', self.watchdog('alpha').stdout)
        self.assertEqual(len(self.messages('alpha', 'to-coordinator')), 1)
        # Its wake-up started again: the rest is gone, the heartbeat is there.
        (box / 'rest/supervisor').unlink()
        self.beat('alpha', 'supervisor', 0)
        done = self.watchdog('alpha')
        self.assertIn('supervisore e coordinatore di nuovo attivi', done.stdout)

    def test_the_coordinator_woken_and_silent_alerts_the_operator_without_host_paths(self):
        # #746, with the notice to the operator of #744: the same text as for a stopped
        # coordinator, without the reason of the signal, which may hold paths of the host (a
        # line of run.log, the mailbox): no path beyond those the watchdog already writes.
        self.sentinel_state('active')
        box = self.project('alpha')
        now = int(time.time())
        self.beat('alpha', 'supervisor', 60)
        self.at_rest('alpha', 'coordinator')
        (box / 'rest/coordinator.wake').write_text(
            f'{now - 400} log: Traceback: File "/home/devloop-alpha/devloop/devloop/run.py"\n')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        notices = self.messages('alpha', 'to-operator')
        self.assertEqual(len(notices), 1, done.stdout)
        text = notices[0].rstrip('\n')
        self.assertTrue(text.startswith('watchdog dei ruoli, progetto alpha (brushtyler/alpha): '
                                        'il coordinatore è fermo (a riposo dal '), text)
        self.assertIn('(riga di run.log), ma dopo più di 300s (REST_WAKE_TIMEOUT)', text)
        self.assertNotIn('/', text.replace('brushtyler/alpha', ''))
        self.assertEqual(self.messages('alpha', 'to-supervisor'),
                         [f'{text} Vedere il runbook, "Stopped roles".\n'])
        since, alarm = self.operator_alarm('alpha')
        self.assertEqual(alarm, text)
        self.assert_notified('alpha', since, text)
        # Both woken and silent: both stopped, in the three mailboxes.
        box = self.project('both')
        for role in ('supervisor', 'coordinator'):
            self.at_rest('both', role)
            (box / f'rest/{role}.wake').write_text(
                f'{now - 400} controllo giornaliero delle 00:30 UTC\n')
        done = self.watchdog('both')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = self.messages('both', 'to-operator')[0].rstrip('\n')
        self.assertIn('supervisore e coordinatore sono fermi (supervisore: a riposo dal ', text)
        self.assertIn('(controllo giornaliero), ma dopo più di 300s', text)
        self.assertNotIn('/', text.replace('brushtyler/both', ''))
        for name in ('to-coordinator', 'to-supervisor'):
            self.assertEqual(self.messages('both', name), [f'{text}\n'], name)

    def test_a_rest_without_a_signal_or_with_a_recent_or_old_one_stays_a_rest(self):
        # #746: only a signal written after the start of the rest, and older than
        # REST_WAKE_TIMEOUT, makes a role at rest stopped.
        self.sentinel_state('active')
        now = int(time.time())
        cases = {
            'none': None,
            'recent': f'{now - 60} evento: 10:00 issue #3 labeled agent:ready',
            # The signal of a rest of before: the sentinel has not woken this one yet.
            'before': f'{now - 7300} evento: 08:00 issue #2 labeled agent:ready',
        }
        for name, wake in cases.items():
            with self.subTest(wake=name):
                box = self.project(name)
                self.beat(name, 'coordinator', 60)
                start = self.at_rest(name, 'supervisor', start=now - 3600)
                if wake is not None:
                    (box / 'rest/supervisor.wake').write_text(f'{wake}\n')
                done = self.watchdog(name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
                self.assertIn(f'il supervisore è a riposo dal {since}, coda vuota', done.stdout)
                self.assertNotIn('fermo', done.stdout)
                for box_name in ('to-coordinator', 'to-supervisor', 'to-operator'):
                    self.assertEqual(self.messages(name, box_name), [], box_name)

    def test_a_signal_within_its_time_or_a_recent_message_is_no_anomaly(self):
        self.sentinel_state('active')
        box = self.project('alpha')
        self.beat('alpha', 'coordinator', 60)
        self.at_rest('alpha', 'supervisor', lock=False)
        now = int(time.time())
        # Woken a minute ago: the lock is no longer held, and the role has its time.
        (box / 'rest/supervisor.wake').write_text(f'{now - 60} controllo giornaliero\n')
        (box / 'to-supervisor/m.txt').write_text('x\n')
        (self.tmp / 'state-alpha/events/hold').write_text(f'{now - 30} supervisor preflight #3\n')
        done = self.watchdog('alpha')
        self.assertIn('il supervisore è a riposo', done.stdout)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])

    def test_a_rest_with_work_found_recently_is_not_told_as_an_empty_queue(self):
        # #684: devloop run found the queue not empty 30 seconds ago; the sentinel wakes the role.
        self.sentinel_state('active')
        self.project('alpha')
        self.beat('alpha', 'coordinator', 60)
        self.at_rest('alpha', 'supervisor')
        now = int(time.time())
        (self.tmp / 'state-alpha/events/hold').write_text(f'{now - 30} supervisor queue: issue #7\n')
        done = self.watchdog('alpha')
        self.assertIn("il supervisore è a riposo dal", done.stdout)
        self.assertIn("c'è lavoro dalle", done.stdout)
        self.assertIn('(queue: issue #7), la sentinella lo sveglia', done.stdout)
        self.assertNotIn('coda vuota', done.stdout)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])

    def test_the_coordinator_at_rest_with_an_anomaly_alerts_the_operator(self):
        self.sentinel_state('active')
        self.project('alpha')
        self.beat('alpha', 'supervisor', 60)
        self.at_rest('alpha', 'coordinator', lock=False)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sent = self.messages('alpha', 'to-supervisor')
        self.assertEqual(len(sent), 1)
        self.assertIn('il coordinatore è a riposo dal', sent[0])
        self.assertIn('il lock', sent[0])
        self.assertIn("avviso all'operatore: watchdog dei ruoli, progetto alpha "
                      '(brushtyler/alpha): il coordinatore è a riposo dal', done.stdout)

    # The pause of the operator (#685) -----------------------------------------------------

    def test_in_pause_the_roles_are_in_pause_with_the_waiting_work_told_once(self):
        self.sentinel_state('active')
        box = self.project('alpha')
        now = int(time.time())
        start = now - 7200
        operator_pause(self, box / 'rest', start)
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        self.at_rest('alpha', 'supervisor')
        self.at_rest('alpha', 'coordinator')
        # Work that waits: at rest it would be an anomaly, in pause it is what the operator
        # stopped. The queue of the latest tick, as devloop run writes it.
        events_dir = self.tmp / 'state-alpha/events'
        (events_dir / 'hold').write_text(f'{now - 7300} supervisor,coordinator queue: issue #7\n')
        (events_dir / 'queue').write_text(f'{now - 7300} issue #7, PR #9\n')
        queued = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 7300))
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"supervisore pausa (in pausa per ordine dell'operatore dal {since}), "
                      f"coordinatore pausa (in pausa per ordine dell'operatore dal {since})",
                      done.stdout)
        self.assertIn("informazione: progetto alpha (brushtyler/alpha): in pausa per ordine "
                      f"dell'operatore dal {since}, lavoro in attesa: issue #7, PR #9 (la coda "
                      f'di devloop run dalle {queued}); la riprende solo l\'operatore (devloop '
                      'resume)\n', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        for name in ('to-coordinator', 'to-supervisor'):
            self.assertEqual(self.messages('alpha', name), [])
        # Once per pause.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertNotIn('informazione', done.stdout)
        # A new pause is told again; without the queue of devloop run, the work is not known.
        (events_dir / 'queue').unlink()
        operator_pause(self, box / 'rest', now - 60)
        done = self.watchdog('alpha')
        self.assertIn("in pausa per ordine dell'operatore dal", done.stdout)
        self.assertIn('lavoro in attesa non noto: devloop run non ha scritto '
                      f'{events_dir}/queue', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_in_pause_the_other_anomalies_of_a_rest_stay(self):
        self.sentinel_state('active')
        box = self.project('alpha')
        operator_pause(self, box / 'rest', int(time.time()) - 600)
        self.beat('alpha', 'supervisor', 60)
        self.at_rest('alpha', 'coordinator', lock=False)
        done = self.watchdog('alpha')
        sent = self.messages('alpha', 'to-supervisor')
        self.assertEqual(len(sent), 1, done.stdout)
        self.assertIn("il coordinatore è in pausa per ordine dell'operatore dal ", sent[0])
        self.assertIn('il lock', sent[0])
        self.assertIn("avviso all'operatore", done.stdout)

    def test_a_pause_not_of_root_is_a_rest_with_its_anomalies(self):
        # A role cannot open the pause: with its file, the work held is still an anomaly.
        self.sentinel_state('active')
        box = self.project('alpha')
        operator_pause(self, box / 'rest', int(time.time()) - 600, root=False)
        self.beat('alpha', 'coordinator', 60)
        self.at_rest('alpha', 'supervisor')
        (self.tmp / 'state-alpha/events/hold').write_text(
            f'{int(time.time()) - 400} supervisor queue: issue #7\n')
        done = self.watchdog('alpha')
        sent = self.messages('alpha', 'to-coordinator')
        self.assertEqual(len(sent), 1, done.stdout)
        self.assertIn('il supervisore è a riposo dal', sent[0])
        self.assertIn("c'è lavoro: queue: issue #7", sent[0])
        self.assertNotIn('pausa', done.stdout)

    # The roles off by order of the operator (#748) ----------------------------------------

    def test_with_the_roles_off_closed_sessions_are_no_anomaly_and_the_state_is_told_once(self):
        # Even the sentinel not active: no session reads its signals.
        self.sentinel_state('inactive')
        box = self.project('alpha')
        now = int(time.time())
        start = now - 7200
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        # The sessions that pause --roles-off closed: the supervisor's wait in pause without its
        # lock, with a signal of the sentinel unanswered and an old message in its mailbox; the
        # coordinator without a heartbeat for hours.
        (box / 'rest/supervisor').write_text(f'{start + 10} pausa\n')
        (box / 'rest/supervisor.wake').write_text(f'{start + 60} casella: 1 messaggi\n')
        message = box / 'to-supervisor/20261126T101500Z-a1b2c3.txt'
        message.write_text('x\n')
        os.utime(message, (now - 3600, now - 3600))
        self.beat('alpha', 'coordinator', 3 * 3600)
        roles_off(self, box / 'rest', start)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"supervisore spento (spento per ordine dell'operatore dal {since}), "
                      f"coordinatore spento (spento per ordine dell'operatore dal {since})",
                      done.stdout)
        self.assertIn('informazione: progetto alpha (brushtyler/alpha): ruoli spenti per ordine '
                      f"dell'operatore dal {since} (sessioni chiuse: supervisor, coordinator)",
                      done.stdout)
        # No anomaly nor notice: nothing in the mailboxes, nothing for devloop notify.
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        self.assertEqual(self.messages('alpha', 'to-supervisor'), ['x\n'])
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        self.assertIsNone(self.operator_alarm('alpha'))
        # Once per state.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertNotIn('informazione', done.stdout)
        # The pause without the roles off, as before #748: the closed sessions are stopped roles.
        (box / 'rest/roles-off').unlink()
        done = self.watchdog('alpha')
        self.assertIn("avviso all'operatore: watchdog dei ruoli, progetto alpha "
                      '(brushtyler/alpha): supervisore e coordinatore sono fermi', done.stdout)
        self.assertIn("la sentinella l'ha svegliato", done.stdout)
        self.assertIsNotNone(self.operator_alarm('alpha'))

    def test_a_roles_off_not_of_root_or_without_the_pause_is_no_such_state(self):
        # Only the operator turns the roles off, during a pause: the file of a role, or one
        # without the pause, leaves the closed session an anomaly.
        self.sentinel_state('active')
        box = self.project('alpha')
        state = self.projects['alpha'][1]
        start = int(time.time()) - 600
        self.beat('alpha', 'coordinator', 60)
        for root, pause in ((False, True), (True, False)):
            with self.subTest(root=root, pause=pause):
                for name in ('pause', 'roles-off'):
                    (box / 'rest' / name).unlink(missing_ok=True)
                for path in state.iterdir():
                    path.unlink()
                (box / 'rest/supervisor').write_text(f'{start} pausa\n')
                roles_off(self, box / 'rest', start, root=root, pause=pause)
                done = self.watchdog('alpha')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn('spento', done.stdout)
                self.assertIn(f'il lock {box}/rest/supervisor.lock non è tenuto', done.stdout)

    # The maintenance of the host (#705) ---------------------------------------------------

    def test_in_maintenance_the_roles_are_information_and_the_expiry_an_alarm_once(self):
        # The sentinel stopped by the step on the host: in maintenance no anomaly.
        self.sentinel_state('inactive')
        box = self.project('alpha')
        now = int(time.time())
        start = now - 600
        maintenance = host_maintenance(self, box / 'rest', start, now + 6600,
                                       'Comando devloop (#588)')
        for role in ('supervisor', 'coordinator'):
            self.at_rest('alpha', role)
            (box / 'rest' / role).write_text(f'{now - 500} manutenzione\n')
        # Work that waits is no anomaly either.
        (self.tmp / 'state-alpha/events/hold').write_text(
            f'{now - 7300} supervisor,coordinator queue: issue #7\n')
        text = (f'in manutenzione dal {time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start))}, '
                'sezioni: Comando devloop (#588), scadenza '
                f'{time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 6600))}')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'supervisore manutenzione ({text}), coordinatore manutenzione ({text})',
                      done.stdout)
        self.assertIn(f'informazione: progetto alpha (brushtyler/alpha): {text}; devloop run non '
                      'fa tick e devloop pin si rifiuta finché non la si chiude (devloop '
                      'maintenance end)\n', done.stdout)
        self.assertNotIn('allarme', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        for name in ('to-coordinator', 'to-supervisor'):
            self.assertEqual(self.messages('alpha', name), [])
        # Once per maintenance.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        # The expiry, not ended: an alarm to the operator, once.
        maintenance.write_text(f'{start} manutenzione {now - 1} Comando devloop (#588)\n')
        done = self.watchdog('alpha')
        self.assertIn("allarme all'operatore: progetto alpha (brushtyler/alpha): la manutenzione "
                      "dell'host dal ", done.stdout)
        self.assertIn('è scaduta senza essere chiusa: devloop run e devloop pin restano fermi',
                      done.stdout)
        self.assertNotIn('informazione', done.stdout)
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertNotIn('allarme', done.stdout)
        # A role whose session died is still an anomaly in maintenance.
        maintenance.write_text(f'{start} manutenzione {now + 6600} Comando devloop (#588)\n')
        self.beat('alpha', 'supervisor', 60)
        (box / 'rest/supervisor').unlink()
        (box / 'rest/coordinator.lock').unlink()
        (box / 'rest/coordinator.lock').touch()
        done = self.watchdog('alpha')
        sent = self.messages('alpha', 'to-supervisor')
        self.assertEqual(len(sent), 1, done.stdout)
        self.assertIn('il coordinatore è in manutenzione dal ', sent[0])
        self.assertIn('il lock', sent[0])
        self.assertEqual(self.mutating_calls(), [])

    def test_the_instances_of_two_projects_are_isolated(self):
        # Two projects on the same host: each instance reads and writes only its own mailbox.
        alpha, beta = self.project('alpha'), self.project('beta')
        self.beat('beta', 'supervisor', 90000)
        self.beat('beta', 'coordinator', 90000)
        self.beat('alpha', 'supervisor', 0)
        self.beat('alpha', 'coordinator', 0)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('beta', done.stdout)
        for box in ('to-coordinator', 'to-supervisor'):
            self.assertEqual(self.messages('beta', box), [])
            self.assertEqual(self.messages('alpha', box), [])
        done = self.watchdog('beta')
        self.assertIn('progetto beta (brushtyler/beta): supervisore e coordinatore sono fermi',
                      done.stdout)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        # The notice to the operator of beta (#744), in its mailbox and in its state only.
        self.assertEqual(len(self.messages('beta', 'to-operator')), 1)
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        self.assertIsNotNone(self.operator_alarm('beta'))
        self.assertIsNone(self.operator_alarm('alpha'))
        # The units: one user, one mailbox and one copy per instance, with only its own ACLs.
        units = {}
        for name, box in (('alpha', alpha), ('beta', beta)):
            values = {'REPO': f'brushtyler/{name}', 'WATCHDOG_USER': f'role-watchdog-{name}',
                      'COORDINATION_DIR': str(box),
                      'WATCHDOG_OPS_DIR': f'/usr/local/lib/devloop-role-watchdog-{name}'}
            units[name] = render('host/role-watchdog-project.conf', values)
        for name, other in (('alpha', 'beta'), ('beta', 'alpha')):
            self.assertIn(f'User=role-watchdog-{name}\n', units[name])
            self.assertIn(f'ReadWritePaths={self.tmp}/coordination-{name}\n', units[name])
            self.assertNotIn(other, units[name])
        # What setup-coordinator.sh gives each watchdog: a user of its own, outside the group of
        # the roles, with ACLs on its own mailbox only, and its own drop-ins.
        copy = self.root_copy()
        (self.home / 'devloop').mkdir(parents=True)
        for name, other in (('alpha', 'beta'), ('beta', 'alpha')):
            with self.subTest(project=name):
                params = self.projects[name][2]
                params.write_text(params.read_text() + f'WATCHDOG_USER=role-watchdog-{name}\n'
                                  f'COORDINATOR_OPS_DIR={copy}\n')
                (self.tmp / f'state-{name}/config.local.toml').write_text(
                    '[roles.coordinator]\nname = "codex-coordinator"\n')
                done = self.run_script('host/setup-coordinator.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                # #751: the roles turned on of its own overlay, in its own stream.
                self.assertIn(f'[dry-run] scriverebbe {self.tmp}/state-{name}/events/roles (mode '
                              f'640, proprietario {FAKE_DEVLOOP}-{name}): supervisor=off '
                              'coordinator=on\n', out)
                self.assertNotIn(f'state-{other}/events/roles', out)
                self.assertIn('[dry-run] useradd --system --user-group --no-create-home '
                              f'--home-dir / --shell /usr/sbin/nologin role-watchdog-{name}\n',
                              out)
                acls = [line.split()[-2:] for line in out.splitlines()
                        if 'setfacl' in line and 'role-watchdog' in line
                        and 'coordination' in line]
                box = self.projects[name][0]
                # #684: the rest of the roles, and the list of the messages a role at rest has.
                self.assertEqual(acls, [[f'u:role-watchdog-{name}:--x', str(box)],
                                        [f'u:role-watchdog-{name}:--x', f'{box}/heartbeat'],
                                        [f'u:role-watchdog-{name}:--x', f'{box}/rest'],
                                        [f'u:role-watchdog-{name}:rwx', f'{box}/to-coordinator'],
                                        [f'u:role-watchdog-{name}:rwx', f'{box}/to-supervisor'],
                                        # The notice to the operator (#744): write only.
                                        [f'u:role-watchdog-{name}:-wx', f'{box}/to-operator']])
                # The sentinel of the project (#684): a user of its own, its ACLs on its mailbox
                # only, its drop-in and its service enabled.
                self.assertIn('[dry-run] useradd --system --user-group --no-create-home '
                              f'--home-dir / --shell /usr/sbin/nologin role-sentinel-{name}\n',
                              out)
                acls = [line.split()[-2:] for line in out.splitlines()
                        if 'setfacl' in line and 'role-sentinel' in line
                        and 'coordination' in line]
                self.assertEqual(acls, [[f'u:role-sentinel-{name}:--x', str(box)],
                                        [f'u:role-sentinel-{name}:-wx', f'{box}/rest'],
                                        [f'u:role-sentinel-{name}:r-x', f'{box}/to-coordinator'],
                                        [f'u:role-sentinel-{name}:r-x', f'{box}/to-supervisor']])
                self.assertIn(f'scriverebbe {self.tmp}/systemd/devloop-role-sentinel@{name}.'
                              'service.d/project.conf', out)
                self.assertIn(f'[dry-run] systemctl enable --now devloop-role-sentinel@{name}.'
                              'service\n', out)
                self.assertNotIn(f'usermod -aG {GROUP} role-watchdog', out)
                self.assertNotIn(f'coordination-{other}', out)
                self.assertIn(f'scriverebbe {self.tmp}/systemd/devloop-role-watchdog@{name}.'
                              'service.d/project.conf', out)
                self.assertIn(f'[dry-run] systemctl enable --now devloop-role-watchdog@{name}.'
                              'timer\n', out)
        # The user of the watchdog of another project is refused: it would read its mailbox.
        dropin = self.tmp / 'systemd/devloop-role-watchdog@beta.service.d/project.conf'
        dropin.parent.mkdir(parents=True)
        dropin.write_text(units['beta'])
        params = self.projects['alpha'][2]
        params.write_text(params.read_text() + 'WATCHDOG_USER=role-watchdog-beta\n')
        done = self.run_script('host/setup-coordinator.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 1)
        self.assertIn("WATCHDOG_USER 'role-watchdog-beta' è già l'utente watchdog di un'altra "
                      f'installazione di devloop dell\'host ({dropin})', done.stderr)
        self.assertEqual(self.mutating_calls(), [])


# The runbooks of the roles (#531), which start-role.sh gives as the first message.
ROLE_RUNBOOKS = {role: ROOT / 'docs' / 'devloop' / 'roles' / f'{role}.md'
                 for role in ('supervisor', 'coordinator', 'host')}
FAKE_OPERATOR = 'opsdry-operator'
# The supervisor of a second project of the same host (#629).
FAKE_SUPERVISOR_2 = 'opsdry-supervisor-2'
# The longest command the fake tmux accepts (#621): tmux 3.6 takes 15,000 bytes, not 16,500.
TMUX_COMMAND_LIMIT = 15000
# The fake of a CLI: its name, the user it runs as (the fake sudo says it), its PATH and its
# arguments, separated by NUL, in cli-args of the directory it runs in. Then, by OPS_TEST_CLI
# (#745), what the role does at its start, in the mailbox OPS_TEST_BOX: beat, the heartbeat of
# role-wait.sh; rest, its state of rest; trust, it stops on the question of the trust of the folder
# of Claude Code; silent, it stops elsewhere. The role is the one its first message names.
FAKE_CLI = '''#!/bin/sh
printf '%s\\0' "$(basename "$0")" "${OPS_TEST_AS:-}" "$PATH" "$@" > "$PWD/cli-args"
printf '%s' "${CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP-unset}" > "$PWD/cli-reap"
for last; do :; done
role=${last#You hold the role \\"}
role=${role%%\\"*}
case ${OPS_TEST_CLI:-} in
    beat) printf '%s 3600\\n' "$(date +%s)" > "$OPS_TEST_BOX/heartbeat/$role" ;;
    rest) printf '%s riposo\\n' "$(date +%s)" > "$OPS_TEST_BOX/rest/$role" ;;
    trust) printf '%s\\n' ' Accessing workspace:' '' \\
        ' Quick safety check: Is this a project you created or one you trust?' '' \\
        ' > 1. No, exit' '   2. Yes, I trust this folder' '' '' '' ;;
    silent) printf '%s\\n' 'Waiting for something else.' ;;
esac
'''


@unittest.skipIf(BASH is None, 'bash is not installed')
class StartRoleTests(OpsTestCase):
    """ops/host/start-role.sh (#531): the session of a role in tmux, as the role's user, with the
    CLI and the model of its table of ``[roles]`` (for host, the operator's choice) and its
    runbook as the first message. It runs from a copy of the checkout, so that the session of the
    agent of the host, which starts in the checkout, writes there. The host is simulated:
    ``sudo`` and ``tmux`` run the command they get, and each CLI is a fake in the role user's
    ``~/.local/bin`` that records what it received."""

    OVERLAY = ('[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
               'provider = "anthropic"\nmodel = "claude-opus-5-5"\n\n'
               '[roles.coordinator]\nname = "codex-coordinator"\nkind = "codex"\n'
               'provider = "openai"\nmodel = "gpt-6.1-sol"\n')

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_SUPERVISOR, FAKE_COORDINATOR, FAKE_OPERATOR,
                                              FAKE_SUPERVISOR_2))
        # sudo -u USER -H -- CMD runs CMD, saying the user; tmux has only the sessions the test
        # names (OPS_TEST_SESSION), and runs the command of new-session in the directory of -c.
        self.shim('sudo', '''echo "sudo $1 $2 $3 $4 $5 $6 $7 $8 $9 ${10}" >> "$OPS_TEST_CALLS"
[ "$1" = -u ] || exit 97
user=$2; shift 2
[ "$1" = -H ] && shift
[ "$1" = -- ] && shift
OPS_TEST_AS=$user exec "$@"''')
        # #621: like tmux, it refuses a command over its limit (with tmux 3.6, 15,000 bytes pass
        # and 16,500 do not); it records the size of the command of new-session and the mode of
        # the file of the first message, which the session reads and removes. #745: the session
        # it starts stays open (in .sessions), unless OPS_TEST_CLOSE; the output of its command is
        # the pane, which capture-pane gives.
        self.shim('tmux', '''echo "tmux $1 $2 $3 $4 $5 $6 $7" >> "$OPS_TEST_CALLS"
size=0
for arg in "$@"; do size=$((size + ${#arg} + 1)); done
[ "$size" -le @LIMIT@ ] || { echo 'command too long' >&2; exit 1; }
case $1 in
    has-session)
        case " ${OPS_TEST_SESSION:-} " in *" ${3#=} "*) exit 0 ;; esac
        grep -qxF -- "${3#=}" "$OPS_TEST_CALLS.sessions" 2>/dev/null && exit 0
        exit 1 ;;
    capture-pane)
        [ "$2 $3" = "-p -t" ] || exit 2
        target=${4#=}
        grep -qxF -- "${target%:}" "$OPS_TEST_CALLS.sessions" 2>/dev/null || exit 1
        cat "$OPS_TEST_CALLS.pane" 2>/dev/null
        exit 0 ;;
    new-session)
        echo "$size" >> "$OPS_TEST_CALLS.tmux-size"
        shift
        while [ $# -gt 0 ]; do
            case $1 in
                -d) shift ;;
                -s) session=$2; shift 2 ;;
                -c) dir=$2; shift 2 ;;
                *) break ;;
            esac
        done
        # The file of the first message, after env and its variables (#746: more than one).
        for arg; do
            case $arg in */.devloop-start-role-*) stat -c '%a %n' "$arg" >> "$OPS_TEST_CALLS.first-message"; break ;; esac
        done
        [ -n "${OPS_TEST_CLOSE:-}" ] || echo "$session" >> "$OPS_TEST_CALLS.sessions"
        cd "$dir" && exec "$@" >> "$OPS_TEST_CALLS.pane" 2>&1 ;;
esac
exit 2'''.replace('@LIMIT@', str(TMUX_COMMAND_LIMIT)))
        self.operator = self.home / 'operator'
        self.shim('getent', f'''if [ "$1" = passwd ] && [ "$2" = {FAKE_OPERATOR} ]; then
    echo "{FAKE_OPERATOR}:x:1002:1002::{self.operator}:/bin/bash"; exit 0
fi
[ "$1" = group ] && [ $# -eq 2 ] || exit 2
echo "$2:x:1000:"''')
        self.checkout = self.tmp / 'checkout'
        for name in ('ops/lib.sh', 'ops/host/start-role.sh', 'devloop/config.toml',
                     *(f'docs/devloop/roles/{role}.md' for role in ROLE_RUNBOOKS)):
            (self.checkout / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, self.checkout / name)
        self.state = self.tmp / 'state'
        self.state.mkdir()
        self.overlay = self.state / 'config.local.toml'
        self.overlay.write_text(self.OVERLAY)
        self.clone = self.home / 'supervisor' / 'devloop'
        self.clone.mkdir(parents=True)
        # #621: the coordinator's session starts in its clone, COORDINATOR_HOME/<repository>.
        self.coordinator_clone = self.home / 'coordinator' / 'devloop'
        (self.coordinator_clone / '.git').mkdir(parents=True)
        for home in (self.home / 'supervisor', self.home / 'coordinator', self.operator):
            for cli in ('claude', 'codex', 'agy'):
                path = home / '.local' / 'bin' / cli
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(FAKE_CLI)
                path.chmod(0o755)
        self.params_file = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       SUPERVISOR_CLONE=str(self.clone),
                                       STATE_DIR=str(self.state))
        # The mailbox of the parameters, with the heartbeats and the rest of the roles (#745).
        self.box = self.tmp / 'coordination'
        for name in ('heartbeat', 'rest'):
            (self.box / name).mkdir(parents=True)

    def start(self, *args, sudo_user=None, session='', cli='beat', close=False):
        """start-role.sh with ``args``; ``session``, the names of the sessions tmux has; ``cli``,
        what the role does at its start (FAKE_CLI); ``close``, the session closes at once."""
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH='aarch64', LC_ALL='C.UTF-8', OPS_TEST_CLI=cli,
                   OPS_TEST_BOX=str(self.box))
        for name in ('SUDO_USER', 'OPS_TEST_SESSION', 'OPS_TEST_AS', 'OPS_TEST_CLOSE',
                     'CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP'):
            env.pop(name, None)
        if sudo_user is not None:
            env['SUDO_USER'] = sudo_user
        if session:
            env['OPS_TEST_SESSION'] = session
        if close:
            env['OPS_TEST_CLOSE'] = '1'
        return subprocess.run([BASH, str(self.checkout / 'ops/host/start-role.sh'), '--params',
                               str(self.params_file), *args], capture_output=True, text=True,
                              env=env, stdin=subprocess.DEVNULL, timeout=120)

    def cli_args(self, directory):
        """What the fake CLI received: its name, its user, its PATH and its arguments."""
        name, user, path, *args = (directory / 'cli-args').read_text().split('\0')[:-1]
        return name, user, path, args

    # #629: the rule of the roles of a project, in the first message of supervisor and
    # coordinator, after the repository.
    SCOPE = (' You serve only this project: you have no channel with the roles of other projects, '
             'on this host or elsewhere.')

    def assert_prompt(self, prompt, role, repo='brushtyler/devloop'):
        scope = '' if role == 'host' else self.SCOPE
        self.assertTrue(prompt.startswith(f'You hold the role "{role}" of devloop for '
                                          f'{repo}.{scope} Your instructions are the runbook '
                                          f'below (docs/devloop/roles/{role}.md'), prompt[:300])
        self.assertTrue(prompt.endswith(ROLE_RUNBOOKS[role].read_text().rstrip('\n')))

    def launches(self):
        """The sessions tmux started."""
        return [c for c in self.mutating_calls() if c.startswith('tmux new-session')]

    def test_check_verifies_the_cli_without_starting_anything(self):
        # #753: --check, for devloop role, says whether the CLI of the table, or of --cli, is
        # ready for the user of the role, and starts nothing.
        done = self.start('--check', '--cli', 'codex', 'supervisor')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('==> Prerequisiti di codex per opsdry-supervisor', done.stdout)
        self.assertIn('  ok: codex installata (~/.local/bin/codex)', done.stdout)
        self.assertIn('  da fare: il login, interattivo: sudo -iu opsdry-supervisor, poi codex '
                      'login', done.stdout)
        self.assertIn('codex non è pronta per il supervisor (opsdry-supervisor): fare i passi '
                      'indicati (ops/README.md, «Preparare una CLI per un ruolo»).', done.stderr)
        self.assertEqual(self.launches(), [])
        home = self.home / 'supervisor'
        (home / '.claude').mkdir()
        (home / '.claude/.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'refreshToken': 'sk-ant-ort01-SECRET-753'}}))
        (home / '.claude.json').write_text(
            json.dumps({'projects': {str(self.clone): {'hasTrustDialogAccepted': True}}}))
        (home / '.claude/settings.json').write_text(
            json.dumps({'permissions': {'defaultMode': 'auto'}}))
        # The CLI of [roles.supervisor], claude.
        done = self.start('--check', 'supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('claude è pronta per il supervisor (opsdry-supervisor).', done.stdout)
        self.assertNotIn('SECRET-753', done.stdout + done.stderr)
        self.assertEqual(self.launches(), [])
        for args, why in ((('--check', 'host'), '--check host vuole --cli'),
                          (('--check', '--startup-timeout', '5', 'supervisor'),
                           '--startup-timeout non vale con --check')):
            with self.subTest(args=args):
                done = self.start(*args, sudo_user=FAKE_OPERATOR)
                self.assertEqual(done.returncode, 1)
                self.assertIn(why, done.stderr)

    def test_the_supervisor_starts_with_the_cli_and_the_model_of_its_table(self):
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        name, user, path, args = self.cli_args(self.clone)
        self.assertEqual((name, user), ('claude', FAKE_SUPERVISOR))
        self.assertTrue(path.startswith(f'{self.home}/supervisor/.local/bin:'), path)
        self.assertEqual(args[:2], ['--model', 'claude-opus-5-5'])
        self.assertEqual(len(args), 3)
        self.assert_prompt(args[2], 'supervisor')
        calls = [c.rstrip() for c in self.mutating_calls()]
        self.assertIn(f'sudo -u {FAKE_SUPERVISOR} -H -- tmux has-session -t =devloop-supervisor',
                      calls)
        self.assertIn(f'tmux new-session -d -s devloop-supervisor -c {self.clone} env', calls)
        self.assertIn(f'sudo -u {FAKE_SUPERVISOR} -H tmux attach -t devloop-supervisor',
                      done.stdout)
        # The runbook is not printed: its name stands for the first message.
        self.assertIn('claude --model claude-opus-5-5 <istruzioni: '
                      'docs/devloop/roles/supervisor.md>', done.stdout)
        self.assertNotIn('## Prohibitions', done.stdout)

    def test_the_coordinator_starts_with_the_cli_and_the_model_of_its_table(self):
        done = self.start('coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # #621: in its clone, as the supervisor, not in its home.
        name, user, path, args = self.cli_args(self.coordinator_clone)
        self.assertEqual((name, user), ('codex', FAKE_COORDINATOR))
        self.assertTrue(path.startswith(f'{self.home}/coordinator/.local/bin:'), path)
        # The sandbox and the approval the check verifies, imposed over every file of
        # configuration (findings R1-1 and R2-1 of PR #772).
        self.assertEqual(args[:-1], ['--model', 'gpt-6.1-sol', '--sandbox', 'workspace-write',
                                     '--ask-for-approval', 'on-request'])
        self.assert_prompt(args[-1], 'coordinator')
        self.assertIn(f'tmux new-session -d -s devloop-coordinator -c {self.coordinator_clone} '
                      'env', [c.rstrip() for c in self.mutating_calls()])
        self.assertFalse((self.home / 'coordinator' / 'cli-args').exists())

    def test_claude_code_does_not_stop_the_wake_up_of_the_roles_for_memory(self):
        # #746: supervisor and coordinator with Claude Code get
        # CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1 in the environment of the session, so
        # that Claude Code does not stop their wake-up when the memory of the host runs low; the
        # other CLIs, and the agent of the host, which has no wake-up, do not.
        reap = 'CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1'
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli_args(self.clone)[0], 'claude')
        self.assertEqual((self.clone / 'cli-reap').read_text(), '1')
        self.assertIn(f' {reap} sh -c ', done.stdout)
        # The session the processes came from (#753), which devloop role reads in them.
        self.assertIn(' DEVLOOP_ROLE_SESSION=devloop-supervisor ', done.stdout)
        done = self.start('coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli_args(self.coordinator_clone)[0], 'codex')
        self.assertEqual((self.coordinator_clone / 'cli-reap').read_text(), 'unset')
        self.assertNotIn(reap, done.stdout)
        # The coordinator with Claude Code, the supervisor with Antigravity.
        self.overlay.write_text(
            '[roles.supervisor]\nname = "agy-supervisor"\nkind = "agy"\n'
            'provider = "google"\nmodel = "gemini-4-argon-high"\n\n'
            '[roles.coordinator]\nname = "claude-coordinator"\nkind = "claude"\n'
            'provider = "anthropic"\nmodel = "claude-opus-5-5"\n')
        # The sessions of before are closed.
        Path(f'{self.calls}.sessions').unlink()
        done = self.start('coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli_args(self.coordinator_clone)[0], 'claude')
        self.assertEqual((self.coordinator_clone / 'cli-reap').read_text(), '1')
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli_args(self.clone)[0], 'agy')
        self.assertEqual((self.clone / 'cli-reap').read_text(), 'unset')
        # The agent of the host, with Claude Code too.
        done = self.start('host', '--cli', 'claude', '--model', 'm', sudo_user=FAKE_OPERATOR)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli_args(self.checkout)[0], 'claude')
        self.assertEqual((self.checkout / 'cli-reap').read_text(), 'unset')
        self.assertNotIn(reap, done.stdout)
        # Each session read and removed its first message, wherever it is among the arguments.
        modes = Path(f'{self.calls}.first-message').read_text().splitlines()
        self.assertEqual(len(modes), 5)
        for line in modes:
            self.assertTrue(line.startswith('600 '), line)

    def test_the_session_gets_the_channel_and_starts_from_its_startup(self):
        # #543: before the runbook, the values of this installation for the channel between the
        # roles and the coordinator's wake-up, and the start from "At startup": a new session
        # follows them without instructions from the operator.
        box = self.tmp / 'coordination'
        copy = self.tmp / 'lib/devloop-coordinator'
        supervisor_copy = self.tmp / 'lib/devloop-supervisor'
        for role, directory, inbox, outbox in (
                ('supervisor', self.clone, 'to-supervisor', 'to-coordinator'),
                ('coordinator', self.coordinator_clone, 'to-coordinator', 'to-supervisor')):
            with self.subTest(role=role):
                done = self.start(role)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                prompt = self.cli_args(directory)[3][-1]
                self.assert_prompt(prompt, role)
                channel = prompt.split('\n\n')[1]
                for value in (f'the state_dir of devloop is {self.state}',
                              f'the mailbox between supervisor and coordinator is {box} '
                              f'(group {GROUP})', f'your messages are in {box}/{inbox}/',
                              f'yours to the other role go in {box}/{outbox}/',
                              # #707: the script of the mailboxes of its root copy.
                              'the script of the mailboxes (send, list, show, done) is bash '
                              f'{copy if role == "coordinator" else supervisor_copy}/host/'
                              'mailbox.sh;',
                              # #602: the wake-up of each role.
                              f'the wake-up of the supervisor is bash {supervisor_copy}/host/'
                              'role-wait.sh --role supervisor',
                              f'the wake-up of the coordinator is bash {copy}/host/'
                              'role-wait.sh --role coordinator',
                              'Start now with the section "At startup".'):
                    self.assertIn(value, channel)
                self.assertNotRegex(channel, r'@[A-Z_]+@|\$')
                # #751: the coordinator is turned on: nothing says it is off.
                self.assertNotIn('The coordinator is turned off', prompt)
        done = self.start('host', '--cli', 'claude', '--model', 'm', sudo_user=FAKE_OPERATOR)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('mailbox between', self.cli_args(self.checkout)[3][-1])

    def test_the_coordinator_gets_the_key_dir_and_the_clone_of_its_tokens(self):
        # #565: the coordinator's session gets the key_dir of its app and the clone from which it
        # runs scripts/coordinator-token.py, as the other values of the installation, so that
        # its runbook holds no path of a host. #643: the supervisor's too, since it reads GitHub
        # with its app.
        key_dir = self.tmp / 'keys-coordinator'
        supervisor_keys = self.tmp / 'keys-supervisor'
        clone = self.coordinator_clone
        self.params_file = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       SUPERVISOR_CLONE=str(self.clone),
                                       STATE_DIR=str(self.state),
                                       COORDINATOR_KEY_DIR=str(key_dir),
                                       SUPERVISOR_KEY_DIR=str(supervisor_keys))
        done = self.start('coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('manca il clone', done.stdout)
        channel = self.cli_args(clone)[3][-1].split('\n\n')[1]
        self.assertIn(f'For the section "GitHub": the key_dir of your app (DEVLOOP_APP_KEY_DIR) '
                      f'is {key_dir}; you work in your clone {clone}, and you run '
                      f'scripts/coordinator-token.py from the clone {clone} (cd there for each '
                      'command).', channel)
        self.assertIn('Start now with the section "At startup".', channel)
        self.assertNotRegex(channel, r'@[A-Z_]+@|\$')
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        channel = self.cli_args(self.clone)[3][-1].split('\n\n')[1]
        self.assertIn(f'For the section "GitHub": the key_dir of your app (DEVLOOP_APP_KEY_DIR) '
                      f'is {supervisor_keys}; you work in your clone {self.clone}, and you run '
                      f'scripts/supervisor-token.py from the clone {self.clone} (cd there for '
                      'each command).', channel)
        self.assertNotIn('coordinator-token.py', channel)
        self.assertNotIn(str(key_dir), channel)

    def test_with_a_separate_source_the_coordinator_mints_from_the_clone_of_the_source(self):
        # #571: the managed repository does not hold scripts/coordinator-token.py; the session
        # gets the clone of the source that setup-coordinator.sh prepares. #643: the session
        # starts in the clone of the managed repository, as the supervisor's, and the tokens are
        # minted from the clone of the source, with a cd.
        source = self.home / 'coordinator' / 'devloop-source'
        managed = self.home / 'coordinator' / 'widget'
        for path in (source, managed):
            (path / '.git').mkdir(parents=True)
        self.params_file = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       SUPERVISOR_CLONE=str(self.clone),
                                       STATE_DIR=str(self.state), REPO='acme/widget',
                                       SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0')
        done = self.start('coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('manca il clone', done.stdout)
        channel = self.cli_args(managed)[3][-1].split('\n\n')[1]
        self.assertIn(f'you work in your clone {managed}, and you run '
                      f'scripts/coordinator-token.py from the clone {source} (cd there for each '
                      'command).', channel)
        self.assertIn(f'tmux new-session -d -s devloop-coordinator -c {managed} env',
                      [c.rstrip() for c in self.mutating_calls()])

    def test_without_its_clone_the_coordinator_does_not_start(self):
        # #621: the clone is the working directory of the session, never the home; without it,
        # the script stops with the step to make, setup-coordinator.sh, which clones it (#643).
        shutil.rmtree(self.coordinator_clone / '.git')
        self.refused('coordinator', says=f'manca il clone {self.coordinator_clone} di '
                     f'{FAKE_COORDINATOR}: prima setup-coordinator.sh, che lo clona '
                     '(ops/README.md, passo 10)')
        shutil.rmtree(self.coordinator_clone)
        self.refused('coordinator', says=f'manca il clone {self.coordinator_clone}')
        # With the source apart, the clone of the source too, which setup-coordinator.sh prepares.
        (self.home / 'coordinator' / 'widget' / '.git').mkdir(parents=True)
        self.params_file = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       SUPERVISOR_CLONE=str(self.clone),
                                       STATE_DIR=str(self.state), REPO='acme/widget',
                                       SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0')
        self.refused('coordinator', says=f'manca il clone {self.home}/coordinator/devloop-source '
                     f'di {FAKE_COORDINATOR}: prima setup-coordinator.sh')
        self.assertFalse(list((self.home / 'coordinator').glob('.devloop-start-role-*')))

    def test_the_sessions_of_the_project_devloop_get_the_paths_of_563(self):
        # #563: PROJECT=devloop with the users of before and the supervisor's clone written. The
        # sessions start in the clone .../devloop, with the state_dir .devloop of devloop's clone,
        # the mailbox and the wake-up of the project, the defaults of PROJECT: the script only
        # names them. The sudoers stay those of the test, so that the check of the other
        # installations reads none of the host's (#566).
        devloop = self.home / 'devloop'
        state = devloop / 'devloop' / '.devloop'
        state.mkdir(parents=True)
        (state / 'config.local.toml').write_text(self.OVERLAY)
        self.params_file = self.params(
            PROJECT='devloop', REPO='brushtyler/devloop', DEVLOOP_USER='devloop',
            AGENT_USER='devloop-agent', SUPERVISOR_USER=FAKE_SUPERVISOR,
            COORDINATOR_USER=FAKE_COORDINATOR, DEVLOOP_HOME=str(devloop),
            SUPERVISOR_CLONE=str(self.clone), COORDINATOR_OPS_DIR='', COORDINATION_DIR='',
            SUPERVISOR_OPS_DIR='')
        self.assertEqual(self.clone, self.home / 'supervisor' / 'devloop')
        box = '/var/lib/devloop-coordination-devloop'
        for role, directory in (('supervisor', self.clone),
                                ('coordinator', self.coordinator_clone)):
            with self.subTest(role=role):
                # #745: the heartbeat is in the mailbox of the defaults, which the fake CLI does
                # not write: the wait ends after a second, whatever the host has there.
                done = self.start('--startup-timeout', '1', role)
                self.assertIn(done.returncode, (0, 1), done.stdout + done.stderr)
                self.assertNotIn('tmux non ha avviato', done.stderr)
                # #629: with PROJECT=devloop too, the session has the name of the project.
                self.assertIn(f'tmux new-session -d -s devloop-{role}-devloop -c {directory} env',
                              [c.rstrip() for c in self.mutating_calls()])
                channel = self.cli_args(directory)[3][-1].split('\n\n')[1]
                for value in (f'the state_dir of devloop is {state};',
                              f'the mailbox between supervisor and coordinator is {box} ',
                              'the wake-up of the supervisor is bash /usr/local/lib/'
                              'devloop-supervisor-devloop/host/role-wait.sh --role supervisor',
                              'the wake-up of the coordinator is bash /usr/local/lib/'
                              'devloop-coordinator-devloop/host/role-wait.sh --role coordinator'):
                    self.assertIn(value, channel)
                self.assertNotIn('ssdlc', channel)
                # #565: the coordinator's key_dir and clone, the defaults of PROJECT; #643: the
                # key_dir is the set's, ~/.ghapps of the role's user.
                if role == 'coordinator':
                    self.assertIn(f'the key_dir of your app (DEVLOOP_APP_KEY_DIR) is '
                                  f'{self.home}/coordinator/.ghapps; you work in your clone '
                                  f'{self.home}/coordinator/devloop, and you run '
                                  'scripts/coordinator-token.py from the clone '
                                  f'{self.home}/coordinator/devloop (cd there', channel)

    def test_the_overlay_sets_the_table_over_the_installation(self):
        # The installation's table, with the overlay's model over it.
        config = self.checkout / 'devloop/config.toml'
        config.write_text(config.read_text().replace(
            '\n[roles]\n', '\n[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
            'provider = "anthropic"\nmodel = "claude-opus-5-5"\n\n[roles]\n', 1))
        self.overlay.write_text('[roles.supervisor]\nmodel = "claude-sonnet-5-5"\n')
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        name, _, _, args = self.cli_args(self.clone)
        self.assertEqual((name, args[:2]), ('claude', ['--model', 'claude-sonnet-5-5']))

    def test_the_agent_of_the_host_runs_the_cli_and_the_model_of_the_operator(self):
        done = self.start('host', '--cli', 'agy', '--model', 'gemini-4-argon-high',
                          sudo_user=FAKE_OPERATOR)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # In the checkout the script comes from, as the operator's user, from its home.
        name, user, path, args = self.cli_args(self.checkout)
        self.assertEqual((name, user), ('agy', FAKE_OPERATOR))
        self.assertTrue(path.startswith(f'{self.operator}/.local/bin:'), path)
        self.assertEqual(args[:3], ['--model', 'gemini-4-argon-high', '-i'])
        self.assert_prompt(args[3], 'host')
        self.assertEqual(len(self.launches()), 1)
        self.assertIn(f'-c {self.checkout} env', self.launches()[0])

    def test_a_runbook_of_any_length_reaches_the_cli_through_a_file(self):
        # #621: tmux refuses a command over about 16 KB. The first message, with a runbook of
        # 64 KB, goes in a file of the role's home (600), which the session reads and removes:
        # the CLI gets the same text, as its last argument, and the command of tmux stays short.
        # The padding keeps every runbook over 64 KB and under the limit of the kernel (below).
        for role in ROLE_RUNBOOKS:
            runbook = self.checkout / 'docs/devloop/roles' / f'{role}.md'
            runbook.write_text(ROLE_RUNBOOKS[role].read_text()
                               + ''.join(f'\nRiga {i} del runbook, con "virgolette", $HOME, '
                                         f'`backtick` e \\ barre.' for i in range(900)) + '\n')
            self.assertGreater(len(runbook.read_bytes()), 64 * 1024)
        for role, cli, home, directory, extra in (
                ('supervisor', 'claude', self.home / 'supervisor', self.clone, ()),
                ('coordinator', 'codex', self.home / 'coordinator', self.coordinator_clone, ()),
                ('host', 'agy', self.operator, self.checkout, ('--cli', 'agy', '--model', 'm'))):
            with self.subTest(role=role):
                for record in (self.calls, Path(f'{self.calls}.tmux-size')):
                    record.unlink(missing_ok=True)
                done = self.start(role, *extra, sudo_user=FAKE_OPERATOR if extra else None)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                name, _, _, args = self.cli_args(directory)
                self.assertEqual(name, cli)
                prompt = args[-1]
                self.assertEqual(args[:-1], ['--model', args[1]] + (
                    ['-i'] if cli == 'agy' else ['--sandbox', 'workspace-write',
                                                 '--ask-for-approval', 'on-request']
                    if cli == 'codex' else []))
                runbook = (self.checkout / 'docs/devloop/roles' / f'{role}.md').read_text()
                self.assertTrue(prompt.endswith('\n\n' + runbook.rstrip('\n')))
                self.assertTrue(prompt.startswith(f'You hold the role "{role}" of devloop'))
                sizes = Path(f'{self.calls}.tmux-size').read_text().split()
                self.assertEqual(len(sizes), 1)
                self.assertLess(int(sizes[0]), 2048)
                mode, path = Path(f'{self.calls}.first-message').read_text().split()[-2:]
                self.assertEqual(mode, '600')
                self.assertTrue(path.startswith(f'{home}/.devloop-start-role-{role}.'), path)
                self.assertFalse(Path(path).exists())
                self.assertEqual(list(home.glob('.devloop-start-role-*')), [])

    def test_the_first_message_up_to_the_limit_of_the_kernel(self):
        # #621: the CLIs get the first message of an interactive session only as an argument, and
        # the kernel refuses an argument over MAX_ARG_STRLEN (32 pages). Just under it, the
        # session starts with the whole text; over it (a runbook of 256 KiB), the script stops
        # before writing the file and starting tmux, instead of a session that closes at once.
        limit = 32 * os.sysconf('SC_PAGE_SIZE')
        runbook = self.checkout / 'docs/devloop/roles/supervisor.md'
        line = 'Riga del runbook, abbastanza lunga da riempirlo in fretta.\n'
        runbook.write_text(line * ((limit - 4096) // len(line)))
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        prompt = self.cli_args(self.clone)[3][-1]
        self.assertGreater(len(prompt.encode()), limit - 8192)
        self.assertTrue(prompt.endswith('\n\n' + runbook.read_text().rstrip('\n')))
        self.assertLess(int(Path(f'{self.calls}.tmux-size').read_text().split()[-1]), 2048)
        (self.clone / 'cli-args').unlink()
        self.calls.unlink()
        runbook.write_text(line * (256 * 1024 // len(line) + 1))
        self.assertGreaterEqual(len(runbook.read_bytes()), 256 * 1024)
        self.refused('supervisor', says='supera il limite del kernel per un argomento '
                     f'({limit - 1} byte): la CLI non partirebbe. Accorciare il runbook')
        self.assertEqual(list((self.home / 'supervisor').glob('.devloop-start-role-*')), [])

    def test_the_first_message_is_the_one_of_before(self):
        # #621: the text the CLI gets is the one the script built before, when it was the last
        # argument of tmux: the header, the values of the installation and the runbook, with no
        # trailing newline. #629: the header says that the role serves only this project.
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        prompt = self.cli_args(self.clone)[3][-1]
        header, channel = prompt.split('\n\n')[:2]
        self.assertEqual(header, 'You hold the role "supervisor" of devloop for '
                         f'brushtyler/devloop.{self.SCOPE} Your instructions are the runbook below '
                         f'(docs/devloop/roles/supervisor.md of the checkout {self.checkout}, '
                         'started by ops/host/start-role.sh): follow it for the whole session.')
        self.assertEqual(prompt, f'{header}\n\n{channel}\n\n'
                         + ROLE_RUNBOOKS['supervisor'].read_text().rstrip('\n'))

    def test_the_command_of_tmux_over_its_limit_is_refused_by_the_fake(self):
        # The fake tmux holds the limit of the real one: the first message of before, as the
        # last argument of new-session, would not start (#621).
        env = dict(os.environ, OPS_TEST_CALLS=str(self.calls))
        done = subprocess.run([str(self.bin / 'tmux'), 'new-session', '-d', '-s', 'x', '-c',
                               str(self.tmp), 'true', 'x' * TMUX_COMMAND_LIMIT],
                              capture_output=True, text=True, env=env, timeout=60)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('command too long', done.stderr)

    def test_a_session_that_tmux_does_not_start_leaves_no_file(self):
        self.shim('tmux', '''[ "$1" = new-session ] || exit 1
exit 1''')
        self.refused('supervisor', says='tmux non ha avviato la sessione devloop-supervisor')
        self.assertEqual(list((self.home / 'supervisor').glob('.devloop-start-role-*')), [])

    def test_dry_run_starts_nothing(self):
        done = self.start('--dry-run', 'supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('[dry-run]', done.stdout)
        self.assertIn('claude --model claude-opus-5-5 <istruzioni: '
                      'docs/devloop/roles/supervisor.md>', done.stdout)
        self.assertIn(f'sh {self.home}/supervisor/.devloop-start-role-supervisor.XXXXXX claude',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        self.assertFalse((self.clone / 'cli-args').exists())
        self.assertEqual(list((self.home / 'supervisor').glob('.devloop-start-role-*')), [])
        # #745: and it says the wait it would make.
        self.assertIn('  [dry-run] poi il primo battito del ruolo ($COORDINATION_DIR/heartbeat/'
                      'supervisor), al più 300s (--startup-timeout)', done.stdout)

    # #745: what the script prints on a session started, the paths it prints today included.
    STARTED = 'Sessione avviata: il {role} ha scritto il primo battito. Per entrarci: '

    def test_the_role_that_beats_is_started(self):
        # #745: the script waits for the first heartbeat of the role after the start, or its
        # state of rest, which role-wait.sh writes, and only then says that the session started.
        for role, user, cli in (('supervisor', FAKE_SUPERVISOR, 'beat'),
                                ('coordinator', FAKE_COORDINATOR, 'beat'),
                                ('supervisor', FAKE_SUPERVISOR, 'rest')):
            with self.subTest(role=role, cli=cli):
                Path(f'{self.calls}.sessions').unlink(missing_ok=True)
                for name in ('heartbeat', 'rest'):
                    (self.box / name / role).unlink(missing_ok=True)
                done = self.start('--startup-timeout', '5', role, cli=cli)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'  attendo il primo battito del {role} ($COORDINATION_DIR/'
                              f'heartbeat/{role}), al più 5s (--startup-timeout)\n', done.stdout)
                self.assertIn(self.STARTED.format(role=role) + f'sudo -u {user} -H tmux attach '
                              f'-t devloop-{role}\n', done.stdout)
                self.assertEqual(done.stderr, '')

    def test_the_role_that_does_not_start_is_an_error_with_the_pane(self):
        # #745: the CLI stops on the question of the trust of the folder of Claude Code and the
        # role never beats. After the limit the script does not say that the session started: it
        # exits with an error, the last lines of the pane, the question named with its default,
        # and the command to enter the session, which stays open.
        before = time.monotonic()
        done = self.start('--startup-timeout', '2', 'supervisor', cli='trust')
        # The limit counts from the second of the start (date +%s): more than 1s goes by.
        self.assertGreaterEqual(time.monotonic() - before, 1.0)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        self.assertIn('start-role.sh: il supervisor non ha scritto il primo battito '
                      '($COORDINATION_DIR/heartbeat/supervisor) entro 2s dall\'avvio: la sessione '
                      'devloop-supervisor è aperta, ma il ruolo non è partito.\n'
                      'Le ultime righe del pannello:\n'
                      '    |  Accessing workspace:\n    | \n'
                      '    |  Quick safety check: Is this a project you created or one you trust?\n'
                      '    | \n    |  > 1. No, exit\n    |    2. Yes, I trust this folder\n'
                      'La CLI è ferma sulla domanda di fiducia della cartella di lavoro', done.stderr)
        self.assertIn("l'opzione preselezionata è «No, exit»: un Invio senza scegliere l'altra "
                      'chiude la sessione.', done.stderr)
        self.assertIn(f'Per entrarci: sudo -u {FAKE_SUPERVISOR} -H tmux attach -t '
                      'devloop-supervisor (Ctrl-b d per uscire lasciandola aperta).', done.stderr)
        self.assertIn('tmux capture-pane -p -t =devloop-supervisor:',
                      [c.rstrip() for c in self.mutating_calls()])
        # The session was not closed.
        self.assertNotIn('kill-session', ' '.join(self.mutating_calls()))
        # The error names no path of the host beyond those the script prints when the session
        # starts: not the mailbox, nor the state_dir.
        Path(f'{self.calls}.sessions').unlink()
        started = self.start('supervisor')
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        def paths(text):
            # The file of the first message has a new name at each start (mktemp).
            text = re.sub(r'(\.devloop-start-role-supervisor)\.\w+', r'\1', text)
            return set(re.findall(r'/[^\s:()]+', text))
        self.assertLessEqual(paths(done.stdout + done.stderr), paths(started.stdout))
        for path in (self.box, self.state):
            self.assertNotIn(str(path), done.stdout + done.stderr)

    def test_the_lines_of_the_pane_add_no_path_of_the_host(self):
        # #745, #583: a diagnostic of the CLI in the pane names paths of the host. The error
        # shows the values of the installation as the names of their parameters and hides any
        # other absolute path: it adds none to those the script prints today.
        Path(f'{self.calls}.pane').write_text(
            f'Error reading {self.box}/settings.json: permission denied\n'
            f'See {self.home}/supervisor/.claude/logs and /var/lib/elsewhere/data.db, '
            f'or ({self.tmp}/other/file).\n'
            'Unable to open file:///var/lib/other-role/config.json, FILE://host/var/lib/x/y here.\n'
            'Config:/var/lib/other-role/config.json\n'
            f'Open file://{self.box}/settings.json\n'
            'Type /help for help; https://example.com/docs stays.\n')
        done = self.start('--startup-timeout', '1', 'supervisor', cli='silent')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('Le ultime righe del pannello:\n'
                      '    | Error reading $COORDINATION_DIR/settings.json: permission denied\n'
                      '    | See $SUPERVISOR_HOME/.claude/logs and <percorso dell\'host>, or '
                      '(<percorso dell\'host>).\n'
                      '    | Unable to open file://<percorso dell\'host>, '
                      'FILE://host<percorso dell\'host> here.\n'
                      '    | Config:<percorso dell\'host>\n'
                      '    | Open file://$COORDINATION_DIR/settings.json\n'
                      '    | Type /help for help; https://example.com/docs stays.\n'
                      '    | Waiting for something else.\n', done.stderr)
        for path in (self.box, self.home, self.tmp, '/var/lib/', 'other-role'):
            self.assertNotIn(str(path), done.stderr)

    def test_a_heartbeat_or_a_rest_of_before_in_the_same_second_is_not_the_start(self):
        # #745: the time of a heartbeat or of a rest has the precision of the second. One left by
        # the session before, in the second of the start, is not the start of the new one: the
        # CLI stopped on the question of the trust writes neither, and the script says so. The
        # first `date +%s` of the script, the start, is the second of the old file.
        now_file = Path(f'{self.calls}.now')
        self.shim('date', f'now="$OPS_TEST_CALLS.now"\n'
                          'if [ "$1" = +%s ] && [ -f "$now" ]; then cat "$now"; rm -f "$now"; '
                          'exit 0; fi\n'
                          f'exec {shlex.quote(shutil.which("date"))} "$@"')
        for name, text in (('heartbeat', '{} 3600\n'), ('rest', '{} riposo\n')):
            for cli in ('trust', 'beat'):
                with self.subTest(name=name, cli=cli):
                    for path in (Path(f'{self.calls}.sessions'), Path(f'{self.calls}.pane'),
                                 self.box / 'heartbeat/supervisor', self.box / 'rest/supervisor'):
                        path.unlink(missing_ok=True)
                    now = int(time.time())
                    (self.box / name / 'supervisor').write_text(text.format(now))
                    now_file.write_text(f'{now}\n')
                    done = self.start('--startup-timeout', '2', 'supervisor', cli=cli)
                    self.assertFalse(now_file.exists())
                    if cli == 'trust':
                        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
                        self.assertIn('Quick safety check', done.stderr)
                    else:
                        # The heartbeat the new session writes, in the same second too.
                        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                        self.assertIn(self.STARTED.format(role='supervisor'), done.stdout)

    def test_a_role_stopped_elsewhere_and_an_old_heartbeat(self):
        # #745: a heartbeat written before the start is not the role's start; a pane without the
        # question of the trust says to enter the session and see.
        (self.box / 'heartbeat/coordinator').write_text(f'{int(time.time()) - 5} 3600\n')
        done = self.start('--startup-timeout', '1', 'coordinator', cli='silent')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('Le ultime righe del pannello:\n    | Waiting for something else.\n'
                      'Entrare nella sessione per vedere dove la CLI si è fermata', done.stderr)
        self.assertNotIn('fiducia', done.stderr)
        self.assertIn(f'sudo -u {FAKE_COORDINATOR} -H tmux attach -t devloop-coordinator',
                      done.stderr)

    def test_a_session_that_closes_before_the_heartbeat_is_an_error(self):
        # #745: the CLI exits (for example with "No, exit"): the session is gone, the script stops
        # at once and says so.
        done = self.start('--startup-timeout', '60', 'supervisor', cli='silent', close=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('la sessione devloop-supervisor si è chiusa prima del primo battito del '
                      'supervisor: la CLI è uscita', done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout)

    def test_the_agent_of_the_host_is_not_waited_for(self):
        # #745: the agent of the host writes no heartbeat: the script says only that the tmux
        # session started, and that the start of the agent is not checked.
        done = self.start('host', '--cli', 'claude', '--model', 'm', sudo_user=FAKE_OPERATOR,
                          cli='silent')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Sessione tmux avviata; l'avvio dell'agent dell'host non si verifica (non "
                      f'scrive battiti). Per entrarci: sudo -u {FAKE_OPERATOR} -H tmux attach -t '
                      'devloop-host\n', done.stdout)
        self.assertNotIn('attendo', done.stdout)
        self.calls.unlink()
        (self.checkout / 'cli-args').unlink()
        self.refused('host', '--cli', 'claude', '--model', 'm', '--startup-timeout', '5',
                     sudo_user=FAKE_OPERATOR, says='--startup-timeout vale solo per supervisor e '
                     'coordinator')

    def test_the_limit_of_the_start_is_a_positive_number_of_seconds(self):
        for value in ('0', '-1', 'abc', '1.5', ''):
            with self.subTest(value=value):
                self.calls.unlink(missing_ok=True)
                self.refused('--startup-timeout', value, 'supervisor',
                             says='--startup-timeout vuole un numero intero positivo di secondi')
        self.refused('supervisor', '--startup-timeout', says='--startup-timeout vuole un numero')

    def refused(self, *args, says, **kwargs):
        done = self.start(*args, **kwargs)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn(says, done.stdout + done.stderr)
        self.assertEqual(self.launches(), [])
        for directory in (self.clone, self.home / 'coordinator', self.coordinator_clone,
                          self.checkout):
            self.assertFalse((directory / 'cli-args').exists(), directory)

    def test_without_the_table_nothing_starts(self):
        self.overlay.write_text('')
        self.refused('supervisor', says='manca la tabella [roles.supervisor]')
        self.refused('coordinator', says='manca la tabella [roles.coordinator]')

    def test_a_coordinator_turned_off_does_not_start(self):
        # #751: [roles.coordinator] taken out of the overlay, its app kept to turn it on again:
        # start-role.sh coordinator starts nothing and says that the role is off; the
        # supervisor starts, and its first message says that the coordinator is off.
        supervisor = self.OVERLAY.split('\n\n')[0] + '\n'
        self.overlay.write_text(supervisor + '\n[apps.coordinator]\napp_id = 7\n'
                                'slug = "acme-coordinator"\n')
        self.refused('coordinator', says='manca la tabella [roles.coordinator]')
        self.refused('coordinator', says='il coordinatore è spento per questo progetto (#751): '
                     "per accenderlo, [roles.coordinator] nell'overlay a servizio fermo, poi "
                     'setup-coordinator.sh e check-host.sh')
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        prompt = self.cli_args(self.clone)[3][-1]
        self.assert_prompt(prompt, 'supervisor')
        off = ('The coordinator is turned off for this project ([roles.coordinator] is not in '
               'the overlay of the state_dir): nobody reads '
               f'{self.tmp}/coordination/to-coordinator/, and the section "Without the '
               'coordinator" of the runbook says who does its part.\nValues of this '
               'installation')
        self.assertIn(off, prompt)
        self.assertIn('\n## Without the coordinator', prompt)

    def test_a_supervisor_that_is_an_agent_key_is_refused(self):
        self.overlay.write_text('[roles]\nsupervisor = "claude"\n')
        self.refused('supervisor', says='roles.supervisor non è una tabella')

    def test_the_table_decides_cli_and_model(self):
        self.refused('supervisor', '--cli', 'codex', says='--cli e --model valgono solo per host')
        self.overlay.write_text(self.OVERLAY.replace('kind = "claude"', 'kind = "bash"'))
        self.refused('supervisor', says="CLI sconosciuta: 'bash'")
        self.overlay.write_text(self.OVERLAY.replace('"claude-opus-5-5"', '"x; rm -rf /"'))
        self.refused('supervisor', says='modello non valido')

    def test_the_agent_of_the_host_needs_cli_model_and_the_operators_user(self):
        self.refused('host', '--model', 'm', sudo_user=FAKE_OPERATOR,
                     says="per host CLI e modello li sceglie l'operatore")
        self.refused('host', '--cli', 'claude', '--model', 'm', sudo_user='root',
                     says='non come root')
        self.refused('host', '--cli', 'claude', '--model', 'm', sudo_user=FAKE_SUPERVISOR,
                     says='SUPERVISOR_USER')

    def test_an_existing_session_is_not_started_again(self):
        self.refused('supervisor', session='devloop-supervisor',
                     says=f'la sessione devloop-supervisor di {FAKE_SUPERVISOR} esiste già: '
                     f'sudo -u {FAKE_SUPERVISOR} -H tmux attach -t devloop-supervisor')
        # Another name is another session: without PROJECT, the name of before.
        done = self.start('supervisor', session='devloop-supervisor-widget')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'tmux new-session -d -s devloop-supervisor -c {self.clone} env',
                      [c.rstrip() for c in self.mutating_calls()])

    def project(self, project, user, home):
        """The parameters of the project ``project`` of the host, with its supervisor ``user``
        in ``home`` (#629): its clone, its state_dir with the overlay, the fake CLIs."""
        clone = home / f'devloop-{project}'
        clone.mkdir(parents=True, exist_ok=True)
        for cli in ('claude', 'codex', 'agy'):
            path = home / '.local' / 'bin' / cli
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(FAKE_CLI)
            path.chmod(0o755)
        state = self.tmp / f'state-{project}'
        state.mkdir(exist_ok=True)
        (state / 'config.local.toml').write_text(self.OVERLAY)
        self.params_file = self.params(PROJECT=project, REPO=f'acme/{project}',
                                       SUPERVISOR_USER=user, SUPERVISOR_HOME=str(home),
                                       STATE_DIR=str(state))
        return clone

    def test_two_projects_start_the_sessions_of_the_same_role_on_one_host(self):
        # #629: the sessions of the same role of two projects of the host have distinct names,
        # devloop-<role>-<project>, each with the user of the role of its project and a first
        # message that names its repository and says that the role serves only that project.
        homes = {'widget': (FAKE_SUPERVISOR, self.home / 'supervisor-widget'),
                 'gadget': (FAKE_SUPERVISOR_2, self.home / 'supervisor-gadget')}
        for project, (user, home) in homes.items():
            with self.subTest(project=project):
                clone = self.project(project, user, home)
                # The session of the other project is there: it does not stop this one.
                other = 'gadget' if project == 'widget' else 'widget'
                done = self.start('supervisor', session=f'devloop-supervisor-{other}')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                calls = [c.rstrip() for c in self.mutating_calls()]
                self.assertIn(f'sudo -u {user} -H -- tmux has-session -t '
                              f'=devloop-supervisor-{project}', calls)
                self.assertIn(f'tmux new-session -d -s devloop-supervisor-{project} -c {clone} '
                              'env', calls)
                self.assertIn(f'sudo -u {user} -H tmux attach -t devloop-supervisor-{project}',
                              done.stdout)
                name, as_user, _, args = self.cli_args(clone)
                self.assertEqual((name, as_user), ('claude', user))
                self.assert_prompt(args[-1], 'supervisor', repo=f'acme/{project}')
        sessions = [c.split(' -s ')[1].split()[0] for c in self.launches()]
        self.assertEqual(sessions, ['devloop-supervisor-widget', 'devloop-supervisor-gadget'])

    def test_with_project_the_session_of_before_is_not_started_again(self):
        # #629: with PROJECT, a session of the role user with the name of before (devloop-<role>,
        # started before #629) is the same role: the script stops and says how to close it.
        self.project('widget', FAKE_SUPERVISOR, self.home / 'supervisor-widget')
        self.refused('supervisor', session='devloop-supervisor',
                     says=f'la sessione devloop-supervisor di {FAKE_SUPERVISOR}, con il nome di '
                     'prima di #629, esiste già: chiuderla prima (sudo -u '
                     f'{FAKE_SUPERVISOR} -H tmux kill-session -t =devloop-supervisor)')
        self.refused('supervisor', session='devloop-supervisor-widget',
                     says='la sessione devloop-supervisor-widget di '
                     f'{FAKE_SUPERVISOR} esiste già')
        # A dry run names the session it would start.
        done = self.start('--dry-run', 'supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('==> Sessione tmux devloop-supervisor-widget', done.stdout)

    def test_the_migration_prepares_the_clone_of_the_coordinator_without_source_repo(self):
        # #629, R1-3: without SOURCE_REPO, setup-coordinator.sh does not clone the managed
        # repository; the migration clones it in the coordinator's new home, as the new user,
        # and start-role.sh then starts the coordinator's session there.
        self.project('widget', FAKE_SUPERVISOR, self.home / 'supervisor-widget')
        home = self.home / 'coordinator-widget'
        for cli in ('claude', 'codex', 'agy'):
            path = home / '.local' / 'bin' / cli
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(FAKE_CLI)
            path.chmod(0o755)
        self.params_file.write_text(self.params_file.read_text()
                                    + f'COORDINATOR_HOME={home}\n')
        clone = home / 'widget'
        self.refused('coordinator', says=f'manca il clone {clone}')
        # The commands of the procedure: leggi of step 1, the clone of step 4.
        migrate = RootStepsGuideTests().section('## Utenti dei ruoli per progetto (#629)')
        commands = RootStepsGuideTests.commands(migrate, inline=False)
        leggi = [c for c in commands if c.startswith('leggi() {')]
        block = [c for c in commands if 'git clone' in c or c.startswith('repo=$(leggi')
                 or 'clone pronto' in c]
        self.assertEqual((len(leggi), len(block)), (1, 3), block)
        # The fake git records the clone and makes its .git (mkdir is a fake of the tests).
        self.shim('git', '[ "$1" = clone ] || exit 2\necho "git $* as $OPS_TEST_AS" '
                         '>> "$OPS_TEST_CALLS"\n'
                         'python3 -c "import os, sys; os.makedirs(sys.argv[1])" "$3/.git"')
        script = '\n'.join([f'ops={shlex.quote(str(self.checkout / "ops"))}',
                            f'params={shlex.quote(str(self.params_file))}', *leggi, *block])
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), LC_ALL='C.UTF-8')
        env.pop('OPS_TEST_AS', None)
        done = subprocess.run([BASH, '-c', script], capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout, 'clone pronto\n')
        self.assertIn(f'git clone https://github.com/acme/widget.git {clone} as '
                      f'{FAKE_COORDINATOR}', self.mutating_calls())
        done = self.start('coordinator')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'tmux new-session -d -s devloop-coordinator-widget -c {clone} env',
                      [c.rstrip() for c in self.mutating_calls()])
        # Run again, the clone is there: nothing is cloned twice.
        calls = len(self.mutating_calls())
        done = subprocess.run([BASH, '-c', script], capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(done.stdout, 'clone pronto\n', done.stderr)
        self.assertEqual(len(self.mutating_calls()), calls)


@unittest.skipIf(BASH is None, 'bash is not installed')
class CliReadinessTests(unittest.TestCase):
    """ops_cli_readiness of ops/lib.sh (#753): whether a CLI is ready for the user of a role, from
    the files of its home alone (installed, logged in, the trust in its working directory, an
    approval mode the operator admitted), without starting it nor using a turn of a model."""

    SECRET = 'sk-ant-oat01-SECRET-753'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='ops-ready-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / 'home'
        self.workdir = self.home / 'devloop'
        self.workdir.mkdir(parents=True)
        self.box = self.tmp / 'coordination'
        self.box.mkdir()
        for cli in ('claude', 'codex', 'agy'):
            path = self.home / '.local/bin' / cli
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('#!/bin/sh\n')
            path.chmod(0o755)

    def ready(self, cli, who='role'):
        done = subprocess.run(
            [BASH, '-c', '. "$1"; shift; ops_cli_readiness "$@"', '_', str(OPS / 'lib.sh'), cli,
             who, 'opsdry-supervisor', str(self.home), str(self.workdir), str(self.box)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
            env=dict(os.environ, LC_ALL='C.UTF-8'))
        self.assertNotIn(self.SECRET, done.stdout + done.stderr)
        return done

    def write(self, name, text):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if isinstance(text, str) else json.dumps(text))
        return path

    def claude_ready(self):
        self.write('.claude/.credentials.json',
                   {'claudeAiOauth': {'accessToken': self.SECRET, 'refreshToken': self.SECRET}})
        self.write('.claude.json',
                   {'projects': {str(self.workdir): {'hasTrustDialogAccepted': True}}})
        return self.write('.claude/settings.json', {'permissions': {'defaultMode': 'auto'}})

    CODEX = textwrap.dedent('''\
        approval_policy = "on-request"
        approvals_reviewer = "auto_review"
        sandbox_mode = "workspace-write"

        [sandbox_workspace_write]
        writable_roots = ["@BOX@"]

        [projects."@WORKDIR@"]
        trust_level = "trusted"
        ''')

    def codex_ready(self, top='', tables=''):
        self.write('.codex/auth.json', {'tokens': {'access_token': self.SECRET}})
        return self.write('.codex/config.toml', top + self.CODEX.replace(
            '@BOX@', str(self.box)).replace('@WORKDIR@', str(self.workdir)) + tables)

    def test_claude_says_each_missing_step_then_is_ready(self):
        done = self.ready('claude')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('  ok: claude installata (~/.local/bin/claude)\n', done.stdout)
        self.assertIn('  da fare: il login, interattivo: sudo -iu opsdry-supervisor, poi claude e '
                      '/login (~/.claude/.credentials.json manca)', done.stdout)
        self.assertIn(f'  da fare: la fiducia nella directory di lavoro: sudo -iu '
                      f'opsdry-supervisor, poi cd {self.workdir} e claude, e confermare la domanda '
                      'di fiducia della cartella (#745)', done.stdout)
        self.assertIn('  da fare: il modo di approvazione: la modalità auto', done.stdout)
        self.claude_ready()
        done = self.ready('claude')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.count('  ok: '), 4, done.stdout)
        self.assertNotIn('da fare', done.stdout)

    def test_claude_modes_outside_the_admitted_ones_are_refused(self):
        self.claude_ready()
        local = self.workdir / '.claude/settings.local.json'
        local.parent.mkdir()
        local.write_text(json.dumps({'permissions': {'defaultMode': 'bypassPermissions'}}))
        done = self.ready('claude')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('defaultMode = "bypassPermissions"', done.stdout)
        local.write_text(json.dumps({'permissions': {'additionalDirectories': ['/etc']}}))
        done = self.ready('claude')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("concede additionalDirectories fuori dal perimetro del ruolo: '/etc'",
                      done.stdout)
        # The mailbox between the roles is inside the perimeter.
        local.write_text(json.dumps({'permissions': {'additionalDirectories': [str(self.box)]}}))
        self.assertEqual(self.ready('claude').returncode, 0)

    def test_codex_wants_auto_review_with_the_sandbox(self):
        self.codex_ready()
        done = self.ready('codex')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('  ok: modo di approvazione: Auto-review con la sandbox attiva\n',
                      done.stdout)
        for top, tables, why in (
                ('profile = "free"\n', '[profiles.free]\nsandbox_mode = "danger-full-access"\n',
                 'sandbox_mode è "danger-full-access", non "workspace-write"'),
                ('dangerously_bypass_approvals_and_sandbox = true\n', '',
                 'dangerously_bypass_approvals_and_sandbox è attivo'),
                ('profile = "ask"\n', '[profiles.ask]\napprovals_reviewer = "user"\n',
                 'approvals_reviewer è "user", non "auto_review" (Auto-review)')):
            with self.subTest(top=top):
                self.codex_ready(top, tables)
                done = self.ready('codex')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(why, done.stdout)
        # Writes outside the perimeter, and a directory not trusted.
        config = self.codex_ready()
        config.write_text(config.read_text().replace(str(self.box), '/etc')
                          .replace('"trusted"', '"untrusted"'))
        done = self.ready('codex')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("writable_roots concede la scrittura fuori dal perimetro del ruolo: '/etc'",
                      done.stdout)
        self.assertIn(f'[projects."{self.workdir}"] trust_level = "trusted"', done.stdout)
        # The .codex/config.toml of the project overrides the home's (finding R1-1 of PR #772):
        # the check reads the configuration Codex loads in the working directory.
        self.codex_ready()
        project = self.workdir / '.codex/config.toml'
        project.parent.mkdir()
        for text, why in (
                ('sandbox_mode = "danger-full-access"\napproval_policy = "never"\n',
                 'sandbox_mode è "danger-full-access", non "workspace-write" '
                 '(~/devloop/.codex/config.toml)'),
                ('approval_policy = "never"\n',
                 'approval_policy è "never", non "on-request" (~/devloop/.codex/config.toml)'),
                ('[sandbox_workspace_write]\nwritable_roots = ["/etc"]\n',
                 "writable_roots concede la scrittura fuori dal perimetro del ruolo: '/etc' "
                 '(~/devloop/.codex/config.toml)'),
                ('profile = "free"\n[profiles.free]\nsandbox_mode = "danger-full-access"\n',
                 'sandbox_mode è "danger-full-access", non "workspace-write" (il profilo free '
                 'di ~/devloop/.codex/config.toml)'),
                ('approval_policy = [', '~/devloop/.codex/config.toml non è un TOML valido')):
            with self.subTest(project=text):
                project.write_text(text)
                done = self.ready('codex')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(why, done.stdout)
                self.assertNotIn('ok: modo di approvazione', done.stdout)
        # From the root of the project (the directory with .git) down to the working directory.
        (self.workdir / '.git').mkdir()
        sub = self.workdir / 'sub'
        (sub / '.codex').mkdir(parents=True)
        (sub / '.codex/config.toml').write_text('approvals_reviewer = "user"\n')
        project.write_text('sandbox_mode = "workspace-write"\n')
        self.workdir, workdir = sub, self.workdir
        config = self.codex_ready()
        done = self.ready('codex')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('approvals_reviewer è "user", non "auto_review" (Auto-review) '
                      '(~/devloop/sub/.codex/config.toml)', done.stdout)
        self.assertIn('in ~/.codex/config.toml, e in ~/devloop/.codex/config.toml, '
                      '~/devloop/sub/.codex/config.toml del progetto, che prevale,', done.stdout)
        # A project file with the admitted values is no problem.
        (sub / '.codex/config.toml').write_text('approvals_reviewer = "auto_review"\n')
        done = self.ready('codex')
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn('ok: modo di approvazione: Auto-review con la sandbox attiva (con '
                      '~/devloop/.codex/config.toml, ~/devloop/sub/.codex/config.toml del '
                      'progetto)', done.stdout)
        self.workdir = workdir
        config.unlink()
        # The root of the project follows project_root_markers of the home's file (finding R2-1
        # of PR #772): with a marker above the Git clone, the .codex/config.toml of that root is
        # loaded too, as Codex does.
        shutil.rmtree(self.workdir / '.codex')
        shutil.rmtree(sub)
        above = self.home / '.codex/config.toml'
        above_root = self.tmp / 'roles'
        self.workdir = above_root / 'devloop'
        (self.workdir / '.git').mkdir(parents=True)
        (above_root / '.role-root').write_text('')
        (above_root / '.codex').mkdir()
        (above_root / '.codex/config.toml').write_text(
            'sandbox_mode = "danger-full-access"\napproval_policy = "never"\n')
        for top, refused in (('', False),
                             ('project_root_markers = [".role-root"]\n', True),
                             ('project_root_markers = [".git", ".role-root"]\n', False),
                             ('project_root_markers = []\n', False)):
            with self.subTest(markers=top):
                self.codex_ready(top)
                done = self.ready('codex')
                if refused:
                    self.assertEqual(done.returncode, 1, done.stdout)
                    self.assertIn('sandbox_mode è "danger-full-access", non "workspace-write" '
                                  f'({above_root}/.codex/config.toml)', done.stdout)
                    self.assertIn('approval_policy è "never", non "on-request"', done.stdout)
                    self.assertNotIn('ok: modo di approvazione', done.stdout)
                else:
                    # The nearest marker wins; an empty list, the working directory alone.
                    self.assertEqual(done.returncode, 0, done.stdout)
        # A value that is not a list of names is refused, not guessed.
        for top in ('project_root_markers = ".role-root"\n', 'project_root_markers = [""]\n',
                    'project_root_markers = ["/srv"]\n'):
            with self.subTest(markers=top):
                self.codex_ready(top)
                done = self.ready('codex')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn('project_root_markers di ~/.codex/config.toml è', done.stdout)
                self.assertNotIn('ok: modo di approvazione', done.stdout)
        above.unlink()
        self.workdir = workdir
        # Without the login.
        self.codex_ready()
        (self.home / '.codex/auth.json').unlink()
        self.assertIn('il login, interattivo: sudo -iu opsdry-supervisor, poi codex login',
                      self.ready('codex').stdout)

    def test_agy_is_not_admitted_for_the_roles(self):
        done = self.ready('agy')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('agy non è ammessa per supervisore e coordinatore finché non è provata',
                      done.stdout)
        done = self.ready('agy', who='host')
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_a_cli_not_installed(self):
        if any(Path(d, 'codex').exists() for d in ('/usr/local/bin', '/usr/bin', '/bin')):
            self.skipTest('codex is installed on this host')
        (self.home / '.local/bin/codex').unlink()
        self.codex_ready()
        done = self.ready('codex')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('  da fare: installare codex per opsdry-supervisor', done.stdout)


class RoleRunbookTests(unittest.TestCase):
    """The runbooks of the roles (#531) and the documents that cite them."""

    def test_the_runbooks_exist_with_inputs_privileges_tasks_and_prohibitions(self):
        for role, path in ROLE_RUNBOOKS.items():
            text = path.read_text()
            with self.subTest(role=role):
                for heading in ('## Inputs', '## Privileges', '## Tasks', '## Prohibitions'):
                    self.assertIn(f'\n{heading}\n', text)
                self.assertIn('valid for any CLI', ' '.join(text.split()))
                self.assertIn(f'ops/host/start-role.sh {role}', text)

    def test_the_supervisor_runbook_says_what_to_do_without_the_coordinator(self):
        # #751: who decides the queue, whether the supervisor's issues wait for the operator,
        # and the daily summary to the operator, when [roles.coordinator] is off.
        section = docs.plan_section('docs/devloop/roles/supervisor.md',
                                    'Without the coordinator (#751)')
        docs.assert_documented(self, section, phrases=(
            '`[roles.supervisor]` on and `[roles.coordinator]` not in the overlay',
            'The first message of your session says so',
            'nobody reads `to-coordinator/`',
            '**Queue and priorities are yours.** You decide which issue goes in the queue and in '
            'which order, with the criteria of this runbook',
            'A priority label of the operator always wins',
            '**The issues you propose wait for the operator.**',
            'stays without `agent:ready` until the operator puts it in the queue',
            'An urgent case', 'tell the operator at once in `to-operator/`',
            '**A daily summary to the operator**, once a day',
            'the merges of the day', 'the work stopped, each with its reason',
            'the decisions waiting for the operator',
            'never authorize, never write `/devloop authorize`',
            'Role setups of a project'))
        # The runbook points there from the parts that send something to the coordinator.
        runbook = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        self.assertIn('the section Without the coordinator changes these three points', runbook)
        self.assertIn('your own issues wait for the operator (Without the coordinator)', runbook)

    def test_the_guide_says_when_each_setup_of_the_roles_fits(self):
        # #751: the setups of the roles of a project, with the criteria to choose one, and what
        # the host does with a role turned off.
        section = docs.plan_section('docs/devloop/guide.md', 'Role setups of a project')
        docs.assert_documented(self, section, issues=(751,), phrases=(
            'the supervisor by `[roles.supervisor]` as a table, the coordinator by '
            '`[roles.coordinator]`',
            '**Both roles**: the repository is public, the code changes devloop itself, the '
            'agents propose much work, or merges are reserved to the operator',
            '**The supervisor alone**: the operator decides the backlog and the merge is '
            'automatic (`auto`)',
            '**No role**: merge mode `strict` or `off`, or a project for trials.',
            'the issues it proposes wait for the operator\'s `agent:ready`',
            'a daily summary in `to-operator/`',
            'watch and wake only the roles turned on',
            'the watchdog alerts the operator directly',
            '`events/roles`', '`supervisor=on coordinator=off`',
            'is an error of the installation, never roles turned off',
            'the **rest** of a role turned off holds no work',
            '`ops/host/start-role.sh coordinator` starts nothing without `[roles.coordinator]`',
            'and says only that the app stays configured',
            'a coordinator turned on without its session open is an error',
            'To change the setup, stop the service'))
        self.assertIn('roles/supervisor.md#without-the-coordinator-751',
                      ' '.join(section.text.split()))

    def test_the_change_of_cli_of_the_roles_is_documented(self):
        # #753: the procedure of the operator in ops/README.md, with the preparation of a CLI,
        # the change, the way back, the recovery by hand, the stop and the setups.
        section = docs.plan_section('ops/README.md', 'Il cambio di CLI dei ruoli (#753)')
        docs.assert_documented(self, section, phrases=(
            'Il comando lo esegue solo l\'operatore, come root',
            'un ruolo non cambia mai la propria CLI',
            'L\'app GitHub del ruolo non cambia',
            'I ruoli interni di devloop (implementer, reviewer, controllo di prontezza, advisory, '
            'conclave) restano fuori',
            '### Preparare una CLI per un ruolo',
            '**Installata**', '**Il login**, interattivo e fatto dall\'operatore',
            '**La fiducia nella directory di lavoro**', '**Un modo di approvazione ammesso**',
            'Claude Code: la modalità auto', 'Codex: Auto-review con la sandbox attiva',
            'mai `--dangerously-bypass-approvals-and-sandbox`',
            'agy non è ammessa per supervisore e coordinatore finché non è provata',
            '`check-host.sh` dice per ogni utente di ruolo quali CLI sono pronte',
            'senza avviare la CLI né consumare un turno di modello',
            '### Il cambio', 'se manca qualcosa esce senza cambiare nulla, con il passo da fare',
            'salva una copia dell\'overlay',
            'lo stop aspetta che devloop finisca il tick e le azioni in corso',
            'i demoni di Codex (`codex app-server`)', 'aspettando il primo battito',
            '`journalctl -t devloop-role`',
            '`--dry-run` esegue i soli controlli, che non cambiano nulla',
            '`start-role.sh` mette nell\'ambiente della sessione `DEVLOOP_ROLE_SESSION`',
            'i processi venuti dalla sessione di un altro progetto restano',
            'un processo della CLI senza la sessione da cui viene',
            'ha un\'appartenenza incerta',
            'dalla tabella dell\'ultima copia che la contiene, con `--cli` e `--model` che ne '
            'cambiano solo `name`, `kind`, `provider` e `model`',
            'Vale la configurazione che Codex carica nel clone',
            'rifiuta il cambio prima di modificare overlay, servizio o sessioni',
            'la sessione nuova non conosce la conversazione della precedente',
            '### Tornare alla CLI di prima',
            '### Recupero a mano dopo un cambio fallito',
            'Un cambio fallito a metà non si ripristina da solo',
            '### Fermare un ruolo e cambiare assetto',
            '`$COORDINATION_DIR/rest/<ruolo>.stopped`', 'la causa «fermato dall\'operatore»',
            'archivia in `done/` i messaggi non letti di `to-coordinator/`',
            'Togliere la tabella a mano resta possibile, ma il comando è la via raccomandata'))
        # start-role.sh stays the base tool, the command the recommended way.
        readme = ' '.join((OPS / 'README.md').read_text().split())
        self.assertIn('Resta lo strumento di base; per avviare, fermare o spostare su un\'altra '
                      'CLI supervisore e coordinatore la via raccomandata è il comando dell\'host',
                      readme)
        # The step on the host, the ADR, the guide and the help of the command.
        section = docs.plan_section('ops/host/migrate.md', 'Il cambio di CLI dei ruoli (#753)')
        docs.assert_documented(self, section, phrases=(
            'il comando `devloop` nuovo, con `role`', '### Comandi', '**il pin a mano**',
            'l\'agent dell\'host non esegue `role switch`', '**Rollback**'))
        section = docs.plan_section('docs/adr/0002-ruoli-e-responsabilita.md',
                                    'Decisioni riservate all\'operatore')
        docs.assert_documented(self, section, phrases=(
            '(modificata il 2026-12-01 da #753',
            'issuecomment-7311772525', 'issuecomment-7320479853', 'issuecomment-7329826716',
            'Lo esegue solo root, come `pause`, `resume` e `maintenance`',
            'l\'app GitHub del ruolo non cambia',
            'la lettura di `to-operator/` resta a root',
            'per Claude Code la modalità auto',
            'per Codex Auto-review con la sandbox attiva',
            'agy non è ammessa per i ruoli finché non è provata'))
        section = docs.plan_section('docs/devloop/guide.md', 'Role setups of a project')
        docs.assert_documented(self, section, issues=(753,), phrases=(
            '`role disable coordinator` and `role enable coordinator`', '`role switch`',
            'ops/README.md#il-cambio-di-cli-dei-ruoli-753'))
        help_text = (OPS / 'host/devloop-command').read_text()
        for line in ('devloop [--project NOME] role status',
                     'devloop [--project NOME] role start|stop supervisor|coordinator',
                     'devloop [--project NOME] role switch supervisor|coordinator --cli claude|codex',
                     'devloop [--project NOME] role disable coordinator'):
            self.assertIn(line, help_text)
        # The runbooks: the new session after a change, the role never changes its CLI, the
        # approval modes admitted.
        for role in ('supervisor', 'coordinator', 'host'):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            with self.subTest(role=role):
                self.assertIn('does not know the conversation of the session before', text)
                self.assertIn('Auto-review', text)
                self.assertIn('changed on 2026-12-01 by #753', text)
        for role in ('supervisor', 'coordinator'):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            with self.subTest(role=role):
                self.assertIn('Never change your own CLI', text)
                self.assertIn('it starts here too, from the mailboxes and from GitHub', text)
                self.assertIn('«fermato dall\'operatore»', text)
        self.assertIn('never change your own CLI',
                      ' '.join(ROLE_RUNBOOKS['host'].read_text().split()))

    def test_the_runbooks_describe_the_channel_the_watching_and_the_startup(self):
        # #543: the channel between supervisor and coordinator (GitHub for what is tracked, the
        # mailbox for quick alerts), how each role watches, and what it does at startup.
        for role in ('supervisor', 'coordinator'):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            other = 'coordinator' if role == 'supervisor' else 'supervisor'
            with self.subTest(role=role):
                for heading in ('## At startup', f'## Channel with the {other}', '## Watching'):
                    self.assertIn(f' {heading} ', text)
                startup = text.split('## At startup')[1].split('## ')[0]
                self.assertIn(f'Read your mailbox, `to-{role}/`', startup)
                self.assertIn('the journal of the project (issue #76 for devloop)', startup)
                self.assertIn('#316 for devloop', startup)
                self.assertIn('There is no local handoff file', startup)
                channel = text.split(f'## Channel with the {other}')[1].split('## ')[0]
                for phrase in ('**On GitHub**, for what must be tracked', '`agent:needs-operator`',
                               '**The mailbox**, for quick alerts, always available, also when '
                               'GitHub', '`/var/lib/devloop-coordination`', 'group `devloop-roles`',
                               'atomic rename', 'moves it to `done/` with `done <id>`',
                               'never in the mailbox',
                               f'/usr/local/lib/devloop-{role}/host/mailbox.sh send --to {other}',
                               'the owner of the file', '`show` does not move the message'):
                    self.assertIn(phrase, channel)
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        self.assertIn('You follow the continuous stream', supervisor)
        coordinator = ' '.join(ROLE_RUNBOOKS['coordinator'].read_text().split())
        self.assertIn('You do not follow the continuous stream, which is the supervisor\'s: only '
                      'your events and a periodic check', coordinator)
        # #602: the wake-up of the roles, for each role, and what to do with a stopped role.
        self.assertIn('bash /usr/local/lib/devloop-coordinator/host/role-wait.sh --role '
                      'coordinator', coordinator)
        self.assertIn('bash /usr/local/lib/devloop-supervisor/host/role-wait.sh --role '
                      'supervisor', supervisor)
        for text in (supervisor, coordinator):
            self.assertIn('## Stopped roles', text)
            self.assertIn('devloop-role-watchdog@<project>', text)
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        self.assertIn('## Channel, watching and startup', host)
        self.assertIn('never read its messages', host)

    def test_the_coordinator_reads_and_writes_github_with_the_tokens_of_its_app(self):
        # #565: the tokens of the coordinator's app exist (#549): the runbook says how to read and
        # write with them, with the values of the first message, and no longer that it writes
        # nothing on GitHub; it cites the reserved merge and grant-round, the table of the guide,
        # the form of the commands and the attribution header.
        text = ' '.join(ROLE_RUNBOOKS['coordinator'].read_text().split())
        self.assertNotIn('write nothing on GitHub and give the operator the text', text)
        self.assertNotIn('until it exists', text)
        self.assertNotIn('a later part of the plan of #524', text)
        github = text.split(' ## GitHub ')[1].split(' ## ')[0]
        for phrase in ('`scripts/coordinator-token.py`', 'You have no `gh` login of your own',
                       'every read and every write on GitHub', 'from the clone that holds it',
                       'You work in your clone of the managed repository',
                       '`DEVLOOP_APP_KEY_DIR` set to your key_dir', '`--state-dir` on devloop\'s '
                       '`state_dir`', 'the first message of your session gives the values',
                       '--perm issues=read --perm pull_requests=read',
                       '--perm actions=read --perm checks=read',
                       '`issues=write` and `pull_requests=write`',
                       'starts with the header of AGENTS.md',
                       'the first line after the header, as in [The coordinator]'
                       '(../guide.md#the-coordinator)',
                       'never print it, never export it in an assignment',
                       'Never use the operator\'s `gh` login, the supervisor\'s app'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, github)
        # No path of a host: the values come from the first message.
        self.assertNotRegex(github, r'/home/|/var/lib/|\.ghapps')
        privileges = text.split(' ## Privileges ')[1].split(' ## ')[0]
        self.assertIn('through `scripts/coordinator-token.py`', privileges)
        tasks = text.split(' ## Tasks ')[1].split(' ## ')[0]
        for phrase in ('`/devloop merge <sha> <reason>`',
                       '(../guide.md#the-reserved-merge-of-the-coordinator)', 'daily cap',
                       '**`grant-round`** on a `round_limit` escalation to the operator, at most '
                       'one round per PR', '#553', '#529', '(../guide.md#the-coordinator)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, tasks)
        # The supervisor never mints the coordinator's tokens. #643 (S2): it reads and writes
        # GitHub with its own app, as the coordinator does, with no login of gh.
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        self.assertNotIn('coordinator-token.py', supervisor)
        github = supervisor.split(' ## GitHub ')[1].split(' ## ')[0]
        for phrase in ('`scripts/supervisor-token.py`', 'You have no `gh` login of your own',
                       'every read and every write on GitHub', '`DEVLOOP_APP_KEY_DIR` set to your '
                       'key_dir', '--perm issues=read --perm pull_requests=read',
                       '--perm actions=read --perm checks=read',
                       'never print it, never export it in an assignment'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, github)
        self.assertNotRegex(github, r'/home/|/var/lib/|\.ghapps')

    def test_the_runbooks_write_and_read_the_mailbox_with_its_script(self):
        # #707: no command by hand any more; the script of the root copy of each role, and the
        # operator's folder through the same send. MailboxTests runs the commands.
        for role in ('supervisor', 'coordinator'):
            text = ROLE_RUNBOOKS[role].read_text()
            with self.subTest(role=role):
                self.assertNotIn('mktemp', text)
                self.assertNotIn('box=/var/lib/', text)
                for command in ('list', 'show <id>', 'done <id>'):
                    self.assertIn(f'bash /usr/local/lib/devloop-{role}/host/mailbox.sh '
                                  f'{command}\n', text)
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        channel = host.split('## Channel, watching and startup')[1].split(' ## ')[0]
        for phrase in ('When the operator explicitly asks you, in this session',
                       'sudo bash <checkout>/ops/host/mailbox.sh --params <parametri> send --to',
                       'You never use `list`, `show`, `done` or `read`', 'never read its messages'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, channel)

    def test_the_anchors_between_the_ops_guide_and_the_migration_guide_resolve(self):
        # ops/ is not among the pages of test_doc_links: its anchors are checked here (#543).
        from test_doc_links import slug
        readme = (OPS / 'README.md').read_text()
        migrate = (OPS / 'host/migrate.md').read_text()

        def slugs(text):
            return {slug(h) for h in re.findall(r'^#+ (.*)$', text, re.M)}
        for source, pattern, target in ((readme, r'host/migrate\.md#([^)\s]+)\)', migrate),
                                        (readme, r'\]\(#([^)\s]+)\)', readme),
                                        (migrate, r'\]\(#([^)\s]+)\)', migrate),
                                        (migrate, r'\.\./README\.md#([^)\s]+)\)', readme)):
            for anchor in re.findall(pattern, source):
                with self.subTest(anchor=anchor):
                    self.assertIn(anchor, slugs(target))
        for anchor in ('spostare-linstallazione-su-un-altro-host-543',
                       'acl-delloverlay-e-del-file-di-progetto-543',
                       'casella-fra-i-ruoli-e-sveglia-del-coordinatore-543'):
            self.assertIn(f'(host/migrate.md#{anchor})', readme)

    def test_the_migration_guide_moves_the_installation_to_another_host(self):
        # #543: a procedure for the agent of the host, with users, keys, state_dir, project file
        # and overlay with their ACLs, mailbox, roles, services, logins of the CLIs and the final
        # check; and the warning that a file replaced with install loses its ACLs.
        migrate = (OPS / 'host/migrate.md').read_text()
        start = migrate.index("\n## Spostare l'installazione su un altro host (#543)\n")
        section = ' '.join(migrate[start:migrate.index('\n## ', start + 1)].split())
        for phrase in ("[agent dell'host](../../docs/devloop/roles/host.md)", '**Utenti**',
                       '**`state_dir`**', '**file di progetto**', "**overlay**",
                       "**Le ACL dell'overlay e del file di progetto**", '**La casella**',
                       '**Chiavi delle GitHub App**', '**Copie fissate, worktree, servizio e '
                       'sudoers**', '**Login delle CLI**', '**Verifica finale**',
                       'start-role.sh supervisor', '`coordinator-wait.sh`', '### Ordine',
                       '### Da copiare', '### Da ricreare', '### Chiavi delle GitHub App',
                       '### Dopo'):
            self.assertIn(phrase, section)
        start = migrate.index("\n## ACL dell'overlay e del file di progetto (#543)\n")
        acl = ' '.join(migrate[start:migrate.index('\n## ', start + 1)].split())
        self.assertIn('**Sostituire uno dei due file cancella le ACL.** Un `install -m 600`', acl)
        for command in ('sudo bash <checkout>/ops/host/setup-supervisor.sh',
                        'sudo bash <checkout>/ops/host/setup-coordinator.sh',
                        'sudo bash <checkout>/ops/host/check-host.sh --no-apps'):
            self.assertIn(command, acl)
        step = RootStepsGuideTests().section('## Casella fra i ruoli e sveglia del coordinatore '
                                             '(#543)')
        commands = RootStepsGuideTests.commands(step, inline=False)
        self.assertIn('for f in to-coordinator to-supervisor; do test -f "$f" && mv "$f" '
                      '"$f.prima-543"; done', commands)
        for script in ('setup-supervisor.sh', 'setup-coordinator.sh'):
            self.assertIn(f'sudo bash <checkout>/ops/host/{script}', commands)
        self.assertIn('il coordinatore** (non l\'agent dell\'host, che non legge i messaggi degli '
                      'agent)', ' '.join(step.split()))

    def test_the_agent_of_the_host_runs_only_main_and_reads_no_agent_text(self):
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        self.assertIn('**Only** these: - the procedures and the scripts already on `main`', host)
        self.assertIn('**Never** the text of issues, pull requests, comments, reviews, or the '
                      'output of the agents', host)
        self.assertIn('Check that the checkout is on `main` and equal to `origin/main`', host)
        self.assertIn('**No** writing on GitHub', host)

    def test_the_supervisor_may_grant_budget_and_capacity_only_through_their_delegations(self):
        # ADR 0005, D2 and D4: grant-budget and capacity are delegations of the supervisor,
        # and of the coordinator too since #595 (ADR 0002, precision of 2026-11-23).
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        tasks, prohibitions = supervisor.split('## Prohibitions')
        tasks = tasks.split('## Tasks')[1]
        # #611: both delegations hold in merge mode `auto` only.
        self.assertIn('Only when the operator turned the delegation on, in merge mode `auto`, '
                      'and only when every one of its conditions holds: `grant-budget`', tasks)
        self.assertIn('`[delegations] budget`', tasks)
        self.assertIn('`[delegations] capacity`', tasks)
        self.assertIn('never on a pull request implemented by your own agent', tasks)
        reserved = prohibitions.split('Never use a command reserved to the operator:')[1]
        reserved = reserved.split('.')[0]
        self.assertNotIn('grant-budget', reserved)
        self.assertNotIn('capacity', reserved)
        self.assertIn('`grant-budget` stays the operator\'s on the pull requests of your own '
                      'agent', prohibitions)
        coordinator = ' '.join(ROLE_RUNBOOKS['coordinator'].read_text().split())
        coordinator_prohibitions = coordinator.split('## Prohibitions')[1]
        reserved = coordinator_prohibitions.split('the delegated perimeter:')[1]
        reserved = reserved.split('are the operator\'s in person')[0]
        self.assertIn('`approve`, `merge-budget`, `reconcile`, `trusted_users` and the keys of '
                      'trust', reserved)
        self.assertNotIn('grant-budget', reserved)
        self.assertNotIn('capacity', reserved)

    def test_no_detail_of_the_host_in_public_texts(self):
        # #584: AGENTS.md states the rule for every published text, and each runbook recalls it
        # where its role writes: detection for the supervisor, the periodic check for the
        # coordinator, the texts meant for an issue for the agent of the host.
        agents = ' '.join((ROOT / 'AGENTS.md').read_text().split())
        self.assertIn(" ## Dettagli dell'host nei testi pubblici ", agents)
        section = agents.split(" ## Dettagli dell'host nei testi pubblici ")[1].split(' ## ')[0]
        for phrase in ('issue, commenti, PR, review, diario', 'percorsi assoluti dell\'host',
                       'nomi di file di chiave', 'nomi degli utenti di sistema dei ruoli',
                       'unità di systemd e file di sudoers', '`$STATE_DIR`, `$DEVLOOP_KEY_DIR`, '
                       '`$DEVLOOP_HOME`, `$AGENT_HOME`', 'output incollati', 'traceback',
                       '`check-host.sh`', 'Si puliscono prima di pubblicarli',
                       'percorsi del repository (come `ops/host/` o `tests/`)','i valori di un\'installazione reale',
                       'non lo ripubblica né lo cita', 'le revisioni vecchie le cancella '
                       'l\'operatore', '(docs/devloop/roles/supervisor.md)',
                       '(docs/devloop/roles/coordinator.md)', '(docs/devloop/roles/host.md)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)
        link = '](../../../AGENTS.md#dettagli-dellhost-nei-testi-pubblici)'

        def part(text, heading):
            return text.split(f' ## {heading} ')[1].split(' ## ')[0]

        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        prohibitions = part(supervisor, 'Prohibitions')
        self.assertIn('Never publish a detail of the host in your texts on GitHub, the journal '
                      '(#76 for devloop) included', prohibitions)
        self.assertIn(link, prohibitions)
        tasks = part(supervisor, 'Tasks')
        for phrase in ('**Detect the details of the host**', link,
                       'Following the stream of the events', 'of the agents, of the dispatcher, '
                       'of the operator and of the coordinator', 'alert the coordinator with a '
                       'message in the mailbox that names the text',
                       'without quoting its content', 'correct your own texts'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, tasks)
        coordinator = ' '.join(ROLE_RUNBOOKS['coordinator'].read_text().split())
        github = part(coordinator, 'GitHub')
        self.assertIn('**No detail of the host.**', github)
        self.assertIn(link, github)
        tasks = part(coordinator, 'Tasks')
        for phrase in ('**The periodic check of the details of the host**', link,
                       'at each end of the period (`periodo:`), or in the periodic summary',
                       'since your last check', 'the visible revisions',
                       'the decoded markers of devloop', 'what its detection missed, together '
                       'with the miss itself', 'without quoting its content'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, tasks)
        host = part(' '.join(ROLE_RUNBOOKS['host'].read_text().split()), 'Tasks')
        for phrase in ('a text meant for an issue', 'the names of the parameters', link,
                       'The real values stay in your local report to the operator'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, host)

    @staticmethod
    def part(text, heading):
        return text.split(f' ## {heading} ')[1].split(' ## ')[0]

    def test_the_coordinator_runbook_follows_the_operating_model_of_adr_0002(self):
        # #603: the tasks of the two precisazioni of 2026-11-23 (#594, #597, points 2, 3, 4 and
        # 5), what the coordinator decides, does not decide and with whom it talks, the channel
        # with the operator of 2026-11-24, and the notes on the code still to come.
        text = ' '.join(ROLE_RUNBOOKS['coordinator'].read_text().split())
        adr = '(../../adr/0002-ruoli-e-responsabilita.md#'
        for anchor in ('precisazione-del-2026-11-23-compiti-del-coordinatore-594)',
                       'seconda-precisazione-del-2026-11-23-modello-operativo-dei-ruoli-597)'):
            self.assertIn(adr + anchor, text.split(' ## Who you are ')[0])
        self.assertIn('A part marked "(from #N)" depends on code that issue #N adds', text)
        who = self.part(text, 'Who you are')
        for phrase in ('**responsible for the operations**', '**You decide**',
                       '**You do not decide**', '**You talk with**',
                       '`/devloop authorize`, from #607', '`open_findings`, #606',
                       '(`review_level`)', 'in place of an unavailable member (#605)',
                       '`capacity` and `grant-budget` within the caps (from #595)',
                       '`[direction] issue`, from #604', 'the issues opened by the supervisor',
                       'when it does not answer, you put the work in the queue yourself',
                       'the reserved merges that meet every condition, without a decision of '
                       'the operator on each PR (#624)',
                       'the direction, the ADRs, `AGENTS.md`, the trust policy and the powers of '
                       'the roles', 'the configuration, the caps',
                       'a merge against a negative verdict', 'only operational interface'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, who)
        channel = self.part(text, 'Channel with the operator')
        for phrase in ('**You are the operator\'s interface.**', '`to-coordinator/`',
                       'with the commands ready', 'within 15 minutes',
                       'security emergency', '**The operator does not follow the ticks.**',
                       'you follow its outcome', '`/devloop recheck`, send it to them ready',
                       'Never ask the operator to check the state of devloop or to wait for a '
                       'tick', '**Commands verified before you give them.**',
                       '`/devloop decide` and `/devloop accept-defaults` apply only when the '
                       'gaps are all `default_available`', 'a plain comment'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, channel)
        self.assertIn('coordinator-wait.sh --period 3600', self.part(text, 'Watching'))
        tasks = self.part(text, 'Tasks')
        for phrase in (
                # Stalled work (point 2).
                '**Stalled work in the queue** (point 2 of the second precisazione)',
                'every hour', 'free slots (`max_open_prs` not reached)', '`to-supervisor/`',
                'A valid reason you respect', 'take it on as an operational problem',
                'write in the journal what you decided and why', 'after 15 minutes',
                'no recent heartbeat', 'put the issues in the queue yourself',
                'tell the operator what happened and what you did', 'look for the cause',
                'opening and authorizing the issues that are needed',
                # Missing independent reviewers (point 3).
                '**Missing independent reviewers** (`review_level`',
                'remove `agent:needs-operator` and add `agent:review`',
                'Never approve with fewer reviewers than the level asks',
                'never replace a reviewer', 'more than a day',
                'wait, change the fallback model, a review of the operator',
                # Parked pull requests (point 4).
                '**Parked pull requests** (`max_parked_prs`',
                'those that touch `docs/adr/` or `AGENTS.md`', 'those with a step on the host',
                'one below the limit, raise to `priority:high`',
                '`/devloop capacity max_parked_prs <value> <duration> <reason>` (from #595)',
                '6, at most 24 hours', 'write the reason in the journal',
                # Steps on the host (point 5).
                '**Steps on the host while the operator is away**',
                'do not put it in the queue until the operator is back',
                'hold the merge with `/devloop hold`', 'Release it (`/devloop release`)',
                # Authorization and priorities.
                # Since #607 the command exists: the runbook describes it as it is.
                '**Authorize the work** (#607', '`/devloop authorize priority:<p>`',
                'wait for you in `agent:needs-coordinator`, which wakes you',
                'The authorization holds for the text you read',
                '`trust_policy` other than `none`',
                'A priority label the operator put on an issue wins',
                '**Open findings** (`open_findings`, point 3, #606;',
                '`/devloop finding <round/reviewer/ID> resolved|withdrawn <reason>`',
                'you close a finding, you never override a verdict',
                '**The conclave** (point 3, #605)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, tasks)
        prohibitions = self.part(text, 'Prohibitions')
        for phrase in ('Never decide what is the operator\'s',
                       'Never approve with fewer reviewers than the level asks',
                       'never give them a command you have not checked in the guide'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prohibitions)

    def test_the_supervisor_runbook_follows_the_operating_model_of_adr_0002(self):
        # #603: the supervisor puts in the queue only authorized work, in the coordinator's
        # order, writes every stop on purpose in the journal, opens its issues for the
        # coordinator and talks with the coordinator, not with the operator.
        text = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        self.assertIn('(../../adr/0002-ruoli-e-responsabilita.md#seconda-precisazione-del-'
                      '2026-11-23-modello-operativo-dei-ruoli-597)',
                      text.split(' ## Who you are ')[0])
        self.assertNotIn('Order the queue and its priorities', text)
        self.assertNotIn('alert the operator and the coordinator', text)
        self.assertNotIn('you tell the operator what needs a person', text)
        who = self.part(text, 'Who you are')
        for phrase in ('**You decide**: the non-critical escalations and the delegated merges',
                       'in the order the coordinator dictates', '**You do not decide**: the '
                       'priorities and the authorization of the work',
                       'nothing that is reserved to the operator',
                       'you do not put your own issues in the queue',
                       '**You talk with** the coordinator, not with the operator'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, who)
        channel = self.part(text, 'Channel with the coordinator')
        for phrase in ('**The coordinator is the operator\'s interface**',
                       'Ask the operator for no decision and give them no command to run',
                       'write to the coordinator in `to-coordinator/`',
                       'has not read one of your messages within 15 minutes',
                       'a security emergency',
                       'The journal and the escalations on GitHub stay as they are',
                       'Move each message of the coordinator to `done/` as soon as you read it'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, channel)
        tasks = self.part(text, 'Tasks')
        # Since #607 the command and the label exist: the runbook describes them as they are.
        for phrase in ('only for the authorized issues', 'with `/devloop authorize` (#607',
                       'Follow the order and the priorities the coordinator dictates',
                       '**Every stop of the queue on purpose** goes in the journal at once, with '
                       'its reason', '`agent:needs-coordinator` (#607), never `agent:ready`',
                       'Never write `/devloop authorize` yourself'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, tasks)
        prohibitions = self.part(text, 'Prohibitions')
        for phrase in ('Never set the priorities of the work, never authorize it',
                       'Never ask the operator for a decision and never give them a command'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prohibitions)

    def test_the_roles_write_to_the_operator_in_to_operator(self):
        # #663: the coordinator writes there what it left in the summary of its session, the
        # supervisor only in the two cases in which it writes to the operator directly; only the
        # operator reads it. The roles are unchanged: the supervisor still talks with the
        # coordinator.
        coordinator = ' '.join(ROLE_RUNBOOKS['coordinator'].read_text().split())
        channel = self.part(coordinator, 'Channel with the operator')
        folder = channel.split(" ### The operator's folder (#663) ")[1].split(' ### ')[0]
        for phrase in ('next to `to-supervisor/` and `to-coordinator/`',
                       'host/mailbox.sh send --to operator',
                       'the script refuses `list`, `show` and `read` of `to-operator/`',
                       'used to leave in the summary of your session',
                       'a question, a choice with its options, a report',
                       'your role and the project', 'the issue or the pull request',
                       'stay on GitHub', 'no token, key or secret, nor the details of a '
                       'vulnerability', 'only the operator', '`to-operator/done/`',
                       'You never read it'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, folder)
        self.assertIn('report it to the operator in your summary (`to-operator/`)',
                      self.part(coordinator, 'Other projects'))
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        channel = self.part(supervisor, 'Channel with the coordinator')
        folder = channel.split("**The operator's folder** (#663)")[1]
        for phrase in ('the same command (`send --to operator`)',
                       'the script refuses `list`, `show` and `read` of `to-operator/`',
                       'You write there only in the two exceptions above',
                       'everything else still goes to the coordinator in `to-coordinator/`',
                       'your role and the project', 'stay on GitHub',
                       'nor the details of a vulnerability', '`to-operator/done/`',
                       'you never read it'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, folder)
        # The step for a host with the roles already installed, from the operator's checkout.
        step = RootStepsGuideTests().section('## Cartella to-operator della casella (#663)')
        commands = RootStepsGuideTests.commands(step, inline=False)
        for script in ('setup-supervisor.sh', 'setup-coordinator.sh'):
            for dry in (' --dry-run', ''):
                self.assertIn(f'sudo bash <checkout>/ops/host/{script} --params <parametri>{dry}',
                              commands)
        self.assertIn('sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
                      commands)
        flat = ' '.join(step.split())
        for phrase in ('il pin a mano', '`to-operator/done/`', 'Nessun ruolo legge quella cartella',
                       '**Rollback**'):
            self.assertIn(phrase, flat)
        self.assertIn('(host/migrate.md#cartella-to-operator-della-casella-663)',
                      (OPS / 'README.md').read_text())

    def test_the_roles_serve_one_project_and_have_no_channel_with_other_projects(self):
        # #629: the rule of the operator of 2026-11-24 in ADR 0002, cited by ADR 0006, the
        # runbooks of the roles and the ops guide; the procedure for a host whose roles are
        # shared between projects.
        adr = ' '.join((ROOT / 'docs/adr/0002-ruoli-e-responsabilita.md').read_text().split())
        anchor = 'precisazione-del-2026-11-24-ruoli-per-progetto-629'
        section = adr.split(' ### Precisazione del 2026-11-24: ruoli per progetto (#629) ')[1]
        section = section.split(' ## ')[0]
        for phrase in ('https://github.com/brushtyler/devloop/issues/629#issuecomment-7138340811',
                       '**Supervisore e coordinatore sono per progetto.**',
                       '**Nessun canale fra i ruoli di progetti diversi**',
                       '**Un progetto usa un altro progetto come farebbe chiunque**',
                       '**Lo sviluppo a cavallo di più repository**',
                       '**Un utente di sistema per ruolo e per progetto** (R1, scelta (b))',
                       f'(../../ops/host/migrate.md#utenti-dei-ruoli-per-progetto-629)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)
        self.assertIn(f'(#{anchor})', adr.split(' ## Contesto ')[0])
        adr6 = (ROOT / 'docs/adr/0006-devloop-su-altri-repository.md').read_text()
        self.assertIn(f'(0002-ruoli-e-responsabilita.md#{anchor})',
                      adr6.split('### 3.8 Più progetti sullo stesso host')[1].split('\n### ')[0])
        link = f'(../../adr/0002-ruoli-e-responsabilita.md#{anchor})'
        for role in ('supervisor', 'coordinator'):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            with self.subTest(role=role):
                other = self.part(text, 'Other projects')
                for phrase in (link, 'You have no channel with the roles of other projects',
                               'never read or write the mailbox of another project',
                               "the roles of devloop's", 'a defect of devloop itself',
                               'the public links that show',
                               "The operator decides whether to open an issue on devloop's "
                               'repository'):
                    self.assertIn(phrase, other)
                self.assertIn('Never write to the roles of another project',
                              self.part(text, 'Prohibitions'))
                self.assertIn(f'with `PROJECT`, `{role}-<project>`', self.part(text, 'Who you are'))
        self.assertIn('report it to the operator in your summary',
                      self.part(' '.join(ROLE_RUNBOOKS['coordinator'].read_text().split()),
                                'Other projects'))
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        other = self.part(host, 'Other projects')
        for phrase in (link, 'report it to the operator', "never to the roles of devloop's "
                       'repository', 'A note of yours in the mailbox of a project other than the '
                       "one you are working for is written only on the operator's explicit "
                       'request'):
            self.assertIn(phrase, other)
        self.assertIn('Never write in the mailbox of another project without the operator\'s '
                      'explicit request', self.part(host, 'Prohibitions'))
        readme = (OPS / 'README.md').read_text()
        self.assertIn(f'(../docs/adr/0002-ruoli-e-responsabilita.md#{anchor})', readme)
        self.assertIn('(host/migrate.md#utenti-dei-ruoli-per-progetto-629)', readme)
        self.assertIn('sudo -u supervisor-widget -H tmux attach -t devloop-supervisor-widget',
                      readme)
        # The procedure: the projects that move first, the keys moved, the ACLs of the shared
        # users removed, the logins of the operator, the check and the sessions.
        migrate = RootStepsGuideTests().section('## Utenti dei ruoli per progetto (#629)')
        commands = RootStepsGuideTests.commands(migrate, inline=False)
        steps = ['cp -p "$params" "$copie/params.env"', 'sed -i -E',
                 'systemctl stop "devloop-role-watchdog@$progetto.timer"',
                 'sudo bash <checkout>/ops/host/setup-supervisor.sh --params "$params" --dry-run',
                 'sudo bash <checkout>/ops/host/setup-coordinator.sh --params "$params"',
                 'chgrp -R', 'mv -n -t "$nuova"', 'setfacl -x',
                 'sudo bash <checkout>/ops/host/check-host.sh --params "$params" --no-apps']
        at = -1
        for step in steps:
            with self.subTest(step=step):
                found = [i for i, c in enumerate(commands) if i > at and step in c]
                self.assertTrue(found, commands)
                at = found[0]
        flat = ' '.join(migrate.split())
        for phrase in ('**prima i progetti che si separano**', '**Login e token, dell\'operatore**',
                       '`COORDINATION_GROUP=devloop-roles`', '`devloop-supervisor-devloop`',
                       '**Rollback**'):
            self.assertIn(phrase, flat)
        # R1-3: without SOURCE_REPO the coordinator's clone, in the new home, after its setup
        # (StartRoleTests runs it).
        clone = [i for i, c in enumerate(commands) if 'git clone' in c]
        setup = commands.index('sudo bash <checkout>/ops/host/setup-coordinator.sh --params '
                               '"$params"')
        self.assertEqual(len(clone), 1)
        self.assertGreater(clone[0], setup)
        # The old clones are removed only once the rollback is no longer needed (R1-4).
        removal = [i for i, c in enumerate(commands) if c.startswith('rm -rf')]
        rollback = migrate.index('**Rollback**')
        self.assertTrue(removal)
        self.assertLess(migrate.index('10. **Pulizia'), rollback)
        # R1-4: the scripts of this version refuse the shared users even with the parameters
        # of before (DryRunTests, test_the_sudoers_of_the_coordinator_gives_the_role_of_its_
        # project): the rollback first goes back to the scripts of before, then restores keys,
        # ACLs and parameters and runs those scripts.
        back = RootStepsGuideTests.commands(migrate[rollback:], inline=False)
        steps = ['tmux kill-session -t "=devloop-supervisor-$progetto"',
                 "versione=$(git -C <checkout> rev-parse 'origin/main^{/^Merge pull request #641 }^1')",
                 'git -C <checkout> checkout --detach "$versione"',
                 'mv -n -t "$vecchia"', 'setfacl -x "u:$nsup"',
                 'cp -p "$copie/params.env" "$params"',
                 'sudo bash <checkout>/ops/host/setup-supervisor.sh --params "$params"',
                 'sudo bash <checkout>/ops/host/setup-coordinator.sh --params "$params"',
                 'chgrp -R "$(prima COORDINATION_GROUP)"']
        at = -1
        for step in steps:
            with self.subTest(rollback=step):
                found = [i for i, c in enumerate(back) if i > at and step in c]
                self.assertTrue(found, back)
                at = found[0]
        # The values of this version are read before the checkout of the version of before.
        self.assertLess(max(i for i, c in enumerate(back) if c.startswith(('nsup=', 'nsupkd='))),
                        min(i for i, c in enumerate(back) if 'checkout --detach' in c))
        self.assertIn('per **tutti i progetti dell\'host** passati da questa sezione, compreso '
                      'quello che resta', ' '.join(migrate[rollback:].split()))

    def test_the_roles_keep_to_the_maintenance_of_the_host(self):
        # #706, choice M4: the agent of the host and the operator open and close the maintenance
        # of #705, as step zero and last step of the sections of migrate.md; the supervisor
        # neither touches the service nor pins during it; the coordinator checks the outcome.
        anchor = 'precisazione-del-2026-11-27-la-manutenzione-dellhost-706'
        adr = ' '.join((ROOT / 'docs/adr/0002-ruoli-e-responsabilita.md').read_text().split())
        self.assertIn(f'(#{anchor})', adr.split(' ## Contesto ')[0])
        section = adr.split(" ### Precisazione del 2026-11-27: la manutenzione dell'host (#706) ")[1]
        section = section.split(' ## ')[0]
        for phrase in ('https://github.com/brushtyler/devloop/issues/706#issuecomment-7215503809',
                       '**La manutenzione è il terzo motivo dello stesso meccanismo**',
                       "**La aprono e la chiudono l'agent dell'host e l'operatore** (M4)",
                       '**I ruoli la leggono dallo stato** (M1 di #705)', '**Il supervisore**',
                       '**Il coordinatore**', 'la pausa vince', 'Non la chiude mai',
                       '(../../ops/host/migrate.md#ogni-cambio-con-un-passo-sullhost)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)
        link = f'(../../adr/0002-ruoli-e-responsabilita.md#{anchor})'
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        part = self.part(host, 'The maintenance of the host')
        for phrase in (link, '**Step zero**', '**Last step**',
                       '`devloop --project <project> maintenance start "<sections>"`',
                       '`devloop --project <project> maintenance end`',
                       'within the same request of the operator', 'without asking for another',
                       'You never use it for anything else', 'you never touch `rest/pause`',
                       'a pause in progress stops you', 'adds no message in the mailboxes',
                       'leaves the maintenance open',
                       '(../../../ops/host/migrate.md#ogni-cambio-con-un-passo-sullhost)'):
            with self.subTest(host=phrase):
                self.assertIn(phrase, part)
        self.assertIn('Never open or close the maintenance of the host (#705) outside a section',
                      self.part(host, 'Prohibitions'))
        self.assertIn('**No** writing on GitHub', self.part(host, 'Privileges'))
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        part = self.part(supervisor, 'Maintenance of the host')
        for phrase in (link, '`manutenzione:`', '`finita`', 'as in the pause',
                       'no `systemctl start`, `stop` or `restart` of the service, and no pin',
                       'This is the second defence', 'the first is in the code (#705)'):
            with self.subTest(supervisor=phrase):
                self.assertIn(phrase, part)
        self.assertIn('never start, stop or restart the service, nor pin',
                      self.part(supervisor, 'Prohibitions'))
        coordinator = ' '.join(ROLE_RUNBOOKS['coordinator'].read_text().split())
        part = self.part(coordinator, 'Maintenance of the host')
        for phrase in (link, '`manutenzione:`', 'do not diagnose them',
                       '**At the end** (`finita`), or at the expiry (`scaduta`)',
                       'the automatic pin resumed', 'the wake-ups active',
                       '`check-host.sh --read-only`', '`to-operator/`',
                       '**At the expiry without an end** (`scaduta`)', 'notify --key coordinator:',
                       'You never end it yourself'):
            with self.subTest(coordinator=phrase):
                self.assertIn(phrase, part)
        self.assertIn('Never open or close the maintenance of the host (#705)',
                      self.part(coordinator, 'Prohibitions'))
        for role in ('supervisor', 'coordinator'):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            with self.subTest(role=role):
                self.assertIn('- **In maintenance** (#705)', self.part(text, 'Stopped roles'))
        # The rule written once in migrate.md, with the operator who may use it too.
        rule = ' '.join(RootStepsGuideTests().section("### Ogni cambio con un passo sull'host")
                        .split())
        for phrase in (f'(../../docs/adr/0002-ruoli-e-responsabilita.md#{anchor})',
                       '**passo zero**', '**ultimo passo**', '**durante la manutenzione**',
                       '`devloop --project <progetto> maintenance start "<sezioni>"`',
                       '`devloop --project <progetto> maintenance end`',
                       '`devloop --project <progetto> pin origin/main`',
                       "l'agent dell'host, nella stessa richiesta dell'operatore",
                       "e l'operatore, quando esegue un passo lui stesso",
                       'anche per quelle che non la ripetono', 'lascia la manutenzione aperta',
                       '(../../docs/devloop/roles/host.md#the-maintenance-of-the-host)'):
            with self.subTest(rule=phrase):
                self.assertIn(phrase, rule)

    def test_the_format_of_the_sections_of_the_maintenance(self):
        # #734: the general rule and the runbook of the agent of the host say what `maintenance
        # start` accepts (one argument, one line, at most 300 characters, the limits the host
        # command checks), how the titles are joined, the single quotes for titles with backticks
        # or `$`, and that beyond the limit the step stops for the operator.
        command = (OPS / 'host/devloop-command').read_text()
        self.assertIn('[ $# -eq 3 ]', command)
        self.assertIn('[ "${#sections}" -le 300 ]', command)
        rule = ' '.join(RootStepsGuideTests().section("### Ogni cambio con un passo sull'host")
                        .split())
        zero = rule[rule.index('**passo zero**'):rule.index('**durante la manutenzione**')]
        for phrase in ('**un solo argomento, su una riga, di al massimo 300 caratteri**',
                       'senza caratteri di controllo', '(#734)', 'senza il prefisso `## `',
                       'uniti su una riga', 'Con una locale non UTF-8 la shell conta i byte',
                       'come sostituzione di comando', 'se i titoli contengono backtick o `$`',
                       "fra virgolette singole (`'<sezioni>'`)", "scritto `'\\''`",
                       'Oltre il limite `start` si rifiuta',
                       'non si divide il passo in più manutenzioni',
                       "ci si ferma e si chiede all'operatore"):
            with self.subTest(rule=phrase):
                self.assertIn(phrase, zero)
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        part = self.part(host, 'The maintenance of the host')
        step = part[part.index('**Step zero**'):part.index('**During it**')]
        for phrase in ('**one argument, on one line, of at most 300 characters**', '(#734)',
                       'without the `## ` prefix', 'joined on one line',
                       'as a command substitution', 'contain backticks or `$`',
                       "within single quotes (`'<sections>'`)", "as `'\\''`",
                       'Beyond the limit `start` refuses',
                       'split the step into several maintenances', 'stop and ask the operator'):
            with self.subTest(host=phrase):
                self.assertIn(phrase, step)

    def test_the_documents_cite_the_runbooks(self):
        readme = (OPS / 'README.md').read_text()
        guide = (ROOT / 'docs' / 'devloop' / 'guide.md').read_text()
        for role in ROLE_RUNBOOKS:
            with self.subTest(role=role):
                self.assertIn(f'(../docs/devloop/roles/{role}.md)', readme)
                self.assertIn(f'(roles/{role}.md)', guide)
        # The index of devloop's documents leads to them through the guide.
        self.assertIn('their runbooks in [the guide](devloop/guide.md#who-does-what)',
                      (ROOT / 'docs' / 'devloop.md').read_text())
        # The agent of the host is cited where the steps on the host are described.
        self.assertIn('(../../docs/devloop/roles/host.md)', (OPS / 'host/migrate.md').read_text())
        self.assertIn('\n## I quattro ruoli\n', readme)
        self.assertIn('sudo bash ops/host/start-role.sh supervisor', readme)
        self.assertIn('start-role.sh            avvia in tmux', readme)


if __name__ == '__main__':
    unittest.main()
