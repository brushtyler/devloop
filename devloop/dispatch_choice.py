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
(``CHOICE_MARGIN``), and those it could not answer. A read of those updates that a tick could
not complete is asked again, the same, by the next tick, and by the first tick after a restart
besides the reads at the start (``ChoiceResume``, kept in ``state_dir``, #1219), so that it
resumes from its checkpoint. The takeover answers the issue it takes first, so that the record
it reads is the latest (``_settle_choice``).

Who may choose (section 3.6, D8 (a)): the trusted users, and the supervisor on the issues where
its labels count (``label_admitters``). The command of anyone else is
ignored and only logged, as for ``capacity``; the label of anyone else is not a request, and the
projection removes it, or adds back the label of the choice in effect it removed.

Each request writes one ``agent-choice`` record of the dispatcher, with its answer
(``agentchoice.replay``), in the order of the issue's timeline, comments and label events
together; then the issue's ``impl:`` labels become the projection of the record in effect: its
label, created when the repository lacks it (D4 (c)), and no other. The migration of the labels
of before is made once, at the first tick ever (``ChoiceStart``, kept in ``state_dir``): later,
on an issue still without a record, every event is a request.

The reviewers (ADR 0012, P12-3, ``reviewerchoice``) are chosen in the same way, with
``/devloop agent reviewers`` and the ``rev:<kind>`` labels: on an issue, in the same reads as its
implementer (``_settle_choice``), by the same people; on a PR, after the snapshot
(``_reviewer_choices``), only by the trusted users. On a PR the commands and the label events
are read together, in the order of its timeline (``Tracker.label_timeline``), which also orders
those of the same second. A PR is read again when a ``/devloop agent`` command is written on it,
when its ``rev:`` labels are not those the previous read left, when it was updated since the
previous tick with a ``rev:`` event past those answered, even one that leaves its labels as they
were (``_rev_counts``), and the first time this process sees it. A set of reviewers of a PR is
checked at the level of the receipt of its head, the sensitive paths of its diff included.
"""

import copy
import json
import os
import re
import threading
import time
from pathlib import Path

from . import reviewerchoice as rv
from .agentchoice import (KIND, LABEL_COLOR, LABELED, TEXTS, UNLABELED, admitted_keys,
                          current_key, in_effect, label_of, parse_command, pr_implementer,
                          pr_pending, pr_periods, pr_records, pr_replay, projection, replay)
from .apipages import MAX_AGE as PAGES_MAX_AGE
from .choice import IMPLEMENTER, REVIEWERS, ReviewContext
from .config import IMPLEMENTER_LABEL, REVIEWER_LABEL
from .github import GitHubError
from .markdown import (carries_record, render_agent_choice, render_pr_implementer_choice,
                       render_reviewer_choice)
from .planning import implementer_decision, label_names
from .policy import MAX_LEVEL, MIN_LEVEL, evaluate, profile_of, recorded_level, valid_profile
from .tickreads import reads_fresh
from .workspace import WorkspaceError

# How far back, in seconds, from the previous read the comments are read again: a comment
# written while that read ran is not lost.
CHOICE_MARGIN = 300
# The place in the timeline of a command that has none: after the events of its second.
_LATE = float('inf')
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


class ChoiceResume:
    """The read of the updates of ``_agent_choices`` not completed yet (#1219): the time of the
    previous complete read it reads from (``since``, in seconds since the epoch) and the time of
    the tick that started it (``at``). Written before the read and removed once it completes, in
    ``state_dir`` (``FILE``), so that the first tick after a restart, whether a limit or the end
    of the process stopped the read in the middle of its pages, asks the same read, besides the
    reads at the start of the process, and resumes it from its checkpoint (``apipages``);
    without ``state_dir`` it lasts as long as the process. One older than the checkpoints
    (``apipages.MAX_AGE``), or that cannot be read, counts as missing."""

    FILE = 'agent-choice-resume.json'

    def __init__(self, state_dir=None):
        self._path = Path(state_dir) / self.FILE if state_dir is not None else None
        self._memory = None

    def since(self, now):
        """The ``since`` of the read stopped, or None."""
        data = self._memory
        if data is None and self._path is not None:
            try:
                data = json.loads(self._path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                data = None
        if not isinstance(data, dict):
            return None
        since, at = data.get('since'), data.get('at')
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (since, at)):
            return None
        return since if 0 <= now - at <= PAGES_MAX_AGE else None

    def save(self, since, at):
        """The read from ``since`` started by the tick of ``at``. ``OSError`` when the file cannot be
        written: it is kept in memory all the same."""
        self._memory = {'since': since, 'at': at}
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(f'.{self._path.name}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(self._memory) + '\n', encoding='utf-8')
            os.replace(tmp, self._path)

    def clear(self):
        """The read completed. ``OSError`` when the file cannot be removed."""
        self._memory = None
        if self._path is not None:
            self._path.unlink(missing_ok=True)


class ChoiceMixin:
    def _choice_records(self, comments, role=IMPLEMENTER):
        """The dispatcher's ``agent-choice`` records of ``role`` (the implementer of an issue,
        or the reviewers) of an issue's or a PR's ``comments``, oldest first. The records of
        the implementer of a PR are ``_pr_implementer_records``."""
        return [record for _, record in self._dispatcher_records(comments, KIND)
                if record.get('role') == role
                and not (role == IMPLEMENTER and pr_records([record]))]

    def _pr_implementer_records(self, comments):
        """The dispatcher's ``agent-choice`` records of the implementer of a PR (ADR 0012,
        P12-6) of its ``comments``, oldest first."""
        return pr_records(record for _, record in self._dispatcher_records(comments, KIND)
                          if record.get('role') == IMPLEMENTER)

    def _pr_implementer_periods(self, pr, comments):
        """When each implementer of ``pr`` could run its fixes and syncs (``pr_periods``,
        #834), from the dispatcher's records of its implementer among ``comments``, each
        answered when the comment that carries it was written."""
        found = [(comments[position].get('created_at'), record)
                 for position, record in self._dispatcher_records(comments, KIND)
                 if record.get('role') == IMPLEMENTER and pr_records([record])]
        return pr_periods(pr.meta, [record for _, record in found],
                          [answered for answered, _ in found])

    def _pr_implementer(self, pr):
        """The implementer in effect of ``pr``: that of its latest change (ADR 0012, P12-6),
        else that of its marker."""
        return pr_implementer(pr.meta, pr.implementer_records)

    def _may_choose(self, author):
        """Whether a login may choose the implementer of an issue opened by ``author``
        (section 3.6, D8 (a)): the trusted users, and the supervisor where its labels count
        (``_admitters``)."""
        admitters = self._admitters(author)
        return lambda login: bool(login) and login in admitters

    @staticmethod
    def _choice_commands(comments, history=None, role=IMPLEMENTER):
        """The ``/devloop agent`` commands of ``comments``, as ``{id, by, at, command}``, and
        ``seq``, the place of the comment in the ``timeline`` of the issue's ``history``, when
        it has it (``_choice_events``). ``role``: ``IMPLEMENTER``, every command of an issue
        but those for the reviewers; ``REVIEWERS``, those for the reviewers; None, all."""
        places = {name: i for i, (kind, name, *_) in enumerate((history or {}).get('timeline')
                                                               or ()) if kind == COMMENT}
        found = []
        for comment in comments:
            body = comment.get('body') or ''
            if not _is_id(comment.get('id')) or carries_record(body):
                continue
            command = parse_command(body)
            if command is None or (role is not None
                                   and (command.role == REVIEWERS) != (role == REVIEWERS)):
                continue
            at = comment.get('created_at')
            found.append({'id': comment['id'], 'by': (comment.get('author') or {}).get('login')
                          or '', 'at': at if isinstance(at, str) else '', 'command': command})
            if comment['id'] in places:
                found[-1]['seq'] = places[comment['id']]
        return found

    @staticmethod
    def _choice_events(history, prefix=IMPLEMENTER_LABEL):
        """The ``labeled`` and ``unlabeled`` events of the ``impl:`` labels (or of those of
        ``prefix``, ``rev:`` for the reviewers) of an issue's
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
                       and e['label'].startswith(prefix)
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

    @reads_fresh
    def _settle_choice(self, number):
        """Answer the choices of the implementer of issue ``number`` not answered yet, oldest
        first, then make its ``impl:`` labels the projection of the record in effect. Returns
        ``(records, labels)``: every ``agent-choice`` record, oldest first, and the ``impl:``
        labels the issue has now; ``(None, None)`` for an issue that is not open. Everything
        is read again here, never from the reads of the tick (``tickreads.reads_fresh``)."""
        issue = self.gh.issue(number)
        if str(issue.get('state') or 'OPEN').upper() != 'OPEN':
            self._choice_counts.pop(number, None)
            return None, None
        comments = self.gh.issue_comments(number)
        history = self.gh.issue_history(number)
        events = self._choice_events(history)
        labels = label_names(issue.get('labels') or [])
        records = self._choice_records(comments)
        may_choose = self._may_choose(history.get('author'))
        written, ignored = replay(self.cfg, number, records,
                                  self._choice_commands(comments, history), events, labels,
                                  may_choose, self._choice_start())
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
        # The reviewers of the issue (ADR 0012, P12-3), with the same reads.
        counted = self._settle_issue_reviewers(number, issue, comments, history, may_choose,
                                               after)
        # The ``impl:`` and ``rev:`` events answered, with those of the projections just made: a
        # later tick reads the issue again only for an event past them
        # (``_choice_events_changed``).
        self._choice_counts[number] = len(events) + len(add) + len(remove) + counted
        return after, want

    def _agent_choices(self, busy=()):
        """Answer the choices of the implementer of the issues where something may have changed
        since the previous tick (see the module), each with ``_settle_choice``. ``busy``: the
        numbers an action is running on, left to it and read again at the next tick. A read
        that fails leaves everything to the next tick."""
        started = self.clock()
        # The migration of the labels of before is made at the first tick ever, and only then.
        self._choice_start()
        # The read of the updates a tick stopped (#1219): of this process, from the previous
        # complete read; at the start of the process, of an earlier one (``ChoiceResume``).
        since = self._choice_since
        if since is None:
            since = self.choice_resume.since(started)
            self._choice_resuming = since is not None
        if since is not None and not self._choice_resuming:
            # Before the reads, so that a process that ends in the middle of their pages, for a
            # limit or for any other reason, leaves the ``since`` that asks the same read again
            # after a restart.
            self._choice_resuming = True
            try:
                self.choice_resume.save(since, started)
            except OSError as err:
                self.log(f'agent choices: the read is not kept in the state_dir ({err}): a '
                         f'restart in the middle of it reads it again from its first page')
        try:
            todo = self._choices_at_start() if self._choice_since is None else set()
            if since is not None:
                self._choices_updated(since, todo)
        except GitHubError as exc:
            self.log(f'agent choices: not read ({exc}); next tick')
            return
        if self._choice_resuming:
            self._choice_resuming = False
            try:
                self.choice_resume.clear()
            except OSError as err:
                self.log(f'agent choices: the read completed is not removed from the state_dir '
                         f'({err}): it gets too old after two hours')
        # On the issue of the summary the command chooses the runtime default of the project
        # (ADR 0012, P12-5, ``DefaultMixin``), never the agents of that issue.
        todo.discard(self.cfg.report.issue)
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

    def _choices_updated(self, since, todo):
        """Add to ``todo`` the issues where something may have changed since ``since`` (the
        time of the previous complete read, in seconds since the epoch): those with a comment
        written or edited since then that is a ``/devloop agent`` command, those it could not
        answer, and those updated with an ``impl:`` or ``rev:`` label event not answered
        yet."""
        stamp = time.strftime(STAMP, time.gmtime(since - CHOICE_MARGIN))
        commented = [c for c in self.gh.comments_since(stamp)
                     if _is_id(c.get('number'))
                     and c.get('id') not in self._choice_done | self._choice_ignored
                     and not carries_record(c.get('body') or '')
                     and parse_command(c.get('body')) is not None]
        todo |= {c['number'] for c in commented if not c.get('pull_request')}
        # The PRs with a command, for ``_reviewer_choices`` after the snapshot.
        self._choice_prs |= {c['number'] for c in commented if c.get('pull_request')}
        # The PRs updated since then, for a rev: event that leaves their labels as they were
        # (``_reviewer_choices``).
        self._rev_updated |= {n for n in self.gh.prs_updated_since(stamp) if _is_id(n)}
        todo |= set(self._choice_watch)
        todo |= {n for n in self.gh.issues_updated_since(stamp)
                 if _is_id(n) and n not in todo and self._choice_events_changed(n, stamp)}

    def _choices_at_start(self):
        """The issues the first tick of the process reads: the ready ones, those with an
        ``impl:`` label (of the repository, of the implementers configured, or seen on a ready
        issue), and every open issue whose thread has a ``/devloop agent`` command or an
        ``agent-choice`` record. Any other open issue has nothing to answer: without a record
        only the ``impl:`` labels it has count (the migration)."""
        prefixes = (IMPLEMENTER_LABEL, REVIEWER_LABEL)
        names = {n for n in self.gh.repo_labels() if n.startswith(prefixes)}
        names |= {label_of(key) for key in admitted_keys(self.cfg)}
        names |= {rv.label_of(key) for key in self.cfg.pool()}
        ready = self.gh.issues_with_label(self.cfg.labels.ready)
        names |= {n for raw in ready for n in label_names(raw.get('labels') or [])
                  if n.startswith(prefixes)}
        todo = {raw['number'] for raw in ready}
        for name in sorted(names):
            todo |= {raw['number'] for raw in self.gh.issues_with_label(name)}
        for number in self.gh.open_issue_numbers():
            if _is_id(number) and number not in todo:
                comments = self.gh.issue_comments(number)
                if (self._choice_records(comments) or self._choice_commands(comments, role=None)
                        or self._choice_records(comments, REVIEWERS)):
                    todo.add(number)
        return todo

    def _choice_events_changed(self, number, stamp):
        """Whether issue ``number``, updated since ``stamp``, has an ``impl:`` label event not
        answered yet: past those its latest answer counted (``_choice_counts``), or, for an
        issue not answered by this process, one at ``stamp`` or later. An event that leaves
        the labels as they were counts too."""
        history = self.gh.issue_history(number)
        events = (self._choice_events(history)
                  + self._choice_events(history, REVIEWER_LABEL))
        known = self._choice_counts.get(number)
        if known is not None:
            return len(events) != known
        return any(e['at'] >= stamp for e in events)

    # The reviewers (ADR 0012, P12-3) ------------------------------------------------------
    def _publish_reviewer_choice(self, number, target, records, written, labels, base=None):
        """Answer each record of ``written``, then make the ``rev:`` labels of issue or PR
        ``number`` (``labels``, its labels now) the projection of every record. Returns
        ``(after, changes)``: the records after them, and the labels added (``+name``) and
        removed (``-name``)."""
        cfg = self.cfg
        after = records + written
        self._choice_done |= {r.get('comment') for r in written if r.get('source') == 'command'}
        want = rv.projection(after, base)
        present = {name for name in labels if name.startswith(REVIEWER_LABEL)}
        remove, add = sorted(present - want), sorted(want - present)
        changes = [*(f'+{n}' for n in add), *(f'-{n}' for n in remove)]
        for i, record in enumerate(written):
            last = i == len(written) - 1
            self.gh.comment(number, render_reviewer_choice(
                record, records + written[:i + 1], base, changes if last else (), cfg.language))
            if record['outcome'] == rv.REFUSED:
                what = f'refused: {record["refusal"]}'
            elif record['outcome'] == rv.PENDING:
                what = (f'leaves the set {", ".join(record["keys"])} pending: '
                        f'{record["missing"]}')
            else:
                what = f'chooses the reviewers {", ".join(record["keys"]) or "default"}'
            self.log(f'  {record["target"]} #{number}: {record["source"]} of {record["by"]} '
                     f'{what}, scope only this one')
        if add:
            existing = set(self.gh.repo_labels())
            for name in add:
                if name not in existing:
                    key = next((k for k in rv.working_keys(after, base)
                                if rv.label_of(k) == name), name)
                    self.gh.ensure_label(name, rv.LABEL_COLOR, rv.TEXTS.texts(cfg.language)(
                        'label_description', agent=key))
        if add or remove:
            self.gh.edit_labels(number, add=add, remove=remove)
            self.log(f'  #{number}: rev: labels {", ".join(changes)}, the projection of the '
                     'choice of the reviewers')
        return after, changes

    def _log_ignored(self, number, ignored):
        """Log once each command of whoever may not choose the reviewers of ``number``."""
        for command in ignored:
            if command['id'] not in self._choice_ignored:
                self._choice_ignored.add(command['id'])
                self.log(f'  #{number}: ignored `/devloop agent` by {command["by"]}: the author '
                         'may not choose the reviewers here')

    def _issue_review_context(self, issue, history, implementer_records):
        """The ``choice.ReviewContext`` a set of reviewers of an issue is checked with: the
        default level of the project (the PR's may rise, and the round checks it again), and the
        implementer the takeover would choose now as the only author, or ``roles.implementer``
        when it would go to the operator."""
        cfg = self.cfg
        key, _, problem, _ = implementer_decision(
            cfg, issue.get('labels') or [], history.get('labeled') or [],
            self._admitters(history.get('author')), in_effect(implementer_records),
            self._runtime_implementer())
        if problem or key not in cfg.agents:
            key = cfg.implementer
        agent = cfg.agent(key)
        level = min(MAX_LEVEL, max(MIN_LEVEL, cfg.review_policy.default_level))
        # Every model of the implementer, at every grade of its scale (ADR 0010, D-A).
        return ReviewContext(level=level,
                             profile=lambda k, model: self._profile(k, 'review', model),
                             implementer=tuple(agent.every_model()),
                             authors=[self._profile(key, 'write', m)
                                      for m in agent.every_model()])

    def _settle_issue_reviewers(self, number, issue, comments, history, may_choose,
                                implementer_records):
        """Answer the choices of the reviewers of issue ``number`` not answered yet, with the
        reads of ``_settle_choice``. Returns how many ``rev:`` events it counted, those of the
        projection included."""
        events = self._choice_events(history, REVIEWER_LABEL)
        records = self._choice_records(comments, REVIEWERS)
        commands = self._choice_commands(comments, history, REVIEWERS)
        written = []
        if rv.pending(records, commands, events):
            judge = rv.Judge(self.cfg, self._issue_review_context(issue, history,
                                                                  implementer_records),
                             rv.TEXTS.texts(self.cfg.language))
            written, ignored = rv.replay(self.cfg, number, rv.ISSUE, records, commands, events,
                                         may_choose, judge)
            self._log_ignored(number, ignored)
        labels = label_names(issue.get('labels') or [])
        _, changes = self._publish_reviewer_choice(number, rv.ISSUE, records, written, labels)
        return len(events) + len(changes)

    def _issue_reviewer_set(self, number):
        """The set of reviewers the choice in effect on issue ``number`` gives its PR when it
        opens (``reviewerchoice.MARKER_FIELD``), or None for the default."""
        return rv.chosen_set(rv.in_effect(self._choice_records(self.gh.issue_comments(number),
                                                               REVIEWERS)))

    def _pr_reviewer_set(self, pr, comments):
        """The set of reviewers in effect on ``pr`` (``reviewerchoice.effect_set``): the record
        in effect of its ``comments``, or the set its marker carried from the issue; None for
        the default."""
        return rv.effect_set(self._choice_records(comments, REVIEWERS),
                             rv.valid_set(pr.meta.get(rv.MARKER_FIELD)))

    def _choice_level(self, pr):
        """The level a set of reviewers of ``pr`` is checked at when it is chosen: that of the
        receipt of its pushed head (``policy.evaluate``, as ``_receipt``): the default of the
        project, 2 with the level label of a trusted user or a sensitive path in its diff, and
        the highest one already recorded on it. Level 0 does not count: it has no reviewers,
        and a set is checked at level 1 at least. ``WorkspaceError`` when the diff cannot be
        read."""
        cfg, policy = self.cfg, self.cfg.review_policy
        base, head, changes = self.ws.review_diff(pr.head_ref)
        receipt = evaluate(policy, pr=pr.number, base=base, head=head, changes=changes,
                           labelers=self.gh.labelers(pr.number, policy.label),
                           trusted_users=cfg.trusted_users,
                           previous_level=recorded_level(pr.reviews + pr.policy),
                           select=lambda level: [])
        return min(MAX_LEVEL, max(MIN_LEVEL, receipt['level']))

    def _pr_view(self, pr, comments, implementer_records=None):
        """A copy of ``pr`` with what its ``comments`` record now: its reviews, fixes, syncs,
        policy records, closures and changes of the implementer (``implementer_records``, when
        given: those just written too)."""
        view = copy.copy(pr)
        view.implementer_records = (self._pr_implementer_records(comments)
                                    if implementer_records is None
                                    else list(implementer_records))
        entries = self._marker_entries(view, comments, 'review')
        view.reviews = [record for _, record in sorted(entries,
                                                       key=lambda e: (e[1]['round'], e[0]))]
        view.fixes = self._fixes(view, comments, entries)
        view.syncs = self._markers(view, comments, 'sync')
        view.policy = self._markers(view, comments, 'policy')
        view.closures = self._closures(view, comments)
        view.reviewer_choice = self._pr_reviewer_set(view, comments)
        return view

    def _pr_review_context(self, pr, comments, implementer_records=None):
        """The ``choice.ReviewContext`` a set of reviewers of ``pr`` is checked with, from its
        ``comments`` (and ``implementer_records``, ``_pr_view``): the data of ``_select`` (every
        author of the PR, at every level since ADR 0012, P12-6)."""
        view = self._pr_view(pr, comments, implementer_records)
        level = self._choice_level(view)
        if self.cfg.review_policy.provider_quorum or level > 1:
            return self._review_context(view, level, authors=self._authors(view))
        return self._review_context(view, level, implementer=self._implementer_agents(view))

    def _replaced_profile(self, view, comments, key, records):
        """The profile of the implementer ``key`` of ``view`` that a change replaces (ADR 0012,
        P12-6), ``records`` the records of the implementer of the PR before the change, those of
        ``comments`` first: the one it writes with now, when configured; else the latest one a
        record of the PR keeps of that same implementer: the PR's marker, when ``key`` is its
        implementer; a fix or a sync written while ``key`` was the implementer in effect (by its
        place among ``comments``: a change is answered only when no turn runs on the PR); a
        change before that replaced ``key``. None when none does: a profile of another
        implementer is never taken for it."""
        if key in self.cfg.agents:
            return self._profile(key, 'write')
        stored = [position for position, record in self._dispatcher_records(comments, KIND)
                  if record.get('role') == IMPLEMENTER and pr_records([record])]
        # The records just written, not among ``comments`` yet, come after all of them.
        places = stored + [len(comments) + i for i in range(len(records) - len(stored))]
        changes = [(place, record) for place, record in zip(places, records)
                   if record.get('outcome') == 'chosen']
        initial = (view.meta or {}).get('implementer')

        def effective(position):
            return next((r['key'] for place, r in reversed(changes) if place < position),
                        initial)

        found = [(-1, profile_of(view.meta))] if initial == key else []
        found += [(position, profile_of(record)) for kind in ('fix', 'sync')
                  for position, record in self._marker_entries(view, comments, kind)
                  if effective(position) == key]
        found += [(place, record.get('replaced_profile')) for place, record in changes
                  if record.get('replaced') == key]
        # By place only, never by the profiles: at the same place the order they are read in.
        known = sorted(((place, p) for place, p in found if valid_profile(p)),
                       key=lambda item: item[0])
        return known[-1][1] if known else None

    def _settle_pr_implementer(self, pr, comments, commands, reviewer_set=None):
        """Answer the commands ``commands`` for the implementer of ``pr`` not answered yet (ADR
        0012, P12-6, D9 (b)), oldest first: only the trusted users change it (D8 (a)). A change
        holds from the next fix or sync: ``_reviewer_choices`` leaves to the next tick a PR an
        action is running on. Each change is checked with the constraints of the implementer
        (``choice.check``) and with those of the reviewers of the next round, the new
        implementer among the authors (``_select``, as the round will): a set of reviewers
        chosen for the PR (``reviewer_set``, the one in effect at the command:
        ``_settle_pr_reviewers``) that would no longer be enough refuses it; without one the
        change holds, and its answer says when the next round would have no reviewer. ``pr``
        has the records before them (``implementer_records``) and gets those after them."""
        cfg, number = self.cfg, pr.number
        records = list(pr.implementer_records)
        if not commands:
            return
        view = self._pr_view(pr, comments, records)
        view.reviewer_choice = reviewer_set

        def judge(key, after):
            # The reviewers the next round would choose with ``key`` among the authors, as the
            # round will (``_select``). A set chosen for the PR that would no longer be enough
            # refuses the change (section 3.7); without one, the answer only says so.
            hypothetical = copy.copy(view)
            hypothetical.implementer_records = after
            reviewers, problem = self._select(hypothetical, self._choice_level(hypothetical),
                                              fresh=True)
            if reviewers:
                return '', ''
            if rv.valid_set(view.reviewer_choice):
                return problem, ''
            return '', problem

        written, ignored = pr_replay(cfg, number, pr.meta, records, commands,
                                     lambda login: login in cfg.trusted_users,
                                     lambda key, done: self._replaced_profile(view, comments, key,
                                                                              done),
                                     judge)
        for command in ignored:
            if command['id'] not in self._choice_ignored:
                self._choice_ignored.add(command['id'])
                self.log(f'  PR #{number}: ignored `/devloop agent implementer` by '
                         f'{command["by"]}: only the trusted users change the implementer of a '
                         'PR')
        self._choice_done |= {r['comment'] for r in written}
        for i, record in enumerate(written):
            now = pr_implementer(pr.meta, records + written[:i + 1])
            self.gh.comment(number, render_pr_implementer_choice(record, now, cfg.language))
            self.log(f'  PR #{number}: command of {record["by"]} '
                     + (f'refused: {record["refusal"]}' if record['outcome'] == 'refused'
                        else f'changes the implementer from {record["replaced"]} to '
                             f'{record["key"]}')
                     + ', scope only this PR')
        pr.implementer_records = records + written

    def _rev_events(self, timeline):
        """The events of the ``rev:`` labels of a PR's ``timeline`` (``Tracker.label_timeline``),
        as ``_choice_events`` gives them."""
        return self._choice_events({'timeline': timeline}, REVIEWER_LABEL)

    @reads_fresh
    def _settle_pr_reviewers(self, pr, timeline=None):
        """Answer the choices of the reviewers of ``pr`` (of the snapshot) not answered yet,
        oldest first, then make its ``rev:`` labels the projection of the records; ``pr`` gets
        its labels and its set in effect (``reviewer_choice``) of after them, and the records
        of its implementer (``implementer_records``). The commands that change its implementer
        (ADR 0012, P12-6, ``_settle_pr_implementer``) are answered among them, in the order of
        the timeline: each choice, of either role, is checked with what the choices before it
        left, the reviewers chosen before a change of the implementer, the implementers chosen
        before a choice of the reviewers. Only the trusted users choose on a PR (D8 (a)); a
        command for another role is refused. The commands and the label events are those of
        the PR's timeline (``timeline``, read here without it), in its order, which also orders
        those of the same second. Its thread is read again here, never from the reads of the
        tick (``tickreads.reads_fresh``)."""
        cfg, number = self.cfg, pr.number
        comments = self.gh.pr_comments(number)
        history = {'timeline': self.gh.label_timeline(number) if timeline is None else timeline}
        records = self._choice_records(comments, REVIEWERS)
        commands = self._choice_commands(comments, history, role=None)
        pr.implementer_records = self._pr_implementer_records(comments)
        # The commands for the implementer of the PR (ADR 0012, P12-6), each in its place: the
        # choices of the reviewers before it are answered first, and those after it with the
        # new implementer among the authors. Every other command, for any other role too, is
        # answered as a choice of the reviewers.
        steps = pr_pending(pr.implementer_records,
                           [c for c in commands if c['command'].role == IMPLEMENTER])
        commands = [c for c in commands if c['command'].role != IMPLEMENTER]
        base = rv.valid_set(pr.meta.get(rv.MARKER_FIELD))
        events = self._rev_events(history['timeline'])
        changes = []
        for step in [*steps, None]:
            if step is None:
                now, seen = commands, events
            else:
                cut = (step['at'], step.get('seq', _LATE))
                now = [c for c in commands if (c['at'], c.get('seq', _LATE)) < cut]
                seen = [e for e in events if (e['at'], e.get('seq', _LATE)) < cut]
            written = []
            if rv.pending(records, now, seen):
                judge = rv.Judge(cfg, self._pr_review_context(pr, comments,
                                                              pr.implementer_records),
                                 rv.TEXTS.texts(cfg.language))
                written, ignored = rv.replay(cfg, number, rv.PR, records, now, seen,
                                             lambda login: login in cfg.trusted_users, judge,
                                             base)
                self._log_ignored(number, ignored)
            if written or step is None:
                records, done = self._publish_reviewer_choice(number, rv.PR, records, written,
                                                              pr.labels, base)
                pr.labels = ((set(pr.labels) - {c[1:] for c in done if c[0] == '-'})
                             | {c[1:] for c in done if c[0] == '+'})
                changes += done
            if step is not None:
                self._settle_pr_implementer(pr, comments, [step],
                                            rv.effect_set(records, base))
        pr.reviewer_choice = rv.effect_set(records, base)
        self._rev_seen[number] = frozenset(n for n in pr.labels
                                           if n.startswith(REVIEWER_LABEL))
        # The ``rev:`` events answered, with those of the projection just made: a PR updated
        # later is read again only for an event past them, even one that leaves its labels as
        # they were.
        self._rev_counts[number] = len(events) + len(changes)

    def _reviewer_choices(self, snap, busy=()):
        """Answer the choices of the reviewers of the PRs of ``snap`` where something may have
        changed (see the module), each with ``_settle_pr_reviewers``. ``busy``: the numbers an
        action is running on, read again at the next tick. A read that fails leaves the PR to
        the next tick."""
        todo = set(self._choice_prs) | set(self._rev_watch)
        updated = set(self._rev_updated)
        self._choice_prs, self._rev_updated = set(), set()
        watch = []
        for pr in snap.prs:
            if not pr.meta:
                continue
            number = pr.number
            present = frozenset(n for n in pr.labels if n.startswith(REVIEWER_LABEL))
            changed = number in todo or self._rev_seen.get(number) != present
            if not changed and number not in updated:
                continue
            if number in busy:
                if changed:
                    watch.append(number)
                else:
                    self._rev_updated.add(number)
                continue
            try:
                timeline = None
                if not changed:
                    # Updated since the previous read with the same rev: labels: read again
                    # only for a rev: event past those answered (a label removed and added
                    # back between two ticks).
                    timeline = self.gh.label_timeline(number)
                    if len(self._rev_events(timeline)) == self._rev_counts.get(number):
                        continue
                self._settle_pr_reviewers(pr, timeline)
            except (GitHubError, WorkspaceError) as exc:
                self.log(f'  PR #{number}: the choice of the reviewers is not answered '
                         f'({exc}); next tick')
                watch.append(number)
        self._rev_watch = tuple(watch)
