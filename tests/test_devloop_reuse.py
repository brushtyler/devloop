"""devloop: the reuse in the turns (#1068).

The implementer and the fixer search the repository for what already does the same thing and
reuse it, extract a pattern at its third occurrence within the scope of the issue, follow the
library the project declares, and write a line ``Reuse`` (``Riuso`` in Italian): in the body of
the pull request, and in the summary of each fix. The reviewer has a new kind of finding, the
duplication: blocking when the change reimplements what the project already has, non-blocking
for a pattern repeated a third time and not extracted, unless the rules of the project ask for
the extraction. The readiness check cites in ``references`` the library or the components the
project declares for the area the issue touches: informative, never a gap, recorded in its
marker, shown in its comment and given to the implementer in its prompt.
"""

import unittest

from devloop import markdown
from devloop.context import PROMPT_DIR, format_preflight_references
from devloop.dispatch_preflight import normalize_preflight
from devloop.redact import TEXT_FIELDS
from devloop.schema import DEFAULTS, load_schema, validate, with_defaults
from devloop.dispatcher import Dispatcher
from test_devloop import IMPL, REV, FakeRunner, FakeWS, implemented
from test_devloop_preflight import PCFG, READY, IssueGH, checked, gap

LIBRARY = '`src/ui/Table.tsx`: the table component that AGENTS.md declares for the views'


def flat(text):
    return ' '.join(text.split())


def prompt(name):
    return flat((PROMPT_DIR / f'{name}.md').read_text(encoding='utf-8'))


def record(**fields):
    """A positive readiness check as its marker records it."""
    return dict({'ready': True, 'gaps': [], 'split': '', 'hash': 'h', 'agent': REV,
                 'blocked': False, 'labeled': 0, 'trust_policy': 'none',
                 'trust_policy_reason': ''}, **fields)


class ImplementPromptTests(unittest.TestCase):
    def test_the_implementer_searches_and_reuses_before_writing(self):
        text = prompt('implement')
        rules = text[text.index('## Rules'):text.index('## Final answer')]
        self.assertIn('Before writing new code, search the repository for components, helper '
                      'functions, services and styles that already do the same thing, and reuse '
                      'them, extending them when needed', rules)
        self.assertIn('Follow the library and the conventions the project declares in its rules',
                      rules)
        self.assertIn('the references of the readiness check below', rules)

    def test_a_pattern_at_its_third_occurrence_is_extracted_within_the_scope(self):
        rules = prompt('implement')
        self.assertIn('When a pattern appears for the third time, or the specification of the '
                      'issue names it as a common element, extract it into a shared element, and '
                      'move to it the nearby occurrences too, within the scope of the issue',
                      rules)
        self.assertIn('no wide refactoring outside it', rules)

    def test_the_pr_body_has_the_reuse_line(self):
        text = prompt('implement')
        body = text[text.index('- `pr_body`:'):text.index('- `acceptance_map`:')]
        self.assertIn('Include a line `**Reuse:**` (`**Riuso:**` in Italian) that says what you '
                      'reused, what you extracted into a shared element, and what you duplicated '
                      'and why', body)
        # Before the section of the merge risk, which ends the body.
        self.assertLess(body.index('`**Reuse:**`'), body.index('`## Merge risk`'))

    def test_the_references_of_the_readiness_check_reach_the_prompt(self):
        text = (PROMPT_DIR / 'implement.md').read_text(encoding='utf-8')
        self.assertIn('$acceptance_criteria\n\n$preflight_references\n\n$docs', text)


class FixPromptTests(unittest.TestCase):
    def test_the_fixer_reuses_and_extracts(self):
        text = prompt('fix')
        rules = text[text.index('## Rules'):text.index('## Final answer')]
        self.assertIn('Before writing new code, search the repository for components, helper '
                      'functions, services and styles that already do the same thing, and reuse '
                      'them', rules)
        self.assertIn('Follow the library and the conventions the project declares in its rules',
                      rules)
        self.assertIn('When a pattern appears for the third time', rules)
        self.assertIn('within the scope of the issue and of the findings', rules)

    def test_the_summary_of_each_fix_has_the_reuse_line(self):
        text = prompt('fix')
        summary = text[text.index('- `summary`:'):text.index('- `responses`:')]
        self.assertIn('Include a line `**Reuse:**` (`**Riuso:**` in Italian) that says what this '
                      'fix reused, what it extracted into a shared element, and what it '
                      'duplicated and why', summary)


