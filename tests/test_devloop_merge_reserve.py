"""devloop: explicit operator merge reservations enforced in auto mode (#1112)."""

import dataclasses
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from devloop import dispatch_preflight, markdown, mergereserve, receipt, redact, review, schema
from devloop.config import DelegationPolicy, MergePolicy
from devloop.dispatcher import Dispatcher
from devloop.github import GitHubError
from devloop.ledger import Ledger, collect as ledger_collect
from devloop.workspace import Workspace, WorkspaceError
from test_devloop import (BASE, CFG, IMPL, REV, REV_NAME, SHA1, SHA2, FakeRunner, FakeWS,
                          norm, raw_review, receipt as make_policy_receipt)
from test_devloop_delegated_merge import Case as DelegatedMergeCase
from test_devloop_merge import AUTO, READY, SUPERVISOR, SUPERVISOR_LOGIN, Identities, MergeGH, header, records
from test_devloop_preflight import checked

ADR_0010 = 'docs/adr/0010-quota-per-gruppi-e-modello-secondo-il-lavoro.md'
ADR_0010_TEXT = (
    '# ADR 0010: Quota per gruppi e modello secondo il lavoro\n\n'
    '## 7. Piano delle issue\n\n'
    '| Passo | Titolo | Contenuto | Dipende da | Passi dell\'operatore |\n'
    '|---|---|---|---|---|\n'
    '| Q10-1 | feat(devloop): gruppi di quota | `quota_group` | approvazione | '
    'Merge dell\'operatore (scelta dei reviewer). Nessun passo sull\'host |\n'
    '| Q10-2 | feat(devloop): uso della quota di claude | `quota` | Q10-1 | — |\n'
    '| Q10-5 | feat(devloop): grado del lavoro | `grade` e `security` | approvazione | '
    'Tocca `devloop/prompts/preflight.md`, fra i percorsi della policy di fiducia: '
    'merge dell\'operatore. Le tre label si creano sul repository |\n'
    '| Q10-6 | feat(devloop): modello per grado | scala | Q10-5 | '
    'Merge dell\'operatore (quorum e scelta dei reviewer) |\n'
    '| Q10-8 | ops: lettura quota agy | script | Q10-1 | Passo sull\'host (`host_step`) |\n'
    '\n'
    'Passi riservati all\'operatore, fuori dalle PR: il merge di questo ADR, '
    'il merge di Q10-5 e Q10-6, il passo sull\'host di Q10-8.\n'
)


class ReserveGH(MergeGH):
    """MergeGH whose issue title, body, comments, history completeness and thread are
    configurable."""

    def __init__(self, *, issue_title='Issue 7', issue_body='Do the thing.',
                 issue_author='brushtyler', issue_comments=(), complete=True,
                 working_at='2026-11-13T10:05:00Z', initial_review=None):
        super().__init__()
        if initial_review is not None:
            self.thread = []
            self.say('brushtyler', markdown.render_review(initial_review, header(REV_NAME)))
        self._issue_title = issue_title
        self._issue_body = issue_body
        self._issue_author = issue_author
        self._issue_comments = list(issue_comments)
        self._complete = complete
        self._working_at = working_at
        self.comments_error = None

    def issue_history(self, number):
        base = super().issue_history(number)
        labeled = list(base['labeled'])
        if self._working_at:
            labeled.append(('agent:working', 'brushtyler', self._working_at))
        return dict(base, title=self._issue_title, body=self._issue_body,
                    author=self._issue_author, labeled=labeled, complete=self._complete)

    def issue_comments(self, number):
        if self.comments_error is not None:
            raise self.comments_error
        return [dict(c) for c in self._issue_comments]

    def pr_receipts(self):
        return [(c, r) for c in self.thread
                if (r := markdown.read_marker(c['body'], 'receipt'))]


def _bound_review(raw, *, round_no=1, head=SHA1, base=BASE):
    rec = norm(raw, round_no=round_no, head=head, bound=False)
    rec['receipt'] = make_policy_receipt(head=head, base=base)
    return rec


class MergeReserveBugReproTests(unittest.TestCase):
    """Reproduces the PR #1110 incident: ADR 0010 §7 Q10-5 reserves the merge to the operator,
    reviewers technically approve the diff before and after a base realignment, and the auto
    merger must not merge it."""

    def test_adr_0010_q10_5_reserved_merge_is_not_auto_merged_after_resync(self):
        gh = ReserveGH(
            issue_title='ADR 0010 Q10-5: grado del lavoro e prompt di preflight',
            issue_body=(f'Attua Q10-5 di `{ADR_0010}` §7.\n'
                        'Tocca `devloop/prompts/preflight.md`.'),
        )
        ws = FakeWS()
        ws.base_texts = {ADR_0010: ADR_0010_TEXT}
        logs = []
        ledger = Ledger(gh)
        d = Dispatcher(AUTO, gh, ws, FakeRunner(), log=logs.append,
                       identities=Identities(gh), ledger=ledger)

        # Round 1 on SHA1: promote (receipt #1) and tick in auto mode.
        gh.labels[100] = {'agent:review'}
        p1 = d.snapshot().prs[0]
        d._promote(p1, review.current_round(p1.reviews))
        self.assertIn(READY, gh.labels[100])
        ((comment1, rec1),) = gh.pr_receipts()
        self.assertEqual(rec1['promotion'], 1)
        self.assertEqual(rec1['merge_reservations'][0]['source'], 'adr')
        self.assertIn('Q10-5', rec1['merge_reservations'][0]['ref'])
        self.assertIn('### Riserva di merge', comment1['body'])

        actions1 = d.tick()
        self.assertEqual(gh.merged, [], 'PR with ADR 0010 Q10-5 merge reservation was auto-merged')
        self.assertEqual([a.kind for a in actions1], ['operator_merge'])
        self.assertIn('agent:needs-operator', gh.labels[100])

        # Simulate base realignment (resync) to SHA2, new technical approval, receipt regenerated.
        new_base = 'e' * 40
        gh.head = SHA2
        ws._head = SHA2
        ws.base = new_base
        ws.resynced = True
        gh.labels[100] = {'agent:review'}
        gh.say('brushtyler', markdown.render_review(
            _bound_review(raw_review(), round_no=2, head=SHA2, base=new_base), header(REV_NAME)))
        p2 = d.snapshot().prs[0]
        d._promote(p2, review.current_round(p2.reviews))
        self.assertIn(READY, gh.labels[100])
        all_receipts = gh.pr_receipts()
        self.assertEqual([r['state'] for _, r in all_receipts], ['superseded', 'current'])
        self.assertEqual(all_receipts[-1][1]['promotion'], 2)
        self.assertEqual(all_receipts[-1][1]['merge_reservations'][0]['source'], 'adr')

        # Second tick after resync and receipt regeneration: still must not auto-merge.
        actions2 = d.tick()
        self.assertEqual(gh.merged, [], 'Reserved PR was auto-merged after resync')
        self.assertEqual([a.kind for a in actions2], ['operator_merge'])
        self.assertTrue(records(gh, 'operator-merge') or [
            r for r in records(gh, 'notice') if r.get('event') == 'operator_merge'])
        events = [e for e in ledger_collect(gh.pr_comments(100), lambda _: True)['events']
                  if e.get('event') == 'merge_reserved']
        self.assertTrue(any(e.get('head') == SHA2 and e.get('promotion') == 2 for e in events))
        self.assertTrue(all(e.get('reservations') for e in events))


