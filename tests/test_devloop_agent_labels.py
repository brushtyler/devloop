"""devloop: the labels of the agents admitted to a role (ADR 0012, P12-4, section 3.3).

``devloop setup`` creates ``impl:<kind>`` and ``rev:<kind>`` for every agent admitted to the
implementer and to the reviewers, the default's included, with the description of the agent and
of the role. The label of an agent no longer admitted stays, with its description updated, and
``devloop status`` lists the open issues and PRs whose choice names it, a line each, and warns
of the labels of the admitted agents that are missing.
"""

import dataclasses
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import devloop.__main__ as cli
from devloop import agentlabels
from devloop import reviewerchoice as rev
from devloop.dispatcher import Dispatcher, ensure_labels
from devloop.planning import Snapshot
from helpers.devloop_fakes import FakeGH
from test_devloop import FakeRunner, FakeWS, ready
from test_devloop_agent_choice import ChoiceGH, dispatcher
from test_devloop_implementer_app import CODEX_IMPL, SONNET, RoleIdentities, migrated, parse
from test_devloop_reviewer_choice import PRGH, make, the_pr

# Implementers claude-implementer (the default) and codex-implementer (for an area); reviewers
# claude-reviewer, codex-reviewer and agy-reviewer, in this order.
CFG = dataclasses.replace(
    parse(migrated({'claude-reviewer': SONNET, 'codex-implementer': CODEX_IMPL},
                   implementers={'area:ui': 'codex-implementer'},
                   reviewers=['claude-reviewer', 'codex-reviewer', 'agy-reviewer'])),
    max_open_prs=10, max_actions_per_tick=10)
ADMITTED = {'impl:claude', 'impl:codex', 'rev:codex', 'rev:agy', 'rev:claude'}


def without(cfg, key):
    """``cfg`` with the agent ``key`` removed, as an overlay that no longer has it."""
    return dataclasses.replace(
        cfg, agents={k: v for k, v in cfg.agents.items() if k != key},
        implementers=tuple((a, k) for a, k in cfg.implementers if k != key),
        reviewers=tuple(k for k in cfg.reviewers if k != key))


class SetupTests(unittest.TestCase):
    def test_the_admitted_config(self):
        self.assertEqual(CFG.implementer, 'claude-implementer')
        self.assertIn('codex-implementer', CFG.agents)
        self.assertEqual(set(CFG.pool()), {'codex-reviewer', 'agy-reviewer', 'claude-reviewer'})

    def test_setup_creates_the_label_of_every_admitted_agent_with_its_description(self):
        gh = FakeGH()
        self.assertEqual(ensure_labels(gh, CFG.labels, CFG.review_policy, CFG.language, CFG), '')
        self.assertLessEqual(ADMITTED, set(gh.label_styles))
        self.assertEqual(gh.label_styles['impl:claude'], (
            '5319e7', 'Implementer dell\'issue: claude-implementer (/devloop agent implementer)'))
        self.assertEqual(gh.label_styles['impl:codex'][1],
                         'Implementer dell\'issue: codex-implementer (/devloop agent '
                         'implementer)')
        self.assertEqual(gh.label_styles['rev:agy'], (
            '1d76db', 'Reviewer dell\'issue o della PR: agy-reviewer (/devloop agent '
                      'reviewers)'))
        for name, (_, description) in gh.label_styles.items():
            self.assertLessEqual(len(description), 100, name)  # GitHub's limit
        # In English for a project in English.
        gh = FakeGH()
        ensure_labels(gh, CFG.labels, CFG.review_policy, 'English', CFG)
        self.assertEqual(gh.label_styles['rev:codex'][1],
                         'Reviewer of the issue or the PR: codex-reviewer (/devloop agent '
                         'reviewers)')

    def test_without_the_configuration_setup_creates_no_agent_label(self):
        gh = FakeGH()
        ensure_labels(gh, CFG.labels, CFG.review_policy, CFG.language)
        self.assertFalse(any(n.startswith(('impl:', 'rev:')) for n in gh.label_styles))

    def test_the_label_of_an_agent_removed_stays_with_its_description_updated(self):
        cfg = without(CFG, 'agy-reviewer')
        cfg = without(cfg, 'codex-implementer')
        gh = FakeGH()
        gh.existing_labels = ['impl:codex', 'rev:agy', 'rev:codex', 'impl:claude-implementer',
                              'impl:Not a kind', 'area:docs']
        gh.labels = {7: {'agent:ready', 'impl:codex'}}
        note = ensure_labels(gh, cfg.labels, cfg.review_policy, cfg.language, cfg)
        self.assertEqual(gh.label_styles['impl:codex'],
                         ('5319e7', 'Implementer dell\'issue: codex, agent non configurato'))
        self.assertEqual(gh.label_styles['rev:agy'],
                         ('1d76db', 'Reviewer dell\'issue o della PR: agy, agent non '
                                    'configurato'))
        self.assertIn('impl:codex, rev:agy', note)
        # Nothing renamed nor removed, and the issue keeps the label.
        self.assertFalse(hasattr(gh, 'renamed_labels'))
        self.assertEqual(gh.labels[7], {'agent:ready', 'impl:codex'})
        self.assertIn('impl:codex', gh.repo_labels())
        # The admitted agents keep theirs; a whole key of an admitted agent and a label that
        # names no agent are left alone.
        self.assertIn('Implementer dell\'issue: claude-implementer',
                      gh.label_styles['impl:claude'][1])
        self.assertIn('codex-reviewer', gh.label_styles['rev:codex'][1])
        for name in ('impl:claude-implementer', 'impl:Not a kind', 'area:docs'):
            self.assertNotIn(name, gh.label_styles)

    def test_the_setup_command_logs_the_agent_labels(self):
        gh, logged = run_command('setup', ['rev:gemini'])
        self.assertLessEqual(ADMITTED, set(gh.label_styles))
        ready_line = next(line for line in logged if line.startswith('labels ready: '))
        for name in ADMITTED:
            self.assertIn(name, ready_line)
        self.assertTrue(any('rev:gemini stay, with their description updated' in line
                            for line in logged), logged)
        self.assertIn('agent non configurato', gh.label_styles['rev:gemini'][1])


