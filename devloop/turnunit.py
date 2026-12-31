"""Each turn in a transient systemd unit (ADR 0011, issue #742).

With ``[agent_user] turn_helper`` set, the dispatcher starts every turn of the agent CLIs and the
test command (D2) through the root helper of the host (``ops/host/turn-unit.sh``, installed by
``ops/host/setup-agent-user.sh`` in ``TURN_HELPER``), with ``sudo -n`` and no ``SETENV``: the
helper runs the command as the agent user in a transient service of the system manager,
``devloop-turn-<project>-<id>.service`` in ``devloop-turns.slice``. The helper alone fixes the
user, the memory limits, the slice, ``InaccessiblePaths=``, the private ``/tmp``,
``/var/tmp``, ``/dev/shm``, PID and IPC namespaces, and ``NoNewPrivileges=``; from devloop it
takes only the id of the turn, the working directory (under ``<state_dir>/worktrees``), the
variables of the isolated environment whose names are in ``ENV_NAMES`` (or match
``ENV_PATTERNS``: the environment of a unit is readable by every user, it holds no secret), and
the command, one of the CLIs of the agent user or ``/usr/bin/bash``.

- **Start.** ``TurnUnits.command``: the argv of ``sudo -n -- <helper> start <id> <workdir>
  [--env NAME=VALUE]... -- <argv>``. The helper runs ``systemd-run --wait --pipe``: the turn's
  stdin, stdout and stderr pass to the dispatcher as before, and the exit status is the
  command's. Once the unit has ended, the helper reads its ``Result=``, makes sure its cgroup is
  empty, removes the unit and the turn's ``/tmp``, and writes one last line on stderr
  (``MARKER``) with the result: ``split_outcome`` takes it away from the output.
- **Stop.** A timeout, a stall ``abort`` or a cancellation stops the unit through the helper
  (``TurnUnits.stop``, ``systemctl stop``): every process of its cgroup is killed, also one that
  left the process group or the session of the turn. A stop of the service of devloop does not
  reach the unit (#895): no ``PartOf=``, so the dispatcher, the only one ``SIGTERM`` reaches
  (``KillMode=mixed``), waits for its turns to end.
- **The proof** (ADR 0001, constraint 5). After every run, before the check of the files of the
  worktree, ``TurnUnits.prove_closed`` asks the helper whether the unit is stopped and its cgroup
  empty; without that proof the turn raises ``TurnNotClosed``: the dispatcher escalates it as
  the failure of its step (class ``failure``, critical, first among the failures of a review
  round), and the worktree is kept as it is.
- **Memory.** A unit stopped by the kernel's OOM killer (``Result=oom-kill``, ``OOMPolicy=stop``)
  is an ``agents.TurnMemoryExceeded``, a ``tool_failure`` with its reason and the limit in
  force, never retried by itself nor passed to a fallback model (D4); a test command stopped so
  fails with the same reason in its output. The reason names the limit that made the OOM killer
  act (#1174), from the ``oom_limit`` of the helper's line (the ``oom_memcg`` of the kernel's
  ``oom-kill`` line for the unit): the turn's own (``turn``), the one the turns of the host
  share (``turns``, ADR 0011, 2.2), none because the memory of the whole host ran out
  (``host``, #1233: the kernel's line has ``global_oom`` and ``CONSTRAINT_NONE``), or none
  established (``unknown``, or a helper without the field), which the reason says. The kernel's
  line stays in the journal of the host.
- **Processes.** The stall check and the measures of the tests read the processes of the turn
  from the cgroup of the unit (``TurnUnits.watching``): the leader of the unit, whose descendants
  are all its processes, in place of the pid of ``sudo``.
- **Sweep.** At the start of ``tick`` and ``run``, under the dispatcher's lock, the units of the
  project left by an earlier run, and their ``/tmp``, are stopped and removed
  (``TurnUnits.sweep``).
"""

import os
import re
import secrets
import subprocess
from dataclasses import dataclass
from pathlib import Path

