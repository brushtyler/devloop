"""Latest quota readings per quota group (ADR 0010, section 4.4, #1091, #1092), kept in
``state_dir``.

A turn whose CLI reports quota windows (for Claude Code, the ``five_hour`` and ``seven_day``
windows of ``unifiedWindows`` in its last ``rate_limit_event``; for Codex, the ``primary`` and
``secondary`` windows of its last ``rate_limits`` event on ``codex exec --json`` stdout or in
the turn's attributed session JSONL) records only the fields available: the reading time
(``read_at``) and, per window, ``status``, ``used_percent``, ``window_minutes`` and ``resets_at``
(UTC ISO 8601). Missing values stay absent; a missing, malformed or unattributable reading never
fails a turn.

The latest reading per quota group lives in ``<state_dir>/quota-state.json`` (version 1),
under the exclusive ``flock`` of ``quota-state.lock`` and atomic ``os.replace``, matching
``unavailability.Memory``. A reading older than the one already stored for the same group does
not overwrite it. A file that cannot be read, or whose content is invalid, counts as empty.

The alerts of the quota (ADR 0010, section 4.5, #1093) compare those readings, and the quota
groups ``unavailability.Memory`` remembers without quota, with the thresholds of ``[quota]``
(``Thresholds``): a threshold of a window exceeded (``quota_week``, ``quota_short``), a group
without quota (``quota_exhausted``), a reading missing for more than ``max_age_hours``
(``quota_stale``). Only the groups of the turns of an agent whose CLI gives a reading
(``READERS``) are expected to have one: those with a reading, and those whose turns ended
without one, for which ``Alerts.expect`` records the first and the latest such turn. The wait
counts from the latest ``read_at``, or without any reading from the first such turn.
``Alerts`` keeps them in ``<state_dir>/quota-alerts.json`` with the alerts pending and those
already given, as ``testcost.History`` does for #761: each kind is alerted once per group in
``window_hours``, then due again while its cause lasts.

The groups of agy (``AGY_GROUPS``) get their readings from the offline reader of the ``/usage``
screen of agy (``ops/host/agy-usage.py``, ADR 0010, Q10-8, #1142), which records them with
``Store.record``; they count, and are expected, only with ``[quota] agy_reader`` on. A failed
reading of that reader is recorded with ``Store.fail`` (#1239): its time, the category of its
reason (``FAILURES``), a short message and the attempts since the latest valid reading, beside
that reading, which stays as it is; a ``quota_stale`` of the group shows it, and the next valid
reading clears it.

The same alerts are told to the control plane in the mailbox (#1097), by the dispatcher and so
also with the supervisor stopped: each ``<kind>:<group>`` that ``Alerts.check`` makes due opens
an **episode** (its activation, or its reopening after a resolution), told again at each re-arm
of #1093 while its cause lasts; once the cause is gone, a reading of the group taken after the
episode began and not older than ``max_age_hours`` that shows it over (``restored``) ends it
with one resolution. The mere end of a cause (a reading grown old, a window whose reset passed
without a new reading, the memory of a group without quota expired) proves nothing, and the
episode stays open; nor does a partial reading: a group without quota ends only when each window
it was seen exhausted in states again an explicit status of available quota. ``Alerts.notices``
gives the events not delivered yet, each with ``seq``, the number of its re-arm; an event stays
there until ``Alerts.delivered`` records it, **after** its send: a stop before the record, or a
failed send, leaves it due, and it is told again, never lost. The mailbox gives no receipt, so
the delivery is at least once: a copy told again after a stop that came between the send and its
record carries the same ``delivery`` line of the envelope (``<key>@<event>.<seq>``, distinct at
each re-arm), and the reader keeps one. ``Alerts.sending`` marks an activation or a reopening
before its send, so that an episode whose notice may have gone ends with its resolution, and
``Alerts.unsent`` puts the mark back as it was before the send when the send failed or was held
back: the mark of an earlier send that may have gone stays.

The same readings shift the work grade (ADR 0010, section 5.4, D-D, D-H, Q10-7, ``low_week``):
a group whose weekly window (``seven_day``) has less than ``shift_percent`` left, with its reset
more than ``SHIFT_RESET_HOURS`` away, on a reading not older than ``max_age_hours``, lets the
agents of that group with a ``small`` grade in their scale work a ``normal`` job at ``small``
(``grade.agent_grade``). Without such a reading nothing shifts.
"""

import fcntl
import json
import math
import os
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .unavailability import iso, parse_iso

FILE = 'quota-state.json'
LOCK = 'quota-state.lock'
VERSION = 1
# The quota windows recognised in Claude Code's ``rate_limit_event`` ``unifiedWindows``
# (ADR 0010, sections 2 and 4.1).
WINDOWS = ('five_hour', 'seven_day')
# Canonical window names for well-known Codex ``window_minutes`` durations (ADR 0010, section 2,
# #1092): 300 minutes (5 hours) and 10080 minutes (7 days).
CODEX_WINDOW_NAMES = {300: 'five_hour', 10080: 'seven_day'}
# Upper bound for a valid ``window_minutes`` value (one year, in minutes).
_MAX_WINDOW_MINUTES = 525_600
# Window status values that signal an exhausted quota (ADR 0010, section 3.2).
EXHAUSTED_STATUSES = frozenset({'rejected', 'exhausted'})
# A status token from the CLI: short identifier only, never free text or paths.
_STATUS = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
# Epoch timestamps >= 1e12 are interpreted as milliseconds (year 2026 in seconds is ~1.79e9).
_MS_THRESHOLD = 1_000_000_000_000


