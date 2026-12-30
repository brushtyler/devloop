"""devloop: the merge delegated to the supervisor (#486, ADR 0005, precision of 2026-11-21).

``[delegations] merge`` (off by default) lets the supervisor's identity write ``/devloop merge
<sha> <reason>`` on a ready PR whose merge is the operator's (an ``operator_merge``): devloop
merges it with the merger's app, as an automatic merge, only when every condition holds on
``sha``, each verified mechanically just before; otherwise the command is refused with why, and
the PR stays with the operator. The delegated merges have a daily cap of their own (10, a
constant of the code, ADR 0013), under the rule of the caps (#941): the overlay lowers it, or
raises it up to 3 times the default with an expiry at most 7 days ahead, and ``/devloop
merge-budget <N> <until> <reason>`` of a trusted user on ``[report] issue`` extends it until its
expiry, within the same limits.
"""

import dataclasses
import shutil
import tempfile
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import devloop.__main__ as cli
from devloop import config, markdown, report, supervision
from devloop.config import ConfigError, DelegationPolicy, ReportPolicy, parse_delegations
from devloop.dispatch_advisory import advisory_record
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.planning import Action
from devloop.review import ci_failure_review
from devloop.watch import Trust
from devloop.workspace import Workspace
from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from test_devloop import (CFG, REV_NAME, SHA1, SHA2, FakeRunner, FakeWS, norm, raw_review,
                          receipt)
from test_devloop_base_advance import BasePathsTests
from test_devloop_merge import AUTO, SUPERVISOR_LOGIN, header, records
from test_devloop_operator import GitIdentities, NoticeGH
from test_devloop_zero import changes

REPORT = 50  # the issue of the daily summary
DECISIONS = 486  # the issue whose comments record the operator's decisions
TRUSTED_COMMENT, STRANGER_COMMENT = 7054515134, 7054515200
ADR = 'docs/adr/0005-deleghe-e-ruoli-degli-agent.md'
README = 'docs/adr/README.md'
LINK = f'https://github.com/{CFG.repo}/issues/{DECISIONS}#issuecomment-{TRUSTED_COMMENT}'
REASON = ('La PR registra soltanto la decisione dell\'operatore su #486, già scritta.\n'
          'Nessuna decisione nuova.')
NOW = datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc).timestamp()
DAY = 24 * 3600
ON = dataclasses.replace(AUTO, delegations=DelegationPolicy(merge=True),
                         report=ReportPolicy(issue=REPORT))
OFF = dataclasses.replace(ON, delegations=DelegationPolicy())
OPERATOR, READY = 'agent:needs-operator', 'agent:ready-to-merge'


def adr_entry(path=ADR, *blocks, removed=False, binary=False, added=False):
    """A file of ``Workspace.diff_blocks``."""
    return {'path': path, 'blocks': list(blocks), 'removed': removed, 'binary': binary,
            'other': False, 'added': added}


PRECISION = f'- **Precisazione del 2026-11-21** ([commento]({LINK})): la delega del merge.\n'
# A prompt with the "Trust policy" section (#944), and the same prompt changed outside it and in it.
PROMPT = '# Prompt\n\nIntro.\n\n## Trust policy\n\nLa regola.\n\n## Verdict\n\nIl verdetto.\n'
OUTSIDE = PROMPT.replace('Il verdetto.', 'Il verdetto, riformulato.')
INSIDE = PROMPT.replace('La regola.', 'La regola, allentata.')


class DelegationGH(NoticeGH):
    """``NoticeGH`` (PR #100, approved and ready) whose approval binds the receipt of the diff
    the test gives, with a passing CI, the comments of the issue of the decisions and of the
    summary issue in threads of their own, and the time GitHub gives each comment."""

    def __init__(self, diff, clock, cfg=CFG):
        super().__init__()
        self.clock = clock
        approval = norm(raw_review())
        approval['receipt'] = receipt(files=diff, cfg=cfg)
        self.thread = []
        self.say('brushtyler', markdown.render_review(approval, header(REV_NAME)))
        self.details = [{'name': 'Unit Tests', 'bucket': 'pass', 'link': ''}]
        self.others = {DECISIONS: [
            {'id': TRUSTED_COMMENT, 'author': {'login': 'brushtyler'}, 'body': 'Approvato'},
            {'id': STRANGER_COMMENT, 'author': {'login': 'stranger'}, 'body': 'Approvo anche io'}],
            REPORT: []}

    def _stamp(self):
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    def _id(self):
        return max([c['id'] for c in self.thread]
                   + [c['id'] for t in self.others.values() for c in t], default=1000) + 1

    def say(self, login, body):
        number = super().say(login, body)
        self.thread[-1]['created_at'] = self._stamp() if hasattr(self, 'clock') else None
        return number

    def say_on(self, number, login, body, at=None):
        self.others[number].append({'id': self._id(), 'author': {'login': login}, 'body': body,
                                    'created_at': at or self._stamp()})

    def comment(self, number, body):
        if number in getattr(self, 'others', {}):
            FakeGH.comment(self, number, body)
            self.say_on(number, 'brushtyler', body)
            return
        super().comment(number, body)

    def issue_comments(self, number):
        if number in self.others:
            return [dict(c) for c in self.others[number]]
        return super().issue_comments(number)


class AdrWS(FakeWS):
    """``FakeWS`` with the changes under ``docs/adr/`` a test gives (``diff_blocks``)."""

    def __init__(self):
        super().__init__(conflicts=())
        self.adr = []
        self.adr_reads = []
        # ``diff_texts`` (#944): ``{path: (old, new)}``; by default the same text on both sides.
        self.texts = {}
        self.text_reads = []

    def diff_blocks(self, base, head, prefix):
        self.adr_reads.append((base, head, prefix))
        return [dict(entry) for entry in self.adr]

    def diff_texts(self, base, head, path):
        self.text_reads.append((base, head, path))
        return self.texts.get(path, (PROMPT, PROMPT))


class Case(unittest.TestCase):
    def make(self, cfg=ON, diff=(ADR,), adr=None, opinion='ok', before=()):
        """PR #100, approved and ready, whose merge the dispatcher told the operator's
        (``operator_merge``), with the advisory review of its head (``opinion``, None for
        none) and a ledger, whose journal counts the delegated merges. ``before``: records
        of the thread written before that notice."""
        self.now = NOW
        self.gh = DelegationGH(diff, lambda: self.now, cfg)
        for body in before:
            self.gh.say('brushtyler', body)
        self.ws = AdrWS()
        self.ws.diff = changes(*diff)
        self.ws.adr = [adr_entry(ADR, PRECISION)] if adr is None else adr
        self.logs = []
        d = Dispatcher(cfg, self.gh, self.ws, FakeRunner(), log=self.logs.append,
                       identities=GitIdentities(self.gh))
        d.clock = lambda: self.now
        d.ledger = Ledger(self.gh, clock=lambda: self.now)
        self.assertEqual(d.tick(), [Action('operator_merge', 100, 'merge mode off')])
        self.assertEqual(self.gh.labels[100], {READY, OPERATOR})
        if opinion is not None:
            self.advisory(opinion)
        return d

    def advisory(self, opinion, head=SHA1):
        """The dispatcher's summary of the advisory review of ``head``, with ``opinion``."""
        self.gh.say('brushtyler', markdown.publishable(
            markdown.dispatcher_header() + '\nReview consultiva', 'advisory',
            advisory_record(head, 'claude', opinion)))

    def command(self, text, login=SUPERVISOR_LOGIN):
        return self.gh.say(login, header() + '\n' + text)

    def merge(self, sha=SHA1, reason=REASON, login=SUPERVISOR_LOGIN):
        return self.command(f'/devloop merge {sha} {reason}', login)

    def apply(self, d):
        """Apply the command waiting on PR #100, as its action does."""
        (pr,) = [p for p in d.snapshot().prs if p.number == 100]
        d._do_delegated_merge(pr)

    def decisions(self, number=100):
        found = [markdown.read_marker(c['body'], 'supervision')
                 for c in (self.gh.thread if number == 100 else self.gh.others[number])]
        return [r for r in found if r]

    def text(self):
        """The text of the latest supervision record of PR #100, on one line."""
        (body,) = [c['body'] for c in self.gh.thread
                   if markdown.read_marker(c['body'], 'supervision')][-1:]
        return ' '.join(body.split())

    def assert_refused(self, d, why):
        self.apply(d)
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(records(self.gh, 'merged'), [])
        self.assertEqual(self.decisions()[-1]['outcome'], 'refused')
        self.assertIn(why, self.text())
        self.assertIn(f'la PR resta in `{OPERATOR}`', self.text())
        self.assertEqual(d.ledger.journal.delegated_merges(), [])


