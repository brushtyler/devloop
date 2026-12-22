"""The reminders of the operator's waits (#1052): two conditions in which devloop waits for the
operator, told in the mailbox (``notify.Notifier`` with the backend ``mailbox``, #1050) once they
last beyond a threshold of the overlay (docs/devloop/guide.md, "Notices to the operator"). With
another backend (Telegram, an external channel) a reminder is only a line in the log:

- ``ESCALATION``: an issue or a PR in ``agent:needs-operator`` (under both its names) for more
  than ``[notify] escalation_hours`` (12 by default). The wait runs from the latest ``labeled``
  event of the label and ends when the label goes (or the issue or the PR closes). The issues
  are those ``issues_with_label`` lists, the PRs those of the snapshot. The events are read for
  a new episode, and again for one already known whose issue or PR GitHub reports updated since
  the previous complete read (``issues_updated_since``, ``prs_updated_since``, ``checked`` in
  the state): a label removed and added again between two ticks, or while devloop is stopped,
  is a new episode.
- ``HOST_STEP``: a hold of the auto-pin (``pin.held``, #462) whose merge is confirmed for more
  than ``[notify] host_step_hours`` (24 by default): its merge commit read on GitHub is recorded
  (``pin.merge_known``, by ``_alert_held_steps``), or it was found merged on the base branch
  (``outside``, ``pin.hold_merged``). A hold written before the merge (``pin.hold``) or whose
  merge has an unknown outcome (``uncertain``) waits. The wait runs from the ``at`` of the hold
  and ends when the hold is released. The steps on the host with the auto-pin off hold nothing,
  and have no reminder here.

Each occurrence of a condition on an issue or a PR is an **episode** (``Episodes``), whose
identity is the time it began: below the threshold nothing is sent; past it one activation;
the age that grows alone never sends it again; the end of an episode that was notified sends
one resolution; a new episode on the same issue or PR after a resolution is a reopening, sent
past the threshold as the activation. An episode the supervisor told under its key before the
threshold (``devloop notify --condition``, #1120, ``TOLD_FILE``) counts as told for its end and
for the next episode: its end sends the resolution, and a new episode after it is a reopening;
the reminder keeps its threshold. An event is delivered once its notice is sent, or there
is no mailbox (a line in the log): a failed send is tried again at the next tick, within the
interval of ``[notify]``. The episodes are in ``FILE`` of the state_dir, so that a restart does
not send them again; without the state_dir they last as long as the process.

A reminder never stops a tick: a list that cannot be read leaves its condition as it was, so
that a failed read is never taken for the end of a wait.
"""

import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .github import GitHubError
from .i18n import Catalog
from .notify import ACTIVATION, OFF, REOPENING, RESOLUTION, SENT, Notice, _Lock
from .pin import merge_known

ESCALATION = 'operator-escalation'
HOST_STEP = 'host-step-pending'
FILE = 'operator-waits.json'
# The episodes the supervisor told under their key (#1120, ``sharednotice``), maybe before the
# threshold of the reminder: written by ``devloop notify --condition`` alone (``record_told``);
# ``Episodes.step`` reads it at each step and never writes it. ``TOLD_LOCK`` (``told_lock``)
# orders the two: the supervisor holds it from the read of the open episode to the record of its
# notice, the dispatcher from the read of the record to the save of the episodes, so that an
# episode told is never closed and dropped as untold in between.
TOLD_FILE = 'operator-waits-told.json'
TOLD_LOCK = 'operator-waits-told.lock'
# The only backend of ``[notify]`` the reminders are sent on (#1052: no external channel).
CHANNEL = 'mailbox'
# How long the issue or PR of a resolved episode is remembered, so that a new episode on it is
# a reopening.
REMEMBER_SECONDS = 30 * 86400
HOUR = 3600
# The seconds before the previous complete read from which the issues and the PRs updated are
# read again, for the clocks of devloop and of GitHub that differ; and the form of that time.
MARGIN = 300
STAMP = '%Y-%m-%dT%H:%M:%SZ'

