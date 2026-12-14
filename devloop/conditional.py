"""Conditional instructions (#1073, #1074): the groups of ``[[prompts.conditional]]``.

A group adds its fragments to read to the sentence of the instructions of the turns of preflight
and implement of an issue only when one of its conditions holds on the issue: ``visual``, the
issue has the section "Viste visive" (``visual.has_section``); ``labels``, the issue has one of
the labels. A group that is not active leaves no trace in the prompt.

The definitions of the groups and the groups active at the start are frozen at the first
preflight of an issue, or at its first implement when the preflight is off, bound to the request
of the issue (its text and its comments, the ``request`` of the key of the step): the later
turns on the same request get the same groups, whatever the labels and the configuration say
then; a new request takes a new selection. A request without the table freezes an empty
selection, so that a table added later reaches only a new request. They are kept in
``state_dir`` (``Selections``), so that a restart does not lose them: a selection that cannot be
written there starts no turn (``Unsaved``).
"""

import json
import os
import threading
from pathlib import Path

from .visual import has_section

# The condition of a group active because the issue has the section "Viste visive".
VISUAL = 'visual'


class Unsaved(RuntimeError):
    """The selection of an issue could not be written in ``state_dir``: no turn starts with it,
    since a restart would lose it and a later turn of the same request could get other
    groups."""


def select(groups, body, labels):
    """The groups of ``groups`` (``config.ConditionalGroup``) active on an issue with ``body``
    and the label names ``labels``, in configuration order, as ``{name, conditions}``: each
    condition that holds, ``visual`` or ``label <name>``."""
    visual = None
    active = []
    for group in groups:
        conditions = []
        if group.visual:
            if visual is None:
                visual = has_section(body or '')
            if visual:
                conditions.append(VISUAL)
        conditions += [f'label {label}' for label in group.labels if label in labels]
        if conditions:
            active.append({'name': group.name, 'conditions': conditions})
    return active


def freeze(groups, body, labels, step):
    """The selection of ``groups`` on an issue with ``body`` and ``labels``, made at ``step``
    (``preflight`` or ``implement``): the definitions of every group and the active ones."""
    return {'step': step, 'groups': [g.as_dict() for g in groups],
            'active': select(groups, body, labels)}


def valid(selection):
    """Whether ``selection`` has the form ``freeze`` gives it."""
    if not isinstance(selection, dict) or not isinstance(selection.get('step'), str):
        return False
    groups, active = selection.get('groups'), selection.get('active')
    if not isinstance(groups, list) or not isinstance(active, list):
        return False
    names = set()
    for group in groups:
        if (not isinstance(group, dict) or not isinstance(group.get('name'), str)
                or not isinstance(group.get('instructions'), list)
                or not all(isinstance(f, str) for f in group['instructions'])):
            return False
        names.add(group['name'])
    return all(isinstance(a, dict) and a.get('name') in names
               and isinstance(a.get('conditions'), list) and a['conditions']
               and all(isinstance(c, str) for c in a['conditions']) for a in active)


def instructions(selection):
    """The fragments of the active groups of ``selection``, in configuration order, without
    repeats."""
    active = {a['name'] for a in selection['active']}
    found = []
    for group in selection['groups']:
        if group['name'] in active:
            found += [f for f in group['instructions'] if f not in found]
    return tuple(found)


def describe(selection):
    """The line of the log of a turn with the active groups of ``selection`` and the condition
    that activated each one."""
    if not selection['active']:
        return 'none active'
    return ', '.join(f'{a["name"]} ({", ".join(a["conditions"])})'
                     for a in selection['active'])


class Selections:
    """The frozen selection (``freeze``) of each issue, bound to its request. In ``state_dir``
    (``FILE``), so that a restart does not lose it; without ``state_dir``, in this process only.
    A selection that cannot be written in ``state_dir`` is not kept at all (``put`` returns
    False), and the caller starts no turn with it. A file that cannot be read counts as empty,
    and an entry that is not valid as missing. Parallel actions share it under a lock."""

    FILE = 'conditional-instructions.json'

    def __init__(self, state_dir=None):
        self._path = Path(state_dir) / self.FILE if state_dir is not None else None
        self._memory = {}
        self._lock = threading.Lock()

    def _load(self):
        if self._path is None:
            return {}
        try:
            data = json.loads(self._path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _store(self, data):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f'.{self._path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(tmp, self._path)

    def get(self, number, request):
        """The selection frozen for issue ``number`` with ``request``, or None."""
        with self._lock:
            entry = self._memory.get(str(number)) or self._load().get(str(number))
        if (not isinstance(entry, dict) or entry.get('request') != request
                or not valid(entry.get('selection'))):
            return None
        return entry['selection']

    def put(self, number, request, selection):
        """Freeze ``selection`` for issue ``number`` with ``request``, in place of any before.
        False when it could not be written in ``state_dir``: then it is not kept, not even in
        this process, so that no turn runs on a selection a restart would lose."""
        key, entry = str(number), {'request': request, 'selection': selection}
        with self._lock:
            if self._path is None:
                self._memory[key] = entry
                return True
            try:
                data = self._load()
                data[key] = entry
                self._store(data)
            except (OSError, TypeError, ValueError):
                return False
            return True
