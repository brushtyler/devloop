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
from devloop import measures, notify, pin, report, rest
from devloop.config import DelegationPolicy, NotifyPolicy, ReportPolicy, RunPolicy
from devloop.dispatcher import Dispatcher
from devloop.measures import MeasureError, Registry
from devloop.supervision import until_text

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


MERGE = 'a' * 40


class ConditionTest(Case):
    """The ends devloop verifies besides a date (#846): the merge of a PR, and the release of a
    step on the host devloop saw pending."""

    def pr_states(self, states):
        return lambda number: states.get(number)

    def checked(self, pr_state=None):
        """The measures as ``devloop measure check`` sees them, and the notices it sends."""
        pending = measures.pending_in(self.state)
        measures.observe(self.registry, pending)
        found = measures.verify(measures.active(self.cfg, self.state), pending, pr_state)
        notifier = FakeNotifier()
        sent = measures.check(found, notifier, 'it', self.clock())
        return {m.key: m for m in found}, sent, notifier

    def test_the_conditions_are_parsed_and_a_malformed_one_is_refused(self):
        self.assertEqual(measures.parse_until('pr-merged:#813'), ('pr-merged:813', None))
        self.assertEqual(measures.parse_until('host-step:12'), ('host-step:12', None))
        self.assertEqual(measures.condition('pr-merged:813'), ('pr-merged', 813))
        # A condition in words stays text, never verified.
        self.assertEqual(measures.parse_until('fino al merge di #813'),
                         ('fino al merge di #813', None))
        self.assertIsNone(measures.condition('fino al merge di #813'))
        for bad in ('pr-merged:', 'pr-merged:abc', 'host-step:#', 'pr-merged:0', 'host-step:1x'):
            with self.subTest(bad=bad), self.assertRaises(MeasureError):
                measures.parse_until(bad)
        record, _ = self.registry.add('pin-auto', what='x', until='pr-merged:#813')
        self.assertEqual(record['until'], 'pr-merged:813')

    def test_a_measure_until_the_merge_of_a_pr(self):
        # Acceptance: the notice when the PR is merged, not before; a PR closed without merge
        # brings none.
        self.registry.add('pin-auto', what='[pin] auto = false', reason='GHSA',
                          until='pr-merged:813')
        found, sent, _ = self.checked(self.pr_states({813: 'OPEN'}))
        self.assertEqual((found['pin-auto'].condition, sent), (measures.WAITING, []))
        found, sent, _ = self.checked(self.pr_states({813: 'CLOSED'}))
        self.assertEqual((found['pin-auto'].condition, sent), (measures.CLOSED, []))
        found, sent, notifier = self.checked(self.pr_states({813: 'MERGED'}))
        self.assertEqual(found['pin-auto'].condition, measures.MET)
        self.assertEqual(sent, ['measure-met:pin-auto:pr-merged:813'])
        key, text = notifier.sent[0]
        self.assertTrue(notify.KEY.fullmatch(key))
        self.assertIn('La misura temporanea «[pin] auto = false»', text)
        self.assertIn('aveva come fine il merge della PR #813, ora avvenuto', text)
        self.assertIn("resta in vigore finché l'operatore non la toglie", text)
        # Only a notice: the record stays, nothing is undone.
        self.assertIn('pin-auto', self.registry.entries())
        # A measure no longer in force brings no notice.
        (self.rest / 'pause').write_text(f'{epoch("2026-12-01T10:00:00Z")} pausa\n')
        self.registry.add('pause', until='pr-merged:813')
        (self.rest / 'pause').unlink()
        _, sent, _ = self.checked(self.pr_states({813: 'MERGED'}))
        self.assertEqual(sent, ['measure-met:pin-auto:pr-merged:813'])

    def test_a_pr_not_read_stays_not_verified(self):
        self.registry.add('pin-auto', what='x', until='pr-merged:813')
        found, sent, _ = self.checked(None)
        self.assertEqual((found['pin-auto'].condition, found['pin-auto'].note, sent),
                         (measures.UNVERIFIED, 'github', []))
        found, sent, _ = self.checked(self.pr_states({}))
        self.assertEqual((found['pin-auto'].condition, found['pin-auto'].note, sent),
                         (measures.UNVERIFIED, 'pr', []))
        (line,) = measures.status_lines(list(found.values()), self.clock())
        self.assertIn('until: pr-merged:813 (the merge of PR #813: not verified: the PR cannot be '
                      'read)', line)

    def test_the_state_of_a_pr_is_read_once_and_an_error_is_not_verified(self):
        from devloop import github_measures
        from devloop.github import GitHubError
        calls = []

        def pr_state(number):
            calls.append(number)
            if number == 2:
                raise GitHubError('not found')
            return {'state': 'MERGED'}
        lines = []
        read = github_measures.pr_states(SimpleNamespace(pr_state=pr_state), log=lines.append)
        self.assertEqual([read(1), read(1), read(2)], ['MERGED', 'MERGED', None])
        self.assertEqual(calls, [1, 2])
        self.assertIn('whether #2 was merged is not known', lines[0])

    def test_a_step_on_the_host_seen_pending_then_released(self):
        # Acceptance: the notice when the step seen pending is no longer pending.
        self.registry.add('pin-auto', what='[pin] auto = false', reason='GHSA',
                          until='host-step:12')
        pin.hold_merged(self.state, 12, 'b' * 40, MERGE, 'il passo')
        found, sent, _ = self.checked()
        self.assertEqual((found['pin-auto'].condition, sent), (measures.WAITING, []))
        self.assertEqual(self.registry.entries()['pin-auto'][measures.SEEN], int(self.clock()))
        # The operator does the step and pins by hand: the hold goes.
        pin.unhold(self.state, 12)
        found, sent, notifier = self.checked()
        self.assertEqual(found['pin-auto'].condition, measures.MET)
        self.assertEqual(sent, ['measure-met:pin-auto:host-step:12'])
        self.assertIn("aveva come fine il rilascio del passo sull'host della PR #12, ora "
                      'avvenuto', notifier.sent[0][1])
        # No detail of the host in the notice: the step itself is not there.
        self.assertNotIn('il passo', notifier.sent[0][1].replace('il rilascio del passo', ''))

    def test_a_step_never_seen_pending_stays_not_verified(self):
        # Acceptance: a step never seen pending stays not verified, no notice.
        self.registry.add('pin-auto', what='x', until='host-step:12')
        found, sent, _ = self.checked()
        self.assertEqual((found['pin-auto'].condition, found['pin-auto'].note, sent),
                         (measures.UNVERIFIED, 'never_seen', []))
        # A hold whose merge is not known yet is not seen pending: its PR may be closed without
        # merge, and the hold go without any step.
        pin.hold(self.state, 12, 'b' * 40, 'il passo')
        found, sent, _ = self.checked()
        self.assertEqual((found['pin-auto'].condition, sent), (measures.UNVERIFIED, []))
        pin.unhold(self.state, 12)
        found, sent, _ = self.checked()
        self.assertEqual((found['pin-auto'].condition, sent), (measures.UNVERIFIED, []))
        self.assertNotIn(measures.SEEN, self.registry.entries()['pin-auto'])

    def test_holds_not_readable_stay_not_verified(self):
        self.registry.add('pin-auto', what='x', until='host-step:12')
        pin.hold_merged(self.state, 12, 'b' * 40, MERGE, 'il passo')
        self.checked()
        (self.state / pin.HELD).write_text('{')
        found, sent, _ = self.checked()
        self.assertEqual((found['pin-auto'].condition, found['pin-auto'].note, sent),
                         (measures.UNVERIFIED, 'holds', []))

    def test_a_hold_still_there_but_not_readable_is_not_a_release(self):
        # A step seen pending whose hold stays, with a merge commit that cannot be read or an
        # uncertain merge: no release, so no notice; not verified until it is readable again.
        self.registry.add('pin-auto', what='x', until='host-step:12')
        pin.hold_merged(self.state, 12, 'b' * 40, MERGE, 'il passo')
        found, _, _ = self.checked()
        self.assertEqual(found['pin-auto'].condition, measures.WAITING)
        path = self.state / pin.HELD
        data = json.loads(path.read_text())
        for broken in ({'merge': 'illeggibile'}, {'merge': MERGE, 'uncertain': True}):
            with self.subTest(broken=broken):
                data['steps'][0].update(broken)
                path.write_text(json.dumps(data))
                self.assertEqual([s['pr'] for s in pin.held(self.state)], [12])
                found, sent, _ = self.checked()
                self.assertEqual((found['pin-auto'].condition, found['pin-auto'].note, sent),
                                 (measures.UNVERIFIED, 'step_unsure', []))
                self.assertIn('non verificata', measures.markdown(found.values(), 'it',
                                                                  self.clock()))
        # Readable again and pending: waiting; then released: met.
        data['steps'][0].pop('uncertain')
        path.write_text(json.dumps(data))
        found, sent, _ = self.checked()
        self.assertEqual((found['pin-auto'].condition, sent), (measures.WAITING, []))
        pin.unhold(self.state, 12)
        found, sent, _ = self.checked()
        self.assertEqual(sent, ['measure-met:pin-auto:host-step:12'])

    def test_another_end_forgets_the_step_seen(self):
        self.registry.add('pin-auto', what='x', until='host-step:12')
        pin.hold_merged(self.state, 12, 'b' * 40, MERGE, 'il passo')
        self.checked()
        self.registry.add('pin-auto', reason='y', until='host-step:12')  # the same end
        self.assertIn(measures.SEEN, self.registry.entries()['pin-auto'])
        self.registry.add('pin-auto', until='host-step:13')
        self.assertNotIn(measures.SEEN, self.registry.entries()['pin-auto'])
        pin.unhold(self.state, 12)
        self.registry.add('pin-auto', until='host-step:12')
        found, sent, _ = self.checked()
        self.assertEqual((found['pin-auto'].condition, sent), (measures.UNVERIFIED, []))

    def test_the_state_of_the_end_in_the_summary(self):
        self.registry.add('pin-auto', what='[pin] auto = false', reason='GHSA',
                          until='pr-merged:813')
        self.registry.add('other', what='y', reason='z', until='host-step:12')
        cfg = dataclasses.replace(self.cfg, report=ReportPolicy(issue=ISSUE))

        class GH(ReportGH):
            def pr_state(self, number):
                return {'state': 'OPEN'}
        gh = GH(self.clock)
        simulated_day(gh)
        publisher = report.build(cfg, gh, TRUST, self.state, log=lambda line: None)
        publisher._clock = self.clock
        publisher.publish()
        self.assertIn('| [pin] auto = false | 2026-12-03T10:00Z | GHSA | il merge della PR #813 '
                      '*non ancora* |', gh.body)
        self.assertIn("| y | 2026-12-03T10:00Z | z | il rilascio del passo sull'host della PR #12 "
                      '*non verificata*: devloop non ha mai visto il suo passo in sospeso |',
                      gh.body)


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

    def test_check_verifies_the_merge_of_a_pr_and_the_step_on_the_host(self):
        # #846: the periodic check reads the PR on GitHub, and sees the step pending, then
        # released.
        state = self.tmp / CFG.state_dir
        state.mkdir()
        prs = {813: 'OPEN'}
        reads = []

        def pr_state(number):
            reads.append(number)
            return {'state': prs[number]}
        identities = SimpleNamespace(github=lambda actor: SimpleNamespace(pr_state=pr_state))
        notifier = FakeNotifier()
        with mock.patch.object(cli.Identities, 'from_config', return_value=identities) as made, \
                mock.patch.object(cli.redact, 'runtime'), \
                mock.patch.object(cli.notify, 'from_config', return_value=notifier):
            # Without an end pr-merged:<PR> the check does not read GitHub.
            self.assertEqual(self.run_cli('check')[0], 0)
            made.assert_not_called()
            pin.hold_merged(state, 12, 'b' * 40, MERGE, 'il passo')
            code, lines = self.run_cli('add', 'pin-auto', '--what', '[pin] auto = false',
                                       '--until', 'host-step:12')
            self.assertEqual(code, 0)
            self.assertIn('measure pin-auto: the step on the host of its end is pending now',
                          lines)
            self.run_cli('add', 'other', '--what', 'x', '--until', 'pr-merged:#813')
            self.assertEqual(self.run_cli('check')[0], 0)
            self.assertEqual((notifier.sent, reads), ([], [813]))
            code, lines = self.run_cli('list')
            self.assertIn('until: host-step:12 (the release of the step on the host of PR #12: '
                          'not met yet)', ' '.join(lines))
            self.assertIn('until: pr-merged:813 (the merge of PR #813: not verified: GitHub not '
                          'read)', ' '.join(lines))
            prs[813] = 'MERGED'
            pin.unhold(state, 12)
            self.assertEqual(self.run_cli('check')[0], 0)
        self.assertEqual(sorted(key for key, _ in notifier.sent),
                         ['measure-met:other:pr-merged:813',
                          'measure-met:pin-auto:host-step:12'])