class MergeReserveUnitTests(unittest.TestCase):
    def test_explicit_reservation_matches_positive_and_rejects_negations_and_code(self):
        positives = (
            'Tocca preflight.md: merge dell\'operatore.',
            'Il merge è riservato all’operatore.',
            'Riservo il merge di questa PR all\'operatore.',
            'Merge riservato all\'operatore (ADR 0010 §7).',
            'Operator-only merge for this step.',
            'The merge of this PR is reserved to the operator.',
            'Only the operator may merge this PR.',
            'Nessun passo sull\'host; merge dell\'operatore.',
        )
        for text in positives:
            with self.subTest(positive=text):
                self.assertTrue(mergereserve.explicit_reservation(text))

        negatives = (
            'Il merge non è riservato all\'operatore.',
            'Senza riserva di merge all\'operatore.',
            'Merge is not reserved to the operator.',
            'This change does not reserve the merge to the operator.',
            'No operator-only merge is needed here.',
            # #1112's own /devloop approve phrasing must not falsely trigger a reservation.
            ('Approvo la correzione di #1112 per rendere vincolanti le riserve di merge '
             'provenienti dalle fonti già autorizzate, anche dopo riallineamenti e '
             'rigenerazione della ricevuta.'),
            '```markdown\nMerge dell\'operatore\n```',
            'Esempio inline: `merge dell\'operatore`.',
        )
        for text in negatives:
            with self.subTest(negative=text):
                self.assertEqual(mergereserve.explicit_reservation(text), '')

        self.assertEqual(
            mergereserve.explicit_reservation('> Merge riservato all\'operatore', skip_quotes=True),
            '')

    def test_markdown_paragraph_continuations_and_inline_step_ids(self):
        # Soft-wrapped paragraph and list item continuations keep the reservation intact.
        for text in (
            'Approvo; il merge è riservato\nall\'operatore.',
            'Il merge di questa PR è riservato\nall’operatore.',
            '- Non serve altro\n- Il merge è riservato\n  all\'operatore.',
        ):
            with self.subTest(wrapped=text):
                self.assertTrue(mergereserve.explicit_reservation(text, skip_quotes=True))

        # An inline code span wrapped across lines stays ignored.
        self.assertEqual(
            mergereserve.explicit_reservation('Esempio: `merge\ndell\'operatore`.'),
            '')

        # Backticked step IDs in issue body, issue title, and wrapped ADR prose still match.
        base_text = {ADR_0010: ADR_0010_TEXT}.get
        body_bt = mergereserve.adr_reservations(
            'Grado del lavoro', f'Attua `Q10-5` di `{ADR_0010}` §7.', 1103, (),
            base_text, 'docs/adr/')
        self.assertEqual(len(body_bt), 1)
        self.assertEqual(body_bt[0]['ref'], f'{ADR_0010} (Q10-5)')

        title_bt = mergereserve.adr_reservations(
            'Grado del lavoro (`Q10-5`)', f'Vedi `{ADR_0010}` §7.', 1103, (),
            base_text, 'docs/adr/')
        self.assertEqual(len(title_bt), 1)
        self.assertEqual(title_bt[0]['ref'], f'{ADR_0010} (Q10-5)')

        wrapped_adr = (
            '# ADR 0010\n\n'
            'Passi riservati all\'operatore, fuori dalle PR:\n'
            'il merge di `Q10-5` e `Q10-6`.\n'
        )
        prose_bt = mergereserve.adr_reservations(
            'Grado del lavoro', f'Attua\n`Q10-5` di `{ADR_0010}` §7.', 1103, (),
            {ADR_0010: wrapped_adr}.get, 'docs/adr/')
        self.assertEqual(len(prose_bt), 1)
        self.assertEqual(prose_bt[0]['ref'], f'{ADR_0010} (Q10-5)')

        # Wrapped incident description referencing another PR still does not self-match.
        wrapped_incident = mergereserve.collect(
            issue_number=1112,
            issue_title='Far rispettare le riserve di merge',
            issue_body=(f'La PR #1110 attua `Q10-5` di `{ADR_0010}` §7\n'
                        'e riserva il suo merge all\'operatore.'),
            base_text=base_text, adr_dir='docs/adr/')
        self.assertEqual(wrapped_incident, [])

        # Multi-sentence incident paragraph (like #1112) referencing another PR and its merge
        # in the next sentence still does not self-match.
        multi_incident = mergereserve.collect(
            issue_number=1112,
            issue_title='Far rispettare le riserve di merge',
            issue_body=(
                'La [PR #1110](https://github.com/brushtyler/devloop/pull/1110) attua Q10-5 '
                'e tocca `devloop/prompts/preflight.md`. '
                f'[L’ADR 0010 §7](https://github.com/brushtyler/devloop/blob/main/{ADR_0010}'
                '#7-piano-delle-issue) riserva espressamente il suo merge all’operatore.'
            ),
            base_text=base_text, adr_dir='docs/adr/')
        self.assertEqual(multi_incident, [])

        # Direct attribution to another PR or mixed sentence with another PR subject is excluded.
        self.assertEqual(
            mergereserve.collect(
                issue_number=7, issue_title='Titolo',
                issue_body='Il merge della PR #1110 è riservato all\'operatore.',
                base_text=base_text, adr_dir='docs/adr/'),
            [],
        )
        self.assertEqual(
            mergereserve.collect(
                issue_number=7, issue_title='Titolo',
                issue_body=f'Dipende dalla PR #1100 e la PR #1110 attua Q10-5 di `{ADR_0010}` §7.',
                base_text=base_text, adr_dir='docs/adr/'),
            [],
        )

        # Other-PR dependency in another sentence or same sentence of the same paragraph keeps
        # both own issue reservations and ADR target step reservations.
        issue_with_dep = mergereserve.collect(
            issue_number=7, issue_title='Titolo',
            issue_body="Il merge di questa PR è riservato all'operatore.\nDipende dalla PR #1100.",
            base_text=base_text, adr_dir='docs/adr/')
        self.assertEqual(len(issue_with_dep), 1)
        self.assertEqual(issue_with_dep[0]['source'], 'issue')

        issue_dep_first = mergereserve.collect(
            issue_number=7, issue_title='Titolo',
            issue_body="Dipende dalla PR #1100.\nIl merge è riservato all'operatore.",
            base_text=base_text, adr_dir='docs/adr/')
        self.assertEqual(len(issue_dep_first), 1)
        self.assertEqual(issue_dep_first[0]['source'], 'issue')

        issue_same_sentence_dep = mergereserve.collect(
            issue_number=7, issue_title='Titolo',
            issue_body=("Il merge di questa PR è riservato all'operatore "
                        '(dipende dalla PR #1100 e dalla PR #1101).'),
            base_text=base_text, adr_dir='docs/adr/')
        self.assertEqual(len(issue_same_sentence_dep), 1)
        self.assertEqual(issue_same_sentence_dep[0]['source'], 'issue')

        adr_with_dep = mergereserve.collect(
            issue_number=1103, issue_title='Grado del lavoro',
            issue_body=f'Attua Q10-5 di `{ADR_0010}` §7.\nDipende dalla PR #1100.',
            base_text=base_text, adr_dir='docs/adr/')
        self.assertEqual(len(adr_with_dep), 1)
        self.assertEqual((adr_with_dep[0]['source'], adr_with_dep[0]['ref']),
                         ('adr', f'{ADR_0010} (Q10-5)'))

        adr_inline_dep = mergereserve.collect(
            issue_number=1103, issue_title='Grado del lavoro',
            issue_body=(f'Attua Q10-5 di `{ADR_0010}` §7 '
                        '(dipende dalla [PR #1100](https://github.com/brushtyler/devloop/pull/1100)).'),
            base_text=base_text, adr_dir='docs/adr/')
        self.assertEqual(len(adr_inline_dep), 1)
        self.assertEqual((adr_inline_dep[0]['source'], adr_inline_dep[0]['ref']),
                         ('adr', f'{ADR_0010} (Q10-5)'))

        # Unreadable ADR (base_text returns None) propagates None (unverifiable, fail-closed).
        self.assertIsNone(mergereserve.adr_reservations(
            'Grado del lavoro', f'Attua `Q10-5` di `{ADR_0010}` §7.', 1103, (),
            lambda _path: None, 'docs/adr/'))
        self.assertIsNone(mergereserve.collect(
            issue_number=1103,
            issue_title='Grado del lavoro',
            issue_body=f'Attua `Q10-5` di `{ADR_0010}` §7.',
            base_text=lambda _path: None, adr_dir='docs/adr/'))

    def test_adr_reservations_scopes_by_step_id_and_issue_number(self):
        base_text = {ADR_0010: ADR_0010_TEXT}.get
        # Q10-5: reserved in table and prose -> deduplicated to 1 entry.
        q5 = mergereserve.adr_reservations(
            'feat(devloop): grado del lavoro (Q10-5)', f'Vedi `{ADR_0010}` §7.', 1103, (),
            base_text, 'docs/adr/')
        self.assertEqual(len(q5), 1)
        self.assertEqual((q5[0]['source'], q5[0]['ref']), ('adr', f'{ADR_0010} (Q10-5)'))

        # Q10-2 depends on Q10-1 in body: must NOT inherit Q10-1's reservation!
        q2 = mergereserve.adr_reservations(
            'feat(devloop): uso della quota di claude (Q10-2)',
            f'Attua Q10-2 di `{ADR_0010}` §7. Dipende da Q10-1.', 1104, (),
            base_text, 'docs/adr/')
        self.assertEqual(q2, [])

        # Q10-8 appears on line 306 for host_step, NOT merge: must NOT match!
        q8 = mergereserve.adr_reservations(
            'ops: lettura quota agy (Q10-8)', f'Attua Q10-8 di `{ADR_0010}` §7.', 1108, (),
            base_text, 'docs/adr/')
        self.assertEqual(q8, [])

        # Incident issue referencing another PR ("La PR #1110 attua Q10-5") must NOT self-match.
        incident = mergereserve.collect(
            issue_number=1112,
            issue_title='Far rispettare una riserva esplicita di merge in modalità auto',
            issue_body=(f'La PR #1110 attua Q10-5 di `{ADR_0010}` §7 e riserva il suo merge '
                        'all\'operatore.'),
            base_text=base_text, adr_dir='docs/adr/')
        self.assertEqual(incident, [])

        # Table row keyed by #issue number matches only that issue.
        by_issue_adr = ('| Issue | Scope | Merge |\n|---|---|---|\n'
                        '| #42 | Foo | Merge dell\'operatore |\n')
        res42 = mergereserve.adr_reservations(
            'Foo', 'Vedi `docs/adr/0099-x.md`.', 42, (), {'docs/adr/0099-x.md': by_issue_adr}.get,
            'docs/adr/')
        res43 = mergereserve.adr_reservations(
            'Bar', 'Vedi `docs/adr/0099-x.md`.', 43, (), {'docs/adr/0099-x.md': by_issue_adr}.get,
            'docs/adr/')
        self.assertEqual(len(res42), 1)
        self.assertEqual(res42[0]['ref'], 'docs/adr/0099-x.md (#42)')
        self.assertEqual(res43, [])

    def test_review_and_preflight_normalization_and_backward_compatibility(self):
        # Legacy review without merge_reserved fields still validates and keeps clean record.
        legacy = {k: v for k, v in raw_review().items()
                  if k not in ('merge_reserved', 'merge_reserved_reason')}
        rec_legacy = norm(legacy, bound=False)
        self.assertNotIn('merge_reserved', rec_legacy)
        self.assertNotIn('merge_reserved_reason', rec_legacy)

        # Technical approval with explicit merge reservation keeps verdict='approve'.
        r1 = norm(raw_review(verdict='approve', merge_reserved=True,
                             merge_reserved_reason='ADR 0010 §7 Q10-5'), round_no=1, bound=False)
        self.assertEqual(r1['verdict'], 'approve')
        self.assertEqual(review.flow_verdict(r1), 'approve')
        self.assertEqual(markdown.native_event(r1), 'APPROVE')
        self.assertTrue(r1['merge_reserved'])
        rendered = markdown.render_review(r1, header(REV_NAME), language='Italian')
        self.assertIn('### Riserva di merge dell\'operatore', rendered)
        self.assertIn('ADR 0010 §7 Q10-5', rendered)
        self.assertIsNotNone(markdown.read_marker(rendered, 'review'))

        # Subsequent technical approval without repeating merge_reserved does NOT clear it.
        r2 = norm(raw_review(verdict='approve'), round_no=2, head=SHA2, bound=False)
        self.assertEqual(review.merge_reserved_parts([r1, r2]),
                         [(REV, 1, 'ADR 0010 §7 Q10-5')])

        # Findings-only review's merge_reserved is ignored.
        fo = review.normalize_review(
            raw_review(verdict='approve', merge_reserved=True, merge_reserved_reason='x'),
            previous_open=[], round_no=1, max_rounds=3, head_sha=SHA1, ci='pass',
            reviewer='agy', role=review.FINDINGS_ONLY)
        self.assertEqual(review.merge_reserved_parts([fo]), [])

        # Empty reason on merge_reserved=True gets a localized fallback reason.
        r_empty = review.normalize_review(
            raw_review(verdict='approve', merge_reserved=True, merge_reserved_reason='  '),
            previous_open=[], round_no=1, max_rounds=3, head_sha=SHA1, ci='pass',
            reviewer=REV, language='Italian')
        self.assertTrue(r_empty['merge_reserved_reason'])

        # Legacy preflight without merge_reserved keeps clean outcome.
        legacy_pf = {k: v for k, v in checked().items()
                     if k not in ('merge_reserved', 'merge_reserved_reason')}
        schema.validate(schema.with_defaults('preflight', legacy_pf),
                        schema.load_schema('preflight'))
        out_legacy = dispatch_preflight.normalize_preflight(legacy_pf)
        self.assertNotIn('merge_reserved', out_legacy)

        # Preflight with merge_reserved=True stays ready=True (never a gap) and renders note.
        out_res = dispatch_preflight.normalize_preflight(
            checked(ready=True, merge_reserved=True,
                    merge_reserved_reason='ADR 0010 §7 Q10-5'))
        self.assertTrue(out_res['ready'])
        self.assertEqual(out_res['gaps'], [])
        self.assertTrue(out_res['merge_reserved'])
        pf_record = dict(out_res, hash='h', agent=REV, blocked=False, labeled=0)
        pf_body = markdown.render_preflight(pf_record, header(REV_NAME), language='Italian')
        self.assertIn('Riserva di merge dell\'operatore', pf_body)
        self.assertIsNotNone(markdown.read_marker(pf_body, 'preflight'))


