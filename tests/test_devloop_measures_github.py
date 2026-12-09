"""devloop: the temporary measures devloop reads on GitHub (#845, following #838), with the fakes of
the merge, of the rounds granted and of the capacity limits.

A PR in ``agent:merge-hold``, a temporary capacity limit in force and a review round granted to an
open PR show among the measures in force of ``devloop status`` and of the summary of ``[report]
issue``, with the why, the start and the end their own record gives, or "to complete". They leave
the list with their own events: the release of the hold, the end of the limit, the closing of the
PR. The registry completes them, and grants or revokes nothing.
"""

import calendar
import dataclasses
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import devloop.__main__ as cli
from devloop import github_measures, markdown, measures, report
from devloop.config import ReportPolicy
from devloop.github import GitHubError
from devloop.measures import MeasureError, Registry
from devloop.watch import Trust

import test_devloop_capacity as capacity
import test_devloop_grant_round as rounds
import test_devloop_merge as merge
from test_devloop_report import ReportGH, TRUST, Clock
from test_devloop_report import DISPATCHER as DISPATCHER_LOGIN



def epoch(stamp):
    return calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))


def ambient(cfg):
    """The trust of the fakes of the dispatcher: its records with the ambient (trusted) login."""
    return Trust(cfg.trusted_users, {}, cfg.labels.ready)