class StatusTest(Case):
    # #1034: the clock of devloop status is fixed, so that whether the end 2026-12-10 is past
    # depends on the clock of the test, not on the day the suite runs.
    def status(self, now):
        dispatcher = Dispatcher(self.cfg, FakeGH(), FakeWS(), FakeRunner(), log=lambda m: None)
        lines = []
        with mock.patch.object(cli, 'build', return_value=(self.cfg, self.state, dispatcher)), \
                mock.patch.object(cli, 'log', lines.append), \
                mock.patch.object(cli.time, 'time', return_value=epoch(now)):
            cli.main(['status'])
        (line,) = [line for line in lines if line.startswith('measure ')]
        return line

    def test_status_lists_the_measures(self):
        (self.rest / 'pause').write_text(f'{epoch("2026-12-03T10:00:00Z")} pausa\n')
        self.registry.add('pause', by='alice', reason='GHSA', until='2026-12-10')
        line = self.status('2026-12-04T09:00:00Z')
        self.assertEqual(line, 'measure pause: the pause of the operator, since '
                         '2026-12-03T10:00Z by alice; why: GHSA; until: 2026-12-10; removed '
                         'with: devloop resume')
        # #846: status reads on GitHub the PR of an end pr-merged:<PR> (the fake: open).
        self.registry.add('pause', until='pr-merged:7')
        line = self.status('2026-12-04T09:00:00Z')
        self.assertIn('until: pr-merged:7 (the merge of PR #7: not met yet)', line)

    def test_status_lists_a_past_measure(self):
        # #1034: with the clock after the end, the line says it is past; on its last day not.
        (self.rest / 'pause').write_text(f'{epoch("2026-12-03T10:00:00Z")} pausa\n')
        self.registry.add('pause', by='alice', reason='GHSA', until='2026-12-10')
        self.assertIn('until: 2026-12-10; removed with: devloop resume',
                      self.status('2026-12-10T23:59:59Z'))
        for now in ('2026-12-11T00:00:00Z', '2027-01-02T00:00:00Z'):
            with self.subTest(now=now):
                self.assertIn('by alice; why: GHSA; until: 2026-12-10 (past: a notice to the '
                              'operator, nothing is undone); removed with: devloop resume',
                              self.status(now))


