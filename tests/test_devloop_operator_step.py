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

from devloop import hoststep, markdown, operatorstep
from devloop.acceptance import render_map
from devloop.context import PROMPT_DIR
from devloop.dispatcher import Dispatcher
from devloop.planning import Action
from devloop.schema import load_schema, validate, with_defaults
from helpers.devloop_fakes import META, FakeGH
from test_devloop import (CFG, SHA1, SHA2, FakeRunner, FakeWS, finding, fixed, implemented, norm, pr,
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

    def test_a_rewritten_marker_without_its_fix_record_is_never_confirmed(self):
        # #875: the marker a fix rewrote, whose fix record is not read (deleted, or of an
        # author not recognised): no confirmation holds, fail-closed.
        confirmed, rewritten = operatorstep.confirmed, operatorstep.REWRITTEN
        self.assertFalse(confirmed(rewritten, []))
        self.assertFalse(confirmed(rewritten, [('confirm', None)]))
        self.assertFalse(confirmed(rewritten, [('confirm', None), ('confirm', None)]))
        # Once its record is read, a confirmation after it holds.
        self.assertFalse(confirmed(rewritten, [('confirm', None), ('step', STEP)]))
        self.assertTrue(confirmed(rewritten, [('step', STEP), ('confirm', None)]))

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


PR_TEXT = 'Perché e come.'


def description(meta, language=CFG.language):
    """The description of PR #100 as devloop opens it (``_pr_request``), with the sections of the
    declarations of ``meta``."""
    parts = [PR_TEXT]
    if meta.get('host_step'):
        parts.append(hoststep.render_step(meta['host_step'], language))
    if meta.get('operator_step'):
        parts.append(operatorstep.render_step(meta['operator_step'], language))
    parts += [render_map([], language), 'Closes #7']
    return markdown.publishable('\n\n'.join(parts), 'pr', meta)


def raw_pr(body):
    return {'number': 100, 'title': 't', 'body': body, 'labels': [],
            'headRefName': 'agent/issue-7', 'headRefOid': SHA1, 'state': 'OPEN',
            'author': {'login': 'brushtyler'}, 'isCrossRepository': False}


class FixDeclarationTests(unittest.TestCase):
    """A fix that changes or withdraws the declaration says so in its comment, and devloop
    rewrites the section of the description and the marker it wrote (#875)."""

    def fix(self, before, after, key='operator_step'):
        """The comment of a fix of PR #100, whose marker declares ``before`` in ``key``, that
        declares ``after``."""
        self.gh = FakeGH()
        # As ``_pr_request`` writes it, with the acceptance map.
        meta = dict(META, acceptance_map=[], **({key: before} if before else {}))
        self.gh.any_prs = {100: raw_pr(description(meta))}
        p = pr(labels=['agent:changes'], reviews=[norm(raw_review('request_changes',
                                                                  [finding()]))])
        p.meta = meta
        self.logs = []
        Dispatcher(CFG, self.gh, FakeWS(), FakeRunner(dict(fixed(), **{key: after})),
                   log=self.logs.append)._do_fix(p)
        (body,) = [b for _, b in self.gh.comments if markdown.read_marker(b, 'fix')]
        return body

    def edited(self):
        """The description of the only edit of PR #100."""
        (edit,) = getattr(self.gh, 'pr_edits', [])
        self.assertEqual(edit[0], 100)
        return edit[1]

    def test_a_fix_that_withdraws_the_declaration_says_so(self):
        body = self.fix(STEP, '')
        self.assertEqual(markdown.read_marker(body, 'fix')['operator_step'], '')
        self.assertIn('### Azioni dell\'operatore', body)
        self.assertIn('Questo fix toglie la dichiarazione: la PR non dichiara più azioni '
                      'dell\'operatore, e la sezione «Azioni dell\'operatore» della descrizione '
                      'non vale più.', flat(body))
        self.assertNotIn('> ' + STEP, body)
        # The description loses the section and the marker its declaration.
        edited = self.edited()
        self.assertNotIn('Azioni dell\'operatore', edited)
        self.assertTrue(edited.startswith(PR_TEXT), edited)
        self.assertIn('Closes #7', edited)
        meta = markdown.read_marker(edited, 'pr')
        self.assertNotIn('operator_step', meta)
        # The fix it comes from: its round and its commit.
        self.assertEqual(meta['operator_step_from'], {'round': 1, 'head': SHA2})
        self.assertEqual(meta['implementer'], META['implementer'])

    def test_a_fix_that_changes_the_declaration_says_so(self):
        body = self.fix(STEP, OTHER)
        self.assertIn('Questo fix cambia le azioni dichiarate dalla PR: valgono queste, non '
                      'quelle dichiarate prima.', flat(body))
        self.assertIn('> ' + OTHER, body)
        edited = self.edited()
        self.assertIn('> ' + OTHER, edited)
        self.assertNotIn('> ' + STEP, edited)
        self.assertNotIn('Questo fix', edited)
        self.assertEqual(edited.count('### Azioni dell\'operatore'), 1)
        self.assertEqual(markdown.read_marker(edited, 'pr')['operator_step'], OTHER)
        # A declaration where there was none: a new section, before the acceptance map.
        body = self.fix('', STEP)
        self.assertIn('Questo fix cambia', body)
        edited = self.edited()
        self.assertLess(edited.index('> ' + STEP), edited.index(render_map([], CFG.language)))
        self.assertEqual(markdown.read_marker(edited, 'pr')['operator_step'], STEP)

    def test_a_fix_that_keeps_the_declaration_changes_nothing(self):
        for step in (STEP, ''):
            with self.subTest(step=step):
                body = self.fix(step, step)
                self.assertNotIn('Questo fix', body)
                self.assertEqual(getattr(self.gh, 'pr_edits', []), [])

    def test_a_declaration_the_redaction_leaves_as_published_is_not_a_change(self):
        # R1-2: the marker carries the declaration redacted (#583, #620); a fix that returns it
        # with the host's path that the redaction replaces publishes the same text: its comment
        # does not announce a change, the description is not rewritten, and the marker gets no
        # ``operator_step_from``, which would void a valid confirmation.
        from devloop.redact import RedactingClient
        from helpers.devloop_fakes import FakeIdentities
        from test_devloop_redact import redactor

        class Redacting(FakeIdentities):
            def github(self, actor, permissions=None):
                return RedactingClient(super().github(actor, permissions), self.redactor)

            def login(self, actor):
                return None  # the ambient login, a trusted user, as in ``raw_pr``

        published, raw = 'Copiare `$AGENT_HOME/x.env`.', 'Copiare `/srv/u-ag/x.env`.'
        gh = FakeGH()
        meta = dict(META, acceptance_map=[], operator_step=published)
        gh.any_prs = {100: raw_pr(description(meta))}
        p = pr(labels=['agent:changes'], reviews=[norm(raw_review('request_changes',
                                                                  [finding()]))])
        p.meta = meta
        identities = Redacting(gh)
        identities.redactor = redactor()
        Dispatcher(CFG, gh, FakeWS(), FakeRunner(dict(fixed(), operator_step=raw)),
                   log=lambda _: None, identities=identities)._do_fix(p)
        (body,) = [b for _, b in gh.comments if markdown.read_marker(b, 'fix')]
        self.assertEqual(markdown.read_marker(body, 'fix')['operator_step'], published)
        self.assertIn('> ' + published, body)
        self.assertNotIn('Questo fix', body)
        self.assertEqual(getattr(gh, 'pr_edits', []), [])
        # A real change is still one, compared as published.
        gh.comments = []
        Dispatcher(CFG, gh, FakeWS(), FakeRunner(dict(fixed(), operator_step=raw + ' Poi.')),
                   log=lambda _: None, identities=identities)._do_fix(p)
        (body,) = [b for _, b in gh.comments if markdown.read_marker(b, 'fix')]
        self.assertIn('Questo fix cambia', flat(body))
        ((_, edited),) = gh.pr_edits
        self.assertEqual(markdown.read_marker(edited, 'pr')['operator_step'],
                         published + ' Poi.')
        self.assertNotIn('/srv/u-ag', edited)

    def test_a_description_without_a_valid_marker_is_not_rewritten(self):
        gh = FakeGH()
        gh.any_prs = {100: dict(raw_pr(description(dict(META, operator_step=STEP))),
                                author={'login': 'stranger'})}
        logs = []
        Dispatcher(CFG, gh, FakeWS(), FakeRunner(), log=logs.append)._rewrite_declarations(
            100, CFG.implementer, {'operator_step': OTHER, 'round': 1, 'head': SHA1})
        self.assertEqual(getattr(gh, 'pr_edits', []), [])
        self.assertIn('  PR #100: no devloop marker to rewrite the declarations in', logs)

    def test_a_rewrite_that_fails_is_said_on_the_pr(self):
        # #875: besides the line of the log, a comment of the dispatcher says that the
        # description was not updated and that the record of the fix holds.
        from devloop.github import GitHubError

        class Failing(FakeGH):
            def edit_pr_body(self, number, body):
                raise GitHubError('HTTP 502')

        gh = Failing()
        gh.any_prs = {100: raw_pr(description(dict(META, acceptance_map=[], operator_step=STEP)))}
        logs = []
        Dispatcher(CFG, gh, FakeWS(), FakeRunner(), log=logs.append)._rewrite_declarations(
            100, CFG.implementer, {'operator_step': OTHER, 'round': 2, 'head': SHA2})
        self.assertTrue(any('the declarations of the description not rewritten, the fix record '
                            'holds: HTTP 502' in line for line in logs), logs)
        ((number, notice),) = gh.comments
        self.assertEqual(number, 100)
        self.assertIn('## Descrizione non aggiornata', notice)
        self.assertIn(f'del fix del round 2, commit `{SHA2[:12]}`', flat(notice))
        self.assertIn('Vale il registro del fix.', flat(notice))
        self.assertIsNone(markdown.read_marker(notice, 'fix'))
        # Not when the rewrite succeeds.
        gh = FakeGH()
        gh.any_prs = {100: raw_pr(description(dict(META, acceptance_map=[], operator_step=STEP)))}
        Dispatcher(CFG, gh, FakeWS(), FakeRunner(), log=lambda _: None)._rewrite_declarations(
            100, CFG.implementer, {'operator_step': OTHER, 'round': 2, 'head': SHA2})
        self.assertEqual(gh.comments, [])
        self.assertEqual(len(gh.pr_edits), 1)


class RewriteTests(unittest.TestCase):
    """``markdown.rewrite_declarations`` (#875): only the sections and the marker devloop
    wrote."""

    def test_the_rest_of_the_description_stays(self):
        meta = dict(META, operator_step=STEP)
        body = description(meta).replace(PR_TEXT, PR_TEXT + '\n\nAggiunto a mano.')
        edited = markdown.rewrite_declarations(body, meta, {'operator_step': OTHER, 'round': 2,
                                                            'head': SHA1}, CFG.language)
        self.assertEqual(edited.replace('> ' + OTHER, '> ' + STEP).split('<!--')[0],
                         body.split('<!--')[0])
        self.assertIsNone(markdown.rewrite_declarations(
            body, meta, {'operator_step': STEP, 'round': 2, 'head': SHA1}, CFG.language))

    def test_a_host_step_goes_before_the_actions_of_the_operator(self):
        meta = dict(META, operator_step=STEP)
        edited = markdown.rewrite_declarations(
            description(meta), meta, {'host_step': 'Passo.', 'operator_step': STEP,
                                      'round': 1, 'head': SHA1}, CFG.language)
        self.assertLess(edited.index('### Passo sull\'host'),
                        edited.index('### Azioni dell\'operatore'))
        record = markdown.read_marker(edited, 'pr')
        self.assertEqual((record['host_step'], record['operator_step']), ('Passo.', STEP))
        self.assertIn('host_step_from', record)
        self.assertNotIn('operator_step_from', record)

    def test_a_section_in_english_or_with_windows_line_ends_is_found(self):
        meta = dict(META, operator_step=STEP)
        for body in (description(meta, 'English'), description(meta).replace('\n', '\r\n')):
            edited = markdown.rewrite_declarations(body, meta, {'operator_step': '', 'round': 1,
                                                                'head': SHA1}, CFG.language)
            self.assertNotIn(STEP, edited)
            self.assertIn('Closes #7', edited)

    def test_a_section_in_any_supported_language_is_found(self):
        # R1-3: a PR opened in Italian, a project now in English: the Italian sections are
        # replaced or removed, never left beside new ones.
        meta = dict(META, acceptance_map=[], host_step='Passo.', operator_step=STEP)
        body = description(meta, 'Italian')
        withdrawn = markdown.rewrite_declarations(
            body, meta, {'host_step': '', 'operator_step': '', 'round': 1, 'head': SHA1},
            'English')
        self.assertNotIn('Passo.', withdrawn)
        self.assertNotIn(STEP, withdrawn)
        self.assertNotIn('### Passo sull\'host', withdrawn)
        self.assertNotIn('### Azioni dell\'operatore', withdrawn)
        self.assertTrue(withdrawn.startswith(PR_TEXT), withdrawn)
        self.assertIn('Closes #7', withdrawn)
        record = markdown.read_marker(withdrawn, 'pr')
        self.assertNotIn('host_step', record)
        self.assertNotIn('operator_step', record)
        changed = markdown.rewrite_declarations(
            body, meta, {'host_step': 'Altro passo.', 'operator_step': OTHER, 'round': 1,
                         'head': SHA1}, 'English')
        self.assertNotIn('> Passo.', changed)
        self.assertNotIn('> ' + STEP, changed)
        self.assertIn('> Altro passo.', changed)
        self.assertIn('> ' + OTHER, changed)
        self.assertEqual(changed.count('### Operator steps'), 1)
        self.assertNotIn('### Azioni dell\'operatore', changed)
        self.assertEqual(changed.count('### Step on the host'), 1)
        self.assertNotIn('### Passo sull\'host', changed)
        self.assertLess(changed.index('> Altro passo.'), changed.index('> ' + OTHER))
        # A new section goes before the Italian acceptance map.
        meta = dict(META, acceptance_map=[])
        added = markdown.rewrite_declarations(
            description(meta, 'Italian'), meta, {'operator_step': OTHER, 'round': 1,
                                                 'head': SHA1}, 'English')
        self.assertLess(added.index('> ' + OTHER), added.index(render_map([], 'Italian')))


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

    def test_a_step_after_the_merge_is_a_host_step(self):
        # #1064: installation and real verification on the host happen after the merge: as an
        # `operator_step` they would hold the merge on a step that cannot be done before it.
        for name in ('implement', 'fix'):
            text = flat((PROMPT_DIR / f'{name}.md').read_text(encoding='utf-8'))
            with self.subTest(prompt=name):
                point = text[text.index('- `operator_step`:'):]
                self.assertIn('`operator_step` is only for what must happen before the merge for '
                              'the merge to be safe', point)
                self.assertIn('the approval of a text of an ADR, a credential the CI uses, a '
                              'decision', point)
                self.assertIn('The installation, the activation and the real verification of '
                              'the code of the pull request on the host happen after the merge',
                              point)
                self.assertIn('declare them in `host_step`', point)
                self.assertIn('never in `operator_step`', point)
        review = flat((PROMPT_DIR / 'review.md').read_text(encoding='utf-8'))
        point = review[review.index('9. The declaration of the actions of the operator'):
                       review.index('10. The section `Merge risk`')]
        self.assertIn('An `operator_step` that describes a step possible only after the merge, '
                      'such as the installation, the activation or the real verification of the '
                      'code of the PR on the host, is a blocking finding', point)
        self.assertIn('Propose to move it to `host_step` (item 8)', point)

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
        self.meta = {}  # more fields of the marker

    def open_prs(self):
        meta = dict(META, operator_step=self.step) if self.step else META
        meta = dict(meta, **self.meta)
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

    def test_the_notice_quotes_the_declaration_in_force(self):
        # That of the description, while no fix changes it.
        d = self.make()
        self.assertEqual(d.tick(), [Action('operator_merge', 100, 'merge mode off')])
        body = self.gh.comments[-1][1]
        self.assertIn('(`operator_step`, nella descrizione della PR)', body)
        self.assertIn('La dichiarazione in vigore:\n\n  > ' + STEP, body)

    def test_the_notice_quotes_the_latest_fix_not_the_marker(self):
        d = self.make()
        self.gh.say('brushtyler', markdown.render_fix(
            {'summary': 's', 'responses': [], 'head_sha': SHA1, 'operator_step': OTHER},
            'header', 1))
        self.assertEqual(d.tick(), [Action('operator_merge', 100, 'merge mode off')])
        body = self.gh.comments[-1][1]
        self.assertIn('## Il merge spetta all\'operatore', body)
        self.assertIn(f'(`operator_step`, nel fix del round 1, commit `{SHA1[:12]}`)', body)
        self.assertIn('  > ' + OTHER, body)
        self.assertNotIn('> ' + STEP, body)

    def test_a_rewritten_marker_keeps_the_rule_of_the_confirmation(self):
        # The marker carries the declaration of the fix that changed it (#875): a confirmation
        # written before that fix does not hold, as with the marker of the opening.
        d = self.make(step=OTHER)
        self.gh.meta = {'operator_step_from': {'round': 1, 'head': SHA1}}
        self.gh.say('brushtyler', DONE)
        self.gh.say('brushtyler', markdown.render_fix(
            {'summary': 's', 'responses': [], 'head_sha': SHA1, 'operator_step': OTHER},
            'header', 1))
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, OTHER)
        self.gh.say('brushtyler', DONE)
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, '')

    def test_a_rewritten_marker_without_an_accepted_fix_record_is_not_confirmed(self):
        # #875, fail-closed: the record of the fix that rewrote the marker is not among those
        # accepted (deleted, or of an author not recognised): no confirmation holds, the one
        # before it as well as one after, until that record is read.
        d = self.make(step=OTHER)
        self.gh.meta = {'operator_step_from': {'round': 1, 'head': SHA1}}
        self.gh.say('brushtyler', DONE)
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, OTHER)
        self.gh.say('stranger', markdown.render_fix(
            {'summary': 's', 'responses': [], 'head_sha': SHA1, 'operator_step': OTHER},
            'header', 1))
        self.gh.say('brushtyler', DONE)
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, OTHER)
        self.assertEqual(d.tick(), [Action('operator_merge', 100, 'merge mode off')])
        self.assertEqual(self.gh.merged, [])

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
