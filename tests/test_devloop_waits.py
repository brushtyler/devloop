"""devloop: the reminders of the operator's waits (#1052). An escalation to the operator
(``agent:needs-operator``) beyond ``[notify] escalation_hours`` and a step on the host that holds
the auto-pin beyond ``[notify] host_step_hours``, on the channel of ``[notify]`` with the
envelope of the mailbox (#1050): below the threshold nothing, past it one activation, the same
state no repetition, the end one resolution, a new episode a reopening. The state of GitHub and
of the holds is simulated: a fake tracker, a fake pinner and a fake channel."""

import dataclasses
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from devloop import config, notify, pin, waits
from devloop.config import ConfigError, NotifyPolicy
from devloop.dispatcher import Dispatcher
from devloop.github import GitHubError

from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from test_devloop import CFG, FakeRunner, FakeWS, implemented

HOUR = 3600
START = 1_800_000_000
MAILBOX = NotifyPolicy(backend='mailbox', mailbox='/x/host/mailbox.sh', interval=900)
NEEDS = CFG.labels.needs_operator
AUTO = dataclasses.replace(CFG, pin=dataclasses.replace(CFG.pin, auto=True))


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class Clock:
    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now


class Box:
    """A channel with the envelope of the mailbox, which records what it would send, or fails
    while ``fail`` is set."""

    ENVELOPE = True
    sent = []
    fail = False

    def __init__(self, policy):
        self.policy = policy

    def send(self, text):
        if Box.fail:
            raise notify.NotifyError('down')
        Box.sent.append(text)


def fields(text):
    """The metadata of an envelope, by name."""
    head = text.split('\n\n', 1)[0]
    return dict(line.split(': ', 1) for line in head.splitlines())


class WaitGH(FakeGH):
    """The issues in ``agent:needs-operator`` (``escalated``: number -> time of the label), the
    time each issue or PR was last updated (``updated``; a PR from 40 on), and the reads of
    their label events."""

    def __init__(self):
        super().__init__()
        self.escalated = {}
        self.updated = {}
        self.event_reads = 0
        self.down = False
        self.updates_down = False

    def _updated_since(self, since):
        if self.updates_down:
            raise GitHubError('HTTP 502')
        return [n for n, at in self.updated.items() if at >= waits.epoch(since)]

    def issues_updated_since(self, since):
        return [n for n in self._updated_since(since) if n < 40]

    def prs_updated_since(self, since):
        return [n for n in self._updated_since(since) if n >= 40]

    def issues_with_label(self, label):
        if self.down:
            raise GitHubError('HTTP 502')
        if label != NEEDS:
            return []
        return [{'number': n, 'title': f'Issue {n}', 'labels': [{'name': NEEDS}]}
                for n in self.escalated if n < 40]

    def label_events(self, number, label):
        self.event_reads += 1
        at = self.escalated.get(number)
        if label != NEEDS or at is None:
            return []
        return [{'event': 'labeled', 'by': 'devloop', 'at': iso(at - 5 * HOUR)},
                {'event': 'unlabeled', 'by': 'brushtyler', 'at': iso(at - 4 * HOUR)},
                {'event': 'labeled', 'by': 'devloop', 'at': iso(at)}]


class FakePinner:
    def __init__(self):
        self.steps = None

    def held(self):
        return self.steps


class Base(unittest.TestCase):
    cfg = AUTO

    def setUp(self):
        Box.sent, Box.fail = [], False
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name)
        self.clock = Clock()
        self.lines = []
        self.gh = WaitGH()
        self.pinner = FakePinner()
        self.prs = []
        self.d = self.dispatcher()

    def dispatcher(self, cfg=None, notifier=True):
        n = (notify.Notifier(MAILBOX, self.state, repo='o/r', log=self.lines.append,
                             clock=self.clock, channels={'mailbox': Box})
             if notifier else None)
        return Dispatcher(cfg or self.cfg, self.gh, FakeWS(), FakeRunner(implemented()),
                          log=self.lines.append, clock=self.clock, pinner=self.pinner,
                          notifier=n, operator_waits=waits.Episodes(self.state,
                                                                    log=self.lines.append))

    def tick(self, hours=0):
        self.clock.now += hours * HOUR
        self.d._remind_operator(SimpleNamespace(prs=self.prs))

    def events(self):
        return [(f['event'], f['condition'], f['subject'], f['episode']) for f in
                map(fields, Box.sent)]


