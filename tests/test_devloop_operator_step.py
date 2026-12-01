"""devloop: the actions of the operator a PR declares (``operator_step``, #762).

Implementer and fixer declare in ``operator_step`` what the operator must do on the repository
that devloop does not publish or that the project reserves to the operator (a workflow under
``.github/``, a setting of the repository). The declaration is shown in the PR, in the fix
records and in the notice of a change not published for ``protected_paths``; the reviewer gets
it; and devloop does not merge a PR that declares it until a trusted user confirms it with
``/devloop operator-step done``, a confirmation that holds while the text does not change.
"""

import dataclasses
import unittest

from devloop import markdown, operatorstep
from devloop.context import PROMPT_DIR
from devloop.dispatcher import Dispatcher
from devloop.planning import Action
from devloop.schema import load_schema, validate, with_defaults
from helpers.devloop_fakes import META, FakeGH
from test_devloop import (CFG, SHA1, FakeRunner, FakeWS, finding, fixed, implemented, norm, pr,
                          raw_review)
from test_devloop_merge import AUTO, SUPERVISOR_LOGIN, records
from test_devloop_operator import GitIdentities, NoticeGH
from test_devloop_zero import changes

STEP = 'Aggiungere `npm --prefix backend run test:perf` al workflow `Test`.'
OTHER = 'Aggiungere `npm --prefix backend run test:perf` al workflow `Nightly`.'
DONE = operatorstep.CONFIRM_COMMAND
OPERATOR, READY = 'agent:needs-operator', 'agent:ready-to-merge'


def flat(text):
    return ' '.join(text.split())


class SchemaTests(unittest.TestCase):
    def test_implementer_and_fixer_declare_operator_step(self):
        for name in ('implement', 'fix'):
            with self.subTest(schema=name):
                schema = load_schema(name)
                self.assertIn('operator_step', schema['required'])
                self.assertEqual(schema['properties']['operator_step'], {'type': 'string'})
                # An output written before #762 declares none.
                out = {'status': 'completed', 'summary': 's', 'commit_message': 'c',
                       'acceptance_map': [], 'blocked_reason': '', 'host_step': ''}
                out.update({'pr_title': 't', 'pr_body': 'b'} if name == 'implement'
                           else {'responses': []})
                self.assertEqual(validate(with_defaults(name, out), schema)['operator_step'],
                                 '')

    def test_a_fix_record_carries_the_declaration(self):
        fix = {'summary': 's', 'responses': [], 'head_sha': SHA1, 'operator_step': f'{STEP}\n'}
        body = markdown.render_fix(fix, 'header', 1, language='Italian')
        self.assertEqual(markdown.read_marker(body, 'fix')['operator_step'], STEP)
        self.assertIn('### Azioni dell\'operatore', body)
        self.assertIn('> ' + STEP, body)
        self.assertIn(f'`{DONE}`', body)
        # In English, and in a language without translation.
        for language in ('English', 'French'):
            self.assertIn('### Operator steps',
                          markdown.render_fix(fix, 'header', 1, language=language))
        cleared = markdown.render_fix(dict(fix, operator_step=''), 'header', 1)
        self.assertEqual(markdown.read_marker(cleared, 'fix')['operator_step'], '')
        self.assertNotIn('Operator steps', cleared)


