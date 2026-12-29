"""devloop: a readiness check whose gaps are all tools not available (#1184).

The check could not read the checkout or run the verifications it needed: a technical
impediment, not a decision. Its class is ``tool_failure``, and it escalates as a failed step of
the check does: to the supervisor in merge mode ``auto``, otherwise to the operator, with the
step ``preflight`` and the key of its input, so that ``/devloop retry`` (and the ``/devloop
recheck`` of the app of the control plane) runs the check again, within the caps already in
force. A mixed outcome, with a gap of product, trust or explicit requirements, keeps the class
``operator_decision`` and its gate. Only the issue stops: the other work goes on.
"""

import dataclasses
import unittest

from devloop import markdown, supervision
from devloop.dispatch_preflight import normalize_preflight
from devloop.planning import plan
from devloop.supervision import MAX_RETRIES, preflight_class
from test_devloop import REV
from test_devloop_control_plane_app import LOGIN
from test_devloop_control_plane_fix_recheck import CHECKS, RECHECK
from test_devloop_control_plane_resume import RESUME
from test_devloop_control_plane_retry import UnblockCase
from test_devloop_preflight import checked, gap
from test_devloop_supervision import HUMAN, PREFLIGHT_AUTO, READY, STRICT, SUPER, Case

OUTAGE = 'Il lettore locale di Codex non risponde: il checkout non si legge.'
STRICT_CHECK = dataclasses.replace(STRICT, preflight=REV)


def tool():
    """A gap of a tool not available, with the evidence the check reports."""
    return dict(gap('tool_unavailable'), description=OUTAGE)


def outage():
    """The output of a readiness check that could not read the checkout."""
    return checked(False, [tool()])


class ClassTests(unittest.TestCase):
    def outcome(self, *gaps, split='', trust='none'):
        return normalize_preflight(checked(False, list(gaps), split=split, trust=trust))

    def test_only_tools_not_available_is_a_tool_failure(self):
        self.assertEqual(preflight_class(self.outcome(tool())), supervision.TOOL_FAILURE)
        self.assertEqual(preflight_class(self.outcome(tool(), tool())), supervision.TOOL_FAILURE)
        self.assertFalse(supervision.critical(preflight_class(self.outcome(tool()))))

    def test_a_mixed_outcome_keeps_its_class(self):
        cases = {
            'operator decision': self.outcome(tool(), gap('operator_decision')),
            'default': self.outcome(tool(), gap('default_available', 'JSON')),
            'split': self.outcome(tool(), split='Due issue.'),
            'trust policy uncovered': self.outcome(tool(), trust='uncovered'),
            # #270 and #672: a gap the base branch or a prerequisite closes is no outage.
            'depends on the base': self.outcome(gap('tool_unavailable', repository=True)),
            'prerequisite': self.outcome(gap('tool_unavailable', prerequisite='I4')),
        }
        for name, outcome in cases.items():
            with self.subTest(case=name):
                self.assertEqual(preflight_class(outcome), 'operator_decision')
        # The defaults alone keep theirs.
        self.assertEqual(preflight_class(self.outcome(gap('default_available', 'JSON'))),
                         supervision.PREFLIGHT_DEFAULT)