TEXTS = Catalog(
    en={
        f'{ESCALATION}:{ACTIVATION}': (
            '{subject} has waited for the operator (`agent:needs-operator`) since {since}, '
            'more than {hours} hours: decide on its escalation, then remove the label.'),
        f'{ESCALATION}:{REOPENING}': (
            '{subject} waits for the operator again (`agent:needs-operator`) since {since}, '
            'more than {hours} hours: decide on its escalation, then remove the label.'),
        f'{ESCALATION}:{RESOLUTION}': (
            '{subject} no longer waits for the operator: `agent:needs-operator` was removed, '
            'or it was closed.'),
        f'{HOST_STEP}:{ACTIVATION}': (
            'The step on the host of {subject} has held the auto-pin since {since}, more than '
            '{hours} hours: do the step, then pin by hand (`devloop pin`), which releases the '
            'hold.'),
        f'{HOST_STEP}:{REOPENING}': (
            'The step on the host of {subject} holds the auto-pin again since {since}, more '
            'than {hours} hours: do the step, then pin by hand (`devloop pin`), which releases '
            'the hold.'),
        f'{HOST_STEP}:{RESOLUTION}': (
            'The hold of the auto-pin for the step on the host of {subject} was released.'),
        f'{ESCALATION}:stopped': 'the work of devloop on {subject} (`agent:needs-operator`)',
        f'{ESCALATION}:action': ('decide on the escalation of {subject}, then remove '
                                 '`agent:needs-operator`'),
        f'{HOST_STEP}:stopped': ('the auto-pin of devloop, held by the step on the host of '
                                 '{subject}'),
        f'{HOST_STEP}:action': ('do the step on the host of {subject}, then pin by hand '
                                '(`devloop pin`)'),
        'actor': 'the operator',
    },
    it={
        f'{ESCALATION}:{ACTIVATION}': (
            '{subject} attende l\'operatore (`agent:needs-operator`) dal {since}, da più di '
            '{hours} ore: decidere sulla sua escalation, poi togliere la label.'),
        f'{ESCALATION}:{REOPENING}': (
            '{subject} attende di nuovo l\'operatore (`agent:needs-operator`) dal {since}, da più '
            'di {hours} ore: decidere sulla sua escalation, poi togliere la label.'),
        f'{ESCALATION}:{RESOLUTION}': (
            '{subject} non attende più l\'operatore: `agent:needs-operator` è stata tolta, o è '
            'stata chiusa.'),
        f'{HOST_STEP}:{ACTIVATION}': (
            'Il passo sull\'host della {subject} trattiene l\'auto-pin dal {since}, da più di '
            '{hours} ore: eseguire il passo, poi fissare a mano (`devloop pin`), che rilascia '
            'l\'hold.'),
        f'{HOST_STEP}:{REOPENING}': (
            'Il passo sull\'host della {subject} trattiene di nuovo l\'auto-pin dal {since}, da '
            'più di {hours} ore: eseguire il passo, poi fissare a mano (`devloop pin`), che '
            'rilascia l\'hold.'),
        f'{HOST_STEP}:{RESOLUTION}': (
            'L\'hold dell\'auto-pin per il passo sull\'host della {subject} è stato rilasciato.'),
        f'{ESCALATION}:stopped': 'il lavoro di devloop su {subject} (`agent:needs-operator`)',
        f'{ESCALATION}:action': ('decidere sull\'escalation di {subject}, poi togliere '
                                 '`agent:needs-operator`'),
        f'{HOST_STEP}:stopped': ('l\'auto-pin di devloop, trattenuto dal passo sull\'host della '
                                 '{subject}'),
        f'{HOST_STEP}:action': ('eseguire il passo sull\'host della {subject}, poi fissare a '
                                'mano (`devloop pin`)'),
        'actor': 'l\'operatore',
    })


def subject_key(kind, number):
    """The issue or PR of an episode, as the state keeps it: ``issue-N`` or ``pr-N``."""
    return f'{"pr" if kind == "pr" else "issue"}-{int(number)}'


def _subject(key):
    """``(kind, number)`` of ``subject_key``."""
    kind, _, number = key.partition('-')
    return kind, int(number)


