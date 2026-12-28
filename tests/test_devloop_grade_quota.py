"""devloop: the quota left shifts the work grade (ADR 0010, sections 5.3, 5.4, 5.5, D-D, D-H,
Q10-7).

Only for the agents with a ``small`` grade in their scale: below ``shift_percent`` (30) of the
weekly window of their quota group left, with the reset more than 24 hours away, on a reading
not older than ``max_age_hours``, a ``normal`` work is done at ``small``. A reading absent or too
old, a ``large`` work, an exception of section 5.3 or an agent without scale keep the ordinary
grade. On a PR the decision of its first round stays for every later head, unless the grade
rises with the diff.
"""

import dataclasses
import tempfile
import time
import unittest

from devloop import config, grade, ledger, markdown, policy, quota
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.unavailability import iso
from helpers.devloop_fakes import SHA1
from test_devloop import CFG, IMPL, REV, finding, fixed, implemented, pr, raw_review
from test_devloop_grade import GradeGH
from test_devloop_grade_scale import (LARGE_DIFF, NORMAL_DIFF, SMALL_DIFF, ModelRunner, lite,
                                      with_scale)
from test_devloop_ledger import TreeWS

HOUR = 3600
DAY = 24 * HOUR
NOW = 1_800_000_000
THRESHOLDS = quota.Thresholds()


def reading(used, *, now=NOW, age=60, resets_in=3 * DAY, window='seven_day'):
    """A stored reading of a group (``quota.Store.get``): ``used`` percent of ``window``."""
    win = {}
    if used is not None:
        win['used_percent'] = used
    if resets_in is not None:
        win['resets_at'] = iso(now + resets_in)
    return {'read_at': iso(now - age), 'windows': {window: win}}


def shift(group, used=80, now=NOW):
    """The quota reason of ``group`` with ``used`` percent of its week used."""
    return grade.quota_reason(group, quota.low_week(reading(used, now=now), THRESHOLDS, now))


def changes(lines, path='x.py'):
    return [{'path': path, 'links': []}], [(path, lines, 0)]


class LowWeekTests(unittest.TestCase):
    """D-D: the threshold, the reset and the validity of the reading."""

    def test_below_the_threshold_with_the_reset_far(self):
        detail = quota.low_week(reading(75.5), THRESHOLDS, NOW)
        self.assertEqual(detail, {'window': 'seven_day', 'used_percent': 75.5,
                                  'left_percent': 24.5, 'resets_at': iso(NOW + 3 * DAY),
                                  'read_at': iso(NOW - 60), 'threshold': 30})

    def test_the_thresholds(self):
        for used, low in ((69.99, False), (70, False), (70.01, True), (100, True), (0, False)):
            with self.subTest(used=used):
                self.assertEqual(quota.low_week(reading(used), THRESHOLDS, NOW) is not None, low)
        # The threshold of the project.
        self.assertIsNone(quota.low_week(reading(75), quota.Thresholds(shift_percent=20), NOW))
        self.assertIsNotNone(quota.low_week(reading(85), quota.Thresholds(shift_percent=20),
                                            NOW))

    def test_the_reset_must_be_more_than_a_day_away(self):
        for resets_in, low in ((DAY, False), (DAY - 1, False), (DAY + 1, True), (-HOUR, False),
                               (None, False)):
            with self.subTest(resets_in=resets_in):
                self.assertEqual(quota.low_week(reading(90, resets_in=resets_in), THRESHOLDS,
                                                NOW) is not None, low)

    def test_a_reading_absent_old_or_partial_shifts_nothing(self):
        for value in (None, {}, {'read_at': 'x', 'windows': {}},
                      reading(90, age=2 * HOUR + 1),  # older than max_age_hours
                      reading(90, age=-HOUR),  # from the future
                      reading(None),  # no use
                      reading(90, window='five_hour')):  # only the short window
            with self.subTest(value=value):
                self.assertIsNone(quota.low_week(value, THRESHOLDS, NOW))
        # The age of the project.
        self.assertIsNotNone(quota.low_week(reading(90, age=3 * HOUR),
                                            quota.Thresholds(max_age_hours=4), NOW))


