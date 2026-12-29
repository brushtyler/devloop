"""devloop: the notices of a stop of ``devloop run`` under the identity of its episode (#1175).

A loop stopped after three failed ticks told it under ``run-stopped``, and the unit of
``OnFailure=`` the failed state of the same service under ``service-failed:<project>``: keys
without the form of the identity of a notice (``<condition>:<subject|->:<episode|->``), so the
reader of the mailbox of Devloop Control kept neither envelope, nor its class urgent, and made two
ordinary items of one stop.

The verdicts of the real reader are recorded in ``fixtures/arresti-import-control.json`` (its
revision is in the file): ``ControlReader`` is the contract they show, checked against every
scenario of the file first, then given the envelopes that devloop writes now: the two sources of
one stop, the failed state alone, a new stop after a restart, the class urgent. The loop, the
clock and the mailbox are simulated, offline."""

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import devloop.__main__ as cli
from devloop import notify, runloop, stopnotice
from devloop.config import ConfigError
from test_devloop_notify import Clock, FakeChannel, FakeMailbox, envelope_lines, fresh_channel

FIXTURE = json.loads((Path(__file__).parent / 'fixtures' / 'arresti-import-control.json')
                     .read_text(encoding='utf-8'))
# The overlay of the project of the fixture, with the mailbox.
OVERLAY = ('repo = "o/progetto"\nlanguage = "Italian"\n[notify]\nbackend = "mailbox"\n'
           'mailbox = "/x/host/mailbox.sh"\ninterval = 900\n')
# The first paragraph of a message of to-operator/, as the fixture has it: the sender.
SENDER = FIXTURE['scenarios'][0]['messages'][0].split('\n\n', 1)[0]
START = 1_800_000_000.0


class ControlReader:
    """The import of the messages of to-operator/ as the verdicts of the fixture show it: an
    envelope is structured, with its class, only when ``notice`` is an identity; the structured
    ones with the same ``notice`` are one item, a comment each after the first, and the same
    ``delivery`` of a notice is published once; a free message is an item of its own, without a
    class."""

    IDENTITY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_./-]*:(issue-[0-9]+|pr-[0-9]+|-):'
                          r'([A-Za-z0-9][A-Za-z0-9_./-]*|-)')

    def __init__(self):
        self.items = {}
        self.verdict = {'parsed_classes': [], 'created_issues': 0, 'created_comments': 0,
                        'already_published': 0, 'urgent_issues': 0, 'confirmed': 0}
        self.deliveries = set()

    def read(self, message):
        meta, _ = envelope_lines(message.split('\n\n', 1)[1])
        structured = (meta.get('devloop-notice') == '1'
                      and self.IDENTITY.fullmatch(meta.get('notice', '')) is not None)
        kind = meta.get('class') if structured else None
        self.verdict['parsed_classes'].append(kind)
        self.verdict['confirmed'] += 1
        if not structured:
            self.verdict['created_issues'] += 1
            return
        delivery = meta.get('delivery')
        if delivery is not None and (meta['notice'], delivery) in self.deliveries:
            self.verdict['already_published'] += 1
            return
        if delivery is not None:
            self.deliveries.add((meta['notice'], delivery))
        if meta['notice'] in self.items:
            self.verdict['created_comments'] += 1
            return
        self.items[meta['notice']] = kind
        self.verdict['created_issues'] += 1
        self.verdict['urgent_issues'] += kind == notify.URGENT

    @classmethod
    def of(cls, messages):
        reader = cls()
        for message in messages:
            reader.read(message)
        return reader.verdict


class FixtureTests(unittest.TestCase):
    def test_the_reader_gives_the_verdicts_of_the_consumer(self):
        self.assertEqual(FIXTURE['consumer'], 'brushtyler/devloop-control')
        for scenario in FIXTURE['scenarios']:
            with self.subTest(scenario=scenario['name']):
                self.assertEqual(ControlReader.of(scenario['messages']), scenario['expected'])


