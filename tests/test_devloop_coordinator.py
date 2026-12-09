"""devloop: ``[roles.coordinator]``, its app, and the perimeter of its commands removed (#528,
#964).

The operator's decision recorded in ADR 0002 (precision of 2026-11-22, #524 and #527) gave the
coordinator a role app of its own, ``[apps.coordinator]``, turned on with
``[roles.coordinator]``, off by default (D10), and a closed perimeter of commands that counted
as a trusted user's. ADR 0013 retires the role; its step 5 (#938, part 4 #964) removes the
perimeter of its commands and its reserved merges with their cap: even with the table on, the
coordinator's ``retry``, ``rereview``, ``recheck``, ``fix``, ``hold``, ``release``,
``grant-round``, ``grant-budget``, ``capacity``, ``accept-defaults``, ``decide`` and ``merge``
are anyone else's, ignored, and so are the commands reserved to the operator. What the other
parts of step 5 remove (its labels, its ``authorize``, its ``finding``, its substitute ``vote``)
is tested where it is.
"""

import dataclasses
import unittest
from pathlib import Path
from unittest import mock

import devloop.__main__ as cli
import test_devloop_fix_command as fix_tests
import test_devloop_merge as merge_tests
import test_devloop_preflight_recheck as recheck_tests
import test_devloop_supervisor_app as supervisor_tests
from devloop import apps, config, markdown, supervision, token
from devloop.config import AppConfig, ConfigError, CoordinatorActor
from devloop.dispatch_supervision import capacity_limits
from devloop.dispatcher import Dispatcher
from devloop.planning import plan
from devloop.review import finding_state
from devloop.watch import Trust
from helpers import devloop_project
from test_devloop import CFG, REV_NAME, FakeRunner, SnapshotGH, norm, pr, raw_review
from test_devloop_capacity import NOW, WRITTEN, CapacityCase
from test_devloop_capacity import ON as CAPACITY_ON
from test_devloop_capacity import REASON as CAPACITY_REASON
from test_devloop_grant_round import ON, REASON, GrantCase, ci_round, granted_record
from test_devloop_preflight import checked, gap
from test_devloop_supervision import (AUTO, HUMAN, PREFLIGHT_AUTO, READY, REVIEW, STRICT, SUPER,
                                      Case, crash)

DATA = devloop_project.data()
SLUG = 'brushtyler-devloop-coordinator'
COORDINATOR = f'{SLUG}[bot]'
TABLE = {'name': 'codex-coordinator', 'kind': 'codex', 'provider': 'openai',
         'model': 'gpt-6.1-sol'}
ACTOR = CoordinatorActor(**TABLE)
APP = {'app_id': 7777777, 'slug': SLUG}
SHA = 'a' * 40


def coordinated(cfg):
    """``cfg`` with the coordinator turned on: the actor and its app."""
    return dataclasses.replace(cfg, coordinator=ACTOR,
                               apps=dict(cfg.apps, coordinator=AppConfig(**APP)))


def declared(cfg):
    """``cfg`` with the coordinator's app declared but ``[roles.coordinator]`` off."""
    return dataclasses.replace(cfg, apps=dict(cfg.apps, coordinator=AppConfig(**APP)))


def with_coordinator(table=None, app=True):
    data = dict(DATA, roles=dict(DATA['roles'], coordinator=dict(TABLE if table is None
                                                                  else table)))
    if app:
        data['apps'] = dict(DATA['apps'], coordinator=dict(APP))
    return data


def header():
    """The attribution header the coordinator, an agent, writes above its commands."""
    return markdown.header('Codex', '9.9', 'm', 'high')


