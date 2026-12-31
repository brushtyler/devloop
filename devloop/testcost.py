"""What the local test commands cost, against the project's history and thresholds (#761).

The dispatcher measures every local command it runs (``test_cmd``, the selected modules, the
retries alone, the modules on the base commit, ``[prepare] cmd``), never the commands the agents
run on their own. ``Meter`` takes, with the standard library and unprivileged reads only:

- the host before and after: the one-minute load average divided by the CPUs available, and the
  memory available as a percentage of the RAM (``/proc/meminfo``);
- every ``SAMPLE_SECONDS`` while the command runs, the sum of the RSS of the processes of its
  tree that ``/proc`` shows, and the load. The peak is a **sampled** peak: a short process, or a
  peak between two samples, may be missed, and memory shared between processes may count twice.
  ``coverage`` says how much was seen: ``complete``, ``partial`` (a process of the tree could not
  be read), ``none`` (no sample: a command shorter than a sample, no ``/proc``);
- how it ended: ``timeout``; ``signal``, the signal that terminated the shell of the command,
  established; ``child_signal``, the signal that terminated another process of its tree (a
  worker its runner collects and then fails with a plain exit status), established too, from
  the kernel's exit status of that process, in two ways. At each sample the meter opens a
  pidfd of each process of the tree it sees (``pidfd_open``, at most ``WATCH_LIMIT`` at a
  time) and, once the process is gone, reads its exit status through it (``pidfd_exit``,
  ``PIDFD_GET_INFO`` with ``PIDFD_INFO_EXIT``, Linux 6.15 and later): the kernel keeps it for
  the holder of the pidfd after the parent collected the process, whatever the user of the
  process. With an older kernel, the status in ``<pid>/stat`` while the process waits, a
  zombie, for its parent to collect it, read at a sample: only for a process of the same user
  as devloop (the kernel shows another user's as 0). Either way only a process that lives
  until a sample is seen; one shorter than ``SAMPLE_SECONDS`` may not be; ``shell_signal``, a
  hint only: the shell exited with ``128 + N``, as it does when one of its commands was
  terminated by signal ``N``;
  ``oom_kills``, how many processes the kernel's OOM killer killed on the whole host during the
  run (``oom_kill`` of ``<proc>/vmstat``): of the tests or not, the count does not say. A
  ``SIGKILL`` is never attributed to the OOM killer: only that count is, and ``unit_oom``.
  With the turn units (ADR 0011) ``unit_oom`` says whether the OOM killer stopped the unit of
  the command (its ``Result=oom-kill``, ``workspace``): only that is alerted as ``oom`` (#847),
  and the count of the host stays as context; without them it is None, and the count of the
  host is alerted, as before. ``unit_oom_limit`` says which limit made the OOM killer act on
  the unit (#1174, ``turnunit.Outcome.limit``): ``turn``, ``turns`` (the one the turns of the
  host share), ``host`` (none: the memory of the whole host ran out, #1233) or ``unknown``;
  None without an OOM kill of the unit.

The dispatcher adds to them, before the command starts (#1200, ``Dispatcher._take_capacity``):
``wait_ms``, how long it waited for the CPU, apart from its duration; ``wait_expired``, how many
of those waits reached their limit, the verification left pending; ``jobs``, the workers given to
the parallel runner, None for another command. ``load_before`` is the load right before it starts.

A ``child_signal`` ``SIGKILL`` is alerted as ``signal`` only with a sign of memory pressure
(``under_pressure``, #869): alone, it is what the tests send to their own processes to try time
limits and stops, and the kernel does not say who sent it. A ``child_signal`` ``SIGTERM`` is
alerted only with such a sign or a runner that failed (#911): the tests send it too, through
the ``timeout`` of coreutils that stops a `gh` at its own time limit. A ``child_signal``
``SIGPIPE`` follows the rule of ``SIGTERM`` (#934): it is what a pipeline of the tests gets when
its reader closes before the writer ends (``... | head``). A ``child_signal`` ``SIGHUP`` follows
it too (#1252): the tests send it, with ``SIGTERM``, to the process groups of their fakes, as the
end of a role's session does (``test_ops_wait``, ``fake_agy_usage``). These three are
``STOP_SIGNALS``. Every other signal is alerted as is, and ``child_signal`` gives it before a
``SIGHUP``, a ``SIGTERM``, a ``SIGPIPE`` or a ``SIGKILL`` of another process of the same run, and
one of ``STOP_SIGNALS`` before a ``SIGKILL``.

A value that could not be read is ``None``, never 0, and never stops the work.

The measures are relative (percentages and ratios), so they may go in the public ``verification``
record of the ledger (AGENTS.md, "Dettagli dell'host nei testi pubblici"). ``History`` keeps the
latest ``HISTORY_LIMIT`` runs of the project in ``FILE`` of the ``state_dir``, each one command,
with the alerts pending and those already given; ``exceeded`` compares a run with the thresholds
of ``[test_cost]`` (``Thresholds``) and with the median of the latest ``MEDIAN_OF`` successful
runs of the same command and category, from ``MEDIAN_MIN`` of them. Each kind of problem
(``KINDS``) is alerted once per project in ``window_hours``: the alert goes to the supervisor,
never stops the queue and never pings the operator (``Dispatcher._test_cost``); one whose
publication failed is published again until it is.
"""

