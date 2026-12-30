"""The reader of the cursor of `devloop watch` of the copy before #1159, frozen (R5-1 of #1164).

A copy of ``STATE_VERSION``, ``valid_state`` and ``load_state`` of ``devloop/watch.py`` as
``main`` had them when #1159 branched (merge base ``88357e87929e``, the latest change of the file
``71cf304c``), with their helpers: the reader an earlier copy pinned again by a rollback uses on
``watch-state.json`` and on ``run-watch-state.json`` (``events.py`` reads it with the same
``load_state``). It imports nothing of ``devloop``: a change of the format the current copy
writes, its version included, is not followed here, and the rollback test
(``tests/test_devloop_api_limit.py``, ``RollbackTests``) fails on it. Do not update it to the
current reader: it stands for the copy a rollback goes back to.
"""

import json
from datetime import datetime
from pathlib import Path

STATE_VERSION = 3
EXTERNAL = 'external'


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strings(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_number(key):
    return isinstance(key, str) and key.isascii() and key.isdigit()


def _valid_entry(kind, entry):
    if not (isinstance(entry, dict) and isinstance(entry.get('trusted'), bool)
            and _is_strings(entry.get('labels'))):
        return False
    if entry['trusted']:
        if not isinstance(entry.get('title'), str):
            return False
        if kind == 'issues':
            return True
        reviews = entry.get('reviews')
        return (isinstance(entry.get('head'), str) and isinstance(entry.get('ci'), str)
                and isinstance(reviews, list)
                and all(isinstance(review, list) and len(review) == 3 and _is_int(review[0])
                        and isinstance(review[1], str) and isinstance(review[2], str)
                        for review in reviews))
    if kind == 'prs':
        return True
    admitted = entry.get('admitted')
    return isinstance(admitted, bool) and isinstance(entry.get('by'),
                                                     str if admitted else (str, type(None)))


def valid_state(state):
    if not isinstance(state, dict) or state.get('version') != STATE_VERSION:
        return False
    prs, issues, closed, comments = (state.get(key)
                                     for key in ('prs', 'issues', 'closed', 'comments'))
    if not all(isinstance(part, dict) for part in (prs, issues, closed, comments)):
        return False
    if not all(_is_number(number) for part in (prs, issues, closed) for number in part):
        return False
    if not (all(_valid_entry('prs', entry) for entry in prs.values())
            and all(_valid_entry('issues', entry) for entry in issues.values())
            and all(kind in ('PR', 'issue', EXTERNAL, None) for kind in closed.values())):
        return False
    seen, since = comments.get('seen'), comments.get('since')
    if 'authors' in state and not _is_strings(state['authors']):
        return False
    orphans = state.get('orphans', [])
    if not (isinstance(orphans, list) and all(
            isinstance(pair, list) and len(pair) == 2 and all(_is_int(n) for n in pair)
            for pair in orphans)):
        return False
    if not (_is_int(comments.get('floor')) and isinstance(seen, list)
            and all(_is_int(cid) for cid in seen) and isinstance(since, str)):
        return False
    try:
        datetime.strptime(since, '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        return False
    return True


def load_state(path):
    """The saved state, or None when it is missing or unusable (a new baseline replaces it)."""
    try:
        state = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return state if valid_state(state) else None
