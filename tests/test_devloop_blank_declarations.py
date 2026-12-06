"""devloop: a declaration returned as ``""`` declares nothing (#893).

A value of ``host_step``, ``operator_step`` or ``merge_risk`` that, without spaces and line ends,
is empty or made only of quotes (" ' ` “ ” ‘ ’) is absent (decision of the operator on #893):
the dispatcher makes it the empty string when the turn returns, and reads it so in the records
written before. No other word (``-``, ``none``, ``nessuno``, ``n/a``) is absent.
"""

import unittest

from devloop import hoststep, markdown, operatorstep
from devloop.context import format_previous_rounds
from devloop.dispatcher import Dispatcher
from devloop.schema import blank, without_blank_declarations
from helpers.devloop_fakes import META, FakeGH
from test_devloop import CFG, FIX_PROFILE, SHA1, FakeRunner, FakeWS, finding, fixed, implemented, norm, pr, \
    raw_review
# The modules, not their test classes, which discovery would run again here.
import test_devloop_host_step as host_tests
import test_devloop_operator_step as operator_tests
from test_devloop_host_step import ALERT_ISSUE, HostStepGH
from test_devloop_operator_step import OPERATOR, STEP, description, raw_pr

QUOTES = '""'
BLANKS = ('', '  \n', '""', "''", '``', '“”', '‘’', '" "', ' “ ”\n', '"\n"', '""""')
WORDS = ('-', 'none', 'nessuno', 'n/a', '"-"', 'None.')
RISK = ('- **Reversibilità:** sì, con un revert.\n'
        '- **Raggio d\'azione se è sbagliato:** la review dei fix.\n'
        '- **Come accorgersene:** un rilievo ripetuto nel log.')


class BlankTests(unittest.TestCase):
    def test_only_spaces_and_quotes_are_blank(self):
        for text in BLANKS:
            with self.subTest(text=text):
                self.assertTrue(blank(text))
        for text in WORDS + (STEP,):
            with self.subTest(text=text):
                self.assertFalse(blank(text))

    def test_the_output_of_a_turn_loses_its_blank_declarations(self):
        out = dict(fixed(), host_step=QUOTES, operator_step='“ ”', merge_risk="''")
        self.assertEqual({k: without_blank_declarations('fix', out)[k]
                          for k in ('host_step', 'operator_step', 'merge_risk')},
                         {'host_step': '', 'operator_step': '', 'merge_risk': ''})
        out = dict(implemented(), host_step=QUOTES, operator_step='none')
        self.assertEqual(without_blank_declarations('implement', out),
                         dict(out, host_step=''))
        # Other schemas and other fields stay as they are.
        review = raw_review()
        self.assertIs(without_blank_declarations('review', review), review)
        self.assertEqual(without_blank_declarations('fix', dict(fixed(), summary=QUOTES))
                         ['summary'], QUOTES)

    def test_a_record_written_before_declares_nothing(self):
        self.assertEqual(hoststep.latest(dict(META, host_step=STEP), [{'host_step': QUOTES}]),
                         '')
        self.assertEqual(operatorstep.latest(dict(META, operator_step=QUOTES), []), '')
        self.assertEqual(operatorstep.latest(META, [{'operator_step': '“”'}]), '')
        # A word is a declaration, as before.
        self.assertEqual(operatorstep.latest(META, [{'operator_step': ' none\n'}]), 'none')
        fix = {'round': 1, 'summary': 's', 'responses': [], 'head_sha': SHA1,
               'merge_risk': QUOTES}
        rounds = format_previous_rounds([norm(raw_review('request_changes', [finding()]))],
                                        [fix])
        self.assertNotIn('Merge risk', rounds)
        self.assertNotIn(QUOTES, rounds)
        self.assertIn('Merge risk', format_previous_rounds(
            [norm(raw_review('request_changes', [finding()]))], [dict(fix, merge_risk=RISK)]))


