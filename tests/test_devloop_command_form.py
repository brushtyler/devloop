"""devloop: commands almost in their form, and the resumption after ``needs_operator`` (#899).

A comment of a trusted user or of the supervisor whose first line almost writes a command of a
PR in the form devloop accepts (``/devloop operator-step done``, ``/devloop rereview``,
``/devloop fix``, ``/devloop hold``, ``/devloop finding``, ``/devloop veto``, ``/devloop
reconcile``, the commands of an escalation) applies nothing, as before,
and is answered once on the PR with the form accepted, also while the PR waits for the
operator. The escalation of a reviewer's
``needs_operator`` says how to resume, and the same verdict applied again on the same head,
without a request for a new review, says that ``/devloop rereview`` is missing.
"""

import dataclasses
import unittest

from devloop import commandform, markdown, operatorstep
from devloop.conclave import veto_command
from devloop.context import REREVIEW_COMMAND, requests_rereview
from devloop.journal import reconcile_command
from devloop.planning import Action, Snapshot, plan
from devloop.review import finding_commands
from test_devloop import CFG, REV, norm, pr, raw_review
from test_devloop_fix_command import REV_NAME, Case, header
from test_devloop_merge import AUTO, SUPERVISOR_LOGIN, records
import test_devloop_journal as journal_tests
import test_devloop_operator_step as operator_step_tests
from test_devloop_operator_step import DONE, OPERATOR, READY, STEP
from test_devloop_preflight import checked, gap
from test_devloop_quorum import Quorum
import test_devloop_supervision as supervision_tests
from test_devloop_supervision import PREFLIGHT_AUTO, READY as ISSUE_READY, SUPER

ANSWER = 'command_malformed'
TURN = 'turn-3-0a1b2c3d'


def escalations(gh):
    return [r for r in records(gh, 'notice') if r['event'] == 'escalation']


