"""The shared part of the tests of ``ops/`` (#977, #1017): the constants, the functions and the
base class ``OpsTestCase`` that ``tests/test_ops.py`` and the modules ``tests/test_ops_<topic>.py``
split from it import.

The scripts run in those tests only with ``--dry-run`` and on temporary directories: a ``PATH``
of shims records any command that would change the host (``sudo``, ``apt-get``, ``useradd``, …),
and the tests check that none ran.
"""
import getpass
import grp
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from devloop import apps

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / 'ops'
SCRIPTS = ('host/setup-devloop.sh', 'host/setup-supervisor.sh', 'host/setup-agent-user.sh',
           'host/setup-project.sh', 'host/apply-params.sh',
           'host/check-host.sh', 'host/clean-agent-tmp.sh',
           'host/start-role.sh',
           'host/role-wait.sh', 'host/role-watchdog.sh',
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
FAKE_SENTINEL = 'opsdry-sentinel'
# check-host.sh for a project whose overlay declares no coordinator (#571).
NO_COORDINATOR = ('  ok: {overlay} non dichiara né [apps.coordinator] né [roles.coordinator]: '
                  'nessun coordinatore per questo progetto\n')
# What the fakes of the CLIs print, as a model would: check-host.sh never shows it (#530).
MODEL_TEXT = 'MODEL-TEXT-4c1d9e'
# The real stat, which the fakes of ``stat`` call for any other path.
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
            # The parameters of the retired coordinator (ADR 0013, step 5) are read no more
            # (#994): none here. The mailbox between the roles (#543), with a group the user of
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
                      AGENT_SUDOERS_FILE=str(sudoers / 'devloop-agent-widget'))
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


# #787: the section of ops/host/migrate.md that the warnings of check-host.sh, the cleanup script
# and the step on the host name.
SHARED_TMP_SECTION = 'Il /tmp condiviso e le cache degli agent (#787)'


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
