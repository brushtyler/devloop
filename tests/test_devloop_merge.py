"""devloop: merge modes off, strict and auto, with hold and release by the supervisor (#172)."""

import dataclasses
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as devloop_main
from devloop import apps, config, markdown, review, token
from devloop.config import MergePolicy
from devloop.dispatch_supervision import HOLD_MERGE_COMMAND, merge_command
from devloop.dispatcher import Dispatcher, ensure_labels
from devloop.github import GitHub
from devloop.planning import MERGE_ONLY, Action, Snapshot, plan
from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from helpers.github_graphql import graphql_out, query_of
from test_devloop import (CFG, IMPL_NAME, REV, REV_NAME, SHA1, SHA2, FakeRunner, FakeWS,
                          SnapshotGH, finding, fixed, norm, pr, raw_review, receipt)
from test_devloop_zero import GRANT, SUCCESS, ZCFG, ZERO_LABELS, changes

DATA = devloop_project.data()
READY = 'agent:ready-to-merge'
HOLD = 'agent:merge-hold'
SUPERVISOR = 'agy'  # neither the implementer nor the level-1 reviewer of the tests
SUPERVISOR_LOGIN = 'agy-agent[bot]'
STRICT = dataclasses.replace(CFG, merge=MergePolicy(mode='strict'))
AUTO = dataclasses.replace(CFG, merge=MergePolicy(mode='auto'), supervisor=SUPERVISOR)
MERGE = Action('merge', 100, 'merge mode strict')
# The merge of PR 100 at SHA1 with REST (#1159), as `gh pr merge --merge --match-head-commit`
# merged it: only `gh api` prints the headers of the answer.
MERGE_ARGV = ['gh', 'api', '-X', 'PUT', 'repos/o/r/pulls/100/merge', '-f', 'merge_method=merge',
              '-f', f'sha={SHA1}']


def header(name=IMPL_NAME):
    """The attribution header the supervisor writes above its commands (AGENTS.md)."""
    return markdown.header(name, '9.9', 'm', 'high')


class MergeGH(SnapshotGH):
    """A ready PR #100 at SHA1, approved by the level-1 reviewer, as GitHub shows it: comments
    in the order they were written (devloop's own with the ambient login), the PR's merge state
    and a simulated ``gh pr merge``."""

    def __init__(self):
        approval = markdown.render_review(norm(raw_review()), header(REV_NAME))
        super().__init__([])
        self.thread = []
        self.say('brushtyler', approval)
        self.labels[100] = {READY}
        self.mergeable, self.status, self.state = 'MERGEABLE', 'CLEAN', 'OPEN'
        self.merged = []

    def say(self, login, body):
        """A comment with an id larger than every earlier one, as GitHub assigns them."""
        number = max((c['id'] for c in self.thread), default=1000) + 1
        self.thread.append({'id': number, 'author': {'login': login}, 'body': body})
        return number

    def comment(self, number, body):
        super().comment(number, body)
        self.say('brushtyler', body)

    def pr_comments(self, number):
        return [dict(c) for c in self.thread]

    def edit_comment(self, comment_id, body):
        """Edit the comment in the thread and among those devloop published (#338)."""
        super().edit_comment(comment_id, body)
        for c in self.thread:
            if c['id'] == comment_id:
                self.comments = [(n, body if b == c['body'] else b) for n, b in self.comments]
                c['body'] = body

    def open_prs(self):
        return [dict(raw, headRefOid=self.head, mergeable=self.mergeable,
                     mergeStateStatus=self.status) for raw in super().open_prs()]

    def pr_state(self, number):
        return {'state': self.state, 'headRefOid': self.head, 'mergeable': self.mergeable,
                'mergeStateStatus': self.status,
                'labels': [{'name': n} for n in sorted(self.labels.get(number, ()))]}

    def merge_pr(self, number, head):
        self.merged.append((number, head))
        self.state = 'MERGED'


class Identities:
    """Only the supervisor has an app: every other actor uses the ambient (trusted) login."""

    def __init__(self, gh):
        self.gh = gh

    def login(self, actor):
        return SUPERVISOR_LOGIN if actor == SUPERVISOR else None

    def agent_logins(self):
        return {SUPERVISOR_LOGIN}

    def github(self, actor, permissions=None):
        return self.gh

    def git_auth(self, actor, permissions):
        return None  # the pushes of a fix, with the ambient login


WORKFLOWS = {'.github/workflows/test.yml': 'on: [push, pull_request]\n'}


def records(gh, kind):
    return [r for r in (markdown.read_marker(b, kind) for _, b in gh.comments) if r]


class Case(unittest.TestCase):
    def make(self, cfg=STRICT, gh=None, ws=None):
        self.gh, self.ws, self.logs = gh or MergeGH(), ws or FakeWS(), []
        return Dispatcher(cfg, self.gh, self.ws, FakeRunner(), log=self.logs.append,
                          identities=Identities(self.gh))

    def assert_not_merged(self):
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(records(self.gh, 'merged'), [])


