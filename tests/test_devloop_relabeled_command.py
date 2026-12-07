"""devloop: a command that answers an escalation to the operator is never lost when its labels
change before the tick (#915, approved by the operator on the issue, point 3).

A ``/devloop grant-round``, ``decide``, ``accept-defaults`` or ``retry`` of an admitted identity,
written after the escalation it answers, applies even if ``agent:needs-operator`` was already
removed and the label of the step set again when the dispatcher reads it, as long as the head of
the PR (or the text of the issue) is still the escalation's and no other command closed it; every
other check stays. Otherwise devloop does not apply it and answers why.
"""

import dataclasses
import unittest
from pathlib import Path

import doc_contracts
from devloop import markdown
from devloop.dispatcher import Dispatcher
from devloop.planning import Snapshot, plan
from test_devloop import REV, SHA2, raw_review
from test_devloop_ci_infrastructure import InfraGH, check
from test_devloop_grant_round import OFF, REASON, TRUSTED, GrantCase, ci_round
from test_devloop_preflight import checked, gap
from test_devloop_supervision import (AUTO, HUMAN, READY, REVIEW, STRICT, Case, Identities,
                                      StepRunner, SupWS, crash)

PREFLIGHT_STRICT = dataclasses.replace(STRICT, preflight=REV)
DECISION = '/devloop decide Formato: YAML invece di JSON.'
GUIDE = Path(__file__).resolve().parent.parent / 'docs' / 'devloop' / 'guide.md'


class PullRequestTests(GrantCase):
    """A PR in ``round_limit``: ``agent:needs-operator`` removed and ``agent:review`` added
    together with the command, before the tick."""

    def escalate(self, d):
        record = self.at_limit(d, ci_round())
        self.assertEqual((record['class'], record['to']), ('round_limit', 'operator'))
        self.assertEqual(self.gh.labels[100], {HUMAN})

    def relabel(self):
        """What the escalation used to suggest along with the command."""
        self.gh.labels[100] = {REVIEW}

    def test_a_grant_round_with_the_labels_changed_is_granted(self):
        d = self.make(OFF)
        self.escalate(d)
        self.gh.command(100, '/devloop grant-round ' + REASON, login=TRUSTED)
        self.relabel()
        # The command is the PR's only action of the tick: no review, no new round_limit.
        self.assertEqual(self.tick(d), [('supervise', 100)])
        decision = self.decisions(100)[-1]
        self.assertEqual({k: decision.get(k) for k in ('command', 'by', 'outcome', 'granted')},
                         {'command': 'grant-round', 'by': TRUSTED, 'outcome': 'granted',
                          'granted': 1})
        self.assertEqual(self.gh.labels[100], {REVIEW})
        # The round granted holds: the PR is no longer at its limit.
        p = self.snapshot_pr(d)
        self.assertEqual(p.operator_rounds, 1)
        self.assertNotIn('round_limit', [a.kind for a in plan(d.snapshot(), d.cfg)])
        # Applied once.
        self.assertNotIn(('supervise', 100), self.tick(d))
        self.assertEqual(len(self.decisions(100)), 1)

    def test_a_grant_round_on_a_moved_head_is_answered(self):
        d = self.make(OFF)
        self.escalate(d)
        self.gh.command(100, '/devloop grant-round ' + REASON, login=TRUSTED)
        self.relabel()
        self.gh.head = SHA2
        self.assertEqual(self.tick(d), [('supervise', 100)])
        decision = self.decisions(100)[-1]
        self.assertEqual((decision['outcome'], decision['comment']),
                         ('refused', self.gh.threads[100][-2]['id']))
        body = self.gh.threads[100][-1]['body']
        self.assertIn('il head della PR è cambiato', body)
        # The answer says where the PR is: the labels set by hand stay.
        self.assertIn('resta in `agent:review`', body)
        self.assertNotIn('resta in `agent:needs-operator`', body)
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(d.ledger.journal.operator_grants(), [])
        # Answered once: the PR goes on from its labels.
        self.assertNotIn(('supervise', 100), self.tick(d))
        self.assertEqual(len(self.decisions(100)), 1)

    def test_a_grant_round_on_an_escalation_already_closed_is_answered(self):
        d = self.make(OFF)
        self.escalate(d)
        self.gh.command(100, '/devloop grant-round ' + REASON, login=TRUSTED)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'granted')
        # A second one, written once the first closed the escalation.
        self.gh.command(100, '/devloop grant-round ancora uno', login=TRUSTED)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        decision = self.decisions(100)[-1]
        self.assertEqual((decision['outcome'], decision['comment']),
                         ('refused', self.gh.threads[100][-2]['id']))
        body = self.gh.threads[100][-1]['body']
        self.assertIn('è già chiusa', body)
        self.assertEqual(self.snapshot_pr(d).operator_rounds, 1)
        self.assertEqual(len(d.ledger.journal.operator_grants()), 1)
        self.assertNotIn(('supervise', 100), self.tick(d))

    def test_a_command_before_the_escalation_is_no_answer_to_it(self):
        d = self.make(OFF)
        self.gh.command(100, '/devloop grant-round ' + REASON, login=TRUSTED)
        self.escalate(d)
        self.relabel()
        self.assertNotIn(('supervise', 100), self.tick(d))
        self.assertEqual(self.decisions(100), [])

    def test_an_untrusted_command_stays_ignored(self):
        d = self.make(OFF)
        self.escalate(d)
        self.gh.command(100, '/devloop grant-round ' + REASON, login='stranger')
        self.relabel()
        self.assertNotIn(('supervise', 100), self.tick(d))
        self.assertEqual(self.decisions(100), [])