class Episodes:
    """The episodes of the conditions (``step``), in ``FILE`` of ``state_dir`` (None: in memory).
    A file that cannot be read counts as empty, with a line in the log: a notice repeated is
    better than one lost."""

    def __init__(self, state_dir=None, log=print):
        self._path = Path(state_dir) / FILE if state_dir is not None else None
        self.log = log
        self._data = None
        self._lock = threading.Lock()

    def _load(self):
        if self._data is not None:
            return self._data
        data = {}
        if self._path is not None:
            try:
                data = json.loads(self._path.read_text(encoding='utf-8'))
            except FileNotFoundError:
                data = {}
            except (OSError, ValueError) as exc:
                self.log(f'  {FILE} not readable ({type(exc).__name__}): the waits of the operator '
                         'start again')
                data = {}
        if not isinstance(data, dict) or not isinstance(data.get('conditions'), dict):
            data = {'conditions': {}}
        self._data = data
        return data

    def _table(self, condition):
        table = self._load()['conditions'].setdefault(condition, {})
        if not isinstance(table.get('episodes'), list):
            table['episodes'] = []
        if not isinstance(table.get('resolved'), dict):
            table['resolved'] = {}
        table['episodes'] = [e for e in table['episodes'] if _valid(e)]
        return table

    def _save(self):
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(f'.{FILE}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(self._data, indent=2, sort_keys=True) + '\n',
                           encoding='utf-8')
            os.replace(tmp, self._path)
        except OSError as exc:
            self.log(f'  {FILE} not written ({exc.strerror or type(exc).__name__}): a restart '
                     'may send its notices again')

    def since(self, condition, subject):
        """The beginning of the open episode of ``condition`` on ``subject``, or None."""
        episode = self.opened(condition, subject)
        return episode['since'] if episode is not None else None

    def opened(self, condition, subject):
        """A copy of the open episode of ``condition`` on ``subject`` (``since``, ``notified``,
        ``reopening``, ``told``), or None. Only a read: nothing is written."""
        with self._lock:
            for e in self._table(condition)['episodes']:
                if e['subject'] == subject and e.get('ended') is None:
                    return dict(e)
        return None

    def _told(self, condition):
        """``{(subject, since)}``: the episodes of ``condition`` the supervisor told
        (``TOLD_FILE``), read again at each step, since another process writes it. Without the
        state_dir, the file or a readable one, none: the reminder at its threshold stays."""
        if self._path is None:
            return set()
        told = _read_told(self._path.parent, self.log)
        return {(subject, since) for c, subject, since, _ in told if c == condition}

    @contextmanager
    def _told_locked(self):
        """``told_lock`` of the state_dir, for ``step``; without the state_dir nothing to
        order, and a lock that cannot be taken is a line in the log, the step going on without
        it: the reminders do not stop for it."""
        if self._path is None:
            yield
            return
        lock = told_lock(self._path.parent)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            lock.__enter__()
        except OSError as exc:
            self.log(f'  {TOLD_LOCK} not taken ({exc.strerror or type(exc).__name__}): a notice '
                     'of the supervisor sent meanwhile may count as not told')
            yield
            return
        try:
            yield
        finally:
            lock.__exit__(None, None, None)

    def checked(self, condition):
        """The time of the previous complete read of ``condition`` (``step``), or None."""
        with self._lock:
            at = self._table(condition).get('checked')
        return at if isinstance(at, int) and not isinstance(at, bool) else None

    def step(self, condition, present, now, threshold, send, checked=None):
        """Advance ``condition`` to ``present`` (``{subject: since}``, every issue or PR in the
        condition now, with the time its episode began) at ``now``, with ``threshold`` seconds:
        an episode not in ``present`` (or with another beginning) ends, and one in it that is
        not open begins. ``send(event, subject, since)`` delivers an event and returns whether it
        went: the activation (or the reopening) of an open episode past the threshold, once; the
        resolution of an ended episode that was notified, or that the supervisor told
        (``TOLD_FILE``, recorded in the episode as ``told``), once. An event not delivered is
        tried again at the next step. ``checked``, when given, is recorded as the time of the
        read of ``present``, complete (``checked``). Returns the events delivered, as ``(event,
        subject, since)``. The step holds ``told_lock`` from the read of ``TOLD_FILE`` to the
        save: a notice of the supervisor is either recorded before it, or sent after it on the
        state it saved (#1120)."""
        with self._told_locked():
            return self._step(condition, present, now, threshold, send, checked)

    def _step(self, condition, present, now, threshold, send, checked):
        told = self._told(condition)
        with self._lock:
            table = self._table(condition)
            episodes, resolved = table['episodes'], table['resolved']
            for e in episodes:
                if (e['subject'], e['since']) in told:
                    e['told'] = True
                if e.get('ended') is None and present.get(e['subject']) != e['since']:
                    e['ended'] = now
            for subject, since in present.items():
                if any(e['subject'] == subject and e['since'] == since and e.get('ended') is None
                       for e in episodes):
                    continue
                again = subject in resolved or any(
                    e['subject'] == subject and (e.get('notified') or e.get('told'))
                    for e in episodes)
                episodes.append({'subject': subject, 'since': since, 'notified': False,
                                 'ended': None, 'reopening': again})
            done, kept = [], []
            for e in episodes:
                if e.get('ended') is not None:
                    if not e.get('notified') and not e.get('told'):
                        continue  # below the threshold and untold: it ends without a notice
                    if send(RESOLUTION, e['subject'], e['since']):
                        done.append((RESOLUTION, e['subject'], e['since']))
                        resolved[e['subject']] = now
                        continue
                elif not e.get('notified') and now - e['since'] >= threshold:
                    event = REOPENING if e.get('reopening') else ACTIVATION
                    if send(event, e['subject'], e['since']):
                        done.append((event, e['subject'], e['since']))
                        e['notified'] = True
                kept.append(e)
            table['episodes'] = kept
            table['resolved'] = {s: t for s, t in resolved.items()
                                 if isinstance(t, (int, float)) and 0 <= now - t < REMEMBER_SECONDS}
            if checked is not None:
                table['checked'] = int(checked)
            self._save()
            return done