class StateCase(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        self.registry = Registry(self.state)

    def shown(self, cfg, gh, now):
        """The measures as ``devloop status`` and the summary show them, with those of GitHub."""
        observed = github_measures.read(cfg, gh, ambient(cfg), now)
        found = measures.active(cfg, self.state, observed=observed)
        return (found, measures.status_lines(found, now),
                measures.markdown(found, cfg.language, now))


class HoldTests(merge.Case, StateCase):
    def setUp(self):
        StateCase.setUp(self)

    def test_a_hold_is_shown_until_its_release(self):
        # Acceptance: an agent:merge-hold in force shows, with the why of its command; its
        # inverse command takes it out of the list.
        d = self.make(merge.AUTO)
        self.gh.say(merge.SUPERVISOR_LOGIN,
                    merge.header() + '/devloop hold aspetto la decisione su #182')
        d.tick()
        self.assertIn(merge.HOLD, self.gh.labels[100])
        for comment in self.gh.thread:  # the time GitHub gives the comments
            comment.setdefault('created_at', '2026-12-03T10:00:00Z')
        (found,), (line,), table = self.shown(merge.AUTO, self.gh, 0)
        self.assertEqual((found.key, found.by, found.reason, found.until, found.in_force),
                         ('merge-hold:100', merge.SUPERVISOR_LOGIN,
                          'aspetto la decisione su #182', None, True))
        self.assertTrue(line.startswith(
            'measure merge-hold:100: the merge, the new reviews and the fixes of PR #100 held '
            '(/devloop hold), since '
            f'2026-12-03T10:00Z by {merge.SUPERVISOR_LOGIN}; why: aspetto la decisione su #182; '
            'until: to complete; removed with: /devloop release on PR #100, or removing its '
            'label; complete it with devloop measure add merge-hold:100'), line)
        self.assertIn('| il merge, le nuove review e le correzioni della PR #100 trattenuti '
                      '(`/devloop hold`) | 2026-12-03T10:00Z '
                      '| aspetto la decisione su #182 | *da completare* '
                      '| `/devloop release` sulla PR #100, o togliendo la sua label |', table)
        # The registry completes its end; the why of the command stays.
        self.registry.add('merge-hold:100', reason='altro', until='fino al merge di #182')
        (found,), _, _ = self.shown(merge.AUTO, self.gh, 0)
        self.assertEqual((found.reason, found.until, found.registered),
                         ('aspetto la decisione su #182', 'fino al merge di #182', True))
        # Released: no longer on GitHub; its record says so until it is closed.
        self.gh.say(merge.SUPERVISOR_LOGIN, merge.header() + '/devloop release')
        d.tick()
        self.assertNotIn(merge.HOLD, self.gh.labels[100])
        (found,), (line,), _ = self.shown(merge.AUTO, self.gh, 0)
        self.assertIs(found.in_force, False)
        self.assertIn('no longer in force: close the record with devloop measure close '
                      'merge-hold:100', line)
        self.registry.close('merge-hold:100')
        self.assertEqual(self.shown(merge.AUTO, self.gh, 0)[0], [])

    def test_a_label_added_by_hand_is_to_complete_never_invented(self):
        self.make(merge.AUTO)
        self.gh.labels[100].add(merge.HOLD)
        (found,), (line,), table = self.shown(merge.AUTO, self.gh, 0)
        self.assertEqual((found.key, found.since, found.by, found.reason, found.until),
                         ('merge-hold:100', None, '', None, None))
        self.assertIn('since unknown; why: to complete; until: to complete', line)
        self.assertIn('| — | *da completare* | *da completare* |', table)
        # Removing the label takes it out of the list.
        self.gh.labels[100].discard(merge.HOLD)
        self.assertEqual(self.shown(merge.AUTO, self.gh, 0)[0], [])

    def test_a_record_of_someone_else_does_not_count(self):
        self.make(merge.AUTO)
        self.gh.labels[100].add(merge.HOLD)
        self.gh.say('someone-else', markdown.publishable(
            'x', 'hold', {'event': 'hold', 'by': 'x', 'reason': 'inventato', 'comment': 1}))
        (found,), _, _ = self.shown(merge.AUTO, self.gh, 0)
        self.assertIsNone(found.reason)


class RoundTests(rounds.GrantCase, StateCase):
    def setUp(self):
        StateCase.setUp(self)

    def test_a_round_granted_is_shown_while_the_pr_is_open(self):
        # Acceptance: a round granted shows, also once used, until the PR is closed.
        d = self.make()
        self.assertEqual(self.at_limit(d, rounds.ci_round())['class'], 'round_grantable')
        self.gh.command(100, '/devloop grant-round ' + rounds.REASON)
        self.tick(d)
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'granted')
        (found,), (line,), table = self.shown(rounds.ON, self.gh, 0)
        reason = ' '.join(rounds.REASON.split())
        self.assertEqual((found.key, found.by, found.reason, found.until, found.in_force),
                         ('grant-round:100.1', rounds.SUPERVISOR_LOGIN, reason, None, True))
        self.assertIn('measure grant-round:100.1: one more review round granted to PR #100 '
                      '(grant-round 1)', line)
        self.assertIn('removed with: it leaves the list when PR #100 is closed', line)
        self.assertIn(f'| un round di review in più concesso alla PR #100 (grant-round 1) | — '
                      f'| {reason} | *da completare* '
                      "| esce dall'elenco alla chiusura della PR #100 |", table)
        # Closed: out of the list.
        self.gh.has_pr = False
        self.assertEqual(self.shown(rounds.ON, self.gh, 0)[0], [])

    def test_a_refused_grant_is_not_shown(self):
        d = self.make()
        self.at_limit(d, rounds.ci_round())
        self.gh.command(100, '/devloop grant-round')
        self.tick(d)
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'refused')
        self.assertEqual(self.shown(rounds.ON, self.gh, 0)[0], [])


