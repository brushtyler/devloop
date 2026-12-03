"""devloop: the section "Merge risk" of the PR description (#825).

The implementer ends the description of the PR (``pr_body``) with the section ``## Merge risk``,
in the project's language: the reversibility, the blast radius if it is wrong and how to notice
it, one sentence each. devloop does not rewrite the description: a fix that changes the risk
gives the section updated in its field ``merge_risk``, which devloop publishes in the comment of
the fix, records in its marker and gives to the reviewers of the next rounds among the previous
rounds, after a ``/devloop fix`` without findings too. The reviewer checks the section in force
against the diff, and a reversibility declared but false is a finding. The verdicts do not
change.
"""

import sys
import unittest
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from devloop import markdown  # noqa: E402
from devloop.context import PROMPT_DIR, format_previous_rounds  # noqa: E402
from devloop.dispatcher import Dispatcher  # noqa: E402
from devloop.redact import TEXT_FIELDS  # noqa: E402
from devloop.schema import DEFAULTS, load_schema, validate, with_defaults  # noqa: E402
from helpers.devloop_fakes import FakeGH  # noqa: E402
from test_devloop import CFG, FIX_PROFILE, FakeRunner, FakeWS, norm, pr, raw_review  # noqa: E402

ITEMS = ('**Reversibility:**', '**Blast radius if it is wrong:**', '**How to notice:**')
RISK = ('- **Reversibilità:** sì, con un revert.\n'
        '- **Raggio d\'azione se è sbagliato:** la review dei fix.\n'
        '- **Come accorgersene:** un rilievo ripetuto nel log.')
FINDING = {'file': 'x.py', 'line': 1, 'title': 'b', 'detail': 'd', 'evidence': 'e',
           'suggested_fix': '', 'security': False}


def flat(text):
    return ' '.join(text.split())


def prompt(name):
    return (PROMPT_DIR / f'{name}.md').read_text(encoding='utf-8')


def quoted(text):
    return '\n'.join('> ' + line for line in text.splitlines())


class ImplementTests(unittest.TestCase):
    def test_the_pr_body_ends_with_the_section_and_its_three_items(self):
        text = prompt('implement')
        body = text[text.index('- `pr_body`:'):text.index('- `acceptance_map`:')]
        self.assertIn('End it with the section `## Merge risk`', body)
        self.assertIn('(`## Rischio del merge` in Italian)', flat(body))
        self.assertIn('its title and its items in $language', flat(body))
        positions = [body.index(item) for item in ITEMS]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('one sentence each, without repeating the rest of the description', flat(body))
        # The reversibility names what a revert does not undo.
        self.assertIn('a step on the host, a migration of state, a change of the format of the '
                      'records', flat(body))
        self.assertIn('`devloop status`', body)
        self.assertIn('The reviewer checks the section against the diff.', flat(body))


class FixTests(unittest.TestCase):
    def test_a_fix_gives_the_section_updated_in_its_field(self):
        text = flat(prompt('fix'))
        field = text[text.index('- `merge_risk`:'):text.index('- `blocked_reason`:')]
        self.assertIn('empty, unless your changes alter it', field)
        self.assertIn('or a finding asks to correct it', field)
        self.assertIn('Then its three items, one sentence each, in $language', field)
        self.assertIn('devloop does not rewrite the description', field)
        self.assertIn('gives it to the reviewers of the next rounds', field)
        self.assertIn('Empty keeps the section in force.', field)
        # Not in the summary, which the reviewers of the next rounds do not receive.
        summary = text[text.index('- `summary`:'):text.index('- `commit_message`:')]
        self.assertNotIn('Merge risk', summary)


class RecordTests(unittest.TestCase):
    FIX = {'summary': 's', 'responses': [], 'head_sha': 'a' * 40}

    def test_the_comment_shows_it_and_the_marker_records_it(self):
        for language, title in (('en', '### Merge risk, updated by this fix'),
                                ('it', '### Rischio del merge, aggiornato da questa correzione')):
            with self.subTest(language=language):
                body = markdown.render_fix(dict(self.FIX, merge_risk='\n' + RISK + '\n'), 'h', 1,
                                           language=language)
                self.assertIn(title, body)
                self.assertIn(RISK, body)
                self.assertEqual(markdown.read_marker(body, 'fix')['merge_risk'], RISK)

    def test_an_empty_one_is_neither_shown_nor_recorded(self):
        for risk in (None, '', '  \n'):
            with self.subTest(risk=risk):
                fix = dict(self.FIX) if risk is None else dict(self.FIX, merge_risk=risk)
                body = markdown.render_fix(fix, 'h', 1)
                self.assertNotIn('Merge risk', body)
                self.assertNotIn('merge_risk', markdown.read_marker(body, 'fix'))

    def test_it_is_redacted_as_the_other_texts_of_the_record(self):
        self.assertIn('merge_risk', TEXT_FIELDS['fix'])


