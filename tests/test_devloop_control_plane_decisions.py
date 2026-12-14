"""The delegated decisions of the assistant (#1063, ADR 0013, precision of point 2).

- Off by default: ``[delegations] control_plane_decisions``, a switch of its own, needs
  ``[apps.control-plane]``; without both, the ``/devloop decide`` of the app is an untrusted
  author's, read by no prompt.
- With both, the ``/devloop decide <text>`` of the app on an issue, written after the latest
  change of its text and before the takeover, reaches the prompts of the readiness check, of
  the implementer, of its fixes and of the reviewers in a section of its own, apart from the
  decisions of the operator: a new one runs the readiness check again, which may then close the
  gaps it settles. Each prompt says what stays with the operator: the trust policy, ADRs,
  spending and credentials.
- They are never decisions of the operator: not among ``issue_decisions``, nothing for the trust
  policy, and the question to the operator that devloop writes for an ``uncovered`` change
  stays. On an escalation the reader of the commands does not refuse them: they are no command.
"""

import dataclasses
import shutil
import tempfile
import unittest
from pathlib import Path

from devloop import markdown
from devloop.config import ConfigError, DelegationPolicy
from devloop.context import (DELEGATED_HEAD, delegated_decisions, format_delegated_decisions,
                             issue_decisions)
from devloop.dispatcher import Dispatcher
from devloop.planning import plan
from helpers import devloop_project
from test_devloop import CFG, FakeRunner, FakeWS, finding, fixed, norm, pr, raw_review
from test_devloop_control_plane_app import LOGIN, TABLE, with_app
from test_devloop_control_plane_retry import ON, RETRY, UnblockCase
from test_devloop_supervision import HUMAN
from test_devloop_preflight import NEEDS_OPERATOR, PCFG, READY, checked, gap
from test_devloop_trust_decisions import (APPROVAL, DECISIONS, EDITED, HEADER, LATER, NONE,
                                          OPERATOR, SUPERVISOR_LOGIN, TAKEN, TRUST_QUESTION,
                                          WORKING, DecisionGH, PreflightGH, comment, history)

TEXT = 'Il formato è JSON, con le chiavi in inglese.'
DECIDE = f'{HEADER}/devloop decide {TEXT}'
WRITTEN = '2026-11-19T11:00:00Z'


def decision(at=WRITTEN, body=DECIDE, login=LOGIN, updated=None):
    """A ``/devloop decide`` of the app of the control plane, after its attribution header."""
    return comment(at=at, body=body, login=login, updated=updated)


def on(cfg):
    """``cfg`` with ``[apps.control-plane]`` and ``[delegations] control_plane_decisions``."""
    return with_app(dataclasses.replace(
        cfg, delegations=dataclasses.replace(cfg.delegations, control_plane_decisions=True)))


def found(comments, hist=None, login=LOGIN, taken=False):
    return [text for _, text in delegated_decisions(comments, hist or history(), login, WORKING,
                                                    taken=taken)]


class ConfigTests(unittest.TestCase):
    def test_the_delegation_is_off_by_default(self):
        self.assertFalse(DelegationPolicy().control_plane_decisions)
        self.assertFalse(devloop_project.load().delegations.control_plane_decisions)

    def test_the_delegation_needs_the_app_and_is_apart_from_the_unblocks(self):
        overlay = devloop_project.OVERLAY.read_text(encoding='utf-8')
        key = '\n[delegations]\ncontrol_plane_decisions = true\n'
        with self.assertRaisesRegex(ConfigError, r'delegations\.control_plane_decisions: needs '
                                                 r'\[apps\.control-plane\]'):
            devloop_project.load_by_role(_local(self, overlay + key))
        cfg = devloop_project.load_by_role(_local(self, overlay + TABLE + key))
        self.assertTrue(cfg.delegations.control_plane_decisions)
        self.assertFalse(cfg.delegations.control_plane)