class CapacityTests(capacity.CapacityCase, StateCase):
    def setUp(self):
        StateCase.setUp(self)

    def grant(self, d, text='/devloop capacity max_open_prs 4 6h '):
        self.command(text + capacity.REASON)
        self.planned(d)
        for comment in self.gh.threads[capacity.ISSUE]:
            comment.setdefault('created_at', '2026-11-19T09:31:00Z')

    def test_a_limit_in_force_is_shown_until_its_end(self):
        # Acceptance: a capacity key in force shows, with the why and the end of its grant.
        d = self.make()
        self.grant(d)
        (found,), (line,), table = self.shown(capacity.ON, self.gh, self.now)
        reason = ' '.join(capacity.REASON.split())
        self.assertEqual((found.key, found.since, found.by, found.reason, found.until,
                          found.value, found.registered),
                         ('capacity:max_open_prs', epoch('2026-11-19T09:31:00Z'),
                          capacity.SUPERVISOR_LOGIN, reason, '2026-11-19T15:30:00Z', 4, False))
        self.assertTrue(line.startswith(
            'measure capacity:max_open_prs: the temporary capacity limit max_open_prs = 4 '
            '(/devloop capacity), since 2026-11-19T09:31Z'), line)
        self.assertIn('until: 2026-11-19T15:30:00Z; removed with: it ends by itself at its '
                      'end', line)
        self.assertNotIn('complete it', line)
        self.assertIn('| il limite temporaneo di capacità `max_open_prs` = 4 (`/devloop '
                      f'capacity`) | 2026-11-19T09:31Z | {reason} | 2026-11-19T15:30:00Z | '
                      'finisce da sé alla sua fine;', table)
        # The registry grants and revokes nothing: the tick plans with the grant alone.
        self.registry.add('capacity:max_open_prs', reason='altro', until='2026-11-19')
        self.assertEqual(self.planned(d).max_open_prs, 4)
        (found,), _, _ = self.shown(capacity.ON, self.gh, self.now)
        self.assertEqual((found.reason, found.until), (reason, '2026-11-19T15:30:00Z'))
        self.registry.close('capacity:max_open_prs')
        # Past its end: no longer in force, out of the list, as for the tick.
        self.now += 6 * 3600
        self.assertEqual(self.planned(d).max_open_prs, 2)
        self.assertEqual(self.shown(capacity.ON, self.gh, self.now)[0], [])

    def test_only_the_grants_a_tick_plans_with(self):
        d = self.make()
        self.grant(d, '/devloop capacity max_open_prs 5 20h ')
        self.grant(d, '/devloop capacity max_open_prs 3 1h ')
        (found,), _, _ = self.shown(capacity.ON, self.gh, self.now)
        self.assertEqual((found.key, found.value), ('capacity:max_open_prs', 3))
        # The delegation turned off revokes it: out of the list too.
        self.assertEqual(self.shown(capacity.OFF, self.gh, self.now)[0], [])
        # A refused command shows nothing.
        self.grant(d, '/devloop capacity max_parallel_actions 3 1h ')
        self.assertEqual([m.key for m in self.shown(capacity.ON, self.gh, self.now)[0]],
                         ['capacity:max_open_prs'])


class RegistryTests(StateCase):
    def test_the_keys_read_on_github(self):
        record, created = self.registry.add('merge-hold:12', reason='GHSA', until='2026-12-31')
        self.assertTrue(created)
        self.registry.add('grant-round:12.1', until='fino al merge di #12')
        self.registry.add('capacity:max_open_prs', until='2026-12-31')
        for key in ('merge-hold:x', 'grant-round:12', 'capacity:Max'):
            with self.subTest(key=key), self.assertRaises(MeasureError):
                self.registry.add(key, reason='x')
        with self.assertRaises(MeasureError):
            self.registry.add('merge-hold:12', what='altro')
        # GitHub not read: their state is not known, and they are reminded until closed.
        found = measures.active(merge.CFG, self.state)
        self.assertEqual({m.key: m.in_force for m in found},
                         {'merge-hold:12': None, 'grant-round:12.1': None,
                          'capacity:max_open_prs': None})
        self.assertEqual([m.what_text() for m in found if m.key == 'capacity:max_open_prs'],
                         ['the temporary capacity limit max_open_prs (/devloop capacity)'])

    def test_a_family_that_cannot_be_read_is_not_known(self):
        self.registry.add('merge-hold:12', reason='GHSA')

        class Broken(merge.MergeGH):
            def open_prs(self):
                raise GitHubError('gh pr list: HTTP 502')
        lines = []
        observed = github_measures.read(merge.AUTO, Broken(), ambient(merge.AUTO), 0,
                                        log=lines.append)
        self.assertEqual(observed, ({}, {'capacity', 'merge-budget'}))
        self.assertIn('the holds and the rounds granted on the open PRs cannot be read', lines[0])
        (found,) = measures.active(merge.AUTO, self.state, observed=observed)
        self.assertIsNone(found.in_force)


