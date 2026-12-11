"""The shared part of the tests of ``ops/`` (#977, #1017): the constants, the functions and the
base classes ``OpsTestCase`` and ``DevloopCommandCase`` (#1022) that ``tests/test_ops.py`` and
the modules ``tests/test_ops_<topic>.py`` split from it import.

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
import time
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


class DevloopCommandCase(OpsTestCase):
    """The devloop command of the host (#588), ops/host/devloop-command as setup-devloop.sh
    renders it, on a temporary directory of the projects. Fakes: ``id -u`` says ``OPS_TEST_UID``
    (root by default), ``stat`` shows the directory of the projects and its files as owned by
    ``OPS_TEST_OWNER`` (root by default) with their real mode, and ``sudo`` records its directory
    and its arguments instead of running anything.

    The base of the classes of its tests, split by topic (#977): ``DevloopCommandPauseTests`` of
    ``tests/test_ops_command_pause.py`` and ``DevloopCommandTests`` of
    ``tests/test_ops_command_role.py``, with the helpers both use."""

    def setUp(self):
        super().setUp()
        self.projects = self.tmp / 'projects'
        self.projects.mkdir()
        self.projects.chmod(0o755)
        self.command = self.tmp / 'devloop'
        # The lock of the periodic restart of a project (#950) in self.tmp, not in /run.
        text = render('host/devloop-command', {'DEVLOOP_PROJECTS_DIR': str(self.projects)})
        old = '\nROLE_RESTART_LOCK_DIR=/run\n'
        self.assertIn(old, text)
        self.command.write_text(text.replace(
            old, f'\nROLE_RESTART_LOCK_DIR={shlex.quote(str(self.tmp))}\n'))
        self.sudo = self.tmp / 'sudo-args'
        self.shim('id', '[ "$1" = -u ] && echo "${OPS_TEST_UID:-0}"')
        projects = shlex.quote(str(self.projects))
        self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {projects}|{projects}/*)
        echo "${{OPS_TEST_OWNER:-0}} $({shlex.quote(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
exec {shlex.quote(STAT)} "$@"''')
        self.measure_log = self.tmp / 'measure-calls'
        self.shim('sudo', self.launcher_shim())

    def launcher_shim(self):
        """What ``sudo`` does for the launcher: records its directory and its arguments (the
        last call); a call of ``devloop measure`` (#838) also goes, after the launcher, to
        ``self.measure_log``, one per line, and fails when ``self.tmp/measure-fails`` exists."""
        log, fails = shlex.quote(str(self.measure_log)), shlex.quote(str(self.tmp / 'measure-fails'))
        return f'''printf "%s\\0" "$PWD" "$@" > {shlex.quote(str(self.sudo))}
all="$*"
case " $all " in
    *" measure "*) printf '%s\\n' "measure ${{all#* measure }}" >> {log}; [ ! -e {fails} ] ;;
esac'''

    def measure_calls(self):
        return self.measure_log.read_text().splitlines() if self.measure_log.exists() else []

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
        """The lock of ``role``'s wait held, as role-wait.sh holds it: flock, which ends, and
        releases the lock, when its child ends. The flock process."""
        lock = self.rest / f'{role}.lock'
        lock.touch()
        proc = subprocess.Popen(['flock', '-x', str(lock), 'sleep', '60'])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        deadline = time.time() + 10
        while subprocess.run(['flock', '-n', '-s', str(lock), 'true']).returncode == 0:
            self.assertLess(time.time(), deadline, 'the lock is not held')
            time.sleep(0.05)
        return proc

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
{self.launcher_shim()}''')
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

    def roles_off_of_root(self, roles='supervisor'):
        """The pause and the roles off of root, as pause --roles-off leaves them."""
        start = int(time.time()) - 600
        (self.rest / 'pause').write_text(f'{start} pausa\n')
        (self.rest / 'roles-off').write_text(f'{start} ruoli-spenti {roles}\n')
        self.as_root(self.rest / 'pause', self.rest / 'roles-off')
        return start