class ConfigTests(unittest.TestCase):
    def test_off_by_default(self):
        self.assertIsNone(devloop_project.load().coordinator)
        self.assertIsNone(devloop_project.load_by_role().coordinator)
        self.assertIsNone(CFG.coordinator)
        # Declared without the actor, the app is only declared.
        data = dict(DATA, apps=dict(DATA['apps'], coordinator=dict(APP)))
        self.assertIsNone(config.parse_config(data).coordinator)

    def test_the_table_describes_the_coordinator_actor(self):
        cfg = config.parse_config(with_coordinator())
        self.assertEqual(cfg.coordinator, ACTOR)
        self.assertEqual(cfg.apps['coordinator'], AppConfig(**APP))
        self.assertNotIn('codex-coordinator', cfg.agents)
        # The other roles are untouched, and so is trust.
        self.assertEqual((cfg.supervisor, cfg.trusted_users),
                         (CFG.supervisor, CFG.trusted_users))

    def test_invalid_tables_stop_devloop(self):
        for change, error in (
                ({'name': 'claude-coordinator'}, "name: must be 'codex-coordinator'"),
                ({'name': 'codex-supervisor'}, "name: must be 'codex-coordinator'"),
                ({'kind': 'gemini'}, 'kind: must be one of'),
                ({'provider': ' '}, 'provider: must not be empty'),
                ({'model': ''}, 'model: must not be empty'),
                ({'model': 5}, 'model: expected str'),
                ({'effort': 'high'}, "unknown key 'effort'"),
                # The cap of its reserved merges (#529) went with them (#964).
                ({'max_merges_per_day': 3}, "unknown key 'max_merges_per_day'")):
            with self.subTest(change=change), self.assertRaisesRegex(ConfigError, error):
                config.parse_config(with_coordinator(dict(TABLE, **change)))
        for key in TABLE:
            table = {k: v for k, v in TABLE.items() if k != key}
            with self.subTest(missing=key), self.assertRaisesRegex(ConfigError, f"'{key}'"):
                config.parse_config(with_coordinator(table))
        # Only a table: an agent's key is never the coordinator.
        data = dict(with_coordinator(), roles=dict(DATA['roles'], coordinator='codex'))
        with self.assertRaisesRegex(ConfigError, 'roles.coordinator: expected a table'):
            config.parse_config(data)

    def test_the_actor_needs_its_role_app(self):
        with self.assertRaisesRegex(ConfigError, r'needs \[apps.coordinator\]'):
            config.parse_config(with_coordinator(app=False))

    def test_no_agent_is_the_coordinator(self):
        agents = dict(DATA['agents'], **{'codex-coordinator': dict(DATA['agents']['codex'])})
        with self.assertRaisesRegex(ConfigError, 'not run by devloop'):
            config.parse_config(dict(with_coordinator(), agents=agents))
        agents = dict(DATA['agents'], coordinator=dict(DATA['agents']['codex']))
        with self.assertRaisesRegex(ConfigError, 'agents.coordinator: .*reserved'):
            config.parse_config(dict(DATA, agents=agents))

    def test_the_role_app_is_its_own(self):
        apps_table = dict(DATA['apps'], coordinator={'app_id': DATA['apps']['supervisor']['app_id'],
                                                     'slug': SLUG})
        with self.assertRaisesRegex(ConfigError, 'each actor needs its own app'):
            config.parse_config(dict(with_coordinator(), apps=apps_table))

    def test_the_perimeter_and_the_reserved_merges_are_gone(self):
        for name in ('COORDINATOR_DELEGATED', 'COORDINATOR_RESERVED', 'coordinator_refusal',
                     'coordinator_command', 'MAX_COORDINATOR_MERGES',
                     'MAX_COORDINATOR_OPERATOR_ROUNDS'):
            with self.subTest(name=name):
                self.assertFalse(hasattr(supervision, name))
        self.assertFalse(hasattr(Dispatcher, '_coordinator_may'))
        self.assertNotIn('max_merges_per_day', {f.name for f in dataclasses.fields(ACTOR)})
        # A refused command recorded before #964 still spends its comment.
        self.assertTrue(supervision.recorded_command('veto', 'refused'))
        self.assertFalse(supervision.recorded_command('veto', 'applied'))
        self.assertFalse(supervision.recorded_command('`x`', 'refused'))