class MergeConfigTests(unittest.TestCase):
    def parse(self, merge=None, supervisor=None):
        data = dict(DATA)
        if merge is not None:
            data['merge'] = merge
        if supervisor is not None:
            data['roles'] = dict(DATA['roles'], supervisor=supervisor)
        return config.parse_config(data)

    def test_the_distributed_config_is_off(self):
        cfg = devloop_project.load()
        self.assertEqual(cfg.merge, MergePolicy(mode='off'))
        self.assertFalse(cfg.merge.enabled())
        self.assertEqual(cfg.merge.operator_only_paths,
                         ('docs/adr/', 'AGENTS.md', 'CLAUDE.md', 'GEMINI.md', 'AGENTS.override.md'))
        self.assertEqual(cfg.supervisor, '')
        self.assertEqual(DATA['merge']['mode'], 'off')
        # Without a [merge] table, too.
        data = {k: v for k, v in DATA.items() if k != 'merge'}
        self.assertEqual(config.parse_config(data).merge, MergePolicy())

    def test_auto_needs_a_supervisor(self):
        for merge in ({'mode': 'auto'}, {'mode': 'strict', 'levels': {'1': 'auto'}}):
            with self.subTest(merge=merge):
                with self.assertRaisesRegex(config.ConfigError, 'supervisor'):
                    self.parse(merge)
        cfg = self.parse({'mode': 'auto', 'levels': {'2': 'off'}}, supervisor='claude')
        self.assertEqual((cfg.merge.mode, cfg.merge.levels, cfg.supervisor),
                         ('auto', ((2, 'off'),), 'claude'))

    def test_supervisor_escalations(self):
        # #917: off by default, true or false only, and with a supervisor.
        self.assertFalse(self.parse().merge.supervisor_escalations)
        for mode in ('off', 'strict', 'auto'):
            with self.subTest(mode=mode):
                cfg = self.parse({'mode': mode, 'supervisor_escalations': True},
                                 supervisor='claude')
                self.assertEqual((cfg.merge.mode, cfg.merge.supervisor_escalations),
                                 (mode, True))
                self.assertTrue(cfg.merge.supervised())
                self.assertEqual(cfg.merge.enabled(), mode != 'off')
        self.assertFalse(self.parse({'mode': 'strict', 'supervisor_escalations': False},
                                    supervisor='claude').merge.supervised())
        with self.assertRaisesRegex(config.ConfigError, 'supervisor_escalations: needs '
                                                        'roles.supervisor'):
            self.parse({'supervisor_escalations': True})
        with self.assertRaisesRegex(config.ConfigError, 'expected true or false'):
            self.parse({'supervisor_escalations': 'yes'}, supervisor='claude')

    def test_supervisor_escalations_from_the_overlay(self):
        # #917: the overlay sets the key, the way the reference documents it; the project file
        # does not.
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / 'config.local.toml'
            for mode in ('off', 'strict'):
                with self.subTest(mode=mode):
                    local.write_text(f'[roles]\nsupervisor = "claude"\n\n[merge]\nmode = "{mode}"\n'
                                     'supervisor_escalations = true\n', encoding='utf-8')
                    cfg = devloop_project.load(local)
                    self.assertEqual((cfg.merge.mode, cfg.merge.supervisor_escalations),
                                     (mode, True))
            project = Path(tmp) / 'project.toml'
            project.write_text('[merge]\nsupervisor_escalations = true\n', encoding='utf-8')
            with self.assertRaisesRegex(config.ConfigError, 'merge.supervisor_escalations'):
                config.load_config(None, None, project)

    def test_invalid_merge_tables_stop_devloop(self):
        for merge, supervisor in (({'mode': 'yes'}, None), ({'mode': 'auto'}, 'nobody'),
                                  ({'levels': {'3': 'off'}}, None),
                                  ({'levels': {'x': 'off'}}, None),
                                  ({'levels': {'1': 'maybe'}}, None), ({'levels': 'off'}, None),
                                  ({'operator_only_paths': '/'}, None),
                                  ({'operator_only_paths': ['../x']}, None),
                                  ({'operator_only_paths': ['docs/*']}, None),
                                  ({'method': 'squash'}, None), ('off', None)):
            with self.subTest(merge=merge, supervisor=supervisor):
                with self.assertRaises(config.ConfigError):
                    self.parse(merge, supervisor)

    def test_level_overrides_take_the_most_restrictive_mode(self):
        auto = MergePolicy(mode='auto', levels=((2, 'off'), (0, 'strict')))
        self.assertEqual([auto.mode_for(level, ['x.py']) for level in (0, 1, 2)],
                         ['strict', 'auto', 'off'])
        # An override never makes a mode less restrictive.
        strict = MergePolicy(mode='strict', levels=((1, 'auto'),))
        self.assertEqual(strict.mode_for(1, ['x.py']), 'strict')
        self.assertEqual(MergePolicy(mode='off', levels=((1, 'auto'),)).mode_for(1, []), 'off')

    def test_operator_only_paths_turn_the_merge_off(self):
        auto = MergePolicy(mode='auto')
        for path in ('docs/adr/0002-ruoli.md', 'AGENTS.md', 'CLAUDE.md', 'docs/adr'):
            with self.subTest(path=path):
                self.assertEqual(auto.mode_for(1, ['x.py', path]), 'off')
        for path in ('docs/adrx.md', 'docs/AGENTS.md.bak', 'tests/AGENTS.md.txt'):
            with self.subTest(path=path):
                self.assertEqual(auto.mode_for(1, [path]), 'auto')
        custom = MergePolicy(mode='strict', operator_only_paths=('ssdlc_locks.py',))
        self.assertEqual(custom.mode_for(1, ['ssdlc_locks.py']), 'off')
        self.assertEqual(custom.mode_for(1, ['docs/adr/0002-ruoli.md']), 'strict')
        # The instruction files and the configuration of the agent CLIs stay the operator's
        # whatever the list says, an explicit one too (advisory GHSA-3xpr-v9h8-27jh).
        for path in ('AGENTS.md', 'CLAUDE.md', 'GEMINI.md', 'AGENTS.override.md',
                     '.agents/mcp_config.json', '.claude/settings.json', '.mcp.json', '.codex',
                     '_agent/x', 'CLAUDE.local.md'):
            with self.subTest(path=path):
                self.assertEqual(custom.mode_for(1, [path]), 'off')
                self.assertEqual(MergePolicy(mode='auto', operator_only_paths=()).mode_for(
                    1, ['x.py', path]), 'off')
        for path in ('.mcp.json.example', 'docs/.agents/x', 'src/CLAUDE.md.orig'):
            with self.subTest(path=path):
                self.assertEqual(custom.mode_for(1, [path]), 'strict')

    def test_instruction_files_are_the_operators_at_any_depth(self):
        # #759: as level 0 excludes them, at any depth and whatever the case of the name, an
        # explicit list too.
        policies = (MergePolicy(mode='auto'), MergePolicy(mode='auto', operator_only_paths=()),
                    MergePolicy(mode='auto', operator_only_paths=('ssdlc_locks.py',)))
        for policy in policies:
            for path in ('frontend/AGENTS.md', 'docs/CLAUDE.md', 'a/b/GEMINI.md',
                         'pkg/AGENTS.override.md', 'frontend/agents.md', 'docs/Claude.MD',
                         '/frontend/AGENTS.md/'):
                with self.subTest(policy=policy, path=path):
                    self.assertTrue(policy.operator_only(path))
                    self.assertEqual(policy.mode_for(1, ['x.py', path]), 'off')
            for path in ('frontend/AGENTS.md.bak', 'docs/MY_CLAUDE.md', 'docs/AGENTS.md/x.py'):
                with self.subTest(policy=policy, path=path):
                    self.assertFalse(policy.operator_only(path))

    def test_setup_creates_the_hold_label(self):
        created = []
        ensure_labels(SimpleNamespace(ensure_label=lambda name, *style: created.append(name),
                                      repo_labels=lambda: []),
                      CFG.labels, CFG.review_policy)
        self.assertIn(HOLD, created)
        self.assertIn(HOLD, CFG.labels.all())