import errno
import hashlib
import json
import os
import signal
import statistics
import struct
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .turnunit import HOST_OOM, OOM_LIMITS

PROC = '/proc'
SAMPLE_SECONDS = 0.25
# The pidfds a ``Meter`` keeps open at most, one for each process of the tree it watches.
WATCH_LIMIT = 256
HISTORY_LIMIT = 200
MEDIAN_OF = 20
MEDIAN_MIN = 5
FILE = 'test-cost.json'
# The categories of a run: durations are compared only within the same one, and the same command.
PREPARE, FULL, SELECTION, RETRY, BASE = 'prepare', 'full', 'selection', 'retry', 'base'
CATEGORIES = (PREPARE, FULL, SELECTION, RETRY, BASE)
# The kinds of problem, each alerted once per window.
KINDS = ('duration', 'growth', 'memory', 'signal', 'oom', 'timeout', 'load')
# The keys of ``[test_cost]`` and their defaults (``Thresholds``).
KEYS = ('duration_percent', 'growth_percent', 'memory_percent', 'load_per_cpu', 'window_hours')


@dataclass(frozen=True)
class Thresholds:
    """``[test_cost]`` (#761), each a number above 0. ``duration_percent``: a run (one
    command) longer than this share of ``test_timeout_seconds``. ``growth_percent``: a run
    longer than the median of the comparable runs by more than this. ``memory_percent``: a
    sampled peak above this share of the RAM. ``load_per_cpu``: a load average of one minute,
    divided by the CPUs, above this during the run: contention with something else, not
    necessarily a problem of the suite. ``window_hours``: how long an alert of a kind silences
    the next ones of the same kind. A signal, an OOM kill and a timeout are alerted with no
    threshold."""
    duration_percent: float = 80
    growth_percent: float = 50
    memory_percent: float = 75
    load_per_cpu: float = 1.0
    window_hours: float = 24


def _round(value, digits):
    return None if value is None else round(value, digits)


def cpus():
    """The CPUs this process may run on, or None."""
    try:
        return len(os.sched_getaffinity(0)) or None
    except (AttributeError, OSError):
        return os.cpu_count()


def load_per_cpu():
    """The one-minute load average divided by the CPUs, or None."""
    try:
        count = cpus()
        return os.getloadavg()[0] / count if count else None
    except OSError:
        return None


def meminfo(proc=PROC):
    """``(total, available)`` in bytes from ``<proc>/meminfo``, each None when missing."""
    found = {}
    try:
        with open(Path(proc) / 'meminfo', encoding='ascii', errors='replace') as fh:
            for line in fh:
                key, _, rest = line.partition(':')
                if key in ('MemTotal', 'MemAvailable'):
                    found[key] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return found.get('MemTotal'), found.get('MemAvailable')


def host(proc=PROC):
    """The host now: ``{load_per_cpu, mem_available_pct}``, each None when not readable."""
    total, available = meminfo(proc)
    pct = available * 100 / total if total and available is not None else None
    return {'load_per_cpu': _round(load_per_cpu(), 2), 'mem_available_pct': _round(pct, 1)}


