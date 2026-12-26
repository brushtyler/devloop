"""Latest quota readings per quota group (ADR 0010, section 4.4, #1091), kept in ``state_dir``.

A turn whose CLI reports quota windows (for Claude Code, the ``five_hour`` and ``seven_day``
windows of ``unifiedWindows`` in its last ``rate_limit_event``) records only the fields
available: the reading time (``read_at``) and, per window, ``status``, ``used_percent`` and
``resets_at`` (UTC ISO 8601). Missing values stay absent; a missing or malformed event never
fails a turn.

The latest reading per quota group lives in ``<state_dir>/quota-state.json`` (version 1),
under the exclusive ``flock`` of ``quota-state.lock`` and atomic ``os.replace``, matching
``unavailability.Memory``. A reading older than the one already stored for the same group does
not overwrite it. A file that cannot be read, or whose content is invalid, counts as empty.
"""

import fcntl
import json
import math
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .unavailability import iso, parse_iso

FILE = 'quota-state.json'
LOCK = 'quota-state.lock'
VERSION = 1
# The quota windows recognised in Claude Code's ``rate_limit_event`` ``unifiedWindows``
# (ADR 0010, sections 2 and 4.1).
WINDOWS = ('five_hour', 'seven_day')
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


def normalize_window(raw, *, from_utilization=False):
    """Return a dict containing only the available valid fields among ``status``,
    ``used_percent`` and ``resets_at``, or None when none is available."""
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
    return window or None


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


def exhausted_reset_epoch(reading, now=None):
    """The latest ``resets_at`` epoch among exhausted windows of ``reading`` (strictly after
    ``now`` when ``now`` is given), or None when none is available."""
    epochs = []
    for _, win in exhausted_windows(reading):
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


class Store:
    """Latest quota reading per quota group, persisted in ``<state_dir>/quota-state.json``
    as ``{"version": 1, "groups": {group: {"read_at": ..., "windows": {...}}}}``."""

    def __init__(self, state_dir, clock=time.time):
        self.path = Path(state_dir) / FILE
        self._lock_path = Path(state_dir) / LOCK
        self._clock = clock

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError, RecursionError):
            return {'groups': {}}
        if not isinstance(data, dict) or data.get('version') != VERSION:
            return {'groups': {}}
        return {'groups': _valid_groups(data.get('groups'))}

    def _write(self, data):
        groups = dict(data['groups'])
        if not groups:
            self.path.unlink(missing_ok=True)
            return
        payload = {'version': VERSION, 'groups': groups}
        tmp = self.path.with_name(f'.{self.path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(tmp, self.path)

    @contextmanager
    def _locked(self):
        """The quota state read under the exclusive lock and written back atomically when
        changed."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, 'w') as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            data = self._read()
            before = json.dumps(data, sort_keys=True)
            yield data
            if json.dumps(data, sort_keys=True) != before:
                self._write(data)

    def record(self, group, reading):
        """Record ``reading`` as the latest quota reading for ``group`` when valid and not
        older than an existing reading of ``group``. Returns the entry stored for ``group``,
        or None when ``group`` or ``reading`` is missing/invalid."""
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
        return dict(entry)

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