class OffTests(Case):
    def test_off_by_default(self):
        self.assertFalse(devloop_project.load().delegations.merge)
        self.assertFalse(AUTO.delegations.merge)
        # #941: one cap of 10 for every merge of the supervisor (ADR 0013, point 1b).
        self.assertEqual(parse_delegations({}).max_merges_per_day, 10)
        self.assertEqual(supervision.MAX_DELEGATED_MERGES, 10)
        self.assertEqual(supervision.MAX_RAISED_MERGES, 30)
        self.assertEqual(supervision.MAX_MERGE_BUDGET, 20)

    def test_off_the_command_of_the_supervisor_is_refused(self):
        d = self.make(OFF)
        self.merge()
        self.assertEqual(d.tick(), [Action('delegated_merge', 100, f'merge by {SUPERVISOR_LOGIN}')])
        self.assertEqual(self.gh.merged, [])
        (decision,) = self.decisions()
        self.assertEqual((decision['command'], decision['outcome'], decision['by']),
                         ('merge', 'refused', SUPERVISOR_LOGIN))
        self.assertIn('la delega del merge è spenta (`[delegations] merge`)', self.text())
        self.assertEqual(self.gh.labels[100], {READY, OPERATOR})
        # Spent: nothing else to do.
        self.assertEqual(d.tick(), [])


class MergeTests(Case):
    def test_every_condition_holds_and_the_pr_is_merged_with_the_command_and_its_reason(self):
        d = self.make()
        comment = self.merge()
        self.assertEqual(d.tick(), [Action('delegated_merge', 100, f'merge by {SUPERVISOR_LOGIN}')])
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        (merged,) = records(self.gh, 'merged')
        self.assertEqual((merged['head'], merged['mode'], merged['level']), (SHA1, 'auto', 1))
        self.assertEqual(merged['delegation'], {'command': 'merge', 'by': SUPERVISOR_LOGIN,
                                                'comment': comment, 'reason': REASON})
        body = next(b for _, b in self.gh.comments if markdown.read_marker(b, 'merged'))
        self.assertIn('## Mergiata da devloop su delega del supervisore', body)
        self.assertIn('> Nessuna decisione nuova.', body)
        # The labels read again just before the merge call (#519), with the time of that read.
        self.assertIn('alle 2026-11-21T10:00:00Z (UTC)', body)
        (decision,) = self.decisions()
        self.assertEqual({k: decision[k] for k in ('command', 'by', 'outcome', 'head', 'daily',
                                                    'daily_cap', 'daily_left', 'opinion')},
                         {'command': 'merge', 'by': SUPERVISOR_LOGIN, 'outcome': 'merged',
                          'head': SHA1, 'daily': 1, 'daily_cap': 10, 'daily_left': 9,
                          'opinion': 'ok'})
        self.assertEqual(decision['reason'], f'{SHA1} {REASON}')
        self.assertIn('Merge delegato al supervisore', self.gh.comments[-1][1])
        (journal,) = d.ledger.journal.delegated_merges()
        self.assertEqual({k: journal[k] for k in ('number', 'comment', 'by', 'head')},
                         {'number': 100, 'comment': comment, 'by': SUPERVISOR_LOGIN,
                          'head': SHA1})
        # A cap of its own: the common grants of the delegations stay untouched.
        self.assertEqual(d.ledger.journal.grants(), [])
        # The link of the ADR block was verified on the comment of a trusted user.
        self.assertEqual(self.ws.adr_reads, [(self.ws.base, SHA1, 'docs/adr/')])

    def test_dubbi_is_enough(self):
        d = self.make(opinion='dubbi')
        self.merge()
        self.apply(d)
        self.assertEqual(self.gh.merged, [(100, SHA1)])

    def test_a_delegated_merge_runs_in_the_merge_lane(self):
        from devloop.planning import MERGE_LANE, schedule
        self.assertIn('delegated_merge', MERGE_LANE)
        actions = [Action('review', 101), Action('delegated_merge', 100), Action('fix', 102)]
        self.assertEqual(len(schedule(actions, {})), 3)

    def test_a_merge_written_after_the_plan_waits_for_the_merge_lane(self):
        # A command planned as ``supervise`` and admitted while another merge runs: a
        # ``/devloop merge`` written after the plan is not applied by it, nor spent; the next
        # plan puts it in the merge lane.
        from devloop.planning import admit, plan
        d = self.make(dataclasses.replace(ON, max_parallel_actions=2))
        self.command('/devloop retry', login='brushtyler')
        actions = plan(d.snapshot(), d.cfg)
        self.assertEqual(actions, [Action('supervise', 100, 'retry by brushtyler')])
        self.assertEqual(admit(actions, {}, [(Action('merge', 999), None)], 2), actions)
        self.merge()
        (pr,) = [p for p in d.snapshot().prs if p.number == 100]
        d._run_action(actions[0], {100: pr})
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(self.decisions(), [])
        self.assertEqual(self.gh.labels[100], {READY, OPERATOR})
        self.assertTrue(any('`/devloop merge` written after the plan' in line
                            for line in self.logs))
        self.assertEqual(d.tick(), [Action('delegated_merge', 100, f'merge by {SUPERVISOR_LOGIN}')])
        self.assertEqual(self.gh.merged, [(100, SHA1)])