class SummaryTests(StateCase):
    def test_the_summary_shows_the_measures_of_github(self):
        # Acceptance: in the summary of [report] issue too.
        cfg = dataclasses.replace(merge.CFG, report=ReportPolicy(issue=900))
        clock = Clock('2026-12-03T10:00:00Z')
        gh = ReportGH(clock)
        gh.opened = [{'number': 12, 'labels': [{'name': cfg.labels.merge_hold}]}]
        gh.add(12, DISPATCHER_LOGIN, markdown.publishable(
            'held', 'hold', {'event': 'hold', 'by': 'alice', 'reason': 'GHSA', 'comment': 1}),
            '2026-12-03T09:00:00Z')
        publisher = report.build(cfg, gh, TRUST, self.state, log=lambda line: None)
        publisher._clock = clock
        publisher.publish()
        self.assertIn('| il merge, le nuove review e le correzioni della PR #12 trattenuti '
                      '(`/devloop hold`) | 2026-12-03T09:00Z '
                      '| GHSA | *da completare* |', gh.body)

    def test_the_summary_shows_an_extension_of_merge_budget_until_its_expiry(self):
        # #941, acceptance 4: an extension granted on a day before is in the summary of the
        # days after, with its value and its end, until its expiry.
        # The summary reads the measures at the current time: the grant is of yesterday.
        cfg = dataclasses.replace(merge.CFG, report=ReportPolicy(issue=900))
        now = time.time()
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 86400))
        until = time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(now + 2 * 86400))
        clock = Clock(time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)))
        gh = ReportGH(clock)
        gh.add(900, DISPATCHER_LOGIN, markdown.render_supervision(
            {'command': 'merge-budget', 'by': 'brushtyler', 'comment': 4242, 'outcome': 'granted',
             'reason': 'Molte PR.', 'value': 2, 'day': since[:10], 'since': since,
             'until': until, 'cap': 12}, 'testo'), since)
        publisher = report.build(cfg, gh, TRUST, self.state, log=lambda line: None)
        publisher._clock = clock
        publisher.publish()
        self.assertIn("| un'estensione del tetto giornaliero dei merge delegati +2 (`/devloop "
                      f'merge-budget`) | {since[:16]}Z | Molte PR. | {until} | finisce da sé '
                      'alla sua scadenza, senza riavvio |', gh.body)
        # At its expiry it is no longer in force: out of the list.
        observed = github_measures.read(cfg, gh, TRUST, now + 3 * 86400)
        self.assertEqual(observed[0], {})
        self.assertIn('merge-budget', observed[1])

    def test_github_that_fails_leaves_the_measures_of_the_state_dir(self):
        cfg = dataclasses.replace(merge.CFG, report=ReportPolicy(issue=900))
        self.registry.add('pin-auto', what='[pin] auto = false', reason='GHSA')
        gh = ReportGH(Clock('2026-12-03T10:00:00Z'))
        lines = []
        with mock.patch.object(github_measures, 'read', side_effect=RuntimeError('boom')):
            report.build(cfg, gh, TRUST, self.state, log=lines.append).publish()
        self.assertIn('| [pin] auto = false |', gh.body)
        self.assertTrue(any('the measures on GitHub are not shown' in line for line in lines))


class StatusTests(merge.Case, StateCase):
    def setUp(self):
        StateCase.setUp(self)

    def test_status_reads_github(self):
        # Acceptance: in devloop status, which reads GitHub with the client of the dispatcher.
        d = self.make(merge.AUTO)
        self.gh.labels[100].add(merge.HOLD)
        lines = []
        with mock.patch.object(cli, 'build', return_value=(merge.AUTO, self.state, d)), \
                mock.patch.object(cli, 'log', lines.append):
            cli.main(['status'])
        (line,) = [line for line in lines if line.startswith('measure ')]
        self.assertTrue(line.startswith(
            'measure merge-hold:100: the merge, the new reviews and the fixes of PR #100 held'))
        # Without the client, only those of the state_dir.
        self.assertEqual(cli.measure_lines(merge.AUTO, self.state, now=0), [])


if __name__ == '__main__':
    unittest.main()