class PrecedenceTests(unittest.TestCase):
    """D-H and section 5.3: which work shifts, for which agent."""

    def setUp(self):
        agent = CFG.agent(REV)
        self.group = config.quota_group_of(agent)
        self.assertTrue(self.group)
        self.scaled = dataclasses.replace(agent, grades=(('small', lite(agent, 'lite')),))
        self.plain = agent

    def pr_record(self, lines, **kwargs):
        changed, numstat = changes(lines)
        return grade.pr_grade(changes=changed, numstat=numstat, **kwargs).to_record()

    def test_a_normal_pr_is_small_for_the_scaled_agents_of_the_group(self):
        record = self.pr_record(100, quota=[shift(self.group)])
        # The grade of the PR does not change; the reason is recorded.
        self.assertEqual((record['grade'], record['source']), ('normal', 'diff'))
        self.assertEqual(grade.quota_reasons(record), [shift(self.group)])
        self.assertEqual(grade.agent_grade(record, self.scaled), 'small')
        self.assertEqual(self.scaled.at_grade(record).model, self.scaled.at_grade('small').model)
        # Without a scale the agent works at normal: the configured profile.
        self.assertEqual(grade.agent_grade(record, self.plain), 'normal')
        self.assertIs(self.plain.at_grade(record), self.plain)
        # Another group: normal.
        other = self.pr_record(100, quota=[shift('another-group')])
        self.assertEqual(grade.agent_grade(other, self.scaled), 'normal')
        self.assertIs(self.scaled.at_grade(other), self.scaled)

    def test_large_and_small_do_not_move(self):
        large = self.pr_record(500, quota=[shift(self.group)])
        self.assertEqual(grade.quota_reasons(large), [])
        self.assertEqual(grade.agent_grade(large, self.scaled), 'large')
        small = self.pr_record(5, quota=[shift(self.group)])
        self.assertEqual(grade.quota_reasons(small), [])
        self.assertEqual(grade.agent_grade(small, self.scaled), 'small')
        # A label grade:large stays large too.
        labelled = self.pr_record(100, labels=['grade:large'],
                                  labeled_events=[('grade:large', 'brushtyler', 'x')],
                                  admitters={'brushtyler'}, quota=[shift(self.group)])
        self.assertEqual(grade.agent_grade(labelled, self.scaled), 'large')

    def test_the_exceptions_of_section_5_3_prevail(self):
        merge = CFG.merge
        operator_only = next(iter(merge.operator_only_paths)).strip('/') + '/x.md'
        cases = {
            'review_level': dict(level=2),
            'security_review': dict(reviews=[{'round': 1, 'blocking_findings': [
                {'id': 'R1-1', 'security': True}]}]),
            'security_preflight': dict(preflight={'security': True}),
            'trust_policy': dict(preflight={'trust_policy': 'touched'}),
        }
        for name, kwargs in cases.items():
            with self.subTest(exception=name):
                record = self.pr_record(100, quota=[shift(self.group)], **kwargs)
                self.assertEqual(record['grade'], 'normal')
                self.assertEqual(grade.quota_reasons(record), [])
                self.assertEqual(grade.agent_grade(record, self.scaled), 'normal')
        changed = [{'path': operator_only, 'links': []}]
        record = grade.pr_grade(changes=changed, numstat=[(operator_only, 100, 0)],
                                merge_policy=merge, quota=[shift(self.group)]).to_record()
        self.assertEqual(grade.agent_grade(record, self.scaled), 'normal')
        # On an issue too.
        issue = grade.issue_grade(default_level=2, quota=[shift(self.group)]).to_record()
        self.assertEqual(grade.agent_grade(issue, self.scaled), 'normal')

    def test_the_previous_grade_keeps_the_shift_while_normal(self):
        # The diff shrank to small; the acquired normal is the floor, and the shift stays.
        record = self.pr_record(5, previous_grade='normal', quota=[shift(self.group)])
        self.assertEqual(record['grade'], 'normal')
        self.assertEqual(grade.agent_grade(record, self.scaled), 'small')

    def test_the_issue_of_the_implementer(self):
        issue = grade.issue_grade(quota=[shift(self.group)]).to_record()
        self.assertEqual((issue['grade'], issue['source']), ('normal', 'default'))
        own = grade.agent_record(issue, self.scaled)
        self.assertEqual((own['grade'], own['source']), ('small', 'quota'))
        self.assertTrue(grade.valid_record(own))
        self.assertIs(grade.agent_record(issue, self.plain), issue)
        preflight = grade.issue_grade(preflight={'grade': 'large'},
                                      quota=[shift(self.group)]).to_record()
        self.assertEqual(grade.agent_grade(preflight, self.scaled), 'large')

    def test_the_record_of_the_agent_keeps_the_reason_of_its_group(self):
        record = self.pr_record(100, quota=[shift('another-group'), shift(self.group)])
        own = grade.agent_record(record, self.scaled)
        self.assertEqual((own['grade'], own['source']), ('small', 'quota'))
        self.assertEqual(grade.quota_reasons(own), [shift(self.group)])
        self.assertEqual(own['reasons'][0]['kind'], 'diff')
        text = grade.describe_record(own, 'English')
        self.assertIn('`small` (source `quota`', text)
        self.assertIn(f'quota of `{self.group}`: 20% of the weekly window left, below 30%', text)
        self.assertIn(f'quota di `{self.group}`: 20% rimasto della finestra settimanale',
                      grade.describe_record(own, 'Italian'))

    def test_the_recorded_quota_of_a_pr(self):
        # From the receipts, in ``DispatcherTests``; from the fix and sync records here.
        record = self.pr_record(100, quota=[shift(self.group)])
        self.assertEqual(grade.recorded_quota([{'grade': record}]), [shift(self.group)])
        self.assertEqual(grade.recorded_quota([{'grade': self.pr_record(100)}]), [])
        self.assertEqual(grade.recorded_quota([{'grade': {'grade': 'bogus'}}, None]), [])