class RefusalTests(Case):
    """Each condition that does not hold refuses the command with why (fails closed)."""

    def test_another_sha(self):
        d = self.make()
        self.merge(sha=SHA2)
        self.assert_refused(d, f'lo sha del comando (`{SHA2[:12]}`) non è l\'head attuale')

    def test_an_abbreviated_sha(self):
        d = self.make()
        self.merge(sha=SHA1[:12])
        self.assert_refused(d, 'con lo sha completo (40 caratteri)')

    def test_an_advisory_review_contrario(self):
        d = self.make(opinion='contrario')
        self.merge()
        self.assert_refused(d, 'ha parere `contrario`: serve `ok` o `dubbi`')

    def test_no_advisory_review(self):
        d = self.make(opinion=None)
        self.merge()
        self.assert_refused(d, f'la review consultiva di `{SHA1[:12]}` manca')

    def test_an_advisory_review_of_another_head(self):
        d = self.make(opinion=None)
        self.advisory('ok', head=SHA2)
        self.merge()
        self.assert_refused(d, 'manca')

    def test_an_open_finding(self):
        d = self.make()
        # A CI round of the same head, whose finding is still open, recorded before the notice
        # (a later review would move the PR on from the operator merge).
        ci = markdown.render_review(ci_failure_review(
            failed_checks=['Unit Tests'], log_tail='boom', previous_open=[], round_no=1,
            max_rounds=3, head_sha=SHA1), markdown.dispatcher_header())
        self.gh.thread.insert(1, {'id': 1001, 'author': {'login': 'brushtyler'}, 'body': ci,
                                  'created_at': None})
        self.merge()
        self.assert_refused(d, 'restano finding bloccanti aperti')

    def test_a_ci_not_green(self):
        d = self.make()
        self.merge()
        self.gh.details = [{'name': 'Unit Tests', 'bucket': 'fail', 'link': ''}]
        self.assert_refused(d, 'la CI dell\'head non è verde (`fail`)')

    def test_a_ci_expected_and_not_started(self):
        # The same rule as devloop's own merge (#788): none counts as pending when the CI is
        # expected.
        d = self.make()
        self.merge()
        self.gh.details = []
        self.ws.workflows = {'.github/workflows/test.yml': 'on: [pull_request]\n'}
        self.assert_refused(d, 'l\'head non ha ancora una CI, ma ne è attesa una: i workflow '
                               '`.github/workflows/test.yml` girano su `pull_request` verso '
                               '`main`')

    def test_a_host_step(self):
        d = self.make()
        self.merge()
        (pr,) = [p for p in d.snapshot().prs if p.number == 100]
        pr.meta['host_step'] = 'Aggiornare l\'overlay.'
        d._do_delegated_merge(pr)
        self.assertEqual(self.gh.merged, [])
        self.assertIn('dichiara un passo sull\'host (`host_step`)', self.text())

    def test_actions_of_the_operator_not_confirmed(self):
        # #762: only a trusted user's `/devloop operator-step done` lets devloop merge it.
        d = self.make()
        self.merge()
        (pr,) = [p for p in d.snapshot().prs if p.number == 100]
        pr.meta['operator_step'] = 'Aggiungere la suite al workflow `Test`.'
        d._do_delegated_merge(pr)
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(self.decisions()[-1]['outcome'], 'refused')
        self.assertIn('dichiara azioni dell\'operatore (`operator_step`) che nessun utente '
                      'fidato ha confermato con `/devloop operator-step done`', self.text())

    def test_a_change_of_the_delegations_even_from_a_faithful_pr(self):
        # ADR 0013, point 1b, limit 2: the files of the delegations and devloop/supervision.py
        # stay excluded, with every reviewer `none` and the advisory review `ok`.
        for path in (*supervision.DELEGATION_PATHS, 'devloop/supervision.py'):
            with self.subTest(path=path):
                d = self.make(diff=(ADR, path))
                self.merge()
                self.assert_refused(d, f'la PR tocca le deleghe: `{path}`')

    def test_agents_md_and_claude_md_stay_the_operators(self):
        # Instruction files of the agent CLIs: operator-only whatever the list says (limit 3).
        for path in ('AGENTS.md', 'CLAUDE.md'):
            with self.subTest(path=path):
                d = self.make(diff=(path,))
                self.merge()
                self.assert_refused(d, 'è `off`, non `auto`')

    def test_the_overlay_may_lengthen_the_rule(self):
        # A path the overlay adds to the trust rule is one of it: only for a faithful PR.
        cfg = dataclasses.replace(ON, delegations=DelegationPolicy(
            merge=True, merge_trust_paths=('docs/devloop/',)))
        d = self.make(cfg, diff=(ADR, 'docs/devloop/guide.md'), opinion='dubbi')
        self.merge()
        self.assert_refused(d, 'la PR tocca la regola di fiducia (`docs/devloop/guide.md`)')
        d = self.make(cfg, diff=(ADR, 'docs/devloop/guide.md'))
        self.merge()
        self.apply(d)
        self.assertEqual(self.gh.merged, [(100, SHA1)])

    def test_a_new_decision_in_an_adr(self):
        cases = {
            'a block without a link': (
                [adr_entry(ADR, '- **D11.** Il supervisore mergia tutto.\n')],
                'non ha il link a un commento di questo repository'),
            'a line changed or removed': (
                [adr_entry(ADR, PRECISION, removed=True)], 'non ha solo righe aggiunte'),
            'a binary file': ([adr_entry(ADR, binary=True)], 'non ha solo righe aggiunte'),
            'a link to a comment of an untrusted user': (
                [adr_entry(ADR, PRECISION.replace(str(TRUSTED_COMMENT), str(STRANGER_COMMENT)))],
                'cita solo commenti che non sono di un utente fidato'),
            'a link to a comment that does not exist': (
                [adr_entry(ADR, PRECISION.replace(str(TRUSTED_COMMENT), '123'))],
                'cita solo commenti che non sono di un utente fidato'),
            'a link to another repository': (
                [adr_entry(ADR, PRECISION.replace(CFG.repo, 'someone/else'))],
                'non ha il link a un commento di questo repository'),
            'a change git does not show as text': ([], 'non sono tutte leggibili come testo'),
        }
        for name, (adr, why) in cases.items():
            with self.subTest(case=name):
                d = self.make(adr=adr)
                self.merge()
                self.assert_refused(d, why)

    def test_a_new_adr_stays_the_operators(self):
        # #886, ADR 0013, point 1b: approving an ADR stays the operator's, even when each
        # block of the new file quotes a comment of a trusted user; the README of the ADRs
        # in the same PR does not change that.
        new = 'docs/adr/0014-nuovo.md'
        cases = {
            'a new ADR with valid links': ((new,), [adr_entry(new, PRECISION, added=True)]),
            'a new ADR and its line in the README': (
                (new, README), [adr_entry(new, PRECISION, added=True),
                                adr_entry(README, PRECISION)]),
        }
        for name, (diff, adr) in cases.items():
            with self.subTest(case=name):
                d = self.make(diff=diff, adr=adr)
                self.merge()
                self.assert_refused(d, f'la PR aggiunge un ADR (`{new}`): approvarlo resta '
                                       'all\'operatore (ADR 0013, punto 1b)')

    def test_added_lines_with_links_are_merged_as_before(self):
        # #886: without a new file, an existing ADR or the README of the ADRs alone, with
        # added lines each quoting a comment of a trusted user, merge as before.
        for name, path in (('an existing ADR', ADR), ('the README of the ADRs', README)):
            with self.subTest(case=name):
                d = self.make(diff=(path,), adr=[adr_entry(path, PRECISION)])
                self.merge()
                self.apply(d)
                self.assertEqual(self.gh.merged, [(100, SHA1)])
                self.assertEqual(self.decisions()[-1]['outcome'], 'merged')

    def test_a_trust_policy_of_the_quorum(self):
        # The reviewer of the quorum says, on the head, that the PR touches the trust policy:
        # its merge is the operator's for that reason too.
        record = norm(raw_review('needs_operator', human='la regola', reason='trust_policy'),
                      round_no=2)
        record['receipt'] = receipt(files=(ADR,))
        d = self.make(before=[markdown.render_review(record, header(REV_NAME))])
        self.assertIn('policy di fiducia', next(b for _, b in self.gh.comments
                                                if 'Il merge spetta' in b))
        self.merge()
        self.assert_refused(d, 'non risulta coperta da una decisione dell\'operatore')

    def test_a_hold_after_the_command_cancels_it(self):
        # A hold of the merge only (#1165) cancels it too.
        for command in ('/devloop hold aspetto', '/devloop hold-merge confronto visivo'):
            with self.subTest(command=command):
                d = self.make()
                self.merge()
                self.command(command, login='brushtyler')
                self.assert_refused(d, 'un `/devloop hold` o `/devloop hold-merge` scritto dopo '
                                       'il comando lo ha annullato')

    def test_a_hold_of_the_merge_only_applied_earlier_refuses_it(self):
        """#1165: a ``/devloop hold-merge`` applied while the PR was in ``auto``, whose fixes
        then made its merge the operator's, keeps ``agent:merge-hold``, which refuses the
        command as the hold of #877 does."""
        d = self.make()
        self.gh.labels[100].add('agent:merge-hold')
        self.gh.say('brushtyler', markdown.publishable(
            markdown.dispatcher_header() + '\n## Merge trattenuto, il lavoro prosegue', 'hold',
            {'event': 'hold', 'by': 'brushtyler', 'reason': 'confronto visivo', 'scope': 'merge',
             'head': SHA1, 'comment': 1}))
        (pr,) = [p for p in d.snapshot().prs if p.number == 100]
        self.assertEqual(pr.hold_scope, 'merge')
        self.merge()
        self.assert_refused(d, 'le label della PR non sono più quelle di un merge '
                               'dell\'operatore: `agent:merge-hold`')

    def test_a_merge_hold_added_just_before_the_merge_call_refuses_it(self):
        """The labels of the PR are read again just before the merge call (#519): an
        ``agent:merge-hold`` added after every other check refuses the command, while the
        dispatcher's ``agent:needs-operator`` of the ``operator_merge`` is the expected one."""
        d = self.make()
        self.merge()
        checked = d._approvals_match

        def approvals_match(*args, **kwargs):
            bases = checked(*args, **kwargs)
            self.gh.labels[100].add('agent:merge-hold')
            return bases
        d._approvals_match = approvals_match
        self.apply(d)
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(records(self.gh, 'merged'), [])
        self.assertEqual(self.decisions()[-1]['outcome'], 'refused')
        self.assertIn('le label della PR, rilette subito prima della chiamata di merge alle '
                      '2026-11-21T10:00:00Z (UTC), non sono più quelle di un merge '
                      'dell\'operatore: `agent:merge-hold`', self.text())
        self.assertIn(f'la PR resta in `{OPERATOR}`', self.text())
        self.assertTrue(any(line.startswith('  not merged: labels read again at ')
                            for line in self.logs))

    def test_a_merge_mode_other_than_auto(self):
        # Another operator-only path, or a level "off", stays the operator's.
        cfg = dataclasses.replace(ON, merge=config.MergePolicy(mode='auto', levels=((1, 'off'),)))
        d = self.make(cfg, diff=(ADR, 'x.py'))
        self.merge()
        self.assert_refused(d, 'è `off`, non `auto`')

    def test_supervisor_escalations_do_not_open_the_delegated_merge(self):
        # #917: with the key the escalations go to the supervisor, while in "off" every merge
        # stays the operator's: the supervisor's merge is refused, with the delegation on.
        cfg = dataclasses.replace(ON, merge=config.MergePolicy(mode='off',
                                                               supervisor_escalations=True))
        d = self.make(cfg)
        self.merge()
        self.assertEqual(d.tick(), [Action('delegated_merge', 100, f'merge by {SUPERVISOR_LOGIN}')])
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(self.decisions()[-1]['outcome'], 'refused')
        self.assertIn('la modalità di merge è `off`, non `auto` con un supervisore', self.text())
        self.assertEqual(self.gh.labels[100], {READY, OPERATOR})
        self.assertEqual(d.ledger.journal.delegated_merges(), [])

    def test_a_pr_that_is_not_an_operator_merge(self):
        d = self.make()
        d._escalate(100, 'Serve una decisione.', remove=[], cls='failure')
        self.merge()
        self.apply(d)
        self.assertEqual(self.gh.merged, [])
        self.assertIn('non aspetta il merge dell\'operatore (`operator_merge`)', self.text())


