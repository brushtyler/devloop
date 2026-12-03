"""The choice of the implementer of an issue (ADR 0012, P12-2): the mixin ``ChoiceMixin`` of
``Dispatcher``.

At each tick, before the snapshot, the dispatcher answers the choices of the implementer not
answered yet (``_agent_choices``): the ``/devloop agent implementer`` commands and the
``impl:<kind>`` labels added or removed. It reads the issues where something may have changed.
At the first tick of the process (``_choices_at_start``): the ready issues, those with an
``impl:`` label (the migration of the labels of before included), and every open issue whose
thread has a ``/devloop agent`` command or an ``agent-choice`` record, so that what was written
while devloop was stopped, however long ago, is answered. Then: those with a comment written or
edited since the previous tick that is a ``/devloop agent`` command, those updated since then
with an ``impl:`` label event not answered yet, even when their labels end as they were
(``CHOICE_MARGIN``), and those it could not answer. The takeover answers the issue it takes
first, so that the record it reads is the latest (``_settle_choice``).

Who may choose (section 3.6, D8 (a)): the trusted users, and the supervisor on the issues where
its labels count (``label_admitters``); never the coordinator. The command of anyone else is
ignored and only logged, as for ``capacity``; the label of anyone else is not a request, and the
projection removes it, or adds back the label of the choice in effect it removed.

Each request writes one ``agent-choice`` record of the dispatcher, with its answer
(``agentchoice.replay``), in the order of the issue's timeline, comments and label events
together; then the issue's ``impl:`` labels become the projection of the record in effect: its
label, created when the repository lacks it (D4 (c)), and no other. The migration of the labels
of before is made once, at the first tick ever (``ChoiceStart``, kept in ``state_dir``): later,
on an issue still without a record, every event is a request.
"""

import json
import os
import re
import threading
import time
from pathlib import Path

from .agentchoice import (KIND, LABEL_COLOR, LABELED, TEXTS, UNLABELED, admitted_keys,
                          current_key, label_of, parse_command, projection, replay)
from .config import IMPLEMENTER_LABEL
from .github import GitHubError
from .markdown import carries_record, render_agent_choice
from .planning import label_names

# How far back, in seconds, from the previous read the comments are read again: a comment
# written while that read ran is not lost.
CHOICE_MARGIN = 300
# A time as GitHub writes it (ISO 8601, UTC, to the second).
STAMP = '%Y-%m-%dT%H:%M:%SZ'
_STAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ')
# A comment in the ``timeline`` of an issue's history (``GitHub.issue_history``).
COMMENT = 'comment'


def _is_id(value):
    return isinstance(value, int) and not isinstance(value, bool)


