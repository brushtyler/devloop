"""The notices of the supervisor under the identity of the dispatcher's (#1120): ``devloop notify
--condition``.

The control plane groups the envelopes of the mailbox (``notify.envelope``) by host, project and
key: a free message of the supervisor about a block and the structured notice of the dispatcher
about the same block would stay two items. For the conditions whose episodes devloop keeps
(``CONDITIONS``), the supervisor sends its message with ``devloop notify --condition CONDITION
[--issue N | --pr N] "<message>"``: devloop reads the open episode from its own state, the
authoritative source, and sends the message with the ``Notice`` of that episode, so with the key
the dispatcher uses for it:

- ``operator-escalation`` and ``host-step-pending`` (``waits``, #1052): the open episode of the
  issue or the PR in ``operator-waits.json``, which the dispatcher records at the first tick
  that sees the condition, its episode being the latest ``labeled`` event of the label or the
  ``at`` of the hold; a reopening when the dispatcher marked it so. The message may go before
  the threshold of the reminder: once sent it is recorded in ``waits.TOLD_FILE``
  (``waits.record_told``), so that the dispatcher sends the resolution of that episode and takes
  the next one on the same issue or PR for a reopening, its reminder keeping its threshold. The
  read of the episode, the send and the record go under ``waits.told_lock``, which the step of
  the dispatcher holds too: the end of the block, seen in between, waits for the record;
- ``queue-stopped``, ``authorization-cap`` and ``queue-blocked`` (``queuenotice``, #1051, #1127):
  the open episode in ``queue-notices.json``, with its event, which the dispatcher opens when it
  tells it. An episode whose notice a daily limit suppressed (the cap, or the same block told
  the same UTC day) sends nothing: no notice beyond the cadences already approved; nor does an
  episode of the cap or of the blocked backlog written before #1120, which does not say whether
  its notice went;
- ``queue-saturated`` (``queuenotice``, #1156): the same, of the class urgent as the
  dispatcher's; with more causes saturating the queue at once, the episode that began first.

The time of the send is never the episode. Without an open episode, a state that cannot be read
or a backend other than the mailbox (the dispatcher's notices of these conditions go there
alone) nothing is sent and the exit code is ``NOT_SHARED``: the supervisor uses its free path
(``mailbox.sh send --to operator``), as before. The send is that of ``notify.Notifier``, with its
deduplication of the key and of the event within the interval. Nothing here writes the state of
the dispatcher: the record of the waits told is a file of its own, which the dispatcher reads.
"""

from pathlib import Path

from . import notify
from .i18n import ENGLISH
from .notify import ACTIVATION, REOPENING, Notice
from .queuenotice import (AUTHORIZATION_CAP, QUEUE_BLOCKED, QUEUE_SATURATED, QUEUE_STOPPED,
                          URGENT, QueueNotices)
from .waits import (CHANNEL, ESCALATION, HOST_STEP, TEXTS, TOLD_LOCK, Episodes, record_told,
                    subject_key, told_lock, wait_notice)

# The conditions with a key shared with the dispatcher, and the subjects each takes.
CONDITIONS = {ESCALATION: ('issue', 'pr'), HOST_STEP: ('pr',), QUEUE_STOPPED: (),
              AUTHORIZATION_CAP: (), QUEUE_BLOCKED: (), QUEUE_SATURATED: ()}
# The exit code of ``devloop notify --condition`` when no key is shared: nothing was sent.
NOT_SHARED = 3


def notice_of(state_dir, condition, issue=0, pull=0, language=ENGLISH, log=print):
    """``(notice, told)`` of the open episode of ``condition`` (on ``issue`` or ``pull``) in the
    state of ``state_dir``: the ``Notice`` of the dispatcher for it and whether a notice of that
    episode is admitted (False when a daily limit of the dispatcher suppressed its own); None
    without an open episode."""
    if condition in (ESCALATION, HOST_STEP):
        subject = subject_key('pr', pull) if pull else subject_key('issue', issue)
        episode = Episodes(state_dir, log=log).opened(condition, subject)
        if episode is None:
            return None
        event = REOPENING if episode.get('reopening') else ACTIVATION
        notice, _ = wait_notice(condition, subject, episode['since'], event,
                                TEXTS.texts(language))
        return notice, True
    opened = QueueNotices(state_dir, log=log).opened(condition)
    if opened is None:
        return None
    episode, since, event, told = opened
    return Notice(condition=condition, episode=episode, event=event,
                  urgent=condition in URGENT, since=since), told


def send(notifier, message, condition, issue=0, pull=0, language=ENGLISH, log=print):
    """Send ``message`` of the supervisor under the key of the open episode of ``condition``:
    0 when sent, or not sent because the same key and event were attempted within the interval
    or the episode was not told; 1 when the send failed; ``NOT_SHARED`` when there is no key to
    share, nothing sent. A wait of the operator sent, or attempted within the interval, is
    recorded for the dispatcher (``waits.record_told``)."""
    name = condition + (f' on PR #{pull}' if pull else f' on issue #{issue}' if issue else '')
    policy = notifier.policy
    if not policy.enabled() or policy.backend != CHANNEL or notifier.state_dir is None:
        log(f'notify: {name}: no shared key, [notify] has no {CHANNEL} with a state_dir: '
            'nothing sent, use the free path')
        return NOT_SHARED
    if condition not in (ESCALATION, HOST_STEP):
        return _send(notifier, message, condition, issue, pull, language, log, name)
    # From the read of the open episode to the record of the notice, under the lock that
    # ``Episodes.step`` of the dispatcher holds from the read of the record to its save: the
    # episode does not end and go, as untold, in between.
    try:
        lock = told_lock(notifier.state_dir)
        lock.__enter__()
    except OSError as exc:
        log(f'notify: {name}: {TOLD_LOCK} not taken ({exc.strerror or type(exc).__name__}): '
            'nothing sent, use the free path')
        return NOT_SHARED
    try:
        return _send(notifier, message, condition, issue, pull, language, log, name)
    finally:
        lock.__exit__(None, None, None)


def _send(notifier, message, condition, issue, pull, language, log, name):
    found = notice_of(Path(notifier.state_dir), condition, issue, pull, language, log)
    if found is None:
        log(f'notify: {name}: no open episode in the state of devloop: nothing sent, use the '
            'free path')
        return NOT_SHARED
    notice, told = found
    if not told:
        log(f'notify: {notice.key()} ({notice.event}): not sent, a daily limit of the '
            'dispatcher suppressed the notice of this episode')
        return 0
    outcome = notifier.notify(message, notice=notice)
    if outcome in (notify.FAILED, notify.OFF):
        return 1
    if condition in (ESCALATION, HOST_STEP):
        subject = (subject_key('pr', notice.pull) if notice.pull
                   else subject_key('issue', notice.issue))
        record_told(notifier.state_dir, condition, subject, int(notice.since), notifier.clock(),
                    log)
    return 0
