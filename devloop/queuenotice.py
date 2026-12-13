"""The notices of the queue to the operator (#1051, child B of #1048): two conditions of the
dispatcher, told with ``devloop notify`` and the envelope of the mailbox (``notify.Notice``).

- **The stopped queue** (``QUEUE_STOPPED``): ready issues that may start (``startable``: not
  blocked by a label, an open prerequisite, a dependency cycle or a merged PR, and admitted) and
  no turn nor PR in progress (no action planned or running, no issue being worked on, no open
  PR), for ``[notify] queue_stopped_minutes`` (``config.QUEUE_STOPPED_MINUTES``, 2 hours). The
  condition holds from the first tick that sees it, in ticks not farther apart than the longer
  of the threshold and ``QueueNotices.gap`` (twice the wait of the loop between two ticks,
  ``gap_for``): a loop stopped longer (a pause, a restart) starts the count again, while the
  normal wait of the loop never does, however short the threshold.
- **The cap of the authorizations of the supervisor** (``AUTHORIZATION_CAP``): a ready issue
  the supervisor opened and authorized, refused because its authorizations of the UTC day
  reached ``[delegations] max_authorizations_per_day``. It lasts until the authorizations of
  the day are again below the cap in force (the operator raised it) or the UTC day ends; it
  unblocks by itself at midnight UTC. At most ``[notify] authorization_cap_notices_per_day``
  (``config.AUTHORIZATION_CAP_NOTICES``, 1) notices of activation and reopening per UTC day and
  project, however many issues are refused; the resolution is always sent, outside that limit
  (the default accepted on #1051).

Each condition has **episodes**: an episode opens when the condition is told (its activation,
or its reopening when the previous episode of the same condition began on the same UTC day),
and closes with its resolution, a distinct event. While nothing changes nothing is sent again:
the age of the condition alone never repeats the notice. A reopening is a new episode in the
state also when the daily limit suppresses its notice. The state is ``STATE_FILE`` in the
state_dir, written at each change; one that cannot be read starts again, with a line in the
log. Neither condition mentions anyone nor uses an external channel: the notices are sent only
with ``[notify] backend = "mailbox"`` (``CHANNEL``); with another backend each event is a line
of the log alone, as the reminders of ``waits`` (#1052).
"""

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .i18n import Catalog
from .notify import ACTIVATION, REOPENING, RESOLUTION, Notice

STATE_FILE = 'queue-notices.json'
QUEUE_STOPPED = 'queue-stopped'
AUTHORIZATION_CAP = 'authorization-cap'
# The only backend of ``[notify]`` the notices are sent on (#1051: no external channel).
CHANNEL = 'mailbox'
# How many issues a notice names.
SHOWN = 10
# The wait of ``devloop run`` between two ticks without news (``runloop.IDLE_TIMEOUT``, its
# default ``--idle-timeout``).
IDLE_TIMEOUT = 900