class AdapterTests(unittest.TestCase):
    def test_merge_and_state_read_through_simulated_gh(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append((argv, kw))
            out = (graphql_out(argv, view={'state': 'OPEN', 'labels': [{'name': HOLD}]})
                   if argv[1:3] == ['api', 'graphql'] else '{}')
            return SimpleNamespace(returncode=0, stdout=out, stderr='')

        gh = GitHub('o/r', run=fake_run)
        gh.merge_pr(100, SHA1)
        self.assertEqual(calls[0][0], MERGE_ARGV)
        # No token: the merge runs with the local gh login, and the branch is kept.
        self.assertNotIn('env', calls[0][1])
        self.assertEqual(gh.pr_state(100), {'state': 'OPEN', 'labels': [{'name': HOLD}]})
        argv = calls[1][0]
        self.assertEqual(argv[1:3], ['api', 'graphql'])
        self.assertIn('number=100', argv)
        self.assertIn('pullRequest(number:$number){state headRefOid mergeable mergeStateStatus '
                      'labels(first:100){nodes{id name description color}} mergeCommit{oid}}',
                      query_of(argv))
        self.assertIn('Accept: application/vnd.github.merge-info-preview+json', argv)

    def test_commands(self):
        self.assertEqual(merge_command('/devloop hold aspetto la #182'), ('hold', 'aspetto la #182'))
        self.assertEqual(merge_command(header() + '\n/devloop hold motivo\naltro'),
                         ('hold', 'motivo'))
        self.assertEqual(merge_command('/devloop release'), ('release', ''))
        self.assertEqual(merge_command('/devloop hold'), ('hold', None))
        for body in ('/devloop holder x', 'nota\n/devloop hold x', '/devloop rereview', '', None):
            with self.subTest(body=body):
                self.assertIsNone(merge_command(body))


class OffTests(Case):
    def test_off_never_merges(self):
        d = self.make(CFG)
        snap = d.snapshot()
        self.assertIsNone(snap.prs[0].merge_mode)
        # The merge is the operator's (#248): the dispatcher says so, once per head.
        operator_merge = Action('operator_merge', 100, 'merge mode off')
        self.assertEqual(plan(snap, CFG), [operator_merge])
        self.assertEqual(d.tick(), [operator_merge])
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(self.gh.labels[100], {READY, 'agent:needs-operator'})
        (notice,) = records(self.gh, 'notice')
        self.assertEqual(notice, {'event': 'operator_merge', 'head': SHA1, 'labeled': 0,
                                  'promotion': 0})
        self.assertIn('`[merge] mode = "off"`', self.gh.comments[-1][1])
        self.assertEqual(d.tick(), [])
        self.assertEqual(len(self.gh.comments), 1)

    def test_commands_are_ignored_and_logged_outside_auto(self):
        for cfg in (CFG, STRICT):
            with self.subTest(mode=cfg.merge.mode):
                d = self.make(cfg)
                self.gh.say('brushtyler', '/devloop hold aspetto')
                actions = d.tick()
                self.assertNotIn(HOLD, self.gh.labels[100])
                self.assertEqual(records(self.gh, 'hold'), [])
                self.assertTrue(any('ignored `/devloop hold`' in line and 'not "auto"' in line
                                    for line in self.logs))
                self.assertEqual([a.kind for a in actions],
                                 ['operator_merge'] if cfg is CFG else ['merge'])

    def test_supervisor_escalations_leave_the_merges_where_the_mode_puts_them(self):
        # #917: the key sends the non-critical escalations to the supervisor, never a merge:
        # in "off" every merge stays the operator's, in "strict" the merges are strict's, and
        # the supervisor's hold and release are ignored as without the key.
        for mode, kind in (('off', 'operator_merge'), ('strict', 'merge')):
            cfg = dataclasses.replace(
                CFG, merge=MergePolicy(mode=mode, supervisor_escalations=True),
                supervisor=SUPERVISOR)
            with self.subTest(mode=mode):
                d = self.make(cfg)
                self.gh.say(SUPERVISOR_LOGIN, header() + '\n/devloop hold aspetto')
                self.gh.say(SUPERVISOR_LOGIN, header() + '\n/devloop release')
                actions = d.tick()
                self.assertEqual([a.kind for a in actions], [kind])
                self.assertNotIn(HOLD, self.gh.labels[100])
                self.assertEqual(records(self.gh, 'hold'), [])
                for event in ('hold', 'release'):
                    self.assertTrue(any(f'ignored `/devloop {event}` by {SUPERVISOR_LOGIN}' in line
                                        and 'not "auto"' in line for line in self.logs))
                if mode == 'off':
                    self.assertEqual(self.gh.merged, [])
                    self.assertEqual(self.gh.labels[100], {READY, 'agent:needs-operator'})
                else:
                    self.assertEqual(self.gh.merged, [(100, SHA1)])


class StrictTests(Case):
    def test_strict_merges_a_ready_pr_and_records_it(self):
        d = self.make()
        self.assertEqual(d.tick(), [MERGE])
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        (record,) = records(self.gh, 'merged')
        self.assertEqual(record, {'head': SHA1, 'level': 1, 'mode': 'strict',
                                  'receipt': receipt()})
        body = self.gh.comments[-1][1]
        self.assertTrue(body.startswith('> [!NOTE]\n> **Bot:** devloop dispatcher'))
        self.assertIn('`--match-head-commit`', body)

    def test_the_merge_uses_its_own_client(self):
        merger = SimpleNamespace(merged=[])
        merger.merge_pr = lambda number, head: merger.merged.append((number, head))
        gh, ws = MergeGH(), FakeWS()
        d = Dispatcher(STRICT, gh, ws, FakeRunner(), log=lambda m: None,
                       identities=Identities(gh), merger=merger)
        d.tick()
        self.assertEqual((merger.merged, gh.merged), ([(100, SHA1)], []))

    def test_a_merge_takes_a_slot(self):
        def ready_pr(number):
            p = pr(number=number, issue=number, labels=[READY], reviews=[norm(raw_review())])
            p.mergeable, p.merge_status, p.merge_mode = 'MERGEABLE', 'CLEAN', 'strict'
            return p
        snap = Snapshot([ready_pr(100), ready_pr(101)], [], [])
        self.assertEqual([a.kind for a in plan(snap, STRICT)], ['merge', 'merge'])
        one = dataclasses.replace(STRICT, max_actions_per_tick=1)
        self.assertEqual([(a.kind, a.number) for a in plan(snap, one)], [('merge', 100)])

    def test_a_level_override_or_an_operator_only_path_leaves_the_merge_to_a_person(self):
        overridden = dataclasses.replace(
            STRICT, merge=MergePolicy(mode='strict', levels=((1, 'off'),)))
        for cfg, diff in ((overridden, ['x.py']), (STRICT, ['x.py', 'docs/adr/0002.md']),
                          (STRICT, ['AGENTS.md'])):
            with self.subTest(levels=cfg.merge.levels, diff=diff):
                ws = FakeWS()
                ws.diff = changes(*diff)
                d = self.make(cfg, ws=ws)
                self.assertEqual(d.snapshot().prs[0].merge_mode, 'off')
                self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])
                self.assert_not_merged()
                self.assertIn('agent:needs-operator', self.gh.labels[100])
                body = self.gh.comments[-1][1]
                if cfg is overridden:
                    self.assertIn('`[merge.levels]` imposta `off` per il livello di review 1', body)
                else:
                    self.assertIn('`[merge] operator_only_paths`', body)
                    for path in diff:
                        self.assertEqual(f'`{path}`' in body, path != 'x.py')


class AutoTests(Case):
    def test_the_supervisor_holds_and_releases(self):
        d = self.make(AUTO)
        command = self.gh.say(SUPERVISOR_LOGIN,
                              header() + '/devloop hold aspetto la decisione su #182')
        self.assertEqual(d.tick(), [Action('hold', 100, f'hold by {SUPERVISOR_LOGIN}')])
        self.assertEqual(self.gh.labels[100], {READY, HOLD})
        (record,) = records(self.gh, 'hold')
        self.assertEqual(record, {'event': 'hold', 'by': SUPERVISOR_LOGIN,
                                  'reason': 'aspetto la decisione su #182', 'head': SHA1,
                                  'comment': command})
        # The command is spent, and the held PR is not merged.
        self.assertIsNone(d.snapshot().prs[0].hold)
        self.assertEqual(d.tick(), [])
        self.assert_not_merged()
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop release')
        self.assertEqual(d.tick(), [Action('hold', 100, f'release by {SUPERVISOR_LOGIN}')])
        self.assertEqual(self.gh.labels[100], {READY})
        self.assertEqual(records(self.gh, 'hold')[-1]['event'], 'release')
        self.assertEqual(d.tick(), [Action('merge', 100, 'merge mode auto')])
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        self.assertEqual(records(self.gh, 'merged')[0]['mode'], 'auto')

    def test_a_trusted_user_may_hold_too(self):
        d = self.make(AUTO)
        self.gh.say('brushtyler', '/devloop hold controllo io')
        self.assertEqual([a.kind for a in d.tick()], ['hold'])
        self.assertIn(HOLD, self.gh.labels[100])
        self.assertEqual(d.tick(), [])
        self.assert_not_merged()

    def test_the_same_command_from_anyone_else_is_ignored(self):
        for login in ('stranger', 'codex-agent[bot]', 'someone[bot]'):
            with self.subTest(login=login):
                d = self.make(AUTO)
                self.gh.say(login, header() + '/devloop hold fermo tutto')
                self.assertEqual(d.tick(), [Action('merge', 100, 'merge mode auto')])
                self.assertNotIn(HOLD, self.gh.labels[100])
                self.assertEqual(records(self.gh, 'hold'), [])
                self.assertTrue(any(f'by {login}' in line and 'neither the supervisor' in line
                                    for line in self.logs))

    def test_a_release_from_anyone_else_keeps_the_hold(self):
        d = self.make(AUTO)
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold aspetto')
        d.tick()
        self.gh.say('stranger', '/devloop release')
        self.assertEqual(d.tick(), [])
        self.assertIn(HOLD, self.gh.labels[100])
        self.assert_not_merged()

    def test_a_hold_without_a_reason_is_ignored(self):
        d = self.make(AUTO)
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold')
        # Not applied, and answered once with its form (#899): the merge goes on.
        self.assertEqual([a.kind for a in d.tick()], ['command_malformed', 'merge'])
        self.assertTrue(any('malformed' in line for line in self.logs))
        (answer,) = [body for _, body in self.gh.comments if 'command-malformed' in body]
        self.assertIn('`/devloop hold <reason>`', answer)

    def test_a_hold_written_after_the_snapshot_stops_the_merge(self):
        d = self.make(AUTO)
        p = d.snapshot().prs[0]
        self.assertEqual(plan(Snapshot([p], [], []), AUTO), [Action('merge', 100, 'merge mode auto')])
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold aspetta')
        d._do_merge(p)
        self.assert_not_merged()

    def test_a_hold_written_while_a_release_is_applied_stays_to_apply(self):
        d = self.make(AUTO)
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold aspetto')
        d.tick()
        release = self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop release')
        p = d.snapshot().prs[0]
        self.assertEqual(p.hold['event'], 'release')
        # A new hold arrives after the snapshot, before the release is recorded.
        hold = self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold di nuovo')
        d._do_hold(p)
        self.assertEqual(records(self.gh, 'hold')[-1]['comment'], release)
        self.assertNotIn(HOLD, self.gh.labels[100])
        # The record spends the release, not the hold written after it.
        self.assertEqual(d.tick(), [Action('hold', 100, f'hold by {SUPERVISOR_LOGIN}')])
        self.assertEqual(records(self.gh, 'hold')[-1]['comment'], hold)
        self.assertIn(HOLD, self.gh.labels[100])
        self.assertEqual(d.tick(), [])
        self.assert_not_merged()

    def test_commands_follow_the_merge_mode_of_the_pr(self):
        """With "auto" in [merge], a level override or an operator-only path that makes the PR
        strict or off makes its hold and release ignored, and logged."""
        strict = dataclasses.replace(
            AUTO, merge=MergePolicy(mode='auto', levels=((1, 'strict'),)))
        for cfg, diff, mode, merges in ((strict, ['x.py'], 'strict', True),
                                        (AUTO, ['x.py', 'AGENTS.md'], 'off', False)):
            with self.subTest(mode=mode):
                ws = FakeWS()
                ws.diff = changes(*diff)
                d = self.make(cfg, ws=ws)
                self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold aspetto')
                actions = d.tick()
                self.assertNotIn(HOLD, self.gh.labels[100])
                self.assertEqual(records(self.gh, 'hold'), [])
                self.assertTrue(any('ignored `/devloop hold`' in line
                                    and f'merge mode of this PR is "{mode}"' in line
                                    for line in self.logs))
                self.assertEqual([a.kind for a in actions],
                                 ['merge'] if merges else ['operator_merge'])