def oom_kills(proc=PROC):
    """The kernel's count of the OOM kills on the host since its start (``oom_kill`` of
    ``<proc>/vmstat``, Linux 4.13 and later), or None."""
    try:
        with open(Path(proc) / 'vmstat', encoding='ascii', errors='replace') as fh:
            for line in fh:
                key, _, value = line.partition(' ')
                if key == 'oom_kill':
                    return int(value)
    except (OSError, ValueError):
        pass
    return None


# The exit status of a process in ``<pid>/stat`` (field 52, ``exit_code``, Linux 3.5 and
# later), counted from the field after the name (field 3).
EXIT_CODE = 52 - 3


def tree_rss(root, proc=PROC, ended=None, members=None):
    """``(bytes, complete)``: the sum of the RSS of ``root`` and of its descendants that
    ``proc`` shows, and whether each could be read. ``(None, False)`` when ``root`` is not
    there. ``ended``, a dict, receives ``{pid: signal number}`` for each descendant that is a
    zombie terminated by a signal; ``members``, a set, the pids of the descendants (``Meter``)."""
    page = os.sysconf('SC_PAGE_SIZE') if hasattr(os, 'sysconf') else 4096
    parents, rss, killed, complete = {}, {}, {}, True
    try:
        names = os.listdir(proc)
    except OSError:
        return None, False
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(Path(proc) / name / 'stat', 'rb') as fh:
                data = fh.read()
            fields = data[data.rindex(b')') + 2:].split()
            pid = int(name)
            parents[pid] = int(fields[1])
            rss[pid] = int(fields[21]) * page
            if fields[0] == b'Z' and len(fields) > EXIT_CODE:
                status = int(fields[EXIT_CODE])
                if os.WIFSIGNALED(status):
                    killed[pid] = os.WTERMSIG(status)
        except FileNotFoundError:
            continue  # it ended meanwhile
        except (OSError, ValueError, IndexError):
            complete = False
    if root not in rss:
        return None, False
    children = {}
    for pid, parent in parents.items():
        children.setdefault(parent, []).append(pid)
    total, todo, seen = 0, [root], set()
    while todo:
        pid = todo.pop()
        if pid in seen:
            continue
        seen.add(pid)
        total += rss.get(pid, 0)
        todo += children.get(pid, [])
        if pid == root:
            continue
        if members is not None:
            members.add(pid)
        if ended is not None and pid in killed:
            ended.setdefault(pid, killed[pid])
    return total, complete


# ``PIDFD_GET_INFO``: ``_IOWR(0xFF, 11, struct pidfd_info)`` with the 64 bytes of its first
# version, where ``exit_code`` is at offset 60 (Linux 6.15 and later).
PIDFD_GET_INFO = 0xC040FF0B
PIDFD_INFO_EXIT = 1 << 3
PIDFD_INFO_SIZE = 64
PIDFD_EXIT_CODE = 60


def pidfd_exit(fd):
    """The exit status (as ``os.wait`` gives it) of the process of the pidfd ``fd`` once its
    parent collected it, None while it did not. ``OSError`` when the kernel does not tell it:
    ``ENOTTY`` or ``EINVAL`` before Linux 6.13, ``ESRCH`` for a collected process before 6.15."""
    import fcntl  # Unix only, as the rest of the measures
    buf = bytearray(PIDFD_INFO_SIZE)
    struct.pack_into('=Q', buf, 0, PIDFD_INFO_EXIT)
    fcntl.ioctl(fd, PIDFD_GET_INFO, buf)
    if not struct.unpack_from('=Q', buf, 0)[0] & PIDFD_INFO_EXIT:
        return None
    return struct.unpack_from('=i', buf, PIDFD_EXIT_CODE)[0]