class DeclarationTests(unittest.TestCase):
    def test_the_declaration_of_the_latest_fix_holds(self):
        self.assertEqual(operatorstep.latest(dict(META, operator_step=STEP),
                                             [{'operator_step': ''}]), '')
        self.assertEqual(operatorstep.latest(META, [{'round': 1},
                                                    {'operator_step': f' {STEP}\n'}]), STEP)
        self.assertEqual(operatorstep.latest(dict(META, operator_step=STEP), [{'round': 1}]),
                         STEP)
        self.assertEqual(operatorstep.latest(META, []), '')
        # A declaration that is not text holds the merge all the same.
        self.assertEqual(operatorstep.latest(dict(META, operator_step=3), []),
                         operatorstep.UNREADABLE)

    def test_a_confirmation_holds_while_the_text_does_not_change(self):
        confirmed = operatorstep.confirmed
        self.assertFalse(confirmed(STEP, []))
        self.assertTrue(confirmed(STEP, [('confirm', None)]))
        # The same text declared again by a fix keeps the confirmation.
        self.assertTrue(confirmed(STEP, [('confirm', None), ('step', STEP)]))
        # A changed text voids it, until a new confirmation.
        self.assertFalse(confirmed(STEP, [('confirm', None), ('step', OTHER)]))
        self.assertFalse(confirmed(STEP, [('confirm', None), ('step', OTHER), ('step', STEP)]))
        self.assertTrue(confirmed(STEP, [('confirm', None), ('step', OTHER),
                                         ('confirm', None)]))
        # A confirmation written before any declaration confirms nothing.
        self.assertFalse(confirmed('', [('confirm', None), ('step', STEP)]))
        self.assertFalse(confirmed('', []))

    def test_the_command_is_the_first_line(self):
        self.assertTrue(operatorstep.confirms(DONE))
        self.assertTrue(operatorstep.confirms(f'  {DONE}\nFatto il workflow.'))
        self.assertFalse(operatorstep.confirms(f'Fatto.\n{DONE}'))
        self.assertFalse(operatorstep.confirms('/devloop operator-step'))
        self.assertFalse(operatorstep.confirms(''))


class ImplementTests(unittest.TestCase):
    def implement(self, step, files=None):
        self.gh = FakeGH()
        runner = FakeRunner(dict(implemented(), operator_step=step))
        Dispatcher(CFG, self.gh, FakeWS(files=files) if files else FakeWS(), runner,
                   log=lambda m: None)._do_implement(7)
        return runner.calls[0][3]

    def test_the_pr_records_and_shows_the_declaration(self):
        prompt = self.implement(f'  {STEP}\n')
        (created,) = self.gh.created
        body = created['body']
        self.assertEqual(markdown.read_marker(body, 'pr')['operator_step'], STEP)
        self.assertIn('### Azioni dell\'operatore', body)
        self.assertIn('> ' + STEP, body)
        self.assertIn(f'`{DONE}`', body)
        self.assertIn('`operator_step`', prompt)

    def test_no_declaration_leaves_the_marker_as_before(self):
        self.implement('')
        (created,) = self.gh.created
        self.assertNotIn('operator_step', markdown.read_marker(created['body'], 'pr'))
        self.assertNotIn('Azioni dell\'operatore', created['body'])

    def test_the_notice_of_protected_paths_shows_the_declaration(self):
        self.implement(STEP, files=['a.py', '.github/workflows/test.yml'])
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.gh.labels[7], {OPERATOR})
        notice = self.gh.comments[-1][1]
        self.assertIn('- `.github/workflows/test.yml`', notice)
        self.assertIn('L\'implementer dichiara queste azioni dell\'operatore:', notice)
        self.assertIn('> ' + STEP, notice)
        # Without a declaration, only the paths.
        self.implement('', files=['.github/workflows/test.yml'])
        self.assertNotIn('azioni dell\'operatore', self.gh.comments[-1][1])

    def test_the_notice_of_a_fix_shows_its_declaration(self):
        self.gh = FakeGH()
        first = norm(raw_review('request_changes', [finding()]))
        d = Dispatcher(CFG, self.gh, FakeWS(files=['.github/workflows/test.yml']),
                       FakeRunner(dict(fixed(), operator_step=STEP)), log=lambda m: None)
        d._do_fix(pr(labels=['agent:changes'], reviews=[first]))
        self.assertEqual(self.gh.labels[100], {OPERATOR})
        self.assertIn('> ' + STEP, self.gh.comments[-1][1])

    def test_the_notice_of_a_blocked_implementation_shows_the_declaration(self):
        reason = 'Serve una decisione sulla modifica.'
        for step, shown in ((STEP, True), ('', False)):
            with self.subTest(step=step):
                self.gh = FakeGH()
                runner = FakeRunner(dict(implemented('blocked'), blocked_reason=reason,
                                         operator_step=step))
                Dispatcher(CFG, self.gh, FakeWS(), runner, log=lambda m: None)._do_implement(7)
                self.assertEqual(self.gh.created, [])
                self.assertEqual(self.gh.labels[7], {OPERATOR})
                notice = self.gh.comments[-1][1]
                self.assertIn(reason, notice)
                self.assertEqual('> ' + STEP in notice, shown)
                self.assertEqual('L\'implementer dichiara queste azioni dell\'operatore:'
                                 in notice, shown)

    def test_the_notice_of_a_blocked_fix_shows_the_declaration(self):
        reason = 'Serve una decisione sulla modifica.'
        for step, shown in ((STEP, True), ('', False)):
            with self.subTest(step=step):
                self.gh = FakeGH()
                first = norm(raw_review('request_changes', [finding()]))
                runner = FakeRunner(dict(fixed('blocked'), blocked_reason=reason,
                                         operator_step=step))
                Dispatcher(CFG, self.gh, FakeWS(), runner,
                           log=lambda m: None)._do_fix(pr(labels=['agent:changes'],
                                                          reviews=[first]))
                self.assertIn(OPERATOR, self.gh.labels[100])
                notice = self.gh.comments[-1][1]
                self.assertIn(reason, notice)
                self.assertEqual('> ' + STEP in notice, shown)


