"""The guard of the disk space of the step that prepares a worktree (#1255).

With ``[disk] guard`` on, every run of ``[prepare] cmd`` first reserves ``reserve_mib`` MiB on the
filesystem of its worktree (``Reservations.reserve``): the reservation is granted only while
``min_free_mib`` MiB stay free besides it and the reservations of the other preparations running
on the same filesystem, checked and recorded under one exclusive ``flock``
(``quota.LockedState``), so that two parallel actions never count the same free space. It is
released when the step ends, whatever its outcome; the reservation of a process that is gone
counts no longer. A reservation refused leaves the step waiting (``Dispatcher._disk_room``): no
pass, no fail, no attempt spent, no issue nor PR closed.

When the space is short, the dispatcher may recover the ``[prepare] regenerable`` directories of
the worktrees of issues blocked by a prerequisite with nothing running there (``Dispatcher.
_reclaim_plan``, read only, then ``_reclaim``, under the exclusion of the admission): the next
turn in such a worktree prepares it again from its lock files.
"""

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

from .quota import LockedState

FILE = 'disk-reservations.json'
LOCK = 'disk-reservations.lock'
VERSION = 1
MIB = 1024 * 1024


def free_bytes(path):
    """The bytes an unprivileged process may still write on the filesystem of ``path``."""
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize


def device(path):
    """The filesystem of ``path``: its device number."""
    return os.stat(path).st_dev


def alive(pid):
    """Whether process ``pid`` is still there (one of another user counts as alive)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _gone_or_raise(exc):
    """The ``onerror`` of ``os.walk`` in ``used_bytes``: a directory gone holds nothing, any
    other error of reading it raises."""
    if not isinstance(exc, FileNotFoundError):
        raise exc


def used_bytes(path):
    """The bytes the directory ``path`` holds on disk, its allocated blocks, links never
    followed. An entry gone while it is read holds nothing; any other error of reading raises
    OSError, so that a size is never smaller than what the directory holds."""
    total = 0
    for top, dirs, files in os.walk(path, onerror=_gone_or_raise, followlinks=False):
        for name in dirs + files:
            try:
                total += os.lstat(os.path.join(top, name)).st_blocks * 512
            except FileNotFoundError:
                continue  # removed since it was listed: it holds no block
    return total


def mib(value):
    """``value`` bytes as whole MiB, for the log."""
    return int(value // MIB)


@dataclass(frozen=True)
class Shortage:
    """A reservation refused: ``free`` bytes on the filesystem, ``reserved`` by the other
    preparations on it, ``need`` the reservation asked, ``floor`` the minimum left free."""
    free: int
    reserved: int
    need: int
    floor: int

    @property
    def missing(self):
        """The bytes that would let the reservation through."""
        return max(0, self.need + self.floor + self.reserved - self.free)

    def text(self):
        return (f'{mib(self.free)} MiB free, {mib(self.reserved)} MiB reserved by other '
                f'preparations, {mib(self.need)} MiB to reserve and {mib(self.floor)} MiB to '
                'keep free')


class Reservations(LockedState):
    """The reservations of disk space of the running preparations, in
    ``<state_dir>/disk-reservations.json`` as ``{"version": 1, "reservations": {id: {device,
    bytes, pid, at}}}``, or in memory without ``state_dir``. ``free``, ``device`` and ``alive``
    read the host; tests give their own."""

    def __init__(self, state_dir=None, free=free_bytes, device=device, alive=alive,
                 clock=time.time):
        self._memory = None
        if state_dir is None:
            self._memory, self._mutex = {'reservations': {}}, threading.Lock()
        else:
            super().__init__(state_dir, FILE, LOCK)
        self._free, self._device, self._alive, self._clock = free, device, alive, clock

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError, RecursionError):
            return {'reservations': {}}
        if not isinstance(data, dict) or data.get('version') != VERSION:
            return {'reservations': {}}
        found = {}
        for key, entry in (data.get('reservations') or {}).items():
            if (isinstance(entry, dict) and all(isinstance(entry.get(k), int)
                                                and not isinstance(entry.get(k), bool)
                                                for k in ('device', 'bytes', 'pid'))):
                found[key] = entry
        return {'reservations': found}

    def _write(self, data):
        if not data['reservations']:
            self.path.unlink(missing_ok=True)
            return
        self._replace({'version': VERSION, 'reservations': data['reservations']})

    @contextmanager
    def _locked(self):
        if self._memory is None:
            with super()._locked() as data:
                yield data
            return
        with self._mutex:
            yield self._memory

    def reserve(self, path, need, floor):
        """``(id, None)``: ``need`` bytes reserved on the filesystem of ``path``, while
        ``floor`` bytes stay free besides the reservations of the other preparations there;
        ``(None, Shortage)`` when they would not. The reservations of the processes that are
        gone are dropped first. Raises OSError when the filesystem or the state cannot be
        read or written."""
        dev = self._device(path)
        with self._locked() as data:
            entries = data['reservations']
            for key in [k for k, e in entries.items() if not self._alive(e['pid'])]:
                del entries[key]
            reserved = sum(e['bytes'] for e in entries.values() if e['device'] == dev)
            free = self._free(path)
            if free - reserved - need < floor:
                return None, Shortage(free, reserved, need, floor)
            key = uuid.uuid4().hex
            entries[key] = {'device': dev, 'bytes': int(need), 'pid': os.getpid(),
                            'at': int(self._clock())}
            return key, None

    def release(self, key):
        """Release the reservation ``key``; nothing when it is no longer there."""
        with self._locked() as data:
            data['reservations'].pop(key, None)

    def held(self):
        """The reservations recorded now, ``{id: {device, bytes, pid, at}}``."""
        with self._locked() as data:
            return {key: dict(entry) for key, entry in data['reservations'].items()}
