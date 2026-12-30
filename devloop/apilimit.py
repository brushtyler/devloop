"""The wait on the limit of the GitHub API (#1159), shared by ``devloop run`` and ``devloop watch``
of a project.

GitHub limits the calls of each installation of an app (and of a user's login): past its
**primary** limit it refuses them until the reset of the hour, past a **secondary** one (too
many calls at once, too much content created) for a while. ``github.api_limit`` tells the two
apart from the answer that `gh` reports, and both from the refusal of a permission, a 403 that
names no limit: that one opens no wait, and fails as before.

A refusal for a limit opens an **episode** for the identity of the client (the slug of its app,
or ``AMBIENT`` for the ``gh`` login), recorded in ``<state_dir>/api-limit.json`` (version 1)
under the exclusive ``flock`` of ``api-limit.lock`` and atomic ``os.replace``, as the quota
(``quota.LockedState``): ``{"version": 1, "identities": {key: {kind, since, until, step,
declared, resumed_at}}}``, with the times in UTC ISO 8601. Until ``until`` no client of the
project with that identity calls GitHub, in any process: the run loop, its reader of the events
and ``devloop watch`` read the same file.

``until`` is the wait GitHub declares (``declared``), never shortened: the reset of the
resources exhausted, read from ``GET /rate_limit`` for a primary limit, or the ``Retry-After``
the answer carries, or its ``X-RateLimit-Reset`` with no call left (``github.declared_wait``, on
the headers ``gh api --include`` prints). A refusal within the wait makes it longer when it
declares a later end (``hit``). Without one, the pauses of ``PAUSES`` in turn
(``step``: those already taken in the episode), then the last one again until a call succeeds.
The first call after ``until`` tries again: a refusal extends the same episode, a success ends
it (``resumed_at``), and the next refusal opens a new one, from the first pause.
"""

import json
import math
import time
from dataclasses import dataclass

from .quota import LockedState
from .unavailability import iso, parse_iso

FILE = 'api-limit.json'
LOCK = 'api-limit.lock'
VERSION = 1
# The pauses, in seconds, of a limit without a wait declared by GitHub: the last one again,
# until a call succeeds.
PAUSES = (60, 300, 1800)
# The key of the clients with the ambient ``gh`` login, without an app.
AMBIENT = 'gh-login'
# The kinds of limit (``github.api_limit``).
PRIMARY, SECONDARY = 'primary', 'secondary'
KINDS = (PRIMARY, SECONDARY)
# What ``Limits.hit`` did of the episode: opened, extended after a failed attempt, or neither
# (another client refused within the same wait). ``LENGTHENED``: the client's name for the
# latter when the answer declared a later end of the wait, which ``hit`` took.
OPENED, EXTENDED, LENGTHENED = 'opened', 'extended', 'lengthened'


@dataclass(frozen=True)
class Hold:
    """The episode of ``key``: ``kind`` of limit, ``since`` and ``until`` (epochs), ``step``
    (the pauses of ``PAUSES`` taken), whether GitHub ``declared`` the wait, ``resumed_at`` (an
    epoch once a call succeeded after it, else None), and ``left``, the seconds of the wait
    still to go when it was read."""
    key: str
    kind: str
    since: float
    until: float
    step: int
    declared: bool
    resumed_at: float = None
    left: float = 0

    def describe(self):
        """The wait in a line of the log: no token, no path."""
        how = 'declared by GitHub' if self.declared else f'pause {self.step} of devloop'
        return (f'the {self.kind} limit of the GitHub API for {self.key}, since '
                f'{iso(self.since)} until {iso(math.ceil(self.until))} ({how})')


def _entry(raw):
    """A valid entry of the file, or None."""
    if not isinstance(raw, dict) or raw.get('kind') not in KINDS:
        return None
    since, until = parse_iso(raw.get('since')), parse_iso(raw.get('until'))
    step = raw.get('step')
    if since is None or until is None or not isinstance(step, int) or step < 0:
        return None
    resumed = raw.get('resumed_at')
    if resumed is not None and parse_iso(resumed) is None:
        return None
    if not isinstance(raw.get('declared'), bool):
        return None
    return dict(raw)