class PromptTests(unittest.TestCase):
    def test_the_prompts_describe_operator_step(self):
        for name in ('implement', 'fix', 'review'):
            text = flat((PROMPT_DIR / f'{name}.md').read_text(encoding='utf-8'))
            with self.subTest(prompt=name):
                self.assertIn('`operator_step`', text)
                self.assertIn('`protected_paths`', text)
                self.assertIn('a setting of the repository on GitHub', text)
        for name in ('implement', 'fix'):
            text = flat((PROMPT_DIR / f'{name}.md').read_text(encoding='utf-8'))
            with self.subTest(prompt=name):
                # A criterion that asks for an action of the operator refers to the declaration.
                self.assertIn('A criterion that asks for an action of the operator is met by '
                              'declaring that action in `operator_step`', text)
                self.assertIn('a `reason` that refers to that declaration', text)
        for name in ('fix', 'review'):
            self.assertIn('$operator_step',
                          (PROMPT_DIR / f'{name}.md').read_text(encoding='utf-8'))

    def test_the_review_criterion(self):
        review = flat((PROMPT_DIR / 'review.md').read_text(encoding='utf-8'))
        point = review[review.index('9. The declaration of the actions of the operator'):
                       review.index('## Trust policy')]
        self.assertIn('needs one when, and only when,', point)
        self.assertIn('A declaration missing where one is needed is a blocking finding', point)
        self.assertIn('A declaration where none is needed is only a non-blocking finding', point)
        self.assertIn('met by the declaration in `operator_step` (item 9)', review)

    def test_the_reviewer_and_the_fixer_get_the_declaration(self):
        p = pr()
        p.meta = dict(META, operator_step=STEP)
        gh, runner = FakeGH(), FakeRunner(raw_review())
        gh.labels[100] = set(p.labels)
        Dispatcher(CFG, gh, FakeWS(), runner, log=lambda m: None)._do_review(p)
        prompt = runner.calls[0][3]
        self.assertIn('## Operator steps', prompt)
        self.assertIn('> ' + STEP, prompt)
        # The fixer gets the current one.
        first = norm(raw_review('request_changes', [finding()]))
        p = pr(labels=['agent:changes'], reviews=[first])
        p.meta = dict(META, operator_step=STEP)
        runner = FakeRunner(fixed())
        Dispatcher(CFG, FakeGH(), FakeWS(), runner, log=lambda m: None)._do_fix(p)
        self.assertIn('> ' + STEP, runner.calls[0][3])
        self.assertEqual(operatorstep.format_step(''),
                         'None: the pull request declares no action of the operator '
                         '(`operator_step` is empty).')


class StepGH(NoticeGH):
    """``NoticeGH`` (PR #100, approved and ready) whose marker declares ``step``."""

    def __init__(self, step=STEP):
        super().__init__()
        self.step = step

    def open_prs(self):
        meta = dict(META, operator_step=self.step) if self.step else META
        return [dict(raw, body=markdown.publishable('b', 'pr', meta))
                for raw in super().open_prs()]