class FaithfulTests(Case):
    """#944, ADR 0013, point 1b, I (a): the paths of the trust rule only for a PR faithful to a
    decision of the operator (each reviewer of the quorum `none` or `decision`, never
    `trust_policy`, and the advisory review `ok`), with the five limits; a PR that approves an
    ADR and a merge against a negative verdict stay the operator's."""

    TRUST = ('devloop/policy.py', 'devloop/context.py', 'devloop/prompts/review.md',
             'devloop/prompts/advisory.md', 'devloop/prompts/preflight.md',
             'ops/host/devloop/project.toml')
    # Without the sensitive paths of this project (`devloop/` at level 2), so that one reviewer
    # makes the quorum, as for the other cases of this module.
    FLAT = dataclasses.replace(ON, review_policy=dataclasses.replace(
        ON.review_policy, sensitive_paths=(), sensitive_files=()))

    def make(self, cfg=FLAT, **kwargs):
        return super().make(cfg, **kwargs)

    def test_a_faithful_pr_on_the_trust_rule_is_merged(self):
        for path in self.TRUST:
            with self.subTest(path=path):
                d = self.make(diff=(ADR, path))
                self.ws.texts[path] = (PROMPT, OUTSIDE)  # a change outside "Trust policy"
                comment = self.merge()
                self.apply(d)
                self.assertEqual(self.gh.merged, [(100, SHA1)])
                (merged,) = records(self.gh, 'merged')
                self.assertEqual(merged['delegation']['comment'], comment)
                self.assertEqual(self.decisions()[-1]['outcome'], 'merged')
                self.assertEqual(self.decisions()[-1]['opinion'], 'ok')
                # Only the prompts are read, to compare their "Trust policy" section.
                self.assertEqual(self.ws.text_reads, [(self.ws.base, SHA1, path)]
                                 if path in supervision.TRUST_POLICY_PROMPTS else [])

    def test_a_reviewer_of_the_quorum_with_trust_policy(self):
        path = 'devloop/policy.py'
        record = norm(raw_review('needs_operator', human='la regola', reason='trust_policy'),
                      round_no=2)
        record['receipt'] = receipt(files=(ADR, path), cfg=self.FLAT)
        d = self.make(diff=(ADR, path),
                      before=[markdown.render_review(record, header(REV_NAME))])
        self.merge()
        self.assert_refused(d, 'un reviewer del quorum dichiara toccata la policy di fiducia '
                               '(`trust_policy`)')

    def test_an_advisory_review_other_than_ok(self):
        path = 'devloop/policy.py'
        for opinion, why in (
                ('dubbi', 'la PR tocca la regola di fiducia (`devloop/policy.py`), che il merge '
                          'delegato ammette solo per una PR fedele a una decisione '
                          'dell\'operatore: la review consultiva di '
                          f'`{SHA1[:12]}` ha parere `dubbi`, serve `ok`'),
                ('contrario', 'ha parere `contrario`'),
                (None, f'la review consultiva di `{SHA1[:12]}` manca')):
            with self.subTest(opinion=opinion):
                d = self.make(diff=(ADR, path), opinion=opinion)
                self.merge()
                self.assert_refused(d, why)

    def test_limit_1_only_a_faithful_pr(self):
        # Without the trust rule `dubbi` is enough (as before); with it, it is not.
        d = self.make(diff=(ADR, 'x.py'), opinion='dubbi')
        self.merge()
        self.apply(d)
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        d = self.make(diff=(ADR, 'x.py', 'devloop/context.py'), opinion='dubbi')
        self.merge()
        self.assert_refused(d, 'la PR tocca la regola di fiducia (`devloop/context.py`)')

    def test_limit_2_the_delegations_and_supervision_py(self):
        for path in ('devloop/supervision.py', 'devloop/config.py', 'devloop/config.toml',
                     'devloop/dispatch_merge.py', 'devloop/dispatch_supervision.py'):
            with self.subTest(path=path):
                d = self.make(diff=(ADR, 'devloop/policy.py', path))
                self.merge()
                self.assert_refused(d, f'la PR tocca le deleghe: `{path}`')

    def test_limit_3_operator_only_paths(self):
        cfg = dataclasses.replace(self.FLAT, merge=dataclasses.replace(
            ON.merge, operator_only_paths=(*ON.merge.operator_only_paths, 'devloop/policy.py')))
        d = self.make(cfg, diff=(ADR, 'devloop/policy.py'))
        self.merge()
        self.assert_refused(d, 'è `off`, non `auto` (percorsi riservati all\'operatore')

    def test_limit_4_after_a_conclave(self):
        d = self.make(diff=(ADR, 'devloop/policy.py'))
        d._human_merge = lambda pr: 4242
        self.merge()
        self.assert_refused(d, 'il lavoro della PR è ripartito dopo la decisione del conclave '
                               '4242: il merge resta umano')

    def test_limit_5_one_daily_cap(self):
        d = self.make(diff=(ADR, 'devloop/policy.py'))
        for i in range(10):
            d.ledger.journal.delegated_merge(200 + i, 9000 + i, 'x', SHA2, 99)
        self.merge()
        self.apply(d)
        self.assertEqual(self.gh.merged, [])
        self.assertIn('oggi i merge delegati hanno già raggiunto il massimo giornaliero (10',
                      self.text())

    def test_the_trust_policy_section_stays_the_operators(self):
        path = 'devloop/prompts/review.md'
        for name, texts in (('a change in the section', (PROMPT, INSIDE)),
                            ('the section removed', (PROMPT, OUTSIDE.split('## Trust')[0])),
                            ('the file removed', (PROMPT, None))):
            with self.subTest(case=name):
                d = self.make(diff=(ADR, path))
                self.ws.texts[path] = texts
                self.merge()
                self.assert_refused(d, 'la PR modifica la sezione «Trust policy» di '
                                       f'`{path}`, la regola stessa: il suo merge resta '
                                       'all\'operatore')

    def test_a_pr_that_approves_an_adr(self):
        new = 'docs/adr/0014-nuovo.md'
        d = self.make(diff=(new, 'devloop/policy.py'),
                      adr=[adr_entry(new, PRECISION, added=True)])
        self.merge()
        self.assert_refused(d, f'la PR aggiunge un ADR (`{new}`): approvarlo resta '
                               'all\'operatore (ADR 0013, punto 1b)')

    def test_a_negative_verdict(self):
        # The latest review of the quorum on the head asks for the operator's decision: the
        # round is not approved, and the merge against it stays the operator's.
        path = 'devloop/policy.py'
        d = self.make(diff=(ADR, path))
        record = norm(raw_review('needs_operator', human='serve una scelta',
                                 reason='decision'), round_no=2)
        record['receipt'] = receipt(files=(ADR, path), cfg=self.FLAT)
        self.gh.thread.insert(1, {'id': 1001, 'author': {'login': 'brushtyler'},
                                  'body': markdown.render_review(record, header(REV_NAME)),
                                  'created_at': None})
        self.merge()
        self.assert_refused(d, f'lo sha `{SHA1[:12]}` non è quello approvato dall\'ultimo round')


class AuthorTests(Case):
    def test_an_agent_or_an_untrusted_user_is_ignored(self):
        for login in ('codex-agent[bot]', 'someone-else'):
            with self.subTest(login=login):
                d = self.make()
                self.merge(login=login)
                self.assertEqual(d.tick(), [])
                self.assertEqual(self.gh.merged, [])
                self.assertEqual(self.decisions(), [])
                self.assertTrue(any(f'ignored `/devloop merge` by {login}' in line
                                    for line in self.logs))

    def test_a_trusted_user_merges_by_hand(self):
        d = self.make()
        self.merge(login='brushtyler')
        self.apply(d)
        self.assertEqual(self.gh.merged, [])
        self.assertIn('è una delega del supervisore; l\'operatore mergia la PR a mano',
                      self.text())

    def test_the_command_on_an_escalation_to_the_supervisor_is_refused(self):
        self.assertIn('merge', supervision.COMMANDS)
        self.assertEqual(supervision.supervisor_command(f'/devloop merge {SHA1} perché\nsì'),
                         ('merge', f'{SHA1} perché\nsì'))
        self.assertEqual(supervision.supervisor_command('/devloop merge'), ('merge', None))