def _local(case, text):
    """A local overlay with ``text``, removed after the test ``case``."""
    state = Path(tempfile.mkdtemp())
    case.addCleanup(shutil.rmtree, state)
    local = state / 'config.local.toml'
    local.write_text(text, encoding='utf-8')
    return local


class DelegatedDecisionsTests(unittest.TestCase):
    """Which comments are delegated decisions of the assistant."""

    def test_the_decide_of_the_app_after_its_header_counts_with_its_text(self):
        self.assertEqual(found([decision()]), [TEXT])
        # The text is the rest of the comment, as the supervisor's decide.
        self.assertEqual(found([decision(body=f'{DECIDE}\nSeconda riga.')]),
                         [f'{TEXT}\nSeconda riga.'])
        self.assertEqual(found([decision()], taken=True), [TEXT])

    def test_only_the_app_whose_decisions_count(self):
        for login in (OPERATOR, SUPERVISOR_LOGIN, 'stranger'):
            with self.subTest(login=login):
                self.assertEqual(found([decision(login=login)]), [])
        # Without the delegation there is no login whose decisions count.
        self.assertEqual(found([decision()], login=None), [])

    def test_only_a_decide_with_its_text(self):
        for body in (f'{HEADER}/devloop decide', f'{HEADER}/devloop accept-defaults',
                     f'{HEADER}/devloop retry {TEXT}', f'{HEADER}{TEXT}',
                     f'{HEADER}/devloop approve {TEXT}'):
            with self.subTest(body=body):
                self.assertEqual(found([decision(body=body)]), [])

    def test_the_bounds_of_time_of_the_decisions_of_the_operator(self):
        # Before the latest change of the text, or in its second: dropped.
        self.assertEqual(found([decision(at=EDITED)]), [])
        self.assertEqual(found([decision()], history(edited='2026-11-19T11:30:00Z')), [])
        # Written, or changed, at or after the takeover: dropped.
        for at, updated in ((TAKEN, None), (LATER, None), (WRITTEN, LATER)):
            with self.subTest(at=at, updated=updated):
                self.assertEqual(found([decision(at=at, updated=updated)]), [])
        # Before the takeover the readiness check reads them all; a review needs the takeover.
        self.assertEqual(found([decision(at=LATER)], history(taken=None)), [TEXT])
        self.assertEqual(found([decision()], history(taken=None), taken=True), [])
        # A history read in part admits none.
        self.assertEqual(found([decision()], history(complete=False)), [])

    def test_they_are_never_decisions_of_the_operator(self):
        trusted = {OPERATOR, LOGIN}
        for body in (DECIDE, f'/devloop approve {TEXT}', APPROVAL):
            with self.subTest(body=body):
                self.assertEqual(issue_decisions([decision(body=body)], history(), trusted,
                                                 {SUPERVISOR_LOGIN}, WORKING), [])

    def test_the_section(self):
        self.assertEqual(format_delegated_decisions([], 'review', enabled=False), '')
        self.assertEqual(format_delegated_decisions([(decision(), TEXT)], 'review',
                                                    enabled=False), '')
        self.assertEqual(format_delegated_decisions([], 'preflight'),
                         DELEGATED_HEAD + 'None: no `/devloop decide` of the app of the control '
                         'plane counts on the issue.')
        for prompt in ('preflight', 'implement', 'fix', 'review'):
            with self.subTest(prompt=prompt):
                text = format_delegated_decisions([(decision(), TEXT)], prompt)
                self.assertTrue(text.startswith(DELEGATED_HEAD))
                self.assertIn(f'### Decision of {LOGIN}, {WRITTEN}\n\n{TEXT}', text)
                flat = ' '.join(text.split())
                self.assertIn('gaps of kind `operator_decision` and `default_available`', flat)
                self.assertIn('outside the trust policy', flat)
                self.assertIn('stay with the operator\'s `/devloop approve`', flat)
                self.assertIn('They are not decisions of the operator', flat)

    def test_what_stays_with_the_operator(self):
        # Point 3 of the approved design: the trust policy, ADRs, spending and credentials stay
        # with the operator's approve, in every prompt. Each exclusion is in the sentence of
        # what they do not decide, and none in the one of their perimeter: dropping one, or
        # moving it into the perimeter, fails.
        reserved = ('`trust_policy` other than `none`', 'an ADR or its approval',
                    'spending (budget, review rounds)', 'credentials and permissions',
                    'every other decision that ADR 0001 or ADR 0002 reserve to the operator')
        for prompt in ('preflight', 'implement', 'fix', 'review'):
            text = ' '.join(format_delegated_decisions([(decision(), TEXT)], prompt).split())
            perimeter = text[text.index('Their perimeter:'):text.index('Outside it')]
            outside = text[text.index('Outside it they decide nothing:'):
                           text.index("stay with the operator's `/devloop approve`.")]
            self.assertIn('outside the trust policy', perimeter)
            for words in reserved:
                with self.subTest(prompt=prompt, reserved=words):
                    self.assertIn(words, outside)
                    self.assertNotIn(words, perimeter)
            for words in ('ADR', 'budget', 'spending', 'credential', 'permission'):
                with self.subTest(prompt=prompt, perimeter=words):
                    self.assertNotIn(words, perimeter)

    def test_out_of_the_perimeter_each_prompt_goes_to_the_operator(self):
        # What each prompt does with a decision beyond its perimeter: never a choice of its own.
        rules = {
            'preflight': 'A gap outside its perimeter stays, whatever the decision says, and '
                         '`trust_policy` `covered` never rests on one of them.',
            'implement': 'When the work needs a decision outside their perimeter and only one '
                         'of them gives it, stop as blocked: that decision is the operator\'s.',
            'fix': 'When a finding or a request needs a decision outside their perimeter and '
                   'only one of them gives it, return `status: "blocked"`: that decision is '
                   'the operator\'s.',
            'review': 'When one of them goes beyond its perimeter and the change relies on it, '
                      'say so in `human_reason`, naming the decision and the part outside its '
                      'perimeter: that point goes to the operator, with `needs_operator` and '
                      '`operator_reason` `decision`.'}
        for prompt, rule in rules.items():
            with self.subTest(prompt=prompt):
                text = ' '.join(format_delegated_decisions([(decision(), TEXT)], prompt).split())
                self.assertIn(rule, text)
                self.assertIn('they count for nothing under "Trust policy"', text)
                self.assertIn('they are not a source `approve` of a `Citation:`', text)