class DirectiveTests(Case):
    """Every directive blocks the merge in every mode, also when it changes between the
    snapshot and the merge."""

    MODES = (STRICT, AUTO)

    def ready(self, cfg):
        d = self.make(cfg)
        p = d.snapshot().prs[0]
        self.assertEqual([a.kind for a in plan(Snapshot([p], [], []), cfg)], ['merge'])
        return d, p

    def test_changes_after_the_snapshot_block_the_merge(self):
        changes_ = {
            'head': lambda gh, ws: setattr(gh, 'head', SHA2),
            'ci pending': lambda gh, ws: setattr(gh, 'ci', 'pending'),
            'ci fail': lambda gh, ws: setattr(gh, 'ci', 'fail'),
            # None counts as pending when a CI is expected (#788), here by a workflow.
            'ci none, expected': lambda gh, ws: (setattr(gh, 'ci', 'none'),
                                                 setattr(ws, 'workflows', WORKFLOWS)),
            'blocked': lambda gh, ws: setattr(gh, 'status', 'BLOCKED'),
            'unstable': lambda gh, ws: setattr(gh, 'status', 'UNSTABLE'),
            'behind': lambda gh, ws: setattr(gh, 'status', 'BEHIND'),
            'conflicting': lambda gh, ws: setattr(gh, 'mergeable', 'CONFLICTING'),
            'needs-operator': lambda gh, ws: gh.labels[100].add('agent:needs-operator'),
            'merge-hold': lambda gh, ws: gh.labels[100].add(HOLD),
            'not ready': lambda gh, ws: gh.labels[100].discard(READY),
            'closed': lambda gh, ws: setattr(gh, 'state', 'CLOSED'),
        }
        for cfg in self.MODES:
            for name, change in changes_.items():
                with self.subTest(mode=cfg.merge.mode, change=name):
                    d, p = self.ready(cfg)
                    change(self.gh, self.ws)
                    d._do_merge(p)
                    self.assert_not_merged()

    def late(self, d, change):
        """Apply ``change`` to the labels of PR #100 after every check of the merge, just before
        its call (#519): after the reads the tick and the merge started from."""
        checked = d._approvals_match

        def approvals_match(*args, **kwargs):
            bases = checked(*args, **kwargs)
            change(self.gh.labels[100])
            return bases
        d._approvals_match = approvals_match

    def test_a_label_added_just_before_the_merge_call_blocks_it(self):
        """The labels of the PR are read again with the API just before the merge call (#519):
        an ``agent:merge-hold``, or another label that holds the merge, added after the reads of
        the tick stops it, with why in the log and on the PR."""
        changes_ = {'merge-hold': lambda labels: labels.add(HOLD),
                    'needs-operator': lambda labels: labels.add('agent:needs-operator'),
                    'needs-supervisor': lambda labels: labels.add('agent:needs-supervisor'),
                    'not ready': lambda labels: labels.discard(READY)}
        for cfg in self.MODES:
            for name, change in changes_.items():
                with self.subTest(mode=cfg.merge.mode, change=name):
                    d, p = self.ready(cfg)
                    d.clock = lambda: 1795253402  # 2026-11-21T09:30:02Z
                    self.late(d, change)
                    d._do_merge(p)
                    self.assert_not_merged()
                    self.assertTrue(any(line.startswith('  not merged: labels read again at '
                                                        '2026-11-21T09:30:02Z')
                                        for line in self.logs))
                    body = self.gh.comments[-1][1]
                    self.assertIn('## Merge non eseguito', body)
                    self.assertIn('alle 2026-11-21T09:30:02Z (UTC)', body)
                    self.assertIsNone(markdown.read_marker(body, 'merged'))

    def test_without_a_label_that_holds_it_the_merge_follows_a_new_read(self):
        """Without such a label the merge goes ahead as before, after a read of the labels made
        just before its call, whose time the ``merged`` comment gives (#519)."""
        for cfg in self.MODES:
            with self.subTest(mode=cfg.merge.mode):
                d, p = self.ready(cfg)
                d.clock = lambda: 1795253409  # 2026-11-21T09:30:09Z
                calls = []
                self.late(d, lambda labels: calls.append('checked'))
                pr_state, merge_pr = self.gh.pr_state, self.gh.merge_pr
                self.gh.pr_state = lambda n: (calls.append('pr_state'), pr_state(n))[1]
                self.gh.merge_pr = lambda n, h: (calls.append('merge_pr'), merge_pr(n, h))[1]
                d._do_merge(p)
                self.assertEqual(self.gh.merged, [(100, SHA1)])
                self.assertEqual(calls[-3:], ['checked', 'pr_state', 'merge_pr'])
                (record,) = records(self.gh, 'merged')
                self.assertEqual(record, {'head': SHA1, 'level': 1, 'mode': cfg.merge.mode,
                                          'receipt': receipt()})
                body = next(b for _, b in self.gh.comments if markdown.read_marker(b, 'merged'))
                self.assertIn('Le label della PR le ha rilette subito prima della chiamata di '
                              'merge, alle 2026-11-21T09:30:09Z (UTC).', ' '.join(body.split()))

    def test_the_snapshot_plans_no_merge_when_a_directive_fails(self):
        changes_ = {
            'ci pending': lambda gh: setattr(gh, 'ci', 'pending'),
            'ci fail': lambda gh: setattr(gh, 'ci', 'fail'),
            'ci none, expected': lambda gh: (setattr(gh, 'ci', 'none'),
                                             setattr(self.ws, 'workflows', WORKFLOWS)),
            'blocked': lambda gh: setattr(gh, 'status', 'BLOCKED'),
            'behind': lambda gh: setattr(gh, 'status', 'BEHIND'),
            'unknown': lambda gh: setattr(gh, 'mergeable', 'UNKNOWN'),
            'needs-operator': lambda gh: gh.labels[100].add('agent:needs-operator'),
            'merge-hold': lambda gh: gh.labels[100].add(HOLD),
        }
        for cfg in self.MODES:
            for name, change in changes_.items():
                with self.subTest(mode=cfg.merge.mode, change=name):
                    d = self.make(cfg)
                    change(self.gh)
                    self.assertNotIn('merge', [a.kind for a in d.tick()])
                    self.assert_not_merged()

    def test_a_head_without_ci_and_without_ci_expected_is_merged(self):
        # One rule for promotion and merge (#788): none counts as a CI absent.
        for cfg in self.MODES:
            with self.subTest(mode=cfg.merge.mode):
                d = self.make(cfg)
                self.gh.ci = 'none'
                self.assertEqual([a.kind for a in d.tick()], ['merge'])
                self.assertEqual(self.gh.merged, [(100, SHA1)])

    def test_a_head_that_is_not_the_approved_commit_is_revoked_not_merged(self):
        for cfg in self.MODES:
            with self.subTest(mode=cfg.merge.mode):
                d = self.make(cfg)
                self.gh.head = SHA2
                self.assertEqual([a.kind for a in d.tick()], ['revoke'])
                self.assert_not_merged()
                self.assertEqual(self.gh.labels[100], {'agent:review'})

    def test_a_receipt_that_no_longer_matches_is_stale(self):
        for cfg in self.MODES:
            with self.subTest(mode=cfg.merge.mode):
                d, p = self.ready(cfg)
                # The base advanced onto the PR's files since the approval.
                self.ws.base = 'e' * 40
                d._do_merge(p)
                self.assert_not_merged()
                self.assertEqual(records(self.gh, 'policy')[-1]['event'], 'stale')
                self.assertIn('Approvazione non valida per il merge', self.gh.comments[-1][1])
                self.assertEqual(self.gh.labels[100], {'agent:review'})

    def test_an_open_finding_blocks(self):
        ci = review.ci_failure_review(failed_checks=['Unit Tests'], log_tail='boom',
                                      previous_open=[], round_no=1, max_rounds=3, head_sha=SHA1)
        approval = norm(raw_review(), round_no=2)
        for cfg in self.MODES:
            with self.subTest(mode=cfg.merge.mode):
                d = self.make(cfg)
                self.gh.thread = []
                for record in (ci, approval):
                    self.gh.say('brushtyler', markdown.render_review(record, header(REV_NAME)))
                p = d.snapshot().prs[0]
                self.assertEqual([r['round'] for r in p.reviews], [1, 2])
                p.mergeable, p.merge_status, p.merge_mode = 'MERGEABLE', 'CLEAN', cfg.merge.mode
                self.assertEqual(plan(Snapshot([p], [], []), cfg), [])
                d._do_merge(p)
                self.assert_not_merged()
                self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
                self.assertIn('1/ci/R1-1', self.gh.comments[-1][1])

    def test_reviews_written_after_the_snapshot_count(self):
        """The merge reads reviews, closures and policy records again: a finding or a
        revoked approval recorded after the snapshot stops it, with the same identity checks."""
        blocking = markdown.render_review(
            norm(raw_review('request_changes', blocking=[finding()]), round_no=2),
            header(REV_NAME))
        ci = markdown.render_review(
            review.ci_failure_review(failed_checks=['Unit Tests'], log_tail='boom',
                                     previous_open=[], round_no=2, max_rounds=3, head_sha=SHA1),
            header(REV_NAME))
        for cfg in self.MODES:
            for name, login, body in (('finding', 'brushtyler', blocking),
                                      ('ci finding', 'brushtyler', ci)):
                with self.subTest(mode=cfg.merge.mode, change=name):
                    d, p = self.ready(cfg)
                    self.gh.say(login, body)
                    d._do_merge(p)
                    self.assert_not_merged()
                    self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
            with self.subTest(mode=cfg.merge.mode, change='new round not approved yet'):
                # A second round that has not approved the head: the approval no longer stands.
                d, p = self.ready(cfg)
                self.gh.say('brushtyler', markdown.render_review(
                    norm(raw_review(), round_no=2, head=SHA2), header(REV_NAME)))
                d._do_merge(p)
                self.assert_not_merged()
            with self.subTest(mode=cfg.merge.mode, change='stale receipt'):
                d, p = self.ready(cfg)
                self.gh.say('brushtyler', markdown.publishable(
                    markdown.dispatcher_header() + '\n## Ricevuta non valida',
                    'policy', {'event': 'stale', 'receipt': receipt()}))
                d._do_merge(p)
                self.assert_not_merged()
            with self.subTest(mode=cfg.merge.mode, change='review by an untrusted author'):
                # Someone else's review record is not a review: the merge goes ahead.
                d, p = self.ready(cfg)
                self.gh.say('stranger', blocking)
                d._do_merge(p)
                self.assertEqual(self.gh.merged, [(100, SHA1)])


