"""devloop: the implement and fix prompts ask for a loop of verification (#822).

For an issue that describes a bug, the implementer writes a test that fails on the base before
the correction and passes after it, and names it. A fix that starts from failing tests or CI
first builds a command that reproduces the failure, then checks falsifiable hypotheses one at a
time, writes the cause found, and adds a regression test where it can. Both remove the debug
output they added, marked so that a search finds it."""

import unittest
from types import SimpleNamespace

from devloop.config import PromptFacts
from devloop.context import _template, prompt_values
from helpers import devloop_project

CONFIGS = (devloop_project.load(), SimpleNamespace(prompts=PromptFacts()))


def flat(text):
    return ' '.join(text.split())


class PromptTests(unittest.TestCase):
    def render(self, name, **values):
        return [flat(_template(name, **prompt_values(cfg), **values)) for cfg in CONFIGS]

    def test_the_implement_prompt_asks_for_a_test_that_fails_before_the_correction(self):
        for text in self.render('implement', issue_number=3, repo='o/r', language='italiano'):
            self.assertIn('When the issue describes a bug, first write a test that reproduces '
                          'it and run it: it must fail on the base, before your correction.',
                          text)
            self.assertIn('Then correct the bug and run the same test: it must pass.', text)
            # In the description of the PR, which the reviewer reads: the summary of an
            # implementation is never published.
            self.assertIn('Name that test in the `pr_body`, with the tests run, and say that it '
                          'failed before the correction.', text)
            self.assertIn('When no automated test can reproduce the bug, say why in the '
                          '`pr_body`, and how you verified the correction instead.', text)

    def test_the_fix_prompt_builds_the_loop_before_any_hypothesis(self):
        for text in self.render('fix', pr_number=7, issue_number=3, repo='o/r',
                                language='italiano'):
            self.assertIn('come from failing tests or CI, build the loop first: a command that '
                          'reproduces the failure seen, deterministic, fast and runnable in this '
                          'turn', text)
            self.assertIn('No hypothesis before it fails as seen.', text)
            self.assertIn('list 3 to 5 falsifiable hypotheses, in order ("if the cause is X, '
                          'changing Y makes the command pass"), and check them one at a time',
                          text)
            self.assertIn('Write the cause you found in the `commit_message` or the `summary`.',
                          text)
            self.assertIn('Add a regression test where a suitable boundary exists; when none '
                          'does, say so in the `summary`.', text)
            # The loop comes after the evidence of the finding is verified (#481).
            self.assertLess(text.index('Before fixing a finding, verify its evidence'),
                            text.index('build the loop first'))

    def test_both_prompts_remove_the_marked_debug_output(self):
        for name, values in (('implement', {'issue_number': 3}),
                             ('fix', {'pr_number': 7, 'issue_number': 3})):
            for text in self.render(name, repo='o/r', language='italiano', **values):
                with self.subTest(prompt=name):
                    self.assertIn('Mark the debug output you add while diagnosing with '
                                  '`TEMP-DEBUG`, and remove every such line before finishing: '
                                  'search for the marker.', text)


if __name__ == '__main__':
    unittest.main()