def wait_notice(condition, subject, since, event, t):
    """``(notice, label)``: the ``Notice`` of ``event`` of ``condition`` on ``subject``
    (``subject_key``), whose episode began at ``since``, with the texts ``t``, and the issue or
    PR as the texts name it. The reminder of the dispatcher and the notice of the supervisor on
    the same episode (#1120, ``sharednotice``) share it, and so its key."""
    kind, number = _subject(subject)
    label = f'PR #{number}' if kind == 'pr' else f'issue #{number}'
    notice = Notice(condition=condition, issue=number if kind == 'issue' else 0,
                    pull=number if kind == 'pr' else 0, episode=str(since), event=event,
                    urgent=False, stopped=t(f'{condition}:stopped', subject=label),
                    since=since, action=t(f'{condition}:action', subject=label),
                    actor=t('actor'), unblocks_itself=False)
    return notice, label


def _read_told(state_dir, log=print):
    """The episodes told by the supervisor in ``TOLD_FILE`` of ``state_dir``, as ``(condition,
    subject, since, at)``; none without the file, and with a line in the log for one that cannot
    be read."""
    path = Path(state_dir) / TOLD_FILE
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log(f'  {TOLD_FILE} not readable ({type(exc).__name__}): the notices of the supervisor '
            'count as not told')
        return []
    entries = data.get('told') if isinstance(data, dict) else None
    return [(e['condition'], e['subject'], e['since'], e['at']) for e in entries or ()
            if _valid(e) and e.get('condition') in (ESCALATION, HOST_STEP)
            and isinstance(e.get('at'), (int, float)) and not isinstance(e.get('at'), bool)]


def told_lock(state_dir):
    """The lock of ``TOLD_FILE`` in ``state_dir`` (``TOLD_LOCK``, #1120): ``devloop notify
    --condition`` holds it from the read of the open episode to ``record_told``, and
    ``Episodes.step`` from the read of the record to the save of the episodes. A lock of the
    file (``flock``): not reentrant, also within the same process."""
    return _Lock(Path(state_dir) / TOLD_LOCK)


