"""devloop: acceptance criteria coverage map in agent output and review (#134)."""

import unittest

from devloop import acceptance, markdown, review, schema
from devloop.context import PROMPT_DIR
from devloop.dispatch_preflight import GAP_TEXTS, criteria_gate
from devloop.dispatcher import Dispatcher
from devloop.planning import Action, Snapshot, plan
from helpers.devloop_fakes import FakeGH, SnapshotGH
from test_devloop import (CFG, META, REV, SHA1, FakeRunner, FakeWS, finding, fixed, implemented,
                          norm, pr, raw_review)

ISSUE = """Motivation.

## Requisiti

- [ ] Not a criterion: another section.
1. Neither is this.

## Criteri di accettazione

- [ ] The schemas have `acceptance_map`.
  There are tests.
- [x] The prompt includes the map.
- A plain bullet, a criterion too (#878).

### Notes inside the section

1. A numbered criterion.
2) Another numbered one.

## Dopo

- [ ] Out of the section.
"""

CRITERIA = ['The schemas have `acceptance_map`. There are tests.', 'The prompt includes the map.',
            'A plain bullet, a criterion too (#878).', 'A numbered criterion.',
            'Another numbered one.']

# The section of the criteria of #787, copied by the operator on #878 (comment 7458038741).
ISSUE_787 = """## Criteri di accettazione

- Dopo un turno con test, in `/tmp` non resta niente dell'utente degli agent. Un test lo verifica.
- Il commit del dispatcher dopo un turno riuscito non dipende dallo spazio di `/tmp`.
- `check-host.sh` avverte quando `/tmp` (tmpfs) supera la soglia.

Collegate: #783 (ADR 0011, `PrivateTmp=` e limiti per turno), #746 (memoria dell'host).
"""


def entry(criterion, status='covered', reason='', tests=(('tests/test_x.py', 'test_x'),)):
    return {'criterion': criterion, 'status': status, 'reason': reason,
            'tests': [{'file': f, 'name': n} for f, n in tests]}


def covered_map(criteria=CRITERIA):
    return [entry(c) for c in criteria]


def normalized(raw, criteria=(), acceptance_map=None):
    return review.normalize_review(raw, previous_open=[], round_no=1, max_rounds=3,
                                   head_sha=SHA1, ci='pass', reviewer=REV, criteria=criteria,
                                   acceptance_map=acceptance_map)


class IssueGH(FakeGH):
    """FakeGH whose issue has the given body."""

    def __init__(self, body, **kw):
        super().__init__(**kw)
        self.body = body

    def issue(self, number):
        return dict(super().issue(number), body=self.body)

    def issue_history(self, number):
        return dict(super().issue_history(number), body=self.body)


class SchemaTests(unittest.TestCase):
    def test_implement_and_fix_require_the_map(self):
        for name, output in (('implement', implemented()), ('fix', fixed())):
            with self.subTest(schema=name):
                s = schema.load_schema(name)
                self.assertIn('acceptance_map', s['required'])
                schema.validate(dict(output, acceptance_map=covered_map()), s)
                without = {k: v for k, v in output.items() if k != 'acceptance_map'}
                for bad in (without, dict(output, acceptance_map=[entry('c', status='maybe')]),
                            dict(output, acceptance_map=[dict(entry('c'), extra=1)]),
                            dict(output, acceptance_map=[dict(entry('c'), tests=[{'file': 'x'}])])):
                    with self.assertRaises(schema.SchemaError):
                        schema.validate(bad, s)