def _hold(key, entry, now):
    resumed = entry.get('resumed_at')
    until = parse_iso(entry['until'])
    return Hold(key, entry['kind'], parse_iso(entry['since']), until, entry['step'],
                entry['declared'], parse_iso(resumed) if resumed else None,
                max(0.0, until - now))


class Limits(LockedState):
    """The episodes of the identities of a project, in ``<state_dir>/api-limit.json``. ``clock``
    is the wall clock: the file is shared by processes."""

    def __init__(self, state_dir, clock=time.time):
        super().__init__(state_dir, FILE, LOCK)
        # The state_dir of the project, where the clients keep the checkpoints of their
        # paginated reads too (``apipages``, #1161).
        self.state_dir = state_dir
        self._clock = clock

    def now(self):
        return self._clock()

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError, RecursionError):
            return {'identities': {}}
        if not isinstance(data, dict) or data.get('version') != VERSION:
            return {'identities': {}}
        raw = data.get('identities')
        found = {}
        for key, entry in (raw.items() if isinstance(raw, dict) else ()):
            valid = _entry(entry)
            if isinstance(key, str) and key and valid is not None:
                found[key] = valid
        return {'identities': found}

    def _write(self, data):
        self._replace({'version': VERSION, 'identities': data['identities']})

    def of(self, key):
        """The ``Limit`` of the clients of ``key``."""
        return Limit(self, key)

    def episode(self, key):
        """The latest episode of ``key``, ended or not, or None."""
        entry = self._read()['identities'].get(key)
        return _hold(key, entry, self.now()) if entry is not None else None

    def held(self, key):
        """The episode of ``key`` whose wait is still running, or None: no call of ``key``
        starts."""
        hold = self.episode(key)
        if hold is None or hold.resumed_at is not None or hold.left <= 0:
            return None
        return hold

    def hit(self, key, kind, declared=None):
        """A refusal of ``kind`` for ``key``, with the epoch ``declared`` by GitHub (None
        without one, or when it is not in the future): ``(hold, change)``, ``change``
        ``OPENED``, ``EXTENDED`` or None when the wait of the episode was still running (another
        call refused within it: the wait stays, longer if GitHub now declares a later end)."""
        with self._locked() as data:
            now = self.now()
            declared = declared if declared is not None and declared > now else None
            entry = data['identities'].get(key)
            if entry is None or entry.get('resumed_at'):
                entry, change = {'since': iso(now), 'step': 0}, OPENED
            elif parse_iso(entry['until']) > now:
                if declared is not None and declared > parse_iso(entry['until']):
                    entry = dict(entry, until=iso(math.ceil(declared)), declared=True)
                    data['identities'][key] = entry
                return _hold(key, entry, now), None
            else:
                entry, change = dict(entry), EXTENDED
            if declared is not None:
                until, entry['declared'] = declared, True
            else:
                until = now + PAUSES[min(entry['step'], len(PAUSES) - 1)]
                entry['step'] += 1
                entry['declared'] = False
            entry.update(kind=kind, until=iso(math.ceil(until)), resumed_at=None)
            data['identities'][key] = entry
            return _hold(key, entry, now), change

    def resume(self, key):
        """A call of ``key`` succeeded: the episode whose wait is over ends, and is returned;
        None when there was none. A call that succeeds while the wait still runs (one sent
        before another process opened it) ends nothing."""
        entry = self._read()['identities'].get(key)
        if entry is None or entry.get('resumed_at'):
            return None
        with self._locked() as data:
            entry = data['identities'].get(key)
            now = self.now()
            if entry is None or entry.get('resumed_at') or parse_iso(entry['until']) > now:
                return None
            entry = dict(entry, resumed_at=iso(now))
            data['identities'][key] = entry
            return _hold(key, entry, now)


class Limit:
    """``Limits`` for the clients of one identity, ``key``: what ``github.GitHub`` asks before
    and after each call."""

    def __init__(self, limits, key):
        self.limits = limits
        self.key = key

    def now(self):
        return self.limits.now()

    @property
    def state_dir(self):
        return self.limits.state_dir

    def held(self):
        return self.limits.held(self.key)

    def hit(self, kind, declared=None):
        return self.limits.hit(self.key, kind, declared)

    def resume(self):
        return self.limits.resume(self.key)