class NearMissTests(unittest.TestCase):
    def test_the_accepted_forms_do_not_change(self):
        # Nothing here is a near miss, and the commands accept what they accepted before.
        for body in (DONE, f'{DONE}\nAggiunto al workflow.', f'  {DONE}  ', '/devloop  '
                     'operator-step   done'):
            with self.subTest(body=body):
                self.assertTrue(operatorstep.confirms(body))
                self.assertIsNone(commandform.near_miss(body))
        for body in (REREVIEW_COMMAND, f'{REREVIEW_COMMAND}\nDecisione presa.'):
            with self.subTest(body=body):
                self.assertTrue(requests_rereview(body))
                self.assertIsNone(commandform.near_miss(body))

    def test_a_command_with_text_on_its_line_is_a_near_miss(self):
        # The case of PR #890: the confirmation with its reason on the same line.
        cases = {
            f'{DONE}: la dichiarazione è vuota, il workflow non serve': DONE,
            '/devloop operator-step: done': DONE,
            '/devloop operator-step done grazie\naltro': DONE,
            header() + f'\n{DONE}': DONE,
            '/devloop rereview: deciso, va bene così': REREVIEW_COMMAND,
            '/devloop rereview la PR va bene': REREVIEW_COMMAND,
            '/devloop  rereview  x': REREVIEW_COMMAND,
        }
        for body, form in cases.items():
            with self.subTest(body=body):
                self.assertFalse(operatorstep.confirms(body))
                self.assertFalse(requests_rereview(body))
                self.assertEqual(commandform.near_miss(body), form)

    def test_other_comments_are_no_near_miss(self):
        for body in ('Fatto.\n' + DONE, '/devloop fix rinomina x', '/devloop rereviewing',
                     '/devloop operator-steps done', '/devloop', 'devloop rereview', '', None,
                     '/devloop retry', '/devloop approve ok'):
            with self.subTest(body=body):
                self.assertIsNone(commandform.near_miss(body))

    def test_the_other_commands_of_a_trusted_user(self):
        # #899, R1-1: the fix, the hold and the release, and the commands of an escalation.
        user = commandform.forms(merge_auto=True)
        cases = {
            '/devloop fix: correggi x': '/devloop fix <request>',
            '/devloop fix': '/devloop fix <request>',
            '/devloop hold': '/devloop hold <reason>',
            '/devloop hold: aspetta il rilascio': '/devloop hold <reason>',
            # The hold of the merge only (#1165).
            '/devloop hold-merge': '/devloop hold-merge <reason>',
            '/devloop hold-merge: confronto visivo': '/devloop hold-merge <reason>',
            '/devloop release: ok': '/devloop release',
            '/devloop retry: di nuovo': '/devloop retry',
            '/devloop decide: si va avanti': '/devloop decide <text>',
            '/devloop grant-round, serve un round': '/devloop grant-round <reason>',
        }
        for body, form in cases.items():
            with self.subTest(body=body):
                self.assertEqual(commandform.near_miss(body, user), form)
        # The forms accepted, a text missing that the escalation reader answers on its own
        # (``missing_text``), and the hold and the release outside the merge mode "auto".
        for body in ('/devloop fix correggi x', '/devloop fix\ncorreggi x',
                     '/devloop hold aspetta', '/devloop release', '/devloop release ok',
                     '/devloop hold-merge confronto visivo',
                     '/devloop retry', '/devloop decide', '/devloop grant-round serve'):
            with self.subTest(body=body):
                self.assertIsNone(commandform.near_miss(body, user))
        for body in ('/devloop hold', '/devloop release: ok', '/devloop hold-merge'):
            with self.subTest(body=body, merge_auto=False):
                self.assertIsNone(commandform.near_miss(body, commandform.forms()))

    def test_the_commands_of_the_supervisor(self):
        # #899, R1-1: the supervisor's rereview has a reason (#491); it confirms nothing (#762).
        supervisor = commandform.forms(supervisor=True, merge_auto=True)
        cases = {
            '/devloop rereview: quote ripristinate': '/devloop rereview <reason>',
            '/devloop fix: correggi x': '/devloop fix <request>',
            '/devloop hold': '/devloop hold <reason>',
            "/devloop escalate: serve l'operatore": '/devloop escalate <reason>',
        }
        for body, form in cases.items():
            with self.subTest(body=body):
                self.assertEqual(commandform.near_miss(body, supervisor), form)
        for body in ('/devloop rereview quote ripristinate', '/devloop rereview',
                     f'{DONE}: fatto', DONE, '/devloop fix correggi x'):
            with self.subTest(body=body):
                self.assertIsNone(commandform.near_miss(body, supervisor))

    def test_the_finding_the_veto_and_the_reconciliation(self):
        # #899, R2-1: before, devloop logged them or ignored them in silence.
        user = commandform.forms()
        supervisor = commandform.forms(supervisor=True)
        finding = '/devloop finding <round/reviewer/ID> resolved|withdrawn <reason>'
        withdrawal = '/devloop finding <round/reviewer/ID> withdrawn <reason>'
        reconcile = '/devloop reconcile <turn> <outcome>'
        cases = {
            '/devloop veto: annulla la decisione': '/devloop veto [<reason>]',
            '/devloop veto, annulla': '/devloop veto [<reason>]',
            '/devloop finding: 1/codex/R1-1 withdrawn motivo': finding,
            '/devloop finding': finding,
            '/devloop finding 1/codex/R1-1 chiuso motivo': finding,
            '/devloop finding 1/codex/R1-1 withdrawn': finding,
            f'/devloop reconcile: {TURN} failed\nNota.': reconcile,
            f'/devloop reconcile {TURN} failed': reconcile,
            f'/devloop reconcile {TURN}\nNota.': reconcile,
            f'/devloop reconcile {TURN} uncertain\nNota.': reconcile,
        }
        for body, form in cases.items():
            with self.subTest(body=body):
                self.assertEqual(commandform.near_miss(body, user), form)
        # The forms accepted do not change.
        for body in ('/devloop veto', '/devloop veto annulla la decisione',
                     '/devloop finding 1/codex/R1-1 withdrawn motivo',
                     '/devloop finding 1/codex/R1-1 resolved motivo\nAltro.',
                     f'/devloop reconcile {TURN} failed\nNota.',
                     header() + f'\n/devloop reconcile {TURN} returned\nNota.'):
            with self.subTest(body=body):
                self.assertIsNone(commandform.near_miss(body, user))
        self.assertIsNotNone(veto_command('/devloop veto'))
        self.assertIsNone(veto_command('/devloop veto: annulla la decisione'))
        self.assertEqual(finding_commands('/devloop finding: 1/codex/R1-1 withdrawn motivo'),
                         [('/devloop finding: 1/codex/R1-1 withdrawn motivo', None)])
        self.assertIsNone(reconcile_command(f'/devloop reconcile: {TURN} failed\nNota.'))
        # The supervisor only withdraws a finding (#820), and neither vetoes nor reconciles.
        self.assertEqual(commandform.near_miss('/devloop finding: 1/codex/R1-1 withdrawn x',
                                               supervisor), withdrawal)
        self.assertEqual(commandform.near_miss('/devloop finding 1/codex/R1-1 resolved x',
                                               supervisor), withdrawal)
        for body in ('/devloop finding 1/codex/R1-1 withdrawn x', '/devloop veto: annulla',
                     f'/devloop reconcile: {TURN} failed\nNota.'):
            with self.subTest(body=body, supervisor=True):
                self.assertIsNone(commandform.near_miss(body, supervisor))
        # A reconciliation with its name in its form but malformed parts: its reader reads it.
        self.assertTrue(commandform.reconcile_parts(f'/devloop reconcile {TURN} failed'))
        self.assertFalse(commandform.reconcile_parts(f'/devloop reconcile: {TURN} failed'))
        self.assertFalse(commandform.reconcile_parts(f'/devloop reconcile {TURN} failed\nN.'))

    def test_the_answer_names_each_comment_and_its_form(self):
        found = [{'comment': 7, 'by': 'brushtyler', 'form': DONE},
                 {'comment': 9, 'by': 'brushtyler', 'form': REREVIEW_COMMAND}]
        body = markdown.render_command_malformed(found, language='Italian')
        self.assertEqual(markdown.read_marker(body, 'command-malformed'), {'comments': [7, 9]})
        self.assertIn('## Comando `/devloop` non applicato', body)
        self.assertIn(f'- il commento 7 di `brushtyler`: la forma è `{DONE}`', body)
        self.assertIn(f'- il commento 9 di `brushtyler`: la forma è `{REREVIEW_COMMAND}`', body)
        self.assertIn('Non è stato applicato niente', body)
        english = markdown.render_command_malformed(found)
        self.assertIn(f'- comment 7 of `brushtyler`: the form is `{DONE}`', english)
        self.assertIn('Nothing was applied', english)
        # A record without comments is not valid.
        self.assertIsNone(markdown.read_marker(
            markdown.publishable('x', 'command-malformed', {'comments': []}),
            'command-malformed'))


