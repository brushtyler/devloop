"""devloop: the temporary measures of the operator (#838), with their why and their end, shown in
``devloop status`` and in the summary of ``[report] issue``, and a notice when their end date is
past."""

import calendar
import dataclasses
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as cli
from devloop import measures, notify, report, rest
from devloop.config import NotifyPolicy, ReportPolicy, RunPolicy
from devloop.dispatcher import Dispatcher
from devloop.measures import MeasureError, Registry

from helpers import devloop_project
from test_devloop import FakeGH, FakeRunner, FakeWS
from test_devloop_report import ISSUE, TRUST, Clock, ReportGH, simulated_day

CFG = devloop_project.load()


def epoch(stamp):
    return calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def notify(self, message, key=None, force=False):
        self.sent.append((key, message))
        return notify.SENT


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.state = self.tmp / 'state'
        self.state.mkdir()
        self.rest = self.tmp / 'rest'
        self.rest.mkdir()
        self.cfg = dataclasses.replace(CFG, run=RunPolicy(rest_dir=str(self.rest)))
        # The files of root in rest_dir are those of the user of the tests.
        patcher = mock.patch.object(rest, 'OPERATOR_UID', os.getuid())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = Clock('2026-12-03T10:00:00Z')
        self.registry = Registry(self.state, clock=self.clock)


class RegistryTest(Case):
    def test_a_measure_is_recorded_completed_and_closed(self):
        record, created = self.registry.add('pause', by='alice', reason='GHSA in corso',
                                            until='2026-12-10')
        self.assertTrue(created)
        self.assertEqual(record, {'since': epoch('2026-12-03T10:00:00Z'), 'by': 'alice',
                                  'reason': 'GHSA in corso', 'until': '2026-12-10',
                                  'until_at': epoch('2026-12-11T00:00:00Z')})
        # In the state_dir, never in the overlay.
        self.assertEqual(sorted(p.name for p in self.state.iterdir()),
                         sorted([measures.LOCK_FILE, measures.REGISTRY]))
        # Completed later: the fields given replace, the others and the start stay.
        self.clock.set('2026-12-04T09:00:00Z')
        record, created = self.registry.add('pause', by='bob', until='fino al merge di #813')
        self.assertFalse(created)
        self.assertEqual((record['since'], record['reason'], record['until'], record['until_at'],
                          record['by']),
                         (epoch('2026-12-03T10:00:00Z'), 'GHSA in corso', 'fino al merge di #813',
                          None, 'bob'))
        self.assertEqual(self.registry.close('pause')['reason'], 'GHSA in corso')
        self.assertEqual(self.registry.entries(), {})
        self.assertIsNone(self.registry.close('pause'))

    def test_the_end_is_a_date_an_instant_or_a_condition_in_words(self):
        self.assertEqual(measures.parse_until('2026-12-10'),
                         ('2026-12-10', epoch('2026-12-11T00:00:00Z')))
        self.assertEqual(measures.parse_until('2026-12-10T08:30Z'),
                         ('2026-12-10T08:30Z', epoch('2026-12-10T08:30:00Z')))
        self.assertEqual(measures.parse_until(' fino ai passi sull\'host di GHSA-x '),
                         ("fino ai passi sull'host di GHSA-x", None))
        for bad in ('2026-02-30', '', 'a\nb', 'x' * 301, 'tab\there'):
            with self.subTest(bad=bad), self.assertRaises(MeasureError):
                measures.parse_until(bad)

    def test_what_is_refused(self):
        cases = (
            (('Pause',), {}, 'key'),
            (('a:b:c',), {}, 'key'),
            (('pin-auto',), {'reason': 'x'}, 'say what it is with --what'),
            (('pause',), {'what': 'x'}, 'its what and how it is removed are known'),
            (('pause',), {'by': 'Al ice'}, 'by:'),
            (('pause',), {'reason': 'a\x1b[31m'}, 'reason:'),
        )
        for args, kw, why in cases:
            with self.subTest(args=args, kw=kw):
                with self.assertRaises(MeasureError) as raised:
                    self.registry.add(*args, **kw)
                self.assertIn(why, str(raised.exception))
        self.assertEqual(self.registry.entries(), {})

    def test_a_registry_that_is_not_one_is_not_overwritten(self):
        (self.state / measures.REGISTRY).write_text('[1, 2]\n')
        with self.assertRaises(MeasureError):
            self.registry.add('pause', reason='x')
        self.assertEqual((self.state / measures.REGISTRY).read_text(), '[1, 2]\n')