class PreviousRoundsTests(unittest.TestCase):
    def record(self, round_no, risk, **fields):
        """The fix record as the dispatcher reads it back from the marker of its comment."""
        fix = dict({'summary': 's', 'responses': [], 'head_sha': 'a' * 40}, merge_risk=risk,
                   **fields)
        return markdown.read_marker(markdown.render_fix(fix, 'h', round_no), 'fix')

    def test_the_reviewer_receives_it_after_a_fix_of_another_finding(self):
        responses = [{'finding_id': '1/x/R1-1', 'action': 'fixed', 'note': 'Corretto.'}]
        rounds = format_previous_rounds([norm(raw_review('request_changes', [FINDING]))],
                                        [self.record(1, RISK, responses=responses)])
        self.assertIn('- 1/x/R1-1: fixed: Corretto.', rounds)
        self.assertIn('Merge risk updated by this fix (it replaces the section of the PR '
                      'description and those of earlier fixes):\n' + quoted(RISK), rounds)

    def test_the_reviewer_receives_it_after_a_fix_command_without_findings(self):
        requests = [{'comment': 5, 'by': 'brushtyler', 'request': 'Cambia x.'}]
        fix = self.record(0, RISK, requests=requests, **{'from': 'b' * 40})
        for reviews in ([], [norm(raw_review())]):
            with self.subTest(reviews=len(reviews)):
                rounds = format_previous_rounds(reviews, [fix])
                self.assertIn('Cambia x.', rounds)
                self.assertIn(quoted(RISK), rounds)

    def test_without_one_nothing_is_added(self):
        rounds = format_previous_rounds([norm(raw_review('request_changes', [FINDING]))],
                                        [self.record(1, '')])
        self.assertNotIn('Merge risk', rounds)

    def test_the_review_prompt_has_it(self):
        runner = FakeRunner(raw_review())
        d = Dispatcher(CFG, FakeGH(), FakeWS(), runner, log=lambda m: None)
        d._do_review(pr(reviews=[norm(raw_review('request_changes', [FINDING]))],
                        fixes=[self.record(1, RISK, profile=FIX_PROFILE)]))
        ((_, mode, _, text),) = runner.calls
        self.assertEqual(mode, 'review')
        self.assertIn('Merge risk updated by this fix', text)
        self.assertIn(quoted(RISK), text)


class ReviewTests(unittest.TestCase):
    def test_the_reviewer_checks_the_section_against_the_diff(self):
        text = flat(prompt('review'))
        item = text[text.index('10. The section `Merge risk`'):text.index('## Trust policy')]
        self.assertIn('Check it against the diff.', item)
        self.assertIn('A section that does not match the diff is a finding', item)
        self.assertIn('a reversibility it declares that is false', item)
        self.assertIn('a step on the host', item)
        self.assertIn('A missing section is a finding too.', item)
        # After a fix, the latest section a fix gave, among the previous rounds.
        self.assertIn('the latest section a fix gave ("Merge risk updated by this fix", under '
                      '"Previous rounds") replaces it, and you check that one against the diff',
                      item)
        self.assertIn('## Previous rounds', text)
        # It follows item 9, among the things to check, and the description reaches the prompt.
        self.assertLess(text.index('9. The declaration of the actions of the operator'),
                        text.index('10. The section `Merge risk`'))
        self.assertIn('$pr_body', prompt('review'))

    def test_the_verdicts_do_not_change(self):
        verdict = load_schema('review')['properties']['verdict']['enum']
        self.assertEqual(sorted(verdict), ['approve', 'needs_operator', 'request_changes'])


class SchemaTests(unittest.TestCase):
    def test_the_implementer_writes_it_as_text_of_the_pr_body(self):
        self.assertFalse([key for key in load_schema('implement')['properties'] if 'risk' in key])

    def test_the_fix_has_the_field_empty_by_default(self):
        schema = load_schema('fix')
        self.assertEqual(schema['properties']['merge_risk'], {'type': 'string'})
        self.assertIn('merge_risk', schema['required'])
        self.assertEqual(DEFAULTS['fix']['merge_risk'], '')
        # An output written before the field existed is still valid, and keeps the section.
        old = {'status': 'completed', 'summary': 's', 'commit_message': 'c', 'responses': [],
               'acceptance_map': [], 'blocked_reason': ''}
        self.assertEqual(validate(with_defaults('fix', old), load_schema('fix'))['merge_risk'],
                         '')


if __name__ == '__main__':
    unittest.main()