class OperatorStepTests(unittest.TestCase):
    """A ready PR whose actions of the operator wait for the confirmation (#762), in merge
    mode "auto"."""

    make = operator_step_tests.MergeTests.make

    def answers(self):
        return records(self.gh, 'command-malformed')

    def test_a_confirmation_with_text_on_its_line_confirms_nothing_and_is_answered_once(self):
        # #899, the case of PR #890: before, devloop ignored it in silence.
        d = self.make()
        self.assertEqual(d.tick(), [Action('operator_merge', 100, 'merge mode off')])
        wrong = self.gh.say('brushtyler', f'{DONE}: la dichiarazione è vuota, non serve')
        snap = d.snapshot()
        self.assertEqual(snap.prs[0].operator_step_pending, STEP)
        self.assertEqual(snap.prs[0].malformed_commands,
                         [{'comment': wrong, 'by': 'brushtyler', 'form': DONE}])
        self.assertEqual(plan(snap, d.cfg), [Action(
            ANSWER, 100, '/devloop command not in its form by brushtyler')])
        d.tick()
        self.assertEqual(self.answers(), [{'comments': [wrong]}])
        body = self.gh.comments[-1][1]
        self.assertIn(f'la forma è `{DONE}`', body)
        self.assertIn('nessun testo dopo il comando', body)
        # Answered once, whatever how many ticks see it; nothing confirmed, nothing merged.
        for _ in range(3):
            self.assertEqual(d.tick(), [])
        self.assertEqual(self.answers(), [{'comments': [wrong]}])
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(self.gh.labels[100], {READY, OPERATOR})
        # The command in its form confirms, as before.
        self.gh.say('brushtyler', f'{DONE}\nLa dichiarazione è vuota, non serve.')
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, '')
        self.assertEqual(d.tick(), [Action('operator_release', 100, 'merge mode auto')])
        self.assertEqual([a.kind for a in d.tick()], ['merge'])
        self.assertEqual(self.answers(), [{'comments': [wrong]}])

    def test_each_near_miss_gets_its_own_answer(self):
        d = self.make()
        d.tick()
        first = self.gh.say('brushtyler', f'{DONE}: uno')
        d.tick()
        second = self.gh.say('brushtyler', '/devloop rereview: due')
        d.tick()
        self.assertEqual(self.answers(), [{'comments': [first]}, {'comments': [second]}])

    def test_only_a_trusted_user_in_person_is_answered(self):
        d = self.make()
        d.tick()
        self.gh.say('stranger', f'{DONE}: fatto')
        self.gh.say('stranger', '/devloop rereview: fatto')
        # The supervisor confirms nothing (#762), and its rereview with its reason is a
        # command of its own (#491).
        self.gh.say(SUPERVISOR_LOGIN, f'{DONE}: fatto')
        self.gh.say(SUPERVISOR_LOGIN, '/devloop rereview la review è fallita')
        self.gh.say('brushtyler', f'Fatto.\n{DONE}: fatto')
        self.assertEqual(d.snapshot().prs[0].malformed_commands, [])
        self.assertNotIn(ANSWER, [a.kind for a in d.tick()])
        self.assertEqual(self.answers(), [])

    def test_the_supervisor_is_answered_with_its_own_forms(self):
        # #899, R1-1: before, its ``/devloop rereview: …`` was ignored in silence.
        d = self.make()
        d.tick()
        wrong = self.gh.say(SUPERVISOR_LOGIN, '/devloop rereview: quote ripristinate')
        self.assertEqual(d.snapshot().prs[0].malformed_commands, [
            {'comment': wrong, 'by': SUPERVISOR_LOGIN, 'form': '/devloop rereview <reason>'}])
        d.tick()
        self.assertEqual(self.answers(), [{'comments': [wrong]}])
        self.assertIn('la forma è `/devloop rereview <reason>`', self.gh.comments[-1][1])

    def test_an_answer_not_signed_by_the_dispatcher_does_not_count(self):
        d = self.make()
        wrong = self.gh.say('brushtyler', f'{DONE}: fatto')
        self.gh.say('stranger', markdown.render_command_malformed(
            [{'comment': wrong, 'by': 'brushtyler', 'form': DONE}]))
        self.assertEqual(d.snapshot().prs[0].malformed_commands,
                         [{'comment': wrong, 'by': 'brushtyler', 'form': DONE}])

    def test_answers_written_meanwhile_are_not_repeated(self):
        d = self.make()
        d.tick()
        self.gh.say('brushtyler', f'{DONE}: fatto')
        (pr,) = d.snapshot().prs
        d._do_command_malformed(pr)
        d._do_command_malformed(pr)
        self.assertEqual(len(self.answers()), 1)
        self.assertIn('  the commands not in their form were answered since the snapshot',
                      self.logs)