class CriteriaTests(unittest.TestCase):
    def test_checkbox_and_numbered_items_of_the_section_in_order(self):
        self.assertEqual(acceptance.acceptance_criteria(ISSUE), CRITERIA)

    def test_english_heading_and_section_end(self):
        body = ('# Title\n\n### Acceptance criteria:\n\n1. One.\n2. Two.\n\n### Other\n\n'
                '3. Three.\n')
        self.assertEqual(acceptance.acceptance_criteria(body), ['One.', 'Two.'])

    def test_no_recognisable_criteria(self):
        for body in (None, '', 'Do the thing.\n\n- [ ] a task, outside any criteria section',
                     'Do the thing.\n\n- a plain bullet, outside any criteria section',
                     '## Criteri di accettazione\n\nOnly text.\n',
                     '## Criteri di accettazione\n\n* * *\n- - -\n',
                     '## Criteri di accettazione\n\n```\n- [ ] in a code block\n```\n'):
            with self.subTest(body=body):
                self.assertEqual(acceptance.acceptance_criteria(body), [])

    def test_the_bullets_of_issue_787_are_three_criteria(self):
        # #878: the section of #787, as the operator copied it on #878 (comment 7458038741).
        self.assertEqual(acceptance.acceptance_criteria(ISSUE_787), [
            'Dopo un turno con test, in `/tmp` non resta niente dell\'utente degli agent. Un test '
            'lo verifica.',
            'Il commit del dispatcher dopo un turno riuscito non dipende dallo spazio di `/tmp`.',
            '`check-host.sh` avverte quando `/tmp` (tmpfs) supera la soglia.'])
        self.assertFalse(acceptance.criteria_gap(ISSUE_787))

    def test_a_bullet_with_indented_sub_bullets_is_one_criterion(self):
        for marker in '-*+':
            with self.subTest(marker=marker):
                body = (f'## Acceptance criteria\n\n{marker} One,\n  {marker} with a detail\n'
                        f'    {marker} and a deeper one\n  continued.\n\n  {marker} After a blank '
                        f'line.\n{marker} Two.\n\nA paragraph.\n\n  {marker} Three.\n')
                self.assertEqual(acceptance.acceptance_criteria(body), [
                    f'One, {marker} with a detail {marker} and a deeper one continued. '
                    f'{marker} After a blank line.', 'Two.', 'Three.'])

    def test_a_sub_item_indented_four_spaces_after_a_blank_line_continues_the_bullet(self):
        # #878: the sub-items of a bullet continue it at any indentation, after a blank line too,
        # a checkbox or a numbered one included.
        for sub in ('- Dettaglio obbligatorio', '* Dettaglio obbligatorio', '1. Dettaglio obbligatorio',
                    '- [ ] Dettaglio obbligatorio'):
            with self.subTest(sub=sub):
                body = f'## Criteri di accettazione\n\n- Uno\n\n    {sub}\n- Due\n'
                self.assertEqual(acceptance.acceptance_criteria(body), [f'Uno {sub}', 'Due'])
        body = '## Criteri di accettazione\n\n- Uno\n  - [ ] dettaglio\n- Due\n'
        self.assertEqual(acceptance.acceptance_criteria(body), ['Uno - [ ] dettaglio', 'Due'])

    def test_bullets_are_criteria_beside_checkbox_and_numbered_items(self):
        # #878: the first-level bullets of the section are criteria whatever other lists it has.
        for body, expected in (
                ('## Criteri di accettazione\n\n- Primo criterio\n- [ ] Secondo criterio\n',
                 ['Primo criterio', 'Secondo criterio']),
                ('## Criteri di accettazione\n\n- [ ] One\n  - detail\n- note\n\nVedi:\n- #1\n',
                 ['One - detail', 'note', '#1']),
                ('## Criteri di accettazione\n\n1. One\n   - detail\n- note\n2. Two\n',
                 ['One - detail', 'note', 'Two'])):
            with self.subTest(body=body):
                self.assertEqual(acceptance.acceptance_criteria(body), expected)
                self.assertFalse(acceptance.criteria_gap(body))

    def test_checkbox_and_numbered_lists_give_the_criteria_of_before(self):
        # #878: a section of checkbox and numbered lists gives the criteria of before: the
        # sub-bullets and the indented lines continue the item above, an item under another one
        # stays a criterion of its own, and text is no criterion.
        for body, expected in (
                ('## Criteri di accettazione\n\n- [ ] One\n  - detail\n\nVedi sopra.\n',
                 ['One - detail']),
                ('## Criteri di accettazione\n\n1. One\n   - detail\n   continued\n2. Two\n',
                 ['One - detail continued', 'Two']),
                ('## Criteri di accettazione\n\n- [x] One\n  - [ ] Two\n   3. Three\n',
                 ['One', 'Two', 'Three']),
                ('## Criteri di accettazione\n\n- [ ] One\n    - [ ] detail\n2) Two\n',
                 ['One - [ ] detail', 'Two'])):
            with self.subTest(body=body):
                self.assertEqual(acceptance.acceptance_criteria(body), expected)
                self.assertFalse(acceptance.criteria_gap(body))

    def test_a_criteria_section_without_criteria_is_a_gap(self):
        for body in ('## Criteri di accettazione\n\nOnly text.\n',
                     '# T\n\n## Acceptance criteria\n\n```\n- [ ] in a code block\n```\n\n## Next'
                     '\n\n- [ ] out of the section\n'):
            with self.subTest(body=body):
                self.assertTrue(acceptance.criteria_gap(body))
        for body in (None, '', 'Do the thing.\n\n- a task', ISSUE, ISSUE_787):
            with self.subTest(body=body):
                self.assertFalse(acceptance.criteria_gap(body))

    def test_the_readiness_check_adds_the_gap_with_its_default(self):
        texts = GAP_TEXTS.texts(CFG.language)
        ready = {'ready': True, 'gaps': [], 'split': ''}
        body = '## Criteri di accettazione\n\nLa cosa è fatta.\n'
        outcome = criteria_gate(ready, body, language=CFG.language)
        self.assertFalse(outcome['ready'])
        self.assertEqual(outcome['gaps'], [
            {'kind': 'default_available', 'description': texts('criteria_gap'), 'code_refs': [],
             'proposed_default': texts('criteria_default'), 'repository_dependent': False}])
        self.assertIn('una per criterio', texts('criteria_default'))
        # The gaps of the agent come first; an issue with criteria, or without the section, has
        # no such gap.
        failed = {'ready': False, 'gaps': [{'kind': 'operator_decision'}], 'split': ''}
        self.assertEqual([g['kind'] for g in criteria_gate(failed, body)['gaps']],
                         ['operator_decision', 'default_available'])
        for other in (ISSUE, ISSUE_787, 'Do the thing.'):
            self.assertIs(criteria_gate(ready, other), ready)
        # A decision recorded on the gap, in whatever language, settles it; one on another gap
        # does not.
        for language in ('English', 'italiano'):
            text = GAP_TEXTS.texts(language)('criteria_gap')
            for record in ({'defaults': [{'description': text}]}, {'gaps': [{'description': text}]}):
                with self.subTest(language=language, record=record):
                    self.assertIs(criteria_gate(ready, body, [record]), ready)
        self.assertFalse(criteria_gate(ready, body, [{'defaults': [{'description': 'x'}]}])['ready'])

    def test_a_fence_closes_only_with_the_same_character_at_least_as_long(self):
        inner = '```'
        body = ('## Criteri di accettazione\n\n1. First.\n\n````markdown\n' + inner + '\n'
                '## Heading of the example\n\n- [ ] in the example\n' + inner + '\n````\n\n'
                '2. Second.\n\n~~~~\n~~~\n```\n- [ ] still in the block\n~~~~~\n'
                '3. Third.\n\n```\n- [ ] closed by a longer fence\n````\n4. Fourth.\n\n'
                '``` not a closing fence\n- [ ] still in the block\n```\n5. Fifth.\n')
        self.assertEqual(acceptance.acceptance_criteria(body),
                         ['First.', 'Second.', 'Third.', 'Fourth.', 'Fifth.'])
        # A backtick line whose info string has a backtick opens no block.
        self.assertEqual(acceptance.acceptance_criteria(
            '## Acceptance criteria\n\n``` a`b\n- [ ] One.\n'), ['One.'])

    def test_latest_map_is_the_latest_fix_that_carries_one(self):
        meta = dict(META, acceptance_map=[entry('a')])
        self.assertEqual(acceptance.latest_map(meta, []), [entry('a')])
        fixes = [{'round': 1, 'acceptance_map': [entry('b')]}, {'round': 2}]  # e.g. pre-#134
        self.assertEqual(acceptance.latest_map(meta, fixes), [entry('b')])
        self.assertIsNone(acceptance.latest_map(META, [{'round': 1}]))
        self.assertIsNone(acceptance.latest_map(meta, [{'acceptance_map': [{'criterion': 1}]}]))