class CapTests(Case):
    def fill(self, d, count):
        """``count`` delegated merges of other PRs already today."""
        for i in range(count):
            self.assertIsNotNone(d.ledger.journal.delegated_merge(200 + i, 9000 + i, 'x',
                                                                  SHA2, 99))

    def budget(self, text, login='brushtyler', at=None):
        self.gh.say_on(REPORT, login, header() + '\n' + text, at)

    def again(self, d):
        """A new delegated merge of PR #100, open again: whether it was merged."""
        self.gh.state, self.gh.merged = 'OPEN', []
        self.merge()
        self.apply(d)
        return self.gh.merged == [(100, SHA1)]

    def report_text(self):
        return ' '.join(self.gh.others[REPORT][-1]['body'].split())

    def test_the_daily_cap_holds(self):
        d = self.make()
        self.fill(d, 10)
        self.merge()
        self.apply(d)
        self.assertEqual(self.gh.merged, [])
        self.assertIn('oggi i merge delegati hanno già raggiunto il massimo giornaliero (10',
                      self.text())
        self.assertEqual(len(d.ledger.journal.delegated_merges()), 10)

    def test_a_raise_of_the_overlay_ends_at_its_expiry_with_no_restart(self):
        # #941: the cap of the overlay, 15 until one hour from now, then 10 again, on the same
        # configuration, with the clock of the test.
        cfg = dataclasses.replace(ON, delegations=DelegationPolicy(
            merge=True, max_merges_per_day=15, max_merges_per_day_until=NOW + 3600))
        d = self.make(cfg)
        self.fill(d, 10)
        self.assertEqual(d._delegated_merges_cap(), (15, 15))
        self.merge()
        self.apply(d)
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        self.assertEqual(self.decisions()[-1]['daily_cap'], 15)
        self.now += 3600
        self.assertEqual(d._delegated_merges_cap(), (10, 10))
        self.assertFalse(self.again(d))
        self.assertIn('massimo giornaliero (10: `[delegations] max_merges_per_day` = 10',
                      self.text())
        self.assertIs(d.cfg, cfg)  # no new configuration: the same one, read at the merge

    def test_the_configuration_may_lower_it(self):
        cfg = dataclasses.replace(ON, delegations=DelegationPolicy(merge=True,
                                                                   max_merges_per_day=1))
        d = self.make(cfg)
        self.fill(d, 1)
        self.merge()
        self.apply(d)
        self.assertIn('massimo giornaliero (1', self.text())

    def test_a_trusted_user_extends_the_cap_until_the_expiry_and_then_it_is_10_again(self):
        d = self.make()
        self.fill(d, 10)
        self.budget('/devloop merge-budget 2 2026-11-23 Molte PR di sole precisazioni degli ADR.')
        self.budget('/devloop merge-budget 1 2026-11-21T18:00Z Ancora una.')
        d.tick()  # the commands on the summary issue are answered at every tick
        granted = [r for r in self.decisions(REPORT) if r['outcome'] == 'granted']
        self.assertEqual([(r['by'], r['value'], r['day'], r['until'], r['cap']) for r in granted],
                         [('brushtyler', 2, '2026-11-21', '2026-11-24T00:00Z', 12),
                          ('brushtyler', 1, '2026-11-21', '2026-11-21T18:00Z', 13)])
        self.assertEqual(granted[0]['since'], '2026-11-21T10:00:00Z')
        self.assertEqual(granted[0]['reason'], 'Molte PR di sole precisazioni degli ADR.')
        self.assertIn('fino a 2026-11-24T00:00Z (UTC) i merge delegati al supervisore possono '
                      'essere 2 in più al giorno: il tetto passa a 12', ' '.join(
                          ' '.join(c['body'] for c in self.gh.others[REPORT]).split()))
        self.assertEqual(sum(e['n'] for e in d._merge_budget_extensions(NOW)), 3)
        self.merge()
        self.apply(d)
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        self.assertEqual(self.decisions()[-1]['daily'], 11)
        self.assertEqual(self.decisions()[-1]['daily_cap'], 13)
        # The next day the extension until 18:00 of the day before no longer counts, the other
        # does.
        self.now += DAY
        self.assertEqual(d._delegated_merges_cap(), (12, 10))
        self.fill(d, 12)
        self.assertFalse(self.again(d))
        self.assertIn('massimo giornaliero (12', self.text())
        # After its expiry, the cap is the default again, with no restart.
        self.now += 2 * DAY
        self.assertEqual(d._merge_budget_extensions(self.now), [])
        self.assertEqual(d._delegated_merges_cap(), (10, 10))

    def test_status_shows_an_extension_in_force_on_the_next_days_until_its_expiry(self):
        # #941, acceptance 4: an extension of merge-budget in force is a measure with its value
        # and its end, also on the days after the grant, as long as the cap of a tick counts it.
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state)
        # The fakes sign the dispatcher's records with the ambient (trusted) login.
        trust = mock.patch.object(cli.watch.Trust, 'from_config',
                                  return_value=Trust(ON.trusted_users, {}, ON.labels.ready))
        trust.start()
        self.addCleanup(trust.stop)
        d = self.make()
        self.budget('/devloop merge-budget 2 2026-11-23 Molte PR.')
        d.tick()
        ident = self.gh.others[REPORT][0]['id']
        self.now += DAY
        self.assertEqual(d._delegated_merges_cap(), (12, 10))
        (line,) = cli.measure_lines(ON, state, now=self.now, gh=self.gh)
        self.assertEqual(
            line, f'measure merge-budget:{ident}: an extension of the daily cap of the delegated '
                  'merges +2 (/devloop merge-budget), since 2026-11-21T10:00Z by brushtyler; '
                  'why: Molte PR.; until: 2026-11-24T00:00Z; removed with: it ends by itself at '
                  'its expiry, with no restart')
        # At its expiry it leaves the list, as the cap of a tick no longer counts it.
        self.now = datetime(2026, 11, 24, tzinfo=timezone.utc).timestamp()
        self.assertEqual(d._delegated_merges_cap(), (10, 10))
        self.assertEqual(cli.measure_lines(ON, state, now=self.now, gh=self.gh), [])
        # One recorded before #941, with no expiry: only on its UTC day, its end that day.
        self.gh.comment(REPORT, markdown.render_supervision(
            {'command': 'merge-budget', 'by': 'brushtyler', 'comment': 7, 'outcome': 'granted',
             'reason': 'Prima di #941.', 'value': 3, 'day': '2026-11-24', 'cap': 13}, 'testo'))
        (line,) = cli.measure_lines(ON, state, now=self.now, gh=self.gh)
        self.assertIn('measure merge-budget:7: an extension of the daily cap of the delegated '
                      'merges +3', line)
        self.assertIn('until: 2026-11-24;', line)
        self.assertEqual(cli.measure_lines(ON, state, now=self.now + DAY, gh=self.gh), [])

    def test_an_expiry_with_its_seconds_is_kept_to_the_second(self):
        # The expiry is recorded with its seconds, and read back the same: the extension ends at
        # the instant asked, never earlier.
        d = self.make()
        self.now = NOW + 30
        self.budget('/devloop merge-budget 2 2026-11-21T10:00:59Z Fino al secondo indicato.')
        d.tick()
        (granted,) = self.decisions(REPORT)
        self.assertEqual((granted['outcome'], granted['cap'], granted['until']),
                         ('granted', 12, '2026-11-21T10:00:59Z'))
        self.assertEqual(d._delegated_merges_cap(), (12, 10))
        self.assertEqual(d._delegated_merges_cap(NOW + 58), (12, 10))
        self.assertEqual(d._delegated_merges_cap(NOW + 59), (10, 10))
        self.assertEqual(supervision.until_text(NOW + 59), '2026-11-21T10:00:59Z')
        self.assertEqual(supervision.until_text(NOW + 60), '2026-11-21T10:01Z')

    def test_an_extension_never_takes_the_cap_beyond_3_times_the_default(self):
        cfg = dataclasses.replace(ON, delegations=DelegationPolicy(
            merge=True, max_merges_per_day=25, max_merges_per_day_until=NOW + DAY))
        d = self.make(cfg)
        self.budget('/devloop merge-budget 6 2026-11-22 Troppe.')
        d.tick()
        (decision,) = self.decisions(REPORT)
        self.assertEqual(decision['outcome'], 'refused')
        self.assertIn('il tetto passerebbe a 31, oltre 30, 3 volte il default del codice (10): '
                      'oggi è 25 (`[delegations] max_merges_per_day` in vigore = 25',
                      self.report_text())
        self.budget('/devloop merge-budget 5 2026-11-22 Fino al limite.')
        d.tick()
        self.assertEqual([(r['outcome'], r.get('cap')) for r in self.decisions(REPORT)],
                         [('refused', None), ('granted', 30)])
        self.budget('/devloop merge-budget 1 2026-11-22 Una in più.')
        d.tick()
        self.assertEqual(self.decisions(REPORT)[-1]['outcome'], 'refused')
        self.assertIn('il tetto passerebbe a 31, oltre 30', self.report_text())
        self.assertEqual(d._delegated_merges_cap(), (30, 25))

    def test_an_extension_without_expiry_or_beyond_7_days_is_refused(self):
        for text, why in (
                ('/devloop merge-budget 2 Molte PR.', 'l\'estensione non ha una scadenza'),
                ('/devloop merge-budget 2 domani Molte PR.', 'l\'estensione non ha una scadenza'),
                ('/devloop merge-budget 2 2026-11-21T10:00 Molte PR.',
                 'l\'estensione non ha una scadenza'),
                ('/devloop merge-budget 2 2026-11-28 Molte PR.',
                 'la sua scadenza, 2026-11-29T00:00Z, è più di 7 giorni dopo il comando '
                 '(2026-11-21T10:00Z)'),
                ('/devloop merge-budget 2 2026-11-28T10:01Z Molte PR.', 'più di 7 giorni'),
                ('/devloop merge-budget 2 2026-11-20 Molte PR.',
                 'la sua scadenza, 2026-11-21T00:00Z, è già passata')):
            with self.subTest(text=text):
                d = self.make()
                self.budget(text)
                d.tick()
                (decision,) = self.decisions(REPORT)
                self.assertEqual(decision['outcome'], 'refused')
                self.assertIn(why, self.report_text())
                self.assertIn('/devloop merge-budget <N> <scadenza> <motivo>', self.report_text())
                self.assertEqual(d._merge_budget_extensions(NOW), [])
        d = self.make()
        self.budget('/devloop merge-budget 2 2026-11-28T10:00Z Fino a 7 giorni esatti.')
        d.tick()
        self.assertEqual(self.decisions(REPORT)[-1]['outcome'], 'granted')

    def test_an_extension_recorded_before_counts_only_for_its_day(self):
        # Recorded before #941, with no expiry: only on its UTC day, as when it was granted (the
        # operator's decision on #941), and never again.
        d = self.make()
        self.gh.comment(REPORT, markdown.render_supervision(
            {'command': 'merge-budget', 'by': 'brushtyler', 'comment': 1, 'outcome': 'granted',
             'reason': 'Prima di #941.', 'value': 3, 'day': '2026-11-21', 'cap': 13}, 'testo'))
        self.assertEqual([e['n'] for e in d._merge_budget_extensions(NOW)], [3])
        self.assertEqual(d._delegated_merges_cap(), (13, 10))
        for later in (DAY, 7 * DAY, 8 * DAY, 30 * DAY):
            with self.subTest(later=later):
                self.assertEqual(d._merge_budget_extensions(NOW + later), [])
                self.assertEqual(d._delegated_merges_cap(NOW + later), (10, 10))

    def test_the_supervisor_or_an_app_does_not_raise_it(self):
        d = self.make()
        self.budget('/devloop merge-budget 3 2026-11-22 Le alzo io.', login=SUPERVISOR_LOGIN)
        self.budget('/devloop merge-budget 3 2026-11-22 Anche io.', login='codex-agent[bot]')
        d.tick()
        (decision,) = self.decisions(REPORT)
        self.assertEqual((decision['by'], decision['outcome']), (SUPERVISOR_LOGIN, 'refused'))
        self.assertIn('solo un utente fidato', ' '.join(self.gh.others[REPORT][-1]['body'].split()))
        self.assertTrue(any('ignored `/devloop merge-budget` by codex-agent[bot]' in line
                            for line in self.logs))
        self.assertEqual(d._merge_budget_extensions(NOW), [])

    def test_a_malformed_or_late_extension_is_refused(self):
        for text, at, why in (
                ('/devloop merge-budget 0 2026-11-22 x', None, 'da 1 a 20'),
                ('/devloop merge-budget 21 2026-11-22 x', None, 'da 1 a 20'),
                ('/devloop merge-budget 2', None, 'da 1 a 20'),
                ('/devloop merge-budget 2 2026-11-22', None, 'da 1 a 20, la scadenza e il motivo'),
                ('/devloop merge-budget', None, 'da 1 a 20'),
                ('/devloop merge-budget due 2026-11-22 x', None, 'da 1 a 20'),
                ('/devloop merge-budget 2 2026-11-20T23:30Z ieri', '2026-11-20T23:00:00Z',
                 'è già passata')):
            with self.subTest(text=text):
                d = self.make()
                self.budget(text, at=at)
                d.tick()
                (decision,) = self.decisions(REPORT)
                self.assertEqual(decision['outcome'], 'refused')
                self.assertIn(why, ' '.join(self.gh.others[REPORT][-1]['body'].split()))
                self.assertEqual(d._merge_budget_extensions(NOW), [])

    def test_off_an_extension_is_refused(self):
        d = self.make(OFF)
        self.budget('/devloop merge-budget 2 2026-11-22 x')
        d.tick()
        (decision,) = self.decisions(REPORT)
        self.assertEqual(decision['outcome'], 'refused')
        self.assertIn('la delega del merge è spenta',
                      ' '.join(self.gh.others[REPORT][-1]['body'].split()))