class OtherCommandTests(Case):
    """PR #100 in ``agent:review``, merge mode "auto" with the supervisor (#899, R1-1)."""

    def test_a_hold_without_a_reason_and_a_fix_with_a_colon_are_answered(self):
        d = self.make(cfg=AUTO)
        self.approve()
        hold = self.gh.say('brushtyler', '/devloop hold')
        fix = self.gh.say('brushtyler', '/devloop fix: correggi x')
        snap = d.snapshot()
        # Nothing applied, as before.
        self.assertIsNone(snap.prs[0].hold)
        self.assertEqual(snap.prs[0].fix_requests, [])
        self.assertEqual(snap.prs[0].malformed_commands, [
            {'comment': hold, 'by': 'brushtyler', 'form': '/devloop hold <reason>'},
            {'comment': fix, 'by': 'brushtyler', 'form': '/devloop fix <request>'}])
        self.assertIn(Action(ANSWER, 100, '/devloop command not in its form by brushtyler'),
                      plan(snap, AUTO))
        d._do_command_malformed(snap.prs[0])
        self.assertEqual(records(self.gh, 'command-malformed'), [{'comments': [hold, fix]}])
        self.assertEqual(d.snapshot().prs[0].malformed_commands, [])

    def test_a_veto_a_finding_and_a_reconciliation_not_in_their_form_are_answered(self):
        # #899, R2-1: before, the veto was ignored and the finding only logged, in silence.
        d = self.make(cfg=AUTO)
        self.approve()
        veto = self.gh.say('brushtyler', '/devloop veto: annulla la decisione')
        finding = self.gh.say('brushtyler', '/devloop finding: 1/codex/R1-1 withdrawn motivo')
        reconcile = self.gh.say('brushtyler', f'/devloop reconcile: {TURN} failed\nNota.')
        withdrawal = self.gh.say(SUPERVISOR_LOGIN, '/devloop finding 1/codex/R1-1 resolved x')
        snap = d.snapshot()
        # Nothing applied, as before.
        self.assertIsNone(snap.prs[0].veto)
        self.assertEqual(snap.prs[0].commands, [])
        self.assertEqual(d._veto_commands(self.gh.issue_comments(100), 100), [])
        self.assertEqual(snap.prs[0].malformed_commands, [
            {'comment': veto, 'by': 'brushtyler', 'form': '/devloop veto [<reason>]'},
            {'comment': finding, 'by': 'brushtyler',
             'form': '/devloop finding <round/reviewer/ID> resolved|withdrawn <reason>'},
            {'comment': reconcile, 'by': 'brushtyler',
             'form': '/devloop reconcile <turn> <outcome>'},
            {'comment': withdrawal, 'by': SUPERVISOR_LOGIN,
             'form': '/devloop finding <round/reviewer/ID> withdrawn <reason>'}])
        self.assertIn(ANSWER, [a.kind for a in d.tick()])
        self.assertEqual(records(self.gh, 'command-malformed'),
                         [{'comments': [veto, finding, reconcile, withdrawal]}])
        answer = next(b for _, b in self.gh.comments
                      if markdown.read_marker(b, 'command-malformed'))
        self.assertIn(f'- il commento {veto} di `brushtyler`: la forma è '
                      '`/devloop veto [<reason>]`', answer)
        self.assertNotIn(ANSWER, [a.kind for a in d.tick()])
        self.assertEqual(len(records(self.gh, 'command-malformed')), 1)


