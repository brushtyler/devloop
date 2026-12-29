"""The episode of a stop of ``devloop run`` (#1175), shared by its two notices.

A loop that stops after ``runloop.MAX_FAILURES`` failed ticks tells it (``run-stopped``), and
exits with the code that leaves its service failed: the unit of ``OnFailure=``
(``ops/host/devloop-failed@.service``) then tells the failed state (``devloop notify
--service-failed``). Both are the same stop of the same execution, and both are urgent: their
keys follow the identity of ``notify.Notice`` (``<condition>:-:<episode>``), which the reader of
the mailbox needs to keep the class of an envelope.

The episode is the execution of ``devloop run``: ``begin`` records it in ``RUN_FILE`` of the
state_dir when the loop starts, or when a start is refused (not when it is refused because
another dispatcher holds the lock: the record stays that of its execution); never the time of a
send. Its value is ``<seconds>-<token>``: the seconds of the epoch of its start and a random
token, so that two executions that begin in the same second have distinct episodes. After a
restart of the operator the loop is a new execution, so a new stop has a new key. At the stop, ``tell_stopped`` sends the notice under
``run-stopped:-:<episode>`` and records the stop, and whether its notice went.

``failed_notice`` gives the notice of the failed state from that record:

- the stop of the loop, told: the key of the stop, ``run-stopped:-:<episode>``, with the
  condition ``service-failed``. Within the interval of ``[notify]`` the notifier does not send it
  again, so one notice only; after it the reader adds it to the same item;
- the stop of the loop, not told (its send failed, or the loop ended before it): its own key,
  ``service-failed:-:<episode>``, the only evidence of that stop;
- an execution that did not stop so (a crash, a refused start): ``service-failed:-:<episode>``,
  a distinct incident of that execution;
- no record that can be read: ``service-failed:-:-``, once per interval, as before.

A record that cannot be written is a line in the log: the notices go all the same.
"""

import json
import secrets
import time
from pathlib import Path

from .notify import PART, SENT, Notice
from .watch import save_state

RUN_FILE = 'run-episode.json'
RUN_STOPPED = 'run-stopped'
SERVICE_FAILED = 'service-failed'


def _save(state_dir, record, log):
    if state_dir is None:
        return
    try:
        save_state(Path(state_dir) / RUN_FILE, record)
    except OSError as exc:
        log(f'notify: {RUN_FILE} not written ({exc.strerror or type(exc).__name__}): the notice '
            'of the failed state does not know this execution of devloop run')


def _read(state_dir):
    """The record of ``RUN_FILE``, or None when missing or not valid."""
    if state_dir is None:
        return None
    try:
        record = json.loads((Path(state_dir) / RUN_FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if (not isinstance(record, dict) or not isinstance(record.get('episode'), str)
            or not PART.fullmatch(record['episode'])):
        return None
    return record


def new_episode(now):
    """The episode of an execution that begins at ``now`` (seconds of the epoch): its seconds
    and a random token, distinct for two executions of the same second (#1175)."""
    return f'{int(now)}-{secrets.token_hex(4)}'


def begin(state_dir, clock=time.time, log=print):
    """Record a new execution of ``devloop run`` in ``state_dir`` (None: nothing recorded) and
    return its episode."""
    episode = new_episode(clock())
    _save(state_dir, {'episode': episode, 'stopped': False, 'told': False}, log)
    return episode


def tell_stopped(notifier, message, episode=None, clock=time.time, log=print):
    """Send ``message``, the notice of the loop stopped, under ``run-stopped:-:<episode>``
    (``episode`` None: a new one from now), then record the stop and whether its notice went. Returns
    the outcome of the notifier."""
    now = clock()
    episode = episode or new_episode(now)
    notice = Notice(condition=RUN_STOPPED, episode=episode, since=now, unblocks_itself=False)
    outcome = notifier.notify(message, notice=notice)
    _save(getattr(notifier, 'state_dir', None),
          {'episode': episode, 'stopped': True, 'told': outcome == SENT, 'at': now}, log)
    return outcome


def failed_notice(state_dir):
    """``(key, notice)`` of the notice of the failed state of the service, from the record of
    ``state_dir`` (see the module)."""
    record = _read(state_dir)
    if record is None:
        notice = Notice(condition=SERVICE_FAILED, unblocks_itself=False)
        return notice.key(), notice
    at = record.get('at')
    since = at if isinstance(at, (int, float)) and not isinstance(at, bool) and at > 0 else 0
    notice = Notice(condition=SERVICE_FAILED, episode=record['episode'], since=since,
                    unblocks_itself=False)
    if record.get('stopped') is True and record.get('told') is True:
        return Notice(condition=RUN_STOPPED, episode=record['episode']).key(), notice
    return notice.key(), notice
