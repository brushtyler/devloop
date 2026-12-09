"""The resume and the grant-round of the app of the control plane (ADR 0013, point 3, #954).

- ``/devloop resume <reason>``, a command of the app alone, with ``[apps.control-plane]`` and
  ``[delegations] control_plane``: on an escalation to the operator of a technical class
  (``supervision.CONTROL_PLANE_CLASSES``) the item resumes from the state the escalation
  recorded, chosen by devloop and never by the command; on any other class it is refused with
  the reason. «Rosso anche sulla base» counts only with the link to the red run.
- ``/devloop grant-round <reason>`` of the app grants one more round on a ``round_limit``
  escalation to the operator, as a trusted user's, only of a technical cause that devloop
  verifies: the latest round counted a failed CI, no finding of security open, and the reason
  linking a run of the project, its evidence, that shows the CI red on the base too: a failed
  run of the base branch whose commit fails every check that fails on the head of the PR. A
  regression of the PR, whatever run the reason links, is refused.
- Both count against the caps common to every unblock of the app (#953), shared with its
  ``/devloop retry``: 3 per issue or PR, 10 per project per UTC day.
"""

import dataclasses
import unittest
from types import SimpleNamespace

from devloop import markdown, supervision
from devloop.config import DelegationPolicy
from devloop.github import GitHub, GitHubError
from test_devloop import BASE, SHA1, finding, norm, raw_review
from test_devloop_control_plane_app import LOGIN, with_app
from test_devloop_control_plane_retry import ON, UnblockCase, escalation
from test_devloop_grant_round import OFF, GrantCase, ci_round
from test_devloop_supervision import AUTO, HUMAN, READY, REVIEW, SUPER

CHANGES = 'agent:changes'
REASON = 'il disco del runner era pieno: liberato, `df` al 40%'
RESUME = '/devloop resume ' + REASON
# The round limit at 1 round, its escalation to the operator, with the app's unblocks on.
ROUNDS = with_app(dataclasses.replace(OFF, delegations=DelegationPolicy(control_plane=True)))
# The evidence of the technical cause in the reason: the link to a run of the project.
GRANT = ('/devloop grant-round rosso anche sulla base, il runner non installa le dipendenze: '
         f'https://github.com/{ROUNDS.repo}/actions/runs/1')
# Run 1, the one ``GRANT`` links: failed on a commit of the base branch.
RED_BASE_RUN = {'id': 1, 'head_branch': ROUNDS.base_branch, 'head_sha': BASE, 'event': 'push',
                'status': 'completed', 'conclusion': 'failure'}


def pr_escalation(cls, **fields):
    """A dispatcher's escalation to the operator of class ``cls`` of PR #100, with ``fields``
    instead of the step of the review it records."""
    record = {'event': 'escalation', 'class': cls, 'to': 'operator',
              'critical': supervision.critical(cls), **fields}
    return markdown.publishable(markdown.dispatcher_header() + '\nescalation', 'notice', record)