class MergeReserveDispatcherTests(unittest.TestCase):
    def test_unreserved_pr_auto_merges_including_after_resync_and_receipt_regeneration(self):
        gh = ReserveGH(
            issue_title='feat(devloop): uso della quota di claude (Q10-2)',
            issue_body=f'Attua Q10-2 di `{ADR_0010}` §7. Dipende da Q10-1.',
        )
        ws = FakeWS()
        ws.base_texts = {ADR_0010: ADR_0010_TEXT}
        logs = []
        ledger = Ledger(gh)
        d = Dispatcher(AUTO, gh, ws, FakeRunner(), log=logs.append,
                       identities=Identities(gh), ledger=ledger)

        # First promotion on SHA1: no merge_reservations in receipt.
        gh.labels[100] = {'agent:review'}
        p1 = d.snapshot().prs[0]
        d._promote(p1, review.current_round(p1.reviews))
        ((comment1, rec1),) = gh.pr_receipts()
        self.assertNotIn('merge_reservations', rec1)
        self.assertNotIn('### Riserva di merge', comment1['body'])

        # Resync to SHA2 and regenerate receipt #2.
        new_base = 'e' * 40
        gh.head = SHA2
        ws._head = SHA2
        ws.base = new_base
        ws.resynced = True
        gh.labels[100] = {'agent:review'}
        gh.say('brushtyler', markdown.render_review(
            _bound_review(raw_review(), round_no=2, head=SHA2, base=new_base), header(REV_NAME)))
        p2 = d.snapshot().prs[0]
        d._promote(p2, review.current_round(p2.reviews))
        all_receipts = gh.pr_receipts()
        self.assertEqual([r['state'] for _, r in all_receipts], ['superseded', 'current'])
        self.assertNotIn('merge_reservations', all_receipts[-1][1])

        # Tick in auto mode: merges cleanly!
        actions = d.tick()
        self.assertEqual([a.kind for a in actions], ['merge'])
        self.assertEqual(gh.merged, [(100, SHA2)])
        events = [e for e in ledger_collect(gh.pr_comments(100), lambda _: True)['events']
                  if e.get('event') == 'merge_reserved']
        self.assertEqual(events, [])

    def test_operator_approve_reservation_blocks_auto_merge_and_records_ledger(self):
        approve = {
            'author': {'login': 'brushtyler'},
            'body': '/devloop approve Approvo la modifica; merge riservato all\'operatore.',
            'created_at': '2026-11-13T10:01:00Z',
            'updated_at': '2026-11-13T10:01:00Z',
        }
        gh = ReserveGH(issue_comments=[approve])
        ws = FakeWS()
        logs = []
        ledger = Ledger(gh)
        d = Dispatcher(AUTO, gh, ws, FakeRunner(), log=logs.append,
                       identities=Identities(gh), ledger=ledger)

        actions = d.tick()
        self.assertEqual(gh.merged, [])
        self.assertEqual([a.kind for a in actions], ['operator_merge'])
        events = [e for e in ledger_collect(gh.pr_comments(100), lambda _: True)['events']
                  if e.get('event') == 'merge_reserved']
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['sources'], ['approve'])

        # Next tick must neither merge nor release operator_merge nor duplicate ledger event.
        actions2 = d.tick()
        self.assertEqual(gh.merged, [])
        self.assertEqual(actions2, [])
        self.assertIn('agent:needs-operator', gh.labels[100])

    def test_markdown_wrapped_approve_and_backticked_step_block_auto_merge(self):
        # 1. Soft-wrapped /devloop approve blocks auto-merge.
        approve = {
            'author': {'login': 'brushtyler'},
            'body': '/devloop approve Approvo; il merge è riservato\nall\'operatore.',
            'created_at': '2026-11-13T10:01:00Z',
            'updated_at': '2026-11-13T10:01:00Z',
        }
        gh = ReserveGH(issue_comments=[approve])
        d = Dispatcher(AUTO, gh, FakeWS(), FakeRunner(), log=lambda _: None,
                       identities=Identities(gh), ledger=Ledger(gh))
        actions = d.tick()
        self.assertEqual(gh.merged, [])
        self.assertEqual([a.kind for a in actions], ['operator_merge'])

        # 2. Backticked step ID in body (with step-less title) detects ADR reservation and blocks.
        gh2 = ReserveGH(
            issue_title='Grado del lavoro',
            issue_body=f'Attua `Q10-5` di `{ADR_0010}` §7.',
        )
        ws2 = FakeWS()
        ws2.base_texts = {ADR_0010: ADR_0010_TEXT}
        d2 = Dispatcher(AUTO, gh2, ws2, FakeRunner(), log=lambda _: None,
                        identities=Identities(gh2), ledger=Ledger(gh2))
        actions2 = d2.tick()
        self.assertEqual(gh2.merged, [])
        self.assertEqual([a.kind for a in actions2], ['operator_merge'])

    def test_paragraph_with_other_pr_dependency_keeps_issue_and_adr_reservations(self):
        # 1. Explicit reservation in issue body followed by another-PR dependency in the same
        # paragraph must block auto-merge.
        gh1 = ReserveGH(
            issue_body="Il merge di questa PR è riservato all'operatore.\nDipende dalla PR #1100.",
        )
        d1 = Dispatcher(AUTO, gh1, FakeWS(), FakeRunner(), log=lambda _: None,
                        identities=Identities(gh1), ledger=Ledger(gh1))
        actions1 = d1.tick()
        self.assertEqual(gh1.merged, [])
        self.assertEqual([a.kind for a in actions1], ['operator_merge'])
        events1 = [e for e in ledger_collect(gh1.pr_comments(100), lambda _: True)['events']
                   if e.get('event') == 'merge_reserved']
        self.assertEqual(len(events1), 1)
        self.assertEqual(events1[0]['sources'], ['issue'])

        # 2. Target step in issue body (with step-less title) followed by another-PR dependency in
        # the same paragraph must still detect the ADR reservation and block auto-merge.
        gh2 = ReserveGH(
            issue_title='Grado del lavoro',
            issue_body=f'Attua Q10-5 di `{ADR_0010}` §7.\nDipende dalla PR #1100.',
        )
        ws2 = FakeWS()
        ws2.base_texts = {ADR_0010: ADR_0010_TEXT}
        d2 = Dispatcher(AUTO, gh2, ws2, FakeRunner(), log=lambda _: None,
                        identities=Identities(gh2), ledger=Ledger(gh2))
        actions2 = d2.tick()
        self.assertEqual(gh2.merged, [])
        self.assertEqual([a.kind for a in actions2], ['operator_merge'])
        events2 = [e for e in ledger_collect(gh2.pr_comments(100), lambda _: True)['events']
                   if e.get('event') == 'merge_reserved']
        self.assertEqual(len(events2), 1)
        self.assertEqual(events2[0]['sources'], ['adr'])
        self.assertIn('Q10-5', events2[0]['reservations'][0]['ref'])

    def test_preflight_reservation_blocks_auto_merge(self):
        pf_record = {
            'ready': True, 'gaps': [], 'split': '', 'trust_policy': 'none',
            'trust_policy_reason': '', 'hash': 'h', 'agent': REV, 'blocked': False,
            'labeled': 0, 'merge_reserved': True,
            'merge_reserved_reason': 'ADR 0010 §7 Q10-5',
        }
        pf_comment = {'author': {'login': 'brushtyler'},
                      'body': markdown.render_preflight(pf_record, header(REV_NAME))}
        gh = ReserveGH(issue_comments=[pf_comment])
        d = Dispatcher(AUTO, gh, FakeWS(), FakeRunner(), log=lambda _: None,
                       identities=Identities(gh), ledger=Ledger(gh))

        actions = d.tick()
        self.assertEqual(gh.merged, [])
        self.assertEqual([a.kind for a in actions], ['operator_merge'])

    def test_review_merge_reserved_persists_across_resync_and_blocks_release(self):
        r1 = _bound_review(raw_review(verdict='approve', merge_reserved=True,
                                      merge_reserved_reason='ADR 0010 §7 Q10-5'),
                           round_no=1, head=SHA1, base=BASE)
        gh = ReserveGH(initial_review=r1)
        ws = FakeWS()
        ledger = Ledger(gh)
        d = Dispatcher(AUTO, gh, ws, FakeRunner(), log=lambda _: None,
                       identities=Identities(gh), ledger=ledger)

        # Round 1 goes to operator_merge.
        self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])
        self.assertEqual(gh.merged, [])

        # Resync to SHA2; round 2 reviewer gives plain technical approve (merge_reserved=False).
        new_base = 'e' * 40
        gh.head = SHA2
        ws._head = SHA2
        ws.base = new_base
        ws.resynced = True
        gh.labels[100] = {'agent:review'}
        gh.say('brushtyler', markdown.render_review(
            _bound_review(raw_review(verdict='approve'), round_no=2, head=SHA2, base=new_base),
            header(REV_NAME)))
        p = d.snapshot().prs[0]
        d._promote(p, review.current_round(p.reviews))
        self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])
        self.assertEqual(gh.merged, [])

        # Calling _do_operator_release directly must NOT remove agent:needs-operator.
        d._do_operator_release(d.snapshot().prs[0])
        self.assertIn('agent:needs-operator', gh.labels[100])

    def test_do_merge_recheck_and_delegated_merge_refusal(self):
        # 1. Direct _do_merge re-check when reservation appears after snapshot.
        gh = ReserveGH()
        ws = FakeWS()
        ledger = Ledger(gh)
        logs = []
        d = Dispatcher(AUTO, gh, ws, FakeRunner(), log=logs.append,
                       identities=Identities(gh), ledger=ledger)
        snap_pr = d.snapshot().prs[0]
        self.assertEqual(snap_pr.merge_mode, 'auto')
        # Now an explicit reservation is present in the issue text before merge executes.
        gh._issue_body = 'Il merge di questa PR è riservato all\'operatore.'
        d._do_merge(snap_pr)
        self.assertEqual(gh.merged, [])
        self.assertTrue(any('explicit operator merge reservation' in line for line in logs))
        events = [e for e in ledger_collect(gh.pr_comments(100), lambda _: True)['events']
                  if e.get('event') == 'merge_reserved']
        self.assertTrue(any(e.get('step') == 'merge' for e in events))

        # 2. Delegated merge (/devloop merge by supervisor) must refuse a reserved PR specifically
        # because of the reservation and record a merge_reserved ledger event.
        delegated_cfg = dataclasses.replace(
            AUTO, delegations=DelegationPolicy(merge=True))
        gh2 = ReserveGH(issue_body='Merge riservato all\'operatore.')
        ws2 = FakeWS()
        d2 = Dispatcher(delegated_cfg, gh2, ws2, FakeRunner(), log=lambda _: None,
                        identities=Identities(gh2), ledger=Ledger(gh2))
        self.assertEqual([a.kind for a in d2.tick()], ['operator_merge'])
        gh2.say(SUPERVISOR_LOGIN, header(IMPL) + f'/devloop merge {SHA1} ok')
        d2.tick()
        self.assertEqual(gh2.merged, [])
        sup_comments = [c['body'] for c in gh2.thread
                        if (r := markdown.read_marker(c['body'], 'supervision'))
                        and r.get('command') == 'merge']
        self.assertEqual(markdown.read_marker(sup_comments[-1], 'supervision')['outcome'],
                         'refused')
        self.assertIn("una fonte autorizzata riserva espressamente il merge di questa PR "
                      "all'operatore (`issue #7`)", ' '.join(sup_comments[-1].split()))
        del_events = [e for e in ledger_collect(gh2.pr_comments(100), lambda _: True)['events']
                      if e.get('event') == 'merge_reserved' and e.get('step') == 'delegated_merge']
        self.assertEqual(len(del_events), 1)
        self.assertEqual(del_events[0]['sources'], ['issue'])
        self.assertEqual(del_events[0]['reservations'][0]['ref'], 'issue #7')

    def test_fail_closed_when_sources_unreadable_or_history_incomplete(self):
        # 1. GitHubError reading issue_comments -> merge_mode is None and never merges.
        gh = ReserveGH()
        gh.comments_error = GitHubError('network timeout')
        logs = []
        d = Dispatcher(AUTO, gh, FakeWS(), FakeRunner(), log=logs.append,
                       identities=Identities(gh))
        p = d.snapshot().prs[0]
        self.assertIsNone(p.merge_mode)
        self.assertEqual(d.tick(), [])
        self.assertEqual(gh.merged, [])
        with self.assertRaises(GitHubError):
            d._do_merge(p)
        self.assertEqual(gh.merged, [])
        self.assertIsNone(d._merge_reservations(p))

        # 2. Incomplete issue history -> fail closed.
        gh2 = ReserveGH(complete=False)
        d2 = Dispatcher(AUTO, gh2, FakeWS(), FakeRunner(), log=lambda _: None,
                        identities=Identities(gh2))
        p2 = d2.snapshot().prs[0]
        self.assertIsNone(p2.merge_mode)
        d2._do_merge(p2)
        self.assertEqual(gh2.merged, [])
        self.assertIn('non verificabile', d2._operator_merge_reasons(p2))

        # 3. WorkspaceError reading ADR from base -> fail closed.
        class FailingWS(FakeWS):
            def base_text(self, path):
                raise WorkspaceError('git show failed')

        gh3 = ReserveGH(issue_title='Q10-5', issue_body=f'Vedi `{ADR_0010}`.')
        d3 = Dispatcher(AUTO, gh3, FailingWS(), FakeRunner(), log=lambda _: None,
                        identities=Identities(gh3))
        p3 = d3.snapshot().prs[0]
        self.assertIsNone(p3.merge_mode)
        d3._do_merge(p3)
        self.assertEqual(gh3.merged, [])
        self.assertIn('non verificabile', d3._operator_merge_reasons(p3))

        # 4. base_text returning None during final _do_merge re-check (both with an existing
        # receipt carrying merge_reservations and without one) -> fail closed, never merges.
        gh4 = ReserveGH(
            issue_title='ADR 0010 Q10-5: grado del lavoro',
            issue_body=f'Attua Q10-5 di `{ADR_0010}` §7.',
        )
        ws4 = FakeWS()
        ws4.base_texts = {ADR_0010: ADR_0010_TEXT}
        logs4 = []
        d4 = Dispatcher(AUTO, gh4, ws4, FakeRunner(), log=logs4.append,
                        identities=Identities(gh4), ledger=Ledger(gh4))
        gh4.labels[100] = {'agent:review'}
        p4_rev = d4.snapshot().prs[0]
        d4._promote(p4_rev, review.current_round(p4_rev.reviews))
        ((_, rec4),) = gh4.pr_receipts()
        self.assertTrue(rec4.get('merge_reservations'))
        p4 = d4.snapshot().prs[0]
        self.assertEqual(p4.merge_mode, 'off')
        # Now base_text returns None for the cited ADR: _do_merge must still refuse to merge.
        ws4.base_texts = {}
        self.assertIsNone(d4.snapshot().prs[0].merge_mode)
        d4._do_merge(p4)
        self.assertEqual(gh4.merged, [])
        self.assertTrue(any('could not be verified' in line for line in logs4))

        # Even if the ADR text later returns without reservation, the current receipt for the
        # same head still holds its bound merge_reservations in _do_merge.
        ws4.base_texts = {ADR_0010: '# ADR 0010\n'}
        d4._do_merge(p4)
        self.assertEqual(gh4.merged, [])

    def test_workspace_base_text_distinguishes_absent_file_from_git_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'docs' / 'adr').mkdir(parents=True)
            (root / ADR_0010).write_text(ADR_0010_TEXT, encoding='utf-8')
            for args in (
                ('init', '-q', '-b', 'main'),
                ('add', '-A'),
                ('commit', '-q', '-m', 'base'),
                ('update-ref', 'refs/remotes/origin/main', 'HEAD'),
            ):
                subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@x', *args],
                               cwd=tmp, check=True, capture_output=True)
            ws = Workspace(tmp, '.state', 'main')
            self.assertEqual(ws.base_text(ADR_0010), ADR_0010_TEXT)
            # File genuinely absent on a readable origin/main -> None.
            self.assertIsNone(ws.base_text('docs/adr/0099-absent.md'))
            # Missing origin/<base_branch> -> WorkspaceError (never silently None).
            missing_ref_ws = Workspace(tmp, '.state', 'nonexistent')
            with self.assertRaises(WorkspaceError):
                missing_ref_ws.base_text(ADR_0010)
            # Non-zero git cat-file on a present blob -> WorkspaceError.
            real_run = subprocess.run

            def failing_cat_file(cmd, *a, **kw):
                if cmd[:2] == ['git', 'cat-file']:
                    return subprocess.CompletedProcess(cmd, 128, '', 'fatal: corrupt object')
                return real_run(cmd, *a, **kw)

            broken_ws = Workspace(tmp, '.state', 'main', run=failing_cat_file)
            with self.assertRaises(WorkspaceError):
                broken_ws.base_text(ADR_0010)

    def test_redaction_cleans_host_details_in_merge_reserved_reason_and_ledger(self):
        redactor = redact.Redactor([('STATE_DIR', '/srv/real-state')])
        review_rec = norm(raw_review(merge_reserved=True,
                                     merge_reserved_reason='see /srv/real-state/secret.txt'),
                          bound=False)
        review_body = markdown.render_review(review_rec, header(REV_NAME))
        cleaned_review = redactor.redact(review_body)
        self.assertNotIn('/srv/real-state', cleaned_review)
        parsed = markdown.read_marker(cleaned_review, 'review')
        self.assertIn('$STATE_DIR', parsed['merge_reserved_reason'])

        pf_rec = {'ready': True, 'gaps': [], 'split': '', 'trust_policy': 'none',
                  'trust_policy_reason': '', 'hash': 'h', 'agent': REV, 'blocked': False,
                  'labeled': 0, 'merge_reserved': True,
                  'merge_reserved_reason': 'from /srv/real-state/adr'}
        pf_body = markdown.render_preflight(pf_rec, header(REV_NAME))
        cleaned_pf = redactor.redact(pf_body)
        self.assertNotIn('/srv/real-state', cleaned_pf)
        self.assertIn('$STATE_DIR',
                      markdown.read_marker(cleaned_pf, 'preflight')['merge_reserved_reason'])

        ledger_rec = {'type': 'event', 'event': 'merge_reserved', 'head': SHA1, 'at': '2026-12-21T00:00:00Z',
                      'reservations': [{'source': 'adr', 'ref': ADR_0010,
                                        'reason': 'from /srv/real-state/file'}]}
        ledger_body = markdown.publishable('text', 'ledger', ledger_rec)
        cleaned_ledger = redactor.redact(ledger_body)
        self.assertNotIn('/srv/real-state', cleaned_ledger)
        self.assertIn('$STATE_DIR',
                      markdown.read_marker(cleaned_ledger, 'ledger')['reservations'][0]['reason'])

        # Full promotion receipt: dispatcher redacts merge_reservations before computing digest,
        # so both visible text and decoded receipt marker carry $STATE_DIR without host details.
        approve = {
            'author': {'login': 'brushtyler'},
            'body': ('/devloop approve Approvo; merge riservato all\'operatore '
                     'per /srv/real-state/task.'),
            'created_at': '2026-11-13T10:01:00Z',
            'updated_at': '2026-11-13T10:01:00Z',
        }
        gh = ReserveGH(issue_comments=[approve])
        gh.labels[100] = {'agent:review'}
        ids = Identities(gh)
        ids.redactor = redactor
        d = Dispatcher(AUTO, gh, FakeWS(), FakeRunner(), log=lambda _: None,
                       identities=ids, ledger=Ledger(gh))
        p = d.snapshot().prs[0]
        d._promote(p, review.current_round(p.reviews))
        ((comment, rec),) = gh.pr_receipts()
        self.assertNotIn('/srv/real-state', comment['body'])
        self.assertIn('$STATE_DIR/task', comment['body'])
        self.assertNotIn('/srv/real-state', rec['merge_reservations'][0]['reason'])
        self.assertIn('$STATE_DIR/task', rec['merge_reservations'][0]['reason'])
        # Passing the already-redacted receipt through Redactor.redact leaves its marker intact.
        self.assertEqual(
            markdown.split_markers(redactor.redact(comment['body']))[1],
            markdown.split_markers(comment['body'])[1],
        )

        # Defense in depth: a receipt marker carrying unredacted host details in digest-bound
        # merge_reservations is refused with BoundTextChanged instead of leaking them.
        gh_raw = ReserveGH(issue_comments=[approve])
        gh_raw.labels[100] = {'agent:review'}
        d_raw = Dispatcher(AUTO, gh_raw, FakeWS(), FakeRunner(), log=lambda _: None,
                           identities=Identities(gh_raw), ledger=Ledger(gh_raw))
        p_raw = d_raw.snapshot().prs[0]
        d_raw._promote(p_raw, review.current_round(p_raw.reviews))
        ((raw_comment, _),) = gh_raw.pr_receipts()
        with self.assertRaises(redact.BoundTextChanged):
            redactor.redact(raw_comment['body'])


