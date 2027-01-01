"""The guard of the disk space of the step that prepares a worktree (#1255).

With ``[disk] guard`` on, every run of ``[prepare] cmd`` first reserves ``reserve_mib`` MiB on the
filesystem of its worktree (``Reservations.reserve``): the reservation is granted only while
``min_free_mib`` MiB stay free besides it and the reservations of the other preparations running
on the same filesystem, checked and recorded under one exclusive ``flock``
(``quota.LockedState``), so that two parallel actions never count the same free space; with
``[disk] registry_dir`` the dispatchers of the projects that share it count each other's too. It is
released when the step ends, whatever its outcome; the reservation of a process that is gone
counts no longer. A reservation refused leaves the step waiting (``Dispatcher._disk_room``): no
pass, no fail, no attempt spent, no issue nor PR closed.

When the space is short, the dispatcher may recover the ``[prepare] regenerable`` directories of
the worktrees of issues blocked by a prerequisite with nothing running there (``Dispatcher.
_reclaim_plan``, read only, then ``_reclaim``, under the exclusion of the admission): the next
turn in such a worktree prepares it again from its lock files.
"""

import hashlib
import json
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .quota import LockedState

# In the directory of the registry: the file of each dispatcher, named after its state_dir, and
# the lock they all take.
FILE = 'disk-reservations-{owner}.json'
FILES = re.compile(r'disk-reservations-[0-9a-f]{16}\.json')
LOCK = 'disk-reservations.lock'
# The files of the registry are readable by the dispatchers of the other projects that share it
# (their system users, ``[disk] registry_dir``); only their owner writes them.
MODE = 0o644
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


class StateError(OSError):
    """A file of the reservations that is there but cannot be read as a state of ``VERSION``:
    never read as no reservation, so that a preparation never starts counting less than what is
    reserved, and the file stays as it is (#1255)."""


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _entries(text, where):
    """The reservations of the state ``text`` of the file ``where``, ``{id: {device, bytes,
    pid, at}}``; StateError unless it is a state of ``VERSION`` whose every reservation has
    whole numbers ``device``, ``bytes`` (at least 0) and ``pid`` (above 0)."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise StateError(f'{where}: not a state of the disk reservations: {exc}') from None
    if not isinstance(data, dict) or data.get('version') != VERSION:
        raise StateError(f'{where}: not a state of version {VERSION} of the disk reservations')
    entries = data.get('reservations')
    if not isinstance(entries, dict):
        raise StateError(f'{where}: its reservations are not a table')
    for key, entry in entries.items():
        if not (isinstance(entry, dict)
                and all(_whole(entry.get(k)) for k in ('device', 'bytes', 'pid'))
                and entry['bytes'] >= 0 and entry['pid'] > 0):
            raise StateError(f'{where}: the reservation {key!r} is not valid')
    return entries


def _read_state(path):
    """The text of the file ``path``, a link never followed; FileNotFoundError when it is not
    there."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, encoding='utf-8') as fh:
        return fh.read()


class Reservations(LockedState):
    """The reservations of disk space of the running preparations, in the directory of the
    registry: ``registry`` (``[disk] registry_dir``), shared by the dispatchers of the projects
    whose worktrees share a filesystem, or ``state_dir`` without it. Each dispatcher records its
    own in ``disk-reservations-<owner>.json``, ``owner`` named after its ``state_dir``, as
    ``{"version": 1, "reservations": {id: {device, bytes, pid, at}}}``, and reads those of the
    others, all under the exclusive ``flock`` of ``disk-reservations.lock`` of that directory:
    a file only its owner writes, readable by the others (``MODE``), so that the system users of
    different projects share the registry without writing each other's files. In memory without
    ``state_dir``. A file that is there and cannot be read, or is not a valid state, raises
    (``StateError``): it never counts as no reservation. ``free``, ``device`` and ``alive`` read
    the host; tests give their own."""

    def __init__(self, state_dir=None, registry=None, free=free_bytes, device=device,
                 alive=alive, clock=time.time):
        self._memory = None
        if state_dir is None:
            self._memory, self._mutex = {'reservations': {}}, threading.Lock()
        else:
            owner = hashlib.sha256(str(Path(state_dir).resolve()).encode()).hexdigest()[:16]
            super().__init__(registry or state_dir, FILE.format(owner=owner), LOCK)
        self._free, self._device, self._alive, self._clock = free, device, alive, clock

    def _read(self):
        """The reservations of this dispatcher; none only when its file is not there."""
        try:
            text = _read_state(self.path)
        except FileNotFoundError:
            return {'reservations': {}}
        return {'reservations': _entries(text, self.path.name)}

    def _others(self):
        """The reservations of the other dispatchers of the registry, read under its lock; none
        in memory. An error of reading one of their files raises."""
        if self._memory is not None:
            return []
        found = []
        for path in sorted(self.path.parent.iterdir()):
            if path.name == self.path.name or not FILES.fullmatch(path.name):
                continue
            try:
                text = _read_state(path)
            except FileNotFoundError:
                continue  # not there: it holds nothing
            found.extend(_entries(text, path.name).values())
        return found

    def _write(self, data):
        if not data['reservations']:
            self.path.unlink(missing_ok=True)
            return
        self._replace({'version': VERSION, 'reservations': data['reservations']}, mode=MODE)

    def _open_lock(self):
        """The lock of the registry, opened for reading, which is all ``flock`` needs: the
        dispatcher of another project may have created it. The one this dispatcher creates is
        readable by the others (``MODE``), whatever its umask."""
        fd = os.open(self._lock_path, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                     MODE)
        try:
            info = os.fstat(fd)
            if info.st_uid == os.geteuid() and info.st_mode & 0o777 != MODE:
                os.fchmod(fd, MODE)
        except OSError:
            os.close(fd)
            raise
        return os.fdopen(fd, 'rb')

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
        ``floor`` bytes stay free besides the reservations of the other preparations there,
        those of the other dispatchers of the registry too; ``(None, Shortage)`` when they
        would not. The reservations of the processes that are gone are dropped first from the
        file of this dispatcher; those of the others only count no longer. Raises OSError
        (``StateError`` too) when the filesystem or the state cannot be read or written: the
        state then stays as it was."""
        dev = self._device(path)
        with self._locked() as data:
            entries = data['reservations']
            for key in [k for k, e in entries.items() if not self._alive(e['pid'])]:
                del entries[key]
            others = [e for e in self._others() if self._alive(e['pid'])]
            reserved = sum(e['bytes'] for e in [*entries.values(), *others]
                           if e['device'] == dev)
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
        """The reservations of this dispatcher recorded now, ``{id: {device, bytes, pid,
        at}}``."""
        with self._locked() as data:
            return {key: dict(entry) for key, entry in data['reservations'].items()}