class IdentityTests(unittest.TestCase):
    def make(self, cfg):
        return Dispatcher(cfg, SnapshotGH([]), fix_tests.FakeWS(), FakeRunner(),
                          log=lambda m: None)

    def test_devloop_never_acts_as_the_coordinator(self):
        cfg = coordinated(CFG)
        self.assertFalse(apps.used(cfg, apps.COORDINATOR))
        # The watch trusts its issues and comments (#648), but it writes no record of devloop's.
        trust = Trust.from_config(cfg)
        self.assertNotIn(COORDINATOR, trust.writers.values())
        self.assertFalse(any(trust.wrote(COORDINATOR, actor)
                             for actor in (*cfg.agents, 'dispatcher', 'coordinator')))
        # devloop token (scripts/agent-token.py) does not expose it.
        with mock.patch.object(cli, 'load') as load, \
                mock.patch.object(token.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, "unknown actor 'coordinator'"):
                cli.main(['token', 'coordinator', '--', 'gh', 'issue', 'comment', '76'])
            load.assert_not_called()
            run.assert_not_called()

    def test_the_identity_is_the_role_app(self):
        d = self.make(coordinated(CFG))
        self.assertEqual(d._coordinator_login(), COORDINATOR)
        self.assertTrue(d._is_coordinator(COORDINATOR))
        self.assertFalse(d._is_coordinator('stranger'))
        # Never a trusted user nor the supervisor; one of devloop's apps since #595.
        self.assertFalse(d._may_hold(COORDINATOR))
        self.assertNotIn(COORDINATOR, d.cfg.trusted_users)
        self.assertIn(COORDINATOR, d._devloop_logins())
        self.assertNotIn(COORDINATOR, self.make(declared(CFG))._devloop_logins())

    def test_the_watch_admits_with_the_dispatchers_admitters(self):
        # #623: the watch follows an issue of an untrusted author when the dispatcher admits it,
        # with the same admitters. With [roles.coordinator] the coordinator's app is one of its
        # trusted authors (#648), never a writer of records; off, it is not.
        checked_cfg = recheck_tests.CFG  # a supervisor with its agent's app, a readiness check
        role = dataclasses.replace(supervisor_tests.ROLE, preflight=checked_cfg.preflight)
        self.assertIsNotNone(checked_cfg.preflight)
        for name, cfg in (('off', checked_cfg), ('declared', declared(checked_cfg)),
                          ('coordinated', coordinated(checked_cfg)),
                          ('no preflight', coordinated(dataclasses.replace(checked_cfg,
                                                                           preflight=None))),
                          ('no supervisor', coordinated(dataclasses.replace(checked_cfg,
                                                                            supervisor=None))),
                          ('supervisor role app', coordinated(role))):
            with self.subTest(name):
                keyless = apps.Identities(cfg.repo, {
                    actor: apps.AppAuth(app.app_id, app.slug, None, cfg.repo)
                    for actor, app in cfg.apps.items() if apps.used(cfg, actor)})
                d = Dispatcher(cfg, SnapshotGH([]), fix_tests.FakeWS(), FakeRunner(),
                               log=lambda m: None, identities=keyless)
                trust = Trust.from_config(cfg)
                self.assertEqual(trust.supervisor, d._supervisor_login())
                self.assertEqual(trust.coordinator, d._coordinator_login())
                self.assertEqual(trust.devloop, d._devloop_logins())
                self.assertEqual(trust.trusted(COORDINATOR), name not in ('off', 'declared'))
                self.assertNotIn(COORDINATOR, trust.writers.values())
                for author in ('brushtyler', 'stranger', None, COORDINATOR,
                               d._supervisor_login(), *sorted(d._devloop_logins())):
                    self.assertEqual(trust.ready_admitters(author),
                                     d._admitters(author, coordinator=True), author)
                for login in ('brushtyler', COORDINATOR, d._supervisor_login(), 'stranger'):
                    self.assertEqual(trust.needs_authorization(login),
                                     d._needs_authorization(login), login)
                if name in ('coordinated', 'supervisor role app'):
                    # The case of #620: the supervisor queues a coordinator's issue, authorized.
                    self.assertIn(trust.supervisor, trust.ready_admitters(COORDINATOR))
                    self.assertTrue(trust.needs_authorization(trust.supervisor))


class OffByDefaultTests(Case):
    """With ``[roles.coordinator]`` off nothing changes, even with its app declared."""

    def test_the_app_alone_has_no_power(self):
        for cfg in (AUTO, declared(AUTO)):
            with self.subTest(declared='coordinator' in cfg.apps):
                d = self.make(cfg)
                self.assertIsNone(d._coordinator_login())
                self.assertFalse(d._is_coordinator(COORDINATOR))
                for author in ('brushtyler', 'stranger'):
                    self.assertEqual(d._admitters(author, coordinator=True),
                                     d._admitters(author))
                    self.assertNotIn(COORDINATOR, d._admitters(author, coordinator=True))


