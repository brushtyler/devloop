"""The fix and the recheck of the app of the control plane (ADR 0013, point 3, #976).

- Off by default: without ``[apps.control-plane]`` or without ``[delegations] control_plane``
  its ``/devloop fix`` and ``/devloop recheck`` are an untrusted author's, ignored.
- With both, its ``/devloop fix <request>`` on an escalation to the operator of a technical
  class of a PR sends the PR back to the label of its step, and the next tick runs that fix;
  its ``/devloop recheck <reason>`` on such an escalation of the readiness check of an issue
  runs the check again. Both count, with its ``/devloop retry`` (#953), on the caps common to
  every unblock of the app: 3 per issue or PR, 10 per project per UTC day. Outside the classes,
  the items or the caps, devloop answers with the reason and the escalation stays the
  operator's.
"""

import dataclasses
import unittest

from devloop import markdown, supervision
from devloop.config import DelegationPolicy
from devloop.supervision import control_plane_command, recorded_command
from test_devloop import REV, SHA1, SHA2, fixed, raw_review
from test_devloop_control_plane_app import LOGIN, with_app
from test_devloop_control_plane_retry import ON, REASON, RETRY, UnblockCase
from test_devloop_preflight import checked
from test_devloop_supervision import HUMAN, READY, REVIEW, STRICT, crash

REQUEST = 'il test di conformità fallisce per un fake mancante: aggiungilo'
FIX = '/devloop fix ' + REQUEST
RECHECK = '/devloop recheck ' + REASON
CHECKS = with_app(dataclasses.replace(STRICT, preflight=REV,
                                      delegations=DelegationPolicy(control_plane=True)))


def check_escalation(cls='tool_failure'):
    """A dispatcher's escalation of class ``cls`` of the readiness check of issue #7."""
    return markdown.publishable(
        markdown.dispatcher_header() + '\nescalation', 'notice',
        {'event': 'escalation', 'class': cls, 'to': 'operator',
         'critical': supervision.critical(cls), 'step': 'preflight',
         'key': {'step': 'preflight'}})


class ParseTests(unittest.TestCase):
    def test_the_fix_and_the_recheck_of_the_app(self):
        self.assertEqual(control_plane_command(f'/devloop fix {REQUEST}\ne anche y'),
                         ('fix', f'{REQUEST}\ne anche y'))
        self.assertEqual(control_plane_command(f'/devloop recheck {REASON}\naltro'),
                         ('recheck', REASON))
        self.assertEqual(control_plane_command('/devloop recheck'), ('recheck', ''))
        self.assertEqual(control_plane_command('/devloop push x'), ('push', 'x'))
        self.assertIsNone(control_plane_command('/devloop retry x'))
        # A supervision record of theirs is read with every outcome: it spends the command.
        for name in ('fix', 'recheck'):
            for outcome in ('applied', 'refused', 'limit'):
                self.assertTrue(recorded_command(name, outcome))


class OffByDefaultTests(UnblockCase):
    def test_without_either_key_its_fix_and_recheck_are_ignored(self):
        without_app = dataclasses.replace(ON, apps=STRICT.apps)
        without_delegation = with_app(STRICT)
        for cfg in (STRICT, without_app, without_delegation):
            for text in (FIX, RECHECK):
                with self.subTest(app='control-plane' in cfg.apps,
                                  delegation=cfg.delegations.control_plane, command=text):
                    d = self.make(cfg, crash(), raw_review())
                    self.assertEqual(self.tick(d), [('review', 100)])
                    self.assertEqual(self.gh.labels[100], {HUMAN})
                    self.gh.command(100, text, login=LOGIN)
                    self.assertNotIn(('supervise', 100), self.tick(d))
                    self.assertEqual(self.decisions(100), [])
                    self.assertEqual(self.gh.labels[100], {HUMAN})
                    self.assertEqual(self.unblocks(d), [])

    def test_its_fix_outside_an_escalation_is_no_command(self):
        # On a PR in review its fix was never admitted on an escalation: ignored, as anyone
        # else's.
        d = self.make(ON, raw_review())
        self.gh.command(100, FIX, login=LOGIN)
        self.assertEqual(self.tick(d), [('review', 100)])
        self.assertEqual(self.gh.records(100, 'fix'), [])
        self.assertTrue(any('ignored `/devloop fix`' in line and LOGIN in line
                            for line in self.logs))
        self.assertEqual(self.unblocks(d), [])