class Meter:
    """The measures of one command (#761): created right before it starts, ``sample(pid)``
    every ``SAMPLE_SECONDS`` while it runs (``workspace.run_in_group``'s ``watch``), ``finish``
    once it ended. ``sample`` never raises: an exception would kill the command. ``pidfds``
    says whether to watch the processes of the tree through pidfds: by default only on the
    host's ``/proc``, the one whose pids they name."""

    def __init__(self, proc=PROC, pidfds=None, unit=False):
        self.proc = proc
        # In a turn unit (ADR 0011): ``unit_oom`` is False until ``workspace`` marks it True,
        # from the ``Result=oom-kill`` of the unit; without a unit it is None.
        self.unit_oom = False if unit else None
        # A pidfd of each process of the tree being watched, ``{pid: fd}``; None when not
        # watching: not asked, or the kernel does not give the exit status.
        watch = str(proc) == PROC if pidfds is None else pidfds
        self._pidfds = {} if watch else None
        self._probed = False
        self.before = host(proc)
        self.total = meminfo(proc)[0]
        self.oom_before = oom_kills(proc)
        self.peak = None
        self.samples = 0
        self.complete = True
        self.load_max = self.before['load_per_cpu']
        # The descendants seen terminated by a signal, ``{pid: signal number}``, in the order
        # seen.
        self.ended = {}

    def sample(self, pid):
        try:
            members = set()
            rss, complete = tree_rss(pid, self.proc, self.ended, members)
            if rss is not None:
                self._watch(members)
            load = load_per_cpu()
        except Exception:  # never kill the command for a measure
            self.complete = False
            return
        if load is not None:
            self.load_max = load if self.load_max is None else max(self.load_max, load)
        if rss is None:
            self.complete = False
            return
        self.samples += 1
        self.complete = self.complete and complete
        self.peak = rss if self.peak is None else max(self.peak, rss)

    def _watch(self, members):
        """Read how each watched process no longer in the tree (``members``) ended, then open
        a pidfd of each new one, up to ``WATCH_LIMIT``."""
        if self._pidfds is None:
            return
        for pid in [p for p in self._pidfds if p not in members]:
            self._collect(pid)
        for pid in sorted(members - self._pidfds.keys()):
            if len(self._pidfds) >= WATCH_LIMIT:
                return
            try:
                fd = os.pidfd_open(pid)
            except AttributeError:  # no pidfd on this platform
                self._stop()
                return
            except OSError:
                continue  # it ended meanwhile
            self._pidfds[pid] = fd
            if not self._probed:
                self._probed = True
                try:
                    pidfd_exit(fd)
                except OSError as exc:
                    if exc.errno in (errno.ENOTTY, errno.EINVAL, errno.EOPNOTSUPP):
                        self._stop()  # a kernel without PIDFD_GET_INFO: the zombies only
                        return

    def _collect(self, pid):
        fd = self._pidfds.pop(pid)
        try:
            status = pidfd_exit(fd)
        except OSError:
            status = None
        finally:
            os.close(fd)
        if status is not None and os.WIFSIGNALED(status):
            self.ended.setdefault(pid, os.WTERMSIG(status))

    def _stop(self):
        """Close every pidfd, and watch no more."""
        pidfds, self._pidfds = self._pidfds or {}, None
        for fd in pidfds.values():
            try:
                os.close(fd)
            except OSError:
                pass

    def finish(self, returncode=None, timeout=False):
        """The measures, relative: see the module."""
        try:
            # After a timeout the processes still watched were killed by ``run_in_group``
            # (SIGKILL to the group), not by the tests: only the ones seen ended before count.
            for pid in list(self._pidfds or ()) if not timeout else ():
                self._collect(pid)
        except Exception:  # never lose the measures, nor a descriptor, for one of them
            pass
        finally:
            self._stop()
        after = host(self.proc)
        loads = [v for v in (self.load_max, after['load_per_cpu']) if v is not None]
        peak = (self.peak * 100 / self.total if self.peak is not None and self.total else None)
        coverage = ('none' if not self.samples else 'complete' if self.complete else 'partial')
        established = hint = None
        oom_after = oom_kills(self.proc)
        ooms = (oom_after - self.oom_before
                if oom_after is not None and self.oom_before is not None else None)
        # The first signal seen of the most alerted ones: any other, then one of STOP_SIGNALS,
        # then SIGKILL. A SIGKILL alone is alerted only with a sign of pressure (#869), one of
        # STOP_SIGNALS only with it or a failed runner (#911, #934, #1252): none must hide a
        # crash seen after.
        signals = list(self.ended.values())
        child = signal_name(min(signals, key=_quiet_rank)) if signals else None
        if not timeout and isinstance(returncode, int):
            if returncode < 0:
                established = signal_name(-returncode)
            elif 128 < returncode < 128 + 65:
                hint = signal_name(returncode - 128)
        return {'peak_memory_pct': _round(peak, 1), 'samples': self.samples,
                'coverage': coverage,
                'load_before': self.before['load_per_cpu'], 'load_after': after['load_per_cpu'],
                'load_max': _round(max(loads), 2) if loads else None,
                'mem_available_before_pct': self.before['mem_available_pct'],
                'mem_available_after_pct': after['mem_available_pct'],
                'timeout': bool(timeout), 'signal': established, 'child_signal': child,
                'shell_signal': hint, 'oom_kills': ooms, 'unit_oom': self.unit_oom,
                'unit_oom_limit': None}