class DelegatedMergeReserveTests(DelegatedMergeCase):
    """Reuses the full delegated-merge fixtures (all other prerequisites satisfied) to prove
    that the explicit merge reservation guard itself refuses ``/devloop merge``, records
    ``merge_reserved`` for ``delegated_merge``, and allows the exact same PR without a
    reservation."""

    def _override_issue_history(self, **updates):
        orig = self.gh.issue_history

        def patched(number):
            return dict(orig(number), **updates)

        self.gh.issue_history = patched

    def test_delegated_merge_refuses_explicit_reservation_and_merges_without(self):
        # Control: with all prerequisites satisfied and no reservation, delegated merge succeeds.
        d_ok = self.make()
        self.merge()
        self.apply(d_ok)
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        self.assertEqual(self.decisions()[-1]['outcome'], 'merged')
        ok_events = [e for e in ledger_collect(self.gh.pr_comments(100), lambda _: True)['events']
                     if e.get('event') == 'merge_reserved']
        self.assertEqual(ok_events, [])

        # With an explicit operator merge reservation on the exact same setup, delegated merge is
        # refused specifically for the reservation and records the delegated_merge ledger event.
        d_res = self.make()
        self._override_issue_history(body="Merge riservato all'operatore.")
        self.merge()
        self.assert_refused(
            d_res,
            "una fonte autorizzata riserva espressamente il merge di questa PR "
            "all'operatore (`issue #7`)",
        )
        res_events = [e for e in ledger_collect(self.gh.pr_comments(100), lambda _: True)['events']
                      if e.get('event') == 'merge_reserved' and e.get('step') == 'delegated_merge']
        self.assertEqual(len(res_events), 1)
        self.assertEqual(res_events[0]['head'], SHA1)
        self.assertEqual(res_events[0]['sources'], ['issue'])
        self.assertEqual(res_events[0]['reservations'][0]['ref'], 'issue #7')

        # When reservation sources cannot be verified (fail-closed), delegated merge is refused
        # specifically for unverifiable reservations.
        d_unv = self.make()
        self._override_issue_history(complete=False)
        self.merge()
        self.assert_refused(
            d_unv,
            "non è verificabile se una fonte autorizzata riserva il merge di questa PR "
            "all'operatore",
        )