SUDO = 'sudo'
# The line the helper writes last on stderr (``start``) or on stdout (``status``, ``sweep``).
MARKER = 'devloop-turn-unit:'
# The cgroup of the slice of the turns: ``devloop-turns.slice`` is a child of ``devloop.slice``.
CGROUP_ROOT = '/sys/fs/cgroup'
SLICE_CGROUP = 'devloop.slice/devloop-turns.slice'
PROC = '/proc'
# The ids of the turns: the end of the name of the unit.
TURN_ID = re.compile(r'[0-9a-f]{12}')
# The names of the isolated environment a unit gets (``ops/host/turn-unit.sh`` has the same
# list). PATH, HOME, USER and LOGNAME are the helper's own, from the parameters of the host;
# TMPDIR is not needed: the unit has a private ``/tmp``. Any other variable is left out.
ENV_NAMES = (
    'LANG', 'LANGUAGE', 'TZ', 'TERM', 'NO_COLOR',
    'GH_CONFIG_DIR', 'GIT_ALLOW_PROTOCOL', 'GIT_TERMINAL_PROMPT', 'GIT_ASKPASS', 'SSH_ASKPASS',
    'GIT_SSH_COMMAND', 'GIT_CONFIG_COUNT', 'DEVLOOP_APP_KEY_DIR', 'PYTHONDONTWRITEBYTECODE',
    'BASH_DEFAULT_TIMEOUT_MS', 'BASH_MAX_TIMEOUT_MS', 'CLAUDE_CODE_DISABLE_AUTO_MEMORY',
    'DISABLE_AUTOUPDATER', 'DEVLOOP_PREPARE_CACHE')
ENV_PATTERNS = (re.compile(r'LC_[A-Z]+'), re.compile(r'GIT_CONFIG_(KEY|VALUE)_[0-9]{1,3}'))
# The commands the helper starts: the CLIs of the agent user (from its ``~/.local/bin``) and
# ``/usr/bin/bash`` (the test command), as the sudoers rule of the agent user.
CLIS = ('claude', 'codex', 'agy')
BASH = '/usr/bin/bash'
# The reason of a turn stopped for memory, in its escalation and in the output of the tests, by
# the limit that made the OOM killer act (``Outcome.limit``, #1174).
MEMORY_REASON = 'stopped: over the memory limit of the turn'
SHARED_MEMORY_REASON = ('stopped by the OOM killer: over the memory limit shared by the turns of '
                        'the host (TURNS_MEMORY_MAX), not over the one of the turn{limit}: the '
                        'kernel stops the turn with the largest process, which may not be the '
                        'one that went over it')
UNKNOWN_MEMORY_REASON = ('stopped by the OOM killer (Result=oom-kill): which limit made it act, '
                         'the one of the turn{limit} or the one shared by the turns of the host '
                         '(TURNS_MEMORY_MAX), is not established: the result of the unit and '
                         'the log of the kernel do not say it')
HOST_MEMORY_REASON = ('stopped by the OOM killer: the memory of the whole host ran out (a '
                      'global OOM of the kernel), not the memory limit of the turn{limit} nor '
                      'the one shared by the turns of the host (TURNS_MEMORY_MAX): the kernel '
                      'stops the process it chooses on the whole host, which may not be the one '
                      'that used up the memory')
# The values of ``oom_limit`` the helper establishes: the limit of the unit, of the slice of the
# turns.
OOM_LIMITS = ('turn', 'turns')
# The value of ``oom_limit`` of a global OOM of the host established (#1233): no limit of a
# cgroup made the OOM killer act, the memory of the whole host ran out.
HOST_OOM = 'host'


class TurnNotClosed(RuntimeError):
    """The unit of a turn is not proven stopped with an empty cgroup (ADR 0011, 1.3): a
    condition of the host, critical (class ``failure``). The worktree is kept as it is
    (``worktree_refused``): no new turn, no publication of the result."""

    def __init__(self, message):
        super().__init__(message)
        self.worktree_refused = self


class TurnUnitError(RuntimeError):
    """The helper could not be run, or ``sweep`` left units it could not stop."""