# The signals the tests send to their own processes, or a pipeline of theirs gets: alerted as
# ``child_signal`` only with a sign of memory pressure or a runner that failed (#911, #934, #1252).
STOP_SIGNALS = (signal.SIGHUP, signal.SIGTERM, signal.SIGPIPE)


def _quiet_rank(number):
    """How rarely a signal of another process of the tests is alerted (``exceeded``): 0 for
    any signal but those of ``STOP_SIGNALS`` (1) and SIGKILL (2)."""
    if number == signal.SIGKILL:
        return 2
    return 1 if number in STOP_SIGNALS else 0


def signal_name(number):
    try:
        return signal.Signals(number).name
    except ValueError:
        return f'signal {number}'


def _max(values):
    values = [v for v in values if v is not None]
    return max(values) if values else None


def merge(parts):
    """The measures of commands run one after the other (``Dispatcher._run_each``) for its one
    ``verification`` record: the host before the first and after the last, the highest peaks,
    the first signal, the OOM kills of all. The history and the thresholds take each command on
    its own."""
    parts = [p for p in parts if p]
    if not parts:
        return None
    if len(parts) == 1:
        return dict(parts[0])
    coverages = {p['coverage'] for p in parts}
    return {'peak_memory_pct': _max(p['peak_memory_pct'] for p in parts),
            'samples': sum(p['samples'] for p in parts),
            'coverage': coverages.pop() if len(coverages) == 1 else 'partial',
            'load_before': parts[0]['load_before'], 'load_after': parts[-1]['load_after'],
            'load_max': _max(p['load_max'] for p in parts),
            'mem_available_before_pct': parts[0]['mem_available_before_pct'],
            'mem_available_after_pct': parts[-1]['mem_available_after_pct'],
            'timeout': any(p['timeout'] for p in parts),
            'signal': next((p['signal'] for p in parts if p['signal']), None),
            'child_signal': next((p['child_signal'] for p in parts if p.get('child_signal')),
                                 None),
            'shell_signal': next((p['shell_signal'] for p in parts if p['shell_signal']), None),
            'oom_kills': _sum(p.get('oom_kills') for p in parts),
            'unit_oom': _any(p.get('unit_oom') for p in parts),
            'unit_oom_limit': next((p.get('unit_oom_limit') for p in parts if p.get('unit_oom')),
                                   None),
            # The waits for the CPU of all, and the fewest workers (#1200).
            'wait_ms': _sum(p.get('wait_ms') for p in parts),
            'wait_expired': _sum(p.get('wait_expired') for p in parts),
            'jobs': _min(p.get('jobs') for p in parts)}


def _min(values):
    values = [v for v in values if v is not None]
    return min(values) if values else None


def _sum(values):
    values = [v for v in values if v is not None]
    return sum(values) if values else None


def _any(values):
    """True when one of ``values`` is, False when none is but one is False, None otherwise."""
    values = [v for v in values if v is not None]
    return any(values) if values else None


def command_key(command):
    """What identifies a command in the history: a digest, not its text."""
    return hashlib.sha256(command.encode('utf-8')).hexdigest()[:16]


def run_record(category, command, passed, duration_ms, measures, at=None):
    """One run of the history: one command, compared on its own."""
    return dict(measures or {}, at=time.time() if at is None else at, category=category,
                command=command_key(command), outcome='pass' if passed else 'fail',
                duration_ms=duration_ms)


def median_of(run, runs):
    """The median duration of the latest ``MEDIAN_OF`` successful runs of ``runs`` with the
    same category and command as ``run``, without a timeout; None with fewer than
    ``MEDIAN_MIN``."""
    same = [r['duration_ms'] for r in runs
            if r.get('category') == run['category'] and r.get('command') == run['command']
            and r.get('outcome') == 'pass' and not r.get('timeout')
            and isinstance(r.get('duration_ms'), int)][-MEDIAN_OF:]
    return statistics.median(same) if len(same) >= MEDIAN_MIN else None