class MergeTests(unittest.TestCase):
    """In merge mode "auto", a ready PR with actions of the operator not confirmed is the
    operator's to merge, until a trusted user confirms them."""

    def make(self, cfg=AUTO, step=STEP):
        self.gh, self.ws = StepGH(step), FakeWS(conflicts=())
        self.ws.diff = changes('x.py')
        self.logs = []
        return Dispatcher(cfg, self.gh, self.ws, FakeRunner(), log=self.logs.append,
                          identities=GitIdentities(self.gh))

    def notices(self):
        return [r for r in records(self.gh, 'notice') if r['event'] == 'operator_merge']

    def test_the_pr_waits_for_the_confirmation_then_devloop_merges_it(self):
        d = self.make()
        self.assertEqual(d.tick(), [Action('operator_merge', 100, 'merge mode off')])
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(self.gh.labels[100], {READY, OPERATOR})
        body = self.gh.comments[-1][1]
        self.assertIn('## Il merge spetta all\'operatore', body)
        self.assertIn('la PR dichiara azioni dell\'operatore (`operator_step`', body)
        self.assertIn(f'`{DONE}`', body)
        self.assertEqual(d.tick(), [])
        # Neither a stranger, nor the supervisor, nor a command that is not the first line.
        self.gh.say('stranger', DONE)
        self.gh.say(SUPERVISOR_LOGIN, DONE)
        self.gh.say('brushtyler', f'Fatto.\n{DONE}')
        self.assertEqual(d.tick(), [])
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, STEP)
        # The operator's confirmation releases the label, and the next tick merges.
        self.gh.say('brushtyler', f'{DONE}\nAggiunto al workflow.')
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, '')
        self.assertEqual(d.tick(), [Action('operator_release', 100, 'merge mode auto')])
        self.assertEqual(self.gh.labels[100], {READY})
        self.assertEqual([a.kind for a in d.tick()], ['merge'])
        self.assertEqual(self.gh.merged, [(100, SHA1)])

    def test_without_a_declaration_devloop_merges_at_once(self):
        d = self.make(step='')
        self.assertEqual([a.kind for a in d.tick()], ['merge'])
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        self.assertEqual(self.notices(), [])

    def test_a_fix_that_changes_the_text_needs_a_new_confirmation(self):
        d = self.make()
        self.gh.say('brushtyler', DONE)
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, '')

        def fix(step):
            self.gh.say('brushtyler', markdown.render_fix(
                {'summary': 's', 'responses': [], 'head_sha': SHA1, 'operator_step': step},
                'header', 1))
        # The same text declared again keeps it.
        fix(STEP)
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, '')
        # A new text voids it.
        fix(OTHER)
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, OTHER)
        self.gh.say('brushtyler', DONE)
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, '')
        # A fix that clears the declaration needs none.
        fix('')
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, '')

    def test_the_merge_checks_it_again_just_before(self):
        d = self.make(step='')
        (p,) = d.snapshot().prs
        self.assertEqual(p.merge_mode, 'auto')
        p.meta['operator_step'] = STEP
        d._do_merge(p)
        self.assertEqual(self.gh.merged, [])
        self.assertTrue(any('not merged: it declares actions of the operator' in line
                            for line in self.logs), self.logs)

    def test_only_a_trusted_user_in_person_confirms(self):
        d = self.make()
        self.assertTrue(d._confirms_operator_step('brushtyler'))
        for login in ('stranger', SUPERVISOR_LOGIN, None, ''):
            self.assertFalse(d._confirms_operator_step(login), login)
        # Not even an app listed among the trusted users.
        listed = dataclasses.replace(AUTO, trusted_users=(*AUTO.trusted_users, 'some-app[bot]',
                                                          SUPERVISOR_LOGIN))
        d = self.make(cfg=listed)
        self.assertFalse(d._confirms_operator_step('some-app[bot]'))
        self.assertFalse(d._confirms_operator_step(SUPERVISOR_LOGIN))


if __name__ == '__main__':
    unittest.main()