MERGER_LOGIN = 'brushtyler-devloop-merger[bot]'


class StubApp:
    """An app as ``Identities`` uses it: a login and tokens, each request recorded."""

    def __init__(self, login, token):
        self.login, self._token, self.asked = login, token, []

    def token(self, permissions=None, time_left=None):
        self.asked.append(permissions)
        return self._token


class SimulatedGh:
    """``subprocess.run`` as ``gh`` sees it: the argv and the environment of every call."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw.get('env')))
        return SimpleNamespace(returncode=0, stdout='{}', stderr='')


class MergerIdentities(Identities):
    """The test identities, plus the merger's app (#201)."""

    def login(self, actor):
        return MERGER_LOGIN if actor == apps.MERGER else super().login(actor)


class MergerAppTests(unittest.TestCase):
    """Merges with the ``merger`` app (#201), or with the ambient login without it."""

    def merge_with(self, real_ids, identities):
        gh = MergeGH()
        d = Dispatcher(STRICT, gh, FakeWS(), FakeRunner(), log=lambda m: None,
                       identities=identities(gh), merger=real_ids.merger())
        self.assertEqual(d.tick(), [MERGE])
        return gh

    def test_with_the_merger_app_the_merge_runs_with_its_token(self):
        merger, dispatcher = StubApp(MERGER_LOGIN, 'merger-tok'), StubApp('d[bot]', 'disp-tok')
        run = SimulatedGh()
        ids = apps.Identities('o/r', {'merger': merger, 'dispatcher': dispatcher}, run=run)
        client = ids.merger()
        self.assertEqual(merger.asked, [])  # the token is asked for when the merge runs
        gh = self.merge_with(ids, MergerIdentities)
        (argv, env), = run.calls
        self.assertEqual(argv, MERGE_ARGV)
        self.assertEqual(env['GH_TOKEN'], 'merger-tok')
        # Only the permissions a merge needs, and no other app is asked for a token.
        self.assertEqual(merger.asked, [{'contents': 'write', 'pull_requests': 'write'}])
        self.assertEqual(apps.MERGE, {'contents': 'write', 'pull_requests': 'write'})
        self.assertEqual(dispatcher.asked, [])
        # The fake GitHub of the dispatcher did not merge: the merger's client did.
        self.assertEqual(gh.merged, [])
        (record,) = records(gh, 'merged')
        self.assertEqual(record['merged_by'], MERGER_LOGIN)
        self.assertIsInstance(client, GitHub)
        # The comment names the app that wrote to the base, not the dispatcher (#323).
        (body,) = [b for _, b in gh.comments if markdown.read_marker(b, 'merged')]
        self.assertIn('## Mergiata da devloop', body)
        self.assertIn("devloop ha deciso il merge e l'ha eseguito con l'app "
                      '`brushtyler-devloop-merger`: commit `' + SHA1[:12] + '`', body)

    def test_without_the_merger_app_the_merge_uses_the_ambient_login(self):
        dispatcher = StubApp('d[bot]', 'disp-tok')
        run = SimulatedGh()
        ids = apps.Identities('o/r', {'dispatcher': dispatcher}, run=run)
        gh = self.merge_with(ids, Identities)
        (argv, env), = run.calls
        self.assertEqual(argv, MERGE_ARGV)
        self.assertIsNone(env)  # no GH_TOKEN: the local gh login, as before #201
        self.assertEqual(dispatcher.asked, [])
        # The record is the one of #172, without merged_by.
        (record,) = records(gh, 'merged')
        self.assertEqual(record, {'head': SHA1, 'level': 1, 'mode': 'strict',
                                  'receipt': receipt()})
        # The comment names the local login, and no app (#323).
        (body,) = [b for _, b in gh.comments if markdown.read_marker(b, 'merged')]
        self.assertIn("devloop ha deciso il merge e l'ha eseguito con il login `gh` locale: "
                      'commit `' + SHA1[:12] + '`', body)
        self.assertNotIn("con l'app", body)

    def test_build_hands_the_merger_client_to_the_dispatcher(self):
        merger = StubApp(MERGER_LOGIN, 'merger-tok')
        for configured in ({'merger': merger}, {}):
            with self.subTest(merger=bool(configured)), tempfile.TemporaryDirectory() as tmp:
                run = SimulatedGh()
                ids = apps.Identities(CFG.repo, configured, run=run)
                args = SimpleNamespace(config=None, local_config=None)
                with mock.patch.object(devloop_main, 'load_config', return_value=CFG), \
                        mock.patch.object(devloop_main, 'main_checkout', return_value=Path(tmp)), \
                        mock.patch.object(devloop_main.Identities, 'from_config',
                                          return_value=ids):
                    _, _, dispatcher = devloop_main.build(args)
                dispatcher.merger.merge_pr(7, SHA1)
                (argv, env), = run.calls
                self.assertEqual(argv[:5], ['gh', 'api', '-X', 'PUT',
                                            f'repos/{CFG.repo}/pulls/7/merge'])
                if configured:
                    self.assertEqual(env['GH_TOKEN'], 'merger-tok')
                else:
                    self.assertIsNone(env)

    def test_the_merger_is_not_an_agent(self):
        ids = apps.Identities('o/r', {'merger': StubApp(MERGER_LOGIN, 't'),
                                      'claude': StubApp('c[bot]', 't')})
        self.assertEqual(ids.agent_logins(), {'c[bot]'})
        self.assertEqual(ids.login('merger'), MERGER_LOGIN)

    def test_the_merger_is_configured_as_an_app_only(self):
        cfg = devloop_project.load()
        self.assertEqual(cfg.apps['merger'], config.AppConfig(5792929, 'brushtyler-devloop-merger'))
        self.assertNotIn('merger', cfg.agents)
        agents = dict(DATA['agents'], merger=DATA['agents']['codex'])
        with self.assertRaisesRegex(config.ConfigError, 'reserved'):
            config.parse_config(dict(DATA, agents=agents))
        without = {k: v for k, v in DATA['apps'].items() if k != 'merger'}
        self.assertNotIn('merger', config.parse_config(dict(DATA, apps=without)).apps)

    def test_the_merger_app_has_no_say_on_reviews_or_records(self):
        """The merger only merges: a review naming it as reviewer, or a policy record, written
        with its app changes neither the reviews, nor the plan, nor the state of the PR."""
        blocking = review.normalize_review(
            raw_review('request_changes', blocking=[finding()]), previous_open=[], round_no=2,
            max_rounds=3, head_sha=SHA1, ci='pass', reviewer=apps.MERGER)
        stale = markdown.publishable(markdown.dispatcher_header() + '\n## Ricevuta non valida',
                                     'policy', {'event': 'stale', 'receipt': receipt()})
        for name, body in (('review', markdown.render_review(blocking, header('merger'))),
                           ('policy', stale)):
            with self.subTest(record=name):
                gh = MergeGH()
                gh.say(MERGER_LOGIN, body)
                d = Dispatcher(STRICT, gh, FakeWS(), FakeRunner(), log=lambda m: None,
                               identities=MergerIdentities(gh))
                p = d.snapshot().prs[0]
                self.assertEqual([r['round'] for r in p.reviews], [1])
                self.assertNotIn('2/merger/R2-1', review.finding_state(p.reviews, []).known)
                self.assertEqual(d.tick(), [MERGE])
                self.assertEqual(gh.merged, [(100, SHA1)])
                self.assertEqual(records(gh, 'policy'), [])

    def test_a_merged_record_with_a_bad_signature_is_not_a_record(self):
        good = {'head': SHA1, 'level': 1, 'mode': 'strict', 'receipt': receipt()}
        text = lambda payload: markdown.publishable('x', 'merged', payload)
        self.assertEqual(markdown.read_marker(text(dict(good, merged_by=MERGER_LOGIN)), 'merged'),
                         dict(good, merged_by=MERGER_LOGIN))
        self.assertIsNone(markdown.read_marker(text(dict(good, merged_by=7)), 'merged'))