class RetryTests(Case):
    def test_a_retry_with_the_labels_changed_is_applied(self):
        d = self.make(STRICT, crash(), raw_review())
        self.assertEqual(self.tick(d), [('review', 100)])
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.gh.labels[100] = {REVIEW}
        self.assertEqual(self.tick(d), [('supervise', 100)])
        decision = self.decisions(100)[-1]
        self.assertEqual((decision['command'], decision['outcome'], decision['attempt']),
                         ('retry', 'applied', 1))
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.tick(d), [('review', 100)])


class ResumedTests(Case):
    """A ``ci_infrastructure`` escalation to the operator that resumed the PR by itself (#879):
    its record carries ``resumed``, which concludes it, before any other record follows."""

    def make(self):
        self.cfg = dataclasses.replace(AUTO, supervisor=None)
        self.gh, self.ws = InfraGH(), SupWS()
        self.runner, self.logs = StepRunner(raw_review()), []
        return Dispatcher(self.cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                          identities=Identities(self.gh))

    def test_a_retry_on_an_escalation_already_resumed_is_answered(self):
        d = self.make()
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.gh.details = [check(2, conclusion='in_progress', bucket='pending')]
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.escalations(100)[-1]['resumed'], 'pending')
        self.assertEqual(self.gh.labels[100], {REVIEW})
        # A retry written once the CI resumed the PR, its CI still pending.
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(d), [('supervise', 100)])
        decision = self.decisions(100)[-1]
        self.assertEqual((decision['command'], decision['outcome'], decision['comment']),
                         ('retry', 'refused', self.gh.threads[100][-2]['id']))
        self.assertIn('è già chiusa', self.gh.threads[100][-1]['body'])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        # Answered once: the PR goes on from its labels, no retry counted.
        self.assertEqual(self.tick(d), [('review', 100)])
        self.assertEqual(len(self.decisions(100)), 1)