@dataclass(frozen=True)
class Outcome:
    """What the helper says of a unit: its name, ``Result=``, whether it is closed (stopped,
    cgroup empty), the ``MemoryMax=`` of the turns and, after an OOM kill, which limit made the
    OOM killer act (``oom_limit``: ``turn``, ``turns``, ``host`` for a global OOM of the host,
    #1233, or ``unknown``; empty from a helper before #1174)."""
    unit: str = ''
    result: str = ''
    closed: bool = False
    memory_max: str = ''
    oom_limit: str = ''

    @property
    def oom(self):
        return self.result == 'oom-kill'

    @property
    def limit(self):
        """The limit of an OOM kill, ``turn`` or ``turns``, ``host`` (``HOST_OOM``: the memory
        of the whole host ran out, #1233), or ``unknown``: not established."""
        return self.oom_limit if self.oom_limit in (*OOM_LIMITS, HOST_OOM) else 'unknown'

    def memory_text(self):
        """The reason of a turn stopped for memory, with the limit that made the OOM killer act
        and the one of the turn in force; when the limit is not established, it says so."""
        limit = f' (TURN_MEMORY_MAX={self.memory_max})' if self.memory_max else ''
        if self.limit == 'turn':
            return f'{MEMORY_REASON}{limit}'
        if self.limit == 'turns':
            return SHARED_MEMORY_REASON.format(limit=limit)
        if self.limit == HOST_OOM:
            return HOST_MEMORY_REASON.format(limit=limit)
        return UNKNOWN_MEMORY_REASON.format(limit=limit)


def env_allowed(name):
    """Whether the variable ``name`` passes to a unit."""
    return name in ENV_NAMES or any(p.fullmatch(name) for p in ENV_PATTERNS)


def unit_env(env):
    """The ``(name, value)`` pairs of ``env`` that pass to a unit, sorted; a value with a
    control character (a newline, for example) is left out."""
    return [(name, value) for name, value in sorted((env or {}).items())
            if env_allowed(name) and not any(ord(c) < 32 or c == '\x7f' for c in value)]


def parse_outcome(line):
    """The ``Outcome`` of a line of ``MARKER``, or None."""
    if not line.startswith(MARKER):
        return None
    fields = dict(part.partition('=')[::2] for part in line[len(MARKER):].split() if '=' in part)
    return Outcome(unit=fields.get('unit', ''), result=fields.get('result', ''),
                   closed=fields.get('closed') == 'yes', memory_max=fields.get('memory_max', ''),
                   oom_limit=fields.get('oom_limit', ''))


def split_outcome(stderr):
    """``(stderr, outcome)``: the output without the lines of ``MARKER``, and the ``Outcome`` of
    the last of them (None without). The helper writes it after the unit ended: nothing of the
    turn can write after it."""
    if not stderr or MARKER not in stderr:
        return stderr, None
    kept, outcome = [], None
    for line in stderr.splitlines(keepends=True):
        found = parse_outcome(line.strip())
        if found is None:
            kept.append(line)
        else:
            outcome = found
    return ''.join(kept), outcome