class ReportTests(unittest.TestCase):
    def test_the_summary_lists_the_delegated_merges_and_the_extensions(self):
        from test_devloop_report import CFG as RCFG, DISPATCHER, ReportGH, TRUST
        gh = ReportGH()
        day = '2026-11-21'

        def supervision(number, at, **record):
            gh.add(number, DISPATCHER, markdown.render_supervision(
                dict({'comment': 1}, **record), 'testo'), at)

        supervision(100, f'{day}T09:00:00Z', command='merge', by=SUPERVISOR_LOGIN,
                    outcome='merged', reason=f'{SHA1} Solo la precisazione dell\'ADR.',
                    head=SHA1, daily=1, daily_cap=5, daily_left=4)
        supervision(REPORT, f'{day}T08:00:00Z', command='merge-budget', by='brushtyler',
                    outcome='granted', reason='Molte precisazioni.', value=2, day=day, cap=7)
        supervision(101, f'{day}T10:00:00Z', command='merge', by=SUPERVISOR_LOGIN,
                    outcome='refused', reason=f'{SHA2} altro')
        # #941: an extension with its expiry.
        supervision(REPORT, f'{day}T11:00:00Z', command='merge-budget', by='brushtyler',
                    outcome='granted', reason='Fino a lunedì.', value=3, day=day,
                    since=f'{day}T11:00:00Z', until='2026-11-24T00:00Z', cap=10)
        when = report.parse_day(day)
        s = report.Records(gh, TRUST, when, when, RCFG.agents, 'Italian').summary(when)
        self.assertEqual(s.delegated, [
            ('08:00', REPORT, 'merge-budget', 'brushtyler', 'Molte precisazioni.', 'concessa',
             f'+2 il {day}: tetto 7'),
            ('09:00', 100, 'merge', SUPERVISOR_LOGIN, f'{SHA1} Solo la precisazione dell\'ADR.',
             'mergiata', 'giorno: 1 di 5'),
            ('10:00', 101, 'merge', SUPERVISOR_LOGIN, f'{SHA2} altro', 'rifiutato', '—'),
            ('11:00', REPORT, 'merge-budget', 'brushtyler', 'Fino a lunedì.', 'concessa',
             '+3 al giorno fino a 2026-11-24T00:00Z: tetto 10')])
        self.assertEqual(s.grants, [])
        text = report.render_text(s)
        self.assertIn('### Merge delegati al supervisore', text)
        self.assertIn('| 09:00 | #100 | `merge` | `agy-agent[bot]` | '
                      f'{SHA1} Solo la precisazione dell\'ADR. | mergiata | giorno: 1 di 5 |', text)
        self.assertIn(f'| 08:00 | #{REPORT} | `merge-budget` | `brushtyler` | Molte precisazioni. '
                      f'| concessa | +2 il {day}: tetto 7 |', text)