class NormalizeReviewTests(unittest.TestCase):
    def test_not_covered_without_reason_blocks_an_approval(self):
        amap = covered_map()
        amap[1] = entry(CRITERIA[1], status='not_covered', reason='  ', tests=())
        record = normalized(raw_review(), CRITERIA, amap)
        self.assertEqual(record['verdict'], 'request_changes')
        (derived,) = record['blocking_findings']
        self.assertEqual(derived['key'], f'1/{REV}/R1-1')
        # In English by default (#632).
        self.assertIn('Acceptance criterion 2', derived['title'])
        self.assertIn('coverage map', record['note'])

    def test_not_covered_with_reason_is_left_to_the_reviewer(self):
        amap = covered_map()
        amap[1] = entry(CRITERIA[1], status='not_covered', reason='Needs #133.', tests=())
        self.assertEqual(normalized(raw_review(), CRITERIA, amap)['verdict'], 'approve')
        record = normalized(raw_review('request_changes', [finding('weak test')]), CRITERIA, amap)
        self.assertEqual([f['title'] for f in record['blocking_findings']], ['weak test'])

    def test_derived_findings_follow_the_reviewer_ones(self):
        amap = [entry(c, status='not_covered', tests=()) for c in CRITERIA[:2]]
        record = normalized(raw_review('request_changes', [finding()]), CRITERIA[:2], amap)
        self.assertEqual([f['id'] for f in record['blocking_findings']], ['R1-1', 'R1-2', 'R1-3'])
        self.assertEqual(record['blocking_findings'][0]['title'], 'bug')

    def test_missing_or_incomplete_map_blocks_when_the_issue_has_criteria(self):
        for amap in (None, [], covered_map()[:3]):
            with self.subTest(amap=amap):
                record = normalized(raw_review(), CRITERIA, amap)
                self.assertEqual(record['verdict'], 'request_changes')
                self.assertEqual(len(record['blocking_findings']), 1)

    def test_issue_without_criteria_needs_no_map(self):
        for amap in (None, []):
            with self.subTest(amap=amap):
                record = normalized(raw_review(), [], amap)
                self.assertEqual(record['verdict'], 'approve')
                self.assertEqual(record['blocking_findings'], [])
                self.assertEqual(record['note'], '')

    def test_defaults_keep_the_previous_behaviour(self):
        record = review.normalize_review(raw_review(), previous_open=[], round_no=1, max_rounds=3,
                                         head_sha=SHA1, ci='pass', reviewer=REV)
        self.assertEqual(record['verdict'], 'approve')


