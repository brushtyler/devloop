"""devloop: the alerts of the quota near its limit, exhausted or not read (ADR 0010, section 4.5,
Q10-4, #1093)."""

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devloop import agents, config, notify, policy, quota, unavailability
from devloop.config import NotifyPolicy, RunPolicy
from devloop.dispatcher import Dispatcher
from devloop.planning import Action, Snapshot
from devloop.quota import Alerts, Store, Thresholds, findings
from helpers import devloop_project
from test_devloop import CFG, FakeRunner, FakeWS, pr
from test_devloop_claude_quota import SUCCESS_BOTH_WINDOWS, FakeClaudeCLI
from test_devloop_fallback import with_agent
from test_devloop_fallback_memory import Clock
from test_devloop_ledger import LedgerGH

NOW = 1_800_000_000  # 2027-01-15T08:00:00Z
HOUR = 3600
iso = unavailability.iso
CFG_DATA = devloop_project.data()


def reading(at=NOW, five=None, seven=None, five_reset=NOW + 3 * HOUR,
            seven_reset=NOW + 5 * 24 * HOUR, status='allowed'):
    """A reading of ``quota.Store`` with the used percentages of its two windows."""
    windows = {}
    for name, used, reset in (('five_hour', five, five_reset), ('seven_day', seven, seven_reset)):
        if used is not None:
            windows[name] = {'status': status, 'used_percent': used, 'resets_at': iso(reset)}
    return {'read_at': iso(at), 'windows': windows}


def exhausted(group='claude', since=NOW - HOUR, until=NOW + 2 * HOUR):
    return [(group, {'since': iso(since), 'until': iso(until), 'reason': 'quota'})]


class ThresholdTests(unittest.TestCase):
    """The thresholds of the two windows, and the three kinds of cause told apart."""

    def test_the_defaults_alert_beyond_80_of_the_week_and_90_of_five_hours(self):
        self.assertEqual(Thresholds(), Thresholds(week_percent=80, short_percent=90,
                                                  window_hours=24, max_age_hours=2))
        below = {'claude': reading(five=90, seven=80)}
        self.assertEqual(findings(below, [], {}, Thresholds(), NOW), {})
        above = {'claude': reading(five=90.5, seven=80.5)}
        found = findings(above, [], {}, Thresholds(), NOW)
        self.assertEqual(found, {
            'quota_week:claude': {'kind': 'quota_week', 'group': 'claude', 'window': 'seven_day',
                                  'used_percent': 80.5, 'status': 'allowed',
                                  'resets_at': iso(NOW + 5 * 24 * HOUR), 'threshold': 80,
                                  'read_at': iso(NOW)},
            'quota_short:claude': {'kind': 'quota_short', 'group': 'claude',
                                   'window': 'five_hour', 'used_percent': 90.5,
                                   'status': 'allowed', 'resets_at': iso(NOW + 3 * HOUR),
                                   'threshold': 90, 'read_at': iso(NOW)}})

    def test_configured_thresholds_replace_the_defaults(self):
        readings = {'claude': reading(five=60, seven=50)}
        found = findings(readings, [], {}, Thresholds(week_percent=40, short_percent=70), NOW)
        self.assertEqual(list(found), ['quota_week:claude'])
        self.assertEqual(found['quota_week:claude']['threshold'], 40)

    def test_a_reading_too_old_or_a_window_reset_since_counts_for_no_threshold(self):
        old = {'claude': reading(at=NOW - 3 * HOUR, five=99, seven=99)}
        self.assertEqual(list(findings(old, [], {}, Thresholds(), NOW)),
                         ['quota_stale:claude'])  # too old: no threshold, only stale
        reset = {'claude': reading(at=NOW - HOUR, five=99, seven=99, five_reset=NOW - 60)}
        self.assertEqual(list(findings(reset, [], {}, Thresholds(), NOW)), ['quota_week:claude'])
        # A window without its use, or without a reset: only what is there counts.
        partial = {'claude': {'read_at': iso(NOW), 'windows': {
            'five_hour': {'status': 'allowed'}, 'seven_day': {'used_percent': 85.0}}}}
        found = findings(partial, [], {}, Thresholds(), NOW)
        self.assertEqual(found, {'quota_week:claude': {
            'kind': 'quota_week', 'group': 'claude', 'window': 'seven_day', 'used_percent': 85.0,
            'threshold': 80, 'read_at': iso(NOW)}})

    def test_exhausted_and_stale_are_told_apart_with_the_latest_reading(self):
        readings = {'claude': reading(at=NOW - 3 * HOUR, five=100, status='rejected')}
        expected = {'claude': {'since': iso(NOW - 5 * HOUR), 'missed_at': iso(NOW - HOUR)}}
        found = findings(readings, exhausted(), expected, Thresholds(), NOW)
        window = {'window': 'five_hour', 'used_percent': 100, 'status': 'rejected',
                  'resets_at': iso(NOW + 3 * HOUR)}
        self.assertEqual(found, {
            'quota_exhausted:claude': {'kind': 'quota_exhausted', 'group': 'claude',
                                       'since': iso(NOW - HOUR), 'until': iso(NOW + 2 * HOUR),
                                       'read_at': iso(NOW - 3 * HOUR), 'windows': [window]},
            'quota_stale:claude': {'kind': 'quota_stale', 'group': 'claude',
                                   'missed_at': iso(NOW - HOUR), 'hours': 2,
                                   'read_at': iso(NOW - 3 * HOUR), 'windows': [window]}})
        # Exhausted without any reading: the group, and the reset the memory has.
        self.assertEqual(findings({}, exhausted('gemini'), {}, Thresholds(), NOW),
                         {'quota_exhausted:gemini': {
                             'kind': 'quota_exhausted', 'group': 'gemini',
                             'since': iso(NOW - HOUR), 'until': iso(NOW + 2 * HOUR)}})


class MissingReadingTests(unittest.TestCase):
    """``quota_stale``: the absence of the reading, from the first turn that expected one."""

    def test_no_reading_ever_counts_from_the_first_turn_that_expected_one(self):
        expected = {'claude': {'since': iso(NOW - 2 * HOUR - 1), 'missed_at': iso(NOW - 60)}}
        self.assertEqual(findings({}, [], expected, Thresholds(), NOW), {
            'quota_stale:claude': {'kind': 'quota_stale', 'group': 'claude',
                                   'missed_at': iso(NOW - 60), 'hours': 2,
                                   'since': iso(NOW - 2 * HOUR - 1)}})
        recent = {'claude': {'since': iso(NOW - HOUR), 'missed_at': iso(NOW - 60)}}
        self.assertEqual(findings({}, [], recent, Thresholds(), NOW), {})
        self.assertEqual(list(findings({}, [], expected, Thresholds(max_age_hours=4), NOW)), [])

    def test_with_a_reading_it_counts_from_the_latest_read_at(self):
        old = {'claude': reading(at=NOW - 3 * HOUR, seven=10)}
        missed = {'claude': {'since': iso(NOW - 10 * HOUR), 'missed_at': iso(NOW - HOUR)}}
        self.assertEqual(list(findings(old, [], missed, Thresholds(), NOW)),
                         ['quota_stale:claude'])
        # From the read_at, not from the first turn without one (since): recent enough.
        recent = {'claude': reading(at=NOW - 2 * HOUR, seven=10)}
        self.assertEqual(findings(recent, [], missed, Thresholds(), NOW), {})
        # A reading newer than the latest turn without one gets old all the same.
        later = {'claude': reading(at=NOW - HOUR + 1, seven=10)}
        self.assertEqual(findings(later, [], missed, Thresholds(), NOW + 2 * HOUR), {
            'quota_stale:claude': {'kind': 'quota_stale', 'group': 'claude',
                                   'missed_at': iso(NOW - HOUR), 'hours': 2,
                                   'read_at': iso(NOW - HOUR + 1),
                                   'windows': [{'window': 'seven_day', 'used_percent': 10,
                                                'status': 'allowed',
                                                'resets_at': iso(NOW + 5 * 24 * HOUR)}]}})

    def test_a_group_with_a_reading_is_expected_even_idle_and_without_a_missed_turn(self):
        # A reading comes only from a turn of an agent with a reader: its group is expected,
        # and its reading too old is stale even when no turn of the group ran since.
        old = {'claude': reading(at=NOW - 3 * HOUR, seven=10)}
        found = findings(old, [], {}, Thresholds(), NOW)
        self.assertEqual(list(found), ['quota_stale:claude'])
        self.assertNotIn('missed_at', found['quota_stale:claude'])
        self.assertEqual(found['quota_stale:claude']['read_at'], iso(NOW - 3 * HOUR))
        fresh = {'claude': reading(at=NOW - 2 * HOUR, seven=10)}
        self.assertEqual(findings(fresh, [], {}, Thresholds(), NOW), {})

    def test_a_group_without_a_reader_is_never_stale(self):
        # Neither a reading nor a turn of an agent with a reader: nothing is expected.
        self.assertEqual(findings({}, exhausted('gpt', since=NOW - 30 * HOUR), {}, Thresholds(),
                                  NOW), {'quota_exhausted:gpt': {
                                      'kind': 'quota_exhausted', 'group': 'gpt',
                                      'since': iso(NOW - 30 * HOUR),
                                      'until': iso(NOW + 2 * HOUR)}})