class EscalationTests(Base):
    def relabel(self, number, at):
        """The label of ``number`` removed and added again at ``at``, between two ticks: no tick
        sees it removed, GitHub sees the issue or the PR updated."""
        self.gh.escalated[number] = at
        self.gh.updated[number] = at

    def test_a_label_added_again_between_two_ticks_is_a_new_episode(self):
        self.gh.escalated[7] = START
        self.tick()
        again = START + 11 * HOUR
        self.relabel(7, again)
        self.tick(12)
        self.assertEqual(Box.sent, [])
        self.tick(10)
        self.assertEqual(Box.sent, [])
        self.tick(1)
        self.assertEqual(self.events(), [('activation', 'operator-escalation', 'issue #7',
                                          str(again))])

    def test_a_label_added_again_after_the_activation(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(13)
        again = START + 14 * HOUR
        self.relabel(7, again)
        self.tick(2)
        self.assertEqual(self.events()[1:], [('resolution', 'operator-escalation', 'issue #7',
                                              str(START))])
        self.tick(10)
        self.assertEqual(len(Box.sent), 2)
        self.tick(1)
        self.assertEqual(self.events()[2:], [('reopening', 'operator-escalation', 'issue #7',
                                              str(again))])

    def test_a_label_added_again_while_devloop_is_stopped(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(13)
        again = START + 14 * HOUR
        self.relabel(7, again)
        self.clock.now += 2 * HOUR
        self.d = self.dispatcher()
        self.tick()
        self.tick(11)
        self.assertEqual([e[0] for e in self.events()],
                         ['activation', 'resolution', 'reopening'])
        self.assertEqual(self.events()[2][3], str(again))

    def test_a_pull_request_labeled_again(self):
        self.prs = [SimpleNamespace(number=40, labels={NEEDS})]
        self.gh.escalated[40] = START
        self.tick()
        self.tick(13)
        self.relabel(40, START + 14 * HOUR)
        self.tick(2)
        self.assertEqual([e[:3] for e in self.events()],
                         [('activation', 'operator-escalation', 'PR #40'),
                          ('resolution', 'operator-escalation', 'PR #40')])

    def test_only_the_updated_are_read_again(self):
        self.gh.escalated.update({7: START, 8: START})
        self.tick()
        self.assertEqual(self.gh.event_reads, 2)
        self.gh.updated[8] = START + HOUR  # a comment: its label is as it was
        self.tick(2)
        self.assertEqual(self.gh.event_reads, 3)
        self.tick(2)
        self.assertEqual(self.gh.event_reads, 3)
        self.tick(9)
        self.assertEqual([e[:3] for e in self.events()],
                         [('activation', 'operator-escalation', 'issue #7'),
                          ('activation', 'operator-escalation', 'issue #8')])

    def test_the_updates_not_read_are_read_again(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(13)
        self.gh.updates_down = True
        self.relabel(7, START + 14 * HOUR)
        self.tick(2)
        self.tick(1)
        self.assertEqual([e[0] for e in self.events()], ['activation'])
        self.gh.updates_down = False
        self.tick(1)
        self.assertEqual([e[0] for e in self.events()], ['activation', 'resolution'])

    def test_below_the_threshold_no_notice(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(11)
        self.assertEqual(Box.sent, [])

    def test_beyond_the_threshold_one_activation_with_the_contract(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(12)
        self.assertEqual(self.events(), [('activation', 'operator-escalation', 'issue #7',
                                          str(START))])
        f = fields(Box.sent[0])
        self.assertEqual(f['class'], 'ordinary')
        self.assertEqual(f['since'], iso(START))
        self.assertEqual(f['self-unblock'], 'no')
        self.assertIn('agent:needs-operator', f['unblock-action'])
        self.assertNotEqual(f['unblock-by'], notify.NOT_AVAILABLE)
        self.assertIn('issue #7', f['stopped'])
        self.assertNotIn('@', Box.sent[0])
        self.assertIn('12', Box.sent[0].split('\n\n', 1)[1])

    def test_the_wait_runs_from_the_latest_labeled_event(self):
        # Opened 13 hours ago: at the first reading it is already beyond the threshold.
        self.gh.escalated[7] = START - 13 * HOUR
        self.tick()
        self.assertEqual(self.events(), [('activation', 'operator-escalation', 'issue #7',
                                          str(START - 13 * HOUR))])

    def test_the_same_state_is_never_repeated(self):
        self.gh.escalated[7] = START
        self.tick()
        for _ in range(10):
            self.tick(6)
        self.assertEqual(len(Box.sent), 1)
        # The beginning of the episode is read once.
        self.assertEqual(self.gh.event_reads, 1)

    def test_the_label_removed_is_a_distinct_resolution(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(13)
        del self.gh.escalated[7]
        self.tick(1)
        self.tick(1)
        self.assertEqual([e[0] for e in self.events()], ['activation', 'resolution'])
        self.assertEqual(self.events()[1][3], str(START))

    def test_a_wait_that_ends_below_the_threshold_sends_nothing(self):
        self.gh.escalated[7] = START
        self.tick()
        del self.gh.escalated[7]
        self.tick(2)
        self.tick(20)
        self.assertEqual(Box.sent, [])

    def test_a_reopening_is_a_new_episode(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(13)
        del self.gh.escalated[7]
        self.tick(1)
        again = START + 20 * HOUR
        self.clock.now = again
        self.gh.escalated[7] = again
        self.tick()
        self.tick(11)
        self.assertEqual(len(Box.sent), 2)
        self.tick(1)
        self.assertEqual(self.events()[2], ('reopening', 'operator-escalation', 'issue #7',
                                            str(again)))
        self.tick(5)
        self.assertEqual(len(Box.sent), 3)

    def test_a_pull_request_in_the_label(self):
        self.prs = [SimpleNamespace(number=40, labels={NEEDS, CFG.labels.review})]
        self.gh.label_events = lambda number, label: (
            [{'event': 'labeled', 'by': 'devloop', 'at': iso(START)}] if number == 40 else [])
        self.tick()
        self.tick(12)
        self.assertEqual(self.events(), [('activation', 'operator-escalation', 'PR #40',
                                          str(START))])
        self.prs = [SimpleNamespace(number=40, labels={CFG.labels.review})]
        self.tick(1)
        self.assertEqual(self.events()[1][:3], ('resolution', 'operator-escalation', 'PR #40'))

    def test_a_list_not_read_is_not_the_end_of_the_wait(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(13)
        self.gh.down = True
        self.tick(1)
        self.gh.down = False
        self.tick(1)
        self.assertEqual([e[0] for e in self.events()], ['activation'])

    def test_a_failed_send_is_tried_again(self):
        self.gh.escalated[7] = START
        self.tick()
        Box.fail = True
        self.tick(13)
        Box.fail = False
        self.tick()  # within the interval of [notify]: not attempted again
        self.assertEqual(Box.sent, [])
        self.clock.now += MAILBOX.interval
        self.tick()
        self.assertEqual([e[0] for e in self.events()], ['activation'])

    def test_a_restart_does_not_send_it_again(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(13)
        self.d = self.dispatcher()
        self.tick(MAILBOX.interval / HOUR + 1)
        self.assertEqual(len(Box.sent), 1)

    def test_without_a_notifier_nothing_is_read(self):
        self.d = self.dispatcher(notifier=False)
        self.gh.escalated[7] = START - 20 * HOUR
        self.tick()
        self.assertEqual(self.gh.event_reads, 0)

    def test_the_threshold_of_the_overlay(self):
        cfg = dataclasses.replace(AUTO, notify=dataclasses.replace(AUTO.notify,
                                                                   escalation_hours=2))
        self.d = self.dispatcher(cfg)
        self.gh.escalated[7] = START
        self.tick()
        self.tick(1)
        self.assertEqual(Box.sent, [])
        self.tick(1)
        self.assertEqual([e[0] for e in self.events()], ['activation'])


def confirmed_hold(pr=12, at=START, **extra):
    """A hold whose merge is confirmed: its merge commit, read on GitHub, is recorded."""
    return {'pr': pr, 'head': 'a' * 40, 'step': 'run the migration', 'at': at,
            'attempt': 'abc', 'alerted': True, 'merge': 'b' * 40, **extra}


class HostStepTests(Base):
    def hold(self, pr=12, at=START, **extra):
        return confirmed_hold(pr, at, **extra)

    def test_a_hold_written_before_the_merge_waits_for_it(self):
        # ``pin.hold`` writes the hold before the merge: a stop before it leaves the PR open.
        holds = self.state / 'holds'
        pin.hold(holds, 12, 'a' * 40, 'run the migration')
        self.pinner.steps = pin.held(holds)
        at = self.pinner.steps[0]['at']
        self.clock.now = at
        self.tick(30)
        self.assertEqual(Box.sent, [])
        # The PR read merged (``_alert_held_steps``): its merge commit is recorded.
        pin.mark(holds, 12, self.pinner.steps[0]['attempt'], merge='b' * 40)
        self.pinner.steps = pin.held(holds)
        self.tick()
        self.assertEqual(self.events(), [('activation', 'host-step-pending', 'PR #12',
                                          str(at))])

    def test_a_merge_outside_devloop_is_confirmed(self):
        # ``pin.hold_merged``: a PR found merged on the base branch, its commit not known yet.
        self.pinner.steps = [self.hold(merge=None, outside=True)]
        self.tick(25)
        self.assertEqual([e[0] for e in self.events()], ['activation'])

    def test_below_the_threshold_no_notice(self):
        self.pinner.steps = [self.hold()]
        self.tick()
        self.tick(23)
        self.assertEqual(Box.sent, [])

    def test_beyond_the_threshold_one_activation_with_the_contract(self):
        self.pinner.steps = [self.hold()]
        self.tick(24)
        self.assertEqual(self.events(), [('activation', 'host-step-pending', 'PR #12',
                                          str(START))])
        f = fields(Box.sent[0])
        self.assertEqual((f['class'], f['since'], f['self-unblock']),
                         ('ordinary', iso(START), 'no'))
        self.assertIn('devloop pin', f['unblock-action'])
        self.assertIn('PR #12', f['stopped'])

    def test_the_same_state_is_never_repeated(self):
        self.pinner.steps = [self.hold()]
        for _ in range(10):
            self.tick(12)
        self.assertEqual(len(Box.sent), 1)

    def test_the_hold_released_is_a_distinct_resolution(self):
        self.pinner.steps = [self.hold()]
        self.tick(25)
        self.pinner.steps = None
        self.tick(1)
        self.tick(1)
        self.assertEqual([e[0] for e in self.events()], ['activation', 'resolution'])

    def test_a_new_hold_of_the_same_pr_is_a_reopening(self):
        self.pinner.steps = [self.hold()]
        self.tick(25)
        self.pinner.steps = None
        self.tick(1)
        again = self.clock.now + HOUR
        self.pinner.steps = [self.hold(at=again)]
        self.tick(1)
        self.tick(23)
        self.assertEqual(len(Box.sent), 2)
        self.tick(1)
        self.assertEqual(self.events()[2], ('reopening', 'host-step-pending', 'PR #12',
                                            str(again)))

    def test_only_the_holds_with_a_confirmed_merge(self):
        self.pinner.steps = [self.hold(uncertain=True), self.hold(pr=13, merge=None),
                             self.hold(pr=14, merge='not a commit')]
        self.tick(30)
        self.assertEqual(Box.sent, [])

    def test_nothing_with_the_auto_pin_off(self):
        self.d = self.dispatcher(CFG)
        self.pinner.steps = [self.hold()]
        self.tick(30)
        self.assertEqual(Box.sent, [])

    def test_holds_not_readable_are_not_the_end_of_the_wait(self):
        self.pinner.steps = [self.hold()]
        self.tick(25)
        self.pinner.steps = [{'pr': None, 'head': None, 'step': None}]
        self.tick(1)
        self.assertEqual([e[0] for e in self.events()], ['activation'])

    def test_the_threshold_of_the_overlay(self):
        cfg = dataclasses.replace(AUTO, notify=dataclasses.replace(AUTO.notify,
                                                                   host_step_hours=3))
        self.d = self.dispatcher(cfg)
        self.pinner.steps = [self.hold()]
        self.tick(2)
        self.assertEqual(Box.sent, [])
        self.tick(1)
        self.assertEqual([e[0] for e in self.events()], ['activation'])


class ChannelTests(Base):
    """Only the mailbox (#1052, no external channel): with another backend the reminders are
    lines of the log."""

    def dispatcher(self, cfg=None, notifier=True):
        d = super().dispatcher(cfg, notifier=False)
        policy = NotifyPolicy(backend='telegram', chat_id='42', token_file='/k', interval=900)
        d.notifier = notify.Notifier(policy, self.state, repo='o/r', log=self.lines.append,
                                     clock=self.clock, channels={'telegram': Box})
        return d

    def test_telegram_is_not_a_channel_of_the_reminders(self):
        self.gh.escalated[7] = START
        self.pinner.steps = [confirmed_hold()]
        self.tick()
        self.tick(25)
        self.assertEqual(Box.sent, [])
        logged = [line for line in self.lines if 'reminder to the operator' in line]
        self.assertTrue(any('operator-escalation issue-7: activation' in line
                            for line in logged), logged)
        self.assertTrue(any('host-step-pending pr-12: activation' in line for line in logged),
                        logged)
        del self.gh.escalated[7]
        self.tick(1)
        self.assertEqual(Box.sent, [])
        self.assertTrue(any('operator-escalation issue-7: resolution' in line
                            for line in self.lines))


class ConfigTests(unittest.TestCase):
    def test_the_defaults(self):
        self.assertEqual((CFG.notify.escalation_hours, CFG.notify.host_step_hours), (12, 24))
        self.assertEqual((config.ESCALATION_HOURS, config.HOST_STEP_HOURS), (12, 24))
        self.assertEqual(config.parse_notify({}), NotifyPolicy())

    def test_the_overlay_sets_them(self):
        data = config.apply_overlay(devloop_project.data(), {'notify': {
            'backend': 'mailbox', 'mailbox': '/x/host/mailbox.sh', 'escalation_hours': 6,
            'host_step_hours': 48}})
        cfg = config.parse_config(data)
        self.assertEqual((cfg.notify.backend, cfg.notify.escalation_hours,
                          cfg.notify.host_step_hours), ('mailbox', 6, 48))
        telegram = config.parse_notify({'backend': 'telegram', 'chat_id': 42,
                                        'token_file': '/k', 'host_step_hours': 36})
        self.assertEqual((telegram.escalation_hours, telegram.host_step_hours), (12, 36))

    def test_the_thresholds_alone_are_no_channel(self):
        policy = config.parse_notify({'escalation_hours': 3})
        self.assertFalse(policy.enabled())
        self.assertEqual((policy.escalation_hours, policy.host_step_hours), (3, 24))

    def test_values_not_valid(self):
        for key in ('escalation_hours', 'host_step_hours'):
            for value in (0, -1, True, 1.5, '12'):
                with self.subTest(key=key, value=value), self.assertRaises(ConfigError):
                    config.parse_notify({key: value})

    def test_an_unknown_key_is_refused(self):
        with self.assertRaises(ConfigError):
            config.apply_overlay(devloop_project.data(), {'notify': {'escalation_hour': 1}})


class DocsTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_the_guide_lists_the_conditions_and_their_thresholds(self):
        guide = (self.ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        section = guide.split('## Notices to the operator', 1)[1].split('\n## ', 1)[0]
        for text in ('escalation_hours', 'host_step_hours', '12 hours', '24 hours',
                     'agent:needs-operator', 'operator-escalation', 'host-step-pending',
                     '`[pin] auto`', 'backend = "mailbox"', 'no external channel'):
            self.assertIn(text, section)

    def test_the_reference_lists_the_keys(self):
        reference = (self.ROOT / 'docs/devloop/reference.md').read_text(encoding='utf-8')
        self.assertIn('`[notify] escalation_hours` | `12`', reference)
        self.assertIn('`[notify] host_step_hours` | `24`', reference)


if __name__ == '__main__':
    unittest.main()