class FixTests(UnblockCase):
    def test_its_fix_resumes_a_tool_failure_with_a_fix_of_the_head(self):
        d = self.make(ON, crash(), dict(fixed(), responses=[]))
        self.ws.commit_tree = lambda path, commit: 'e' * 40  # the ledger binds the tested tree
        self.assertEqual(self.tick(d), [('review', 100)])
        self.assertEqual(self.escalations(100)[-1]['class'], 'tool_failure')
        self.gh.command(100, FIX, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        (decision,) = self.decisions(100)
        self.assertEqual({k: decision[k] for k in ('command', 'by', 'outcome', 'reason')},
                         {'command': 'fix', 'by': LOGIN, 'outcome': 'applied',
                          'reason': REQUEST})
        self.assertIn(f'esegue un fix dell\'head `{SHA1[:12]}`',
                      self.gh.threads[100][-1]['body'])
        (unblock,) = self.unblocks(d)
        self.assertEqual({k: unblock[k] for k in ('command', 'number', 'comment', 'by')},
                         {'command': 'fix', 'number': 100, 'comment': decision['comment'],
                          'by': LOGIN})
        # The next tick runs the fix with the request, before any review.
        self.assertEqual(self.tick(d), [('fix', 100)])
        self.assertIn(REQUEST, self.runner.calls[-1][3])
        (fix,) = self.gh.records(100, 'fix')
        self.assertEqual(fix['requests'], [{'comment': decision['comment'], 'by': LOGIN,
                                            'request': REQUEST}])
        # Spent: no other supervise, nor fix, and one unblock.
        self.gh.head = SHA2
        actions = self.tick(d)
        self.assertNotIn(('supervise', 100), actions)
        self.assertNotIn(('fix', 100), actions)
        self.assertEqual(len(self.unblocks(d)), 1)

    def test_every_technical_class_admits_it(self):
        for cls in supervision.CONTROL_PLANE_CLASSES:
            with self.subTest(cls=cls):
                d = self.make(ON)
                self.escalate(d, cls)
                self.gh.command(100, FIX, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')
                self.assertEqual(self.gh.labels[100], {REVIEW})
                self.assertEqual(len(self.unblocks(d)), 1)

    def test_any_other_class_is_refused_with_the_reason(self):
        others = [cls for cls in (*supervision.NON_CRITICAL, *supervision.CRITICAL)
                  if cls not in supervision.CONTROL_PLANE_CLASSES]
        self.assertIn('reviewer_decision', others)
        for cls in others:
            with self.subTest(cls=cls):
                d = self.make(ON)
                self.escalate(d, cls)
                self.gh.command(100, FIX, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                body = self.answer()
                self.assertIn('classe tecnica', body)
                self.assertIn(f'`{cls}`', body)
                self.assertIn('decide l\'operatore', body)
                self.assertEqual(self.unblocks(d), [])
                # Refused, it is no fix request either.
                self.gh.labels[100] = {REVIEW}
                self.assertEqual(d.snapshot().prs[0].fix_requests, [])

    def test_a_fix_without_the_request_is_refused(self):
        d = self.make(ON)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, '/devloop fix', login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('`/devloop fix <richiesta>`', self.answer())
        self.assertEqual(self.unblocks(d), [])

    def test_a_fix_on_an_issue_is_refused(self):
        d = self.make(CHECKS, has_pr=False)
        self.gh.say(7, 'brushtyler', check_escalation())
        self.gh.labels[7] = {HUMAN, READY}
        self.gh.command(7, FIX, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertIn('chiede un fix di una PR', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.unblocks(d), [])

    def test_a_fix_on_a_head_where_a_requested_fix_ran_is_refused(self):
        d = self.make(ON)
        self.gh.say(100, 'brushtyler', markdown.publishable(
            markdown.dispatcher_header() + '\nfix', 'fix',
            {'round': 0, 'from': SHA1, 'head_sha': SHA1, 'responses': [],
             'requests': [{'comment': 1, 'by': 'brushtyler', 'request': 'x'}]}))
        self.escalate(d, 'tool_failure')
        self.gh.command(100, FIX, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('già girato sull\'head', self.answer())
        self.assertEqual(self.unblocks(d), [])

    def test_red_on_the_base_too_needs_the_link_to_the_run(self):
        d = self.make(ON)
        self.escalate(d, 'ci_infrastructure')
        self.gh.command(100, '/devloop fix rosso anche sulla base', login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('solo con il link alla run rossa', self.answer())
        self.assertEqual(self.unblocks(d), [])

    def test_its_fix_edited_after_the_admission_does_not_run(self):
        # The admission binds the text it verified: the comment edited afterwards, to a reason
        # the admission refuses (point 3.3 of ADR 0013), runs no fix.
        d = self.make(ON, crash(), dict(fixed(), responses=[]))
        self.ws.commit_tree = lambda path, commit: 'e' * 40
        self.assertEqual(self.tick(d), [('review', 100)])
        self.gh.command(100, FIX, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        (decision,) = self.decisions(100)
        self.assertEqual(decision['outcome'], 'applied')
        (comment,) = [c for c in self.gh.threads[100] if c.get('id') == decision['comment']]
        comment['body'] = '/devloop fix rosso anche sulla base'
        self.assertEqual(d.snapshot().prs[0].fix_requests, [])
        self.assertEqual(d.snapshot().prs[0].fix_ignored, [])
        self.assertTrue(any('changed after its admission' in line for line in self.logs))
        # The text it was admitted with, back as it was, runs.
        comment['body'] = FIX
        self.assertEqual(self.tick(d), [('fix', 100)])
        (fix,) = self.gh.records(100, 'fix')
        self.assertEqual(fix['requests'][0]['request'], REQUEST)

    def test_on_an_escalation_to_the_supervisor_it_is_refused(self):
        d = self.make(dataclasses.replace(
            ON, merge=dataclasses.replace(ON.merge, mode='auto'), supervisor='agy'))
        self.escalate(d, 'tool_failure', to='supervisor')
        self.gh.command(100, FIX, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'refused')
        self.assertIn('affidata al supervisore', self.gh.threads[100][-1]['body'])
        self.assertEqual(self.unblocks(d), [])

    def test_without_a_journal_it_is_refused(self):
        d = self.make(ON, ledger=False)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, FIX, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('non sono verificabili', self.answer())
        self.gh.labels[100] = {REVIEW}
        self.assertEqual(d.snapshot().prs[0].fix_requests, [])


class RecheckTests(UnblockCase):
    def failed_check(self, *outputs):
        """Issue #7 whose readiness check failed with a tool failure, escalated to the
        operator; ``outputs`` for the turns after it."""
        d = self.make(CHECKS, crash(), *outputs, has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.escalations(7)[-1]['class'], 'tool_failure')
        self.assertEqual(self.escalations(7)[-1]['step'], 'preflight')
        self.assertEqual(self.gh.labels[7], {HUMAN, READY})
        return d

    def test_its_recheck_runs_the_readiness_check_again(self):
        d = self.failed_check(checked())
        self.gh.command(7, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        (decision,) = self.decisions(7)
        self.assertEqual({k: decision[k] for k in ('command', 'by', 'outcome', 'reason')},
                         {'command': 'recheck', 'by': LOGIN, 'outcome': 'applied',
                          'reason': REASON})
        self.assertEqual(len(self.runner.calls), 2)
        self.assertTrue(self.gh.records(7, 'preflight')[-1]['ready'])
        self.assertNotIn(HUMAN, self.gh.labels[7])
        (unblock,) = self.unblocks(d)
        self.assertEqual({k: unblock[k] for k in ('command', 'number', 'comment')},
                         {'command': 'recheck', 'number': 7, 'comment': decision['comment']})

    def test_a_recheck_counts_as_a_retry_of_the_check(self):
        # At most two runs again of the same check, its retries and rechecks together.
        d = self.failed_check(crash(), crash())
        for command in (RECHECK, RETRY):
            self.gh.command(7, command, login=LOGIN)
            self.assertEqual(self.tick(d), [('supervise', 7)])
            self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
        self.gh.command(7, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'limit')
        self.assertEqual(len(self.runner.calls), 3)
        self.assertEqual(len(self.unblocks(d)), 2)

    def test_a_recheck_of_another_class_is_refused(self):
        d = self.make(CHECKS, has_pr=False)
        self.gh.say(7, 'brushtyler', check_escalation('operator_decision'))
        self.gh.labels[7] = {HUMAN, READY}
        self.gh.command(7, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertIn('`operator_decision`', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.unblocks(d), [])

    def test_a_recheck_on_a_pr_is_refused(self):
        d = self.make(ON)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('mai un passo di una PR', self.answer())
        self.assertEqual(self.unblocks(d), [])

    def test_a_recheck_of_another_step_is_refused(self):
        d = self.make(CHECKS, has_pr=False)
        self.gh.say(7, 'brushtyler', markdown.publishable(
            markdown.dispatcher_header() + '\nescalation', 'notice',
            {'event': 'escalation', 'class': 'tool_failure', 'to': 'operator',
             'critical': False, 'step': 'implement',
             'key': {'step': 'implement', 'request': 'r'}}))
        self.gh.labels[7] = {HUMAN}
        self.gh.command(7, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertIn('non è del controllo di prontezza', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.unblocks(d), [])

    def test_a_recheck_without_the_reason_is_refused(self):
        d = self.failed_check()
        self.gh.command(7, '/devloop recheck', login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertIn('`/devloop recheck <motivo>`', self.gh.threads[7][-1]['body'])
        self.assertEqual(len(self.runner.calls), 1)


class SharedCapTests(UnblockCase):
    """The caps are common to the retry, the fix and the recheck of the app."""

    def fill(self, d, commands, number, start=9000):
        for i, command in enumerate(commands):
            over, _, _ = d.ledger.journal.unblock(command, number(i), start + i, LOGIN, 99, 99)
            self.assertIsNone(over)

    def test_a_pr_unblocked_by_retries_and_fixes_refuses_the_fourth(self):
        for done, text in ((('retry', 'fix', 'retry'), FIX), (('fix', 'retry', 'fix'), RETRY),
                           (('fix', 'fix', 'fix'), FIX)):
            with self.subTest(done=done, command=text):
                d = self.make(ON)
                self.fill(d, done, lambda i: 100)
                self.escalate(d, 'tool_failure')
                self.gh.command(100, text, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                body = self.answer()
                self.assertIn('`[delegations] max_unblocks_per_pr` = 3', body)
                self.assertEqual(len(self.unblocks(d)), 3)
                self.assertEqual(self.runner.calls, [])

    def test_a_mixed_day_of_unblocks_refuses_the_eleventh(self):
        mixed = ('retry', 'fix', 'recheck') * 3 + ('fix',)
        for text in (FIX, RETRY):
            with self.subTest(command=text):
                d = self.make(ON)
                self.fill(d, mixed, lambda i: 200 + i)
                self.escalate(d, 'tool_failure')
                self.gh.command(100, text, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                self.assertIn('`[delegations] max_unblocks_per_day` = 10, 10 oggi',
                              self.answer())
                self.assertEqual(len(self.unblocks(d)), 10)

    def test_the_recheck_counts_on_the_daily_cap_of_the_others(self):
        mixed = ('retry', 'fix') * 5
        d = self.make(CHECKS, crash(), has_pr=False)
        self.fill(d, mixed, lambda i: 200 + i)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.gh.command(7, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertIn('max_unblocks_per_day` = 10', self.gh.threads[7][-1]['body'])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.labels[7], {HUMAN, READY})

    def test_a_recheck_of_an_issue_at_its_cap_is_refused(self):
        d = self.make(CHECKS, crash(), has_pr=False)
        self.fill(d, ('recheck', 'retry', 'recheck'), lambda i: 7)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.gh.command(7, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertIn('max_unblocks_per_pr` = 3', self.gh.threads[7][-1]['body'])
        self.assertEqual(len(self.runner.calls), 1)

    def test_the_overlay_lowers_the_caps_of_the_fix_too(self):
        d = self.make(dataclasses.replace(
            ON, delegations=DelegationPolicy(control_plane=True, max_unblocks_per_pr=0)))
        self.escalate(d, 'tool_failure')
        self.gh.command(100, FIX, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('max_unblocks_per_pr` = 0', self.answer())
        self.gh.labels[100] = {REVIEW}
        self.assertEqual(d.snapshot().prs[0].fix_requests, [])


if __name__ == '__main__':
    unittest.main()