class SupervisorTests(Case):
    """Merge mode ``auto``: the technical impediment goes to the supervisor."""

    def failed(self, *outputs):
        d = self.make(PREFLIGHT_AUTO, outage(), *outputs, has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        return d

    def test_a_purely_technical_outcome_goes_to_the_supervisor_with_its_evidence(self):
        d = self.failed()
        self.assertEqual(self.gh.labels[7], {READY, SUPER})
        record = self.gh.records(7, 'preflight')[-1]
        self.assertEqual((record['ready'], record['class'], record['blocked']),
                         (False, 'tool_failure', False))
        (escalation,) = self.escalations(7)
        self.assertEqual({k: escalation[k] for k in ('class', 'to', 'critical', 'step')},
                         {'class': 'tool_failure', 'to': 'supervisor', 'critical': False,
                          'step': 'preflight'})
        self.assertEqual(escalation['key']['base'], self.ws.base)
        self.assertEqual(escalation['key']['request'], record['hash'])
        # The impediment and its evidence, apart from the record of the check.
        check, notice = (c['body'] for c in self.gh.threads[7][-2:])
        self.assertIn('Solo strumenti, accessi o risorse non disponibili', check)
        self.assertNotIn('/devloop recheck', check)
        self.assertIn('Impedimento tecnico', notice)
        self.assertIn(f'- {OUTAGE}', notice)
        # The implementation stays stopped: nothing runs until the supervisor answers.
        self.assertEqual(self.tick(d), [])

    def test_the_supervisors_retry_after_the_recovery_runs_the_check_again(self):
        d = self.failed(checked(True))
        self.gh.command(7, '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
        self.assertTrue(self.gh.records(7, 'preflight')[-1]['ready'])
        self.assertEqual(self.gh.labels[7], {READY})
        self.assertEqual([a.kind for a in plan(d.snapshot(), PREFLIGHT_AUTO)], ['implement'])

    def test_the_same_outage_again_counts_against_the_retries(self):
        d = self.failed(*[outage() for _ in range(MAX_RETRIES)])
        for attempt in range(MAX_RETRIES):
            self.gh.command(7, '/devloop retry')
            self.assertEqual(self.tick(d), [('supervise', 7)])
            self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
            self.assertEqual(self.decisions(7)[-1]['attempt'], attempt + 1)
            self.assertEqual(self.gh.labels[7], {READY, SUPER})
        # The same input, escalated again each time: the next retry is the operator's.
        keys = {str(sorted(e['key'].items())) for e in self.escalations(7)}
        self.assertEqual(len(keys), 1)
        self.gh.command(7, '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'limit')
        self.assertEqual(self.escalations(7)[-1]['class'], 'retry_limit')
        self.assertIn(HUMAN, self.gh.labels[7])
        self.assertEqual(len(self.runner.calls), 1 + MAX_RETRIES)

    def test_no_decision_of_the_check_applies_to_it(self):
        # No permission changes: the commands of the defaults stay with preflight_default.
        for text in ('/devloop accept-defaults', '/devloop decide Usa JSON.'):
            with self.subTest(command=text):
                d = self.failed()
                self.gh.command(7, text)
                self.assertEqual(self.tick(d), [('supervise', 7)])
                self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
                self.assertEqual(self.gh.labels[7], {READY, SUPER})
                self.assertEqual(len(self.runner.calls), 1)

    def test_a_mixed_outcome_keeps_the_operators_gate(self):
        d = self.make(PREFLIGHT_AUTO, checked(False, [tool(), gap('operator_decision')]),
                      has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.gh.labels[7], {READY, HUMAN})
        record = self.gh.records(7, 'preflight')[-1]
        self.assertEqual((record['class'], record['blocked']), ('operator_decision', True))
        self.assertEqual(self.escalations(7), [])
        self.gh.command(7, '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertEqual(len(self.runner.calls), 1)

    def test_the_other_work_goes_on(self):
        d = self.failed()
        snap = d.snapshot()
        (held,) = snap.ready_issues
        view = held['preflight']
        passed = dict(view['record'], ready=True, gaps=[], blocked=False, labeled=0)
        other = dict(held, number=8, labels={READY},
                     preflight=dict(view, record=passed, owned=False, recheck=False,
                                    refused=None, relabeled=None, approvals=0))
        snap = dataclasses.replace(snap, ready_issues=[held, other])
        self.assertEqual([(a.kind, a.number) for a in plan(snap, PREFLIGHT_AUTO)],
                         [('implement', 8)])

    def test_a_recheck_that_finds_only_an_outage_passes_the_block_to_the_supervisor(self):
        # A block of the check of the operator's (#928), checked again on a recheck.
        d = self.make(PREFLIGHT_AUTO, checked(False, [gap('operator_decision')]), outage(),
                      has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.gh.labels[7], {READY, HUMAN})
        self.gh.say(7, 'brushtyler', '/devloop recheck')
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.gh.labels[7], {READY, SUPER})
        self.assertEqual(self.escalations(7)[-1]['class'], 'tool_failure')

    def test_a_block_someone_else_set_stays_with_the_operator(self):
        d = self.make(PREFLIGHT_AUTO, checked(False, [gap('operator_decision')]), outage(),
                      has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.gh.label_log[(7, HUMAN)].append('brushtyler')
        d._do_preflight(7)
        self.assertEqual(self.gh.labels[7], {READY, HUMAN})
        self.assertEqual(self.escalations(7), [])


class OperatorTests(Case):
    """Merge mode ``strict``: the technical impediment goes to the operator, with the step."""

    def failed(self, *outputs):
        d = self.make(STRICT_CHECK, outage(), *outputs, has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.gh.labels[7], {READY, HUMAN})
        return d

    def test_a_trusted_users_retry_runs_the_check_again(self):
        d = self.failed(checked(True))
        (escalation,) = self.escalations(7)
        self.assertEqual((escalation['class'], escalation['to'], escalation['step']),
                         ('tool_failure', 'operator', 'preflight'))
        self.assertIn('/devloop retry', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.tick(d), [])
        self.gh.say(7, 'brushtyler', '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
        self.assertTrue(self.gh.records(7, 'preflight')[-1]['ready'])
        self.assertEqual(self.gh.labels[7], {READY})

    def test_a_recovery_that_finds_a_decision_keeps_its_gate(self):
        d = self.failed(checked(False, [gap('operator_decision')]))
        self.gh.say(7, 'brushtyler', '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        record = self.gh.records(7, 'preflight')[-1]
        self.assertEqual((record['class'], record['blocked']), ('operator_decision', True))
        self.assertEqual(self.gh.labels[7], {READY, HUMAN})
        self.assertEqual(len(self.escalations(7)), 1)

    def test_the_block_removed_by_hand_after_main_advanced_runs_the_check_on_the_new_base(self):
        d = self.failed(outage(), checked(True))
        old = self.escalations(7)[-1]['key']['base']
        self.ws.base = 'e' * 40  # main advanced while the issue waited
        # A retry of the old input is superseded...
        self.gh.say(7, 'brushtyler', '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertEqual(len(self.runner.calls), 1)
        # ...but the block removed by hand runs the check again, on the current base: never the
        # outcome reused.
        self.gh.labels[7].discard(HUMAN)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(len(self.runner.calls), 2)
        self.assertEqual(self.gh.labels[7], {READY, HUMAN})
        again = self.escalations(7)[-1]
        self.assertEqual((again['class'], again['key']['base']), ('tool_failure', 'e' * 40))
        self.assertNotEqual(again['key']['base'], old)
        # Once the tool is back, the same way leads to the recovery.
        self.gh.labels[7].discard(HUMAN)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertTrue(self.gh.records(7, 'preflight')[-1]['ready'])
        self.assertEqual(self.gh.labels[7], {READY})

    def test_the_block_removed_by_hand_after_the_retry_limit_runs_the_check_again(self):
        d = self.failed(*[outage() for _ in range(MAX_RETRIES)], checked(True))
        for _ in range(MAX_RETRIES):
            self.gh.say(7, 'brushtyler', '/devloop retry')
            self.assertEqual(self.tick(d), [('supervise', 7)])
            self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
        self.gh.say(7, 'brushtyler', '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'limit')
        self.assertEqual(self.gh.labels[7], {READY, HUMAN})
        self.assertEqual(len(self.runner.calls), 1 + MAX_RETRIES)
        # As the answer says: the cause fixed, the label removed, agent:ready kept.
        self.gh.labels[7].discard(HUMAN)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(len(self.runner.calls), 2 + MAX_RETRIES)
        self.assertTrue(self.gh.records(7, 'preflight')[-1]['ready'])
        self.assertEqual(self.gh.labels[7], {READY})

    def test_while_its_escalation_holds_the_issue_nothing_runs(self):
        d = self.failed()
        for _ in range(2):
            self.assertEqual(self.tick(d), [])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.escalations(7)), 1)


class ControlPlaneTests(UnblockCase):
    def test_its_recheck_runs_the_check_again_after_the_recovery(self):
        d = self.make(CHECKS, outage(), checked(True), has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.escalations(7)[-1]['class'], 'tool_failure')
        self.gh.command(7, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
        self.assertTrue(self.gh.records(7, 'preflight')[-1]['ready'])
        self.assertNotIn(HUMAN, self.gh.labels[7])
        self.assertEqual(len(self.unblocks(d)), 1)

    def test_its_resume_after_main_advanced_runs_the_check_again(self):
        d = self.make(CHECKS, outage(), checked(True), has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.ws.base = 'e' * 40  # main advanced: a recheck of the old input is superseded
        self.gh.command(7, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.gh.command(7, RESUME, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
        self.assertEqual(self.gh.labels[7], {READY})
        self.assertEqual(len(self.unblocks(d)), 1)
        # The resume runs no step itself: the next tick runs the check, on the current base.
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(len(self.runner.calls), 2)
        self.assertTrue(self.gh.records(7, 'preflight')[-1]['ready'])
        self.assertEqual(self.gh.labels[7], {READY})
        self.assertEqual(len(self.unblocks(d)), 1)

    def test_its_recheck_of_a_mixed_outcome_is_refused(self):
        d = self.make(CHECKS, checked(False, [tool(), gap('operator_decision')]), has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.gh.command(7, RECHECK, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.unblocks(d), [])
        self.assertEqual(self.gh.labels[7], {READY, HUMAN})


class RenderTests(unittest.TestCase):
    def test_the_record_says_how_the_check_runs_again(self):
        record = dict(normalize_preflight(outage()), hash='h', agent='codex', blocked=False,
                      labeled=0, **{'class': 'tool_failure'})
        body = markdown.render_preflight(record, '> [!NOTE]', language='en')
        self.assertIn('a technical impediment', body)
        self.assertIn('`/devloop retry`', body)
        self.assertEqual(markdown.read_marker(body, 'preflight'), record)


if __name__ == '__main__':
    unittest.main()