class PreflightTests(unittest.TestCase):
    """The readiness check reads them, and a new one runs it again."""

    def tick(self, output, thread=(), cfg=on(PCFG), kinds=('preflight',)):
        self.gh = getattr(self, 'gh', None) or PreflightGH(thread)
        self.runner = getattr(self, 'runner', None) or FakeRunner()
        self.runner.outputs.append(output)
        self.d = Dispatcher(cfg, self.gh, FakeWS(), self.runner, log=lambda m: None)
        self.assertEqual([a.kind for a in self.d.tick()], list(kinds))
        return self.runner.calls[-1][3]

    def record(self):
        return [r for c in self.gh.thread
                if (r := markdown.read_marker(c['body'], 'preflight'))][-1]

    def test_off_the_decide_of_the_app_reaches_no_prompt(self):
        # Without the key, without the app (a configuration the loader refuses), or with the
        # unblocks of the app alone.
        unblocks = with_app(dataclasses.replace(
            PCFG, delegations=DelegationPolicy(control_plane=True)))
        for cfg in (PCFG, with_app(PCFG), dataclasses.replace(on(PCFG), apps=PCFG.apps),
                    unblocks):
            with self.subTest(cfg=cfg.delegations, app='control-plane' in cfg.apps):
                self.gh = self.runner = None
                prompt = self.tick(checked(False, [gap()]), [decision()], cfg=cfg)
                self.assertNotIn(TEXT, prompt)
                self.assertNotIn(DELEGATED_HEAD, prompt)
                self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})

    def test_the_check_reads_them_apart_from_the_decisions_of_the_operator(self):
        self.gh = self.runner = None
        prompt = self.tick(checked(True), [decision()])
        self.assertIn(f'{DECISIONS}\n\n{NONE}', prompt)
        section = prompt[prompt.index(DELEGATED_HEAD):]
        self.assertIn(f'### Decision of {LOGIN}, {WRITTEN}\n\n{TEXT}', section)
        self.assertIn('is not a gap: do not list it', ' '.join(section.split()))
        self.assertLess(prompt.index(DECISIONS), prompt.index(DELEGATED_HEAD))
        self.assertEqual(self.gh.labels[7], {READY})

    def test_a_new_decision_runs_the_blocked_check_again_which_closes_the_gap(self):
        self.gh = self.runner = None
        prompt = self.tick(checked(False, [gap()]))
        self.assertIn(f'{DELEGATED_HEAD}None', prompt)
        self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})
        self.assertEqual(self.record()['class'], 'operator_decision')
        planned = [(a.kind, a.number) for a in plan(self.d.snapshot(), self.d.cfg)]
        self.assertEqual(planned, [])
        # The assistant decides the gap: the request changed, and the check runs again.
        self.gh.thread.append(decision(at=LATER))
        planned = [(a.kind, a.number) for a in plan(self.d.snapshot(), self.d.cfg)]
        self.assertEqual(planned, [('preflight', 7)])
        prompt = self.tick(checked(True))
        self.assertIn(TEXT, prompt[prompt.index(DELEGATED_HEAD):])
        self.assertTrue(self.record()['ready'])
        self.assertEqual(self.gh.labels[7], {READY})

    def test_an_uncovered_change_still_goes_to_the_operator(self):
        # The question devloop writes itself: no delegated decision closes it.
        self.gh = self.runner = None
        self.tick(checked(True, trust='uncovered', reason='Punto 3.'), [decision()])
        record = self.record()
        self.assertEqual((record['ready'], record['class']), (False, 'operator_decision'))
        self.assertTrue(record['gaps'][0]['description'].startswith(TRUST_QUESTION))
        self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})