def _finite_float(value):
    """Convert an ``int`` or ``float`` (excluding ``bool``) to a finite ``float``, or None when
    not a number, infinite, NaN, or too large to represent as ``float``."""
    if type(value) not in (int, float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def utilization_to_percent(value):
    """Convert a CLI ``utilization`` value to a 0..100 percentage, or None when absent or
    invalid. Claude reports a 0..1 ratio (multiplied by 100); a value in ``(1, 100]`` is
    accepted as an already-scaled percentage. Booleans, NaN, infinities, unrepresentable
    integers and out-of-range values return None."""
    number = _finite_float(value)
    if number is None:
        return None
    if 0 <= number <= 1:
        return round(number * 100, 2) or 0.0
    if 1 < number <= 100:
        return round(number, 2)
    return None


def stored_percent(value):
    """Validate an already-scaled ``used_percent`` in ``[0, 100]``, or None. Never rescales
    values in ``[0, 1]`` so small percentages such as ``0.5`` round-trip unchanged."""
    number = _finite_float(value)
    if number is None:
        return None
    if 0 <= number <= 100:
        return round(number, 2) or 0.0
    return None


def reset_iso(value):
    """Normalise a CLI ``resetsAt`` value (positive epoch seconds, epoch milliseconds, or a
    timezone-aware ISO 8601 timestamp) to UTC ``YYYY-MM-DDTHH:MM:SSZ``, or None."""
    if type(value) in (int, float):
        number = _finite_float(value)
        if number is None or number <= 0:
            return None
        try:
            epoch = number / 1000.0 if number >= _MS_THRESHOLD else number
            rendered = iso(epoch)
        except (OverflowError, OSError, ValueError):
            return None
        return rendered if parse_iso(rendered) is not None else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                return None
            utc = dt.astimezone(timezone.utc)
            rendered = (f'{utc.year:04d}-{utc.month:02d}-{utc.day:02d}'
                        f'T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}Z')
        except (OverflowError, OSError, ValueError):
            return None
        return rendered if parse_iso(rendered) is not None else None
    return None


def window_status(value):
    """Validate a CLI window ``status`` token, or None when absent or not a safe token."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if _STATUS.fullmatch(text) else None


def window_minutes(value):
    """Validate a CLI ``window_minutes`` positive integer (at most one year), or None."""
    if type(value) is not int or value <= 0 or value > _MAX_WINDOW_MINUTES:
        return None
    return value


def normalize_window(raw, *, from_utilization=False):
    """Return a dict containing only the available valid fields among ``status``,
    ``used_percent``, ``window_minutes`` and ``resets_at``, or None when no observation field
    (``status``, ``used_percent``, ``resets_at``) is available."""
    if not isinstance(raw, dict):
        return None
    window = {}
    status = window_status(raw.get('status'))
    if status is not None:
        window['status'] = status
    if from_utilization:
        percent = utilization_to_percent(raw.get('utilization'))
        resets = reset_iso(raw.get('resetsAt'))
    else:
        percent = stored_percent(raw.get('used_percent'))
        resets = reset_iso(raw.get('resets_at'))
    if percent is not None:
        window['used_percent'] = percent
    if resets is not None:
        window['resets_at'] = resets
    if not window:
        return None
    minutes = window_minutes(raw.get('window_minutes'))
    if minutes is not None:
        window['window_minutes'] = minutes
    return window


def normalize_entry(raw):
    """Validate a group's stored reading ``{read_at, windows}``, keeping only available valid
    fields, or None when ``read_at`` is invalid or no valid window is present."""
    if not isinstance(raw, dict):
        return None
    read_at = raw.get('read_at')
    if not isinstance(read_at, str) or parse_iso(read_at) is None:
        return None
    raw_windows = raw.get('windows')
    if not isinstance(raw_windows, dict):
        return None
    windows = {}
    for name, value in raw_windows.items():
        if not isinstance(name, str) or not _STATUS.fullmatch(name):
            continue
        win = normalize_window(value, from_utilization=False)
        if win is not None:
            windows[name] = win
    if not windows:
        return None
    return {'read_at': read_at, 'windows': windows}


def exhausted_windows(reading):
    """``[(name, window), ...]`` for each window in ``reading`` whose ``status`` signals
    exhausted quota (``EXHAUSTED_STATUSES``)."""
    if not isinstance(reading, dict):
        return []
    windows = reading.get('windows')
    if not isinstance(windows, dict):
        return []
    found = []
    for name, win in windows.items():
        if not isinstance(win, dict):
            continue
        status = win.get('status')
        if isinstance(status, str) and status.lower() in EXHAUSTED_STATUSES:
            found.append((name, win))
    return found


def exhausted_reset_epoch(reading, now=None, *, include_full=False):
    """The latest ``resets_at`` epoch among exhausted windows of ``reading`` (strictly after
    ``now`` when ``now`` is given), or None when none is available. With ``include_full``,
    also considers windows reporting ``used_percent >= 100`` (such as Codex windows without a
    ``status`` field) once quota exhaustion is already established by the CLI error."""
    candidates = [win for _, win in exhausted_windows(reading)]
    if include_full and not candidates and isinstance(reading, dict):
        windows = reading.get('windows')
        if isinstance(windows, dict):
            candidates = [win for win in windows.values()
                          if isinstance(win, dict) and (_finite_float(win.get('used_percent')) or 0) >= 100]
    epochs = []
    for win in candidates:
        epoch = parse_iso(win.get('resets_at'))
        if epoch is not None and (now is None or epoch > now):
            epochs.append(epoch)
    return max(epochs) if epochs else None


def _valid_groups(raw):
    if not isinstance(raw, dict):
        return {}
    found = {}
    for group, entry in raw.items():
        if not isinstance(group, str) or not group:
            continue
        valid = normalize_entry(entry)
        if valid is not None:
            found[group] = valid
    return found


def open_shared_lock(path, mode=0o644):
    """The descriptor of the lock ``path`` shared by the devloop users of the host, read-only
    (all ``flock`` needs) and never through a symlink: the repository lock (ADR 0006, R8) and
    the registry of the disk reservations (``diskspace.Reservations``, #1255). A lock that
    exists is opened as it is, without ``O_CREAT``: devloop neither creates nor replaces it, and
    leaves its owner and its mode alone; in a sticky directory writable by a group, Linux with
    ``fs.protected_regular=2`` refuses ``O_CREAT`` on a file of another user even when it
    exists. Only a missing one is created, with ``O_EXCL``, and given ``mode`` whatever the
    umask: the other devloop users open it too. ``OSError`` when it cannot be opened."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        return os.open(path, flags)
    except FileNotFoundError:
        # Missing: created here, exclusively, so that one made in between is never taken over.
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, mode)
        except FileExistsError:
            # Another dispatcher created it in between: it is theirs, opened as it is.
            return os.open(path, flags)
    try:
        os.fchmod(fd, mode)
    except OSError:
        os.close(fd)
        raise
    return fd


class LockedState:
    """A JSON file of ``state_dir`` read (``_read`` of the subclass) under the exclusive
    ``flock`` of its lock file, and written back (``_write``) atomically when changed: the
    quota (``Store``, ``Alerts``) and the wait on the limit of the GitHub API
    (``apilimit.Limits``, #1159)."""

    def __init__(self, state_dir, file, lock):
        self.path = Path(state_dir) / file
        self._lock_path = Path(state_dir) / lock

    def _replace(self, payload, mode=None):
        """Write ``payload`` to the file atomically; with ``mode``, the file has that mode
        before it replaces the old one (``diskspace.Reservations``, #1255)."""
        tmp = self.path.with_name(f'.{self.path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, self.path)

    def _open_lock(self):
        """The open file of the lock, whose ``flock`` the state is read and written under."""
        return open(self._lock_path, 'w')

    @contextmanager
    def _locked(self):
        """The state read under the exclusive lock and written back atomically when
        changed."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._open_lock() as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            data = self._read()
            before = json.dumps(data, sort_keys=True)
            yield data
            if json.dumps(data, sort_keys=True) != before:
                self._write(data)


# The categories of a failed reading of the offline reader of agy (``ops/host/agy-usage.py``,
# #1239): a result absent (the CLI absent, agy quitting first, the time limit exceeded), a
# format not recognised, an input not empty or not recognised, a ``state_dir`` not writable.
# Only a format not recognised is a fix of the parser, for the supervisor (``PARSER_FIX``); the
# others are the operator's (the login, the session, the timer).
FAILED_ABSENT, FAILED_FORMAT, FAILED_INPUT, FAILED_STATE_DIR = (
    'absent', 'format', 'input', 'state_dir')
FAILURES = (FAILED_ABSENT, FAILED_FORMAT, FAILED_INPUT, FAILED_STATE_DIR)
PARSER_FIX = frozenset({FAILED_FORMAT})
# The longest message of a failed reading kept in the state: one short line.
MAX_FAILURE_MESSAGE = 200


def failure_message(text):
    """``text`` as the message of a failed reading: one line of printable characters, at most
    ``MAX_FAILURE_MESSAGE``, '' when nothing is left."""
    if not isinstance(text, str):
        return ''
    line = ' '.join(''.join(ch if ch.isprintable() else ' ' for ch in text).split())
    return line[:MAX_FAILURE_MESSAGE]


def normalize_failure(raw):
    """Validate the latest failed reading of a group ``{at, reason, message, attempts}``, or
    None: ``at`` an ISO 8601 time, ``reason`` one of ``FAILURES``, ``attempts`` above 0."""
    if not isinstance(raw, dict) or parse_iso(raw.get('at')) is None:
        return None
    attempts = raw.get('attempts')
    if (raw.get('reason') not in FAILURES or not isinstance(attempts, int)
            or isinstance(attempts, bool) or attempts < 1):
        return None
    return {'at': raw['at'], 'reason': raw['reason'],
            'message': failure_message(raw.get('message')), 'attempts': attempts}


def _valid_failures(raw):
    if not isinstance(raw, dict):
        return {}
    return {group: valid for group, entry in raw.items()
            if isinstance(group, str) and group
            and (valid := normalize_failure(entry)) is not None}


class Store(LockedState):
    """Latest quota reading per quota group, persisted in ``<state_dir>/quota-state.json``
    as ``{"version": 1, "groups": {group: {"read_at": ..., "windows": {...}}}}``, with the
    latest failed reading of a group since its latest valid one, when there is one (#1239),
    ``"failures": {group: {"at": ..., "reason": ..., "message": ..., "attempts": N}}``."""

    def __init__(self, state_dir, clock=time.time):
        super().__init__(state_dir, FILE, LOCK)
        self._clock = clock

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError, RecursionError):
            return {'groups': {}, 'failures': {}}
        if not isinstance(data, dict) or data.get('version') != VERSION:
            return {'groups': {}, 'failures': {}}
        return {'groups': _valid_groups(data.get('groups')),
                'failures': _valid_failures(data.get('failures'))}

    def _write(self, data):
        groups, failures = dict(data['groups']), dict(data['failures'])
        if not groups and not failures:
            self.path.unlink(missing_ok=True)
            return
        payload = {'version': VERSION, 'groups': groups}
        if failures:
            payload['failures'] = failures
        self._replace(payload)

    def record(self, group, reading):
        """Record ``reading`` as the latest quota reading for ``group`` when valid and not
        older than an existing reading of ``group``; a failed reading of ``group`` not later
        than it is then over (``failures``). Returns the entry stored for ``group``, or None
        when ``group`` or ``reading`` is missing/invalid."""
        if not isinstance(group, str) or not group:
            return None
        entry = normalize_entry(reading)
        if entry is None:
            return None
        incoming_epoch = parse_iso(entry['read_at'])
        with self._locked() as data:
            current = data['groups'].get(group)
            if current is not None:
                current_epoch = parse_iso(current['read_at'])
                if current_epoch is not None and current_epoch > incoming_epoch:
                    return dict(current)
            data['groups'][group] = entry
            failed = data['failures'].get(group)
            if failed is not None and parse_iso(failed['at']) <= incoming_epoch:
                del data['failures'][group]
        return dict(entry)

    def fail(self, groups, reason, message):
        """Record a failed reading of each of ``groups`` now (#1239), under the same lock and
        with the same atomic replace as ``record``: its time, its ``reason`` (one of
        ``FAILURES``), a short ``message`` (``failure_message``, never the text of a screen)
        and the attempts since the latest valid reading of the group, this one included. The
        readings stay as they are: a failed reading counts as a reading absent, never as a
        value (ADR 0010, D-C). Returns ``{group: failure}``; ``ValueError`` for a ``reason``
        not in ``FAILURES``; ``OSError`` when the state cannot be locked or written."""
        if reason not in FAILURES:
            raise ValueError(f'unknown reason of a failed reading: {reason!r}')
        at, text = iso(self._clock()), failure_message(message)
        recorded = {}
        with self._locked() as data:
            for group in groups:
                if not isinstance(group, str) or not group:
                    continue
                before = data['failures'].get(group)
                data['failures'][group] = recorded[group] = {
                    'at': at, 'reason': reason, 'message': text,
                    'attempts': before['attempts'] + 1 if before else 1}
        return {group: dict(entry) for group, entry in recorded.items()}

    def failures(self):
        """``{group: failure}`` of the latest failed reading of each group since its latest
        valid reading (``fail``), sorted by group name."""
        raw = self._read()['failures']
        return {group: dict(raw[group]) for group in sorted(raw)}

    def get(self, group):
        """The latest recorded reading of ``group``, or None when absent."""
        if not group:
            return None
        entry = self._read()['groups'].get(group)
        return dict(entry) if entry is not None else None

    def groups(self):
        """``{group: entry}`` for every recorded quota group, sorted by group name."""
        raw = self._read()['groups']
        return {group: dict(raw[group]) for group in sorted(raw)}

    def entries(self):
        """``[(group, entry), ...]`` for every recorded quota group, sorted by group name."""
        raw = self._read()['groups']
        return [(group, dict(raw[group])) for group in sorted(raw)]


# The alerts of the quota (ADR 0010, section 4.5, #1093) ------------------------------------
ALERT_FILE = 'quota-alerts.json'
ALERT_LOCK = 'quota-alerts.lock'
ALERT_VERSION = 1
# A threshold of a window exceeded, a group remembered without quota, a reading too old.
WEEK, SHORT, EXHAUSTED, STALE = 'quota_week', 'quota_short', 'quota_exhausted', 'quota_stale'
KINDS = (WEEK, SHORT, EXHAUSTED, STALE)
# The window each threshold reads, and the key of ``Thresholds`` that gives it.
THRESHOLD_WINDOWS = {WEEK: ('seven_day', 'week_percent'), SHORT: ('five_hour', 'short_percent')}
# The agent kinds whose turns give a reading (``agents.claude_quota``, ``agents.codex_quota``):
# only the quota groups of their turns are expected to have one (``quota_stale``). agy only
# with ``Thresholds.agy_reader`` (``readers``).
READERS = frozenset({'claude', 'codex'})
# The quota groups of agy (ADR 0010, section 3.1) that the offline reader of its ``/usage``
# records (``ops/host/agy-usage.py``, #1142): with ``agy_reader`` off, neither their readings
# nor their waits count (``counts``), for the alerts or for the shift of the grade.
AGY_GROUPS = ('agy-gemini', 'agy-claude-gpt')
# The keys of ``[quota]`` (``Thresholds``): the thresholds, numbers above 0, and the option.
KEYS = ('week_percent', 'short_percent', 'window_hours', 'max_age_hours', 'shift_percent')
SWITCHES = ('agy_reader',)
# The weekly window a shift of the grade reads (ADR 0010, section 5.4), and how far its reset
# must be: within a day of the reset the quota left is enough, and sparing it serves nothing
# (D-D).
SHIFT_WINDOW = 'seven_day'
SHIFT_RESET_HOURS = 24
# The events of an episode told in the mailbox (#1097): those of ``notify.EVENTS``, which this
# module cannot import (``notify`` imports ``config``, which imports this module).
ACTIVATION, REOPENING, RESOLUTION = 'activation', 'reopening', 'resolution'
# How long a resolved ``<kind>:<group>`` is remembered, so that its next episode is a reopening.
REMEMBER_SECONDS = 30 * 86400


@dataclass(frozen=True)
class Thresholds:
    """``[quota]`` (ADR 0010, section 4.5, #1093), each a number above 0. ``week_percent``: the
    use of the weekly window (``seven_day``) of a group beyond which ``quota_week`` is alerted;
    ``short_percent``: the same for the five-hour window (``five_hour``), ``quota_short``; both
    at most 100. ``window_hours``: how long an alert of a kind and a group silences the next
    ones of the same kind and group. ``max_age_hours``: how old a reading may be before
    ``quota_stale``, and before it no longer counts for the thresholds. ``shift_percent``: the
    share of the weekly window left, at most 100, below which a ``normal`` job of an agent of the
    group with a scale works at ``small`` (ADR 0010, section 5.4, D-D, ``low_week``).
    ``agy_reader``, off by default (#1142): the groups of agy have a reader, the offline one of
    ``/usage``, which the operator turns on after its step on the host (#1106)."""
    week_percent: float = 80
    short_percent: float = 90
    window_hours: float = 24
    max_age_hours: float = 2
    shift_percent: float = 30
    agy_reader: bool = False


def readers(thresholds):
    """The agent kinds whose quota groups are expected to have a reading: ``READERS``, and agy
    with ``agy_reader`` on."""
    return READERS | {'agy'} if thresholds.agy_reader else READERS


def counts(group, thresholds):
    """Whether the readings and the waits of the quota group ``group`` count, for the alerts
    (``findings``) and for the shift of the grade (``low_week``): always, but for the groups of
    agy (``AGY_GROUPS``) with ``agy_reader`` off (#1142)."""
    return thresholds.agy_reader or group not in AGY_GROUPS


def low_week(reading, thresholds, now):
    """The detail of the weekly window of ``reading`` (``Store.get`` of a group) when it shifts
    the work grade (ADR 0010, section 5.4, D-D, D-H): read not later than ``now`` and not older
    than ``max_age_hours``, with ``used_percent`` and ``resets_at``, less than ``shift_percent``
    left and the reset more than ``SHIFT_RESET_HOURS`` after ``now``. None otherwise: a reading
    absent, too old, partial or invalid never shifts anything. The detail: ``{window,
    used_percent, left_percent, resets_at, read_at, threshold}``."""
    if not isinstance(reading, dict) or not isinstance(reading.get('windows'), dict):
        return None
    read = parse_iso(reading.get('read_at'))
    if read is None or read > now or now - read > thresholds.max_age_hours * 3600:
        return None
    win = reading['windows'].get(SHIFT_WINDOW)
    used = _finite_float(win.get('used_percent')) if isinstance(win, dict) else None
    resets = parse_iso(win.get('resets_at')) if isinstance(win, dict) else None
    if used is None or resets is None or resets - now <= SHIFT_RESET_HOURS * 3600:
        return None
    left = round(100 - used, 2)
    if left >= thresholds.shift_percent:
        return None
    return {'window': SHIFT_WINDOW, 'used_percent': used, 'left_percent': left,
            'resets_at': win['resets_at'], 'read_at': reading['read_at'],
            'threshold': thresholds.shift_percent}


def _window_view(name, win):
    """The fields of the window ``win`` an alert shows, those available only."""
    view = {'window': name}
    for key in ('used_percent', 'status', 'resets_at'):
        if key in win:
            view[key] = win[key]
    return view


def _windows_view(reading):
    return [_window_view(name, win) for name, win in sorted(reading['windows'].items())
            if isinstance(win, dict)]


def _failed_view(failure, reading):
    """The failed reading ``failure`` (``Store.failures`` of a group) as an alert shows it:
    ``{at, reason, attempts}``, without its message; None without one, or when it is not later
    than the latest valid ``reading`` of the group."""
    if failure is None:
        return None
    at = parse_iso(failure.get('at'))
    read = parse_iso(reading.get('read_at')) if reading is not None else None
    if at is None or read is not None and at <= read:
        return None
    return {'at': failure['at'], 'reason': failure['reason'], 'attempts': failure['attempts']}


def findings(readings, exhausted, expected, thresholds, now, failures=None):
    """``{key: detail}`` of the alerts of the quota whose cause holds at ``now``, ``key`` being
    ``<kind>:<group>``. ``readings``: ``{group: entry}`` of ``Store.groups``; ``exhausted``:
    ``[(group, record)]`` of ``unavailability.Memory.group_entries``; ``expected``: ``{group:
    {since, missed_at}}`` of ``Alerts.expected``; ``failures``: ``{group: failure}`` of
    ``Store.failures``, the latest failed reading of the offline reader of agy (#1239), which a
    ``quota_stale`` of its group shows (``failed``: its time, reason and attempts since the
    latest valid reading) and which never counts as a value. A threshold counts only on a
    reading not older than ``max_age_hours`` whose window has not reset yet. The groups expected to have a
    reading are those of ``expected`` and those with a reading, which only a turn of an agent
    with a reader (``READERS``) gives: ``quota_stale`` when the latest ``read_at`` is older than
    ``max_age_hours``; with no reading at all, when the first turn that expected one
    (``since``) is. The latest turn without a reading (``missed_at``) is in the detail when
    there is one. With ``agy_reader`` off, the readings and the waits of ``AGY_GROUPS`` do not
    count: agy has no reader yet."""
    found = {}
    readings = {g: r for g, r in readings.items() if counts(g, thresholds)}
    expected = {g: w for g, w in expected.items() if counts(g, thresholds)}
    max_age = thresholds.max_age_hours * 3600
    for group, reading in sorted(readings.items()):
        read = parse_iso(reading.get('read_at'))
        if read is None or now - read > max_age:
            continue
        for kind, (name, key) in THRESHOLD_WINDOWS.items():
            win = reading['windows'].get(name)
            if not isinstance(win, dict) or _finite_float(win.get('used_percent')) is None:
                continue
            resets = parse_iso(win.get('resets_at'))
            if resets is not None and resets <= now:
                continue  # the window has reset since: its use is no longer this
            limit = getattr(thresholds, key)
            if win['used_percent'] > limit:
                found[f'{kind}:{group}'] = dict(_window_view(name, win), kind=kind, group=group,
                                                threshold=limit, read_at=reading['read_at'])
    for group, record in exhausted:
        detail = {'kind': EXHAUSTED, 'group': group, 'since': record.get('since'),
                  'until': record.get('until')}
        reading = readings.get(group)
        if reading is not None:
            detail.update(read_at=reading['read_at'], windows=_windows_view(reading))
        found[f'{EXHAUSTED}:{group}'] = detail
    for group in sorted(set(expected) | set(readings)):
        wait = expected.get(group) or {}
        reading = readings.get(group)
        start = parse_iso(reading.get('read_at') if reading is not None else wait.get('since'))
        if start is None or now - start <= max_age:
            continue
        detail = {'kind': STALE, 'group': group, 'hours': thresholds.max_age_hours}
        if wait.get('missed_at'):
            detail['missed_at'] = wait['missed_at']
        if reading is not None:
            detail.update(read_at=reading['read_at'], windows=_windows_view(reading))
        else:
            detail['since'] = wait['since']
        failed = _failed_view((failures or {}).get(group), reading)
        if failed is not None:
            detail['failed'] = failed
        found[f'{STALE}:{group}'] = detail
    return found


def _window_names(value):
    """The names of windows of a list kept in the state, those valid only."""
    return [name for name in value if isinstance(name, str) and name] if isinstance(
        value, list) else []


def _available(win):
    """Whether the window ``win`` of a reading states explicitly that its quota is available:
    a ``status`` of its own, not one of ``EXHAUSTED_STATUSES``. A window missing, or with a use
    or a reset alone, proves nothing."""
    status = win.get('status') if isinstance(win, dict) else None
    return isinstance(status, str) and bool(status) and status.lower() not in EXHAUSTED_STATUSES


def restored(kind, reading, since, thresholds, now, windows=()):
    """Whether ``reading`` (``Store.get`` of the group) ascertains the end of an episode of
    ``kind`` begun at ``since`` (#1097): read after ``since`` and not older than
    ``max_age_hours`` at ``now``, and showing the cause over: for a threshold, the use of its
    window at most the threshold; for ``quota_exhausted``, no window exhausted and each window
    the episode saw exhausted (``windows``; without any, those of ``THRESHOLD_WINDOWS``) in the
    reading with an explicit status of available quota (``_available``): a partial reading
    proves nothing; for ``quota_stale``, the reading itself."""
    if not isinstance(reading, dict) or not isinstance(reading.get('windows'), dict):
        return False
    read = parse_iso(reading.get('read_at'))
    if read is None or read <= since or now - read > thresholds.max_age_hours * 3600:
        return False
    if kind in THRESHOLD_WINDOWS:
        name, key = THRESHOLD_WINDOWS[kind]
        win = reading['windows'].get(name)
        used = _finite_float(win.get('used_percent')) if isinstance(win, dict) else None
        return used is not None and used <= getattr(thresholds, key)
    if kind == EXHAUSTED:
        names = list(windows) or sorted(name for name, _ in THRESHOLD_WINDOWS.values())
        return not exhausted_windows(reading) and all(
            _available(reading['windows'].get(name)) for name in names)
    return kind == STALE


def _empty_alerts():
    return {'expected': {}, 'alerts': {}, 'pending': [], 'episodes': {}, 'resolutions': [],
            'resolved': {}}


def _valid_episode(entry):
    return (isinstance(entry, dict) and _finite_float(entry.get('since')) is not None
            and entry.get('event') in (ACTIVATION, REOPENING)
            and isinstance(entry.get('due'), bool) and isinstance(entry.get('told'), bool)
            and isinstance(entry.get('detail'), dict)
            and isinstance(entry.get('tried', False), bool) and _valid_seq(entry.get('seq', 0)))


def _valid_seq(seq):
    return isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0


def _valid_resolution(entry):
    return (isinstance(entry, dict) and isinstance(entry.get('item'), str)
            and _finite_float(entry.get('since')) is not None
            and isinstance(entry.get('detail'), dict) and isinstance(entry.get('restored'), dict))


def _valid_wait(entry):
    return (isinstance(entry, dict) and parse_iso(entry.get('since')) is not None
            and parse_iso(entry.get('missed_at')) is not None)


def _valid_alert(entry):
    return isinstance(entry, dict) and _finite_float(entry.get('at')) is not None


def _valid_pending(entry):
    return (isinstance(entry, dict) and isinstance(entry.get('key'), str)
            and _finite_float(entry.get('at')) is not None and isinstance(entry.get('due'), dict)
            and all(isinstance(detail, dict) for detail in entry['due'].values()))


class Alerts(LockedState):
    """The alerts of the quota of a project (ADR 0010, section 4.5, #1093), in
    ``<state_dir>/quota-alerts.json`` under the exclusive ``flock`` of ``quota-alerts.lock``:
    ``{"version": 1, "expected": {group: {since, missed_at}}, "alerts": {key: {at, detail}},
    "pending": [{key, at, due}],
    "episodes": {key: {since, event, due, told, tried, seq, windows, detail}},
    "resolutions": [{item, since, detail, restored}], "resolved": {key: at}}``, the last three
    for the mailbox (#1097, ``notices``). A file that cannot be read, or whose content is
    invalid, counts as empty.

    As ``testcost.History``, an alert goes through two states: ``check`` makes it **pending**,
    with a stable ``key``, and a pending ``<kind>:<group>`` is not due again; ``settle`` records
    it **alerted** once published, from the time of its check: its kind and group are then
    silent for ``window_hours``, and due again after it, while the cause lasts. An alert whose
    publication failed stays pending (``Dispatcher._flush_quota``)."""

    def __init__(self, state_dir, clock=time.time):
        super().__init__(state_dir, ALERT_FILE, ALERT_LOCK)
        self.clock = clock

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError, RecursionError):
            return _empty_alerts()
        if not isinstance(data, dict) or data.get('version') != ALERT_VERSION:
            return _empty_alerts()
        expected = data.get('expected') if isinstance(data.get('expected'), dict) else {}
        alerts = data.get('alerts') if isinstance(data.get('alerts'), dict) else {}
        pending = data.get('pending') if isinstance(data.get('pending'), list) else []
        episodes = data.get('episodes') if isinstance(data.get('episodes'), dict) else {}
        resolutions = (data.get('resolutions') if isinstance(data.get('resolutions'), list)
                       else [])
        resolved = data.get('resolved') if isinstance(data.get('resolved'), dict) else {}
        return {'expected': {group: {'since': wait['since'], 'missed_at': wait['missed_at']}
                             for group, wait in expected.items()
                             if isinstance(group, str) and group and _valid_wait(wait)},
                'alerts': {key: entry for key, entry in alerts.items()
                           if isinstance(key, str) and _valid_alert(entry)},
                'pending': [entry for entry in pending if _valid_pending(entry)],
                'episodes': {item: entry for item, entry in episodes.items()
                             if isinstance(item, str) and _valid_episode(entry)},
                'resolutions': [entry for entry in resolutions if _valid_resolution(entry)],
                'resolved': {item: at for item, at in resolved.items()
                             if isinstance(item, str) and _finite_float(at) is not None}}

    def _write(self, data):
        self._replace(dict(data, version=ALERT_VERSION))

    def expect(self, group):
        """Record that a turn of ``group``, of an agent with a reader (``READERS``), ended now
        without a reading: the first such time stays (``since``), the latest replaces the one
        before (``missed_at``). ``OSError`` when the file cannot be written."""
        if not isinstance(group, str) or not group:
            return
        now = iso(self.clock())
        with self._locked() as data:
            wait = data['expected'].get(group)
            data['expected'][group] = {'since': wait['since'] if wait else now,
                                       'missed_at': now}

    def expected(self):
        """``{group: {since, missed_at}}`` of the groups expected to have a reading."""
        return self._read()['expected']

    def check(self, readings, exhausted, thresholds, failures=None):
        """The ``{key: detail}`` of ``findings`` now whose ``<kind>:<group>`` was neither
        alerted in ``window_hours`` nor pending, made one pending alert; the episodes of the
        mailbox advanced with them (``_episodes``): an open episode takes the latest detail,
        the failed reading of ``failures`` included (#1239), without another event. ``OSError``
        when the file cannot be written."""
        now = self.clock()
        window = thresholds.window_hours * 3600
        with self._locked() as data:
            found = findings(readings, exhausted, data['expected'], thresholds, now, failures)
            waiting = {key for entry in data['pending'] for key in entry['due']}
            due = {}
            for key, detail in found.items():
                last = data['alerts'].get(key)
                if key in waiting or last is not None and now - last['at'] < window:
                    continue
                due[key] = detail
            if due:
                data['pending'].append({'key': f'quota:{uuid.uuid4().hex[:16]}', 'at': now,
                                        'due': due})
            self._episodes(data, found, due, readings, thresholds, now)
        return due

    @staticmethod
    def _episodes(data, found, due, readings, thresholds, now):
        """The episodes of the mailbox (#1097) at ``now``: an open one whose cause holds takes
        its latest detail, and is due again when #1093 alerts it again (``due``, its re-arm, one
        more ``seq`` when its event was delivered); one whose cause is gone ends once
        ``restored`` ascertains it, with a resolution to tell when its activation was told or
        may have been (``tried``: a stop after the send and before its record), silently
        otherwise. A ``<kind>:<group>`` of ``due`` without an open episode opens one: a
        reopening when it was resolved in ``REMEMBER_SECONDS`` or its resolution is still to
        tell, an activation otherwise. An episode of ``quota_exhausted`` keeps the windows any
        reading of its group showed exhausted while it was open (``windows``): its end needs
        each of them available again (``restored``)."""
        episodes, resolutions, resolved = data['episodes'], data['resolutions'], data['resolved']

        def affected(item, episode):
            kind, _, group = item.partition(':')
            if kind == EXHAUSTED:
                names = set(_window_names(episode.get('windows')))
                names.update(name for name, _ in exhausted_windows(readings.get(group)))
                episode['windows'] = sorted(names)
        for item, episode in list(episodes.items()):
            affected(item, episode)
            if item in found:
                episode['detail'] = found[item]
                if item in due and not episode['due']:
                    # A new event of the episode: a delivery of its own, distinct from the last.
                    episode['due'] = True
                    episode['seq'] = episode.get('seq', 0) + 1
                continue
            kind, _, group = item.partition(':')
            reading = readings.get(group)
            if not restored(kind, reading, episode['since'], thresholds, now,
                            _window_names(episode.get('windows'))):
                continue
            del episodes[item]
            if episode['told'] or episode.get('tried', False):
                resolutions.append({'item': item, 'since': episode['since'],
                                    'detail': episode['detail'],
                                    'restored': {'read_at': reading['read_at'],
                                                 'windows': _windows_view(reading)}})
        for item, detail in due.items():
            if item in episodes:
                continue
            again = item in resolved or any(r['item'] == item for r in resolutions)
            episodes[item] = {'since': now, 'event': REOPENING if again else ACTIVATION,
                              'due': True, 'told': False, 'tried': False, 'seq': 0,
                              'detail': detail}
            affected(item, episodes[item])
        data['resolved'] = {item: at for item, at in resolved.items()
                            if 0 <= now - at < REMEMBER_SECONDS}

    def notices(self):
        """The events of the episodes not delivered yet (#1097), oldest first: ``{item, event,
        since, seq, detail}``, ``seq`` the number of the re-arm of the event (0 for a
        resolution), and ``restored`` (the reading that ascertained it) for a resolution. An
        event stays here until ``delivered`` records it."""
        data = self._read()
        events = [{'item': r['item'], 'event': RESOLUTION, 'since': r['since'], 'seq': 0,
                   'detail': r['detail'], 'restored': r['restored']}
                  for r in data['resolutions']]
        events += [{'item': item, 'event': episode['event'], 'since': episode['since'],
                    'seq': episode.get('seq', 0), 'detail': episode['detail']}
                   for item, episode in data['episodes'].items() if episode['due']]
        return sorted(events, key=lambda e: (e['since'], e['item'], e['event']))

    @staticmethod
    def _episode(data, event):
        """The open episode of ``event`` (one of ``notices``), None when it is no longer open."""
        episode = data['episodes'].get(event['item'])
        return episode if episode is not None and episode['since'] == event['since'] else None

    def sending(self, event):
        """Mark ``event`` (one of ``notices``), before its send, as an activation or a
        reopening whose notice may go: its episode then ends with a resolution also when the
        dispatcher stops before ``delivered``. Returns whether the mark was already there: an
        earlier send of the episode that may have gone (a stop after it and before its record),
        for ``unsent``. Nothing for a resolution (False). ``OSError`` when the file cannot be
        written: the caller does not send it, and tries again."""
        return self._mark(event, True)

    def unsent(self, event, earlier):
        """Put back the mark of ``sending`` of ``event`` whose send failed or was held back as
        it was before it (``earlier``, what ``sending`` returned): it stays due, tried again at
        the next tick. An episode never told ends without a resolution; one whose earlier send
        may have gone keeps its mark, and ends with its resolution also when the attempts after
        it do not go (#1097, R4-1). ``OSError`` when the file cannot be written: the mark stays,
        and at worst the episode ends with the resolution of an activation that did not go."""
        self._mark(event, earlier)

    def _mark(self, event, tried):
        """Set ``tried`` on the open episode of ``event``: whether it was set before."""
        if event['event'] == RESOLUTION:
            return False
        with self._locked() as data:
            episode = self._episode(data, event)
            if episode is None:
                return False
            before, episode['tried'] = episode.get('tried', False), tried
            return before

    def delivered(self, event):
        """Record ``event`` (one of ``notices``) delivered, **after** its send: a resolution is
        no longer to tell, and its ``item`` is remembered resolved; an activation or a
        reopening is told, and no longer due unless a re-arm came after it (another ``seq``).
        Until then the event stays due, with the same ``seq``: a stop before the record, or a
        record that fails, tells it again, never loses it. ``OSError`` when the file cannot be
        written."""
        item, since = event['item'], event['since']
        with self._locked() as data:
            if event['event'] == RESOLUTION:
                kept = [r for r in data['resolutions']
                        if (r['item'], r['since']) != (item, since)]
                if len(kept) != len(data['resolutions']):
                    data['resolutions'] = kept
                    data['resolved'][item] = self.clock()
                return
            episode = self._episode(data, event)
            if episode is None:
                return
            episode['told'], episode['tried'] = True, False
            if episode.get('seq', 0) == event['seq']:
                episode['due'] = False

    def pending(self):
        """The alerts not published yet, oldest first: ``{key, at, due}``."""
        return list(self._read()['pending'])

    def settle(self, key):
        """Record the pending alert ``key`` as alerted: each of its ``<kind>:<group>``, from
        the time of its check. ``OSError`` when the file cannot be written."""
        with self._locked() as data:
            for entry in [p for p in data['pending'] if p['key'] == key]:
                data['pending'].remove(entry)
                for item, detail in entry['due'].items():
                    data['alerts'][item] = {'at': entry['at'], 'detail': detail}

    def alerts(self):
        """The latest alert of each ``<kind>:<group>``, ``{key: {at, detail}}``."""
        return dict(self._read()['alerts'])