CONDITION = 'mantenere il blocco fino a un nuovo collaudo visivo'
HOLD_LABEL = 'agent:merge-hold'


class ConditionalHoldTests(unittest.TestCase):
    """#1185, the case of Sicurgest #365: the operator asks to keep the merge held until a new
    visual test, a review records that condition as an explicit operator merge reservation,
    and the supervisor releases the native hold on the exact commit once the test, the review
    and the CI pass. A conditional hold follows the native ``hold-merge`` and ``release`` path;
    an explicit reservation stays binding, also after the release and on a new head."""

    def make(self, gh):
        self.gh, self.ws, self.logs = gh, FakeWS(), []
        return Dispatcher(AUTO, gh, self.ws, FakeRunner(), log=self.logs.append,
                          identities=Identities(gh), ledger=Ledger(gh))

    def hold_until_the_test(self, d):
        """The operator holds the merge, and only the merge, until a new test."""
        self.gh.say('brushtyler', f'/devloop hold-merge {CONDITION}')
        self.assertEqual([a.kind for a in d.tick()], ['hold'])
        self.assertIn(HOLD_LABEL, self.gh.labels[100])
        self.assertEqual(d.tick(), [])
        self.assertEqual(self.gh.merged, [])

    def new_head(self, d, **review_extra):
        """A fix moves the held PR to SHA2, approved again (round 2) with ``review_extra`` and
        promoted while still held; the operator attests the test on it."""
        self.gh.head = SHA2
        self.ws._head = SHA2
        self.gh.labels[100] = {'agent:review', HOLD_LABEL}
        self.gh.say('brushtyler', markdown.render_review(
            _bound_review(raw_review(verdict='approve', **review_extra), round_no=2, head=SHA2),
            header(REV_NAME)))
        p = d.snapshot().prs[0]
        d._promote(p, review.current_round(p.reviews))
        self.assertEqual(self.gh.labels[100], {READY, HOLD_LABEL})
        self.assertNotIn('merge', [a.kind for a in d.tick()])
        self.assertEqual(self.gh.merged, [])
        self.gh.say('brushtyler', f'Collaudo visivo superato su `{SHA2[:12]}`.')

    def release(self, d):
        """The supervisor releases the hold on the current head: the notice of the release."""
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop release collaudo superato')
        self.assertEqual([a.kind for a in d.tick()], ['hold'])
        self.assertNotIn(HOLD_LABEL, self.gh.labels[100])
        record = records(self.gh, 'hold')[-1]
        self.assertEqual((record['event'], record['head']), ('release', SHA2))
        return ' '.join(self.gh.comments[-1][1].split())

    def test_the_condition_of_a_test_is_no_reservation_of_the_deterministic_sources(self):
        """The text of the condition becomes a reservation only in a review record: neither the
        issue text nor an operator ``/devloop approve`` that asks for the hold reserves the
        merge. A text that keeps the merge itself with the operator stays a reservation, also
        with a condition: in an ambiguous case the reservation is kept."""
        for text in (CONDITION, f'Mantenere il blocco al merge fino al collaudo: {CONDITION}.',
                     'Keep the merge held until a new visual test passes.'):
            with self.subTest(text=text):
                self.assertEqual(mergereserve.explicit_reservation(text), '')
                self.assertEqual(mergereserve.issue_reservations(7, 'Issue 7', text), [])
                self.assertEqual(mergereserve.approve_reservations(
                    [{'author': {'login': 'brushtyler'}, 'body': f'/devloop approve {text}'}]), [])
        for text in ("Il merge resta all'operatore fino al nuovo collaudo.",
                     "Merge riservato all'operatore, dopo il collaudo."):
            with self.subTest(text=text):
                self.assertTrue(mergereserve.explicit_reservation(text))

    def test_a_conditional_hold_is_released_on_the_exact_new_head_and_merged(self):
        d = self.make(ReserveGH(issue_body=f'Do the thing. {CONDITION}.'))
        self.hold_until_the_test(d)
        self.new_head(d)
        notice = self.release(d)
        self.assertIn('ha rilasciato il merge: collaudo superato', notice)
        self.assertNotIn('Riserva esplicita di merge', notice)
        self.assertEqual([a.kind for a in d.tick()], ['merge'])
        self.assertEqual(self.gh.merged, [(100, SHA2)])

    def test_a_reservation_recorded_by_a_review_stays_after_the_release(self):
        """The incident: round 2 recorded the condition as a reservation. The release lifts the
        hold and says that the reservation stays; the merge stays with the operator, also after
        a later plain approval of a new head (the current decision path)."""
        d = self.make(ReserveGH())
        self.hold_until_the_test(d)
        self.new_head(d, merge_reserved=True,
                      merge_reserved_reason=f"L'operatore chiede di {CONDITION}")
        notice = self.release(d)
        self.assertIn('Il rilascio toglie soltanto il blocco (`agent:merge-hold`)', notice)
        self.assertIn('**Riserva esplicita di merge all\'operatore**', notice)
        self.assertIn(f"review (`{REV}, round 2`): L'operatore chiede di {CONDITION}", notice)
        self.assertNotIn('merge', [a.kind for a in d.tick()])
        self.assertEqual(self.gh.merged, [])
        self.assertIn('agent:needs-operator', self.gh.labels[100])
        # A later round on a new head approves without a reservation: the recorded one stays.
        self.gh.head = 'f' * 40
        self.ws._head = 'f' * 40
        self.gh.labels[100] = {'agent:review'}
        self.gh.say('brushtyler', markdown.render_review(
            _bound_review(raw_review(verdict='approve'), round_no=3, head='f' * 40),
            header(REV_NAME)))
        p = d.snapshot().prs[0]
        d._promote(p, review.current_round(p.reviews))
        self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])
        self.assertEqual(self.gh.merged, [])

    def test_an_explicit_reservation_and_a_conditional_hold_coexist(self):
        d = self.make(ReserveGH(issue_body="Il merge di questa PR è riservato all'operatore."))
        self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])
        self.hold_until_the_test(d)
        self.gh.labels[100].discard('agent:needs-operator')
        self.new_head(d)
        notice = self.release(d)
        self.assertIn('Il rilascio toglie soltanto il blocco', notice)
        self.assertIn("testo dell'issue (`issue #7`)", notice)
        self.assertNotIn('merge', [a.kind for a in d.tick()])
        self.assertEqual(self.gh.merged, [])
        self.assertIn('agent:needs-operator', self.gh.labels[100])

    def test_the_release_lists_a_reservation_kept_only_by_the_current_receipt(self):
        """The receipt of the promotion on the head binds the reservation of the issue: once the
        issue text no longer says it, the release still lists the one the receipt keeps, as the
        merge does (``_merge_reservations`` with the thread)."""
        d = self.make(ReserveGH(issue_body="Il merge di questa PR è riservato all'operatore."))
        self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])
        self.hold_until_the_test(d)
        self.gh.labels[100].discard('agent:needs-operator')
        self.new_head(d)
        receipt = [r for _, r in self.gh.pr_receipts()
                   if r.get('state') == 'current' and r.get('head') == SHA2]
        self.assertTrue(receipt and receipt[-1].get('merge_reservations'))
        self.gh._issue_body = 'Do the thing.'
        notice = self.release(d)
        self.assertIn('Il rilascio toglie soltanto il blocco', notice)
        self.assertIn("**Riserva esplicita di merge all'operatore**", notice)
        self.assertIn("testo dell'issue (`issue #7`)", notice)
        self.assertNotIn('merge', [a.kind for a in d.tick()])
        self.assertEqual(self.gh.merged, [])

    def test_an_unreadable_thread_at_the_release_is_said(self):
        """When the thread with the receipts cannot be read, the release still lifts the hold
        and says that the reservation cannot be verified, as for the other sources."""
        d = self.make(ReserveGH())
        self.hold_until_the_test(d)
        self.new_head(d)
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop release collaudo superato')
        pr = d.snapshot().prs[0]
        self.assertEqual(pr.hold['event'], 'release')
        with mock.patch.object(self.gh, 'pr_comments',
                               side_effect=GitHubError('comments unavailable')):
            d._do_hold(pr)
        self.assertNotIn(HOLD_LABEL, self.gh.labels[100])
        notice = ' '.join(self.gh.comments[-1][1].split())
        self.assertIn("Riserva esplicita di merge all'operatore non verificabile", notice)

    def test_an_unverifiable_reservation_at_the_release_is_said(self):
        d = self.make(ReserveGH())
        self.hold_until_the_test(d)
        self.new_head(d)
        self.gh._complete = False
        notice = self.release(d)
        self.assertIn('Il rilascio toglie soltanto il blocco', notice)
        self.assertIn("Riserva esplicita di merge all'operatore non verificabile", notice)
        self.assertEqual(d.tick(), [])
        self.assertEqual(self.gh.merged, [])

    def test_the_lines_of_a_reservation_say_that_a_release_does_not_lift_it(self):
        entry = [{'source': 'review', 'ref': 'r, round 3', 'reason': CONDITION}]
        self.assertIn('`/devloop release`', mergereserve.format_lines(entry)[0])
        self.assertIn('`/devloop release`', mergereserve.format_lines(entry, 'it')[0])

    def test_the_prompts_tell_a_conditional_hold_from_a_reservation(self):
        prompts = Path(__file__).resolve().parent.parent / 'devloop' / 'prompts'
        for name in ('review.md', 'preflight.md'):
            with self.subTest(prompt=name):
                text = ' '.join((prompts / name).read_text(encoding='utf-8').split())
                self.assertIn('A hold is not a merge reservation', text)
                self.assertIn('`/devloop hold-merge`', text)
                self.assertIn('When it is unclear whether a source asks for a hold or reserves '
                              'the merge to the operator, set `merge_reserved: true`', text)
        review_text = ' '.join((prompts / 'review.md').read_text(encoding='utf-8').split())
        self.assertIn('A `merge_reserved: true` of an earlier round stays in force', review_text)