class ImplementTests(unittest.TestCase):
    def prompt(self, cfg, thread):
        runner = FakeRunner({'status': 'blocked', 'summary': 's', 'pr_title': 't',
                             'commit_message': 'c', 'pr_body': 'b', 'acceptance_map': [],
                             'host_step': '', 'operator_step': '', 'blocked_reason': 'r',
                             'prerequisite': '', 'blocked_by': 0})
        d = Dispatcher(cfg, DecisionGH(thread, history(taken=None)), FakeWS(), runner,
                       log=lambda m: None)
        d._do_implement(7)
        return runner.calls[0][3]

    def test_the_implementer_gets_them_with_the_delegation_only(self):
        self.assertNotIn(DELEGATED_HEAD, self.prompt(CFG, [decision()]))
        self.assertNotIn(TEXT, self.prompt(CFG, [decision()]))
        prompt = self.prompt(on(CFG), [decision()])
        section = prompt[prompt.index(DELEGATED_HEAD):]
        self.assertIn(f'### Decision of {LOGIN}, {WRITTEN}\n\n{TEXT}', section)
        self.assertIn('Follow them as decisions taken on the issue', ' '.join(section.split()))


class ReviewTests(unittest.TestCase):
    def prompt(self, cfg, thread, hist=None):
        runner = FakeRunner(raw_review())
        d = Dispatcher(cfg, DecisionGH(thread, hist), FakeWS(), runner, log=lambda m: None)
        d._do_review(pr())
        return runner.calls[0][3]

    def test_the_reviewers_get_them_apart_and_ask_no_confirmation_of_the_operator(self):
        self.assertNotIn(DELEGATED_HEAD, self.prompt(CFG, [decision()]))
        prompt = self.prompt(on(CFG), [decision()])
        self.assertIn(f'{DECISIONS}\n\n{NONE}', prompt)
        section = prompt[prompt.index(DELEGATED_HEAD):prompt.index('## Pull request description')]
        self.assertIn(f'### Decision of {LOGIN}, {WRITTEN}\n\n{TEXT}', section)
        flat = ' '.join(section.split())
        self.assertIn('Do not ask for the confirmation of the operator (`needs_operator` with '
                      '`decision`) on a point that one of them settles within its perimeter',
                      flat)
        self.assertIn('When one of them goes beyond its perimeter and the change relies on it, '
                      'say so in `human_reason`', flat)
        self.assertIn('`operator_reason` `decision`', flat)

    def test_a_decision_after_the_takeover_does_not_reach_the_review(self):
        prompt = self.prompt(on(CFG), [decision(at=LATER)])
        self.assertNotIn(TEXT, prompt)
        self.assertIn(f'{DELEGATED_HEAD}None', prompt)