class UnitTests(unittest.TestCase):
    def test_the_arguments(self):
        self.assertEqual(supervision.merge_arguments(f'{SHA1} motivo\naltro'),
                         (SHA1, 'motivo\naltro'))
        for text in (SHA1, f'{SHA1[:39]} x', f'{SHA1.upper()} x', '', f'x {SHA1}'):
            with self.subTest(text=text):
                self.assertIsNone(supervision.merge_arguments(text))
        day = datetime(2026, 11, 23, tzinfo=timezone.utc).timestamp()
        self.assertEqual(supervision.merge_budget_arguments('3 2026-11-22 perché\nsì'),
                         (3, day, 'perché\nsì'))
        self.assertEqual(supervision.merge_budget_arguments('3 2026-11-22T18:30Z perché'),
                         (3, day - 5.5 * 3600, 'perché'))
        # Without an expiry: the reason is all the rest, and the command is refused for it.
        self.assertEqual(supervision.merge_budget_arguments('3 perché no'), (3, None, 'perché no'))
        for text in ('0 2026-11-22 x', '21 2026-11-22 x', '3', '3 2026-11-22', '² x', '-1 x',
                     'tre x', '9' * 50 + ' x'):
            with self.subTest(text=text):
                self.assertIsNone(supervision.merge_budget_arguments(text))

    def test_the_expiry_of_a_raise(self):
        until = supervision.until_epoch
        end = datetime(2026, 12, 13, tzinfo=timezone.utc).timestamp()
        self.assertEqual(until('2026-12-12'), end)
        self.assertEqual(until(datetime(2026, 12, 12).date()), end)
        self.assertEqual(until('2026-12-12T18:00Z'), end - 6 * 3600)
        self.assertEqual(until('2026-12-12T18:00:30Z'), end - 6 * 3600 + 30)
        self.assertEqual(until(datetime(2026, 12, 12, 18, tzinfo=timezone.utc)), end - 6 * 3600)
        for value in ('2026-12-12T18:00', '2026-02-30', 'domani', datetime(2026, 12, 12, 18), 5,
                      None, '2026-12-12T18:00+01:00'):
            with self.subTest(value=value):
                self.assertIsNone(until(value))
        self.assertEqual(supervision.until_text(end), '2026-12-13T00:00Z')

    def test_the_rule_of_the_caps_in_the_configuration(self):
        # #941, ADR 0013, point 1: lowered with no expiry; raised only with an expiry at most 7
        # days ahead and up to 3 times the default; at the expiry the default again.
        now = NOW
        in_3_days = datetime(2026, 11, 24, 10, 0, tzinfo=timezone.utc)
        raised = parse_delegations({'max_merges_per_day': 30,
                                    'max_merges_per_day_until': in_3_days}, now=now)
        self.assertEqual((raised.max_merges_per_day, raised.max_merges_per_day_until),
                         (30, in_3_days.timestamp()))
        self.assertEqual(raised.merges_cap(now), 30)
        self.assertEqual(raised.raises(now),
                         {'max_merges_per_day': (30, 10, in_3_days.timestamp())})
        self.assertEqual(raised.merges_cap(in_3_days.timestamp() - 1), 30)
        self.assertEqual(raised.merges_cap(in_3_days.timestamp()), 10)
        self.assertEqual(raised.raises(in_3_days.timestamp()), {})
        self.assertEqual(parse_delegations({'max_merges_per_day': 12,
                                            'max_merges_per_day_until': '2026-11-28T10:00Z'},
                                           now=now).merges_cap(now), 12)
        # An expiry already past loads, and the cap is the default.
        past = parse_delegations({'max_merges_per_day': 20,
                                  'max_merges_per_day_until': '2026-11-20'}, now=now)
        self.assertEqual(past.merges_cap(now), 10)
        self.assertEqual(parse_delegations({'max_merges_per_day': 3}, now=now).merges_cap(now), 3)
        for table, why in (
                ({'max_merges_per_day': 11},
                 'delegations.max_merges_per_day: 11 is above the default of the code (10) and '
                 'has no expiry: the configuration may lower the cap of the code (10) and only '
                 'the operator raises it, in the local overlay, up to 30 (3 times the default) '
                 'with delegations.max_merges_per_day_until at most 7 days ahead'),
                ({'max_merges_per_day': 31, 'max_merges_per_day_until': in_3_days},
                 'delegations.max_merges_per_day: 31 is above 3 times the default of the code '
                 '(30)'),
                ({'max_merges_per_day': 20, 'max_merges_per_day_until': '2026-11-28T10:01Z'},
                 'delegations.max_merges_per_day: its expiry, 2026-11-28T10:01Z, is more than 7 '
                 'days ahead'),
                ({'max_merges_per_day': 20, 'max_merges_per_day_until': 'domani'},
                 'delegations.max_merges_per_day_until: expected a day YYYY-MM-DD or an instant'),
                ({'max_merges_per_day': 20,
                  'max_merges_per_day_until': datetime(2026, 11, 22, 10, 0)},
                 'delegations.max_merges_per_day_until: expected a day'),
                ({'max_merges_per_day': 8, 'max_merges_per_day_until': in_3_days},
                 'only a raise has an expiry'),
                ({'max_merges_per_day_until': in_3_days}, 'only a raise has an expiry'),
                ({'max_merges_per_day': -1}, 'expected a whole number from 0'),
                ({'max_merges_per_day': True}, 'expected a whole number from 0')):
            with self.subTest(table=table):
                with self.assertRaises(ConfigError) as caught:
                    parse_delegations(table, now=now)
                self.assertIn(why, str(caught.exception))

    def test_only_the_overlay_raises_a_cap(self):
        until = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=2)
        data = devloop_project.data()
        overlay = tomllib.loads('[delegations]\nmax_merges_per_day = 20\n'
                                f'max_merges_per_day_until = {until.isoformat()}\n')
        cfg = config.parse_config(config.compose(data, None, overlay))
        self.assertEqual(cfg.delegations.max_merges_per_day_until, until.timestamp())
        self.assertEqual(cfg.delegations.merges_cap(until.timestamp() - 1), 20)
        self.assertEqual(cfg.delegations.merges_cap(until.timestamp()), 10)
        installation = config.apply_overlay(data, overlay)
        with self.assertRaisesRegex(ConfigError, 'config: delegations.max_merges_per_day_until: '
                                    'only the operator raises a cap, in the local overlay'):
            config.compose(installation, None, None)
        with self.assertRaisesRegex(ConfigError, 'project file'):
            config.compose(data, overlay, None)

    def test_the_trust_rule_by_path(self):
        self.assertEqual(supervision.TRUST_RULE_PATHS, (
            'AGENTS.md', 'CLAUDE.md', 'devloop/prompts/review.md', 'devloop/prompts/advisory.md',
            'devloop/prompts/preflight.md', 'devloop/policy.py', 'devloop/supervision.py',
            'devloop/context.py', 'ops/host/devloop/project.toml'))
        # The file that holds the list is in it.
        self.assertTrue(supervision.__file__.endswith('/devloop/supervision.py'))
        self.assertIn('devloop/supervision.py', supervision.TRUST_RULE_PATHS)
        paths = ['x.py', 'docs/adr/a.md', 'AGENTS.md', 'devloop/config.py', 'docs/x/y.md',
                 'devloop/supervision.py', 'devloop/policy.py']
        # #944, ADR 0013, point 1b: the delegations and devloop/supervision.py never; the rest
        # of the trust rule, with the overlay's additions, only for a faithful PR.
        self.assertEqual(supervision.delegation_paths(paths),
                         ['devloop/config.py', 'devloop/supervision.py'])
        self.assertEqual(supervision.trust_rule_paths(paths, ('docs/x/',)),
                         ['AGENTS.md', 'devloop/policy.py', 'docs/x/y.md'])
        self.assertEqual(supervision.FAITHFUL_OPINION, 'ok')
        self.assertTrue(set(supervision.TRUST_POLICY_PROMPTS) <= set(supervision.TRUST_RULE_PATHS))
        self.assertEqual(supervision.adr_paths(['docs/adr/a.md', 'docs/adrx.md']),
                         ['docs/adr/a.md'])

    def test_the_trust_policy_section(self):
        section = supervision.trust_policy_section
        self.assertEqual(section(PROMPT), '## Trust policy\n\nLa regola.\n\n')
        self.assertEqual(section(OUTSIDE), section(PROMPT))
        self.assertNotEqual(section(INSIDE), section(PROMPT))
        self.assertEqual(section('## Trust policy\nfino in fondo\n'),
                         '## Trust policy\nfino in fondo\n')
        self.assertIsNone(section('# Prompt\n### Trust policy\n'))
        self.assertIsNone(section(None))
        # The section of the real prompts is found.
        from devloop.context import PROMPT_DIR
        root = PROMPT_DIR.parents[1]
        for path in supervision.TRUST_POLICY_PROMPTS:
            text = root.joinpath(path).read_text(encoding='utf-8')
            self.assertIn('trust', section(text).lower(), path)

    def test_the_links_of_an_adr_block(self):
        repo = 'o/r'
        self.assertEqual(supervision.comment_links(
            'vedi https://github.com/o/r/issues/12#issuecomment-34 e '
            'https://github.com/o/r/pull/5#issuecomment-6 e https://github.com/x/r/issues/1'
            '#issuecomment-2', repo), [(12, 34), (5, 6)])
        problems, blocks = supervision.adr_problems([
            adr_entry('docs/adr/a.md', 'https://github.com/o/r/issues/1#issuecomment-2\n'),
            adr_entry('docs/adr/b.md', 'nessun link\n')], repo)
        self.assertEqual(blocks, [('docs/adr/a.md', [(1, 2)])])
        self.assertEqual(len(problems), 1)
        self.assertIn('`docs/adr/b.md`', problems[0])

    def test_the_configuration_may_only_lower_the_cap_and_lengthen_the_rule(self):
        self.assertEqual(parse_delegations({'merge': True, 'max_merges_per_day': 2}),
                         DelegationPolicy(merge=True, max_merges_per_day=2))
        self.assertEqual(parse_delegations({'merge_trust_paths': ['docs/devloop/']})
                         .merge_trust_paths, ('docs/devloop/',))
        for table in ({'max_merges_per_day': 11}, {'merge': 'yes'},
                      {'merge_trust_paths': 'docs/'}, {'merge_trust_paths': ['']}):
            with self.subTest(table=table), self.assertRaises(ConfigError):
                parse_delegations(table)
        data = devloop_project.data()
        on = config.apply_overlay(data, {'delegations': {'merge': True},
                                         'review_policy': {'advisory_reviewer': 'claude'}})
        self.assertTrue(config.parse_config(on).delegations.merge)
        with self.assertRaisesRegex(ConfigError, 'advisory_reviewer'):
            config.parse_config(config.apply_overlay(data, {'delegations': {'merge': True}}))
        self.assertIn('delegations', config.LIVE_KEYS)

    def test_a_delegated_merge_record_is_valid(self):
        body = markdown.render_supervision({'command': 'merge', 'by': 'x', 'reason': 'r',
                                            'outcome': 'merged', 'head': SHA1}, 't')
        self.assertEqual(markdown.read_marker(body, 'supervision')['outcome'], 'merged')