class ReconcileTests(unittest.TestCase):
    """A ``/devloop reconcile`` with its name in its form but malformed parts on the PR of a
    work with an uncertain turn (#899, R2-1): its reader answers it while the turn waits, the
    dispatcher when none does, never both."""

    setUp = journal_tests.DispatcherJournalTests.setUp
    make = journal_tests.DispatcherJournalTests.make
    journal = journal_tests.DispatcherJournalTests.journal
    crashed_implementation = journal_tests.DispatcherJournalTests.crashed_implementation
    reconcile = journal_tests.DispatcherJournalTests.reconcile

    def answers(self, number):
        found = [markdown.read_marker(c['body'], 'command-malformed')
                 for c in self.gh.thread.get(number, [])]
        return [r for r in found if r is not None]

    def refusals(self, number):
        return [c for c in self.gh.thread.get(number, [])
                if 'Riconciliazione non applicata' in c['body']]

    def test_the_reader_answers_it_while_a_turn_waits_and_the_near_miss_is_not_repeated(self):
        d = self.crashed_implementation()
        (turn,) = self.journal().turns()
        wrong = self.reconcile(100, f'/devloop reconcile {turn} failed')
        self.assertEqual(d._malformed_commands(self.gh.issue_comments(100)), [
            {'comment': wrong, 'by': 'brushtyler', 'form': '/devloop reconcile <turn> <outcome>'}])
        # The reader runs after the snapshot, in the same tick: it refuses and answers.
        snap = Snapshot(prs=[pr()], ready_issues=[], working_issues=[])
        d._reconcile_turns(snap, dry_run=False)
        self.assertEqual(len(self.refusals(100)), 1)
        self.assertEqual(d._malformed_commands(self.gh.issue_comments(100)), [])
        d._do_command_malformed(pr())
        self.assertEqual(self.answers(100), [])
        self.assertIn('  the commands not in their form were answered since the snapshot',
                      self.logs)

    def test_answered_as_a_near_miss_its_reader_does_not_answer_it_again(self):
        d = self.crashed_implementation()
        (turn,) = self.journal().turns()
        wrong = self.reconcile(100, f'/devloop reconcile {turn}\nNota.')
        d._do_command_malformed(pr())
        self.assertEqual(self.answers(100), [{'comments': [wrong]}])
        snap = Snapshot(prs=[pr()], ready_issues=[], working_issues=[])
        d._reconcile_turns(snap, dry_run=False)
        self.assertEqual(self.refusals(100), [])
        self.assertIsNone(self.journal().turns()[turn]['reconciled'])
        # In its form, the reconciliation applies as before.
        self.reconcile(100, f'/devloop reconcile {turn} failed\nUcciso dopo il push.')
        d._reconcile_turns(snap, dry_run=False)
        self.assertEqual(self.journal().turns()[turn]['reconciled']['outcome'], 'failed')
        self.assertEqual(d._malformed_commands(self.gh.issue_comments(100)), [])