TEXTS = Catalog(
    en={
        'stopped_what': 'the queue: {count} ready issues ({issues}) and no turn nor PR in progress',
        'stopped_action': ('find why no ready issue starts (`devloop status`, the log of the '
                           'loop: a capacity limit, the roles at rest, a label) and remove the '
                           'cause'),
        'stopped_actor': 'the operator',
        'stopped_text': ('The queue is stopped since {since}: {count} ready issues ({issues}) '
                         'and no turn nor PR in progress for more than {minutes} minutes. '
                         'devloop does not know whether it starts again by itself: see '
                         '`devloop status` and the log of the loop.'),
        'stopped_resolved': ('The queue moves again: the stop that began at {since} is over '
                             '({why}).'),
        'why_active': 'a turn or a PR is in progress',
        'why_empty': 'no ready issue waits any more',
        'cap_what': ('the start of the ready issues opened and authorized by the supervisor '
                     '(refused: {issues})'),
        'cap_action': ('`{label}` of a trusted user on {issues}, or the operator raises the cap '
                       '(`[delegations] max_authorizations_per_day_until`)'),
        'cap_actor': 'a trusted user (`trusted_users`), or the operator for the cap',
        'cap_at': 'at midnight UTC ({at})',
        'cap_text': ('The authorizations of the supervisor of {day} (UTC) reached their daily '
                     'cap, {cap} (`[delegations] max_authorizations_per_day`): the ready issues '
                     'it authorized are refused ({issues}) and do not start. The count starts '
                     'again at midnight UTC; a trusted user may add `{label}` at any time. At '
                     'most {limit} such notices per UTC day.'),
        'cap_resolved': ('The cap of the authorizations of the supervisor no longer stops the '
                         'queue ({why}).'),
        'why_day': 'a new UTC day',
        'why_raised': 'the authorizations of the day are below the cap in force',
    },
    it={
        'stopped_what': ('la coda: {count} issue pronte ({issues}) e nessun turno né PR in '
                         'corso'),
        'stopped_action': ('trovare perché nessuna issue pronta parte (`devloop status`, il log '
                           'del ciclo: un limite di capacità, i ruoli a riposo, una label) e '
                           'togliere la causa'),
        'stopped_actor': 'l\'operatore',
        'stopped_text': ('La coda è ferma dalle {since}: {count} issue pronte ({issues}) e '
                         'nessun turno né PR in corso da più di {minutes} minuti. devloop non sa '
                         'se riparte da sola: vedere `devloop status` e il log del ciclo.'),
        'stopped_resolved': ('La coda si muove di nuovo: il fermo iniziato alle {since} è finito '
                             '({why}).'),
        'why_active': 'un turno o una PR è in corso',
        'why_empty': 'nessuna issue pronta aspetta più',
        'cap_what': ('l\'avvio delle issue pronte aperte e autorizzate dal supervisore '
                     '(rifiutate: {issues})'),
        'cap_action': ('`{label}` di un utente fidato su {issues}, oppure l\'operatore alza il '
                       'tetto (`[delegations] max_authorizations_per_day_until`)'),
        'cap_actor': 'un utente fidato (`trusted_users`), o l\'operatore per il tetto',
        'cap_at': 'alla mezzanotte UTC ({at})',
        'cap_text': ('Le autorizzazioni del supervisore del {day} (UTC) hanno raggiunto il '
                     'tetto giornaliero, {cap} (`[delegations] max_authorizations_per_day`): le '
                     'issue pronte che ha autorizzato sono rifiutate ({issues}) e non partono. '
                     'Il conteggio riparte alla mezzanotte UTC; un utente fidato può mettere '
                     '`{label}` in ogni momento. Al più {limit} avvisi così per giorno UTC.'),
        'cap_resolved': ('Il tetto delle autorizzazioni del supervisore non ferma più la coda '
                         '({why}).'),
        'why_day': 'un nuovo giorno UTC',
        'why_raised': 'le autorizzazioni del giorno sono sotto il tetto in vigore',
    })


def utc(seconds):
    """``seconds`` of the epoch as a UTC time, ``YYYY-MM-DDTHH:MM:SSZ``."""
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def day_of(seconds):
    """The UTC day of ``seconds``, ``YYYY-MM-DD``."""
    return utc(seconds)[:10]


def midnight_after(seconds):
    """The midnight UTC that ends the day of ``seconds``."""
    day = datetime.fromtimestamp(seconds, timezone.utc).date() + timedelta(days=1)
    return f'{day.isoformat()}T00:00:00Z'


def listed(numbers):
    """``#a, #b``, at most ``SHOWN`` of them named."""
    numbers = list(numbers)
    more = len(numbers) - SHOWN
    return ', '.join(f'#{n}' for n in numbers[:SHOWN]) + (f' (+{more})' if more > 0 else '')


def gap_for(idle_timeout):
    """The longest distance between two ticks of a loop that runs with ``idle_timeout``, the
    seconds of its wait without news: twice that wait, the time of a tick included. Two ticks
    farther apart mean a loop that stopped (a pause, a restart)."""
    return 2 * idle_timeout


# The distance between two ticks past which the stopped queue counts again, with the default
# wait of the loop (#1051): 30 minutes.
GAP_SECONDS = gap_for(IDLE_TIMEOUT)


def startable(snapshot, cfg):
    """The numbers of the ready issues of ``snapshot`` that nothing blocks: admitted, without a
    label that holds them (``blocked_labels``, the operator's, ``agent:working``,
    ``agent:needs-supervisor``), an open prerequisite, a dependency cycle or a merged PR."""
    lb = cfg.labels
    held = set(cfg.blocked_labels) | lb.operator() | {lb.working, lb.needs_supervisor}
    return sorted(issue['number'] for issue in snapshot.ready_issues
                  if issue.get('admitted', True) and not (set(issue.get('labels') or ()) & held)
                  and not issue.get('blocked_by') and not issue.get('cycle')
                  and not issue.get('merged'))