class MergerDocsTests(unittest.TestCase):
    def test_the_guide_documents_creating_and_configuring_the_merger_app(self):
        text = (Path(__file__).resolve().parents[1] / 'docs' / 'devloop' / 'reference.md').read_text()
        section = ' '.join(text.split('\n### The merger app\n', 1)[1].split('\n## ', 1)[0].split())
        for phrase in ('`Contents: Read and write`', '`Pull requests: Read and write`',
                       '`Metadata: Read-only`', 'Only select repositories', 'chmod 600',
                       '<slug>.<date>.private-key.pem', '[apps.merger]', 'app_id = 5792929',
                       'slug = "brushtyler-devloop-merger"', 'python3 -m devloop apps',
                       '`scripts/agent-token.py` refuses it', '`merged_by`',
                       'Without `[apps.merger]` the merges use the local `gh` login'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)


class AgentTokenTests(unittest.TestCase):
    """``devloop token`` (``scripts/agent-token.py``, ADR 0006, R6) never exposes devloop's own
    apps (#201)."""

    def test_the_merger_and_the_dispatcher_are_refused(self):
        for actor in ('merger', 'MERGER', 'dispatcher'):
            with self.subTest(actor=actor), \
                    mock.patch.object(devloop_main, 'load') as load, \
                    mock.patch.object(token.subprocess, 'run') as run:
                with self.assertRaisesRegex(SystemExit, 'reserved to devloop'):
                    devloop_main.main(['token', actor, '--', 'gh', 'pr', 'merge', '1'])
                load.assert_not_called()
                run.assert_not_called()

    def test_the_agents_are_still_accepted(self):
        self.assertEqual(token.actor_of('codex'), 'codex')
        self.assertEqual(token.permissions_of(()),
                         {'issues': 'write', 'pull_requests': 'write'})

    def test_only_the_actors_key_is_read(self):
        # The merger's key lives with devloop: an agent's token needs only the agent's key.
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / 'brushtyler-devloop-codex-agent.2026-11-17.private-key.pem'
            key.write_text('k')
            key.chmod(0o600)
            seen = {}

            def fake_run(command, env):
                seen.update(command=command, token=env['GH_TOKEN'])
                return SimpleNamespace(returncode=0)
            with mock.patch.object(token.AppAuth, 'token', return_value='codex-tok'):
                self.assertEqual(token.run(config.parse_config(DATA), 'codex', token.DEFAULT,
                                           ['gh', 'x'], environ={'DEVLOOP_APP_KEY_DIR': tmp},
                                           runner=fake_run), 0)
            self.assertEqual(seen, {'command': ['gh', 'x'], 'token': 'codex-tok'})


class LevelZeroTests(unittest.TestCase):
    def promoted(self, cfg):
        gh = MergeGH()
        gh.thread = []
        gh.labels[100] = set(ZERO_LABELS)
        gh.zero_events, gh.runs = list(GRANT), list(SUCCESS)
        ws = FakeWS()
        ws.diff = changes('docs/a.txt')
        d = Dispatcher(cfg, gh, ws, FakeRunner(), log=lambda m: None)
        self.assertEqual(d.tick(), [Action('review', 100)])  # promoted without a review
        self.assertEqual(gh.labels[100], {'reviews:0', READY})
        return d, gh

    def test_a_level_zero_merge_needs_the_checks_of_its_promotion(self):
        cfg = dataclasses.replace(ZCFG, merge=MergePolicy(mode='strict'))
        d, gh = self.promoted(cfg)
        self.assertEqual(d.tick(), [MERGE])
        self.assertEqual(gh.merged, [(100, SHA1)])
        self.assertEqual(records(gh, 'merged')[0]['level'], 0)

    def test_a_failed_expected_check_revokes_instead_of_merging(self):
        cfg = dataclasses.replace(ZCFG, merge=MergePolicy(mode='strict'))
        d, gh = self.promoted(cfg)
        p = d.snapshot().prs[0]
        gh.runs = [dict(SUCCESS[0], conclusion='failure')]
        d._do_merge(p)
        self.assertEqual(gh.merged, [])
        self.assertEqual(gh.labels[100], {'reviews:0', 'agent:review'})

    def test_a_level_zero_override(self):
        cfg = dataclasses.replace(ZCFG, merge=MergePolicy(mode='strict', levels=((0, 'off'),)))
        d, gh = self.promoted(cfg)
        # The merge is the operator's (#248): the level is why.
        self.assertEqual([a.kind for a in d.tick()], ['operator_merge'])
        self.assertEqual(gh.merged, [])
        self.assertIn('agent:needs-operator', gh.labels[100])
        self.assertIn('livello di review 0', gh.comments[-1][1])


class HoldingRunner(FakeRunner):
    """A runner whose turn sees ``agent:merge-hold`` arrive on PR #100 while it runs."""

    def __init__(self, gh, *outputs):
        super().__init__(*outputs)
        self.gh = gh

    def run(self, agent, mode, prompt, schema_name, workdir, label):
        self.gh.labels.setdefault(100, set()).add(HOLD)
        return super().run(agent, mode, prompt, schema_name, workdir, label)