class AlertsTests(unittest.TestCase):
    """``quota.Alerts``: one alert per kind and group in the window, persistent."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.clock = Clock(NOW)

    def alerts(self):
        return Alerts(self.state, clock=self.clock)

    @staticmethod
    def settle(alerts):
        for entry in alerts.pending():
            alerts.settle(entry['key'])

    def test_one_alert_per_kind_and_group_in_the_window_then_rearmed(self):
        store = self.alerts()
        both = {'claude': reading(seven=85), 'gpt': reading(seven=85)}
        self.assertEqual(sorted(store.check(both, [], Thresholds())),
                         ['quota_week:claude', 'quota_week:gpt'])
        self.settle(store)
        self.clock.now += HOUR
        both = {g: reading(at=self.clock.now, five=95, seven=90) for g in ('claude', 'gpt')}
        # The same kind and group is silent; another kind of the same group is not.
        self.assertEqual(sorted(store.check(both, [], Thresholds())),
                         ['quota_short:claude', 'quota_short:gpt'])
        self.settle(store)
        # Persistent: a restart does not alert them again in the window.
        self.clock.now += HOUR
        both = {g: reading(at=self.clock.now, five=95, seven=90) for g in ('claude', 'gpt')}
        self.assertEqual(self.alerts().check(both, [], Thresholds()), {})
        # The next window: due again while the cause lasts.
        self.clock.now = NOW + 24 * HOUR
        again = {'claude': reading(at=self.clock.now, seven=90,
                                   seven_reset=self.clock.now + HOUR)}
        self.assertEqual(list(self.alerts().check(again, [], Thresholds())),
                         ['quota_week:claude'])
        # A shorter window, from the configuration.
        self.settle(store)
        self.clock.now += 2 * HOUR
        again = {'claude': reading(at=self.clock.now, seven=90,
                                   seven_reset=self.clock.now + HOUR)}
        self.assertEqual(store.check(again, [], Thresholds()), {})
        self.assertEqual(list(store.check(again, [], Thresholds(window_hours=1))),
                         ['quota_week:claude'])

    def test_a_pending_alert_is_not_due_again_until_settled(self):
        store = self.alerts()
        self.assertEqual(list(store.check({}, exhausted(), Thresholds())),
                         ['quota_exhausted:claude'])
        (entry,) = self.alerts().pending()  # persistent, with a stable key
        self.assertTrue(entry['key'].startswith('quota:'))
        self.assertEqual(store.alerts(), {})
        self.clock.now += 48 * HOUR  # past the window, still pending: still one
        self.assertEqual(store.check({}, exhausted(until=self.clock.now + HOUR), Thresholds()),
                         {})
        self.assertEqual([p['key'] for p in store.pending()], [entry['key']])
        store.settle(entry['key'])
        # Alerted from the time of its check: past the window already, due again.
        self.assertEqual(store.alerts()['quota_exhausted:claude']['at'], NOW)
        self.assertEqual(list(store.check({}, exhausted(until=self.clock.now + HOUR),
                                          Thresholds())), ['quota_exhausted:claude'])

    def test_the_expected_reading_survives_a_restart(self):
        self.alerts().expect('claude')
        self.clock.now += HOUR
        self.alerts().expect('claude')
        self.assertEqual(self.alerts().expected(),
                         {'claude': {'since': iso(NOW), 'missed_at': iso(NOW + HOUR)}})
        self.clock.now = NOW + 2 * HOUR + 1
        self.assertEqual(list(self.alerts().check({}, [], Thresholds())),
                         ['quota_stale:claude'])
        data = json.loads((self.state / quota.ALERT_FILE).read_text(encoding='utf-8'))
        self.assertEqual(data['version'], quota.ALERT_VERSION)
        self.assertEqual(data['expected']['claude']['since'], iso(NOW))

    def test_an_unreadable_or_invalid_file_counts_as_empty(self):
        for text in ('{not json', '[]', json.dumps({'version': 99, 'expected': {}}),
                     json.dumps({'version': 1, 'expected': {'claude': {'since': 'x'}},
                                 'alerts': {'k': {'at': True}}, 'pending': [{'key': 1}]})):
            with self.subTest(text=text):
                (self.state / quota.ALERT_FILE).write_text(text, encoding='utf-8')
                store = self.alerts()
                self.assertEqual((store.expected(), store.alerts(), store.pending()),
                                 ({}, {}, []))
                self.assertEqual(list(store.check({}, exhausted(), Thresholds())),
                                 ['quota_exhausted:claude'])


class DispatcherQuotaAlertTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.clock = Clock(NOW)
        self.logs = []
        self.notifier = mock.Mock()

    def make(self, alert_issue=99, language='it'):
        cfg = dataclasses.replace(CFG, run=RunPolicy(alert_issue=alert_issue), language=language)
        self.gh = LedgerGH()
        self.store = Store(self.state, clock=self.clock)
        self.memory = unavailability.Memory(self.state, clock=self.clock)
        self.quota_alerts = Alerts(self.state, clock=self.clock)
        return Dispatcher(cfg, self.gh, FakeWS(), FakeRunner(), log=self.logs.append,
                          notifier=self.notifier, memory=self.memory, quota_state=self.store,
                          quota_alerts=self.quota_alerts, clock=self.clock)

    def published(self):
        return [body for number, body in self.gh.comments if number == 99]

    def test_each_cause_is_alerted_to_the_supervisor_once_with_its_data(self):
        d = self.make(language='en')
        self.store.record('claude', reading(five=95, seven=85))
        self.memory.record_group('gemini', 'quota', NOW + 2 * HOUR)
        for _ in range(3):
            d._watch_quota()
        (body,) = self.published()
        self.assertIn('## Quota of the agents near its limit, exhausted or not read', body)
        self.assertIn('`quota_week`, threshold exceeded: group `claude`, weekly window '
                      f'`seven_day`: 85% used, status `allowed`, resets at '
                      f'{iso(NOW + 5 * 24 * HOUR)}, beyond 80% (`week_percent`); read at '
                      f'{iso(NOW)}', body)
        self.assertIn('`quota_short`, threshold exceeded: group `claude`, five-hour window '
                      f'`five_hour`: 95% used', body)
        self.assertIn('`quota_exhausted`, quota exhausted: group `gemini` remembered without '
                      f'quota since {iso(NOW)}, until {iso(NOW + 2 * HOUR)}', body)
        self.assertIn('the queue goes on', body)
        self.assertNotIn('@', body.split('-->')[-1])  # nobody mentioned
        self.notifier.notify.assert_not_called()  # no ping to the operator
        # The next window: due again, while the cause lasts.
        self.clock.now = NOW + 25 * HOUR
        self.memory.record_group('gemini', 'quota', self.clock.now + HOUR)
        d._watch_quota()
        self.assertEqual(len(self.published()), 2)
        self.assertIn('`quota_exhausted`', self.published()[1])
        self.assertNotIn('`quota_week`', self.published()[1])  # its reading is too old now
        self.assertIn('`quota_stale`, reading too old: group `claude`, its latest reading is '
                      f'older than 2 hours (`max_age_hours`); latest reading at {iso(NOW)}',
                      self.published()[1])

    def test_a_turn_with_a_reader_and_no_reading_is_expected_and_then_stale(self):
        d = self.make()
        claude = config.parse_config(with_agent('claude')).agent('claude')
        codex = config.parse_config(CFG_DATA).agent('codex')
        agy = config.parse_config(CFG_DATA).agent('agy')
        d.runner.last_quota = None
        d._record_quota(claude)
        d._record_quota(codex)  # codex has a turn quota reader (#1092): expected too
        d._record_quota(agy)    # no turn quota reader for agy yet: never expected
        self.assertEqual(sorted(self.quota_alerts.expected()), ['claude', 'codex'])
        d._watch_quota()
        self.assertEqual(self.published(), [])
        self.clock.now = NOW + 2 * HOUR + 1
        d._watch_quota()
        (body,) = self.published()
        self.assertIn('`quota_stale`, lettura troppo vecchia: gruppo `claude`, nessuna lettura '
                      f'dal primo turno che ne attendeva una, alle {iso(NOW)}, più di 2 ore fa',
                      body)
        self.assertIn('`quota_stale`, lettura troppo vecchia: gruppo `codex`, nessuna lettura '
                      f'dal primo turno che ne attendeva una, alle {iso(NOW)}, più di 2 ore fa',
                      body)
        # A turn with a reading: the expectation is met while the reading is recent.
        read_at = self.clock.now
        d.runner.last_quota = dict(reading(at=read_at, seven=10), group='claude')
        d._record_quota(claude)
        self.clock.now += 2 * HOUR
        d._watch_quota()
        self.assertEqual(len(self.published()), 1)
        # Then it gets old, from its read_at, with no turn of the group since: due again after
        # the window of the first alert.
        self.clock.now = NOW + 30 * HOUR
        d._watch_quota()
        self.assertEqual(len(self.published()), 2)
        self.assertIn('`quota_stale`, lettura troppo vecchia: gruppo `claude`, la sua ultima '
                      'lettura ha più di 2 ore (`max_age_hours`); ultimo turno del gruppo senza '
                      f'lettura alle {iso(NOW)}; ultima lettura alle {iso(read_at)}',
                      self.published()[1])

    def test_a_turn_with_a_valid_reading_gets_stale_from_its_read_at_across_a_restart(self):
        # The scenario of the review of #1140: only turns with a valid reading, then none.
        d = self.make()
        claude = config.parse_config(with_agent('claude')).agent('claude')
        d.runner.last_quota = dict(reading(at=NOW, seven=10), group='claude')
        d._record_quota(claude)
        self.clock.now = NOW + 2 * HOUR
        d._watch_quota()
        self.assertEqual(self.published(), [])
        # A restart: the reading and the alerts are read again from the state_dir.
        self.clock.now = NOW + 3 * HOUR
        restarted = self.make()
        restarted._watch_quota()
        (body,) = self.published()
        self.assertIn('`quota_stale`, lettura troppo vecchia: gruppo `claude`, la sua ultima '
                      'lettura ha più di 2 ore (`max_age_hours`); ultima lettura alle '
                      f'{iso(NOW)}: `seven_day`: usata al 10%', body)
        self.assertNotIn('ultimo turno del gruppo senza lettura', body)
        # Once per window, across a restart too.
        self.clock.now += HOUR
        self.make()._watch_quota()
        self.assertEqual(len(self.gh.comments), 0)  # a new LedgerGH: nothing published again
        self.assertEqual(list(Alerts(self.state, clock=self.clock).alerts()),
                         ['quota_stale:claude'])

    def test_without_alert_issue_the_alert_stays_in_the_state_dir_and_the_log(self):
        d = self.make(alert_issue=0)
        self.memory.record_group('claude', 'quota', NOW + HOUR)
        d._watch_quota()
        d._watch_quota()
        self.assertEqual(self.gh.comments, [])
        warnings = [line for line in self.logs if 'WARNING' in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn('quota_exhausted:claude', warnings[0])
        self.assertIn('no [run].alert_issue', warnings[0])
        self.assertIn('quota_exhausted:claude', self.quota_alerts.alerts())

    def test_a_failed_publication_is_published_again_at_the_next_tick(self):
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + 3 * HOUR)
        self.gh.fail = lambda body: True
        d._watch_quota()
        self.assertTrue([line for line in self.logs
                         if 'the alert of the quota on #99 could not be published' in line])
        (entry,) = self.quota_alerts.pending()
        self.assertEqual(self.quota_alerts.alerts(), {})  # not silenced: never published
        self.gh.fail = None
        d.tick()
        self.assertEqual(len(self.published()), 1)
        self.assertEqual(self.quota_alerts.pending(), [])
        self.assertEqual(self.quota_alerts.alerts()['quota_exhausted:claude']['at'],
                         entry['at'])
        d.tick()
        self.assertEqual(len(self.published()), 1)  # then silent in the window

    def test_an_unwritable_state_never_stops_the_tick(self):
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + HOUR)
        with mock.patch.object(Alerts, 'check', side_effect=OSError('read-only')):
            d._watch_quota()
        self.assertIn('  the alerts of the quota are not recorded in the state_dir: OSError',
                      self.logs)
        self.assertEqual(self.published(), [])

    def test_the_queue_goes_on_with_the_work_that_can_still_run(self):
        """A group beyond its threshold is an alert, not a stop: the review of the same tick
        runs, on the same group."""
        gh = self.review_with(reading(five=95, seven=85))
        (body,) = [b for n, b in gh.comments if n == 99]
        self.assertIn('`quota_week`', body)
        self.assertIn('`quota_short`', body)
        self.notifier.notify.assert_not_called()

    def test_the_turns_of_a_group_not_read_still_run(self):
        """A ``quota_stale`` is an alert, not a stop either (#1248): the review of the same tick
        runs, on the group whose quota is unknown."""
        gh = self.review_with(reading(at=NOW - 3 * HOUR, seven=40))
        (body,) = [b for n, b in gh.comments if n == 99]
        self.assertIn('`quota_stale`', body)

    def review_with(self, latest):
        """A tick with a review of claude, the latest reading of its group ``latest``: it runs.
        Returns the fake GitHub of the tick."""
        data = with_agent('claude')
        # A copy of the roles: with_agent shares them with DATA, which other modules read.
        data['roles'] = dict(data['roles'], implementer='codex', reviewers=['claude'])
        cfg = dataclasses.replace(config.parse_config(data), run=RunPolicy(alert_issue=99))
        gh = LedgerGH()
        store = Store(self.state, clock=self.clock)
        store.record('claude', latest)
        alerts = Alerts(self.state, clock=self.clock)
        cli = FakeClaudeCLI((0, SUCCESS_BOTH_WINDOWS, ''))
        runner = agents.AgentRunner(self.state / 'logs', 10, run=cli, clock=self.clock)
        d = Dispatcher(cfg, gh, FakeWS(), runner, log=self.logs.append, notifier=self.notifier,
                       memory=unavailability.Memory(self.state, clock=self.clock),
                       quota_state=store, quota_alerts=alerts, clock=self.clock)
        p = pr()
        p.meta = dict(p.meta, implementer='codex',
                      profile=policy.agent_profile(cfg.agent('codex'), None, 'write'))
        gh.labels[100] = set(p.labels)
        d.snapshot = lambda: Snapshot([p], [], [])
        self.assertEqual(d.tick(), [Action('review', 100)])
        self.assertEqual(len(cli.calls), 1)
        return gh


class EpisodeTests(unittest.TestCase):
    """The episodes of the quota told in the mailbox (#1097): opened by the alerts of #1093,
    told again at their re-arm, ended only by a reading that ascertains the end."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.clock = Clock(NOW)
        self.alerts = Alerts(self.state, clock=self.clock)

    def tell_all(self):
        """The events due, each recorded delivered: ``[(item, event, since)]``."""
        told = []
        for event in self.alerts.notices():
            self.alerts.delivered(event)
            told.append((event['item'], event['event'], event['since']))
        return told

    def settle(self):
        for entry in self.alerts.pending():
            self.alerts.settle(entry['key'])

    def test_the_events_are_those_of_notify(self):
        self.assertEqual((quota.ACTIVATION, quota.RESOLUTION, quota.REOPENING),
                         notify.EVENTS)

    def test_near_the_limit_is_told_once_then_again_at_each_re_arm(self):
        readings = {'claude': reading(seven=85)}
        self.alerts.check(readings, [], Thresholds())
        (event,) = self.alerts.notices()
        self.assertEqual((event['item'], event['event'], event['since']),
                         ('quota_week:claude', 'activation', NOW))
        self.assertEqual(event['detail']['used_percent'], 85)
        self.assertEqual(self.tell_all(), [('quota_week:claude', 'activation', NOW)])
        self.settle()
        self.clock.now += HOUR
        readings = {'claude': reading(at=self.clock.now, seven=90)}
        self.alerts.check(readings, [], Thresholds())
        self.assertEqual(self.alerts.notices(), [])  # the age alone never tells it again
        # The re-arm of #1093 after window_hours: the same episode, told again.
        self.clock.now = NOW + 25 * HOUR
        readings = {'claude': reading(at=self.clock.now, seven=92)}
        self.alerts.check(readings, [], Thresholds())
        (event,) = self.alerts.notices()
        self.assertEqual((event['event'], event['since'], event['detail']['used_percent']),
                         ('activation', NOW, 92))
        self.assertEqual(event['seq'], 1)  # a delivery of its own, distinct from the first

    def test_an_undelivered_event_stays_due_without_a_copy(self):
        self.alerts.check({}, exhausted(), Thresholds())
        self.alerts.check({}, exhausted(), Thresholds())
        self.assertEqual(len(self.alerts.notices()), 1)
        self.clock.now += HOUR
        self.alerts.check({}, exhausted(), Thresholds())
        self.assertEqual([e['since'] for e in self.alerts.notices()], [NOW])
        self.alerts.delivered({'item': 'quota_exhausted:claude', 'event': 'activation',
                               'since': NOW - 1, 'seq': 0})  # another one
        self.assertEqual(len(self.alerts.notices()), 1)

    def test_the_end_of_a_threshold_is_ascertained_only_by_a_newer_reading(self):
        self.alerts.check({'claude': reading(seven=85, seven_reset=NOW + HOUR)}, [],
                          Thresholds())
        self.tell_all()
        # The window reset passed, with no new reading: no proof.
        self.clock.now = NOW + 2 * HOUR
        old = {'claude': reading(seven=85, seven_reset=NOW + HOUR)}
        self.assertEqual(findings(old, [], {}, Thresholds(), self.clock.now), {})
        self.alerts.check(old, [], Thresholds())
        self.assertEqual(self.alerts.notices(), [])
        # A newer reading still beyond the threshold: no end either.
        self.alerts.check({'claude': reading(at=self.clock.now - 60, seven=81)}, [],
                          Thresholds())
        self.assertEqual(self.alerts.notices(), [])
        # A newer reading below it: the resolution, with the reading that ascertains it.
        fresh = {'claude': reading(at=self.clock.now, seven=12)}
        self.alerts.check(fresh, [], Thresholds())
        (event,) = self.alerts.notices()
        self.assertEqual((event['item'], event['event'], event['since']),
                         ('quota_week:claude', 'resolution', NOW))
        self.assertEqual(event['restored']['read_at'], iso(self.clock.now))
        self.assertEqual(event['restored']['windows'][0]['used_percent'], 12)
        self.tell_all()
        self.alerts.check(fresh, [], Thresholds())
        self.assertEqual(self.alerts.notices(), [])
        # The same cause again, past the window of #1093: a reopening, a new episode.
        self.clock.now = NOW + 30 * HOUR
        self.settle()
        self.alerts.check({'claude': reading(at=self.clock.now, seven=88)}, [], Thresholds())
        (event,) = self.alerts.notices()
        self.assertEqual((event['event'], event['since']), ('reopening', NOW + 30 * HOUR))

    def test_an_exhausted_group_ends_only_with_a_reading_not_exhausted(self):
        self.alerts.check({}, exhausted(until=NOW + HOUR), Thresholds())
        self.tell_all()
        self.clock.now = NOW + 2 * HOUR
        # The memory expired: a retry may run, but nothing proves the quota is back.
        self.alerts.check({}, [], Thresholds())
        self.assertEqual(self.alerts.notices(), [])
        rejected = {'claude': reading(at=self.clock.now, five=100, status='rejected')}
        self.alerts.check(rejected, [], Thresholds())
        self.assertNotIn('resolution', [e['event'] for e in self.alerts.notices()])
        back = {'claude': reading(at=self.clock.now + 60, five=3)}
        self.clock.now += 60
        self.alerts.check(back, [], Thresholds())
        self.assertIn(('quota_exhausted:claude', 'resolution', NOW),
                      [(e['item'], e['event'], e['since']) for e in self.alerts.notices()])

    def test_a_partial_reading_never_ends_an_exhausted_group(self):
        # The window seen exhausted, then the memory expired (#1097, R1-1); a threshold of the
        # short window out of reach, so that the episode of the group is the only one.
        limits = Thresholds(short_percent=100)
        self.alerts.check({'claude': reading(five=100, status='rejected')},
                          exhausted(until=NOW + 60), limits)
        self.assertEqual(self.tell_all(), [('quota_exhausted:claude', 'activation', NOW)])
        self.clock.now = NOW + 61
        # Only the other window, available: nothing on the one exhausted.
        self.alerts.check({'claude': reading(at=self.clock.now, seven=10)}, [], limits)
        self.assertEqual(self.alerts.notices(), [])
        # The window exhausted with its reset alone, no status nor use.
        self.clock.now += 60
        bare = {'read_at': iso(self.clock.now),
                'windows': {'five_hour': {'resets_at': iso(NOW + 3 * HOUR)},
                            'seven_day': {'status': 'allowed', 'used_percent': 10}}}
        self.alerts.check({'claude': bare}, [], limits)
        self.assertEqual(self.alerts.notices(), [])
        # The window exhausted with a use alone, no status.
        self.clock.now += 60
        bare['read_at'] = iso(self.clock.now)
        bare['windows']['five_hour'] = {'used_percent': 3}
        self.alerts.check({'claude': bare}, [], limits)
        self.assertEqual(self.alerts.notices(), [])
        # Its explicit status of available quota ascertains the end.
        self.clock.now += 60
        self.alerts.check({'claude': reading(at=self.clock.now, five=3)}, [], limits)
        self.assertEqual(self.tell_all(), [('quota_exhausted:claude', 'resolution', NOW)])

    def test_without_a_window_seen_exhausted_every_window_must_be_available(self):
        self.alerts.check({}, exhausted(until=NOW + 60), Thresholds())
        self.tell_all()
        self.clock.now = NOW + 120
        self.alerts.check({'claude': reading(at=self.clock.now, seven=10)}, [], Thresholds())
        self.assertEqual(self.alerts.notices(), [])
        self.clock.now += 60
        self.alerts.check({'claude': reading(at=self.clock.now, five=3, seven=10)}, [],
                          Thresholds())
        self.assertEqual(self.tell_all(), [('quota_exhausted:claude', 'resolution', NOW)])

    def test_an_event_stays_due_until_recorded_after_its_send(self):
        # #1097, R2-1: marked before the send, never given up before it is recorded delivered.
        self.alerts.check({'claude': reading(seven=85)}, [], Thresholds())
        (event,) = self.alerts.notices()
        self.assertFalse(self.alerts.sending(event))
        self.assertEqual(Alerts(self.state, clock=self.clock).notices(), [event])
        self.alerts.unsent(event, False)
        self.assertEqual(self.alerts.notices(), [event])
        self.assertFalse(self.alerts.sending(event))
        self.alerts.delivered(event)
        self.assertEqual(self.alerts.notices(), [])
        self.clock.now += 60
        self.alerts.check({'claude': reading(at=self.clock.now, seven=10)}, [], Thresholds())
        (resolution,) = self.alerts.notices()
        self.assertFalse(self.alerts.sending(resolution))
        self.alerts.unsent(resolution, False)
        self.assertEqual(self.alerts.notices(), [resolution])
        self.alerts.delivered(resolution)
        self.alerts.delivered(resolution)  # recorded twice: still one
        self.assertEqual(self.alerts.notices(), [])

    def test_a_record_of_an_older_re_arm_leaves_the_newer_due(self):
        self.alerts.check({'claude': reading(seven=85)}, [], Thresholds())
        (first,) = self.alerts.notices()
        self.alerts.delivered(first)
        self.settle()
        self.clock.now = NOW + 25 * HOUR
        self.alerts.check({'claude': reading(at=self.clock.now, seven=92)}, [], Thresholds())
        (second,) = self.alerts.notices()
        self.assertEqual((first['seq'], second['seq']), (0, 1))
        self.alerts.delivered(first)  # a record late, of the delivery before
        self.assertEqual(self.alerts.notices(), [second])
        self.alerts.delivered(second)
        self.assertEqual(self.alerts.notices(), [])

    def test_an_activation_that_may_have_gone_ends_with_its_resolution(self):
        # A stop after the send and before its record: the episode ends while it is down.
        self.alerts.check({'claude': reading(seven=85)}, [], Thresholds())
        (event,) = self.alerts.notices()
        self.alerts.sending(event)
        self.clock.now += 60
        self.alerts.check({'claude': reading(at=self.clock.now, seven=10)}, [], Thresholds())
        self.assertEqual([(e['item'], e['event']) for e in self.alerts.notices()],
                         [('quota_week:claude', 'resolution')])

    def test_a_failed_attempt_keeps_the_mark_of_an_earlier_send(self):
        # #1097, R4-1: the first send may have gone (a stop before its record); the attempt after
        # it fails, and puts the mark back as it was: the episode still ends with a resolution.
        self.alerts.check({'claude': reading(seven=85)}, [], Thresholds())
        (event,) = self.alerts.notices()
        self.assertFalse(self.alerts.sending(event))
        earlier = self.alerts.sending(event)  # the attempt after the stop
        self.assertTrue(earlier)
        self.alerts.unsent(event, earlier)
        self.clock.now += 60
        self.alerts.check({'claude': reading(at=self.clock.now, seven=10)}, [], Thresholds())
        self.assertEqual([(e['item'], e['event'], e['since']) for e in self.alerts.notices()],
                         [('quota_week:claude', 'resolution', NOW)])

    def test_a_missing_reading_ends_with_a_fresh_one(self):
        self.alerts.expect('claude')
        self.clock.now = NOW + 3 * HOUR
        self.alerts.check({}, [], Thresholds())
        self.assertEqual(self.tell_all(), [('quota_stale:claude', 'activation', NOW + 3 * HOUR)])
        self.clock.now += 60
        self.alerts.check({'claude': reading(at=self.clock.now, seven=10)}, [], Thresholds())
        self.assertEqual(self.tell_all(),
                         [('quota_stale:claude', 'resolution', NOW + 3 * HOUR)])

    def test_an_episode_never_told_ends_without_a_resolution(self):
        self.alerts.check({'claude': reading(seven=85)}, [], Thresholds())
        self.clock.now += 60
        self.alerts.check({'claude': reading(at=self.clock.now, seven=10)}, [], Thresholds())
        self.assertEqual(self.alerts.notices(), [])

    def test_invalid_episodes_in_the_file_are_ignored(self):
        (self.state / quota.ALERT_FILE).write_text(json.dumps({
            'version': 1, 'episodes': {'quota_week:claude': {'since': 'x'}, 'k': []},
            'resolutions': [{'item': 1}], 'resolved': {'k': None}}), encoding='utf-8')
        self.assertEqual(self.alerts.notices(), [])
        self.alerts.check({}, exhausted(), Thresholds())
        self.assertEqual([e['event'] for e in self.alerts.notices()], ['activation'])


class Box:
    """The mailbox channel of ``notify``, which records the envelopes it would send, or fails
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


def envelope_fields(text):
    head = text.split('\n\n', 1)[0]
    return dict(line.split(': ', 1) for line in head.splitlines())


class DispatcherQuotaNoticeTests(unittest.TestCase):
    """The notices of the quota to the control plane in the mailbox (#1097), from the
    dispatcher: also with the supervisor absent, with no ``[run].alert_issue`` read by
    anyone."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.clock = Clock(NOW)
        self.logs = []
        Box.sent, Box.fail = [], False

    def make(self, alert_issue=0, backend='mailbox', repo=None, state=None, language='en'):
        state = state or self.state
        cfg = dataclasses.replace(config.parse_config(with_agent('claude')),
                                  run=RunPolicy(alert_issue=alert_issue), language=language,
                                  repo=repo or CFG.repo)
        if backend == 'mailbox':
            policy = NotifyPolicy(backend='mailbox', mailbox='/x/host/mailbox.sh')
        else:
            policy = NotifyPolicy(backend='telegram', chat_id='42', token_file='/k')
        notifier = notify.Notifier(policy, state, repo=cfg.repo, log=self.logs.append,
                                   clock=self.clock, channels={'mailbox': Box})
        self.gh = LedgerGH()
        self.store = Store(state, clock=self.clock)
        self.memory = unavailability.Memory(state, clock=self.clock)
        self.quota_alerts = Alerts(state, clock=self.clock)
        return Dispatcher(cfg, self.gh, FakeWS(), FakeRunner(), log=self.logs.append,
                          notifier=notifier, memory=self.memory, quota_state=self.store,
                          quota_alerts=self.quota_alerts, clock=self.clock)

    def test_an_exhausted_group_is_told_with_the_supervisor_absent(self):
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + 2 * HOUR)
        d._watch_quota()
        d._watch_quota()
        self.assertEqual(self.gh.comments, [])  # no alert issue: only the mailbox
        (text,) = Box.sent
        fields = envelope_fields(text)
        self.assertEqual(fields['devloop-notice'], '1')
        self.assertEqual(fields['event'], 'activation')
        self.assertEqual(fields['class'], 'ordinary')
        self.assertEqual(fields['project'], CFG.repo)
        self.assertEqual(fields['condition'], 'quota_exhausted')
        self.assertEqual(fields['subject'], 'not available')
        self.assertEqual(fields['episode'], f'claude.{NOW}')
        self.assertEqual(fields['notice'], f'quota_exhausted:-:claude.{NOW}')
        self.assertEqual(fields['since'], iso(NOW))
        self.assertEqual(fields['self-unblock'], f'yes, {iso(NOW + 2 * HOUR)}')
        self.assertEqual(fields['correlation'], 'quota/claude')
        self.assertIn('quota group `claude`', fields['stopped'])
        self.assertIn('`claude`', fields['stopped'])  # the agent of the project in the group
        self.assertEqual(fields['unblock-by'],
                         'the operator, or the assistant of the control plane')
        body = text.split('\n\n', 1)[1]
        self.assertIn('`quota_exhausted`, quota exhausted: group `claude` remembered without '
                      f'quota since {iso(NOW)}, until {iso(NOW + 2 * HOUR)}', body)
        self.assertIn('Agents of the project in the group: `claude`', body)
        self.assertNotIn('@', body)
        for detector in (agents._PEM, agents._CREDENTIAL, agents._ASSIGNED):
            self.assertIsNone(detector.search(text))  # the script of the mailbox takes it

    def test_near_the_limit_and_its_end_carry_the_reading(self):
        d = self.make(language='it')
        self.store.record('claude', dict(reading(seven=85), account='someone@example.com'))
        d._watch_quota()
        (text,) = Box.sent
        fields = envelope_fields(text)
        self.assertEqual((fields['condition'], fields['event']), ('quota_week', 'activation'))
        self.assertEqual(fields['self-unblock'], f'yes, {iso(NOW + 5 * 24 * HOUR)}')
        self.assertIn('niente per ora', fields['stopped'])
        self.assertIn('`quota_week`, soglia superata: gruppo `claude`, finestra settimanale '
                      f'`seven_day`: usata al 85%, stato `allowed`, ricarica alle '
                      f'{iso(NOW + 5 * 24 * HOUR)}', text)
        self.assertNotIn('someone', text)  # nothing of the account
        self.clock.now += HOUR
        self.store.record('claude', reading(at=self.clock.now, seven=20))
        d._watch_quota()
        self.assertEqual(len(Box.sent), 2)
        fields = envelope_fields(Box.sent[1])
        self.assertEqual((fields['event'], fields['notice']),
                         ('resolution', f'quota_week:-:claude.{NOW}'))
        self.assertIn(f'accertato da una lettura del gruppo presa dopo; ultima lettura alle '
                      f'{iso(self.clock.now)}: `seven_day`: usata al 20%', Box.sent[1])
        d._watch_quota()
        self.assertEqual(len(Box.sent), 2)

    def test_a_missing_reading_is_told(self):
        d = self.make()
        self.quota_alerts.expect('claude')
        self.clock.now = NOW + 3 * HOUR
        d._watch_quota()
        (text,) = Box.sent
        self.assertEqual(envelope_fields(text)['condition'], 'quota_stale')
        self.assertEqual(envelope_fields(text)['self-unblock'], 'not available')
        self.assertIn('`quota_stale`, reading too old: group `claude`, no reading', text)

    STALE_ACTIONS = {  # (#1248) the action of a quota_stale: idle, or turns without a reading
        ('en', False): ('the current quota of quota group `claude` is unknown: it needs a new '
                        'valid reading, from an ordinary turn of the group or from a reader '
                        'already configured for it; the reset of a window gives none'),
        ('en', True): ('the current quota of quota group `claude` is unknown, and its recent '
                       'turns gave no reading: check the telemetry of the quota already '
                       'provided for (the turns of the group and their records); a new valid '
                       'reading ends it'),
        ('it', False): ('la quota corrente del gruppo di quota `claude` è sconosciuta: serve '
                        'una nuova lettura valida, da un turno ordinario del gruppo o da un '
                        'lettore già configurato per il gruppo; la ricarica di una finestra non '
                        'ne dà una'),
        ('it', True): ('la quota corrente del gruppo di quota `claude` è sconosciuta, e i suoi '
                       'turni recenti non riportano letture: verificare la telemetria della '
                       'quota già prevista (i turni del gruppo e i loro record); una nuova '
                       "lettura valida chiude l'episodio"),
    }

    def stale_notice(self, language, missed_at=None, read_at=None):
        """The one notice of a ``quota_stale`` of claude at ``NOW``: its latest reading at
        ``read_at`` (None: none), its latest turn without one at ``missed_at``. The episode
        ends with a new valid reading, once, and nothing is told again."""
        self.state = Path(tempfile.mkdtemp(dir=self.state))
        Box.sent = []
        self.clock.now = NOW
        d = self.make(language=language)
        if read_at is not None:
            self.store.record('claude', reading(at=read_at, seven=40))
        if missed_at is not None:
            self.clock.now = missed_at
            self.quota_alerts.expect('claude')
            self.clock.now = NOW
        d._watch_quota()
        d._watch_quota()
        (text,) = Box.sent
        fields = envelope_fields(text)
        self.assertEqual((fields['condition'], fields['event']), ('quota_stale', 'activation'))
        self.assertEqual(fields['self-unblock'], 'not available')  # no reset gives a reading
        self.assertIn('`claude`', fields['stopped'])
        self.assertIn('proseguono' if language == 'it' else 'still run', fields['stopped'])
        self.assertEqual(fields['unblock-by'], 'the operator, or the assistant of the control '
                         'plane' if language == 'en' else
                         "l'operatore, o l'assistente del piano di controllo")
        self.clock.now += 60
        self.store.record('claude', reading(at=self.clock.now, seven=40))
        d._watch_quota()
        d._watch_quota()
        self.assertEqual([envelope_fields(t)['event'] for t in Box.sent],
                         ['activation', 'resolution'])
        return fields['unblock-action'], text

    def test_a_reading_too_old_of_an_idle_group_asks_for_a_new_reading(self):
        for language in ('en', 'it'):
            with self.subTest(language=language):
                # No turn since the reading, or only one before it: the group was idle.
                for missed in (None, NOW - 4 * HOUR):
                    action, text = self.stale_notice(language, missed_at=missed,
                                                     read_at=NOW - 3 * HOUR)
                    self.assertEqual(action, self.STALE_ACTIONS[language, False])
                    self.assertIn(f'{iso(NOW - 3 * HOUR)}', text)

    def test_turns_without_a_reading_ask_for_the_check_of_the_telemetry(self):
        for language in ('en', 'it'):
            with self.subTest(language=language, reading='too old'):
                action, _ = self.stale_notice(language, missed_at=NOW - HOUR,
                                              read_at=NOW - 3 * HOUR)
                self.assertEqual(action, self.STALE_ACTIONS[language, True])
            with self.subTest(language=language, reading='absent'):
                action, text = self.stale_notice(language, missed_at=NOW - 3 * HOUR)
                self.assertEqual(action, self.STALE_ACTIONS[language, True])
                self.assertIn('no reading' if language == 'en' else 'nessuna lettura', text)

    def test_the_other_kinds_keep_their_action(self):
        for language, action in (
                ('en', 'change the models of the agents of quota group `claude` in the '
                       'projects (their models and fallbacks), or wait for its reset'),
                ('it', 'cambiare i modelli degli agent del gruppo di quota `claude` nei '
                       'progetti (i loro modelli e le riserve), o attendere la ricarica')):
            with self.subTest(language=language):
                self.state = Path(tempfile.mkdtemp(dir=self.state))
                Box.sent = []
                d = self.make(language=language)
                self.store.record('claude', reading(seven=85))
                self.memory.record_group('claude', 'quota', NOW + 2 * HOUR)
                d._watch_quota()
                self.assertEqual(
                    {envelope_fields(t)['condition']: envelope_fields(t)['unblock-action']
                     for t in Box.sent},
                    {'quota_week': action, 'quota_exhausted': action})

    def test_a_failed_send_is_tried_again_and_never_duplicated(self):
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + 5 * HOUR)
        Box.fail = True
        d._watch_quota()
        self.assertEqual(Box.sent, [])
        self.assertTrue([line for line in self.logs if 'not delivered, tried again' in line])
        Box.fail = False
        self.clock.now += 60
        d._watch_quota()  # within the interval of the attempt: held back, not delivered
        self.assertEqual(Box.sent, [])
        self.assertEqual(len(self.quota_alerts.notices()), 1)
        self.clock.now += 900
        d._watch_quota()
        self.assertEqual(len(Box.sent), 1)
        self.assertEqual(self.quota_alerts.notices(), [])
        self.clock.now += 900
        d._watch_quota()
        self.make()._watch_quota()  # a restart: nothing again
        self.assertEqual(len(Box.sent), 1)

    def test_a_notice_whose_record_fails_after_the_send_is_not_sent_again(self):
        # #1097, R1-2: the state not writable right after the send; this dispatcher records it
        # later without another send.
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + 5 * HOUR)
        with mock.patch.object(Alerts, 'delivered', side_effect=OSError('read-only')):
            d._watch_quota()
            self.clock.now += 901
            d._watch_quota()
        self.assertEqual(len(Box.sent), 1)
        self.assertTrue([line for line in self.logs
                         if 'sent, not recorded in the state_dir' in line])
        self.assertEqual(len(self.quota_alerts.notices()), 1)  # still due: never lost
        d._watch_quota()
        self.assertEqual(self.quota_alerts.notices(), [])
        for _ in range(2):
            self.clock.now += 901
            d._watch_quota()
            self.make()._watch_quota()
        self.assertEqual(len(Box.sent), 1)

    def test_a_stop_before_the_send_loses_nothing(self):
        # #1097, R2-1: the dispatcher stops as it is about to send; the restart sends it.
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + 5 * HOUR)
        with mock.patch('devloop.dispatcher.tell', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                d._watch_quota()
        self.assertEqual(Box.sent, [])
        self.assertEqual(len(self.quota_alerts.notices()), 1)
        self.make()._watch_quota()
        (text,) = Box.sent
        self.assertEqual(envelope_fields(text)['event'], 'activation')
        self.assertEqual(self.quota_alerts.notices(), [])

    def test_a_stop_after_the_send_tells_it_again_with_the_same_delivery(self):
        # The mailbox gives no receipt: a copy after a stop before the record, recognizable.
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + 5 * HOUR)
        with mock.patch.object(Alerts, 'delivered', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                d._watch_quota()
        self.assertEqual(len(Box.sent), 1)
        self.clock.now += 901
        self.make()._watch_quota()
        self.assertEqual(len(Box.sent), 2)
        first, again = (envelope_fields(text) for text in Box.sent)
        self.assertEqual(first['delivery'], f'quota_exhausted:-:claude.{NOW}@activation.0')
        self.assertEqual(again['delivery'], first['delivery'])
        self.assertEqual(self.quota_alerts.notices(), [])
        self.clock.now += 901
        self.make()._watch_quota()
        self.assertEqual(len(Box.sent), 2)

    def test_a_stop_after_the_send_still_ends_the_episode_with_its_resolution(self):
        d = self.make()
        self.store.record('claude', reading(seven=85))
        with mock.patch.object(Alerts, 'delivered', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                d._watch_quota()
        self.clock.now += 60
        self.store.record('claude', reading(at=self.clock.now, seven=10))
        self.make()._watch_quota()
        self.assertEqual([envelope_fields(text)['event'] for text in Box.sent],
                         ['activation', 'resolution'])
        self.assertEqual(self.quota_alerts.notices(), [])

    def test_a_held_back_attempt_keeps_the_uncertain_send_before_it(self):
        # #1097, R4-1: a send gone, a stop before its record, a restart within the interval of
        # the notifier (the attempt held back), then the quota back before the send again.
        d = self.make()
        self.store.record('claude', reading(seven=85))
        with mock.patch.object(Alerts, 'delivered', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                d._watch_quota()
        self.assertEqual(len(Box.sent), 1)
        self.clock.now += 60
        self.make()._watch_quota()
        self.assertEqual(len(Box.sent), 1)  # held back by the interval of its key
        self.assertTrue([line for line in self.logs if 'not delivered, tried again' in line])
        self.clock.now += 60
        self.store.record('claude', reading(at=self.clock.now, seven=10))
        self.make()._watch_quota()
        self.assertEqual([envelope_fields(text)['event'] for text in Box.sent],
                         ['activation', 'resolution'])
        (activation, resolution) = (envelope_fields(text) for text in Box.sent)
        self.assertEqual(activation['delivery'], f'quota_week:-:claude.{NOW}@activation.0')
        self.assertEqual(resolution['notice'], activation['notice'])
        self.assertEqual(self.quota_alerts.notices(), [])
        self.clock.now += 901
        self.make()._watch_quota()
        self.assertEqual(len(Box.sent), 2)

    def test_a_failed_resolution_whose_mark_cannot_be_cleared_is_not_lost(self):
        # #1097, R2-1: the send of the resolution fails, the state cannot be written after it,
        # then a restart.
        d = self.make()
        self.store.record('claude', reading(seven=85))
        d._watch_quota()
        self.clock.now += 60
        self.store.record('claude', reading(at=self.clock.now, seven=10))
        Box.fail = True
        with mock.patch.object(Alerts, 'unsent', side_effect=OSError('read-only')):
            d._watch_quota()
        Box.fail = False
        self.clock.now += 901
        self.make()._watch_quota()
        self.assertEqual([envelope_fields(text)['event'] for text in Box.sent],
                         ['activation', 'resolution'])
        self.assertEqual(self.quota_alerts.notices(), [])

    def test_a_failed_activation_whose_mark_cannot_be_cleared_is_told_once_later(self):
        # #1097, R3-1: the error of ``unsent`` is told in the log, and the event stays due.
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + 5 * HOUR)
        Box.fail = True
        with mock.patch.object(Alerts, 'unsent', side_effect=OSError('read-only')):
            d._watch_quota()
        Box.fail = False
        self.assertEqual(Box.sent, [])
        self.assertTrue([line for line in self.logs
                         if 'its mark not cleared in the state_dir (OSError)' in line])
        self.assertEqual([e['event'] for e in self.quota_alerts.notices()], ['activation'])
        self.clock.now += 901
        self.make()._watch_quota()  # a restart: the activation goes, once
        self.clock.now += 901
        self.make()._watch_quota()
        (text,) = Box.sent
        self.assertEqual(envelope_fields(text)['delivery'],
                         f'quota_exhausted:-:claude.{NOW}@activation.0')
        self.assertEqual(self.quota_alerts.notices(), [])

    def test_each_re_arm_has_a_delivery_of_its_own(self):
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + 30 * HOUR)
        d._watch_quota()
        for entry in self.quota_alerts.pending():
            self.quota_alerts.settle(entry['key'])
        self.clock.now += 25 * HOUR
        d._watch_quota()
        first, second = (envelope_fields(text) for text in Box.sent)
        self.assertEqual(first['notice'], second['notice'])
        self.assertEqual((first['delivery'], second['delivery']),
                         (f'quota_exhausted:-:claude.{NOW}@activation.0',
                          f'quota_exhausted:-:claude.{NOW}@activation.1'))

    def test_an_unwritable_mark_sends_nothing_and_is_tried_again(self):
        d = self.make()
        self.memory.record_group('claude', 'quota', NOW + 5 * HOUR)
        with mock.patch.object(Alerts, 'sending', side_effect=OSError('read-only')):
            d._watch_quota()
        self.assertEqual(Box.sent, [])
        self.assertTrue([line for line in self.logs if 'not marked in the state_dir' in line])
        self.assertEqual(len(self.quota_alerts.notices()), 1)
        d._watch_quota()
        self.assertEqual(len(Box.sent), 1)
        self.assertEqual(self.quota_alerts.notices(), [])

    def test_the_same_quota_has_the_same_correlation_in_every_project(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        first = self.make(repo='owner/one')
        self.memory.record_group('claude', 'quota', NOW + HOUR)
        first._watch_quota()
        self.clock.now += 120
        second = self.make(repo='owner/two', state=Path(other.name))
        self.memory.record_group('claude', 'quota', NOW + HOUR)
        second._watch_quota()
        one, two = (envelope_fields(text) for text in Box.sent)
        self.assertEqual((one['project'], two['project']), ('owner/one', 'owner/two'))
        self.assertEqual(one['correlation'], two['correlation'])
        self.assertNotEqual(one['episode'], two['episode'])

    def test_a_group_with_an_unsafe_name_has_a_stable_hashed_part(self):
        d = self.make()
        self.memory.record_group('claude work:account', 'quota', NOW + HOUR)
        d._watch_quota()
        (text,) = Box.sent
        fields = envelope_fields(text)
        self.assertRegex(fields['correlation'], r'^quota/g[0-9a-f]{12}$')
        self.assertEqual(fields['episode'], f'{fields["correlation"][6:]}.{NOW}')

    def test_another_backend_is_only_a_line_of_the_log(self):
        d = self.make(backend='telegram')
        self.memory.record_group('claude', 'quota', NOW + HOUR)
        d._watch_quota()
        self.assertEqual(Box.sent, [])
        self.assertTrue([line for line in self.logs
                         if f'quota notice quota_exhausted:-:claude.{NOW}@activation.0: only '
                            'in the log, the backend telegram' in line])
        self.assertEqual(self.quota_alerts.notices(), [])


AGY_ON = Thresholds(agy_reader=True)


class FailedReadingTests(unittest.TestCase):
    """The failed readings of the offline reader of agy (#1239): kept beside the latest valid
    reading, which stays as it is, and shown by a ``quota_stale`` of the group; synthetic, with
    no data of an account."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.clock = Clock(NOW)
        self.store = Store(self.state, clock=self.clock)

    def test_the_latest_valid_reading_stays_with_the_reason_and_the_time(self):
        valid = reading(at=NOW - 3 * HOUR, seven=40)
        for group in quota.AGY_GROUPS:
            self.store.record(group, valid)
        recorded = self.store.fail(quota.AGY_GROUPS, quota.FAILED_FORMAT,
                                   'manca il gruppo agy-claude-gpt')
        self.assertEqual(recorded['agy-gemini'],
                         {'at': iso(NOW), 'reason': 'format',
                          'message': 'manca il gruppo agy-claude-gpt', 'attempts': 1})
        self.assertEqual(self.store.groups(), {g: valid for g in quota.AGY_GROUPS})
        self.clock.now += 600
        self.store.fail(quota.AGY_GROUPS, quota.FAILED_ABSENT, 'tempo massimo superato')
        self.assertEqual(self.store.failures()['agy-claude-gpt'],
                         {'at': iso(NOW + 600), 'reason': 'absent',
                          'message': 'tempo massimo superato', 'attempts': 2})
        self.assertEqual(self.store.get('agy-gemini'), valid)  # never a value
        # Persisted with the readings, in the same file, across a new Store.
        self.assertEqual(Store(self.state).failures(), self.store.failures())
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), [quota.FILE, quota.LOCK])
        # The next valid reading clears the failure of its group, and the count starts again.
        self.clock.now += 600
        self.store.record('agy-gemini', reading(at=self.clock.now, seven=45))
        self.assertEqual(list(self.store.failures()), ['agy-claude-gpt'])
        self.store.fail(quota.AGY_GROUPS, quota.FAILED_INPUT, "l'input di agy non è vuoto")
        attempts = {g: f['attempts'] for g, f in self.store.failures().items()}
        self.assertEqual(attempts, {'agy-gemini': 1, 'agy-claude-gpt': 3})

    def test_an_older_reading_does_not_clear_a_later_failure(self):
        self.store.fail(['agy-gemini'], quota.FAILED_FORMAT, 'x')
        self.store.record('agy-gemini', reading(at=NOW - HOUR, seven=40))
        self.assertEqual(self.store.failures()['agy-gemini']['attempts'], 1)

    def test_the_message_is_one_short_line_and_the_reason_a_known_category(self):
        self.store.fail(['agy-gemini'], quota.FAILED_FORMAT, 'a\nb\x1b[2J\tc' + 'x' * 500)
        message = self.store.failures()['agy-gemini']['message']
        self.assertEqual(len(message), quota.MAX_FAILURE_MESSAGE)
        self.assertTrue(message.startswith('a b [2J cxx'))
        with self.assertRaises(ValueError):
            self.store.fail(['agy-gemini'], 'login', 'x')
        self.assertEqual(quota.FAILURES, ('absent', 'format', 'input', 'state_dir'))

    def test_invalid_failures_in_the_file_are_ignored_and_the_readings_kept(self):
        valid = reading(seven=40)
        (self.state / quota.FILE).write_text(json.dumps({
            'version': 1, 'groups': {'agy-gemini': valid},
            'failures': {'agy-gemini': {'at': iso(NOW), 'reason': 'login', 'attempts': 1},
                         'agy-claude-gpt': {'at': 'x', 'reason': 'absent', 'attempts': 1},
                         'g': {'at': iso(NOW), 'reason': 'absent', 'attempts': True}}}),
            encoding='utf-8')
        self.assertEqual(self.store.failures(), {})
        self.assertEqual(self.store.groups(), {'agy-gemini': valid})

    def test_a_reading_too_old_shows_the_failure_and_never_a_value(self):
        old = {'agy-gemini': reading(at=NOW - 3 * HOUR, seven=95, five=95)}
        failures = {'agy-gemini': {'at': iso(NOW - HOUR), 'reason': 'format',
                                   'message': 'm', 'attempts': 4}}
        found = findings(old, [], {}, AGY_ON, NOW, failures)
        self.assertEqual(set(found), {'quota_stale:agy-gemini'})  # no threshold
        self.assertEqual(found['quota_stale:agy-gemini']['failed'],
                         {'at': iso(NOW - HOUR), 'reason': 'format', 'attempts': 4})
        self.assertEqual(found['quota_stale:agy-gemini']['read_at'], iso(NOW - 3 * HOUR))
        # A fresh reading counts as before, the failure after it counts as nothing.
        fresh = {'agy-gemini': reading(at=NOW - HOUR, seven=85)}
        self.assertEqual(findings(fresh, [], {}, AGY_ON, NOW, failures),
                         findings(fresh, [], {}, AGY_ON, NOW))
        # With no reading at all, the stale of the first turn that expected one shows it.
        expected = {'agy-gemini': {'since': iso(NOW - 3 * HOUR), 'missed_at': iso(NOW - HOUR)}}
        found = findings({}, [], expected, AGY_ON, NOW, failures)
        self.assertEqual(found['quota_stale:agy-gemini']['failed']['attempts'], 4)
        # A failure not later than the latest reading is not shown.
        older = {'agy-gemini': dict(failures['agy-gemini'], at=iso(NOW - 4 * HOUR))}
        self.assertNotIn('failed', findings(old, [], {}, AGY_ON, NOW, older)
                         ['quota_stale:agy-gemini'])

    def test_one_notice_per_episode_through_the_failures_then_its_end(self):
        alerts = Alerts(self.state, clock=self.clock)
        self.store.record('agy-gemini', reading(at=NOW - 3 * HOUR, seven=40))

        def check():
            return alerts.check(self.store.groups(), [], AGY_ON, self.store.failures())

        def tell():
            told = []
            for event in alerts.notices():
                alerts.delivered(event)
                told.append((event['item'], event['event'], event['seq'], event['detail']))
            for entry in alerts.pending():
                alerts.settle(entry['key'])
            return told

        self.store.fail(quota.AGY_GROUPS, quota.FAILED_ABSENT, 'tempo massimo superato')
        self.assertEqual(list(check()), ['quota_stale:agy-gemini'])
        ((item, event, seq, detail),) = tell()
        self.assertEqual((item, event, seq), ('quota_stale:agy-gemini', 'activation', 0))
        self.assertEqual(detail['failed'], {'at': iso(NOW), 'reason': 'absent', 'attempts': 1})
        # More failed attempts in window_hours: the same episode, its detail updated, no notice.
        for n in range(2, 5):
            self.clock.now += HOUR
            self.store.fail(quota.AGY_GROUPS, quota.FAILED_FORMAT, 'manca il gruppo')
            self.assertEqual(check(), {})
            self.assertEqual(tell(), [])
        (episode,) = json.loads((self.state / quota.ALERT_FILE).read_text())['episodes'].values()
        self.assertEqual(episode['detail']['failed'],
                         {'at': iso(self.clock.now), 'reason': 'format', 'attempts': 4})
        # The re-arm after window_hours: the same episode, told again with the latest failure.
        self.clock.now = NOW + 25 * HOUR
        self.store.fail(quota.AGY_GROUPS, quota.FAILED_FORMAT, 'manca il gruppo')
        self.assertEqual(list(check()), ['quota_stale:agy-gemini'])
        ((item, event, seq, detail),) = tell()
        self.assertEqual((event, seq, detail['failed']['attempts']), ('activation', 1, 5))
        # The first valid reading ends the same episode, with one resolution.
        self.clock.now += 60
        self.store.record('agy-gemini', reading(at=self.clock.now, seven=40))
        self.assertEqual(self.store.failures().get('agy-gemini'), None)
        self.assertEqual(check(), {})
        ((item, event, seq, detail),) = tell()
        self.assertEqual((item, event), ('quota_stale:agy-gemini', 'resolution'))
        self.assertEqual(check(), {})
        self.assertEqual(tell(), [])


class DispatcherFailedReadingTests(unittest.TestCase):
    """The alert and the notice of a ``quota_stale`` of agy with a failed reading of its
    reader (#1239): its category, time and attempts, and who follows it up."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.clock = Clock(NOW)
        self.logs = []
        Box.sent, Box.fail = [], False

    def make(self, language):
        base = config.parse_config(CFG_DATA)
        self.group = config.quota_group_of(base.agent('agy'))
        self.assertIn(self.group, quota.AGY_GROUPS)
        cfg = dataclasses.replace(base, run=RunPolicy(alert_issue=99), language=language,
                                  quota=AGY_ON)
        notifier = notify.Notifier(NotifyPolicy(backend='mailbox', mailbox='/x/host/mailbox.sh'),
                                   self.state, repo=cfg.repo, log=self.logs.append,
                                   clock=self.clock, channels={'mailbox': Box})
        self.gh = LedgerGH()
        self.store = Store(self.state, clock=self.clock)
        self.quota_alerts = Alerts(self.state, clock=self.clock)
        self.store.record(self.group, reading(at=NOW - 3 * HOUR, seven=40))
        return Dispatcher(cfg, self.gh, FakeWS(), FakeRunner(), log=self.logs.append,
                          notifier=notifier, quota_state=self.store,
                          quota_alerts=self.quota_alerts, clock=self.clock)

    def published(self):
        return [body for number, body in self.gh.comments if number == 99]

    def test_a_format_not_recognised_is_a_fix_of_the_parser_for_the_supervisor(self):
        d = self.make('en')
        self.store.fail(quota.AGY_GROUPS, quota.FAILED_FORMAT, 'manca il gruppo agy-gemini')
        self.clock.now += 60
        self.store.fail(quota.AGY_GROUPS, quota.FAILED_FORMAT, 'manca il gruppo agy-gemini')
        d._watch_quota()
        d._watch_quota()
        line = (f'; latest failed reading of the reader at {iso(NOW + 60)}, `format` (a format '
                'of the screen not recognised), attempts since the latest valid reading: 2; the '
                'follow-up is a fix of the parser (`devloop.agy_usage`), for the supervisor')
        (body,) = self.published()
        self.assertIn(f'`quota_stale`, reading too old: group `{self.group}`', body)
        self.assertIn(line, body)
        self.assertNotIn('manca il gruppo', body)  # the message stays in the state_dir
        (text,) = Box.sent
        fields = envelope_fields(text)
        self.assertEqual((fields['condition'], fields['event']), ('quota_stale', 'activation'))
        self.assertEqual(fields['unblock-by'], 'the supervisor')
        self.assertIn('fix the parser of the screen of agy', fields['unblock-action'])
        self.assertIn(line, text)

    def test_the_other_reasons_are_the_operators_and_the_reading_ends_the_episode(self):
        d = self.make('it')
        self.store.fail(quota.AGY_GROUPS, quota.FAILED_ABSENT, 'la CLI di agy non si trova')
        d._watch_quota()
        (body,) = self.published()
        self.assertIn(f"; ultima lettura fallita del lettore alle {iso(NOW)}, `absent` "
                      '(risultato assente: CLI assente, agy uscita prima o tempo massimo '
                      "superato), tentativi dall'ultima lettura valida: 1; il seguito è "
                      "dell'operatore: login, sessione o timer del lettore", body)
        fields = envelope_fields(Box.sent[0])
        self.assertEqual(fields['unblock-by'], "l'operatore")
        self.assertIn('verificare login, sessione e timer', fields['unblock-action'])
        # Another reason in the window: the episode takes it, without another alert or notice.
        for reason in (quota.FAILED_INPUT, quota.FAILED_STATE_DIR):
            self.clock.now += HOUR
            self.store.fail(quota.AGY_GROUPS, reason, 'x')
            d._watch_quota()
        self.assertEqual((len(self.published()), len(Box.sent)), (1, 1))
        # The first valid reading: one resolution of the same episode, nothing else.
        self.clock.now += 60
        self.store.record(self.group, reading(at=self.clock.now, seven=40))
        d._watch_quota()
        d._watch_quota()
        self.assertEqual(len(Box.sent), 2)
        fields = envelope_fields(Box.sent[1])
        self.assertEqual((fields['event'], fields['notice']),
                         ('resolution', f'quota_stale:-:{self.group}.{NOW}'))
        self.assertEqual(len(self.published()), 1)


class ConfigTests(unittest.TestCase):
    def data(self, **keys):
        return dict({k: v for k, v in CFG_DATA.items() if k != 'quota'}, **keys)

    def test_the_defaults(self):
        self.assertEqual(config.parse_config(self.data()).quota,
                         Thresholds(week_percent=80, short_percent=90, window_hours=24,
                                    max_age_hours=2))
        # The threshold of the shift of the grade (ADR 0010, D-D, Q10-7): 30% of the week left.
        self.assertEqual(config.parse_config(self.data()).quota.shift_percent, 30)

    def test_the_project_file_sets_the_threshold_of_the_shift(self):
        project = {'test_cmd': 'npm test', 'quota': {'shift_percent': 20}}
        cfg = config.parse_config(config.compose(CFG_DATA, project))
        self.assertEqual(cfg.quota, Thresholds(shift_percent=20))

    def test_the_project_file_and_the_overlay_set_them(self):
        project = {'test_cmd': 'npm test', 'quota': {'week_percent': 70, 'max_age_hours': 4}}
        overlay = {'quota': {'week_percent': 75, 'window_hours': 12}}
        cfg = config.parse_config(config.compose(CFG_DATA, project, overlay))
        self.assertEqual(cfg.quota, Thresholds(week_percent=75, window_hours=12,
                                               max_age_hours=4))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'project.toml'
            path.write_text('test_cmd = "npm test"\n[quota]\nshort_percent = 95\n')
            cfg = config.parse_config(config.compose(CFG_DATA, config.read_project_toml(path)))
        self.assertEqual(cfg.quota, Thresholds(short_percent=95))

    def test_a_wrong_value_stops_devloop(self):
        for bad in ({'bogus': 1}, {'week_percent': 0}, {'short_percent': 101},
                    {'week_percent': True}, {'window_hours': '24'},
                    {'max_age_hours': float('nan')}, {'shift_percent': 0},
                    {'shift_percent': 101}):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse_config(self.data(quota=bad))
        with self.assertRaises(config.ConfigError):
            config.parse_config(self.data(quota=[]))


if __name__ == '__main__':
    unittest.main()
