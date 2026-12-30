"""Whether the processes a test started have ended (#1186).

``os.kill(pid, 0)`` and ``os.killpg(pgid, 0)`` succeed on a zombie: a process that has ended but
that its parent has not reaped yet. When the parent of a child killed on a timeout or a
cancellation dies too, the child is reaped by the reaper of its PID namespace. On a desktop or
in CI that is an init that reaps at once. In the turn unit of the local tests (``PrivatePIDs=``,
ADR 0011) it is the PID 1 of the unit, and with ``scripts/run-tests.py`` as that PID 1 the zombie
stays until the next pass of the runner's reaper, once a second (#1213). A process has ended when ``/proc`` no longer lists it or lists it
in state ``Z`` or ``X``. A process in any other state is still running, and the checks below
fail on it as before.
"""

import os
import signal
import time
from pathlib import Path

PROC = Path('/proc')
# The option of prctl(2) that makes a process the reaper of the orphans of its descendants, as the
# PID 1 of the turn unit is: the tests reproduce that PID 1 with it, without a unit.
PR_SET_CHILD_SUBREAPER = 36
# The states of /proc/<pid>/stat of a process that has ended: a zombie, a dead task.
ENDED = frozenset('ZX')


def _stat(pid):
    """``(state, pgrp)`` of ``pid`` from ``/proc``, or None when it has no entry."""
    try:
        text = (PROC / str(pid) / 'stat').read_text(encoding='ascii', errors='replace')
        fields = text.rpartition(')')[2].split()
        return fields[0], int(fields[2])
    except (OSError, ValueError, IndexError):
        return None


def running(pid):
    """Whether ``pid`` is a process that has not ended: a zombie has ended. Without ``/proc``,
    whether ``os.kill(pid, 0)`` finds it."""
    if not PROC.is_dir():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    found = _stat(pid)
    return found is not None and found[0] not in ENDED


def group_running(pgid):
    """Whether the process group ``pgid`` has a process that has not ended. Without ``/proc``,
    whether ``os.killpg(pgid, 0)`` finds it."""
    if not PROC.is_dir():
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    for entry in PROC.iterdir():
        if entry.name.isdigit():
            found = _stat(entry.name)
            if found is not None and found[1] == pgid and found[0] not in ENDED:
                return True
    return False


def _wait(test, still, kill, message, seconds):
    deadline = time.monotonic() + seconds
    while still():
        if time.monotonic() >= deadline:
            # The failure stands even when the kill fails: the process outlived the deadline.
            try:
                kill()
            except (ProcessLookupError, PermissionError) as error:
                message = f'{message} (kill: {error})'
            test.fail(message)
        time.sleep(0.1)


def wait_gone(test, pid, message=None, seconds=5):
    """Fail ``test`` unless ``pid`` ends within ``seconds``; a zombie has ended (``running``).
    A process still running is killed and is the failure, with ``message``."""
    _wait(test, lambda: running(pid), lambda: os.kill(pid, signal.SIGKILL),
          message or f'process {pid} outlived the timeout', seconds)


def wait_group_gone(test, pgid, message=None, seconds=10):
    """Fail ``test`` unless every process of the group ``pgid`` ends within ``seconds``
    (``group_running``); a group still running is killed and is the failure, with ``message``."""
    _wait(test, lambda: group_running(pgid), lambda: os.killpg(pgid, signal.SIGKILL),
          message or f'process group {pgid} is still alive', seconds)