class HoldStopsTurnsTests(Case):
    """#877: ``agent:merge-hold`` stops, besides the merge, the new review and fix turns of the
    PR; a turn already running ends and its outcome is recorded; a release resumes them."""

    def kinds(self, prs, cfg=AUTO):
        return [(a.kind, a.number) for a in plan(Snapshot(prs, [], []), cfg)]

    def test_a_held_pr_starts_no_review_nor_fix(self):
        asked = norm(raw_review('request_changes', [finding()]))
        for p, kind in ((pr(), 'review'), (pr(labels=['agent:changes'], reviews=[asked]), 'fix')):
            with self.subTest(kind=kind):
                self.assertEqual(self.kinds([p]), [(kind, 100)])
                p.labels.add(HOLD)
                self.assertEqual(self.kinds([p]), [])
                self.assertEqual(self.kinds([p], STRICT), [])  # the label counts in any mode
        # Nor a fix asked with /devloop fix: the request waits for the release.
        requested = pr()
        requested.fix_requests = [{'comment': 1, 'by': 'brushtyler', 'request': 'x'}]
        self.assertEqual(self.kinds([requested]), [('fix', 100)])
        requested.labels.add(HOLD)
        self.assertEqual(self.kinds([requested]), [])
        # A PR that is not held goes on.
        self.assertEqual(self.kinds([requested, pr(number=101, issue=8)]), [('review', 101)])

    def test_hold_and_release_through_the_ticks(self):
        changes_review = markdown.render_review(
            norm(raw_review('request_changes', [finding()])), header(REV_NAME))
        for state, kind in (('agent:review', 'review'), ('agent:changes', 'fix')):
            with self.subTest(state=state):
                gh = MergeGH()
                if state == 'agent:changes':
                    gh.thread[0]['body'] = changes_review
                else:
                    gh.thread.clear()
                gh.labels[100] = {state}
                d = self.make(AUTO, gh)
                self.assertEqual(self.kinds(d.snapshot().prs), [(kind, 100)])
                self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold aspetto la #182')
                self.assertEqual(d.tick(), [Action('hold', 100, f'hold by {SUPERVISOR_LOGIN}')])
                self.assertEqual(self.gh.labels[100], {state, HOLD})
                # The notice says what the hold stops.
                self.assertIn('non ne avvia nuove review né correzioni', self.gh.comments[-1][1])
                # Held: no review, no fix, tick after tick.
                self.assertEqual(d.tick(), [])
                self.assertEqual(d.tick(), [])
                self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop release')
                self.assertEqual(d.tick(),
                                 [Action('hold', 100, f'release by {SUPERVISOR_LOGIN}')])
                self.assertEqual(self.gh.labels[100], {state})
                self.assertIn('riprende le review e le correzioni', self.gh.comments[-1][1])
                # Released: the PR starts again from where it stood.
                self.assertEqual(self.kinds(d.snapshot().prs), [(kind, 100)])

    def test_a_review_already_running_ends_and_records_its_outcome(self):
        gh = FakeGH()
        runner = HoldingRunner(gh, raw_review('request_changes', [finding()]))
        d = Dispatcher(AUTO, gh, FakeWS(), runner, log=lambda line: None)
        p = pr()
        gh.labels[100] = set(p.labels)
        d._do_review(p)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(gh.labels[100], {'agent:changes', HOLD})
        (review_record,) = [r for r in (markdown.read_marker(b, 'review') for _, b in gh.comments)
                            if r]
        self.assertEqual(review_record['verdict'], 'request_changes')
        # The fix it asks for waits for the release.
        state = pr(labels=sorted(gh.labels[100]), reviews=[norm(raw_review(
            'request_changes', [finding()]))])
        self.assertEqual(self.kinds([state]), [])

    def test_a_fix_already_running_ends_and_records_its_outcome(self):
        gh = FakeGH()
        runner = HoldingRunner(gh, fixed())
        d = Dispatcher(AUTO, gh, FakeWS(), runner, log=lambda line: None)
        first = norm(raw_review('request_changes', [finding()]))
        p = pr(labels=['agent:changes'], reviews=[first])
        gh.labels[100] = set(p.labels)
        d._do_fix(p)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(gh.labels[100], {'agent:review', HOLD})
        (fix_record,) = [r for r in (markdown.read_marker(b, 'fix') for _, b in gh.comments) if r]
        self.assertEqual((fix_record['round'], fix_record['head_sha']), (1, SHA2))
        # The review of the correction waits for the release.
        state = pr(labels=sorted(gh.labels[100]), reviews=[first], fixes=[fix_record],
                   head=SHA2)
        self.assertEqual(self.kinds([state]), [])
        state.labels.discard(HOLD)
        self.assertEqual(self.kinds([state]), [('review', 100)])