class ResumeTests(UnblockCase):
    def resume(self, d, text=RESUME, number=100):
        self.gh.command(number, text, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', number)])
        return self.decisions(number)[-1]

    def test_it_resumes_a_technical_class_from_the_recorded_state(self):
        d = self.make(ON, raw_review())
        self.escalate(d, 'tool_failure')
        decision = self.resume(d)
        self.assertEqual({k: decision[k] for k in ('command', 'by', 'outcome', 'reason', 'class')},
                         {'command': 'resume', 'by': LOGIN, 'outcome': 'applied',
                          'reason': REASON, 'class': 'tool_failure'})
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertIn('riprende da `agent:review`', self.gh.threads[100][-1]['body'])
        (unblock,) = self.unblocks(d)
        self.assertEqual({k: unblock[k] for k in ('command', 'number', 'comment', 'by')},
                         {'command': 'resume', 'number': 100, 'comment': decision['comment'],
                          'by': LOGIN})
        # The resume runs no step itself: the next tick reviews the PR from its label, and the
        # command is spent.
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.tick(d), [('review', 100)])
        self.assertEqual(len(self.decisions(100)), 1)
        self.assertEqual(len(self.unblocks(d)), 1)

    def test_every_technical_class_is_resumed(self):
        for cls in supervision.CONTROL_PLANE_CLASSES:
            with self.subTest(cls=cls):
                d = self.make(ON)
                self.escalate(d, cls)
                self.assertEqual(self.resume(d)['outcome'], 'applied')
                self.assertEqual(self.gh.labels[100], {REVIEW})
                self.assertEqual(len(self.unblocks(d)), 1)

    def test_the_state_is_the_one_recorded_not_the_commands(self):
        # A fix that failed resumes from agent:changes, which its escalation recorded, whatever
        # the reason of the command says.
        d = self.make(ON)
        self.gh.say(100, 'brushtyler', pr_escalation(
            'failure', step='fix', key={'step': 'fix', 'head': SHA1}, resume=CHANGES))
        self.gh.labels[100] = {HUMAN}
        self.assertEqual(self.resume(d, '/devloop resume riprendi da agent:review')['outcome'],
                         'applied')
        self.assertEqual(self.gh.labels[100], {CHANGES})

    def test_without_a_recorded_step_a_pr_resumes_from_the_review(self):
        # An inconsistent state of the PR records no step: devloop chooses agent:review, from
        # which every check of the PR runs again.
        d = self.make(ON)
        self.gh.say(100, 'brushtyler', pr_escalation('inconsistent'))
        self.gh.labels[100] = {HUMAN}
        self.assertEqual(self.resume(d)['outcome'], 'applied')
        self.assertEqual(self.gh.labels[100], {REVIEW})

    def test_unlike_a_retry_it_is_not_bound_to_the_input_that_failed(self):
        # The head moved since the escalation: a retry is superseded, a resume is not.
        d = self.make(ON)
        self.escalate(d, 'tool_failure')
        d._current_key = lambda number, key, pr: dict(key, head='f' * 40)
        self.gh.command(100, '/devloop retry ' + REASON, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'refused')
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.assertEqual(self.resume(d)['outcome'], 'applied')
        self.assertEqual(self.gh.labels[100], {REVIEW})

    def test_any_other_class_is_refused_with_the_reason(self):
        others = [cls for cls in (*supervision.NON_CRITICAL, *supervision.CRITICAL)
                  if cls not in supervision.CONTROL_PLANE_CLASSES]
        for cls in ('reviewer_decision', 'untrusted', 'supervisor_escalated',
                    'protected_paths', 'round_limit'):
            self.assertIn(cls, others)
        for cls in others:
            with self.subTest(cls=cls):
                d = self.make(ON)
                self.escalate(d, cls)
                self.resume(d)
                body = self.answer()
                self.assertIn('classe tecnica', body)
                self.assertIn(f'`{cls}`', body)
                self.assertIn('decide l\'operatore', body)
                self.assertEqual(self.unblocks(d), [])

    def test_a_failed_readiness_check_is_refused(self):
        d = self.make(ON, has_pr=False)
        self.gh.say(7, 'brushtyler', markdown.publishable(
            markdown.dispatcher_header() + '\nescalation', 'notice',
            {'event': 'escalation', 'class': 'operator_decision', 'to': 'operator',
             'critical': True}))
        self.gh.labels[7] = {HUMAN, READY}
        self.assertEqual(self.resume(d, number=7)['outcome'], 'refused')
        self.assertIn('`operator_decision`', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.gh.labels[7], {HUMAN, READY})

    def test_red_on_the_base_too_without_the_link_is_refused(self):
        for reason in ('rosso anche sulla base', 'red on the base too',
                       'rosso anche sulla base: https://github.com/someone/else/actions/runs/7'):
            with self.subTest(reason=reason):
                d = self.make(ON)
                self.escalate(d, 'ci_infrastructure')
                self.resume(d, '/devloop resume ' + reason)
                self.assertIn('solo con il link alla run rossa', self.answer())
                self.assertEqual(self.unblocks(d), [])

    def test_red_on_the_base_too_with_the_link_applies(self):
        d = self.make(ON)
        self.escalate(d, 'ci_infrastructure')
        link = f'https://github.com/{ON.repo}/actions/runs/123456'
        self.assertEqual(self.resume(d, f'/devloop resume rosso anche sulla base, {link}')
                         ['outcome'], 'applied')
        self.assertEqual(self.gh.labels[100], {REVIEW})

    def test_a_resume_without_the_reason_is_refused(self):
        d = self.make(ON)
        self.escalate(d, 'tool_failure')
        self.resume(d, '/devloop resume')
        self.assertIn('`/devloop resume <motivo>`', self.answer())
        self.assertEqual(self.unblocks(d), [])

    def test_on_an_escalation_to_the_supervisor_it_is_refused(self):
        d = self.make(dataclasses.replace(AUTO, apps=ON.apps, delegations=ON.delegations))
        self.escalate(d, 'tool_failure', to='supervisor')
        self.assertEqual(self.resume(d)['outcome'], 'refused')
        self.assertIn('affidata al supervisore', self.gh.threads[100][-1]['body'])
        self.assertEqual(self.gh.labels[100], {SUPER})
        self.assertEqual(self.unblocks(d), [])

    def test_an_issue_resumes_from_the_readiness_check_it_kept(self):
        d = self.make(ON, has_pr=False)
        self.gh.say(7, 'brushtyler', escalation('tool_failure'))
        self.gh.labels[7] = {HUMAN, READY}
        self.assertEqual(self.resume(d, number=7)['outcome'], 'applied')
        self.assertEqual(self.gh.labels[7], {READY})
        self.assertIn('L\'issue riprende da `agent:ready`', self.gh.threads[7][-1]['body'])

    def test_an_issue_without_agent_ready_is_refused(self):
        # devloop never adds agent:ready itself: only a trusted user's label approves an issue.
        d = self.make(ON, has_pr=False)
        self.gh.say(7, 'brushtyler', escalation('tool_failure'))
        self.gh.labels[7] = {HUMAN}
        self.assertEqual(self.resume(d, number=7)['outcome'], 'refused')
        self.assertIn('non aggiunge mai `agent:ready`', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.gh.labels[7], {HUMAN})
        self.assertEqual(self.unblocks(d), [])

    def test_anyone_elses_resume_is_no_command(self):
        # The command is the app's alone: a trusted user resumes with the labels, as before.
        for cfg in (ON, with_app(dataclasses.replace(ON, delegations=DelegationPolicy()))):
            for login in ('brushtyler', 'someone', LOGIN):
                if login == LOGIN and cfg.delegations.control_plane:
                    continue
                with self.subTest(login=login, delegation=cfg.delegations.control_plane):
                    d = self.make(cfg)
                    self.escalate(d, 'tool_failure')
                    self.gh.command(100, RESUME, login=login)
                    self.assertNotIn(('supervise', 100), self.tick(d))
                    self.assertEqual(self.decisions(100), [])
                    self.assertEqual(self.gh.labels[100], {HUMAN})

    def test_the_fourth_unblock_of_a_pr_is_refused(self):
        d = self.make(ON)
        for comment in (9001, 9002, 9003):
            self.assertIsNone(d.ledger.journal.unblock('retry', 100, comment, LOGIN, 99, 99)[0])
        self.escalate(d, 'tool_failure')
        self.resume(d)
        self.assertIn('`[delegations] max_unblocks_per_pr` = 3', self.answer())
        self.assertEqual(len(self.unblocks(d)), 3)

    def test_the_eleventh_unblock_of_a_day_is_refused(self):
        d = self.make(ON)
        for i in range(supervision.MAX_UNBLOCKS_PER_DAY):
            self.assertIsNone(d.ledger.journal.unblock('resume', 200 + i, 9000 + i, LOGIN,
                                                       99, 99)[0])
        self.escalate(d, 'tool_failure')
        self.resume(d)
        self.assertIn('`[delegations] max_unblocks_per_day` = 10, 10 oggi', self.answer())
        self.assertEqual(len(self.unblocks(d)), 10)

    def test_a_resume_record_is_valid(self):
        self.assertTrue(supervision.recorded_command('resume', 'applied'))
        self.assertTrue(supervision.recorded_command('resume', 'refused'))
        self.assertFalse(supervision.recorded_command('resum', 'applied'))
        self.assertEqual(supervision.control_plane_command('> x\n/devloop resume ok'),
                         ('resume', 'ok'))
        self.assertIsNone(supervision.control_plane_command('/devloop resumed ok'))
        self.assertIsNone(supervision.supervisor_command(RESUME))


