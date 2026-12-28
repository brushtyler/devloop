"""devloop: the alerts of the quota near its limit, exhausted or not read (ADR 0010, section 4.5,
Q10-4, #1093)."""

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devloop import agents, config, policy, quota, unavailability
from devloop.config import RunPolicy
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
        data = with_agent('claude')
        data['roles']['implementer'] = 'codex'
        data['roles']['reviewers'] = ['claude']
        cfg = dataclasses.replace(config.parse_config(data), run=RunPolicy(alert_issue=99))
        gh = LedgerGH()
        store = Store(self.state, clock=self.clock)
        store.record('claude', reading(five=95, seven=85))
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
        (body,) = [b for n, b in gh.comments if n == 99]
        self.assertIn('`quota_week`', body)
        self.assertIn('`quota_short`', body)
        self.notifier.notify.assert_not_called()


class ConfigTests(unittest.TestCase):
    def data(self, **keys):
        return dict({k: v for k, v in CFG_DATA.items() if k != 'quota'}, **keys)

    def test_the_defaults(self):
        self.assertEqual(config.parse_config(self.data()).quota,
                         Thresholds(week_percent=80, short_percent=90, window_hours=24,
                                    max_age_hours=2))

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
                    {'max_age_hours': float('nan')}, {'shift_percent': 30}):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse_config(self.data(quota=bad))
        with self.assertRaises(config.ConfigError):
            config.parse_config(self.data(quota=[]))


if __name__ == '__main__':
    unittest.main()
