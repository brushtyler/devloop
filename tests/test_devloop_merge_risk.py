"""devloop: the section "Merge risk" of the PR description (#825).

The implementer ends the description of the PR (``pr_body``) with the section ``## Merge risk``,
in the project's language: the reversibility, the blast radius if it is wrong and how to notice
it, one sentence each. A fix that changes the risk gives the section updated in its summary,
since devloop does not rewrite the description; the reviewer checks the section against the
diff, and a reversibility declared but false is a finding. Rules of the prompts only: the
schemas do not change.
"""

import unittest

from devloop.context import PROMPT_DIR
from devloop.schema import load_schema

ITEMS = ('**Reversibility:**', '**Blast radius if it is wrong:**', '**How to notice:**')


def flat(text):
    return ' '.join(text.split())


def prompt(name):
    return (PROMPT_DIR / f'{name}.md').read_text(encoding='utf-8')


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
    def test_a_fix_gives_the_section_updated_in_its_summary(self):
        text = flat(prompt('fix'))
        summary = text[text.index('- `summary`:'):text.index('- `commit_message`:')]
        self.assertIn('does not rewrite the description of the pull request', summary)
        self.assertIn('When your changes alter its section `Merge risk`', summary)
        self.assertIn('add to the `summary` the section updated, with its three items, and a line '
                      'that says what changes from the description', summary)
        self.assertIn('give the corrected items in the `note` too', summary)


class ReviewTests(unittest.TestCase):
    def test_the_reviewer_checks_the_section_against_the_diff(self):
        text = flat(prompt('review'))
        item = text[text.index('10. The section `Merge risk`'):text.index('## Trust policy')]
        self.assertIn('Check it against the diff.', item)
        self.assertIn('A section that does not match the diff is a finding', item)
        self.assertIn('a reversibility it declares that is false', item)
        self.assertIn('a step on the host', item)
        self.assertIn('A missing section is a finding too.', item)
        # It follows item 9, among the things to check, and the description reaches the prompt.
        self.assertLess(text.index('9. The declaration of the actions of the operator'),
                        text.index('10. The section `Merge risk`'))
        self.assertIn('$pr_body', prompt('review'))

    def test_the_verdicts_do_not_change(self):
        verdict = load_schema('review')['properties']['verdict']['enum']
        self.assertEqual(sorted(verdict), ['approve', 'needs_operator', 'request_changes'])


class SchemaTests(unittest.TestCase):
    def test_the_section_is_text_of_the_pr_body_not_a_field(self):
        for name in ('implement', 'fix'):
            with self.subTest(schema=name):
                properties = load_schema(name)['properties']
                self.assertFalse([key for key in properties if 'risk' in key])


if __name__ == '__main__':
    unittest.main()