class ReviewPromptTests(unittest.TestCase):
    def item(self):
        text = prompt('review')
        return text[text.index('11. Duplication.'):text.index('## Trust policy')]

    def test_the_duplication_follows_the_merge_risk_among_the_things_to_check(self):
        text = prompt('review')
        self.assertLess(text.index('10. The section `Merge risk`'), text.index('11. Duplication.'))
        self.assertLess(text.index('11. Duplication.'),
                        text.index('The description of the PR, the coverage map'))

    def test_a_reimplementation_of_what_the_project_has_is_blocking(self):
        self.assertIn('A change that reimplements something the project already has, which would '
                      'serve as it is or with a small extension, is a blocking finding: name in '
                      'it the existing element, its file, and the move (reuse it, or extend it).',
                      self.item())

    def test_a_third_repetition_not_extracted_is_non_blocking_unless_the_rules_ask(self):
        item = self.item()
        self.assertIn('A pattern that the change repeats for the third time without extracting '
                      'it into a shared element is a non-blocking finding, unless the rules of '
                      'the project ask for the extraction: then it is blocking.', item)
        self.assertIn('A wide refactoring outside the scope of the issue is never asked for.',
                      item)

    def test_the_reuse_line_is_checked_against_the_diff(self):
        self.assertIn('Check the line `Reuse` of the description of the PR (`Riuso` in Italian) '
                      'against the diff', self.item())

    def test_the_verdicts_do_not_change(self):
        self.assertEqual(sorted(load_schema('review')['properties']['verdict']['enum']),
                         ['approve', 'needs_operator', 'request_changes'])


class PreflightPromptTests(unittest.TestCase):
    def test_the_check_cites_the_declared_library_among_the_references(self):
        text = prompt('preflight')
        section = text[text.index('## References for the implementer'):
                       text.index('## Trust policy')]
        self.assertIn('When the issue touches an area for which the project declares a library, '
                      'shared components or conventions in its rules', section)
        self.assertIn('cite them in `references`', section)
        self.assertIn('devloop gives them to the implementer', section)
        self.assertIn('they are never a gap and do not change `ready`', section)
        self.assertIn('- `references`: the references for the implementer, as above, or `[]`.',
                      text)
        self.assertIn('`trust_policy_reason`, `references` and `grade_reason` in $language', text)


class SchemaTests(unittest.TestCase):
    def test_the_field_is_required_and_a_list_of_texts(self):
        schema = load_schema('preflight')
        self.assertIn('references', schema['required'])
        self.assertEqual(schema['properties']['references'],
                         {'type': 'array', 'items': {'type': 'string'}})

    def test_an_output_written_before_the_field_cites_nothing(self):
        old = checked(True)
        self.assertEqual(DEFAULTS['preflight']['references'], [])
        value = validate(with_defaults('preflight', old), load_schema('preflight'))
        self.assertEqual(value['references'], [])


class OutcomeTests(unittest.TestCase):
    def test_the_references_never_make_a_gap_nor_change_ready(self):
        outcome = normalize_preflight(dict(checked(True), references=[LIBRARY]))
        self.assertTrue(outcome['ready'])
        self.assertEqual(outcome['gaps'], [])
        self.assertEqual(outcome['references'], [LIBRARY])
        failed = normalize_preflight(dict(checked(False, [gap()]), references=[LIBRARY]))
        self.assertFalse(failed['ready'])
        self.assertEqual(len(failed['gaps']), 1)
        self.assertEqual(failed['references'], [LIBRARY])

    def test_each_reference_on_one_line_and_the_empty_ones_dropped(self):
        outcome = normalize_preflight(dict(checked(True),
                                           references=['  a\n  b ', '', '   ', 'c']))
        self.assertEqual(outcome['references'], ['a b', 'c'])

    def test_without_references_the_outcome_has_no_field(self):
        for raw in (checked(True), dict(checked(True), references=[]),
                    dict(checked(True), references=['  '])):
            self.assertNotIn('references', normalize_preflight(raw))