class IssueTests(Case):
    """An issue whose readiness check failed with defaults the operator decides:
    ``agent:needs-operator`` removed together with the command, ``agent:ready`` kept."""

    def blocked(self):
        d = self.make(PREFLIGHT_STRICT, checked(False, [gap('default_available', 'JSON')]),
                      has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.gh.labels[7], {READY, HUMAN})
        return d

    def test_a_decide_with_the_labels_changed_is_applied(self):
        d = self.blocked()
        self.gh.say(7, 'brushtyler', DECISION)
        self.gh.labels[7] = {READY}
        # The command, not a readiness check without it.
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'decided')
        self.assertEqual(self.gh.labels[7], {READY})
        self.runner.outputs.append(checked(True))
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertIn('YAML invece di JSON', self.runner.calls[-1][3])

    def test_accept_defaults_with_the_labels_changed_is_applied(self):
        d = self.blocked()
        self.gh.say(7, 'brushtyler', '/devloop accept-defaults')
        self.gh.labels[7] = {READY}
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'accepted')
        self.runner.outputs.append(checked(True))
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertIn('Accepted default: JSON', self.runner.calls[-1][3])

    def test_a_decide_on_a_changed_text_is_answered(self):
        for text in (DECISION, '/devloop accept-defaults'):
            with self.subTest(command=text.split()[1]):
                d = self.blocked()
                self.gh.say(7, 'brushtyler', text)
                self.gh.labels[7] = {READY}
                history = self.gh.issue_history
                self.gh.issue_history = lambda n: dict(history(n), body='Un altro testo.')
                self.assertEqual(self.tick(d), [('supervise', 7)])
                decision = self.decisions(7)[-1]
                self.assertEqual((decision['outcome'], decision['comment']),
                                 ('refused', self.gh.threads[7][-2]['id']))
                body = self.gh.threads[7][-1]['body']
                self.assertIn('il testo dell\'issue è cambiato', body)
                self.assertIn('resta in `agent:ready`', body)
                self.assertEqual(self.gh.labels[7], {READY})
                # Answered once: the issue goes on from its labels, with a new check.
                self.runner.outputs.append(checked(True))
                self.assertEqual(self.tick(d), [('preflight', 7)])
                self.assertEqual(len(self.decisions(7)), 1)


class PlanTests(unittest.TestCase):
    """The command is the issue's only action of the tick: its ``merged`` or ``dropped`` plans
    no escalation of its own besides it."""

    def snapshot(self, command, step, **issue):
        ready = dict({'number': 7, 'title': 'Issue 7', 'labels': {READY}, 'admitted': True,
                      'priority': 'normal', 'merged': [], 'dropped': [], 'blocked_by': [],
                      'cycle': [], 'cycle_reported': False}, **issue)
        item = {'number': 7, 'command': command, 'by': 'brushtyler', 'step': step, 'pr': False,
                'anchor': {'kind': 'notice', 'record': {}}, 'coordinator': False,
                'relabeled': True, 'blocked_by': ready['blocked_by'],
                'dropped': ready['dropped']}
        return Snapshot(prs=[], ready_issues=[ready], working_issues=[], supervised=[item])

    def test_a_retry_on_a_dropped_prerequisite_escalates_once(self):
        snap = self.snapshot('retry', 'implement', dropped=[['#5', 'NOT_PLANNED']],
                             blocked_by=['#5'])
        self.assertEqual([(a.kind, a.number) for a in plan(snap, STRICT)],
                         [('prerequisite_dropped', 7)])

    def test_a_decide_on_a_merged_issue_is_its_only_action(self):
        for issue in ({'merged': [12]}, {'dropped': [['#5', 'NOT_PLANNED']],
                                         'blocked_by': ['#5']}):
            with self.subTest(**{k: str(v) for k, v in issue.items()}):
                snap = self.snapshot('decide', 'preflight', **issue)
                self.assertEqual([(a.kind, a.number) for a in plan(snap, PREFLIGHT_STRICT)],
                                 [('supervise', 7)])


class TextTests(unittest.TestCase):
    def test_the_escalation_says_a_command_touches_no_label(self):
        for language, words in (('it', 'nessuna label'), ('en', 'no label')):
            body = markdown.render_escalation('x', cls='round_limit', language=language)
            self.assertIn(words, body)

    def test_the_guide_describes_it(self):
        guide = doc_contracts.Corpus('guide', {'guide': GUIDE.read_text()})
        self.assertEqual(guide.missing_issues([915]), [])
        self.assertEqual(guide.missing([
            'applies even if agent:needs-operator was already removed',
            'is not applied and devloop answers why']), [])


if __name__ == '__main__':
    unittest.main()