class DiffBlocksTests(unittest.TestCase):
    """``Workspace.diff_blocks`` on a real repository: the runs of added lines under a prefix,
    and every other change of a file flagged."""

    git, commit = BasePathsTests.git, BasePathsTests.commit

    def test_the_blocks_of_added_lines_and_the_other_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            self.git('init', '-q', '-b', 'main', str(repo), cwd=tmp)
            base = self.commit(repo, 'root', write=[
                ('docs/adr/a.md', 'uno\ndue\ntre\n'), ('docs/adr/b.md', 'b1\nb2\n'),
                ('docs/adr/c.md', 'c\n'), ('docs/adr/e.bin', 'x'), ('x.py', 'x\n')])
            self.git('checkout', '-q', '-b', 'pr', cwd=repo)
            (repo / 'docs/adr/e.bin').write_bytes(b'\x00\x01\x02')
            (repo / 'docs/adr/link.md').symlink_to('a.md')
            head = self.commit(repo, 'pr', write=[
                ('docs/adr/a.md', 'uno\nprima aggiunta\nseconda\ndue\ntre\nin fondo\n'),
                ('docs/adr/b.md', 'b1\ncambiata\n'), ('docs/adr/d.md', 'nuovo\n'),
                ('x.py', 'y\n')], remove=['docs/adr/c.md'])
            ws = Workspace(repo, '.state', 'main')
            found = {e['path']: e for e in ws.diff_blocks(base, head, 'docs/adr/')}
        self.assertEqual(sorted(found), ['docs/adr/a.md', 'docs/adr/b.md', 'docs/adr/c.md',
                                         'docs/adr/d.md', 'docs/adr/e.bin', 'docs/adr/link.md'])
        self.assertTrue(found['docs/adr/link.md']['other'])  # a symlink is no plain text
        self.assertEqual(found['docs/adr/a.md'],
                         {'path': 'docs/adr/a.md', 'blocks': ['prima aggiunta\nseconda\n',
                                                              'in fondo\n'],
                          'removed': False, 'binary': False, 'other': False, 'added': False})
        self.assertEqual(found['docs/adr/d.md']['blocks'], ['nuovo\n'])
        self.assertTrue(found['docs/adr/d.md']['added'])  # a new file (#886)
        self.assertFalse(found['docs/adr/b.md']['added'])
        self.assertFalse(found['docs/adr/d.md']['removed'])
        self.assertTrue(found['docs/adr/b.md']['removed'])
        self.assertTrue(found['docs/adr/c.md']['removed'])
        self.assertTrue(found['docs/adr/e.bin']['binary'])
        problems, blocks = supervision.adr_problems(list(found.values()), 'o/r')
        # The two blocks of a.md and the one of d.md have no link; b, c, e and the link are no
        # added lines of plain text.
        self.assertEqual(len(problems), 7)
        self.assertEqual(blocks, [])

    def test_the_texts_of_a_path_at_the_merge_base_and_at_the_head(self):
        # #944: read from the merge base, so that a change of the base after the fork is not
        # taken for one of the PR.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            self.git('init', '-q', '-b', 'main', str(repo), cwd=tmp)
            self.commit(repo, 'root', write=[('p.md', 'uno\n'), ('gone.md', 'g\n')])
            self.git('checkout', '-q', '-b', 'pr', cwd=repo)
            head = self.commit(repo, 'pr', write=[('p.md', 'due\n'), ('new.md', 'n\n')],
                               remove=['gone.md'])
            self.git('checkout', '-q', 'main', cwd=repo)
            base = self.commit(repo, 'main moves', write=[('p.md', 'tre\n')])
            ws = Workspace(repo, '.state', 'main')
            self.assertEqual(ws.diff_texts(base, head, 'p.md'), ('uno\n', 'due\n'))
            self.assertEqual(ws.diff_texts(base, head, 'gone.md'), ('g\n', None))
            self.assertEqual(ws.diff_texts(base, head, 'new.md'), (None, 'n\n'))


class DocsTests(unittest.TestCase):
    def test_the_delegation_is_documented(self):
        from devloop.context import PROMPT_DIR
        root = PROMPT_DIR.parents[1]

        def text(*parts):
            return ' '.join(root.joinpath(*parts).read_text(encoding='utf-8').split())
        guide = text('docs', 'devloop', 'guide.md')
        self.assertIn('#### Delegated merge', guide)
        self.assertIn('**off by default**: `[delegations] merge = false`', guide)
        self.assertIn('/devloop merge <sha> <reason>', guide)
        self.assertIn('/devloop merge-budget <N> <until> <reason>', guide)
        reference = text('docs', 'devloop', 'reference.md')
        # #941: the rule of the caps.
        self.assertIn('`max_merges_per_day_until`', reference)
        self.assertIn('at most 7 days', guide)
        self.assertIn('3 times the default', guide)
        self.assertIn('`max_merges_per_day`', reference)
        self.assertIn('`merge_trust_paths`', reference)
        # #886: a new ADR stays the operator's.
        self.assertIn('the diff creates no file under `docs/adr/` (#886)', guide)
        self.assertIn('A PR that creates a file under `docs/adr/`, a new ADR, is never a '
                      'delegated merge', reference)
        adr = text('docs', 'adr', '0005-deleghe-e-ruoli-degli-agent.md')
        self.assertIn('issuecomment-7054515134', adr)
        self.assertIn('issuecomment-7035777312', adr)
        self.assertIn('merge delegato', adr)
        toml = (root / 'devloop' / 'config.toml').read_text(encoding='utf-8')
        self.assertIn('merge = false\n', toml)

    def test_the_advisory_review_says_what_it_decides(self):
        # Its opinion admits or refuses a delegated merge: neither the docs, nor the prompt of
        # the agent, nor the texts devloop publishes say any more that it decides nothing.
        from devloop.context import PROMPT_DIR
        from devloop.dispatch_advisory import render_advisory_review, render_advisory_summary
        root = PROMPT_DIR.parents[1]
        guide = ' '.join((root / 'docs' / 'devloop' / 'guide.md').read_text(
            encoding='utf-8').split())
        self.assertNotIn('never to decide', guide)
        self.assertIn('a `/devloop merge` of the supervisor on a head is refused unless the '
                      'advisory review of that head has the opinion `ok` or `dubbi`', guide)
        prompt = ' '.join((PROMPT_DIR / 'advisory.md').read_text(encoding='utf-8').split())
        self.assertNotIn('never reads it to decide', prompt)
        self.assertIn('`[delegations] merge`', prompt)
        advisory = {'summary': 's', 'residual_risks': [], 'operator_checks': [],
                    'overlooked': [], 'unfounded': [], 'opinion': 'contrario',
                    'opinion_reason': ''}
        record = advisory_record(SHA1, 'claude', 'contrario')
        # In the project's language (#632): Italian, and English by default.
        for language, says in (
                ('Italian', ('Il parere conta solo per il merge delegato al supervisore',
                             'con `contrario`, o senza review consultiva, devloop rifiuta il '
                             '`/devloop merge` di questo head')),
                (None, ('The opinion counts only for the merge delegated to the supervisor',
                        'with `contrario`, or without an advisory review, devloop refuses the '
                        '`/devloop merge` of this head'))):
            extra = {'language': language} if language else {}
            summary = ' '.join(render_advisory_summary(record, **extra).split())
            review = ' '.join(render_advisory_review(advisory, 'claude', SHA1, 'h',
                                                     **extra)['body'].split())
            for text in (summary, review):
                self.assertNotIn('non la legge per decidere', text)
                for phrase in says:
                    self.assertIn(phrase, text)


if __name__ == '__main__':
    unittest.main()