class DispatcherTests(unittest.TestCase):
    def make(self, runner, body=ISSUE, ws=None):
        self.gh, self.ws = IssueGH(body), ws or FakeWS()
        return Dispatcher(CFG, self.gh, self.ws, runner, log=lambda m: None)

    def test_implementer_receives_the_criteria_and_the_pr_records_its_map(self):
        runner = FakeRunner(implemented(acceptance_map=covered_map()))
        d = self.make(runner)
        d._do_implement(7)
        prompt = runner.calls[0][3]
        self.assertIn('`acceptance_map`', prompt)
        self.assertIn('\n'.join(f'{i}. {c}' for i, c in enumerate(CRITERIA, 1)), prompt)
        body = self.gh.created[0]['body']
        self.assertEqual(markdown.read_marker(body, 'pr')['acceptance_map'], covered_map())
        self.assertIn('### Copertura dei criteri di accettazione', body)
        self.assertIn('`tests/test_x.py`: test_x', body)

    def test_issue_without_criteria_declares_an_empty_map(self):
        runner = FakeRunner(implemented())
        d = self.make(runner, body='Do the thing.')
        d._do_implement(7)
        self.assertIn('no recognisable acceptance criteria', runner.calls[0][3])
        body = self.gh.created[0]['body']
        self.assertEqual(markdown.read_marker(body, 'pr')['acceptance_map'], [])
        self.assertIn('Mappa vuota: nessun criterio di accettazione riconoscibile', body)
        # The review of that PR blocks nothing on the map.
        runner = FakeRunner(raw_review())
        d = self.make(runner, body='Do the thing.')
        p = pr()
        p.meta = dict(META, acceptance_map=[])
        self.gh.labels[100] = set(p.labels)
        d._do_review(p)
        self.assertEqual(markdown.read_marker(self.gh.comments[0][1], 'review')['verdict'],
                         'approve')

    def test_review_prompt_includes_the_map_and_asks_to_verify_it(self):
        text = ' '.join((PROMPT_DIR / 'review.md').read_text().split())
        self.assertIn('Verify every entry against the code and the tests', text)
        self.assertIn('whose tests do not actually verify it, is a blocking finding', text)
        amap = covered_map()
        amap[3] = entry(CRITERIA[3], status='not_covered', reason='', tests=())
        runner = FakeRunner(raw_review())
        d = self.make(runner)
        p = pr()
        p.meta = dict(META, acceptance_map=amap)
        self.gh.labels[100] = set(p.labels)
        d._do_review(p)
        prompt = runner.calls[0][3]
        self.assertIn('## Acceptance criteria coverage', prompt)
        self.assertIn(acceptance.format_map(amap), prompt)
        self.assertIn(f'4. {CRITERIA[3]}', prompt)
        record = markdown.read_marker(self.gh.comments[0][1], 'review')
        self.assertEqual(record['verdict'], 'request_changes')
        self.assertEqual(self.gh.labels[100], {'agent:changes'})

    def test_review_prompt_describes_the_merge_modes(self):
        runner = FakeRunner(raw_review())
        d = self.make(runner)
        p = pr()
        p.meta = dict(META, acceptance_map=covered_map())
        self.gh.labels[100] = set(p.labels)
        d._do_review(p)
        prompt = ' '.join(runner.calls[0][3].split())
        self.assertNotIn('goes to a human for merge', prompt)
        self.assertIn('Your verdict decides whether the PR becomes ready to merge.', prompt)
        self.assertIn('An approval can lead to an automatic merge: with merge mode `off` a person '
                      'merges the ready PR; with `strict` or `auto` devloop merges it itself, '
                      'once every merge directive holds', prompt)
        self.assertIn('A mode set for the review level applies when it is stricter than the '
                      'global one; the PR is merged by a person only when the resulting mode is '
                      '`off`, its diff touches operator-only paths, a reviewer said it needs '
                      'the operator for the trust policy, an authorized source explicitly '
                      'reserves its merge to the operator (`merge_reserved`), or it declares '
                      'actions of the operator that the operator has not confirmed yet.', prompt)
        self.assertNotIn('A stricter mode for the review level', prompt)

    def test_pr_without_map_gets_a_finding_and_the_fix_provides_it(self):
        runner = FakeRunner(raw_review())
        d = self.make(runner)
        p = pr()  # opened before #134: its marker carries no map
        self.gh.labels[100] = set(p.labels)
        d._do_review(p)
        self.assertIn('No acceptance map is recorded', runner.calls[0][3])
        first = markdown.read_marker(self.gh.comments[0][1], 'review')
        self.assertEqual(first['verdict'], 'request_changes')
        self.assertIn('assente', first['blocking_findings'][0]['title'])
        # The fix records the full map, which holds from then on.
        runner = FakeRunner(fixed(acceptance_map=covered_map()))
        d = self.make(runner)
        d._do_fix(pr(labels=['agent:changes'], reviews=[first]))
        self.assertIn('acceptance_map', runner.calls[0][3])
        self.assertIn('No acceptance map is recorded', runner.calls[0][3])
        fix = markdown.read_marker(self.gh.comments[0][1], 'fix')
        self.assertEqual(fix['acceptance_map'], covered_map())
        self.assertIn('### Copertura dei criteri di accettazione', self.gh.comments[0][1])
        # The next review gets the fix's map, and the derived finding is gone.
        runner = FakeRunner(raw_review(previous=[{'id': f'1/{REV}/R1-1', 'status': 'resolved',
                                                  'note': 'ok'}]))
        d = self.make(runner)
        p = pr(reviews=[first], fixes=[fix])
        self.gh.labels[100] = set(p.labels)
        d._do_review(p)
        self.assertIn(acceptance.format_map(fix['acceptance_map']), runner.calls[0][3])
        second = markdown.read_marker(self.gh.comments[0][1], 'review')
        self.assertEqual((second['round'], second['verdict']), (2, 'approve'))