class FixTurnTests(unittest.TestCase):
    """A fix that returns ``""`` in the three fields, through the dispatcher with the fakes."""

    def fix(self, **fields):
        self.gh = FakeGH()
        meta = dict(META, acceptance_map=[])
        self.gh.any_prs = {100: raw_pr(description(meta))}
        p = pr(labels=['agent:changes'], reviews=[norm(raw_review('request_changes',
                                                                  [finding()]))])
        p.meta = meta
        Dispatcher(CFG, self.gh, FakeWS(), FakeRunner(dict(fixed(), **fields)),
                   log=lambda m: None)._do_fix(p)
        (body,) = [b for _, b in self.gh.comments if markdown.read_marker(b, 'fix')]
        return body

    def test_quotes_declare_nothing_and_keep_the_merge_risk(self):
        body = self.fix(host_step=QUOTES, operator_step=QUOTES, merge_risk=QUOTES)
        record = markdown.read_marker(body, 'fix')
        self.assertEqual(record['host_step'], '')
        self.assertEqual(record['operator_step'], '')
        self.assertNotIn('merge_risk', record)
        for title in ('Passo sull\'host', 'Azioni dell\'operatore', 'Rischio del merge'):
            self.assertNotIn(title, body)
        self.assertNotIn('> ' + QUOTES, body)
        # The description, with no declaration before, is not rewritten.
        self.assertEqual(getattr(self.gh, 'pr_edits', []), [])
        # Read back, the record declares nothing.
        self.assertEqual(hoststep.latest(META, [record]), '')
        self.assertEqual(operatorstep.latest(META, [record]), '')

    def test_a_real_text_declares_them_as_before(self):
        body = self.fix(host_step=STEP, operator_step=STEP, merge_risk=RISK)
        record = markdown.read_marker(body, 'fix')
        self.assertEqual(record['host_step'], STEP)
        self.assertEqual(record['operator_step'], STEP)
        self.assertEqual(record['merge_risk'], RISK)
        for title in ('Passo sull\'host', 'Azioni dell\'operatore', 'Rischio del merge'):
            self.assertIn(title, body)


class OperatorMergeTests(unittest.TestCase):
    """A PR whose operator_step is ``""`` is merged at once, not left to the operator."""

    make = operator_tests.MergeTests.make
    notices = operator_tests.MergeTests.notices

    def test_a_fix_with_quotes_does_not_wait_for_the_operator(self):
        d = self.make(step='')
        # A fix record that carries ``""``, as one written before #893.
        self.gh.say('brushtyler', markdown.publishable(
            'fix', 'fix', {'round': 1, 'head_sha': SHA1, 'responses': [],
                           'profile': FIX_PROFILE, 'operator_step': QUOTES}))
        self.assertEqual(d.snapshot().prs[0].operator_step_pending, '')
        self.assertEqual([a.kind for a in d.tick()], ['merge'])
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        self.assertNotIn(OPERATOR, self.gh.labels[100])
        self.assertEqual(self.notices(), [])

    def test_a_marker_with_quotes_does_not_wait_for_the_operator(self):
        d = self.make(step=QUOTES)
        self.assertEqual([a.kind for a in d.tick()], ['merge'])
        self.assertEqual(self.gh.merged, [(100, SHA1)])


class HostMergeTests(unittest.TestCase):
    """A PR whose host_step is ``""`` requests the auto-pin, without a hold."""

    merge = host_tests.HostStepMergeTests.merge

    def test_a_fix_with_quotes_does_not_hold_the_pin(self):
        gh = HostStepGH(step='')
        self.merge(gh, fixes=[{'host_step': QUOTES}])
        self.assertEqual(gh.merged, [(100, SHA1)])
        self.assertEqual(self.pinner.holds, [])
        self.assertEqual(self.pinner.requests, [(100, SHA1)])
        self.assertFalse([b for n, b in gh.comments if n == ALERT_ISSUE])

    def test_a_marker_with_quotes_does_not_hold_the_pin(self):
        gh = HostStepGH(step=QUOTES)
        self.merge(gh)
        self.assertEqual(self.pinner.holds, [])
        self.assertEqual(self.pinner.requests, [(100, SHA1)])


if __name__ == '__main__':
    unittest.main()