class TurnUnits:
    """The turns of one host, through the root ``helper`` (``[agent_user] turn_helper``).
    ``home``: the agent user's home, where its CLIs are. ``run`` runs the helper's ``stop``,
    ``status`` and ``sweep``."""

    def __init__(self, helper, home, run=subprocess.run, cgroup_root=CGROUP_ROOT, proc=PROC):
        self.helper = str(helper)
        self.home = Path(home)
        self._run = run
        self.cgroup_root = Path(cgroup_root)
        self.proc = Path(proc)

    @staticmethod
    def new_id():
        return secrets.token_hex(6)

    def _sudo(self, *args):
        return [SUDO, '-n', '--', self.helper, *args]

    def program(self, argv):
        """``argv`` with its program as the helper wants it: a CLI of ``CLIS`` from the agent
        user's ``~/.local/bin``, ``bash`` as ``BASH``."""
        first, rest = argv[0], list(argv[1:])
        if first in CLIS:
            first = str(self.home / '.local' / 'bin' / first)
        elif first == 'bash':
            first = BASH
        return [first, *rest]

    def command(self, turn_id, workdir, env, argv):
        """The argv that runs ``argv`` in ``workdir`` in the unit of ``turn_id``, with the
        variables of ``env`` that pass (``unit_env``)."""
        extra = []
        for name, value in unit_env(env):
            extra += ['--env', f'{name}={value}']
        return self._sudo('start', turn_id, str(workdir), *extra, '--', *self.program(argv))

    def stop(self, turn_id):
        """Stop the unit of ``turn_id``: every process of its cgroup is killed. Never raises:
        the proof after the run says whether it is closed."""
        try:
            self._run(self._sudo('stop', turn_id), capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            pass

    def status(self, turn_id):
        """The ``Outcome`` of the unit of ``turn_id`` from the helper, or None when the helper
        cannot say."""
        try:
            done = self._run(self._sudo('status', turn_id), capture_output=True, text=True,
                             timeout=120)
        except (OSError, subprocess.SubprocessError):
            return None
        for line in reversed((done.stdout or '').splitlines()):
            found = parse_outcome(line.strip())
            if found is not None:
                return found
        return None

    def prove_closed(self, turn_id, what):
        """Raise ``TurnNotClosed`` unless the unit of ``turn_id`` is stopped with an empty
        cgroup; ``what``: the turn, for the message. Once more after a stop, when the first
        answer is not the proof."""
        outcome = self.status(turn_id)
        if outcome is None or not outcome.closed:
            self.stop(turn_id)
            outcome = self.status(turn_id)
        if outcome is not None and outcome.closed:
            return
        unit = outcome.unit if outcome is not None and outcome.unit else f'*-{turn_id}.service'
        raise TurnNotClosed(
            f'{what}: the unit {unit} of the turn is not proven stopped with an empty cgroup '
            f'(ADR 0011): devloop does not use its result nor start another turn in its '
            'worktree. A condition of the host: with the loop stopped, find why its processes '
            'do not end (systemctl status), then retry')

    def sweep(self):
        """Stop and remove the units of the project left by an earlier run, with their
        ``/tmp``; the helper's lines. Raises ``TurnUnitError`` when the helper cannot run or a
        unit could not be stopped."""
        try:
            done = self._run(self._sudo('sweep'), capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as exc:
            raise TurnUnitError(f'the helper of the turn units ({self.helper}) cannot run: '
                                f'{exc}') from exc
        lines = [line.strip() for line in (done.stdout or '').splitlines() if line.strip()]
        if done.returncode != 0:
            detail = ' '.join((done.stderr or '').split())[:500]
            raise TurnUnitError(f'the helper of the turn units ({self.helper}) sweep failed '
                                f'(exit {done.returncode}): '
                                + ('; '.join(lines) or detail or 'no output')
                                + ' (ops/host/migrate.md, the step of ADR 0011)')
        return lines

    def cgroup(self, turn_id):
        """The cgroup directory of the unit of ``turn_id``, or None while it does not exist."""
        if not TURN_ID.fullmatch(turn_id):
            return None
        try:
            for entry in (self.cgroup_root / SLICE_CGROUP).iterdir():
                if entry.name.endswith(f'-{turn_id}.service') and entry.is_dir():
                    return entry
        except OSError:
            pass
        return None

    def leader(self, turn_id):
        """The host pid of the leader of the unit of ``turn_id``: the process of its cgroup
        whose parent is not in it. With ``PrivatePIDs=`` it is the PID 1 of the unit, and every
        process of the unit descends from it. None when it cannot be read."""
        group = self.cgroup(turn_id)
        if group is None:
            return None
        try:
            pids = {int(p) for p in (group / 'cgroup.procs').read_text().split()}
        except (OSError, ValueError):
            return None
        leaders = []
        for pid in pids:
            try:
                text = (self.proc / str(pid) / 'stat').read_text(encoding='ascii',
                                                                errors='replace')
                parent = int(text.rpartition(')')[2].split()[1])
            except (OSError, ValueError, IndexError):
                continue
            if parent not in pids:
                leaders.append(pid)
        return min(leaders) if leaders else None

    def watching(self, turn_id, watch):
        """``watch(pid)`` for ``run_in_group``, called with the leader of the unit in place of
        the pid it gets (``sudo``'s); not called while the unit has no leader."""
        def watched(_pid):
            leader = self.leader(turn_id)
            if leader is not None:
                watch(leader)
        return watched


def helper_problem(helper):
    """Why ``helper``, the value of ``[agent_user] turn_helper``, is not usable as a path, or
    None."""
    if not os.path.isabs(helper) or '\0' in helper:
        return 'expected an absolute path'
    return None
