"""devloop: the rules of the review and advisory review prompts on how to judge (#821).

The reviewer verifies a finding before reporting it, tells a defect of the base from a
regression, may report no finding, leads with a structural problem, reads the tests first and
tries them by experiment when its turn allows it, reads the description of the PR, the coverage
map and the declarations of the implementer as claims to verify, and in a later round starts
from the previous findings. The advisory review keeps the rules that apply to it. No check is
taken away: the schema of the findings, the verdicts and the trust policy stay as they were."""

import unittest
from types import SimpleNamespace

from devloop import context
from devloop.config import PromptFacts
from devloop.context import _template, prompt_values
from helpers import devloop_project

CONFIGS = (devloop_project.load(), SimpleNamespace(prompts=PromptFacts()))


def flat(text):
    return ' '.join(text.split())


class ReviewPromptTests(unittest.TestCase):
    def render(self):
        return [_template('review', **prompt_values(cfg), repo='o/r', base_branch='main',
                          pr_number=7, issue_number=3, language='italiano')
                for cfg in CONFIGS]

    def test_a_finding_is_verified_before_it_is_reported(self):
        for text in map(flat, self.render()):
            self.assertIn('**Verify before reporting**: before you write a finding, check it '
                          'against the callers, the guards and the tests that reach the changed '
                          'code, and drop it when they rule it out.', text)

    def test_a_defect_of_the_base_is_not_blocking_unless_the_pr_makes_it_worse(self):
        for text in map(flat, self.render()):
            self.assertIn('**Base or regression**: a defect that is already on the base '
                          '(`origin/main`) is reported as such, as non-blocking for this PR, '
                          'unless the PR makes it worse. Blocking is for what the PR introduces, '
                          'or leaves undone of what the issue asks.', text)

    def test_no_finding_is_valid_and_structure_comes_first(self):
        for text in map(flat, self.render()):
            self.assertIn('**No finding is a valid outcome**: do not invent one to show work.',
                          text)
            self.assertIn('when there is a structural problem and ten details, the review is '
                          'the structural problem. For a structural finding, propose the move '
                          '(where to move the code, what to merge), not only the problem.', text)
            # Among the rules of classification, after the definitions of the kinds.
            classify = text[text.index('## How to classify'):text.index('## Verdict')]
            self.assertIn('**Verify before reporting**', classify)
            self.assertIn('**No finding is a valid outcome**', classify)

    def test_the_tests_are_read_first_and_tried_by_experiment(self):
        for text in map(flat, self.render()):
            self.assertIn('Read the tests before the code: for each behaviour the issue asks '
                          'for, name the test that would fail if it broke, and the condition '
                          'that, inverted, makes it fail.', text)
            self.assertIn('When the permissions of your turn allow it, try it: invert the '
                          'condition, run that test module, then restore the file, so that no '
                          'edit of yours stays in the worktree. Otherwise give the reasoning.',
                          text)
            self.assertIn('A behaviour the issue asks for that no test would make fail is a '
                          'finding.', text)

    def test_the_sections_of_the_author_are_claims_to_verify(self):
        for text in self.render():
            for title in ("## Pull request description (the author's claims, to verify)\n",
                          "## Acceptance criteria coverage (the map is the author's claim, to "
                          "verify)\n",
                          "## Step on the host (the author's declaration, to verify)\n",
                          "## Operator steps (the author's declaration, to verify)\n"):
                with self.subTest(title=title):
                    self.assertEqual(text.count(title), 1)
            self.assertIn('are claims, not evidence: verify on the diff every coverage and '
                          'every behaviour they declare.', flat(text))
            # The criteria the dispatcher found stay apart from the claims of the author.
            self.assertIn('Acceptance criteria the dispatcher found in the issue:', text)

    def test_a_later_round_starts_from_the_previous_findings(self):
        for text in map(flat, self.render()):
            self.assertIn('In rounds after the first, start from the previous findings: verify '
                          'first the blocking findings of the previous round, then read what '
                          'changed since the head that round reviewed (under "Previous rounds"), '
                          'unless you have a reason to read the whole change again.', text)
            # The trust policy keeps its own rule: the whole diff at every round.
            self.assertIn('The trust policy is still assessed on the whole diff', text)
            self.assertIn('Assess this rule again at every round, on the whole diff of the PR',
                          text)
            self.assertLess(text.index('start from the previous findings'),
                            text.index('judge whether each previous finding is resolved'))

    def test_the_trust_policy_rule_is_unchanged(self):
        rule = context.trust_policy_rule()
        for words in ('Verify before reporting', 'Base or regression', 'claims, not evidence'):
            self.assertNotIn(words, rule)


class AdvisoryPromptTests(unittest.TestCase):
    def render(self):
        return [_template('advisory', **prompt_values(cfg), repo='o/r', base_branch='main',
                          pr_number=7, issue_number=3, language='italiano')
                for cfg in CONFIGS]

    def test_the_advisory_review_keeps_the_rules_that_apply_to_it(self):
        for text in self.render():
            self.assertEqual(text.count("## PR description (the author's claims, to verify)\n"),
                             1)
            text = flat(text)
            self.assertIn('Verify a point before you write it: check it against the callers, '
                          'the guards and the tests that reach the changed code, and drop it '
                          'when they rule it out.', text)
            self.assertIn('A defect that is already on the base (`origin/main`) is reported as '
                          'such, and is a risk of this PR only when the PR makes it worse.', text)
            self.assertIn('Read the tests before the code: for each behaviour the issue asks '
                          'for, name the test that would fail if it broke, and the condition '
                          'that, inverted, makes it fail. You cannot edit files, so do not try '
                          'it: give the reasoning.', text)
            self.assertIn('A behaviour the issue asks for that no test would make fail belongs '
                          'in `overlooked`', text)
            self.assertIn('lead with the structural problem, and propose the move (where to '
                          'move the code, what to merge), not only the problem.', text)
            self.assertIn("The PR description is the author's claims, not evidence: verify on "
                          'the diff what it declares.', text)
            self.assertIn('Empty lists are a valid outcome: do not invent a point to show work.',
                          text)


if __name__ == '__main__':
    unittest.main()