class DispatcherTests(unittest.TestCase):
    """The decision at the first round, kept between the heads, and recorded."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = quota.Store(tmp.name)
        agent = CFG.agent(REV)
        self.group = config.quota_group_of(agent)
        self.small = lite(agent, 'lite')
        self.cfg = with_scale(CFG, REV, small=self.small)
        self.gh = GradeGH()
        self.ws = TreeWS(head=SHA1)
        self.ws.diff = NORMAL_DIFF

    def low(self, used=80, group=None, **kwargs):
        now = time.time()
        self.store.record(group or self.group, reading(used, now=now, **kwargs))

    def make(self, runner=None, cfg=None, **kwargs):
        return Dispatcher(cfg or self.cfg, self.gh, self.ws, runner or ModelRunner(),
                          log=lambda m: None, quota_state=self.store, **kwargs)

    def review(self, cfg=None, reviews=(), head=None, verdict='approve'):
        runner = ModelRunner(raw_review(verdict, [finding()] if verdict != 'approve' else []))
        self.gh.labels[100] = {'agent:review'}
        d = self.make(runner, cfg)
        d._do_review(pr(head=head or SHA1, reviews=list(reviews)))
        (used,) = runner.agents
        records = [m for _, b in self.gh.comments if (m := markdown.read_marker(b, 'review'))]
        return used, records[-1], d

    def test_the_reviewer_reviews_a_normal_pr_at_small(self):
        self.low()
        used, review, d = self.review()
        self.assertEqual((used.model, used.grade), (self.small.model, 'small'))
        # The receipt records the grade of the PR with the reason, and binds the profile.
        recorded = grade.receipt_grade(review['receipt'])
        self.assertEqual((recorded['grade'], recorded['source']), ('normal', 'diff'))
        (reason,) = grade.quota_reasons(recorded)
        self.assertEqual((reason['group'], reason['threshold']), (self.group, 30))
        self.assertEqual(review['receipt']['profiles'][0]['model'], self.small.model)
        self.assertIn(f'quota of `{self.group}`',
                      policy.describe(review['receipt'], 'English'))
        # The approval holds for the receipt of the promotion, even with the quota back.
        self.low(used=10)
        self.assertEqual(policy.differences(review['receipt'],
                                            d._receipt(pr(head=SHA1, reviews=[review]))), [])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_the_ordinary_grade_without_a_valid_reading_or_a_scale(self):
        cases = {
            'absent': (lambda: None, self.cfg),
            'stale': (lambda: self.low(age=3 * HOUR), self.cfg),
            'enough left': (lambda: self.low(used=50), self.cfg),
            'reset near': (lambda: self.low(resets_in=12 * HOUR), self.cfg),
            'another group': (lambda: self.low(group='another-group'), self.cfg),
            'no scale': (lambda: self.low(), CFG),
        }
        for name, (prepare, cfg) in cases.items():
            with self.subTest(case=name):
                self.setUp()
                prepare()
                used, review, _ = self.review(cfg=cfg)
                self.assertEqual(used.model, CFG.agent(REV).model)
                self.assertEqual(grade.quota_reasons(grade.receipt_grade(review['receipt'])),
                                 [])
        # Without the state of the readings nothing shifts.
        self.setUp()
        runner = ModelRunner(raw_review('approve'))
        self.gh.labels[100] = {'agent:review'}
        Dispatcher(self.cfg, self.gh, self.ws, runner, log=lambda m: None)._do_review(
            pr(head=SHA1))
        self.assertEqual(runner.agents[0].model, CFG.agent(REV).model)

    def test_large_is_not_shifted(self):
        self.low()
        self.ws.diff = LARGE_DIFF
        used, review, _ = self.review()
        self.assertEqual(used.model, CFG.agent(REV).model)
        self.assertEqual(grade.receipt_grade(review['receipt'])['grade'], 'large')

    def test_the_decision_of_the_first_round_stays_between_the_heads(self):
        self.low()
        _, first, d = self.review(verdict='request_changes')
        # The quota is back: a new head keeps the decision of the first round.
        self.low(used=10)
        receipt = d._receipt(pr(head=SHA1, reviews=[first]))
        self.assertEqual(grade.quota_reasons(grade.receipt_grade(receipt)),
                         grade.quota_reasons(grade.receipt_grade(first['receipt'])))
        self.assertEqual(receipt['profiles'], first['receipt']['profiles'])
        self.assertEqual(policy.differences(first['receipt'], receipt), [])
        # The diff grows: the grade rises to large and the shift no longer applies.
        self.ws.diff = LARGE_DIFF
        grown = d._receipt(pr(head=SHA1, reviews=[first]))
        self.assertEqual(grade.receipt_grade(grown)['grade'], 'large')
        self.assertEqual(grown['profiles'][0]['model'], CFG.agent(REV).model)
        self.assertEqual(policy.differences(first['receipt'], grown), ['profiles'])

    def test_a_reading_after_the_first_round_shifts_nothing(self):
        _, first, d = self.review(verdict='request_changes')
        self.assertEqual(grade.quota_reasons(grade.receipt_grade(first['receipt'])), [])
        self.low()
        receipt = d._receipt(pr(head=SHA1, reviews=[first]))
        self.assertEqual(grade.quota_reasons(grade.receipt_grade(receipt)), [])
        self.assertEqual(receipt['profiles'], first['receipt']['profiles'])
        # A record of before Q10-7 (without a grade) is a first round already decided too.
        legacy = dict(first, receipt=dict(first['receipt'], reasons=[]))
        receipt = d._receipt(pr(head=SHA1, reviews=[legacy]))
        self.assertEqual(grade.quota_reasons(grade.receipt_grade(receipt)), [])

    def test_the_turn_records_the_grade_of_the_agent(self):
        self.low()
        led = Ledger(self.gh, language='English')
        runner = ModelRunner(raw_review('approve'))
        self.gh.labels[100] = {'agent:review'}
        self.make(runner, ledger=led)._do_review(pr(head=SHA1))
        collected = ledger.collect(self.gh.pr_comments(100), signed=lambda login: True)
        (turn,) = [t for t in collected['turns'] if t['kind'] == 'review']
        self.assertEqual((turn['grade']['grade'], turn['grade']['source']), ('small', 'quota'))
        self.assertEqual([r['group'] for r in grade.quota_reasons(turn['grade'])], [self.group])

    def test_the_fixer_fixes_at_small_with_the_decision_of_the_first_round(self):
        agent = CFG.agent(IMPL)
        group = config.quota_group_of(agent)
        small = lite(agent, 'lite')
        cfg = with_scale(self.cfg, IMPL, small=small)
        self.low(group=group)
        _, first, _ = self.review(cfg=cfg, verdict='request_changes')
        self.low(group=group, used=10)  # back: the first decision stays
        runner = ModelRunner(fixed())
        self.gh.labels[100] = {'agent:changes'}
        self.make(runner, cfg)._do_fix(pr(head=SHA1, labels={'agent:changes'},
                                          reviews=[first]))
        (used,) = runner.agents
        self.assertEqual((used.model, used.grade), (small.model, 'small'))
        fix = next(m for _, b in reversed(self.gh.comments)
                   if (m := markdown.read_marker(b, 'fix')))
        # The fix marker keeps the grade of the PR, with the reason, for the later heads.
        self.assertEqual(fix['grade']['grade'], 'normal')
        self.assertEqual([r['group'] for r in grade.quota_reasons(fix['grade'])], [group])

    def test_the_implementer_works_a_normal_issue_at_small(self):
        # Without a readiness check the issue is normal (default).
        agent = CFG.agent(IMPL)
        group = config.quota_group_of(agent)
        small = lite(agent, 'lite')
        cfg = with_scale(CFG, IMPL, small=small)
        self.low(group=group)
        self.gh.labels[7] = {'agent:ready'}
        self.gh.issue_authors[7] = 'brushtyler'
        self.gh.issue_labeled[7] = [('agent:ready', 'brushtyler', '2026-12-01T10:00:00Z')]
        runner = ModelRunner(implemented())
        Dispatcher(cfg, self.gh, TreeWS(), runner, log=lambda m: None,
                   quota_state=self.store)._do_implement(7)
        (used,) = runner.agents
        self.assertEqual((used.model, used.grade), (small.model, 'small'))
        meta = markdown.read_marker(self.gh.created[0]['body'], 'pr')
        self.assertEqual((meta['grade']['grade'], meta['grade']['source']), ('small', 'quota'))
        self.assertEqual(meta['profile']['model'], small.model)


if __name__ == '__main__':
    unittest.main()