class RoleChoiceGH(ChoiceGH):
    """``ChoiceGH`` with the apps of the agents (``RoleIdentities``): what devloop wrote carries
    the dispatcher's app."""

    def pr_comments(self, number):
        return [dict(c, author={'login': RoleIdentities.LOGINS['dispatcher']})
                for c in super().pr_comments(number)]


def run_command(command, existing):
    tmp = Path(tempfile.mkdtemp())
    gh = FakeGH()
    gh.existing_labels = list(existing)
    d = Dispatcher(CFG, gh, FakeWS(), FakeRunner(), log=lambda m: None)
    logged = []
    try:
        with mock.patch.object(cli, 'build', return_value=(CFG, tmp, d)), \
                mock.patch.object(cli, 'log', logged.append):
            cli.main([command])
    finally:
        shutil.rmtree(tmp)
    return gh, logged


class StatusTests(unittest.TestCase):
    def test_status_warns_of_the_missing_labels_of_the_admitted_agents(self):
        _, logged = run_command('status', ['impl:claude', 'rev:codex'])
        (line,) = [line for line in logged if line.startswith('agent labels:')]
        self.assertEqual(line, 'agent labels: missing impl:codex, rev:claude, rev:agy, of the '
                               'admitted agents: `devloop setup` creates them, and so does the '
                               'first choice that names the agent')
        _, logged = run_command('status', sorted(ADMITTED))
        self.assertFalse(any(line.startswith('agent labels:') for line in logged), logged)

    def test_status_does_not_create_labels(self):
        gh, _ = run_command('status', [])
        self.assertFalse(any(n.startswith(('impl:', 'rev:')) for n in gh.label_styles))

    def test_an_issue_whose_choice_names_an_implementer_removed(self):
        gh = ChoiceGH()
        gh.command('/devloop agent implementer codex')
        dispatcher(gh, CFG)._settle_choice(7)
        self.assertEqual(gh.impl(), {'impl:codex'})
        d = dispatcher(gh, without(CFG, 'codex-implementer'))
        line = ('issue #7: its choice names the implementer codex-implementer, which is not '
                'configured: the takeover does not apply it and sends the issue to the operator '
                'as configuration')
        # An open issue not ready: found among the open issues.
        snap = Snapshot(prs=[], working_issues=[], ready_issues=[])
        self.assertEqual(d.choice_lines(snap, {}), [])
        self.assertEqual(d.unconfigured_choice_lines(), [line])
        self.assertEqual(cli.agent_label_lines(d.cfg, d, snap), [
            'agent labels: missing rev:claude, rev:codex, rev:agy, of the admitted agents: '
            '`devloop setup` '
            'creates them, and so does the first choice that names the agent', line])
        # A ready issue: one line, after those of the choices in effect, and not twice.
        snap = Snapshot(prs=[], working_issues=[], ready_issues=[ready(7, gh.labels[7])])
        lines = d.choice_lines(snap, {})
        self.assertEqual(lines.count(line), 1)
        self.assertEqual(lines[-1], line)
        self.assertNotIn(line, cli.agent_label_lines(d.cfg, d, snap))
        # With the agent configured, no line.
        lines = dispatcher(gh, CFG).choice_lines(snap, {})
        self.assertFalse(any('not configured' in line for line in lines), lines)
        self.assertEqual(dispatcher(gh, CFG).unconfigured_choice_lines(), [])

    def test_status_logs_the_choices_of_an_agent_removed(self):
        gh = ChoiceGH()
        gh.command('/devloop agent implementer codex')
        dispatcher(gh, CFG)._settle_choice(7)
        cfg = without(CFG, 'codex-implementer')
        d = dispatcher(gh, cfg)
        d.snapshot = lambda: Snapshot([], [], [])
        logged = []
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cli, 'build', return_value=(cfg, Path(tmp), d)), \
                mock.patch.object(cli, 'log', logged.append):
            cli.main(['status'])
        self.assertIn('issue #7: its choice names the implementer codex-implementer, which is not '
                      'configured: the takeover does not apply it and sends the issue to the '
                      'operator as configuration', logged)

    def test_a_label_not_read_is_said_and_status_goes_on(self):
        d = mock.Mock()
        d.gh.repo_labels.side_effect = cli.GitHubError('HTTP 502')
        self.assertEqual(cli.agent_label_lines(CFG, d, Snapshot([], [], [])),
                         ['agent labels: not checked: HTTP 502'])

    def test_a_pr_whose_choice_names_a_reviewer_removed(self):
        gh = PRGH()
        change = the_pr(gh)
        gh.command('/devloop agent reviewers agy,codex')
        make(gh)._settle_pr_reviewers(change)
        change.labels = set(gh.labels[100])
        d = make(gh, without(CFG, 'agy-reviewer'))
        snap = Snapshot(prs=[change], working_issues=[], ready_issues=[])
        lines = d.choice_lines(snap, {})
        self.assertEqual(lines[-1], 'PR #100: its choice names the reviewers agy-reviewer, not '
                                    'configured in roles.reviewers: the rounds leave them out, '
                                    'and a set left without enough reviewers goes to the '
                                    'operator as before')
        self.assertEqual(sum('not configured' in line for line in lines), 1)
        self.assertFalse(any('not configured' in line
                             for line in make(gh).choice_lines(snap, {})))

    def test_an_issue_whose_reviewers_name_an_agent_removed(self):
        gh = ChoiceGH()
        gh.existing_labels = []
        dispatcher(gh, CFG)._settle_choice(7)
        gh.command('/devloop agent reviewers agy,codex')
        dispatcher(gh, CFG)._settle_choice(7)
        d = dispatcher(gh, without(CFG, 'agy-reviewer'))
        self.assertEqual(d.unconfigured_choice_lines(), [
            'issue #7: its choice names the reviewers agy-reviewer, not configured in '
            'roles.reviewers: the rounds leave them out, and a set left without enough '
            'reviewers goes to the operator as before'])

    def test_a_pair_in_effect_without_the_label_of_the_agent_removed(self):
        # At level 2 removing rev:agy from the pair agy,codex leaves codex pending and the pair
        # in effect: the issue no longer has rev:agy, and once agy is removed from the
        # configuration status still lists the issue. The apps of the agents give level 2 an
        # independent pair, and what devloop wrote carries the dispatcher's app.
        gh = RoleChoiceGH()
        gh.existing_labels = []
        cfg = dataclasses.replace(CFG, review_policy=dataclasses.replace(CFG.review_policy,
                                                                         default_level=2))

        def make_d(c):
            return Dispatcher(c, gh, FakeWS(), FakeRunner(), log=lambda m: None,
                              clock=gh.clock, identities=RoleIdentities(gh))

        make_d(cfg)._settle_choice(7)
        gh.command('/devloop agent reviewers agy,codex')
        make_d(cfg)._settle_choice(7)
        gh.remove('rev:agy')
        make_d(cfg)._settle_choice(7)
        records = [r for r in gh.records() if r.get('role') == rev.ROLE]
        self.assertEqual([r.get('outcome') for r in records][-1], 'pending', records)
        self.assertEqual(rev.pending_set(records), ['codex-reviewer'])
        self.assertEqual({n for n in gh.labels[7] if n.startswith('rev:')}, {'rev:codex'})
        d = make_d(without(cfg, 'agy-reviewer'))
        line = ('issue #7: its choice names the reviewers agy-reviewer, not configured in '
                'roles.reviewers: the rounds leave them out, and a set left without enough '
                'reviewers goes to the operator as before')
        self.assertEqual(d.unconfigured_choice_lines(), [line])
        self.assertIn(line, cli.agent_label_lines(d.cfg, d, Snapshot([], [], [])))
        # A ready issue, which choice_lines covers, is not listed again.
        self.assertEqual(d.unconfigured_choice_lines(skip=[7]), [])


class HelperTests(unittest.TestCase):
    def test_only_keys_of_the_form_kind_role_have_a_label(self):
        cfg = dataclasses.replace(CFG, reviewers=('codex-reviewer', 'claude-findings'))
        self.assertNotIn('rev:claude-findings', agentlabels.admitted_labels(cfg))
        self.assertNotIn('rev:claude', agentlabels.admitted_labels(cfg))

    def test_the_default_first(self):
        self.assertEqual(next(iter(agentlabels.admitted_labels(CFG))), 'impl:claude')


if __name__ == '__main__':
    unittest.main()