class RaiseTest(Case):
    """#941, ADR 0013, point 1: a cap raised in the overlay is a measure, with its end, while it
    is in force, in ``devloop status`` and in the summary; at its expiry it leaves the list."""

    def raised(self, until):
        return dataclasses.replace(self.cfg, delegations=DelegationPolicy(
            merge=True, max_merges_per_day=20, max_merges_per_day_until=until))

    def test_the_raise_in_force_and_its_end_with_the_simulated_clock(self):
        until = epoch('2026-12-05T18:00:00Z')
        cfg = self.raised(until)
        (m,) = measures.active(cfg, self.state, now=epoch('2026-12-03T10:00:00Z'))
        self.assertEqual((m.key, m.value, m.default, m.until, m.until_at, m.in_force),
                         ('raise:max_merges_per_day', 20, 10, '2026-12-05T18:00Z', until, True))
        (line,) = measures.status_lines([m], epoch('2026-12-03T10:00:00Z'))
        self.assertIn('measure raise:max_merges_per_day: the cap max_merges_per_day raised to 20 '
                      '(default 10) in the local overlay, since unknown; why: to complete; '
                      'until: 2026-12-05T18:00Z; removed with: it ends by itself at its expiry',
                      line)
        text = measures.markdown([m], 'Italian', epoch('2026-12-03T10:00:00Z'))
        self.assertIn("| il tetto `max_merges_per_day` alzato a 20 (default 10) nell'overlay "
                      'locale | — | *da completare* | 2026-12-05T18:00Z | finisce da sé alla sua '
                      'scadenza, senza riavvio', text)
        # At the expiry it leaves the list: the cap is the default again.
        self.assertEqual(measures.active(cfg, self.state, now=until), [])
        self.assertEqual(measures.active(self.cfg, self.state, now=until - 1), [])

    def test_its_why_from_the_registry(self):
        until = epoch('2026-12-05T18:00:00Z')
        self.registry.add('raise:max_merges_per_day', reason='molte PR di documentazione')
        with self.assertRaisesRegex(MeasureError, 'its what and how it is removed are known'):
            self.registry.add('raise:max_merges_per_day', what='x')
        with self.assertRaisesRegex(MeasureError, 'raise:<key>'):
            self.registry.add('raise:max-merges', reason='x')
        (m,) = measures.active(self.raised(until), self.state, now=until - 60)
        self.assertEqual((m.reason, m.until, m.in_force), ('molte PR di documentazione',
                                                          '2026-12-05T18:00Z', True))
        (m,) = measures.active(self.raised(until), self.state, now=until)
        self.assertIs(m.in_force, False)  # its record stays until it is closed

    def test_status_and_the_summary_show_the_raise_in_force(self):
        until = time.time() + 2 * 86400
        cfg = dataclasses.replace(self.raised(until), report=ReportPolicy(issue=ISSUE))
        dispatcher = Dispatcher(cfg, FakeGH(), FakeWS(), FakeRunner(), log=lambda m: None)
        lines = []
        with mock.patch.object(cli, 'build', return_value=(cfg, self.state, dispatcher)), \
                mock.patch.object(cli, 'log', lines.append):
            cli.main(['status'])
        (line,) = [line for line in lines if line.startswith('measure ')]
        self.assertIn('measure raise:max_merges_per_day: the cap max_merges_per_day raised to 20',
                      line)
        # Its end to the second, as the cap goes back (#941).
        self.assertIn(f'until: {until_text(until)};', line)
        gh = ReportGH(self.clock)
        simulated_day(gh)
        publisher = report.build(cfg, gh, TRUST, self.state, log=lambda line: None)
        publisher._clock = self.clock
        publisher.publish()
        self.assertIn('### Misure temporanee attive', gh.body)
        self.assertIn(f"alzato a 20 (default 10) nell'overlay locale | — | *da completare* | "
                      f'{until_text(until)} |', gh.body)
        # Expired: neither shows it.
        expired = dataclasses.replace(cfg, delegations=dataclasses.replace(
            cfg.delegations, max_merges_per_day_until=time.time() - 1))
        lines = []
        with mock.patch.object(cli, 'build', return_value=(expired, self.state, dispatcher)), \
                mock.patch.object(cli, 'log', lines.append):
            cli.main(['status'])
        self.assertEqual([line for line in lines if line.startswith('measure ')], [])


if __name__ == '__main__':
    unittest.main()
