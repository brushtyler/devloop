"""The shared part of the tests of ``ops/`` (#977, #1017): the constants, the functions and the
base classes ``OpsTestCase``, ``DevloopCommandCase`` (#1022) and ``CheckHostCase`` (#1024) that
the modules ``tests/test_ops_<topic>.py`` split from ``tests/test_ops.py`` import.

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

from devloop import agentuser, apps

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / 'ops'
SCRIPTS = ('host/setup-devloop.sh', 'host/setup-supervisor.sh', 'host/setup-agent-user.sh',
           'host/setup-project.sh', 'host/apply-params.sh',
           'host/check-host.sh', 'host/clean-agent-tmp.sh', 'host/playwright-browsers.sh',
           'host/start-role.sh', 'host/compact-trial.sh',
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
FAKE_DEVLOOP = 'opsdry-devloop'
# check-host.sh for a project whose overlay declares no coordinator (#571).
NO_COORDINATOR = ('  ok: {overlay} non dichiara né [apps.coordinator] né [roles.coordinator]: '
                  'nessun coordinatore per questo progetto\n')
# What the fakes of the CLIs print, as a model would: check-host.sh never shows it (#530).
MODEL_TEXT = 'MODEL-TEXT-4c1d9e'
# The runbooks of the roles (#531), which start-role.sh gives as the first message.
ROLE_RUNBOOKS = {role: ROOT / 'docs' / 'devloop' / 'roles' / f'{role}.md'
                 for role in ('supervisor', 'host')}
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
    # The prefix of the temporary directory: a test may fix one with the words the filters of
    # the lines look for, as the random suffix of mkdtemp may give (#1220).
    tmp_prefix = 'ops-test-'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix=self.tmp_prefix))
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

    def without_tmp(self, line):
        """``line`` with the temporary directory as ``<tmp>``: the filters of the lines on short
        words do not depend on its random name (#1220)."""
        return line.replace(str(self.tmp), '<tmp>')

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


# #787: the section of ops/host/migrate.md that the warnings of check-host.sh, the cleanup script
# and the step on the host name.
SHARED_TMP_SECTION = 'Il /tmp condiviso e le cache degli agent (#787)'


def write_maintenance(path, start, expiry='-', sections='Il riposo dei ruoli (#684)'):
    """``path``, the file of the maintenance of the host, with ``<start> manutenzione <expiry>
    <sections>``, written as ``put_maintenance`` of ops/host/devloop-command writes it: a
    temporary beside it, 644, then a rename over it (#1235). A wait that reads it meanwhile finds
    the old line or the new one, never the empty file that the truncation of ``Path.write_text``
    leaves for an instant, which ``ops_maintenance`` takes for no maintenance (``finita``)."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix='.maintenance-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as fh:
            fh.write(f'{start} manutenzione {expiry} {sections}\n')
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def host_maintenance(case, rest_dir, start, expiry='-', sections='Il riposo dei ruoli (#684)',
                     root=True):
    """The maintenance of the host (#705), ``rest_dir/maintenance``, ``<start> manutenzione
    <expiry> <sections>``, as the devloop command of the host writes it as root
    (``write_maintenance``). As for ``operator_pause``, with ``root`` a fake ``stat`` shows it
    (and the pause beside it, if any) as root's."""
    path = write_maintenance(Path(rest_dir) / 'maintenance', start, expiry, sections)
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


class CheckHostCase(OpsTestCase):
    """check-host.sh on a temporary installation: key permissions, ACLs and the service.

    The base of the classes of its tests, split by topic (#977): ``CheckHostInstallationTests``
    of ``tests/test_ops_check_host.py``, ``CheckHostClisTests`` of
    ``tests/test_ops_check_host_clis.py``, ``CheckHostRolesTests`` of
    ``tests/test_ops_check_host_roles.py`` and ``CheckHostKeysTests`` of
    ``tests/test_ops_check_host_keys.py``, with the helpers more than one uses."""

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
        rest (#684). Not to-coordinator/ of the retired coordinator, gone since #994."""
        return [self.box] + [self.box / name / sub
                             for name in ('to-supervisor', 'to-operator')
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
                  if 'ERRORE' in line and 'sudoers' not in self.without_tmp(line)
                  and line not in roots and line != home and line not in cli_dirs]
        return done, errors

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