class ActiveTest(Case):
    def test_a_role_stop_and_a_pause_with_why_and_end_in_status(self):
        # Acceptance: a role stop and a pause with why and end show in devloop status.
        (self.rest / 'pause').write_text(f'{epoch("2026-12-03T10:00:00Z")} pausa\n')
        (self.rest / 'coordinator.stopped').write_text(
            f'{epoch("2026-11-29T08:00:00Z")} fermato alice\n')
        self.registry.add('pause', by='alice', reason='manutenzione lunga', until='2026-12-10')
        self.registry.add('role-stop:coordinator', by='alice',
                          reason='fino alla decisione di #813', until='fino al merge di #813')
        lines = cli.measure_lines(self.cfg, self.state, now=epoch('2026-12-04T00:00:00Z'))
        # The stop is recorded on 2026-12-03 but began on 2026-11-29: its start is that of its
        # state, not that of its record.
        self.assertEqual(lines, [
            'measure role-stop:coordinator: the coordinator stopped by the operator (role stop), '
            'since 2026-11-29T08:00Z by alice; why: fino alla decisione di #813; until: fino al '
            'merge di #813; removed with: devloop role start coordinator',
            'measure pause: the pause of the operator, since 2026-12-03T10:00Z by alice; why: '
            'manutenzione lunga; until: 2026-12-10; removed with: devloop resume'])

    def test_completing_the_record_keeps_the_start_of_the_measure(self):
        (self.rest / 'coordinator.stopped').write_text(
            f'{epoch("2026-11-29T08:00:00Z")} fermato alice\n')
        (before,) = measures.active(self.cfg, self.state)
        self.assertEqual(before.since, epoch('2026-11-29T08:00:00Z'))
        self.clock.set('2026-12-05T09:00:00Z')
        self.registry.add('role-stop:coordinator', reason='x', until='2026-12-02')
        (after,) = measures.active(self.cfg, self.state)
        self.assertEqual((after.since, after.registered), (epoch('2026-11-29T08:00:00Z'), True))
        notifier = FakeNotifier()
        measures.check([after], notifier, 'en', self.clock())
        self.assertIn('in force since 2026-11-29T08:00Z', notifier.sent[0][1])
        # A record devloop cannot verify keeps the start of its record.
        self.registry.add('pin-auto', what='[pin] auto = false')
        pin = [m for m in measures.active(self.cfg, self.state) if m.key == 'pin-auto'][0]
        self.assertEqual(pin.since, epoch('2026-12-05T09:00:00Z'))

    def test_a_measure_in_force_without_a_record_is_to_complete_never_invented(self):
        (self.rest / 'supervisor.stopped').write_text(
            f'{epoch("2026-11-29T08:00:00Z")} fermato alice\n')
        (found,) = measures.active(self.cfg, self.state)
        self.assertEqual((found.key, found.since, found.by, found.reason, found.until,
                          found.registered, found.in_force),
                         ('role-stop:supervisor', epoch('2026-11-29T08:00:00Z'), 'alice', None,
                          None, False, True))
        (line,) = measures.status_lines([found], self.clock())
        self.assertIn('why: to complete; until: to complete', line)
        self.assertIn('complete it with devloop measure add role-stop:supervisor --reason <why> '
                      '--until <date or condition>', line)

    def test_a_record_whose_measure_was_removed_is_no_longer_in_force(self):
        self.registry.add('pause', reason='x', until='2026-12-01')
        (found,) = measures.active(self.cfg, self.state)
        self.assertIs(found.in_force, False)
        (line,) = measures.status_lines([found], self.clock())
        self.assertIn('no longer in force: close the record with devloop measure close pause',
                      line)
        # Without rest_dir devloop does not read the pause: the record stays as it is.
        (found,) = measures.active(CFG, self.state)
        self.assertIsNone(found.in_force)
        # A file of a role in rest_dir is no pause (only root's counts).
        (self.rest / 'pause').write_text('1 pausa\n')
        with mock.patch.object(rest, 'OPERATOR_UID', 0):
            self.assertIs(measures.active(self.cfg, self.state)[0].in_force, False)

    def test_the_coordinator_turned_off_by_role_disable(self):
        cfg = dataclasses.replace(self.cfg, coordinator=None)
        self.assertEqual(measures.active(cfg, self.state), [])
        base = 'config.local.toml.role-'
        (self.state / f'{base}20261201T080000Z-disable-coordinator.bak').write_text('')
        (found,) = measures.active(cfg, self.state)
        self.assertEqual((found.key, found.since, found.in_force),
                         ('role-disable:coordinator', epoch('2026-12-01T08:00:00Z'), True))
        self.assertEqual(found.undo_text(), 'devloop role enable coordinator')
        # Enabled again later: no longer turned off.
        (self.state / f'{base}20261202T080000Z-enable-coordinator.bak').write_text('')
        self.assertEqual(measures.active(cfg, self.state), [])

    def test_a_key_of_the_overlay_changed_by_hand(self):
        self.registry.add('pin-auto', what='[pin] auto = false nell\'overlay',
                          reason='GHSA-3xpr-v9h8-27jh',
                          until="fino ai passi sull'host dei merge successivi",
                          undo="[pin] auto = true nell'overlay, poi devloop measure close pin-auto")
        (found,) = measures.active(self.cfg, self.state)
        self.assertIsNone(found.in_force)  # devloop does not verify it: reminded until closed
        (line,) = measures.status_lines([found], self.clock())
        self.assertIn("measure pin-auto: [pin] auto = false nell'overlay, since", line)
        self.assertIn("removed with: [pin] auto = true nell'overlay, poi devloop measure close "
                      'pin-auto', line)