class ChoiceStart:
    """The time of the migration of the ``impl:`` labels of before (ADR 0012, P12-2): the first
    time the dispatcher answered the choices of the implementer. For an issue without any
    ``agent-choice`` record, the labels it had before that second count by the rules of before,
    and every event of that second or later is a request like any other, replayed in its order
    (``agentchoice.pending``): the time is to the second, as GitHub's. In ``state_dir``
    (``FILE``), so that a restart does not make the migration again over the events since then;
    without ``state_dir`` it lasts as long as the process. A file that cannot be read counts as
    missing: the migration is made again at that time."""

    FILE = 'agent-choice-start.json'

    def __init__(self, state_dir=None):
        self._path = Path(state_dir) / self.FILE if state_dir is not None else None
        self._memory = None
        self._lock = threading.Lock()

    def _read(self):
        if self._path is None:
            return None
        try:
            data = json.loads(self._path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        value = data.get('start') if isinstance(data, dict) else None
        return value if isinstance(value, str) and _STAMP.fullmatch(value) else None

    def at(self, now):
        """The time of the migration; ``now`` the first time, kept from then on. ``OSError``
        when the file cannot be written: the time is kept in memory all the same."""
        with self._lock:
            if self._memory is not None:
                return self._memory
            stored = self._read()
            self._memory = stored or now
            if stored is None and self._path is not None:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_name(f'.{self._path.name}.{os.getpid()}.tmp')
                tmp.write_text(json.dumps({'start': now}) + '\n', encoding='utf-8')
                os.replace(tmp, self._path)
            return self._memory


class ChoiceMixin:
    def _choice_records(self, comments):
        """The dispatcher's ``agent-choice`` records of an issue's ``comments``, oldest
        first."""
        return [record for _, record in self._dispatcher_records(comments, KIND)]

    def _may_choose(self, author):
        """Whether a login may choose the implementer of an issue opened by ``author``
        (section 3.6, D8 (a)): the trusted users, and the supervisor where its labels count
        (``_admitters``); never the coordinator."""
        admitters = self._admitters(author)
        coordinator = self._coordinator_login()
        return lambda login: bool(login) and login in admitters and login != coordinator

    @staticmethod
    def _choice_commands(comments, history=None):
        """The ``/devloop agent`` commands of ``comments``, as ``{id, by, at, command}``, and
        ``seq``, the place of the comment in the ``timeline`` of the issue's ``history``, when
        it has it (``_choice_events``)."""
        places = {name: i for i, (kind, name, *_) in enumerate((history or {}).get('timeline')
                                                               or ()) if kind == COMMENT}
        found = []
        for comment in comments:
            body = comment.get('body') or ''
            if not _is_id(comment.get('id')) or carries_record(body):
                continue
            command = parse_command(body)
            if command is None:
                continue
            at = comment.get('created_at')
            found.append({'id': comment['id'], 'by': (comment.get('author') or {}).get('login')
                          or '', 'at': at if isinstance(at, str) else '', 'command': command})
            if comment['id'] in places:
                found[-1]['seq'] = places[comment['id']]
        return found

    @staticmethod
    def _choice_events(history):
        """The ``labeled`` and ``unlabeled`` events of the ``impl:`` labels of an issue's
        ``history``, oldest first, as ``{event, label, by, at, seq}``, ``seq`` their place in
        the timeline. The events of the same second keep the order of the timeline
        (``timeline``, with the comments, so that a command and a label event of the same
        second keep theirs too; else ``label_events``): a label removed and added back in the
        same second ends added. A history without either gives the ``labeled`` events of each
        second before its ``unlabeled`` ones."""
        raw = history.get('timeline')
        if raw is None:
            raw = history.get('label_events')
        if raw is None:
            raw = [(kind, name, who, at) for kind in (LABELED, UNLABELED)
                   for name, who, at in history.get(kind) or ()]
        events = [{'event': kind, 'label': name, 'by': who, 'at': at, 'seq': i}
                  for i, (kind, name, who, at) in enumerate(raw) if kind in (LABELED, UNLABELED)]
        # ``sorted`` is stable: the same second keeps the order read.
        return sorted((e for e in events if isinstance(e['label'], str)
                       and e['label'].startswith(IMPLEMENTER_LABEL)
                       and isinstance(e['at'], str)), key=lambda e: e['at'])

    def _choice_start(self):
        """The time of the migration of the ``impl:`` labels of before (``ChoiceStart``): the
        first time the dispatcher answered the choices, kept in ``state_dir``."""
        now = time.strftime(STAMP, time.gmtime(self.clock()))
        try:
            return self.choice_start.at(now)
        except OSError as exc:
            self.log(f'agent choices: the time of the migration of the impl: labels is not kept '
                     f'in the state_dir ({exc}): this process keeps it')
            return self.choice_start.at(now)

    def _settle_choice(self, number):
        """Answer the choices of the implementer of issue ``number`` not answered yet, oldest
        first, then make its ``impl:`` labels the projection of the record in effect. Returns
        ``(records, labels)``: every ``agent-choice`` record, oldest first, and the ``impl:``
        labels the issue has now; ``(None, None)`` for an issue that is not open. Everything
        is read again here."""
        issue = self.gh.issue(number)
        if str(issue.get('state') or 'OPEN').upper() != 'OPEN':
            self._choice_counts.pop(number, None)
            return None, None
        comments = self.gh.issue_comments(number)
        history = self.gh.issue_history(number)
        events = self._choice_events(history)
        labels = label_names(issue.get('labels') or [])
        records = self._choice_records(comments)
        written, ignored = replay(self.cfg, number, records,
                                  self._choice_commands(comments, history), events, labels,
                                  self._may_choose(history.get('author')), self._choice_start())
        for command in ignored:
            if command['id'] not in self._choice_ignored:
                self._choice_ignored.add(command['id'])
                self.log(f'  issue #{number}: ignored `/devloop agent` by {command["by"]}: the '
                         'author may not choose the implementer of this issue')
        after = records + written
        self._choice_done |= {r.get('comment') for r in after if r.get('source') == 'command'}
        want = projection(after)
        present = {name for name in labels if name.startswith(IMPLEMENTER_LABEL)}
        remove, add = sorted(present - want), sorted(want - present)
        for i, record in enumerate(written):
            now = current_key(records + written[:i + 1])
            last = i == len(written) - 1
            self.gh.comment(number, render_agent_choice(record, now, remove if last else (),
                                                        self.cfg.language))
            self.log(f'  issue #{number}: {record["source"]} of {record["by"]} '
                     + (f'refused: {record["refusal"]}' if record['outcome'] == 'refused'
                        else f'chooses the implementer {record["key"] or "default"}')
                     + ', scope only this issue')
        if add and add[0] not in self.gh.repo_labels():
            self.gh.ensure_label(add[0], LABEL_COLOR,
                                 TEXTS.texts(self.cfg.language)('label_description',
                                                                agent=current_key(after)))
        if add or remove:
            self.gh.edit_labels(number, add=add, remove=remove)
            self.log(f'  issue #{number}: impl: labels '
                     + ', '.join([*(f'+{n}' for n in add), *(f'-{n}' for n in remove)])
                     + ', the projection of the choice in effect')
        # The ``impl:`` events answered, with those of the projection just made: a later tick
        # reads the issue again only for an event past them (``_choice_events_changed``).
        self._choice_counts[number] = len(events) + len(add) + len(remove)
        return after, want

    def _agent_choices(self, busy=()):
        """Answer the choices of the implementer of the issues where something may have changed
        since the previous tick (see the module), each with ``_settle_choice``. ``busy``: the
        numbers an action is running on, left to it and read again at the next tick. A read
        that fails leaves everything to the next tick."""
        started = self.clock()
        # The migration of the labels of before is made at the first tick ever, and only then.
        self._choice_start()
        try:
            if self._choice_since is None:
                todo = self._choices_at_start()
            else:
                stamp = time.strftime(STAMP, time.gmtime(self._choice_since - CHOICE_MARGIN))
                todo = {c['number'] for c in self.gh.comments_since(stamp)
                        if not c.get('pull_request') and _is_id(c.get('number'))
                        and c.get('id') not in self._choice_done | self._choice_ignored
                        and not carries_record(c.get('body') or '')
                        and parse_command(c.get('body')) is not None}
                todo |= set(self._choice_watch)
                todo |= {n for n in self.gh.issues_updated_since(stamp)
                         if _is_id(n) and n not in todo
                         and self._choice_events_changed(n, stamp)}
        except GitHubError as exc:
            self.log(f'agent choices: not read ({exc}); next tick')
            return
        watch = []
        for number in sorted(todo):
            if number in busy:
                watch.append(number)
                continue
            try:
                self._settle_choice(number)
            except GitHubError as exc:
                self.log(f'  issue #{number}: the choice of the implementer is not answered '
                         f'({exc}); next tick')
                watch.append(number)
        self._choice_since = started
        self._choice_watch = tuple(watch)

    def _choices_at_start(self):
        """The issues the first tick of the process reads: the ready ones, those with an
        ``impl:`` label (of the repository, of the implementers configured, or seen on a ready
        issue), and every open issue whose thread has a ``/devloop agent`` command or an
        ``agent-choice`` record. Any other open issue has nothing to answer: without a record
        only the ``impl:`` labels it has count (the migration)."""
        names = {n for n in self.gh.repo_labels() if n.startswith(IMPLEMENTER_LABEL)}
        names |= {label_of(key) for key in admitted_keys(self.cfg)}
        ready = self.gh.issues_with_label(self.cfg.labels.ready)
        names |= {n for raw in ready for n in label_names(raw.get('labels') or [])
                  if n.startswith(IMPLEMENTER_LABEL)}
        todo = {raw['number'] for raw in ready}
        for name in sorted(names):
            todo |= {raw['number'] for raw in self.gh.issues_with_label(name)}
        for number in self.gh.open_issue_numbers():
            if _is_id(number) and number not in todo:
                comments = self.gh.issue_comments(number)
                if self._choice_records(comments) or self._choice_commands(comments):
                    todo.add(number)
        return todo

    def _choice_events_changed(self, number, stamp):
        """Whether issue ``number``, updated since ``stamp``, has an ``impl:`` label event not
        answered yet: past those its latest answer counted (``_choice_counts``), or, for an
        issue not answered by this process, one at ``stamp`` or later. An event that leaves
        the labels as they were counts too."""
        events = self._choice_events(self.gh.issue_history(number))
        known = self._choice_counts.get(number)
        if known is not None:
            return len(events) != known
        return any(e['at'] >= stamp for e in events)