class SnapshotIssueGH(SnapshotGH):
    """SnapshotGH whose issue has the given body, and whose PR has the marker ``meta``."""

    meta = META

    def __init__(self, body):
        super().__init__([])
        self.body = body

    def open_prs(self):
        return [dict(raw, body=markdown.publishable('b', 'pr', self.meta))
                for raw in super().open_prs()]

    def issue(self, number):
        return dict(super().issue(number), body=self.body)

    def issue_history(self, number):
        return dict(super().issue_history(number), body=self.body)


class ReusedApprovalTests(unittest.TestCase):
    """An approval recorded without the map, e.g. before #134, is neither reused nor kept when
    the issue has criteria and the PR has no map: a new review adds the finding."""

    def kinds(self, *prs):
        return [(a.kind, a.number, a.reason) for a in plan(Snapshot(list(prs), [], []), CFG)]

    def test_plan_reviews_again_instead_of_reusing_or_keeping_the_approval(self):
        done = norm(raw_review())
        unmapped = ['Mappa di copertura dei criteri di accettazione assente']
        for labels, expected in ((['agent:review'], 'review'),
                                 (['agent:ready-to-merge'], 'revoke')):
            with self.subTest(labels=labels):
                p = pr(labels=labels, reviews=[done])
                held = self.kinds(p)
                p.acceptance = unmapped
                self.assertNotEqual(held, self.kinds(p))
                self.assertEqual(self.kinds(p),
                                 [(expected, 100, 'the acceptance map does not hold')])

    def test_the_new_review_counts_against_the_round_limit(self):
        rounds = [dict(norm(raw_review(), round_no=i), round=i) for i in (1, 2, 3)]
        p = pr(reviews=rounds)
        p.acceptance = ['Mappa di copertura dei criteri di accettazione assente']
        self.assertEqual([(a.kind, a.number) for a in plan(Snapshot([p], [], []), CFG)],
                         [('round_limit', 100)])

    def make(self, body, runner):
        self.gh, self.runner = SnapshotIssueGH(body), runner
        self.gh.labels[100] = {'agent:review'}
        return Dispatcher(CFG, self.gh, FakeWS(), runner, log=lambda m: None)

    def test_ready_pr_without_map_goes_back_to_review_and_gets_the_finding(self):
        d = self.make('Do the thing.', FakeRunner(raw_review(), raw_review()))
        d.tick()  # approved and promoted while the issue had no criteria: no map needed
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertEqual(d.snapshot().prs[0].acceptance, [])
        # [merge] is off: the merge is the operator's (#248), with the dispatcher's own label,
        # which goes with the readiness.
        self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])
        # The issue now has criteria, and the PR still records no map.
        self.gh.body = ISSUE
        self.assertEqual(d.tick(), [Action('revoke', 100, 'the acceptance map does not hold')])
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        revoked = self.gh.comments[-1][1]
        self.assertIn('## Approvazione sospesa', revoked)
        self.assertIn('- Mappa di copertura dei criteri di accettazione assente', revoked)
        # The recorded approval is not replayed: a new review, round 2, adds the finding.
        self.assertEqual(d.tick(), [Action('review', 100, 'the acceptance map does not hold')])
        record = markdown.read_marker(self.gh.comments[-1][1], 'review')
        self.assertEqual((record['round'], record['verdict']), (2, 'request_changes'))
        self.assertIn('assente', record['blocking_findings'][0]['title'])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})

    def test_recorded_approval_is_not_promoted_without_the_map(self):
        d = self.make('Do the thing.', FakeRunner(raw_review(), raw_review()))
        d.tick()
        # CI re-runs on the approved commit: readiness suspended, the approval stays recorded.
        self.gh.ci = 'pending'
        self.assertEqual([a.kind for a in d.tick()], ['revoke'])
        self.gh.ci = 'pass'
        self.assertEqual(d.snapshot().prs[0].acceptance, [])
        self.gh.body = ISSUE
        self.assertEqual(d.tick(), [Action('review', 100, 'the acceptance map does not hold')])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        self.assertEqual(len(self.runner.calls), 2)

    def test_approval_with_a_map_that_holds_is_reused(self):
        d = self.make(ISSUE, FakeRunner(raw_review()))
        self.gh.meta = dict(META, acceptance_map=covered_map())
        d.tick()
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertEqual(d.snapshot().prs[0].acceptance, [])
        self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])  # [merge] off (#248)
        self.assertEqual(d.tick(), [])

    def test_untrusted_issue_text_does_not_hold(self):
        d = self.make('Do the thing.', FakeRunner(raw_review()))
        d.tick()
        self.gh.edits = ('2026-11-14T10:00:00Z', 'stranger')
        (problem,) = d.snapshot().prs[0].acceptance
        self.assertIn('non verificabile', problem)
        self.assertEqual([a.kind for a in d.tick()], ['revoke'])


if __name__ == '__main__':
    unittest.main()