class SummaryTest(Case):
    def test_the_measures_in_the_summary_of_the_day(self):
        # Acceptance: a role stop and a pause with why and end show in the summary.
        (self.rest / 'pause').write_text(f'{epoch("2026-12-03T10:00:00Z")} pausa\n')
        (self.rest / 'coordinator.stopped').write_text(
            f'{epoch("2026-12-03T10:00:00Z")} fermato alice\n')
        self.registry.add('pause', reason='manutenzione | lunga', until='2026-12-02')
        cfg = dataclasses.replace(self.cfg, report=ReportPolicy(issue=ISSUE))
        gh = ReportGH(self.clock)
        simulated_day(gh)
        publisher = report.build(cfg, gh, TRUST, self.state, log=lambda line: None)
        publisher._clock = self.clock
        publisher.publish()
        self.assertIn('### Misure temporanee attive', gh.body)
        self.assertIn('| Misura | Da | Motivo | Fino a | Come si toglie |', gh.body)
        self.assertIn("| la pausa dell'operatore | 2026-12-03T10:00Z | manutenzione \\| lunga "
                      '| 2026-12-02 **passata** | `devloop resume` |', gh.body)
        self.assertIn("| il coordinatore fermato dall'operatore (role stop) | 2026-12-03T10:00Z "
                      '| *da completare* | *da completare* | `devloop role start coordinator` |',
                      gh.body)

    def test_completing_the_record_keeps_the_start_in_the_summary(self):
        (self.rest / 'coordinator.stopped').write_text(
            f'{epoch("2026-11-29T08:00:00Z")} fermato alice\n')
        self.registry.add('role-stop:coordinator', reason='fino alla decisione di #813',
                          until='fino al merge di #813')
        cfg = dataclasses.replace(self.cfg, report=ReportPolicy(issue=ISSUE))
        gh = ReportGH(self.clock)
        simulated_day(gh)
        publisher = report.build(cfg, gh, TRUST, self.state, log=lambda line: None)
        publisher._clock = self.clock
        publisher.publish()
        self.assertIn("| il coordinatore fermato dall'operatore (role stop) | 2026-11-29T08:00Z "
                      '| fino alla decisione di #813 | fino al merge di #813 '
                      '| `devloop role start coordinator` |', gh.body)

    def test_without_measures_no_section_and_a_broken_registry_does_not_stop_the_summary(self):
        cfg = dataclasses.replace(self.cfg, report=ReportPolicy(issue=ISSUE))
        gh = ReportGH(self.clock)
        lines = []
        publisher = report.build(cfg, gh, TRUST, self.state, log=lines.append)
        publisher.publish()
        self.assertNotIn('Misure temporanee', gh.body)
        (self.state / measures.REGISTRY).write_text('{')
        publisher.publish()
        self.assertNotIn('Misure temporanee', gh.body)
        self.assertTrue(any('the temporary measures are not shown' in line for line in lines))