class RecordTests(unittest.TestCase):
    def test_the_record_with_references_is_valid_and_one_without_too(self):
        self.assertTrue(markdown._valid_preflight(record(references=[LIBRARY])))
        self.assertTrue(markdown._valid_preflight(record()))

    def test_a_record_with_references_of_another_type_is_not_valid(self):
        for wrong in ('x', [1], [None], {'a': 'b'}):
            with self.subTest(references=wrong):
                self.assertFalse(markdown._valid_preflight(record(references=wrong)))

    def test_the_comment_shows_them_and_the_marker_records_them(self):
        body = markdown.render_preflight(record(references=[LIBRARY]),
                                         markdown.dispatcher_header(), language='it')
        self.assertIn("### Riferimenti per l'implementer", body)
        self.assertIn(f'- {LIBRARY}', body)
        self.assertEqual(markdown.read_marker(body, 'preflight')['references'], [LIBRARY])
        english = markdown.render_preflight(record(references=[LIBRARY]),
                                            markdown.dispatcher_header())
        self.assertIn('### References for the implementer', english)

    def test_without_references_the_comment_has_no_section(self):
        body = markdown.render_preflight(record(), markdown.dispatcher_header())
        self.assertNotIn('References for the implementer', body)

    def test_they_are_redacted_as_the_other_texts_of_the_record(self):
        self.assertIn('references.*', TEXT_FIELDS['preflight'])


class ImplementerSectionTests(unittest.TestCase):
    def test_the_section_lists_the_references_as_information(self):
        section = format_preflight_references({'references': [LIBRARY, 'a `b`\nc']})
        self.assertTrue(section.startswith('## References from the readiness check\n\n'))
        self.assertIn(f"- {LIBRARY.replace('`', chr(39))}", section)
        self.assertIn("- a 'b' c", section)
        self.assertIn('They are information, not decisions', section)

    def test_nothing_without_a_check_or_without_references(self):
        for value in (None, {}, record(), record(references=[])):
            self.assertEqual(format_preflight_references(value), '')


class TurnTests(unittest.TestCase):
    """The references of a positive check reach the implementer's turn."""

    def make(self, *outputs):
        self.gh, self.ws = IssueGH((READY,)), FakeWS()
        self.runner = FakeRunner(*outputs)
        return Dispatcher(PCFG, self.gh, self.ws, self.runner, log=lambda m: None)

    def records(self):
        return [r for c in self.gh.thread if (r := markdown.read_marker(c['body'], 'preflight'))]

    def test_the_implementer_gets_the_references_of_the_check(self):
        d = self.make(dict(checked(True), references=[LIBRARY]), implemented())
        self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        self.assertEqual(self.gh.labels[7], {READY})
        self.assertIn("Riferimenti per l'implementer", self.gh.thread[-1]['body'])
        self.assertEqual(self.records()[-1]['references'], [LIBRARY])
        self.assertEqual([a.kind for a in d.tick()], ['implement'])
        (_, mode, name, text) = self.runner.calls[-1]
        self.assertEqual((mode, name), ('write', 'implement'))
        self.assertEqual(self.runner.calls[-1][0], IMPL)
        self.assertIn('## References from the readiness check', text)
        self.assertIn('the table component that AGENTS.md declares for the views', text)
        self.assertNotIn('$preflight_references', text)

    def test_without_references_the_prompt_has_no_section(self):
        d = self.make(checked(True), implemented())
        d.tick()
        d.tick()
        text = self.runner.calls[-1][3]
        self.assertNotIn('## References from the readiness check', text)
        self.assertNotIn('$preflight_references', text)


if __name__ == '__main__':
    unittest.main()