# Historical data of #1191: the title of #1185, the operator's approval on it and the two lines
# of the dispatcher's operator merge notice on PR #1189 that attributed a reservation to them.
TITLE_1185 = ('Distinguere il blocco al merge per un collaudo dalla riserva di merge '
              'dell’operatore')
APPROVE_1185 = {
    'author': {'login': 'brushtyler'},
    'created_at': '2026-12-29T22:49:38Z',
    'updated_at': '2026-12-29T22:49:38Z',
    'body': (
        '/devloop approve\n\n'
        "Approvo l'ammissione di #1185. Una riserva esplicita di merge all'operatore resta "
        'vincolante. Il blocco condizionato al collaudo segue il rilascio del supervisore sul '
        'commit esatto, con collaudo, review e CI validi. Nei casi ambigui si conserva la '
        'riserva. Restano applicabili le identità e i gate esistenti. Le riserve già registrate '
        'seguono il percorso di decisione attuale.'
    ),
}
NOTICE_1189 = (
    "  - `/devloop approve` dell'operatore (`brushtyler, 2026-12-29T22:49:38Z`): Una riserva "
    "esplicita di merge all'operatore resta vincolante",
    "  - testo dell'issue (`issue #1185`): Distinguere il blocco al merge per un collaudo dalla "
    'riserva di merge dell’operatore',
)