class StopNoticeTests(unittest.TestCase):
    """The loop and ``devloop notify --service-failed`` on the same state_dir, the overlay beside
    it, with the same clock and the same fake mailbox."""

    def setUp(self):
        fresh_channel()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name)
        self.overlay = self.state / 'config.local.toml'
        self.overlay.write_text(OVERLAY)
        self.lines = []
        self.clock = Clock(START)
        original = notify.from_overlay
        for patch in (mock.patch.dict(notify.CHANNELS, {'mailbox': FakeMailbox}),
                      mock.patch.object(cli, 'log', self.lines.append),
                      mock.patch.object(cli.notify, 'from_overlay', lambda path, log: original(
                          path, log=log, clock=self.clock))):
            patch.start()
            self.addCleanup(patch.stop)

    def stop(self):
        """A new execution of devloop run, stopped by three failed ticks: its episode."""
        notifier, _ = notify.from_overlay(self.overlay, log=self.lines.append)
        episode = stopnotice.begin(self.state, clock=self.clock, log=self.lines.append)
        monotonic = Clock(0.0)

        def sleep(seconds):
            monotonic.now += seconds

        def tick():
            raise RuntimeError('rate limit')
        loop = runloop.Loop(tick, lambda *a: 0, self.state / runloop.STOP_FILE,
                            log=self.lines.append, clock=monotonic, sleep=sleep,
                            language='Italian', notify=notifier, episode=episode)
        self.assertEqual(loop.run(), runloop.FAILED)
        return episode

    def failed(self):
        """The unit of OnFailure=: the exit code of devloop notify --service-failed."""
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            cli.main(['--local-config', str(self.overlay), 'notify', '--service-failed',
                      'progetto'])
        return caught.exception.code

    def read(self):
        """The verdict of the reader on the messages of to-operator/."""
        return ControlReader.of(f'{SENDER}\n\n{text}' for text in FakeMailbox.sent)

    def notices(self):
        return [(m['condition'], m['notice'], m['class'])
                for m, _ in map(envelope_lines, FakeMailbox.sent)]

    def test_the_two_sources_of_one_stop_are_one_urgent_notice(self):
        episode = self.stop()
        # The seconds of the start of the execution and its random token.
        self.assertRegex(episode, rf'\A{int(START)}-[0-9a-f]{{8}}\Z')
        self.assertTrue(notify.PART.fullmatch(episode))
        self.assertEqual(self.failed(), 0)
        key = f'run-stopped:-:{episode}'
        # The failed state attests the stop told: within the interval nothing more.
        self.assertEqual(self.notices(), [('run-stopped', key, 'urgent')])
        self.assertIn(f'notify: {key} already attempted', '\n'.join(self.lines))
        self.assertEqual(self.read()['urgent_issues'], 1)
        # After the interval the failed state goes under the same key: a comment of that item.
        self.clock.now += 901
        self.assertEqual(self.failed(), 0)
        self.assertEqual(self.notices(), [('run-stopped', key, 'urgent'),
                                          ('service-failed', key, 'urgent')])
        self.assertEqual(self.read(), {'parsed_classes': ['urgent', 'urgent'],
                                       'created_issues': 1, 'created_comments': 1,
                                       'already_published': 0, 'urgent_issues': 1,
                                       'confirmed': 2})
        meta, body = envelope_lines(FakeMailbox.sent[0])
        self.assertEqual(meta['episode'], episode)
        self.assertEqual(meta['self-unblock'], 'no')
        self.assertIn('3 tick di fila sono falliti', body)

    def test_the_failed_state_alone_is_an_urgent_notice(self):
        # No execution recorded (a copy of before #1175, a state_dir not written).
        self.assertEqual(self.failed(), 0)
        # An execution that did not stop so (a crash): its episode.
        episode = stopnotice.begin(self.state, clock=self.clock, log=self.lines.append)
        self.assertEqual(self.failed(), 0)
        self.assertEqual(self.notices(),
                         [('service-failed', 'service-failed:-:-', 'urgent'),
                          ('service-failed', f'service-failed:-:{episode}', 'urgent')])
        self.assertEqual(self.read()['urgent_issues'], 2)
        self.assertIn('progetto progetto', envelope_lines(FakeMailbox.sent[0])[1])

    def test_a_stop_not_told_keeps_the_notice_of_systemd(self):
        FakeChannel.fail = notify.NotifyError('mailbox.sh exited with 1')
        episode = self.stop()
        self.assertEqual(FakeMailbox.sent, [])
        FakeChannel.fail = None
        self.assertEqual(self.failed(), 0)
        # The only evidence of the stop: its own key, urgent.
        self.assertEqual(self.notices(),
                         [('service-failed', f'service-failed:-:{episode}', 'urgent')])
        self.assertEqual(self.read()['urgent_issues'], 1)

    def test_a_new_stop_after_the_restart_has_its_own_key(self):
        first = self.stop()
        self.assertEqual(self.failed(), 0)
        # The operator restarts the service: a new execution, within the interval.
        self.clock.now += 120
        second = self.stop()
        self.assertEqual(self.failed(), 0)
        self.assertNotEqual(first, second)
        self.assertEqual(self.notices(), [('run-stopped', f'run-stopped:-:{first}', 'urgent'),
                                          ('run-stopped', f'run-stopped:-:{second}', 'urgent')])
        self.assertEqual(self.read(), {'parsed_classes': ['urgent', 'urgent'],
                                       'created_issues': 2, 'created_comments': 0,
                                       'already_published': 0, 'urgent_issues': 2,
                                       'confirmed': 2})

    def test_a_refused_start_after_a_stop_is_a_distinct_incident(self):
        episode = self.stop()
        self.clock.now += 120
        with mock.patch.object(cli, 'build', side_effect=ConfigError('trusted_users')), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(['--local-config', str(self.overlay), 'run'])
        self.assertEqual(self.failed(), 0)
        refused = self.record()['episode']
        self.assertRegex(refused, rf'\A{int(self.clock.now)}-')
        self.assertNotEqual(refused, episode)
        self.assertEqual(self.notices()[-1],
                         ('service-failed', f'service-failed:-:{refused}', 'urgent'))

    def record(self):
        return json.loads((self.state / stopnotice.RUN_FILE).read_text(encoding='utf-8'))

    def test_two_executions_in_the_same_second_have_their_own_keys(self):
        # A crash, then a restart within the same second of the clock.
        self.clock.now = START + 0.1
        first = stopnotice.begin(self.state, clock=self.clock, log=self.lines.append)
        self.assertEqual(self.failed(), 0)
        self.clock.now = START + 0.9
        second = self.stop()
        self.assertEqual(self.failed(), 0)
        self.assertNotEqual(first, second)
        self.assertEqual(self.notices(),
                         [('service-failed', f'service-failed:-:{first}', 'urgent'),
                          ('run-stopped', f'run-stopped:-:{second}', 'urgent')])
        self.assertEqual(self.read()['urgent_issues'], 2)
        # Two stops of the same second, both told.
        self.assertNotEqual(self.stop(), second)
        self.assertEqual(self.read()['urgent_issues'], 3)

    def test_a_start_refused_by_the_lock_keeps_the_execution_that_holds_it(self):
        # The dispatcher has told its stop and still holds the lock (the producer closes): a
        # second devloop run is refused, then the unit of OnFailure= tells the failed state.
        episode = self.stop()
        record = self.record()
        lock = self.state / 'dispatcher.lock'
        with open(lock, 'w') as held:
            cli.fcntl.flock(held, cli.fcntl.LOCK_EX | cli.fcntl.LOCK_NB)
            with mock.patch.object(cli, 'build', return_value=(object(), self.state, object())), \
                    mock.patch.object(cli, 'check_git_version'), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(cli.LockHeld) as caught:
                cli.main(['--local-config', str(self.overlay), 'run'])
        self.assertIn('lock held', caught.exception.code)
        self.assertEqual(self.record(), record)
        self.clock.now += 901
        self.assertEqual(self.failed(), 0)
        key = f'run-stopped:-:{episode}'
        conditions = [(condition, notice) for condition, notice, _ in self.notices()]
        self.assertEqual([c for c in conditions if c[0] != 'run-refused'],
                         [('run-stopped', key), ('service-failed', key)])
        self.assertEqual(self.read()['urgent_issues'], 1)

    def test_the_envelope_has_the_lines_of_the_consumer(self):
        self.stop()
        fixture = FIXTURE['scenarios'][2]['messages'][0].split('\n\n', 1)[1]
        self.assertEqual(list(envelope_lines(FakeMailbox.sent[0])[0]),
                         list(envelope_lines(fixture)[0]))

    def test_a_record_not_valid_is_no_execution(self):
        for text in ('{', '[]', '{"episode": "a:b"}', '{"episode": 7}'):
            with self.subTest(text=text):
                (self.state / stopnotice.RUN_FILE).write_text(text)
                self.assertEqual(stopnotice.failed_notice(self.state)[0], 'service-failed:-:-')
        self.assertEqual(stopnotice.failed_notice(None)[0], 'service-failed:-:-')


if __name__ == '__main__':
    unittest.main()