class QueueNotices:
    """The two conditions of the queue of a project, with their state in ``state_dir`` (None:
    in memory only) and their notices through ``notifier`` (``notify.Notifier``, or None: only
    the lines of ``log``). ``clock`` is the wall clock. ``gap``: the distance between two ticks
    past which the loop counts as stopped and the stopped queue counts again, when longer than
    its threshold (``gap_for`` of the wait of ``devloop run``). Safe for the threads of the
    continuous mode: a refusal of the cap comes from the worker of an implementation."""

    def __init__(self, state_dir, notifier=None, *, log=print, clock=time.time,
                 gap=GAP_SECONDS):
        self.path = Path(state_dir) / STATE_FILE if state_dir is not None else None
        self.gap = gap
        self.notifier = notifier
        self.log = log
        self.clock = clock
        self._lock = threading.Lock()
        self._state = None

    # The stopped queue -----------------------------------------------------------------------
    def queue(self, snapshot, cfg, active):
        """At each tick, with its ``snapshot`` and whether a turn runs or is planned
        (``active``): the notice of the stopped queue after ``queue_stopped_minutes``, once per
        episode, and its resolution once the queue moves again."""
        now = self.clock()
        ready = startable(snapshot, cfg)
        busy = active or bool(snapshot.prs) or bool(snapshot.working_issues)
        threshold = cfg.notify.queue_stopped_minutes * 60
        # Only a stop of the loop longer than the threshold starts the count again, never the
        # normal wait of the loop between two ticks (#1051).
        gap = max(threshold, self.gap)
        t = TEXTS.texts(cfg.language)
        with self._lock:
            st = self._load()[QUEUE_STOPPED]
            if busy or not ready:
                if st.get('since') is None and not st.get('open'):
                    return
                st['since'] = st['seen'] = None
                episode, since = st.get('open'), st.get('open_since') or 0
                st['open'] = ''
                self._save()
                if not episode:
                    return
                notice = Notice(condition=QUEUE_STOPPED, episode=episode, event=RESOLUTION,
                                urgent=False, since=since)
                text = t('stopped_resolved', since=utc(since),
                         why=t('why_active') if busy else t('why_empty'))
            else:
                since, seen = st.get('since'), st.get('seen')
                if (not isinstance(since, (int, float)) or not isinstance(seen, (int, float))
                        or not 0 <= now - seen <= gap):
                    since = now  # the first tick that sees it, or one after a gap
                st['since'], st['seen'] = since, now
                if st.get('open') or now - since < threshold:
                    self._save()
                    return
                episode = str(int(since))
                event = REOPENING if st.get('day') == day_of(since) else ACTIVATION
                st.update(open=episode, open_since=since, day=day_of(since))
                self._save()
                issues = listed(ready)
                notice = Notice(condition=QUEUE_STOPPED, episode=episode, event=event,
                                urgent=False, since=since,
                                stopped=t('stopped_what', count=len(ready), issues=issues),
                                action=t('stopped_action'), actor=t('stopped_actor'))
                text = t('stopped_text', since=utc(since), count=len(ready), issues=issues,
                         minutes=cfg.notify.queue_stopped_minutes)
        self._send(notice, text)

    # The cap of the authorizations of the supervisor -----------------------------------------
    def cap_refused(self, number, cap, cfg):
        """Issue ``number`` refused because the authorizations of the supervisor of the UTC day
        reached ``cap``: the activation of the condition, or its reopening, within
        ``authorization_cap_notices_per_day``; while it lasts, only the issue added to it."""
        now = self.clock()
        day = day_of(now)
        t = TEXTS.texts(cfg.language)
        out = []
        with self._lock:
            st = self._load()[AUTHORIZATION_CAP]
            if st.get('open') and st.get('day') == day:
                refused = [n for n in st.get('refused') or () if isinstance(n, int)]
                if number not in refused:
                    st['refused'] = refused + [number]
                    self._save()
                self.log(f'queue notices: {AUTHORIZATION_CAP}: issue #{number} refused too, '
                         'in the episode already open: no notice again')
                return
            if st.get('open'):  # an episode of an earlier day: resolved first
                out.append(self._cap_resolution(st, t, 'why_day'))
            episode = str(int(now))
            event = REOPENING if st.get('day') == day else ACTIVATION
            notices = st.get('notices') if isinstance(st.get('notices'), dict) else {}
            sent = notices.get(day) if isinstance(notices.get(day), int) else 0
            limit = cfg.notify.authorization_cap_notices_per_day
            told = sent < limit
            # A reopening is a new episode also when the limit suppresses its notice.
            st.update(open=episode, open_since=now, day=day, refused=[number],
                      notices={day: sent + 1 if told else sent})
            self._save()
        if told:
            issues = listed([number])
            label = cfg.labels.ready
            out.append((Notice(condition=AUTHORIZATION_CAP, episode=episode, event=event,
                               urgent=False, stopped=t('cap_what', issues=issues), since=now,
                               action=t('cap_action', label=label, issues=issues),
                               actor=t('cap_actor'), unblocks_itself=True,
                               unblocks_at=t('cap_at', at=midnight_after(now))),
                        t('cap_text', day=day, cap=cap, issues=issues, label=label,
                          limit=limit)))
        else:
            self.log(f'queue notices: {AUTHORIZATION_CAP}:{episode} ({event}): not sent, '
                     f'{sent} notices of the cap today already '
                     f'([notify] authorization_cap_notices_per_day = {limit})')
        for notice, text in out:
            self._send(notice, text)

    def cap_check(self, count, cap, cfg):
        """At each tick: the resolution of the open episode of the cap once the UTC day of its
        refusals is over or ``count``, the authorizations of the supervisor of today (None: not
        known), is below the ``cap`` in force. Always sent, outside the daily limit."""
        now = self.clock()
        t = TEXTS.texts(cfg.language)
        with self._lock:
            st = self._load()[AUTHORIZATION_CAP]
            if not st.get('open'):
                return
            if st.get('day') != day_of(now):
                why = 'why_day'
            elif isinstance(count, int) and count < cap:
                why = 'why_raised'
            else:
                return
            notice, text = self._cap_resolution(st, t, why)
            self._save()
        self._send(notice, text)

    @staticmethod
    def _cap_resolution(st, t, why):
        """The resolution of the open episode of the cap of ``st``, closed (under the lock)."""
        since, episode = st.get('open_since') or 0, st['open']
        st['open'], st['refused'] = '', []
        return (Notice(condition=AUTHORIZATION_CAP, episode=episode, event=RESOLUTION,
                       urgent=False, since=since, unblocks_itself=True),
                t('cap_resolved', why=t(why)))

    # The state and the notices ---------------------------------------------------------------
    def _send(self, notice, text):
        self.log(f'queue notices: {notice.condition}:{notice.episode} ({notice.event})')
        if self.notifier is None:
            return
        policy = getattr(self.notifier, 'policy', None)
        if policy is not None and policy.enabled() and policy.backend != CHANNEL:
            # No external channel (#1051): the event is delivered as this line alone.
            self.log(f'queue notices: {notice.condition}:{notice.episode} ({notice.event}): '
                     f'only in the log, the backend {policy.backend} of [notify] is not the '
                     f'{CHANNEL}')
            return
        self.notifier.notify(text, notice=notice)

    def _load(self):
        """The state, read once (under the lock)."""
        if self._state is not None:
            return self._state
        state = {}
        if self.path is not None:
            try:
                state = json.loads(self.path.read_text(encoding='utf-8'))
                if not isinstance(state, dict):
                    raise ValueError('not an object')
            except FileNotFoundError:
                state = {}
            except (OSError, ValueError) as exc:
                self.log(f'queue notices: {STATE_FILE} is not readable '
                         f'({type(exc).__name__}): started again')
                state = {}
        for condition in (QUEUE_STOPPED, AUTHORIZATION_CAP):
            if not isinstance(state.get(condition), dict):
                state[condition] = {}
        self._state = state
        return state

    def _save(self):
        """The state written whole (under the lock); a failure is a line in the log."""
        if self.path is None:
            return
        tmp = self.path.with_name(f'.{STATE_FILE}-{os.getpid()}')
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                json.dump(self._state, fh, sort_keys=True)
                fh.write('\n')
            os.replace(tmp, self.path)
        except OSError as exc:
            self.log(f'queue notices: {STATE_FILE} not written '
                     f'({exc.strerror or type(exc).__name__})')