class EscalationTests(Case):
    """The coordinator's commands on an escalation: with the table on too, no answer, no record,
    the item where it is (#964); before, the delegated ones counted as a trusted user's and the
    others were answered as refused (#528)."""

    COMMANDS = ('/devloop retry', '/devloop grant-budget motivo', f'/devloop merge {SHA} motivo',
                '/devloop escalate motivo', '/devloop rereview motivo',
                '/devloop merge-budget 2 motivo', '/devloop capacity max_open_prs 3 2h motivo',
                '/devloop approve Approvo.', '/devloop reconcile t1 failed\nNota.',
                '/devloop veto motivo', '/devloop nuovo motivo',
                # No longer the coordinator's since #965: the closure is the operator's (ADR
                # 0013, point 1, test_devloop_coordinator_findings).
                '/devloop finding 1/codex/F1 resolved corretto')

    def ignored(self, cfg, label):
        for text in self.COMMANDS:
            with self.subTest(command=text):
                d = self.make(coordinated(cfg), crash(), raw_review())
                self.assertEqual(self.tick(d), [('review', 100)])
                self.assertEqual(self.gh.labels[100], {label})
                self.gh.command(100, header() + text, login=COORDINATOR)
                self.assertIsNone(d._supervisor_view(100, self.gh.pr_comments(100),
                                                     operator=label == HUMAN))
                self.assertEqual(self.tick(d), [])
                self.assertEqual(self.decisions(100), [])
                self.assertEqual(self.gh.labels[100], {label})
                if text == '/devloop retry':
                    self.assertTrue(any(f'ignored `/devloop retry` by {COORDINATOR}' in line
                                        for line in self.logs))

    def test_on_an_escalation_to_the_supervisor(self):
        self.ignored(AUTO, SUPER)

    def test_on_an_escalation_to_the_operator(self):
        self.ignored(STRICT, HUMAN)

    def test_a_trusted_users_command_applies(self):
        d = self.make(coordinated(STRICT), crash(), raw_review())
        self.assertEqual(self.tick(d), [('review', 100)])
        self.gh.command(100, '/devloop retry', login=COORDINATOR)
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(d), [('supervise', 100)])
        (decision,) = self.decisions(100)
        self.assertEqual((decision['by'], decision['outcome']), ('brushtyler', 'applied'))
        self.assertEqual(self.gh.labels[100], {REVIEW})


class GrantRoundTests(GrantCase):
    """``grant-round``: neither within the caps of the delegation nor on a ``round_limit`` to
    the operator, where its one round per PR (``MAX_COORDINATOR_OPERATOR_ROUNDS``) is gone."""

    def test_within_the_caps_it_is_ignored(self):
        d = self.make(coordinated(ON))
        self.assertEqual(self.at_limit(d, ci_round())['class'], 'round_grantable')
        self.gh.command(100, '/devloop grant-round ' + REASON, login=COORDINATOR)
        self.assertEqual(self.tick(d), [])
        self.assertEqual(self.decisions(100), [])
        self.assertEqual(self.gh.labels[100], {SUPER})

    def test_on_an_escalation_to_the_operator_only_the_operators_counts(self):
        d = self.make(coordinated(ON))
        self.gh.say(100, 'brushtyler', granted_record(1))
        self.gh.say(100, 'brushtyler', granted_record(2))
        record = self.at_limit(d, ci_round(1), ci_round(2), ci_round(3))
        self.assertEqual((record['class'], record['to']), ('round_limit', 'operator'))
        self.gh.command(100, '/devloop grant-round ' + REASON, login=COORDINATOR)
        self.assertEqual(self.tick(d), [])
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.gh.command(100, '/devloop grant-round ' + REASON, login='brushtyler')
        self.assertEqual(self.tick(d), [('supervise', 100)])
        decision = self.decisions(100)[-1]
        self.assertEqual((decision['by'], decision['outcome'], decision['granted']),
                         ('brushtyler', 'granted', 1))
        self.assertNotIn('role', decision)
        self.assertEqual(self.gh.labels[100], {REVIEW})