class ReviewerDecisionTests(Quorum):
    def test_the_escalation_says_how_to_resume(self):
        # #899: the escalation names the rereview and the change of label.
        self.make(raw_review('needs_operator', human='manca una decisione'), raw_review())
        self.d.tick(), self.d.tick()
        self.assertEqual(self.gh.labels[100], {OPERATOR})
        (escalation,) = escalations(self.gh)
        self.assertEqual(escalation['class'], 'reviewer_decision')
        body = next(b for _, b in self.gh.comments
                    if markdown.read_marker(b, 'notice') == escalation)
        self.assertIn('Un reviewer chiede una decisione dell\'operatore', body)
        self.assertIn('la cui prima riga è `/devloop rereview`', body)
        self.assertIn('la cui prima riga è `/devloop fix`', body)
        self.assertIn('Poi togliere `agent:needs-operator` e mettere `agent:review`.', body)


class ReplayTests(Case):
    """PR #100 whose latest round recorded ``needs_operator`` on its head, back in
    ``agent:review``."""

    def make_decision(self):
        d = self.make()
        self.gh.say('brushtyler', markdown.render_review(
            norm(raw_review('needs_operator', human='Serve una decisione di prodotto.')),
            header(REV_NAME)))
        return d

    def test_the_same_head_back_in_review_without_rereview_says_what_is_missing(self):
        # #899: before, the PR went back to the operator in silence.
        d = self.make_decision()
        self.gh.say('brushtyler', 'Decisione: va bene così.')
        self.assertEqual(plan(d.snapshot(), CFG),
                         [Action('apply_review', 100, 'verdict already recorded')])
        d.tick()
        self.assertEqual(self.gh.labels[100], {OPERATOR})
        (escalation,) = escalations(self.gh)
        self.assertEqual(escalation['class'], 'reviewer_decision')
        body = self.gh.comments[-1][1]
        self.assertEqual(markdown.read_marker(body, 'notice'), escalation)
        self.assertIn('La PR è tornata in `agent:review`', body)
        self.assertIn('Manca il commento con `/devloop rereview` come prima riga.', body)
        self.assertIn('Poi togliere `agent:needs-operator` e mettere `agent:review`.', body)

    def test_a_rereview_almost_in_its_form_is_answered_and_the_verdict_applied_again(self):
        d = self.make_decision()
        wrong = self.gh.say('brushtyler', '/devloop rereview: deciso, va bene così')
        self.assertEqual([a.kind for a in plan(d.snapshot(), CFG)], [ANSWER, 'apply_review'])
        d.tick()
        self.assertEqual(records(self.gh, 'command-malformed'), [{'comments': [wrong]}])
        self.assertEqual(self.gh.labels[100], {OPERATOR})
        self.assertIn('Manca il commento con `/devloop rereview`', self.gh.comments[-1][1])
        # In its form, the request voids the verdict: the head gets a new review.
        self.gh.labels[100] = {'agent:review'}
        self.gh.say('brushtyler', f'{REREVIEW_COMMAND}\nDeciso, va bene così.')
        self.assertEqual([a.kind for a in plan(d.snapshot(), CFG)], ['review'])

    def test_a_command_written_while_the_pr_waits_for_the_operator_is_answered(self):
        # #899, R1-2: the snapshot does not read the thread of a PR in agent:needs-operator,
        # and the plan leaves it to the operator; the answer comes all the same, once.
        d = self.make_decision()
        d.tick()
        self.assertEqual(self.gh.labels[100], {OPERATOR})
        wrong = self.gh.say('brushtyler', '/devloop rereview: deciso')
        snap = d.snapshot()
        self.assertEqual(snap.prs[0].malformed_commands,
                         [{'comment': wrong, 'by': 'brushtyler', 'form': REREVIEW_COMMAND}])
        self.assertEqual(plan(snap, CFG),
                         [Action(ANSWER, 100, '/devloop command not in its form by brushtyler')])
        d.tick()
        self.assertEqual(records(self.gh, 'command-malformed'), [{'comments': [wrong]}])
        for _ in range(2):
            self.assertEqual(d.tick(), [])
        self.assertEqual(records(self.gh, 'command-malformed'), [{'comments': [wrong]}])
        # Nothing else of the PR moved: it stays with the operator.
        self.assertEqual(self.gh.labels[100], {OPERATOR})
        self.assertEqual(len(escalations(self.gh)), 1)


