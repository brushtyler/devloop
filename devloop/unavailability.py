"""Memory of the models and quota groups found unavailable (issues #151, #1090, ADR 0010), kept
in ``state_dir``.

When a turn fails because its model is unavailable (``agents.ModelUnavailable``, #121), the
dispatcher distinguishes two causes (ADR 0010, section 3.2):

- **quota** (``QUOTA``): the quota of the model's quota group is exhausted. For every agent,
  even without ``fallback_models``, the dispatcher remembers the quota group until the time the
  error announces with ``Resets in <duration>`` (``reset_seconds``), else
  ``fallback_memory_seconds`` later. Until then every model of that group is skipped without
  running the CLI, across every agent key that shares the group, and a new review round skips a
  reviewer whose whole chain is remembered unavailable. A model that neither declares a
  ``quota_group`` nor matches the default table is a group of its own, remembered as a
  ``(key, model)`` pair.
- **model** (``MODEL``): a single model is unavailable (retired, unknown, 404, or a listed exit
  code without a quota pattern). For an agent with ``fallback_models``, only the pair
  ``(agent key, model)`` is remembered: the other models of the same quota group stay valid.

Both model pairs and quota groups live in ``<state_dir>/model-unavailability.json`` (version 2),
under the same exclusive ``flock`` of ``model-unavailability.lock``, so that the threads of
parallel actions and ``devloop fallback reset`` never lose each other's changes. A file written
by the previous version (version 1, without ``version`` or ``groups``) is read as model pairs
with no groups. A file that cannot be read, or whose content is not a memory, counts as empty.
When the keys are renamed by role (#407), ``migrate`` moves the model records of the keys
before (``claude``, ``codex``, ``agy``) to the new ones; group records are already by group.
"""

import fcntl
import json
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

FILE = 'model-unavailability.json'
LOCK = 'model-unavailability.lock'
# Schema version of ``FILE`` with quota groups alongside model records (ADR 0010, section 3.3).
VERSION = 2
# The two kinds of unavailability (ADR 0010, section 3.2).
QUOTA = 'quota'
MODEL = 'model'

# The only reset format recognised: ``Resets in`` and a duration of whole hours, minutes and
# seconds, in this order, each optional, at least one present (``152h4m35s``, ``4m``, ``30s``).
RESET = re.compile(r'\bResets in (?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?(?!\w)')


def reset_match(text):
    """The first ``RESET`` match in ``text`` with at least one duration component, or None."""
    for match in RESET.finditer(text or ''):
        if any(match.groups()):
            return match
    return None


