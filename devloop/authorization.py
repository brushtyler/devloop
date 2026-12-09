"""The text an authorization of an issue is bound to (#943, ADR 0013, point 1).

The supervisor's ``agent:ready`` on an issue it opened is its own authorization: it admits the
issue only with its reason in a comment written after the latest change of the title or of the
body (``changed_since``), and the journal counts it once per issue and text (``text_hash``).
The coordinator's ``/devloop authorize`` (#607) and its record left with the coordinator role
(ADR 0013, step 5, #962).

The functions here are pure: the dispatcher reads GitHub and writes the records
(``Dispatcher._supervisor_reason``, ``Dispatcher._supervisor_authorization``).
"""

import hashlib
import json


def text_hash(title, body):
    """The SHA-256 of an issue's title and body, what an authorization is bound to (#943)."""
    data = json.dumps([title or '', body or ''], ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def changed_since(history, at):
    """Whether the title or the body of an issue (``history``, as ``Tracker.issue_history``)
    may have changed at or after ``at``, the time of a comment: GitHub timestamps have
    one-second granularity, so a change in the same second cannot be proven to precede it. A
    comment without a time is after no change only when the text was never changed."""
    times = [history.get('last_edited_at'), *(when for _, when in history.get('renamed') or ())]
    return any(t and (not isinstance(at, str) or t >= at) for t in times)