class PreflightDecisionTests(Case):
    """``accept-defaults`` and ``decide`` on the gaps of a readiness check: ignored."""

    def test_they_are_ignored(self):
        for cfg, label in ((PREFLIGHT_AUTO, SUPER),
                           (dataclasses.replace(STRICT, preflight=PREFLIGHT_AUTO.preflight),
                            HUMAN)):
            for text in ('/devloop accept-defaults', '/devloop decide Formato: YAML.'):
                with self.subTest(label=label, command=text):
                    d = self.make(coordinated(cfg),
                                  checked(False, [gap('default_available', 'JSON')]),
                                  has_pr=False)
                    self.assertEqual(self.tick(d), [('preflight', 7)])
                    self.assertEqual(self.gh.labels[7], {READY, label})
                    self.gh.command(7, text, login=COORDINATOR)
                    self.assertEqual(self.tick(d), [])
                    self.assertEqual(self.decisions(7), [])
                    self.assertEqual(self.gh.labels[7], {READY, label})


class CapacityTests(CapacityCase):
    """``/devloop capacity`` on ``[report] issue``: ignored, and a grant it got before #964 is
    no longer applied."""

    def test_its_command_is_ignored(self):
        d = self.make(coordinated(CAPACITY_ON))
        self.command('/devloop capacity max_open_prs 4 6h ' + CAPACITY_REASON, login=COORDINATOR)
        self.assertEqual(self.planned(d).max_open_prs, 2)
        self.assertEqual(self.decisions(), [])
        self.assertEqual(d.ledger.journal.grants(), [])

    def test_an_earlier_grant_of_the_coordinator_is_not_applied(self):
        grant = {'command': 'capacity', 'outcome': 'granted', 'setting': 'max_open_prs',
                 'value': 4, 'until': '2026-11-19T15:30:00Z', 'by': COORDINATOR,
                 'reason': 'x'}
        logs = []
        for cfg in (CAPACITY_ON, coordinated(CAPACITY_ON)):
            with self.subTest(coordinated=cfg.coordinator is not None):
                self.assertEqual(capacity_limits(cfg, [(dict(grant, role='coordinator'),
                                                        WRITTEN)], NOW, logs.append), {})
        self.assertIn('not applied', logs[-1])
        # The same grant without the role is the supervisor's: in force.
        self.assertEqual(capacity_limits(CAPACITY_ON, [(grant, WRITTEN)], NOW,
                                         logs.append)['max_open_prs']['value'], 4)


class RereviewTests(unittest.TestCase):
    """``rereview`` after a verdict: never a new round."""

    def thread(self, login, body):
        reviewer = markdown.header(REV_NAME, '9.9', 'm', 'high')
        return [{'author': {'login': 'brushtyler'},
                 'body': markdown.render_review(norm(raw_review('needs_operator',
                                                                human='manca una issue')),
                                                reviewer)},
                {'author': {'login': login}, 'body': body}]

    def make(self, cfg, comments):
        self.gh = SnapshotGH(comments)
        self.gh.labels[100] = {'agent:review'}
        self.runner = FakeRunner(raw_review())
        return Dispatcher(cfg, self.gh, fix_tests.FakeWS(), self.runner, log=lambda m: None)

    def test_it_is_ignored(self):
        for cfg in (CFG, declared(CFG), coordinated(CFG)):
            for body in ('/devloop rereview', header() + '/devloop rereview Aperta la #999.'):
                with self.subTest(coordinated=cfg.coordinator is not None, body=body):
                    d = self.make(cfg, self.thread(COORDINATOR, body))
                    snap = d.snapshot()
                    self.assertFalse(snap.prs[0].rereview)
                    self.assertEqual([a.kind for a in plan(snap, cfg)], ['apply_review'])


class RecheckTests(recheck_tests.Case):
    """``recheck`` is ignored; the resume with ``agent:ready`` added again is a label (#528),
    outside the perimeter of the commands."""

    def test_the_coordinators_recheck_is_ignored(self):
        for cfg in (coordinated(recheck_tests.CFG), declared(recheck_tests.CFG)):
            with self.subTest(coordinated=cfg.coordinator is not None):
                d = self.make(cfg=cfg)
                self.blocked(d, gap())
                self.gh.say(7, COORDINATOR, header() + '/devloop recheck')
                self.assertEqual(self.planned(d, cfg), [])

    def test_the_coordinators_agent_ready_resumes_the_issue(self):
        cfg = coordinated(recheck_tests.CFG)
        d = self.make(cfg=cfg)
        self.blocked(d, gap())
        self.gh.relabel(COORDINATOR)
        self.assertEqual(self.planned(d, cfg), [('preflight', 7)])
        self.runner.outputs.append(checked(True))
        self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        self.assertEqual(self.planned(d, cfg), [('implement', 7)])

    def test_off_its_agent_ready_is_ignored(self):
        cfg = declared(recheck_tests.CFG)
        d = self.make(cfg=cfg)
        self.blocked(d, gap())
        self.gh.relabel(COORDINATOR)
        self.assertEqual(self.planned(d, cfg), [])

    def test_only_agent_ready_and_priority_and_only_on_issues_of_trusted_authors(self):
        d = self.make(cfg=coordinated(recheck_tests.CFG))
        # agent:ready and, since #595, the priority labels.
        self.assertIn(COORDINATOR, d._admitters('brushtyler', coordinator=True))
        # Its dependency and implementer labels never count.
        self.assertNotIn(COORDINATOR, d._admitters('brushtyler'))
        # Never on an issue of an untrusted author.
        self.assertNotIn(COORDINATOR, d._admitters('stranger', coordinator=True))