class IssueTests(supervision_tests.Case):
    """#968: a command almost in its form written on an issue that waits for the supervisor or
    the operator is answered there too, once, and applies nothing; as on a PR (#899)."""

    def blocked(self):
        # Issue #7 blocked by its readiness check: a ``preflight_default`` escalation.
        d = self.make(PREFLIGHT_AUTO, checked(False, [gap('default_available', 'JSON')]),
                      has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.gh.labels[7], {ISSUE_READY, SUPER})
        return d

    def answers(self):
        return self.gh.records(7, markdown.COMMAND_MALFORMED)

    def test_a_decide_with_a_colon_is_answered_once_and_a_decide_in_its_form_applied(self):
        # The case of issues #949, #937, #938 and #960: `/devloop decide:` by the supervisor.
        d = self.blocked()
        self.gh.command(7, '/devloop decide: Formato: YAML invece di JSON.')
        wrong = self.gh.threads[7][-1]['id']
        self.assertEqual(self.tick(d), [(ANSWER, 7)])
        self.assertEqual(self.answers(), [{'comments': [wrong]}])
        body = self.gh.threads[7][-1]['body']
        self.assertIn(f'- il commento {wrong} di `{supervision_tests.SUPERVISOR_LOGIN}`: la '
                      'forma è `/devloop decide <text>`', body)
        self.assertIn('Non è stato applicato niente', body)
        # Nothing was applied: the issue stays with the supervisor, without a decision.
        self.assertEqual(self.gh.labels[7], {ISSUE_READY, SUPER})
        self.assertEqual(self.decisions(7), [])
        # Answered once.
        for _ in range(2):
            self.assertEqual(self.tick(d), [])
        self.assertEqual(len(self.answers()), 1)
        # The command in its form is applied, and gets no such answer.
        self.gh.command(7, supervision_tests.DECISION)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'decided')
        self.assertEqual(self.gh.labels[7], {ISSUE_READY})
        self.assertEqual(self.answers(), [{'comments': [wrong]}])

    def test_a_decide_in_its_form_is_not_answered(self):
        d = self.blocked()
        self.gh.command(7, supervision_tests.DECISION)
        self.assertEqual(d.snapshot().malformed_issues, [])
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'decided')
        self.assertEqual(self.answers(), [])

    def test_a_comment_of_an_author_not_trusted_is_not_answered(self):
        d = self.blocked()
        self.gh.command(7, '/devloop decide: Formato: YAML.', login='stranger')
        self.assertEqual(d.snapshot().malformed_issues, [])
        self.assertEqual(self.tick(d), [])
        self.assertEqual(self.answers(), [])
        self.assertEqual(self.gh.labels[7], {ISSUE_READY, SUPER})

    def test_a_trusted_user_is_answered_with_the_commands_of_an_issue(self):
        d = self.blocked()
        self.gh.say(7, 'brushtyler', '/devloop accept-defaults: vanno bene')
        first = self.gh.threads[7][-1]['id']
        self.gh.say(7, 'brushtyler', '/devloop recheck: di nuovo')
        second = self.gh.threads[7][-1]['id']
        # A command of a PR only is no command of an issue: not answered here.
        self.gh.say(7, 'brushtyler', '/devloop fix: correggi x')
        self.assertEqual(d.snapshot().malformed_issues, [{'number': 7, 'found': [
            {'comment': first, 'by': 'brushtyler', 'form': '/devloop accept-defaults'},
            {'comment': second, 'by': 'brushtyler', 'form': '/devloop recheck'}]}])
        self.assertEqual(self.tick(d), [(ANSWER, 7)])
        self.assertEqual(self.answers(), [{'comments': [first, second]}])
        self.assertEqual(self.gh.labels[7], {ISSUE_READY, SUPER})

    def test_the_answer_spends_no_recheck_and_leaves_the_block_to_the_check(self):
        # A command almost in its form and a `/devloop recheck` in the same tick: the answer,
        # published before the check, neither spends the request nor takes the block from the
        # check, whose positive outcome lifts it (#968).
        cfg = dataclasses.replace(supervision_tests.STRICT, preflight=REV)
        d = self.make(cfg, checked(False, [gap('default_available', 'JSON')]), has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.gh.labels[7], {ISSUE_READY, supervision_tests.HUMAN})
        self.gh.say(7, 'brushtyler', '/devloop decide: usa YAML')
        self.gh.say(7, 'brushtyler', '/devloop recheck')
        self.runner.outputs.append(checked(True))
        self.assertEqual(self.tick(d), [(ANSWER, 7), ('preflight', 7)])
        self.assertEqual(len(self.answers()), 1)
        self.assertTrue(self.gh.records(7, 'preflight')[-1]['ready'])
        self.assertEqual(self.gh.labels[7], {ISSUE_READY})
        self.assertEqual([a.kind for a in plan(d.snapshot(), cfg)], ['implement'])

    def test_the_answer_leaves_a_recheck_written_after_it_pending(self):
        # The answer comes first, the request after it: the request still starts a check, and
        # the answer once published keeps the block the check's.
        cfg = dataclasses.replace(supervision_tests.STRICT, preflight=REV)
        d = self.make(cfg, checked(False, [gap('default_available', 'JSON')]), has_pr=False)
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.gh.say(7, 'brushtyler', '/devloop decide: usa YAML')
        self.assertEqual(self.tick(d), [(ANSWER, 7)])
        self.assertTrue(d._preflight_view(7, self.gh.labels[7])['owned'])
        self.gh.say(7, 'brushtyler', '/devloop recheck')
        self.runner.outputs.append(checked(True))
        self.assertEqual(self.tick(d), [('preflight', 7)])
        self.assertEqual(self.gh.labels[7], {ISSUE_READY})

    def test_the_forms_of_an_issue(self):
        user, supervisor = commandform.issue_forms(), commandform.issue_forms(supervisor=True)
        for body, form in {'/devloop retry: ancora': '/devloop retry',
                           '/devloop decide: x': '/devloop decide <text>',
                           '/devloop escalate, serve': '/devloop escalate <reason>',
                           '/devloop recheck ora': '/devloop recheck'}.items():
            with self.subTest(body=body):
                self.assertEqual(commandform.near_miss(body, user), form)
        for body in ('/devloop recheck', '/devloop decide x', '/devloop retry',
                     '/devloop fix: x', '/devloop rereview: x', '/devloop hold'):
            with self.subTest(body=body):
                self.assertIsNone(commandform.near_miss(body, user))
        # The supervisor asks for no new readiness check.
        self.assertEqual(commandform.near_miss('/devloop decide: x', supervisor),
                         '/devloop decide <text>')
        self.assertIsNone(commandform.near_miss('/devloop recheck ora', supervisor))


if __name__ == '__main__':
    unittest.main()