class FixTests(unittest.TestCase):
    """The implementer of a fix gets them too, as the reviewers do: written before the
    takeover, both for the fix of the findings and for the one asked with ``/devloop fix``."""

    def prompt(self, cfg, thread, requested=False):
        runner = FakeRunner(fixed())
        d = Dispatcher(cfg, DecisionGH(thread), FakeWS(), runner, log=lambda m: None)
        if requested:
            p = pr(labels=['agent:review'])
            p.fix_requests = [{'comment': 1, 'by': OPERATOR, 'request': 'Rinomina la chiave.'}]
            d._do_requested_fix(p)
        else:
            d._do_fix(pr(labels=['agent:changes'],
                         reviews=[norm(raw_review('request_changes', [finding()]))]))
        (call,) = runner.calls
        self.assertEqual(call[2], 'fix')
        return call[3]

    def test_the_fix_gets_them_with_the_delegation_only(self):
        for requested in (False, True):
            with self.subTest(requested=requested):
                prompt = self.prompt(CFG, [decision()], requested)
                self.assertNotIn(DELEGATED_HEAD, prompt)
                self.assertNotIn(TEXT, prompt)
                self.assertNotIn('$delegated_decisions', prompt)
                prompt = self.prompt(on(CFG), [decision()], requested)
                self.assertIn(f'{DECISIONS}\n\n{NONE}', prompt)
                self.assertLess(prompt.index(DECISIONS), prompt.index(DELEGATED_HEAD))
                section = prompt[prompt.index(DELEGATED_HEAD):]
                self.assertIn(f'### Decision of {LOGIN}, {WRITTEN}\n\n{TEXT}', section)
                flat = ' '.join(section.split())
                self.assertIn('Follow them as decisions taken on the issue, as the implementer '
                              'did. Do not block again on a choice that one of them settles '
                              'within its perimeter', flat)
                self.assertIn('an ADR or its approval', flat)
                if requested:
                    self.assertIn('Rinomina la chiave.', prompt)

    def test_a_decision_after_the_takeover_does_not_reach_the_fix(self):
        for requested in (False, True):
            with self.subTest(requested=requested):
                prompt = self.prompt(on(CFG), [decision(at=LATER)], requested)
                self.assertNotIn(TEXT, prompt)
                self.assertIn(f'{DELEGATED_HEAD}None', prompt)


class EscalationTests(UnblockCase):
    """On an escalation to the operator the decide of the app is no command: never refused."""

    def test_with_the_delegation_the_decide_of_the_app_is_not_refused(self):
        both = on(ON)
        d = self.make(both)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, f'/devloop decide {TEXT}', login=LOGIN)
        self.assertNotIn(('supervise', 100), self.tick(d))
        self.assertEqual(self.decisions(100), [])
        self.assertEqual(self.gh.labels[100], {HUMAN})
        # Its unblocks still count, the same comments read after it.
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')

    def test_without_it_the_decide_stays_out_of_the_perimeter(self):
        d = self.make(ON)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, f'/devloop decide {TEXT}', login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('fuori dal perimetro dell\'app del piano di controllo', self.answer())


if __name__ == '__main__':
    unittest.main()