def record_told(state_dir, condition, subject, since, now, log=print):
    """Record in ``TOLD_FILE`` of ``state_dir`` that the supervisor told the episode of
    ``condition`` on ``subject`` begun at ``since`` (#1120, ``sharednotice``); the caller holds
    ``told_lock``: the next ``Episodes.step`` of the dispatcher copies it in the episode. The
    records older than ``REMEMBER_SECONDS`` go: their episode has been read by then. Returns
    whether it was written; a failure is a line in the log."""
    try:
        kept = [{'condition': c, 'subject': s, 'since': b, 'at': at}
                for c, s, b, at in _read_told(state_dir, log)
                if 0 <= now - at < REMEMBER_SECONDS and (c, s, b) != (condition, subject,
                                                                      int(since))]
        kept.append({'condition': condition, 'subject': subject, 'since': int(since),
                     'at': int(now)})
        path = Path(state_dir) / TOLD_FILE
        tmp = path.with_name(f'.{TOLD_FILE}.{os.getpid()}.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump({'told': kept}, fh, indent=2, sort_keys=True)
            fh.write('\n')
        os.replace(tmp, path)
    except OSError as exc:
        log(f'notify: {TOLD_FILE} not written ({exc.strerror or type(exc).__name__}): the '
            'dispatcher does not know the notice of the supervisor')
        return False
    return True


def _valid(e):
    return (isinstance(e, dict) and isinstance(e.get('subject'), str)
            and e['subject'].partition('-')[0] in ('issue', 'pr')
            and e['subject'].partition('-')[2].isdigit()
            and isinstance(e.get('since'), int) and not isinstance(e.get('since'), bool))


def epoch(at):
    """The seconds of the epoch of ``at``, a time in ISO 8601 as GitHub writes it, or None."""
    if not isinstance(at, str):
        return None
    try:
        when = datetime.fromisoformat(at.replace('Z', '+00:00'))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return int(when.timestamp())


def _when(since):
    return datetime.fromtimestamp(since, timezone.utc).strftime('%Y-%m-%d %H:%M UTC')


class WaitsMixin:
    """The methods of ``Dispatcher`` for the reminders of the operator's waits (#1052). They use
    ``self.cfg``, ``self.gh``, ``self.pinner``, ``self.notifier``, ``self.operator_waits``
    (``Episodes``), ``self.clock`` and ``self.log``."""

    def _remind_operator(self, snap):
        """The reminders of the two conditions, at each tick after the snapshot. Without a
        notifier, nothing. Never raises: a failure is logged by its class, and the condition is
        read again at the next tick."""
        if getattr(self, 'notifier', None) is None:
            return
        for name, remind in ((ESCALATION, self._remind_escalations),
                             (HOST_STEP, self._remind_host_steps)):
            try:
                remind(snap)
            except Exception as exc:  # only a reminder: its class, never its output
                self.log(f'  the reminder {name} not checked ({type(exc).__name__}): tried '
                         'again at the next tick')

    def _remind(self, condition, present, hours, checked=None):
        now = int(self.clock())
        language = self.cfg.language
        t = TEXTS.texts(language)
        backend = self.notifier.policy.backend
        external = self.notifier.enabled() and backend != CHANNEL

        def send(event, subject, since):
            if external:
                # No external channel (#1052): the event is delivered as this line alone.
                self.log(f'  reminder to the operator {condition} {subject}: {event}: only in '
                         f'the log, the backend {backend} of [notify] is not the {CHANNEL}')
                return True
            notice, label = wait_notice(condition, subject, since, event, t)
            text = t(f'{condition}:{event}', subject=label[0].upper() + label[1:],
                     since=_when(since), hours=hours)
            return self.notifier.notify(text, notice=notice) in (SENT, OFF)

        for event, subject, _ in self.operator_waits.step(condition, present, now,
                                                          hours * HOUR, send, checked):
            self.log(f'  reminder to the operator: {condition} {subject}: {event}')

    def _remind_escalations(self, snap):
        """``ESCALATION``: the issues (``issues_with_label``) and the PRs of the snapshot with an
        operator label. The beginning of an episode is the latest ``labeled`` event of those
        labels, read for a new one and again for a known one whose issue or PR was updated since
        the previous complete read (``_escalations_updated``), so that a label added again is a
        new episode. A read that fails leaves the known episode as it was, and the previous read
        as the one the next tick reads the updates from."""
        started = int(self.clock())
        lb = self.cfg.labels
        operator = lb.operator()
        labeled = {}
        for pr in snap.prs:
            names = set(pr.labels) & operator
            if names:
                labeled[subject_key('pr', pr.number)] = (pr.number, names)
        for label in sorted(operator):
            for raw in self.gh.issues_with_label(label):
                key = subject_key('issue', raw['number'])
                number, names = labeled.get(key, (raw['number'], set()))
                labeled[key] = (number, names | {label})
        known = {subject: self.operator_waits.since(ESCALATION, subject) for subject in labeled}
        known = {subject: since for subject, since in known.items() if since is not None}
        complete = True
        try:
            updated = self._escalations_updated(set(known))
        except GitHubError as exc:
            self.log(f'  the escalations updated not read, tried again at the next tick: {exc}')
            updated, complete = set(), False
        present = {}
        for subject, (number, names) in labeled.items():
            since = known.get(subject)
            if since is None or subject in updated:
                try:
                    since = self._escalation_since(number, names) or since or started
                except GitHubError as exc:
                    self.log(f'  the escalation of #{number} not dated, tried again at the next '
                             f'tick: {exc}')
                    complete = False
                    if since is None:
                        continue
            present[subject] = since
        self._remind(ESCALATION, present, self.cfg.notify.escalation_hours,
                     checked=started if complete else None)

    def _escalations_updated(self, known):
        """The subjects among ``known`` (``subject_key``) whose issue or PR GitHub reports
        updated since the previous complete read of the escalations, less ``MARGIN``: a label
        added or removed updates it. All of them without a previous read; none without
        ``known``. ``GitHubError`` when the updates cannot be read."""
        if not known:
            return set()
        checked = self.operator_waits.checked(ESCALATION)
        if checked is None:
            return set(known)
        stamp = time.strftime(STAMP, time.gmtime(checked - MARGIN))
        kinds = {_subject(subject)[0] for subject in known}
        updated = set()
        if 'issue' in kinds:
            updated |= {subject_key('issue', n) for n in self.gh.issues_updated_since(stamp)
                        if _number(n)}
        if 'pr' in kinds:
            updated |= {subject_key('pr', n) for n in self.gh.prs_updated_since(stamp)
                        if _number(n)}
        return updated & known

    def _escalation_since(self, number, names):
        """The latest ``labeled`` event of the labels ``names`` on ``number``, in seconds of the
        epoch; None when GitHub shows none."""
        times = [epoch(e.get('at')) for label in sorted(names)
                 for e in self.gh.label_events(number, label) if e.get('event') == 'labeled']
        times = [t for t in times if t is not None]
        return max(times) if times else None

    def _remind_host_steps(self, snap):
        """``HOST_STEP``: the holds of the auto-pin whose merge is confirmed (``_merge_confirmed``),
        from their ``at``. Nothing with ``[pin] auto`` off or without the auto-pin, and nothing
        while the file of the holds cannot be read."""
        if getattr(self, 'pinner', None) is None or not self.cfg.pin.auto:
            return
        steps = self.pinner.held() or []
        if any(not isinstance(s.get('pr'), int) or isinstance(s.get('pr'), bool) for s in steps):
            self.log('  the holds of the auto-pin are not readable: no reminder of the steps on '
                     'the host until they are')
            return
        present = {subject_key('pr', s['pr']): s['at'] for s in steps
                   if _merge_confirmed(s) and _number(s.get('at'))}
        self._remind(HOST_STEP, present, self.cfg.notify.host_step_hours)


def _number(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _merge_confirmed(step):
    """Whether the merge of the PR of the hold ``step`` is confirmed: its merge commit, read on
    GitHub, is recorded (``pin.merge_known``: ``_alert_held_steps`` records it once it reads the
    PR merged), or it was found merged on the base branch (``outside``, ``pin.hold_merged``).
    ``pin.hold`` writes the hold before the merge, with neither: a stop before the merge leaves
    it with the PR still open. An ``uncertain`` hold waits for ``_settle_host_steps``."""
    if step.get('uncertain'):
        return False
    return merge_known(step) is not None or step.get('outside') is True