class FixTests(fix_tests.Case):
    def test_the_coordinators_fix_is_ignored(self):
        for cfg in (coordinated(CFG), declared(CFG)):
            with self.subTest(coordinated=cfg.coordinator is not None):
                d = self.make(cfg=cfg)
                self.gh.say(COORDINATOR, header() + f'\n/devloop fix {fix_tests.REQUEST}')
                self.assertEqual([a.kind for a in self.planned(d)], ['review'])
                self.assertTrue(self.ignored('neither the supervisor nor a trusted user'))


class HoldTests(merge_tests.Case):
    def test_the_coordinators_hold_is_ignored(self):
        for cfg in (coordinated(merge_tests.AUTO), declared(merge_tests.AUTO)):
            with self.subTest(coordinated=cfg.coordinator is not None):
                d = self.make(cfg)
                self.gh.say(COORDINATOR, header() + '/devloop hold fermo tutto')
                self.assertEqual([a.kind for a in d.tick()], ['merge'])


class ReservedTests(unittest.TestCase):
    """The commands reserved to the operator outside an escalation, and the commands not
    listed that only trusted users write: never the coordinator's."""

    def make(self, cfg=None):
        self.logs = []
        self.gh = SnapshotGH([])
        return Dispatcher(cfg or coordinated(CFG), self.gh, fix_tests.FakeWS(), FakeRunner(),
                          log=self.logs.append)

    def comment(self, body, ident=5001, login=COORDINATOR, **extra):
        return dict({'id': ident, 'author': {'login': login}, 'body': body}, **extra)

    def logged(self, text):
        return any(text in line and COORDINATOR in line for line in self.logs)

    def test_approve(self):
        d = self.make()
        approve = self.comment('/devloop approve Approvo la modifica della regola.',
                               created_at='2026-11-22T10:00:00Z',
                               updated_at='2026-11-22T10:00:00Z')
        history = {'complete': True, 'labeled': [], 'last_edited_at': None, 'renamed': []}
        self.assertEqual(d._issue_decisions([approve], history), [])
        ((refused, why),) = d._refused_approvals([approve])
        self.assertEqual(refused['id'], 5001)
        self.assertIn('un\'app', why)

    def test_capacity_and_merge_budget_on_the_summary_issue(self):
        d = self.make()
        comments = [self.comment(header() + '/devloop capacity max_open_prs 3 2h motivo'),
                    self.comment(header() + '/devloop merge-budget 3 motivo', ident=5002)]
        self.assertEqual(d._capacity_commands(316, comments), 0)
        self.assertEqual(self.gh.comments, [])
        self.assertTrue(self.logged('ignored `/devloop capacity`'))
        self.assertTrue(self.logged('ignored `/devloop merge-budget`'))

    def test_reconcile(self):
        d = self.make()
        journal = mock.Mock()
        journal.handled.return_value = False
        d.ledger = mock.Mock(journal=journal)
        d._reconcile_comment(7, self.comment('/devloop reconcile t1 failed\nNota.'), False)
        journal.reconcile.assert_not_called()
        journal.refuse.assert_not_called()
        self.assertTrue(self.logged('ignored `/devloop reconcile`'))

    def test_trusted_users_and_the_keys_of_trust(self):
        # The coordinator is never a trusted user: a bot in trusted_users stops devloop, and
        # its table changes no key of trust.
        data = dict(with_coordinator(), trusted_users=['brushtyler', COORDINATOR])
        with self.assertRaisesRegex(ConfigError, 'bots and apps cannot approve'):
            config.parse_config(data)
        cfg = config.parse_config(with_coordinator())
        self.assertEqual(cfg.trusted_users, CFG.trusted_users)
        self.assertEqual(cfg.review_policy, config.parse_config(DATA).review_policy)
        d = self.make(cfg)
        # One of devloop's apps since #595, never a trusted user: its approve stays refused
        # (test_approve).
        self.assertNotIn(COORDINATOR, d.cfg.trusted_users)

    def test_finding_no_operator_closure_and_veto_not_listed(self):
        d = self.make()
        # Its finding is never an operator's closure read in review: since #965 (its closure
        # removed, ADR 0013, point 1) it is anyone else's, ignored and logged.
        body = '/devloop finding 1/codex/F1 resolved corretto'
        self.assertEqual(d._finding_commands(pr(), [self.comment(body)],
                                             finding_state([], [])), [])
        self.assertTrue(self.logged('the author is not a trusted user'))
        self.assertEqual(d._veto_commands([self.comment('/devloop veto motivo')], 7), [])
        self.assertTrue(self.logged('ignored `/devloop veto`'))