def under_pressure(run, thresholds):
    """Whether ``run`` shows a sign of memory pressure, which may explain a ``SIGKILL`` of a
    process of its tree (#869): an OOM kill of its unit or on the host during the run, a
    sampled peak beyond ``memory_percent`` of the RAM, or the memory available, before or
    after, below the share of the RAM ``memory_percent`` leaves. A value not measured is no
    sign."""
    ooms = run.get('oom_kills')
    if run.get('unit_oom') or isinstance(ooms, int) and ooms > 0:
        return True
    peak = run.get('peak_memory_pct')
    if isinstance(peak, (int, float)) and peak > thresholds.memory_percent:
        return True
    floor = 100 - thresholds.memory_percent
    return any(isinstance(run.get(key), (int, float)) and run[key] < floor
               for key in ('mem_available_before_pct', 'mem_available_after_pct'))


def _quiet(run, thresholds):
    """Whether the ``child_signal`` of ``run`` is no alert: a SIGKILL without a sign of memory
    pressure (#869), one of ``STOP_SIGNALS`` without one and with a runner that passed (#911,
    #934, #1252)."""
    child = run.get('child_signal')
    stopped = child in {s.name for s in STOP_SIGNALS}
    if stopped and run.get('outcome') != 'pass':
        return False
    return (stopped or child == 'SIGKILL') and not under_pressure(run, thresholds)


def exceeded(run, runs, thresholds, timeout_seconds):
    """``{kind: detail}`` of the thresholds ``run`` exceeds, against the earlier ``runs``."""
    found = {}
    duration = run.get('duration_ms')
    allowed = timeout_seconds * 1000
    if (isinstance(duration, int) and allowed
            and duration > thresholds.duration_percent / 100 * allowed):
        found['duration'] = {'percent': round(duration * 100 / allowed)}
    median = median_of(run, runs)
    if (median and isinstance(duration, int) and run.get('outcome') == 'pass'
            and duration > median * (1 + thresholds.growth_percent / 100)):
        found['growth'] = {'percent': round((duration - median) * 100 / median)}
    peak = run.get('peak_memory_pct')
    if peak is not None and peak > thresholds.memory_percent:
        found['memory'] = {'percent': peak}
    # The shell's signal, then another process's, both established; the hint of the shell last.
    # A SIGKILL of another process alone is what the tests send to their own processes, to try
    # time limits and stops (#869): it is alerted only with a sign of memory pressure. A SIGTERM
    # of another process too, which the tests send to try the time limits of their commands
    # (#911), a SIGPIPE, which a pipeline of the tests gets when its reader closes first
    # (#934), and a SIGHUP, which the tests send to the process groups of their fakes (#1252):
    # only with a sign of pressure or a runner that failed.
    for source, key in (('shell', 'signal'), ('process', 'child_signal'),
                        ('hint', 'shell_signal')):
        if run.get(key) and not (key == 'child_signal' and _quiet(run, thresholds)):
            found['signal'] = {'signal': run[key], 'source': source}
            break
    # In a turn unit only an OOM kill of the command's own unit is alerted, never one elsewhere
    # on the host (#847); without the units, the count of the host, which does not say whose.
    # The alert of the unit keeps ``count`` too, the count of the host and at least the kill of
    # the unit: a pending one, in the history, is then still published by a dispatcher before
    # #847, whose text of ``oom`` needs it, and a revert does not leave it stuck.
    # Its ``limit``, when the helper established it (#1174): ``turn`` or ``turns``, the limit the
    # turns of the host share; without it the alert says the limit is not established. A global
    # OOM of the host established (#1233) is ``host``, a field of its own and not a ``limit``: a
    # dispatcher before #1233, after a revert, renders a pending one as not established, instead
    # of failing on a text it does not have.
    ooms = run.get('oom_kills')
    if run.get('unit_oom') is not None:
        if run['unit_oom']:
            found['oom'] = {'count': max(ooms, 1) if isinstance(ooms, int) else 1,
                            'source': 'unit'}
            if run.get('unit_oom_limit') in OOM_LIMITS:
                found['oom']['limit'] = run['unit_oom_limit']
            elif run.get('unit_oom_limit') == HOST_OOM:
                found['oom']['host'] = True
    elif isinstance(ooms, int) and ooms > 0:
        found['oom'] = {'count': ooms}
    if run.get('timeout'):
        found['timeout'] = {}
    load = run.get('load_max')
    if load is not None and load > thresholds.load_per_cpu:
        found['load'] = {'load': load}
    return found