class CheckTest(Case):
    def test_a_measure_with_a_past_date_brings_a_notice(self):
        # Acceptance: a measure with a past date produces a notice; nothing is undone.
        (self.rest / 'pause').write_text(f'{epoch("2026-12-01T10:00:00Z")} pausa\n')
        self.registry.add('pause', reason='GHSA', until='2026-12-02')
        self.registry.add('pin-auto', what='[pin] auto = false', until='2026-12-31')
        self.registry.add('other', what='x', until='fino al merge di #813')
        notifier = FakeNotifier()
        found = measures.active(self.cfg, self.state)
        sent = measures.check(found, notifier, 'it', epoch('2026-12-03T00:00:00Z'))
        self.assertEqual(sent, [f'measure-expired:pause:{epoch("2026-12-03T00:00:00Z")}'])
        key, text = notifier.sent[0]
        self.assertTrue(notify.KEY.fullmatch(key))
        self.assertIn("La misura temporanea «la pausa dell'operatore»", text)
        self.assertIn("resta in vigore finché l'operatore non la toglie (devloop resume)", text)
        self.assertIn('Motivo: GHSA.', text)
        self.assertTrue((self.rest / 'pause').exists())
        self.assertIn('pause', self.registry.entries())
        # A measure no longer in force brings no notice.
        (self.rest / 'pause').unlink()
        notifier = FakeNotifier()
        measures.check(measures.active(self.cfg, self.state), notifier, 'it',
                       epoch('2026-12-03T00:00:00Z'))
        self.assertEqual(notifier.sent, [])

    def test_the_notice_goes_once_per_interval_of_notify(self):
        self.registry.add('pin-auto', what='[pin] auto = false', until='2026-12-02')
        sent = []

        class Channel(notify.Channel):
            def __init__(self, policy):
                pass

            def send(self, text):
                sent.append(text)
        now = [epoch('2026-12-03T00:00:00Z')]
        notifier = notify.Notifier(NotifyPolicy(backend='telegram', chat_id='1',
                                                token_file='/x', interval=3600),
                                   self.state, log=lambda line: None, clock=lambda: now[0],
                                   channels={'telegram': Channel})
        found = measures.active(self.cfg, self.state)
        measures.check(found, notifier, 'en', now[0])
        now[0] += 600
        measures.check(found, notifier, 'en', now[0])
        self.assertEqual(len(sent), 1)
        self.assertIn('The temporary measure "[pin] auto = false"', sent[0])
        now[0] += 3600
        measures.check(found, notifier, 'en', now[0])
        self.assertEqual(len(sent), 2)