def reset_seconds(text):
    """The seconds after which the error in ``text`` says the model is back, or None."""
    match = reset_match(text)
    if match is None:
        return None
    hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def delimited(pattern):
    """The regular expression of the unavailability ``pattern`` matched as a delimited word or
    code (#443): not preceded nor followed by a letter or a digit, so that ``429`` never matches
    inside an identifier such as ``1c42429607c6``."""
    return rf'(?<![^\W_])(?:{pattern})(?![^\W_])'


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_iso(value):
    """Parse a UTC ISO 8601 timestamp (``YYYY-MM-DDTHH:MM:SSZ``) to epoch seconds, or None."""
    try:
        return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(
            tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


_epoch = parse_iso


def _valid(entry):
    return (isinstance(entry, dict) and isinstance(entry.get('reason'), str)
            and _epoch(entry.get('since')) is not None and _epoch(entry.get('until')) is not None)


def _valid_models(raw):
    if not isinstance(raw, dict):
        return {}
    models = {key: {model: entry for model, entry in items.items() if _valid(entry)}
              for key, items in raw.items() if isinstance(items, dict)}
    return {key: items for key, items in models.items() if items}


def _valid_groups(raw):
    if not isinstance(raw, dict):
        return {}
    return {group: entry for group, entry in raw.items()
            if isinstance(group, str) and group and _valid(entry)}


class Memory:
    """The models and quota groups skipped until their recorded time, persisted in
    ``<state_dir>/model-unavailability.json`` as
    ``{"version": 2, "models": {agent: {model: record}}, "groups": {group: record}}``, each
    record ``{since, until, reason}`` with times in UTC ISO 8601. Files written by the previous
    version (top-level ``{agent: {model: record}}``) are read as ``models`` with empty
    ``groups``."""

    def __init__(self, state_dir, clock=time.time):
        self.path = Path(state_dir) / FILE
        self._lock_path = Path(state_dir) / LOCK
        self._clock = clock

    def now(self):
        return self._clock()

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {'models': {}, 'groups': {}}
        if not isinstance(data, dict):
            return {'models': {}, 'groups': {}}
        if data.get('version') == VERSION:
            return {'models': _valid_models(data.get('models')),
                    'groups': _valid_groups(data.get('groups'))}
        # Previous version (v1): top-level {agent: {model: entry}}, without groups.
        return {'models': _valid_models(data), 'groups': {}}

    def _write(self, data):
        models = {key: items for key, items in data['models'].items() if items}
        groups = dict(data['groups'])
        if not models and not groups:
            self.path.unlink(missing_ok=True)
            return
        payload = {'version': VERSION, 'models': models, 'groups': groups}
        tmp = self.path.with_name(f'.{self.path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(tmp, self.path)

    @contextmanager
    def _locked(self):
        """The memory read under the lock, written back when the block ends, without the
        records already expired."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, 'w') as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            data = self._read()
            before = json.dumps(data, sort_keys=True)
            yield data
            now = self.now()
            data['models'] = {
                key: {model: entry for model, entry in items.items()
                      if _epoch(entry['until']) > now}
                for key, items in data['models'].items()}
            data['models'] = {key: items for key, items in data['models'].items() if items}
            data['groups'] = {
                group: entry for group, entry in data['groups'].items()
                if _epoch(entry['until']) > now}
            if json.dumps(data, sort_keys=True) != before:
                self._write(data)

    def record(self, key, model, reason, until):
        """Remember that ``key`` finds ``model`` unavailable, for ``reason``, until the epoch
        ``until``. A new record of the same pair replaces the old one. Returns the record."""
        entry = {'since': iso(self.now()), 'until': iso(until), 'reason': reason}
        with self._locked() as data:
            data['models'].setdefault(key, {})[model] = entry
        return entry

    def active(self, key, model):
        """The record of ``(key, model)`` while it has not expired, else None."""
        entry = self._read()['models'].get(key, {}).get(model)
        return entry if entry and _epoch(entry['until']) > self.now() else None

    def forget(self, key, model):
        """Remove the record of ``(key, model)``, if any."""
        if self._read()['models'].get(key, {}).get(model) is None:
            return
        with self._locked() as data:
            data['models'].get(key, {}).pop(model, None)

    def reset(self, key):
        """Remove every model record of the agent ``key``, and only those. Returns the models
        whose record was still active, sorted."""
        with self._locked() as data:
            now = self.now()
            removed = data['models'].pop(key, {})
        return sorted(model for model, entry in removed.items() if _epoch(entry['until']) > now)

    def record_group(self, group, reason, until):
        """Remember that quota ``group`` is unavailable, for ``reason``, until the epoch
        ``until`` (ADR 0010, section 3.3). A new record replaces the old one. Returns it."""
        entry = {'since': iso(self.now()), 'until': iso(until), 'reason': reason}
        with self._locked() as data:
            data['groups'][group] = entry
        return entry

    def active_group(self, group):
        """The record of quota ``group`` while it has not expired, else None."""
        if not group:
            return None
        entry = self._read()['groups'].get(group)
        return entry if entry and _epoch(entry['until']) > self.now() else None

    def forget_group(self, group, *, only_expired=False):
        """Remove the record of quota ``group``, if any. With ``only_expired``, keep an
        unexpired record under the same lock: a concurrent turn that succeeded after another
        turn exhausted the shared quota must not clear the active block."""
        if not group or self._read()['groups'].get(group) is None:
            return
        with self._locked() as data:
            entry = data['groups'].get(group)
            if entry is None:
                return
            if only_expired and _epoch(entry['until']) > self.now():
                return
            data['groups'].pop(group, None)

    def reset_group(self, group):
        """Remove the record of quota ``group``. Returns it when it was still active, else
        None."""
        with self._locked() as data:
            now = self.now()
            removed = data['groups'].pop(group, None)
        return removed if removed and _epoch(removed['until']) > now else None

    def reset_groups(self, groups):
        """Remove the records of each quota group in ``groups`` under one lock. Returns the
        groups whose record was still active, sorted."""
        targets = set(groups)
        if not targets:
            return []
        with self._locked() as data:
            now = self.now()
            removed = [group for group in targets
                       if (entry := data['groups'].pop(group, None)) is not None
                       and _epoch(entry['until']) > now]
        return sorted(removed)

    def migrate(self, agents):
        """Move the model records of each key before the migration of the keys (ADR 0005, P5-3,
        #407), ``claude``, ``codex`` or ``agy``, that is no longer among ``agents`` (the
        configured keys) to the keys that name that agent with a role (``claude-implementer``,
        ``claude-reviewer``): a model found unavailable for the agent is so for each of its
        roles. Of two records of the same model the later ``until`` stays. A key that is still
        configured, or whose agent has no key with a role, is left as it is. Quota group
        records are already by group and stay as they are. Returns ``(old, [new keys])`` for
        each key moved."""
        # Imported here: ``config`` imports ``delimited`` from this module (#443).
        from .config import AGENT_KINDS, key_role
        moved = []
        with self._locked() as data:
            models_by_key = data['models']
            for old in sorted(models_by_key):
                if old in agents or old not in AGENT_KINDS:
                    continue
                keys = sorted(key for key in agents
                              if key_role(key) is not None and key == f'{old}-{key_role(key)}')
                if not keys:
                    continue
                models = models_by_key.pop(old)
                for key in keys:
                    for model, entry in models.items():
                        current = models_by_key.setdefault(key, {}).get(model)
                        if current is None or _epoch(current['until']) < _epoch(entry['until']):
                            models_by_key[key][model] = dict(entry)
                moved.append((old, keys))
        return moved

    def entries(self):
        """``(key, model, record)`` for each model record not yet expired, sorted."""
        now = self.now()
        return [(key, model, entry) for key, models in sorted(self._read()['models'].items())
                for model, entry in sorted(models.items()) if _epoch(entry['until']) > now]

    def group_entries(self):
        """``(group, record)`` for each quota group record not yet expired, sorted."""
        now = self.now()
        return [(group, entry) for group, entry in sorted(self._read()['groups'].items())
                if _epoch(entry['until']) > now]


def describe(state_dir, now=None):
    """The lines ``devloop status`` shows for the remembered models and quota groups."""
    memory = Memory(state_dir, clock=time.time if now is None else lambda: now)
    lines = [f'{key} skips model {model} until {entry["until"]} (unavailable since '
             f'{entry["since"]}: {entry["reason"]})' for key, model, entry in memory.entries()]
    lines += [f'quota group {group} unavailable until {entry["until"]} (since '
              f'{entry["since"]}: {entry["reason"]})'
              for group, entry in memory.group_entries()]
    return lines