class RuleCitationReproTests(unittest.TestCase):
    """#1191, the case of PR #1189: the dispatcher attributed an explicit operator merge
    reservation to the title of #1185 and to the operator's approval on it, two texts that name
    the reservation as a rule rather than apply one to the work. These tests reproduce today's
    reading offline, and tell its textual origin from the review record, which reserves nothing.
    They describe the current behaviour: changing it needs the operator's decision."""

    def test_the_title_and_the_approval_of_1185_are_read_as_reservations(self):
        (from_title,) = mergereserve.issue_reservations(1185, TITLE_1185, '')
        self.assertEqual(from_title, {'source': 'issue', 'ref': 'issue #1185',
                                      'reason': TITLE_1185})
        (from_approve,) = mergereserve.approve_reservations([APPROVE_1185])
        self.assertEqual(from_approve, {
            'source': 'approve', 'ref': 'brushtyler, 2026-12-29T22:49:38Z',
            'reason': "Una riserva esplicita di merge all'operatore resta vincolante"})
        # The rest of the approval, the hold and the ambiguity rule, reserves nothing.
        self.assertEqual(mergereserve.explicit_reservation(
            'Il blocco condizionato al collaudo segue il rilascio del supervisore sul commit '
            'esatto, con collaudo, review e CI validi. Nei casi ambigui si conserva la riserva.'),
            '')
        # No review record reserves the merge: the reservation comes only from the two texts.
        plain = norm(raw_review(verdict='approve'), bound=False)
        self.assertNotIn('merge_reserved', plain)
        self.assertEqual(mergereserve.review_reservations([plain]), [])
        found = mergereserve.collect(issue_number=1185, issue_title=TITLE_1185, issue_body='',
                                     decisions=[APPROVE_1185], reviews=[plain])
        self.assertEqual(found, [from_approve, from_title])
        self.assertNotIn('review', {item['source'] for item in found})

    def test_the_notice_of_1189_is_reproduced_without_a_reservation_in_the_review(self):
        gh = ReserveGH(issue_title=TITLE_1185, issue_body='', issue_comments=[APPROVE_1185],
                       working_at='2026-12-29T23:00:00Z')
        ledger = Ledger(gh)
        d = Dispatcher(AUTO, gh, FakeWS(), FakeRunner(), log=lambda _: None,
                       identities=Identities(gh), ledger=ledger)
        pr = d.snapshot().prs[0]
        self.assertTrue(pr.reviews)
        self.assertEqual(review.merge_reserved_parts(pr.reviews), [])

        self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])
        self.assertEqual(gh.merged, [])
        self.assertIn('agent:needs-operator', gh.labels[100])
        (notice,) = [b for _, b in gh.comments if NOTICE_1189[0] in b]
        lines = notice.splitlines()
        start = lines.index(NOTICE_1189[0])
        # The PR of the fakes closes issue #7: the line names it in place of #1185.
        self.assertEqual(tuple(lines[start:start + 2]),
                         (NOTICE_1189[0], NOTICE_1189[1].replace('#1185', '#7')))
        self.assertNotIn('review (`', notice)
        (event,) = [e for e in ledger_collect(gh.pr_comments(100), lambda _: True)['events']
                    if e.get('event') == 'merge_reserved']
        self.assertEqual(event['sources'], ['approve', 'issue'])


if __name__ == '__main__':
    unittest.main()