def _empty():
    return {'runs': [], 'alerts': {}, 'pending': []}


def _is_pending(entry):
    """Whether ``entry`` of the file is a pending alert ``History`` can publish."""
    return (isinstance(entry, dict) and isinstance(entry.get('key'), str)
            and isinstance(entry.get('due'), dict) and isinstance(entry.get('run'), dict))


class History:
    """The runs and the alerts of a project (#761), in ``FILE`` of ``state_dir``, in memory
    without one. A file that cannot be read counts as empty; one that cannot be written is
    logged by the caller, and the work goes on.

    An alert goes through two states. ``add`` makes it **pending**, with a stable ``key``, the
    run and the kinds it reports: a pending kind is not due again. ``settle`` records it
    **alerted** once the alert is published (or there is nowhere to publish it): from the time
    of its run, its kinds are silent for ``window_hours``. An alert whose publication failed
    stays pending, and is published again with the same key (``Dispatcher._flush_test_cost``)."""

    def __init__(self, state_dir=None, clock=time.time):
        self._path = Path(state_dir) / FILE if state_dir is not None else None
        self._memory = _empty()
        self._lock = threading.Lock()
        self.clock = clock

    def _read(self):
        if self._path is None:
            return self._memory
        try:
            data = json.loads(self._path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return _empty()
        if not isinstance(data, dict):
            return _empty()
        runs = data.get('runs') if isinstance(data.get('runs'), list) else []
        alerts = data.get('alerts') if isinstance(data.get('alerts'), dict) else {}
        pending = data.get('pending') if isinstance(data.get('pending'), list) else []
        return {'runs': [r for r in runs if isinstance(r, dict)], 'alerts': alerts,
                'pending': [p for p in pending if _is_pending(p)]}

    def _write(self, data):
        self._memory = data
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f'.{self._path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(data, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(tmp, self._path)

    def runs(self):
        with self._lock:
            return list(self._read()['runs'])

    def add(self, run, thresholds, timeout_seconds, number=None):
        """Record ``run``, the latest ``HISTORY_LIMIT`` kept; return the ``{kind: detail}`` it
        exceeds whose kind was neither alerted in the window nor pending, now one pending
        alert, of the issue or PR ``number``. ``OSError`` when the file cannot be written."""
        with self._lock:
            data = self._read()
            found = exceeded(run, data['runs'], thresholds, timeout_seconds)
            now = self.clock()
            window = thresholds.window_hours * 3600
            waiting = {kind for p in data['pending'] for kind in p['due']}
            due = {}
            for kind, detail in found.items():
                last = data['alerts'].get(kind)
                at = last.get('at') if isinstance(last, dict) else None
                if kind in waiting or isinstance(at, (int, float)) and now - at < window:
                    continue
                due[kind] = detail
            if due:
                data['pending'].append({'key': f'test_cost:{uuid.uuid4().hex[:16]}', 'at': now,
                                        'due': due, 'run': run, 'number': number})
            data['runs'] = (data['runs'] + [run])[-HISTORY_LIMIT:]
            self._write(data)
            return due

    def pending(self):
        """The alerts not published yet, oldest first: ``{key, at, due, run, number}``."""
        with self._lock:
            return list(self._read()['pending'])

    def settle(self, key):
        """Record the pending alert ``key`` as alerted: each of its kinds, from the time of its
        run. ``OSError`` when the file cannot be written."""
        with self._lock:
            data = self._read()
            for entry in [p for p in data['pending'] if p['key'] == key]:
                data['pending'].remove(entry)
                for kind, detail in entry['due'].items():
                    data['alerts'][kind] = {'at': entry.get('at'), 'detail': detail,
                                            'category': entry['run'].get('category')}
            self._write(data)

    def alerts(self):
        """The latest alert of each kind, ``{kind: {at, detail, category}}``."""
        with self._lock:
            return dict(self._read()['alerts'])