class GrantRoundTests(GrantCase):
    """The app's ``/devloop grant-round <reason>`` on a ``round_limit`` escalation to the
    operator, within the caps common to its unblocks."""

    def escalate(self, d, run=RED_BASE_RUN, base_failed=('Unit Tests',)):
        """Escalate PR #100 at its limit on a failed CI, ``Unit Tests`` failed on its head; run
        1 of GitHub Actions is ``run``, and the commit of the base ``BASE`` fails
        ``base_failed``."""
        self.gh.failed_checks = {SHA1: ['Unit Tests'], BASE: list(base_failed)}
        self.gh.actions_runs = {1: run}
        record = self.at_limit(d, ci_round())
        self.assertEqual((record['class'], record['to'], record['head']),
                         ('round_limit', 'operator', SHA1))
        self.assertEqual(self.gh.labels[100], {HUMAN})

    def grant(self, d, text=GRANT):
        self.gh.command(100, text, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        return self.decisions(100)[-1]

    def fill(self, d, number, n):
        for i in range(n):
            self.assertIsNone(d.ledger.journal.unblock('retry', number(i), 9000 + i, LOGIN,
                                                       99, 99)[0])

    def test_within_the_caps_it_grants_one_round(self):
        d = self.make(ROUNDS)
        self.escalate(d)
        decision = self.grant(d)
        self.assertEqual({k: decision.get(k) for k in ('command', 'by', 'outcome', 'class',
                                                       'head', 'granted')},
                         {'command': 'grant-round', 'by': LOGIN, 'outcome': 'granted',
                          'class': 'round_limit', 'head': SHA1, 'granted': 1})
        self.assertEqual(decision['reason'], GRANT[len('/devloop grant-round '):])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        (unblock,) = d.ledger.journal.unblocks()
        self.assertEqual((unblock['command'], unblock['number'], unblock['by']),
                         ('grant-round', 100, LOGIN))
        self.assertEqual(self.snapshot_pr(d).granted_rounds, 1)

    def test_beyond_the_cap_of_the_pr_it_is_refused(self):
        d = self.make(ROUNDS)
        self.fill(d, lambda i: 100, supervision.MAX_UNBLOCKS_PER_PR)
        self.escalate(d)
        decision = self.grant(d)
        self.assertEqual((decision['outcome'], decision['by']), ('refused', LOGIN))
        self.assertIn('`[delegations] max_unblocks_per_pr` = 3', self.body())
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.assertEqual(d.ledger.journal.operator_grants(), [])
        self.assertEqual(len(d.ledger.journal.unblocks()), 3)

    def test_beyond_the_daily_cap_it_is_refused(self):
        d = self.make(ROUNDS)
        self.fill(d, lambda i: 200 + i, supervision.MAX_UNBLOCKS_PER_DAY)
        self.escalate(d)
        self.assertEqual(self.grant(d)['outcome'], 'refused')
        self.assertIn('`[delegations] max_unblocks_per_day` = 10, 10 oggi', self.body())
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.assertEqual(d.ledger.journal.operator_grants(), [])

    def test_the_caps_are_shared_with_retry_and_resume(self):
        # Two unblocks of other commands, then the grant: the third and last of the PR.
        d = self.make(ROUNDS)
        journal = d.ledger.journal
        self.assertIsNone(journal.unblock('retry', 100, 9001, LOGIN, 3, 10)[0])
        self.assertIsNone(journal.unblock('resume', 100, 9002, LOGIN, 3, 10)[0])
        self.escalate(d)
        self.assertEqual(self.grant(d)['outcome'], 'granted')
        self.assertEqual([u['command'] for u in journal.unblocks(number=100)],
                         ['retry', 'resume', 'grant-round'])
        self.assertEqual(journal.unblock('resume', 100, 9003, LOGIN, 3, 10)[0], 'pr')

    def test_without_the_reason_it_is_refused(self):
        d = self.make(ROUNDS)
        self.escalate(d)
        self.assertEqual(self.grant(d, '/devloop grant-round')['outcome'], 'refused')
        self.assertIn('`/devloop grant-round <motivo>`', self.body())
        self.assertEqual(d.ledger.journal.unblocks(), [])

    def test_red_on_the_base_too_without_the_link_is_refused(self):
        d = self.make(ROUNDS)
        self.escalate(d)
        self.assertEqual(self.grant(d, '/devloop grant-round rosso anche sulla base')
                         ['outcome'], 'refused')
        self.assertIn('solo con il link alla run rossa', self.body())
        self.assertEqual(d.ledger.journal.unblocks(), [])

    def assert_not_granted(self, d, decision, *texts):
        self.assertEqual((decision['outcome'], decision['by']), ('refused', LOGIN))
        body = self.body()
        for text in ('di causa tecnica che devloop verifica', 'decide l\'operatore', *texts):
            self.assertIn(text, body)
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.assertEqual(d.ledger.journal.unblocks(), [])
        self.assertEqual(d.ledger.journal.operator_grants(), [])
        self.assertEqual(self.snapshot_pr(d).granted_rounds, 0)

    def test_a_limit_reached_on_security_findings_is_refused(self):
        # A round_limit is no technical cause when findings of security stay open, whatever the
        # reason says, the link to a run included (ADR 0013, point 3: a verified technical cause).
        for text in ('/devloop grant-round restano finding di sicurezza da correggere', GRANT):
            with self.subTest(text=text):
                d = self.make(ROUNDS)
                record = self.at_limit(d, norm(raw_review('request_changes',
                                                          [finding(security=True)])))
                self.assertEqual((record['class'], record['to']), ('round_limit', 'operator'))
                self.assert_not_granted(d, self.grant(d, text), 'finding di sicurezza')

    def test_a_limit_reached_on_a_review_is_refused(self):
        # The findings of the reviewers, none of security, used up the rounds: a disagreement
        # of the review, not a technical cause, so the operator decides.
        d = self.make(ROUNDS)
        self.at_limit(d, norm(raw_review('request_changes', [finding()])))
        self.assert_not_granted(d, self.grant(d),
                                'l\'ultimo round contato è una review, non una CI fallita')

    def test_a_generic_reason_is_refused(self):
        # A failed CI used up the rounds, but the reason carries no evidence: no link to a run
        # of the project.
        for reason in ('i round sono andati persi per un problema tecnico',
                       'errori 529: https://github.com/someone/else/actions/runs/7'):
            with self.subTest(reason=reason):
                d = self.make(ROUNDS)
                self.escalate(d)
                self.assert_not_granted(d, self.grant(d, '/devloop grant-round ' + reason),
                                        'il motivo non ha il link a una run del progetto')

    def test_a_regression_of_the_pr_with_a_link_is_refused(self):
        # A failed CI used up the rounds and the reason links a run of the project, but nothing
        # shows the CI red on the base too: the failure may be a regression the PR introduced,
        # and the operator decides (ADR 0013, point 3: a verified technical cause).
        own = dict(RED_BASE_RUN, head_branch='agent/issue-7', head_sha=SHA1,
                   event='pull_request')
        cases = {
            # The red run of the PR itself, the reproduced case of the review.
            'the run of the PR': (own, ('Unit Tests',)),
            # A run of the PR's head pushed on the base branch's name by no pull request.
            'the head of the PR': (dict(RED_BASE_RUN, head_sha=SHA1), ('Unit Tests',)),
            'a green run of the base': (dict(RED_BASE_RUN, conclusion='success'), ()),
            'a run of the base still running': (dict(RED_BASE_RUN, status='in_progress',
                                                     conclusion=None), ('Unit Tests',)),
            'a run of another branch': (dict(RED_BASE_RUN, head_branch='feature'),
                                        ('Unit Tests',)),
            # Red on the base, but on another check: Unit Tests fails on the PR alone.
            'another check red on the base': (RED_BASE_RUN, ('Lint',)),
        }
        text = ('/devloop grant-round serve un altro round per correggere la regressione '
                f'introdotta dalla PR: https://github.com/{ROUNDS.repo}/actions/runs/1')
        for case, (run, base_failed) in cases.items():
            with self.subTest(case=case):
                d = self.make(ROUNDS)
                self.escalate(d, run, base_failed)
                self.assert_not_granted(d, self.grant(d, text),
                                        f'nessuna run linkata nel motivo è una run fallita su '
                                        f'`{ROUNDS.base_branch}`', '`Unit Tests`',
                                        'regressione della PR')

    def test_a_run_that_cannot_be_read_is_refused(self):
        d = self.make(ROUNDS)
        self.escalate(d)
        self.gh.actions_runs = {}
        self.assert_not_granted(d, self.grant(d), 'regressione della PR')

    def test_a_head_without_failed_checks_is_refused(self):
        d = self.make(ROUNDS)
        self.escalate(d)
        self.gh.failed_checks = {BASE: ['Unit Tests']}
        self.assert_not_granted(d, self.grant(d), 'i check della testa della PR non si leggono')

    def test_red_on_the_base_too_any_linked_run_may_show_it(self):
        # The first run linked is the PR's own, the second the red one of the base: granted.
        d = self.make(ROUNDS)
        self.escalate(d)
        self.gh.actions_runs = {1: RED_BASE_RUN,
                                2: dict(RED_BASE_RUN, id=2, head_branch='agent/issue-7',
                                        head_sha=SHA1, event='pull_request')}
        text = ('/devloop grant-round rosso anche sulla base: la PR '
                f'https://github.com/{ROUNDS.repo}/actions/runs/2, main '
                f'https://github.com/{ROUNDS.repo}/actions/runs/1')
        self.assertEqual(self.grant(d, text)['outcome'], 'granted')
        self.assertEqual(self.gh.labels[100], {REVIEW})

    def test_on_another_class_it_is_refused(self):
        d = self.make(ROUNDS)
        self.gh.say(100, 'brushtyler', escalation('tool_failure'))
        self.gh.labels[100] = {HUMAN}
        self.assertEqual(self.grant(d)['outcome'], 'refused')
        self.assertIn('round_limit', self.body())
        self.assertEqual(d.ledger.journal.unblocks(), [])
        self.assertEqual(self.gh.labels[100], {HUMAN})


class WorkflowRunTests(unittest.TestCase):
    """``GitHub.workflow_run``, the read of a run that the reason of the grant-round links."""

    def test_the_run_is_read_with_the_api(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout='{"id": 5}\n', stderr='')
        self.assertEqual(GitHub('o/r', run=run).workflow_run(5), {'id': 5})
        self.assertEqual(calls[-1][:3], ['gh', 'api', 'repos/o/r/actions/runs/5'])

    def test_a_run_that_cannot_be_read_raises(self):
        gh = GitHub('o/r', run=lambda argv, **kw: SimpleNamespace(
            returncode=1, stdout='', stderr='gh: Not Found (HTTP 404)'))
        with self.assertRaises(GitHubError):
            gh.workflow_run(5)

    def test_the_runs_linked_are_those_of_the_project(self):
        reason = ('https://github.com/o/r/actions/runs/2 https://github.com/x/y/actions/runs/3 '
                  'https://github.com/O/R/actions/runs/2 https://github.com/o/old/actions/runs/4')
        self.assertEqual(supervision.linked_runs(reason, ('o/r', 'o/old')), [2, 4])
        self.assertEqual(supervision.linked_runs('nessun link', ('o/r',)), [])


if __name__ == '__main__':
    unittest.main()