class ReportTests(unittest.TestCase):
    """The daily summary (#316) no longer lists the reserved merges of the coordinator (#529):
    its records written before #964, with ``role: coordinator``, are not delegated merges
    either, while those of the supervisor stay."""

    def test_the_old_merges_of_the_coordinator_are_not_listed(self):
        from devloop import report
        from test_devloop_report import CFG as RCFG, DISPATCHER, ReportGH, TRUST
        gh = ReportGH()
        day = '2026-11-22'
        merged, refused, delegated = '1' * 40, '2' * 40, '3' * 40
        supervisor = 'agy-agent[bot]'

        def record(number, at, **fields):
            gh.add(number, DISPATCHER, markdown.render_supervision(
                dict({'comment': 1}, **fields), 'testo'), at)

        record(100, f'{day}T09:00:00Z', command='merge', by=COORDINATOR, role='coordinator',
               outcome='merged', reason=f'{merged} La regola di fiducia, approvata.',
               head=merged, daily=1, daily_cap=10, daily_left=9)
        record(101, f'{day}T10:00:00Z', command='merge', by=COORDINATOR, role='coordinator',
               outcome='refused', reason=f'{refused} altro')
        record(102, f'{day}T11:00:00Z', command='merge', by=supervisor, outcome='merged',
               reason=f'{delegated} delega', head=delegated, daily=1, daily_cap=5,
               daily_left=4)
        when = report.parse_day(day)
        s = report.Records(gh, TRUST, when, when, RCFG.agents, 'Italian').summary(when)
        self.assertFalse(hasattr(s, 'coordinator'))
        self.assertEqual(s.delegated, [
            ('11:00', 102, 'merge', supervisor, f'{delegated} delega', 'mergiata',
             'giorno: 1 di 5')])
        text = report.render_text(s)
        self.assertIn('### Merge delegati al supervisore', text)
        self.assertIn(f'| 11:00 | #102 | `merge` | `{supervisor}` | {delegated} delega '
                      '| mergiata | giorno: 1 di 5 |', text)
        self.assertNotIn('Merge riservati del coordinatore', text)
        for sha in (merged, refused):
            self.assertNotIn(sha, text)
        self.assertNotIn(COORDINATOR, text)
        # In English as well.
        english = report.Records(gh, TRUST, when, when, RCFG.agents).summary(when)
        self.assertNotIn('Reserved merges of the coordinator', report.render_text(english))
        self.assertEqual([row[1] for row in english.delegated], [102])


class DocsTests(unittest.TestCase):
    def test_the_docs_describe_the_perimeter_removed(self):
        base = Path(__file__).resolve().parents[1] / 'docs' / 'devloop'
        guide = ' '.join((base / 'guide.md').read_text(encoding='utf-8').split())
        reference = ' '.join((base / 'reference.md').read_text(encoding='utf-8').split())
        for text in (guide, reference):
            with self.subTest(text=text[:20]):
                self.assertIn('#964', text)
                self.assertNotIn('MAX_COORDINATOR_MERGES', text)
                self.assertNotIn('MAX_COORDINATOR_OPERATOR_ROUNDS', text)
                self.assertNotIn('max_merges_per_day` of the coordinator', text)


if __name__ == '__main__':
    unittest.main()