class HoldMergeOnlyTests(Case):
    """#1165: ``/devloop hold-merge <reason>`` holds only the merge. It adds the same
    ``agent:merge-hold``, so every check of the merge, the automatic and the delegated one,
    holds it as it holds a ``/devloop hold``; its ``hold`` record has ``scope`` ``merge``, so
    the reviews, the fixes and the CI of the PR go on, unlike the hold of #877."""

    def kinds(self, prs, cfg=AUTO):
        return [(a.kind, a.number) for a in plan(Snapshot(prs, [], []), cfg)]

    def step(self, d):
        """One tick, as ``plan`` and the actions see it: the kinds of the actions run."""
        snap = d.snapshot()
        actions = plan(snap, AUTO)
        prs = {p.number: p for p in snap.prs}
        for action in actions:
            getattr(d, f'_do_{action.kind}')(prs[action.number])
        return [a.kind for a in actions]

    def held(self, labels, scope=MERGE_ONLY, **kwargs):
        p = pr(labels=labels, **kwargs)
        p.hold_scope = scope
        return p

    def test_the_command(self):
        self.assertEqual(merge_command('/devloop hold-merge confronto visivo'),
                         ('hold-merge', 'confronto visivo'))
        self.assertEqual(merge_command(header() + '\n/devloop hold-merge motivo\naltro'),
                         ('hold-merge', 'motivo'))
        self.assertEqual(merge_command('/devloop hold-merge'), ('hold-merge', None))
        self.assertIsNone(merge_command('/devloop hold-merger x'))
        self.assertEqual(HOLD_MERGE_COMMAND, '/devloop hold-merge')

    def test_the_record_of_the_scope(self):
        hold = {'event': 'hold', 'by': 'b', 'reason': 'r'}
        self.assertTrue(markdown.read_marker(markdown.marker('hold', hold), 'hold'))
        self.assertTrue(markdown.read_marker(
            markdown.marker('hold', dict(hold, scope='merge')), 'hold'))
        for record in (dict(hold, scope='all'), dict(hold, scope=''),
                       dict(hold, event='release', scope='merge')):
            with self.subTest(record=record):
                self.assertIsNone(markdown.read_marker(markdown.marker('hold', record), 'hold'))

    def test_a_merge_only_hold_stops_the_merge_and_not_the_turns(self):
        asked = norm(raw_review('request_changes', [finding()]))
        for p, kind in ((self.held(['agent:review', HOLD]), 'review'),
                        (self.held(['agent:changes', HOLD], reviews=[asked]), 'fix')):
            with self.subTest(kind=kind):
                self.assertEqual(self.kinds([p]), [(kind, 100)])
                # The hold of #877 keeps its meaning: the same label without the scope.
                p.hold_scope = ''
                self.assertEqual(self.kinds([p]), [])
        # A /devloop fix runs too.
        requested = self.held(['agent:review', HOLD])
        requested.fix_requests = [{'comment': 1, 'by': 'brushtyler', 'request': 'x'}]
        self.assertEqual(self.kinds([requested]), [('fix', 100)])
        # A ready PR approved on its current head, even a new one, is not merged.
        for head in (SHA1, SHA2):
            with self.subTest(head=head):
                ready = self.held([READY, HOLD], reviews=[norm(raw_review(), head=head)],
                                  head=head)
                ready.mergeable, ready.merge_status, ready.merge_mode = ('MERGEABLE', 'CLEAN',
                                                                         'auto')
                self.assertEqual(self.kinds([ready]), [])
                ready.labels.discard(HOLD)
                self.assertEqual(self.kinds([ready]), [('merge', 100)])

    def test_hold_merge_through_the_ticks_with_its_precedence(self):
        for state, kind in (('agent:review', 'review'), ('agent:changes', 'fix')):
            with self.subTest(state=state):
                gh = MergeGH()
                if state == 'agent:changes':
                    gh.thread[0]['body'] = markdown.render_review(
                        norm(raw_review('request_changes', [finding()])), header(REV_NAME))
                else:
                    gh.thread.clear()
                gh.labels[100] = {state}
                d = self.make(AUTO, gh)
                command = gh.say(SUPERVISOR_LOGIN,
                                 header() + '/devloop hold-merge confronto visivo')
                self.assertEqual(d.tick(),
                                 [Action('hold', 100, f'hold-merge by {SUPERVISOR_LOGIN}')])
                self.assertEqual(gh.labels[100], {state, HOLD})
                # The diary of the PR: the record and its notice.
                self.assertEqual(records(gh, 'hold')[-1],
                                 {'event': 'hold', 'by': SUPERVISOR_LOGIN, 'scope': 'merge',
                                  'reason': 'confronto visivo', 'head': SHA1,
                                  'comment': command})
                notice = gh.comments[-1][1]
                self.assertIn('## Merge trattenuto, il lavoro prosegue', notice)
                self.assertIn('ha trattenuto soltanto il merge: confronto visivo', notice)
                self.assertIn('`/devloop hold <reason>` trattiene anche quelle', notice)
                # The work goes on, also after a restart of the dispatcher.
                self.assertEqual(self.kinds(d.snapshot().prs), [(kind, 100)])
                restarted = self.make(AUTO, gh)
                self.assertEqual(restarted.snapshot().prs[0].hold_scope, MERGE_ONLY)
                self.assertEqual(self.kinds(restarted.snapshot().prs), [(kind, 100)])
                # The latest command wins: a /devloop hold stops the turns too...
                gh.say('brushtyler', '/devloop hold aspetto la #182')
                self.assertEqual([a.kind for a in restarted.tick()], ['hold'])
                self.assertEqual(gh.labels[100], {state, HOLD})
                self.assertEqual(self.kinds(restarted.snapshot().prs), [])
                # ...and a later /devloop hold-merge lets them go on again.
                gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold-merge di nuovo')
                self.assertEqual([a.kind for a in restarted.tick()], ['hold'])
                self.assertEqual(self.kinds(restarted.snapshot().prs), [(kind, 100)])
                # /devloop release removes the label, whatever the scope.
                gh.say(SUPERVISOR_LOGIN, header() + '/devloop release')
                self.assertEqual(restarted.tick(),
                                 [Action('hold', 100, f'release by {SUPERVISOR_LOGIN}')])
                self.assertEqual(gh.labels[100], {state})
                self.assertEqual(restarted.snapshot().prs[0].hold_scope, '')

    def test_a_label_added_by_hand_is_a_full_hold(self):
        """Without a record, or after a release, ``agent:merge-hold`` stops the turns (#877)."""
        gh = MergeGH()
        gh.thread.clear()
        gh.labels[100] = {'agent:review', HOLD}
        d = self.make(AUTO, gh)
        self.assertEqual(d.snapshot().prs[0].hold_scope, '')
        self.assertEqual(self.kinds(d.snapshot().prs), [])
        gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold-merge confronto')
        d.tick()
        gh.say(SUPERVISOR_LOGIN, header() + '/devloop release')
        d.tick()
        gh.labels[100].add(HOLD)
        self.assertEqual(self.kinds(d.snapshot().prs), [])

    def test_the_ready_pr_is_not_merged_after_restarts_and_until_the_release(self):
        d = self.make(AUTO)
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold-merge confronto visivo')
        self.assertEqual([a.kind for a in d.tick()], ['hold'])
        self.assertEqual(d.tick(), [])
        restarted = self.make(AUTO, self.gh)
        self.assertEqual(restarted.tick(), [])
        # The merge itself reads the labels again and stops.
        restarted._do_merge(restarted.snapshot().prs[0])
        self.assert_not_merged()
        self.assertTrue(any('not merged: labels changed' in line for line in self.logs))
        self.gh.say('brushtyler', '/devloop release')
        self.assertEqual([a.kind for a in restarted.tick()], ['hold'])
        self.assertEqual(restarted.tick(), [Action('merge', 100, 'merge mode auto')])
        self.assertEqual(self.gh.merged, [(100, SHA1)])

    def test_a_hold_merge_written_after_the_snapshot_stops_the_merge(self):
        d = self.make(AUTO)
        p = d.snapshot().prs[0]
        self.assertEqual(plan(Snapshot([p], [], []), AUTO), [Action('merge', 100, 'merge mode auto')])
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold-merge aspetta')
        d._do_merge(p)
        self.assert_not_merged()
        self.assertIn('  not merged: a hold or release command waits to be applied', self.logs)

    def test_the_same_authors_and_modes_as_the_hold(self):
        for login in ('stranger', 'codex-agent[bot]'):
            with self.subTest(login=login):
                d = self.make(AUTO)
                self.gh.say(login, header() + '/devloop hold-merge fermo il merge')
                self.assertEqual(d.tick(), [Action('merge', 100, 'merge mode auto')])
                self.assertEqual(records(self.gh, 'hold'), [])
                self.assertTrue(any('ignored `/devloop hold-merge`' in line
                                    and 'neither the supervisor' in line for line in self.logs))
        d = self.make(STRICT)
        self.gh.say('brushtyler', '/devloop hold-merge fermo il merge')
        self.assertEqual(d.tick(), [MERGE])
        self.assertTrue(any('ignored `/devloop hold-merge`' in line and 'not "auto"' in line
                            for line in self.logs))

    def test_a_hold_merge_without_a_reason_is_answered_with_its_form(self):
        d = self.make(AUTO)
        self.gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold-merge')
        self.assertEqual([a.kind for a in d.tick()], ['command_malformed', 'merge'])
        self.assertTrue(any('malformed, expected `/devloop hold-merge <reason>`' in line
                            for line in self.logs))
        (answer,) = [body for _, body in self.gh.comments if 'command-malformed' in body]
        self.assertIn('`/devloop hold-merge <reason>`', answer)

    def test_the_fix_of_a_ci_gap_runs_while_the_merge_waits_for_the_visual_check(self):
        """The flow of the issue, with synthetic data: a ready PR held for the visual check, a
        CI that then fails, its fix, the review of the fix and its approval, a restart; no merge
        until the release, then the merge of the new head. With a ``/devloop hold`` the fix
        would wait for the release instead (#877)."""
        gh = MergeGH()
        runner = FakeRunner(fixed(), raw_review())
        ws = FakeWS()
        self.logs = []

        def dispatcher():
            return Dispatcher(AUTO, gh, ws, runner, log=self.logs.append,
                              identities=Identities(gh))
        self.gh, d = gh, dispatcher()
        gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold-merge confronto visivo SEC-01')
        self.assertEqual(self.step(d), ['hold'])
        self.assertEqual(self.step(d), [])
        # The CI finds a gap: the approved head goes back to its round, and the fix runs.
        gh.ci = 'fail'
        self.assertEqual(self.step(d), ['ci_failed'])
        self.assertEqual(gh.labels[100], {'agent:changes', HOLD})
        self.assertEqual(self.step(d), ['fix'])
        self.assertEqual(gh.labels[100], {'agent:review', HOLD})
        # The fix is pushed and its CI passes: the review of the new head runs and approves.
        gh.head, gh.ci = ws._head, 'pass'
        self.assertNotEqual(gh.head, SHA1)
        self.assertEqual(self.step(d), ['findings'])
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(gh.labels[100], {READY, HOLD})
        self.assertEqual(len(runner.calls), 2)
        # Ready, approved on the current head, CI green: still not merged, also after a restart.
        self.assertEqual(self.step(d), [])
        d = dispatcher()
        self.assertEqual(self.step(d), [])
        self.assertEqual(gh.merged, [])
        gh.say('brushtyler', '/devloop release')
        self.assertEqual(self.step(d), ['hold'])
        self.assertEqual(self.step(d), ['merge'])
        self.assertEqual(gh.merged, [(100, gh.head)])


if __name__ == '__main__':
    unittest.main()