class CommandTest(Case):
    def run_cli(self, *argv, cfg=None):
        lines = []
        with mock.patch.object(cli, 'load_config', return_value=cfg or self.cfg), \
                mock.patch.object(cli, 'main_checkout', return_value=self.tmp), \
                mock.patch.object(cli, 'log', lines.append), \
                mock.patch.dict('os.environ', {cli.STATE_ENV: ''}), \
                self.assertRaises(SystemExit) as raised:
            cli.main(['measure', *argv])
        return raised.exception.code, lines

    def test_add_list_close(self):
        state = self.tmp / CFG.state_dir
        code, _ = self.run_cli('add', 'pause')
        self.assertIn('measures.lock cannot be opened in the state_dir', code)
        state.mkdir()
        code, lines = self.run_cli('add', 'pause', '--by', 'alice')
        self.assertEqual(code, 0)
        self.assertEqual(lines, ['measure pause: recorded',
                                 'measure pause: reason and until to complete: devloop measure '
                                 'add pause --reason <why> --until <date or condition>'])
        code, lines = self.run_cli('add', 'pause', '--reason', 'GHSA', '--until', '2026-12-10')
        self.assertEqual((code, lines), (0, ['measure pause: record updated']))
        self.assertEqual(Registry(state).entries()['pause']['reason'], 'GHSA')
        code, lines = self.run_cli('list')
        self.assertEqual(code, 0)
        self.assertIn('why: GHSA; until: 2026-12-10', lines[0])
        code, lines = self.run_cli('add', 'pause', '--until', '2026-02-30')
        self.assertEqual(code, 'devloop: measure: until: 2026-02-30 is not a date')
        self.assertEqual(self.run_cli('close', 'pause'), (0, ['measure pause: record closed']))
        self.assertEqual(self.run_cli('close', 'pause'), (0, ['measure pause: no record to close']))
        self.assertEqual(self.run_cli('list'), (0, ['no temporary measure in force']))

    def test_check_notifies_and_publishes_the_summary_during_the_pause(self):
        # The periodic check of the host (#838): during the pause no tick publishes the summary.
        state = self.tmp / CFG.state_dir
        state.mkdir()
        Registry(state).add('pin-auto', what='[pin] auto = false', reason='GHSA',
                            until='2000-01-01')
        cfg = dataclasses.replace(self.cfg, report=ReportPolicy(issue=ISSUE))
        gh = ReportGH(Clock('2026-12-03T10:00:00Z'))
        identities = SimpleNamespace(github=lambda actor: gh)
        notifier = FakeNotifier()
        with mock.patch.object(cli.Identities, 'from_config', return_value=identities), \
                mock.patch.object(cli.redact, 'runtime'), \
                mock.patch.object(cli.notify, 'from_config', return_value=notifier):
            # Not in pause: the notice, no summary (the ticks publish it).
            self.assertEqual(self.run_cli('check', cfg=cfg)[0], 0)
            self.assertEqual(gh.count('edit_issue_body'), 0)
            self.assertEqual([key for key, _ in notifier.sent],
                             [f'measure-expired:pin-auto:{epoch("2000-01-02T00:00:00Z")}'])
            (self.rest / 'pause').write_text(f'{int(time.time())} pausa\n')
            self.assertEqual(self.run_cli('check', cfg=cfg)[0], 0)
            self.assertEqual(gh.count('edit_issue_body'), 1)
            self.assertIn('### Misure temporanee attive', gh.body)
            # Within [report] interval: not again.
            self.assertEqual(self.run_cli('check', cfg=cfg)[0], 0)
            self.assertEqual(gh.count('edit_issue_body'), 1)
        self.assertEqual(json.loads((state / report.STATE_FILE).read_text()).keys(),
                         {'last_attempt'})


class StatusTest(Case):
    def test_status_lists_the_measures(self):
        (self.rest / 'pause').write_text(f'{epoch("2026-12-03T10:00:00Z")} pausa\n')
        Registry(self.state).add('pause', by='alice', reason='GHSA', until='2026-12-10')
        dispatcher = Dispatcher(self.cfg, FakeGH(), FakeWS(), FakeRunner(), log=lambda m: None)
        lines = []
        with mock.patch.object(cli, 'build', return_value=(self.cfg, self.state, dispatcher)), \
                mock.patch.object(cli, 'log', lines.append):
            cli.main(['status'])
        (line,) = [line for line in lines if line.startswith('measure ')]
        self.assertTrue(line.startswith('measure pause: the pause of the operator, since '))
        self.assertIn('by alice; why: GHSA; until: 2026-12-10; removed with: devloop resume',
                      line)


if __name__ == '__main__':
    unittest.main()
