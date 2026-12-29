"""devloop: ``devloop status --json``, schema v1, and the escalation classes as a contract (#956,
ADR 0013, «Interfaccia stabile»). Every test is offline: fixtures in memory, no credentials."""

import dataclasses
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import doc_contracts as docs
from devloop import (activity, agentdefault, agentlabels, budget, integrity, markdown, measures,
                     pin, review, statusjson, tracking, unavailability)
from devloop.config import (LEGACY_NEEDS_OPERATOR, BudgetPolicy, ConfigError, DirectionPolicy,
                            NotifyPolicy, RunPolicy)
from devloop.dispatcher import Dispatcher
from devloop.github import GitHubError
from devloop.journal import JournalError, TurnJournal
from devloop.planning import Action, PullRequest
from devloop.supervision import CONTROL_PLANE_CLASSES, CRITICAL, NON_CRITICAL, critical
from devloop.agentdefault import Store
from devloop.choice import IMPLEMENTER, REVIEWERS, RUNTIME
from devloop.planning import Snapshot
from helpers.devloop_fakes import META, SHA1
from test_devloop import CFG, FakeRunner, FakeWS, pr, ready
from test_devloop_agent_choice import TRUSTED
from test_devloop_agent_default import CFG as DEFAULT_CFG
from test_devloop_agent_default import REPORT, DefaultGH
from test_devloop_agent_default import dispatcher as default_dispatcher
from test_devloop_agent_labels import without
from test_devloop_implementer_app import RoleIdentities
from test_devloop_pr_implementer import CFG as IMPL_CFG
from test_devloop_pr_implementer import make as impl_dispatcher
from test_devloop_pr_implementer import the_pr as impl_pr
from test_devloop_priority import QueueGH, added, at
from test_devloop_reviewer_choice import AGY, CODEX, IMPL, PRGH, round_record, the_pr
from test_devloop_reviewer_choice import CFG as PR_CFG
from test_devloop_reviewer_choice import make as pr_dispatcher

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / 'docs' / 'devloop' / 'guide.md'
REFERENCE = ROOT / 'docs' / 'devloop' / 'reference.md'
READY, OPERATOR, SUPERVISOR = 'agent:ready', 'agent:needs-operator', 'agent:needs-supervisor'
NOW = 1796817600  # 2026-12-09T12:00:00Z
# The type of each key of the object: the values a reader may find, ``None`` among them where
# devloop may have none.
# ``V1_TYPES``: the keys of v1 as #956 published them, which a reader of v1 relies on (#998:
# never removed nor changed in type); ``PARITY_TYPES``: those #998 added.
V1_TYPES = {'schema_version': int, 'generated_at': str, 'project': dict, 'activity': dict,
            'prs': list, 'issues': list, 'queue': list, 'escalations': list, 'capacity': dict,
            'next': list, 'diagnostics': list}
PARITY_TYPES = {'pin': dict, 'unavailable_models': list, 'measures': list, 'budget': dict}
# Those #1002 added: the runtime defaults and the choices of the agents.
CHOICE_TYPES = {'runtime_defaults': dict, 'choices': dict}
# Those #1005 added: the direction, the notices and the tracking issues.
NOTICE_TYPES = {'direction': dict, 'notify': dict, 'tracking': dict}
# Those #1012 added: the admitted commands and the transition of the operator label; the open
# findings of integrity are a key added to each PR (``PR_ADDED_KEYS``).
FINAL_TYPES = {'commands': dict, 'label_transition': dict}
# Those #1090 added: the quota groups remembered unavailable (ADR 0010, Q10-1).
QUOTA_GROUP_TYPES = {'unavailable_quota_groups': list}
TOP_TYPES = {**V1_TYPES, **PARITY_TYPES, **CHOICE_TYPES, **NOTICE_TYPES, **FINAL_TYPES,
             **QUOTA_GROUP_TYPES}
COMMANDS_KEYS = {'test_cmd', 'module_test_cmd', 'turns'}
TURN_KEYS = {'agent', 'mode', 'key', 'test_cmd', 'module_test_cmd'}
TRANSITION_KEYS = {'old', 'new', 'old_exists', 'new_exists', 'state'}
INTEGRITY_KEYS = {'key', 'rule', 'file', 'line'}
PR_ADDED_KEYS = {'integrity_findings'}
DIRECTION_KEYS = {'issue', 'in_force', 'ignored'}
IN_FORCE_KEYS = {'author', 'created_at', 'edited_at', 'url'}
IGNORED_KEYS = {'author', 'created_at', 'url'}
NOTIFY_KEYS = {'backend', 'interval', 'operator_mentions'}
TRACKING_KEYS = {'label', 'label_exists', 'issues', 'not_configured'}
TRACKING_ISSUE_KEYS = {'number', 'keys', 'labelled'}
RUNTIME_DEFAULTS_KEYS = {'enabled', 'implementer', 'reviewers'}
DEFAULT_KEYS = {'keys', 'scope', 'state', 'cause', 'cause_text', 'by', 'at', 'issue', 'reason',
                'replaces'}
CHOICES_KEYS = {'issues', 'prs', 'others', 'missing_labels'}
ISSUE_CHOICE_KEYS = {'number', 'implementer', 'problem', 'reviewers', 'pending_reviewers',
                     'labels', 'unconfigured'}
PR_CHOICE_KEYS = {'number', 'issue', 'implementer', 'marker_implementer', 'implementer_changes',
                  'latest_round', 'reviewers', 'pending_reviewers', 'labels', 'unconfigured'}
REVIEWER_SET_KEYS = {'keys', 'source', 'scope', 'target', 'number'}
LABEL_KEYS = {'label', 'role', 'state'}
UNCONFIGURED_KEYS = {'implementer', 'reviewers'}
PIN_KEYS = {'behind', 'failed', 'held'}
BEHIND_KEYS = {'copy', 'commit', 'base_commit', 'ancestor', 'changed_files'}
FAILED_KEYS = {'sha', 'ref', 'reason', 'step', 'at'}
HELD_KEYS = {'pr', 'issue', 'head', 'merge', 'outside', 'uncertain', 'alerted', 'step'}
UNAVAILABLE_KEYS = {'agent', 'model', 'since', 'until', 'reason'}
UNAVAILABLE_GROUP_KEYS = {'group', 'since', 'until', 'reason'}
MEASURE_KEYS = {'key', 'family', 'what', 'since', 'by', 'reason', 'until', 'until_at', 'past',
                'condition', 'value', 'default', 'undo', 'registered', 'in_force'}
CONDITION_KEYS = {'kind', 'number', 'state', 'note'}
BUDGET_KEYS = {'enabled', 'stories', 'no_story'}
STORY_KEYS = {'story', 'issue', 'at', 'turns', 'roles', 'phases', 'usd', 'time', 'extension'}
ACTION_KEYS = {'state', 'kind', 'number', 'agent', 'fallback_model', 'started_at',
               'stalled_since', 'stalled_command'}
ESCALATION_KEYS = {'item', 'number', 'to', 'class', 'critical', 'known_class', 'technical',
                   'origin_class', 'record', 'event', 'step', 'resume', 'head'}
QUEUE_KEYS = {'position', 'number', 'title', 'priority', 'ready_at', 'labeled_by', 'blocked_by',
              'blocks', 'cycle', 'dropped', 'orphans'}
PR_KEYS = {'number', 'issue', 'title', 'head_sha', 'labels', 'rounds', 'ci', 'merge_state',
           'parked'}


def escalated(cls, **retry):
    """The comment of an escalation to the operator of class ``cls``, as the dispatcher writes
    it, with ``retry`` its recorded step, key and resume label."""
    return markdown.render_escalation('Reason.', cls=cls, retry=retry or None)


class StatusCase(unittest.TestCase):
    def make(self, queue=None, comments=(), cfg=CFG):
        self.gh = QueueGH(queue or {})
        self.gh.comments.extend(comments)
        self.logs = []
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        return Dispatcher(cfg, self.gh, FakeWS(), FakeRunner(), log=self.logs.append)

    def collect(self, d, alive=lambda pid: True, held=lambda path: True):
        data = statusjson.collect(CFG, self.state, d, now=NOW, alive=alive, held=held)
        # What a reader gets: the object survives JSON unchanged.
        self.assertEqual(json.loads(json.dumps(data)), data)
        return data


class SchemaTests(StatusCase):
    def test_every_key_is_present_with_empty_lists_and_nulls_on_an_idle_project(self):
        data = self.collect(self.make())
        self.assertEqual(tuple(data), statusjson.KEYS)
        self.assertEqual({k: type(v) for k, v in data.items()}, TOP_TYPES)
        self.assertEqual(data['schema_version'], 1)
        self.assertIs(type(data['schema_version']), int)  # numeric, never a string
        self.assertEqual(data['generated_at'], '2026-12-09T12:00:00Z')
        self.assertEqual(data['project'], {'repo': CFG.repo, 'base_branch': CFG.base_branch,
                                           'merge_mode': CFG.merge.mode,
                                           'language': CFG.language})
        self.assertEqual(data['activity'], {'actions': [], 'restart': None})
        for key in ('prs', 'issues', 'queue', 'escalations', 'next', 'diagnostics'):
            self.assertEqual(data[key], [], key)
        self.assertEqual(data['capacity'], {'open_prs': 0, 'max_open_prs': CFG.max_open_prs,
                                            'parked_prs': 0,
                                            'max_parked_prs': CFG.max_parked_prs,
                                            'held_prs': 0})
        # #998: nothing to show is null and empty lists, never a missing key.
        self.assertEqual(data['pin'], {'behind': None, 'failed': None, 'held': []})
        self.assertEqual(data['unavailable_models'], [])
        self.assertEqual(data['measures'], [])
        self.assertEqual(data['budget'], {'enabled': False, 'stories': [], 'no_story': []})
        # #1002: no runtime default, no choice; only the labels of the admitted agents, which
        # the fake repository lacks.
        self.assertEqual(data['runtime_defaults'], {'enabled': bool(CFG.report.issue),
                                                    'implementer': None, 'reviewers': None})
        self.assertEqual(data['choices'], {'issues': [], 'prs': [], 'others': [],
                                           'missing_labels': list(agentlabels.admitted_labels(
                                               CFG))})
        # #1005: no direction, no channel, nobody mentioned, no tracking issue and no label.
        self.assertEqual(data['direction'], {'issue': None, 'in_force': None, 'ignored': []})
        self.assertEqual(data['notify'], {'backend': None, 'interval': None,
                                          'operator_mentions': []})
        self.assertEqual(data['tracking'], {'label': tracking.TRACKING_ACTIVE,
                                            'label_exists': False, 'issues': [],
                                            'not_configured': []})
        # #1012: the test commands of the configuration with the turns of each agent, and only
        # the current name of the operator label (the old one is gone).
        self.assertEqual(set(data['commands']), COMMANDS_KEYS)
        self.assertEqual((data['commands']['test_cmd'], data['commands']['module_test_cmd']),
                         (CFG.test_cmd, CFG.prompts.module_test_cmd))
        self.assertEqual([(t['agent'], t['mode']) for t in data['commands']['turns']],
                         [('claude', 'write'), ('codex', 'review'), ('agy', 'review')])
        self.assertEqual(data['label_transition'], {
            'old': LEGACY_NEEDS_OPERATOR, 'new': OPERATOR, 'old_exists': False,
            'new_exists': False, 'state': None})
        # #1090: no quota group remembered unavailable.
        self.assertEqual(data['unavailable_quota_groups'], [])

    def test_the_queue_and_the_next_actions(self):
        d = self.make({1: ({READY}, [added(READY, 2)]), 2: ({READY}, [added(READY, 1)])})
        data = self.collect(d)
        self.assertEqual([q['number'] for q in data['queue']], [2, 1])  # oldest first
        first = data['queue'][0]
        self.assertEqual(set(first), QUEUE_KEYS)
        self.assertEqual(first, {'position': 1, 'number': 2, 'title': 'Issue 2',
                                 'priority': 'normal', 'ready_at': at(1),
                                 'labeled_by': 'brushtyler', 'blocked_by': [], 'blocks': [],
                                 'cycle': [], 'dropped': [], 'orphans': []})
        self.assertEqual(data['next'][0], {'kind': 'implement', 'number': 2, 'reason': None})
        self.assertEqual(data['escalations'], [])

    def test_an_escalation_to_the_operator_with_its_class_and_recorded_resumption(self):
        key = {'step': 'implement', 'base': 'b' * 40}
        d = self.make({3: ({OPERATOR}, [])},
                      [(3, escalated('tool_failure', step='implement', key=key))])
        [entry] = self.collect(d)['escalations']
        self.assertEqual(set(entry), ESCALATION_KEYS)
        self.assertEqual(entry, {
            'item': 'issue', 'number': 3, 'to': 'operator', 'class': 'tool_failure',
            'critical': False, 'known_class': True, 'technical': True, 'origin_class': None,
            'record': 'notice', 'event': 'escalation', 'step': 'implement', 'resume': None,
            'head': None})

    def test_an_escalation_to_the_supervisor_records_the_label_it_resumes_from(self):
        supervised = {'step': 'fix', 'key': {'step': 'fix', 'head': SHA1},
                      'resume': 'agent:changes'}
        body = markdown.render_escalation('Reason.', cls='sync_failed', supervised=supervised)
        d = self.make({4: ({SUPERVISOR, READY}, [added(READY, 1)])}, [(4, body)])
        [entry] = self.collect(d)['escalations']
        self.assertEqual((entry['to'], entry['class'], entry['step'], entry['resume'],
                          entry['head'], entry['critical']),
                         ('supervisor', 'sync_failed', 'fix', 'agent:changes', SHA1, False))

    def test_an_unknown_class_or_none_is_critical_and_null(self):
        d = self.make({5: ({OPERATOR}, []), 6: ({OPERATOR}, [])},
                      [(5, escalated('invented_class'))])
        found = {e['number']: e for e in self.collect(d)['escalations']}
        self.assertEqual((found[5]['class'], found[5]['critical'], found[5]['known_class']),
                         ('invented_class', True, False))
        # No record put #6 there (the label added by hand): every field of it is null.
        self.assertEqual({k: found[6][k] for k in ('class', 'record', 'event', 'step', 'resume',
                                                   'head', 'origin_class')},
                         dict.fromkeys(('class', 'record', 'event', 'step', 'resume', 'head',
                                        'origin_class')))
        self.assertTrue(found[6]['critical'])

    def broken(self, read, *numbers):
        """``read`` of the fake, failing for ``numbers``: the snapshot reads those threads too."""
        real = getattr(self.gh, read)

        def thread(number, *args, **kwargs):
            if number in numbers:
                raise GitHubError('HTTP 502')
            return real(number, *args, **kwargs)
        return mock.patch.object(self.gh, read, side_effect=thread)

    def test_an_unreadable_thread_is_a_diagnostic_not_a_failure(self):
        # The real snapshot, which reads the thread of the escalation itself (#956).
        d = self.make({7: ({OPERATOR}, []), 1: ({READY}, [added(READY, 1)])})
        with self.broken('issue_comments', 7):
            data = self.collect(d)
        self.assertEqual(data['diagnostics'], [{'code': 'escalation_unreadable',
                                                'message': '#7: HTTP 502'}])
        [entry] = data['escalations']
        self.assertEqual((entry['number'], entry['class'], entry['record'], entry['step']),
                         (7, None, None, None))
        self.assertIn(data['diagnostics'][0]['code'], statusjson.DIAGNOSTIC_CODES)
        # The rest of the status stays, and nothing is planned on #7.
        self.assertEqual([q['number'] for q in data['queue']], [1])
        self.assertEqual([(a['kind'], a['number']) for a in data['next']], [('implement', 1)])

    def test_an_unreadable_thread_of_an_escalated_pr(self):
        # ``status_reviews`` reads the thread of a PR waiting for the operator: its rounds are
        # unknown, null, never 0.
        d = self.make()
        self.gh.open = [{'number': 100, 'title': 't',
                         'body': markdown.publishable('Why.', 'pr', META),
                         'labels': [{'name': OPERATOR}], 'headRefName': 'agent/issue-7',
                         'headRefOid': SHA1, 'author': {'login': 'brushtyler'},
                         'isCrossRepository': False, 'mergeable': 'MERGEABLE',
                         'mergeStateStatus': 'CLEAN'}]
        self.assertEqual(self.collect(d)['prs'][0]['rounds']['counted'], 0)  # readable
        with self.broken('pr_comments', 100):
            data = self.collect(d)
        # The measures read the threads of the open PRs too (#998): their family not read is a
        # diagnostic of its own, as the text logs it.
        self.assertEqual(data['diagnostics'], [
            {'code': 'measures_unreadable',
             'message': 'measures: the holds and the rounds granted on the open PRs cannot be '
                        'read: HTTP 502'},
            {'code': 'escalation_unreadable', 'message': '#100: HTTP 502'}])
        [pr] = data['prs']
        self.assertIsNone(pr['rounds'])
        # #1012: nor its open findings of integrity, null, never an empty list.
        self.assertIsNone(pr['integrity_findings'])
        # #1002: its choice is not deduced from a thread not read; its marker is read.
        [choice] = data['choices']['prs']
        self.assertEqual(choice, dict.fromkeys(statusjson.PR_THREAD_FIELDS)
                         | {'number': 100, 'issue': 7, 'marker_implementer': META['implementer']})
        [entry] = data['escalations']
        self.assertEqual((entry['item'], entry['number'], entry['class'], entry['critical']),
                         ('pr', 100, None, True))
        self.assertIs(d.gh, self.gh)  # the dispatcher reads GitHub as before

    def test_an_unreadable_thread_of_another_item_fails_the_command(self):
        # Only the thread of an escalation may be missing: a ready issue's makes the status
        # fail, as the text one does.
        d = self.make({1: ({READY}, [added(READY, 1)])})
        with self.broken('issue_comments', 1), self.assertRaises(GitHubError):
            statusjson.collect(CFG, self.state, d, now=NOW)
        self.assertIs(d.gh, self.gh)


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, record):
        (self.state / activity.FILE).write_text(json.dumps(record), encoding='utf-8')

    def test_running_stalled_and_interrupted_actions(self):
        base = {'kind': 'review', 'number': 12, 'agent': 'codex', 'prompt': '/p',
                'started_at': '2026-12-09T11:00:00Z', 'pid': 1}
        self.write({'actions': [base, dict(base, number=13, stalled={
            'since': '2026-12-09T11:30:00Z', 'command': None})]})
        part, found = statusjson.activity_section(self.state, alive=lambda pid: True,
                                                  held=lambda path: True)
        self.assertEqual(found, [])
        running, stalled = part['actions']
        self.assertEqual(set(running), ACTION_KEYS)
        self.assertEqual(running, {'state': 'running', 'kind': 'review', 'number': 12,
                                   'agent': 'codex', 'fallback_model': None,
                                   'started_at': '2026-12-09T11:00:00Z', 'stalled_since': None,
                                   'stalled_command': None})
        self.assertEqual((stalled['state'], stalled['stalled_since'], stalled['stalled_command']),
                         ('stalled', '2026-12-09T11:30:00Z', None))
        part, _ = statusjson.activity_section(self.state, alive=lambda pid: False,
                                              held=lambda path: True)
        self.assertEqual([a['state'] for a in part['actions']], ['interrupted'] * 2)
        self.assertIsNone(part['restart'])

    def test_an_unreadable_record_is_a_diagnostic(self):
        (self.state / activity.FILE).write_text('{', encoding='utf-8')
        part, found = statusjson.activity_section(self.state)
        self.assertEqual(part, {'actions': [], 'restart': None})
        self.assertEqual([f['code'] for f in found], ['activity_unreadable'])

    def test_a_pending_restart(self):
        self.write({'kind': 'fix', 'number': 9, 'pid': 1, 'started_at': None})
        (self.state / activity.RESTART).write_text(json.dumps(
            {'sha': 'c' * 40, 'since': '2026-12-09T11:00:00Z', 'pid': 1}), encoding='utf-8')
        part, _ = statusjson.activity_section(self.state, alive=lambda pid: True,
                                              held=lambda path: True)
        self.assertEqual(part['restart'], {'sha': 'c' * 40, 'since': '2026-12-09T11:00:00Z',
                                           'running': 1})
        self.assertIsNone(part['actions'][0]['started_at'])


class BuildTests(unittest.TestCase):
    """``build`` from a snapshot in memory: the open PRs, an escalated one among them."""

    def test_prs_issues_capacity_and_escalations(self):
        review = PullRequest(100, 7, 'agent/issue-7', SHA1, 'Title', '', {'agent:review'}, META,
                             checks='pending')
        parked = PullRequest(101, 8, 'agent/issue-8', 'd' * 40, 'Other', '',
                             {OPERATOR, 'agent:changes', 'priority:high'}, META)
        snap = SimpleNamespace(prs=[parked, review], working_issues=[9, 7, 9], ready_issues=[])
        entry = statusjson.escalation('pr', 101, parked.labels, CFG, 'notice', {
            'event': 'escalation', 'class': 'round_limit', 'head': 'd' * 40,
            'resume': 'agent:changes'})
        data = statusjson.build(CFG, snap, {}, CFG, [Action('review', 100)],
                                {'actions': [], 'restart': None}, [entry], [], NOW)
        self.assertEqual([p['number'] for p in data['prs']], [100, 101])
        first, second = data['prs']
        self.assertEqual(set(first), PR_KEYS | PR_ADDED_KEYS)
        self.assertEqual(first, {'number': 100, 'issue': 7, 'title': 'Title', 'head_sha': SHA1,
                                 'labels': ['agent:review'],
                                 'rounds': {'counted': 0, 'limit': CFG.max_review_rounds,
                                            'granted': 0, 'not_counted': 0},
                                 'ci': 'pending', 'merge_state': 'clean', 'parked': False,
                                 'integrity_findings': []})
        self.assertEqual((second['labels'], second['parked']),
                         (['agent:changes', OPERATOR], True))  # only the agent:* labels
        self.assertEqual(data['issues'], [{'number': 7, 'state': 'working'},
                                          {'number': 9, 'state': 'working'}])
        self.assertEqual(data['capacity']['open_prs'], 1)
        self.assertEqual(data['capacity']['parked_prs'], 1)
        self.assertEqual(data['capacity']['held_prs'], 0)
        self.assertEqual(data['next'], [{'kind': 'review', 'number': 100, 'reason': None}])
        self.assertEqual((data['escalations'][0]['class'], data['escalations'][0]['critical'],
                          data['escalations'][0]['technical'], data['escalations'][0]['head'],
                          data['escalations'][0]['resume']),
                         ('round_limit', True, False, 'd' * 40, 'agent:changes'))

    def test_the_prs_in_full_hold_are_counted_apart(self):
        # #1166: a PR in agent:merge-hold takes neither limit; one also waiting for the
        # operator stays parked.
        held = PullRequest(100, 7, 'agent/issue-7', SHA1, 'Held', '',
                           {'agent:review', 'agent:merge-hold'}, META)
        parked = PullRequest(101, 8, 'agent/issue-8', 'd' * 40, 'Other', '',
                             {OPERATOR, 'agent:merge-hold'}, META)
        snap = SimpleNamespace(prs=[held, parked], working_issues=[], ready_issues=[])
        data = statusjson.build(CFG, snap, {}, CFG, [], {'actions': [], 'restart': None}, [], [],
                                NOW)
        self.assertEqual(data['capacity'], {'open_prs': 0, 'max_open_prs': CFG.max_open_prs,
                                            'parked_prs': 1,
                                            'max_parked_prs': CFG.max_parked_prs,
                                            'held_prs': 1})


class CliTests(StatusCase):
    def run_cli(self, d=None, build_error=None):
        import devloop.__main__ as cli
        out, err = io.StringIO(), io.StringIO()
        real = statusjson.collect

        def noisy(*args, **kwargs):
            cli.log('a line of the log')  # what the dispatcher prints while it reads
            print('a print of the dispatcher')
            return real(*args, **kwargs)

        build = (mock.patch.object(cli, 'build', side_effect=build_error) if build_error
                 else mock.patch.object(cli, 'build', return_value=(CFG, self.state, d)))
        code = None
        with build, mock.patch.object(statusjson, 'collect', side_effect=noisy), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main(['status', '--json'])
            except SystemExit as exc:
                code = exc.code
        return out.getvalue(), err.getvalue(), code

    def test_one_object_on_stdout_and_the_diagnostics_on_stderr(self):
        out, err, code = self.run_cli(self.make({1: ({READY}, [added(READY, 1)])}))
        self.assertIsNone(code)
        self.assertTrue(out.endswith('\n'))
        self.assertEqual(out.count('\n'), 1, out)  # one line, one object
        data = json.loads(out)
        self.assertIsInstance(data, dict)
        self.assertEqual(data['schema_version'], statusjson.SCHEMA_VERSION)
        self.assertEqual([q['number'] for q in data['queue']], [1])
        self.assertIn('a line of the log', err)
        self.assertIn('a print of the dispatcher', err)
        self.assertNotIn('a line of the log', out)

    def test_a_diagnostic_is_in_the_object_and_on_stderr(self):
        d = self.make()
        (self.state / activity.FILE).write_text('{', encoding='utf-8')
        out, err, code = self.run_cli(d)
        self.assertIsNone(code)
        self.assertEqual(out.count('\n'), 1, out)
        [found] = json.loads(out)['diagnostics']
        self.assertEqual(found['code'], 'activity_unreadable')
        self.assertIn(f'devloop: status --json: activity_unreadable: {found["message"]}', err)

    def test_a_failure_writes_nothing_on_stdout(self):
        out, err, code = self.run_cli(build_error=ConfigError('bad key'))
        self.assertEqual(out, '')
        self.assertEqual(code, 'devloop: invalid config: bad key')
        d = self.make()
        with mock.patch.object(d, 'snapshot', side_effect=GitHubError('HTTP 503')):
            out, err, code = self.run_cli(d)
        self.assertEqual(out, '')
        self.assertEqual(code, 'devloop: status --json: HTTP 503')
        self.assertIn('a line of the log', err)

    def test_a_child_process_writes_on_stderr_too(self):
        # The descriptor of stdout goes to stderr while the status is read: a child process
        # (git, gh) that writes on it does not break the one object.
        script = ('import subprocess, sys\n'
                  'from devloop.__main__ import stdout_to_stderr\n'
                  'with stdout_to_stderr():\n'
                  '    print("python")\n'
                  '    subprocess.run([sys.executable, "-c", "print(\'child\')"], check=True)\n'
                  'print("{}")\n')
        done = subprocess.run([sys.executable, '-c', script], cwd=ROOT, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, '{}\n')
        self.assertIn('python', done.stderr)
        self.assertIn('child', done.stderr)

    def test_the_text_status_is_unchanged_without_the_flag(self):
        import devloop.__main__ as cli
        d = self.make({1: ({READY}, [added(READY, 1)])})
        lines = []
        with mock.patch.object(cli, 'build', return_value=(CFG, self.state, d)), \
                mock.patch.object(cli, 'log', lines.append), \
                mock.patch.object(statusjson, 'collect') as collect:
            cli.main(['status'])
        collect.assert_not_called()
        self.assertIn('next: implement #1', lines)


FAR = 4102444800  # 2100-01-01T00:00:00Z: an end still to come for the clock of the text too
# The sections of the text of ``devloop status`` that #998 covers, each with the key of the JSON
# that holds it; a line of one of them is matched by its pattern. #1002 adds those of the
# choices of the agents (``CHOICE_COVERED``), #1005 the remaining diagnostics.
COVERED = (
    ('pin.behind', re.compile(r'pinned copy: (?!not compared)')),
    ('pin.failed', re.compile(r'auto-pin failed')),
    ('pin.held', re.compile(r'  (#\d+|an unknown PR) \(')),
    ('unavailable_models', re.compile(r'\S+ skips model \S+ until ')),
    ('unavailable_quota_groups', re.compile(r'quota group \S+ unavailable until ')),
    ('measures', re.compile(r'measure \S+: ')),
    ('budget.stories', re.compile(r'budget (?!#)\S+ \(radice #')),
    ('budget.no_story', re.compile(r'budget #\d+: ')),
    # The parts that cannot be read: a line of the text, a diagnostic of the JSON.
    ('pin_unreadable', re.compile(r'pinned copy: not compared ')),
    ('measures_unreadable', re.compile(r'measures: ')),
    ('budget_unreadable', re.compile(r'budget: the journal cannot be read')),
)


def _choice_items(data, others=False):
    found = data['choices']['issues'] + data['choices']['prs']
    return found + data['choices']['others'] if others else found


def _diagnostics(code):
    return lambda data: [f for f in data['diagnostics'] if f['code'] == code]


# #1002: the sections of the text on the choices of the agents and their runtime defaults, each
# with its pattern and the elements of the JSON that hold it, a line each.
CHOICE_COVERED = (
    ('runtime_defaults.enabled',
     re.compile(r'runtime defaults: none, scope whole project: the command'),
     lambda data: [] if data['runtime_defaults']['enabled'] else [False]),
    ('runtime_defaults.implementer', re.compile(r'runtime default of the implementer: (?!none,)'),
     lambda data: [e for e in [data['runtime_defaults']['implementer']] if e is not None]),
    ('runtime_defaults.reviewers', re.compile(r'runtime default of the reviewers: (?!none,)'),
     lambda data: [e for e in [data['runtime_defaults']['reviewers']] if e is not None]),
    ('choices.issues', re.compile(r'agents of issue #\d+: '),
     lambda data: data['choices']['issues']),
    ('choices.prs', re.compile(r'agents of PR #\d+ '), lambda data: data['choices']['prs']),
    # The set chosen for the issue or the PR, or carried into the PR's marker.
    ('choices.reviewers', re.compile(r'reviewers of (issue|PR) #\d+: (?!set )'),
     lambda data: [e for e in _choice_items(data) if (e['reviewers'] or {}).get('target')]),
    ('choices.pending_reviewers', re.compile(r'reviewers of (issue|PR) #\d+: set '),
     lambda data: [e for e in _choice_items(data) if e['pending_reviewers']]),
    ('choices.labels',
     re.compile(r'(issue|PR) #\d+: (label (impl|rev):|the agent-choice record)'),
     lambda data: [label for e in _choice_items(data) for label in e['labels'] or ()]),
    ('choices.unconfigured.implementer',
     re.compile(r'(issue|PR) #\d+: its choice names the implementer '),
     lambda data: [e for e in _choice_items(data, others=True)
                   if (e['unconfigured'] or {}).get('implementer')]),
    ('choices.unconfigured.reviewers',
     re.compile(r'(issue|PR) #\d+: its choice names the reviewers '),
     lambda data: [e for e in _choice_items(data, others=True)
                   if (e['unconfigured'] or {}).get('reviewers')]),
    ('choices.missing_labels', re.compile(r'agent labels: missing '),
     lambda data: [data['choices']['missing_labels']] if data['choices']['missing_labels']
     else []),
    # The parts that cannot be read: a line of the text, a diagnostic of the JSON.
    ('runtime_defaults_unreadable', re.compile(r'runtime defaults: \S+ cannot be read '),
     _diagnostics('runtime_defaults_unreadable')),
    ('agent_labels_unreadable', re.compile(r'agent labels: not checked: '),
     _diagnostics('agent_labels_unreadable')),
)


def _tracking_missing(data):
    """The tracking issues of the configuration that lack the label, when the repository has it:
    without the label the text has one line for all of them (``tracking.label_exists``)."""
    part = data['tracking']
    return ([i for i in part['issues'] if i['labelled'] is False] if part['label_exists']
            else [])


# #1005: the sections of the text on the direction, on how the operator is warned and on the
# label of the tracking issues, each with its pattern and the elements of the JSON, a line each.
NOTICE_COVERED = (
    ('direction.in_force', re.compile(r'direction: issue #\d+, comment of '),
     lambda data: [e for e in [data['direction']['in_force']] if e is not None]),
    ('direction.none', re.compile(r'direction: none: '),
     lambda data: [] if data['direction']['in_force'] or _diagnostics('direction_unreadable')(
         data) else [data['direction']]),
    ('direction.ignored', re.compile(r'direction: the comment of '),
     lambda data: data['direction']['ignored']),
    ('notify.backend', re.compile(r'notify: (?!no channel)'),
     lambda data: [data['notify']] if data['notify']['backend'] else []),
    ('notify.none', re.compile(r'notify: no channel '),
     lambda data: [] if data['notify']['backend'] else [data['notify']]),
    ('notify.operator_mentions', re.compile(r'operator mentions: (?!none )'),
     lambda data: [data['notify']['operator_mentions']] if data['notify']['operator_mentions']
     else []),
    ('notify.no_mentions', re.compile(r'operator mentions: none '),
     lambda data: [] if data['notify']['operator_mentions'] else [data['notify']]),
    ('tracking.label_exists', re.compile(r'tracking: the label \S+ does not exist '),
     lambda data: [data['tracking']] if data['tracking']['label_exists'] is False
     and data['tracking']['issues'] else []),
    ('tracking.issues', re.compile(r'tracking: issue #\d+ '), _tracking_missing),
    ('tracking.not_configured', re.compile(r'tracking: #\d+ has the label '),
     lambda data: data['tracking']['not_configured']),
    # The parts that cannot be read: a line of the text, a diagnostic of the JSON.
    ('direction_unreadable', re.compile(r'direction: not read from issue #\d+: '),
     _diagnostics('direction_unreadable')),
    ('tracking_unreadable', re.compile(r'tracking: the label \S+ not checked: '),
     _diagnostics('tracking_unreadable')),
)


def _not_admitted(data):
    """The agents with a test command not admitted in the turns of one of their modes: the text
    has one line for each, with all its modes."""
    return list(dict.fromkeys(t['agent'] for t in data['commands']['turns']
                              if False in (t['test_cmd'], t['module_test_cmd'])))


# #1012: the sections of the text that no part covered before, those of v1 of #956 among them,
# and the lines that head a section, each with its pattern and the elements of the JSON, a line
# each. With ``COVERED``, ``CHOICE_COVERED`` and ``NOTICE_COVERED`` they are every section of
# the text: ``compare`` checks that no line of the text is outside them.
FINAL_COVERED = (
    # v1: the actions, the restart, the PRs, the counters, the queue and the next actions.
    ('activity.none', re.compile(r'no action running$'),
     lambda data: [] if data['activity']['actions'] or _diagnostics('activity_unreadable')(
         data) else [data['activity']]),
    ('activity.actions', re.compile(r'(running|stalled|interrupted): '),
     lambda data: data['activity']['actions']),
    ('activity_unreadable', re.compile(r'current action: '), _diagnostics('activity_unreadable')),
    ('activity.restart', re.compile(r'restart to \S+ pending since '),
     lambda data: [e for e in [data['activity']['restart']] if e is not None]),
    ('prs', re.compile(r'PR #\d+ \(issue #\d+\) \['), lambda data: data['prs']),
    ('capacity', re.compile(r'open PRs: \d+/\d+ in progress'), lambda data: [data['capacity']]),
    ('queue', re.compile(r'ready \d+\. #\d+ '), lambda data: data['queue']),
    ('queue.orphans', re.compile(r'orphan prerequisite: '),
     lambda data: [n for entry in data['queue'] for n in entry['orphans']]),
    ('next', re.compile(r'next: '), lambda data: data['next']),
    # The line that heads the holds of the auto-pin (#998), one for all of them.
    ('pin.held.heading', re.compile(r'auto-pin held: '),
     lambda data: [data['pin']['held']] if data['pin']['held'] else []),
    # The step on the host of each hold, a line of the text for each of its lines.
    ('pin.held.step', re.compile(r'    \S'),
     lambda data: [line for hold in data['pin']['held']
                   for line in (hold['step'] or 'not readable').splitlines()]),
    # The runtime defaults that are not there, with ``[report] issue`` (#1002).
    ('runtime_defaults.none', re.compile(r'runtime default of the (implementer|reviewers): none,'),
     lambda data: [role for role in ('implementer', 'reviewers')
                   if data['runtime_defaults']['enabled']
                   and data['runtime_defaults'][role] is None]),
    # #1012: the admitted commands, the transition of the labels, the findings of integrity.
    ('commands', re.compile(r'agent commands: \S+: '), _not_admitted),
    ('label_transition', re.compile(r'labels: both '),
     lambda data: [data['label_transition']] if data['label_transition']['state'] == 'both'
     else []),
    ('prs.integrity_findings', re.compile(r'  (integrity|integrità) \S+ \['),
     lambda data: [f for entry in data['prs'] for f in entry['integrity_findings'] or ()]),
)
# Every section of the text, its pattern and the elements of the JSON that hold it.
ALL_COVERED = (tuple((name, pattern, lambda data, name=name: json_entries(data, name))
                     for name, pattern in COVERED)
               + CHOICE_COVERED + NOTICE_COVERED + FINAL_COVERED)


def json_entries(data, name):
    """The elements of the JSON ``data`` for the section ``name`` of ``COVERED``."""
    if name in statusjson.DIAGNOSTIC_CODES:
        return [f for f in data['diagnostics'] if f['code'] == name]
    value = data
    for part in name.split('.'):
        value = value[part]
    return value if isinstance(value, list) else [] if value is None else [value]


def v1_reader(test, data):
    """What a reader of the schema v1 of #956 reads, with the types it expects: every key and
    every field it knows is there, with its type, whatever was added (#998)."""
    test.assertEqual(data['schema_version'], 1)
    for key, kind in V1_TYPES.items():
        test.assertIsInstance(data[key], kind, key)
    test.assertEqual(tuple(data)[:len(V1_TYPES)], tuple(V1_TYPES))  # the order of v1, too
    test.assertLessEqual({'repo', 'base_branch', 'merge_mode', 'language'}, set(data['project']))
    test.assertLessEqual({'actions', 'restart'}, set(data['activity']))
    for keys, entries in ((ACTION_KEYS, data['activity']['actions']), (PR_KEYS, data['prs']),
                          (QUEUE_KEYS, data['queue']), (ESCALATION_KEYS, data['escalations']),
                          ({'number', 'state'}, data['issues']),
                          ({'kind', 'number', 'reason'}, data['next']),
                          ({'code', 'message'}, data['diagnostics'])):
        for entry in entries:
            test.assertLessEqual(keys, set(entry))
    test.assertLessEqual({'open_prs', 'max_open_prs', 'parked_prs', 'max_parked_prs', 'held_prs'},
                         set(data['capacity']))


class ParityTests(StatusCase):
    """#998: each information of the sections of the text it covers (the pin, the models
    unavailable, the measures with the raises of a cap, the budget) has its field in the JSON,
    read from the same fixture, offline."""

    def fixture(self, queue=None):
        quota = (('model', 'unmetered_quota'), ('reason', 'the turn caps bound it'))
        reserve = (('model', 'reserve_per_invocation'), ('reason', 'a reserve per turn'),
                   ('metered_usd', 0.25), ('cli_estimate_usd', 0.5))
        policy = BudgetPolicy(enabled=True, turns=10, wall_seconds=86400, metered_usd=1.0,
                              cli_estimate_usd=5.0, role_turns=(('implement', 3), ('review', 3)),
                              phase_turns=(('implementation', 10),),
                              usage=(('claude', reserve), ('codex', quota)))
        delegations = dataclasses.replace(
            CFG.delegations, max_merges_per_day=CFG.delegations.max_merges_per_day + 2,
            max_merges_per_day_until=FAR)
        self.cfg = dataclasses.replace(CFG, budget=policy, delegations=delegations)
        d = self.make(queue if queue is not None
                      else {7: ({'agent:working'}, []), 9: ({'agent:working'}, [])},
                      cfg=self.cfg)
        # The clock of the journal is fixed: the text and the JSON read the budget at the same
        # instant, an hour after the first booking of the story of #7.
        clock = [NOW - 3600]
        journal = TurnJournal(self.state, clock=lambda: clock[0])
        journal.story(CFG.repo, 7, 'h1')
        self.book(journal, policy, 'implement', 'claude', usage=1.5)  # consumed, attested
        self.book(journal, policy, 'review', 'codex', usage=None)  # consumed, not attested
        self.book(journal, policy, 'review', 'claude')  # no outcome: reserved, its dollars too
        clock[0] = NOW
        d.ledger = SimpleNamespace(journal=journal)
        return d

    def book(self, journal, policy, kind, agent, **outcome):
        """A turn of ``kind`` of ``agent`` on #7 booked in the budget; ``usage``, the dollars
        its CLI estimated (None: none), records its outcome, without it the turn has none."""
        candidate = self.cfg.agent(agent)
        turn = journal.intent(7, issue=7, repo=CFG.repo, kind=kind, agent=agent,
                              model=candidate.model, label='l',
                              reserve=lambda j: budget.reserve(policy, j, repo=CFG.repo,
                                                               issue=7, kind=kind,
                                                               agent=candidate))
        if outcome:
            journal.outcome(turn, 'returned', usage={'metered_usd': None,
                                                     'cli_estimate_usd': outcome['usage']})

    def pinner(self, d, drift=None, error=None):
        def read(branch, touches, copy=None):
            if error is not None:
                raise error
            return drift
        d.pinner = pin.AutoPin.__new__(pin.AutoPin)  # only ``drift`` is read: no git
        d.pinner.drift = read

    def populate(self, d):
        self.pinner(d, {'copy': 'copy-1', 'commit': 'a' * 40, 'head': 'b' * 40,
                        'ancestor': True, 'changed': ['devloop/x.py', 'devloop/y.py']})
        pin.record_failed(self.state, 'c' * 40, 'main', 'the smoke test failed', 'import')
        (self.state / pin.HELD).write_text(json.dumps({'steps': [
            {'pr': 42, 'issue': 41, 'head': SHA1, 'merge': 'e' * 40, 'step': 'run the step',
             'at': NOW, 'attempt': 1, 'alerted': True},
            {'pr': 43, 'head': 'f' * 40, 'step': 'another step', 'at': NOW, 'attempt': 1,
             'alerted': False, 'outside': True}]}), encoding='utf-8')
        memory = unavailability.Memory(self.state, clock=lambda: NOW)
        memory.record('codex', 'gpt-x', 'quota exhausted', FAR)
        memory.record_group('agy-gemini', 'RESOURCE_EXHAUSTED', FAR)
        measures.Registry(self.state, clock=lambda: NOW).add(
            'pin-auto', by='operator', reason='a test of the auto-pin', until='2099-01-01',
            what='[pin] auto = false', undo='[pin] auto = true')
        measures.Registry(self.state, clock=lambda: NOW).add(
            'pin-check', by='operator', what='a check by hand', until='pr-merged:#55')
        measures.Registry(self.state, clock=lambda: NOW).add(
            'pin-done', by='operator', what='another check by hand', until='pr-merged:#56')
        # #55 still open, #56 merged: one end not met yet, one met.
        states, read = {55: 'OPEN', 56: 'MERGED'}, d.gh.pr_state
        d.gh.pr_state = lambda number: ({'state': states[number]} if number in states
                                        else read(number))

    def text(self, d):
        import devloop.__main__ as cli
        lines = []
        with mock.patch.object(cli, 'build', return_value=(self.cfg, self.state, d)), \
                mock.patch.object(cli, 'log', lines.append):
            cli.main(['status'])
        return lines

    def compare(self, d):
        """``(sections, data)``: the lines of the text of each section, and the JSON; each
        section has as many lines as the JSON has elements for it (#998: those of ``COVERED``;
        #1002 and #1005: those of the choices, of the direction, of the notices and of the
        tracking issues), and (#1012) no line of the text is outside every section. The
        dispatcher of the text holds no lock: the JSON reads the actions as it does."""
        lines = self.text(d)
        data = statusjson.collect(self.cfg, self.state, d, now=NOW, alive=lambda pid: False,
                                  held=lambda path: False)
        self.assertEqual(json.loads(json.dumps(data)), data)
        sections = {}
        for name, pattern, entries in ALL_COVERED:
            sections[name] = [line for line in lines if pattern.match(line)]
            self.assertEqual(len(sections[name]), len(entries(data)),
                             (name, sections[name], entries(data)))
        # #1012: every line of the text belongs to a section, which has its field in the JSON.
        self.assertEqual([line for line in lines
                          if not any(pattern.match(line) for _, pattern, _ in ALL_COVERED)], [])
        self.lines = lines
        return sections, data

    def test_every_covered_section_of_the_text_has_its_field(self):
        d = self.fixture()
        self.populate(d)
        sections, data = self.compare(d)
        for name in ('pin.behind', 'pin.failed', 'pin.held', 'unavailable_models',
                     'unavailable_quota_groups', 'measures', 'budget.stories', 'budget.no_story'):
            self.assertTrue(sections[name], name)  # the fixture shows every section
        self.assertEqual(data['diagnostics'], [])
        v1_reader(self, data)
        # The pin.
        [line], behind = sections['pin.behind'], data['pin']['behind']
        self.assertEqual(set(behind), BEHIND_KEYS)
        self.assertEqual(behind, {'copy': 'copy-1', 'commit': 'a' * 40, 'base_commit': 'b' * 40,
                                  'ancestor': True,
                                  'changed_files': ['devloop/x.py', 'devloop/y.py']})
        for value in ('copy-1', 'a' * 12, 'b' * 12, 'is behind', 'devloop/x.py', '2 files'):
            self.assertIn(value, line)
        [line], failed = sections['pin.failed'], data['pin']['failed']
        self.assertEqual(set(failed), FAILED_KEYS)
        self.assertEqual((failed['sha'], failed['ref'], failed['reason'], failed['step']),
                         ('c' * 40, 'main', 'the smoke test failed', 'import'))
        for value in (failed['at'], 'main', 'c' * 12, 'the smoke test failed'):
            self.assertIn(value, line)
        first, second = data['pin']['held']
        self.assertEqual(set(first), HELD_KEYS)
        self.assertEqual(first, {'pr': 42, 'issue': 41, 'head': SHA1, 'merge': 'e' * 40,
                                 'outside': False, 'uncertain': False, 'alerted': True,
                                 'step': 'run the step'})
        self.assertEqual((second['merge'], second['outside'], second['alerted'],
                          second['issue']), (None, True, False, None))
        texts = sections['pin.held']
        self.assertIn('#42 (merge eeeeeeeeeeee, alert published)', texts[0])
        self.assertIn('#43 (merge commit not known yet, merged outside devloop, alert not '
                      'published yet', texts[1])
        # The models unavailable.
        [line], [model] = sections['unavailable_models'], data['unavailable_models']
        self.assertEqual(set(model), UNAVAILABLE_KEYS)
        self.assertEqual(line, f'{model["agent"]} skips model {model["model"]} until '
                               f'{model["until"]} (unavailable since {model["since"]}: '
                               f'{model["reason"]})')
        # The quota groups unavailable (#1090).
        [line], [group] = sections['unavailable_quota_groups'], data['unavailable_quota_groups']
        self.assertEqual(set(group), UNAVAILABLE_GROUP_KEYS)
        self.assertEqual(group, {'group': 'agy-gemini', 'since': unavailability.iso(NOW),
                                 'until': unavailability.iso(FAR),
                                 'reason': 'RESOURCE_EXHAUSTED'})
        self.assertEqual(line, f'quota group {group["group"]} unavailable until {group["until"]} '
                               f'(since {group["since"]}: {group["reason"]})')
        # The measures: one by hand, one with an end devloop verifies, the raise of a cap.
        found = {m['key']: m for m in data['measures']}
        self.assertEqual(set(found), {'pin-auto', 'pin-check', 'pin-done',
                                      'raise:max_merges_per_day'})
        for m in data['measures']:
            self.assertEqual(set(m), MEASURE_KEYS)
            [line] = [t for t in sections['measures'] if t.startswith(f'measure {m["key"]}: ')]
            for value in (m['what'], m['undo'], m['until'], m['since'] and m['since'][:16],
                          m['reason'], m['by']):
                if value is not None:
                    self.assertIn(value, line, m['key'])
            if m['since'] is None:
                self.assertIn('since unknown', line)
        raised = found['raise:max_merges_per_day']
        self.assertEqual((raised['family'], raised['value'], raised['default'],
                          raised['until_at'], raised['registered'], raised['in_force']),
                         ('raise', CFG.delegations.max_merges_per_day + 2,
                          CFG.delegations.max_merges_per_day, '2100-01-01T00:00:00Z', False,
                          True))
        manual = found['pin-auto']
        self.assertEqual((manual['family'], manual['reason'], manual['until'], manual['past'],
                          manual['condition'], manual['value'], manual['registered'],
                          manual['in_force']),
                         (None, 'a test of the auto-pin', '2099-01-01', False, None, None,
                          True, None))
        # The ends devloop verifies: the state of each, that of its PR in the fixture, is the
        # one its line shows.
        shown = {'met': ': met: a notice to the operator, nothing is undone)',
                 'waiting': ': not met yet)'}
        for key, number, state in (('pin-check', 55, 'waiting'), ('pin-done', 56, 'met')):
            check = found[key]
            self.assertEqual(set(check['condition']), CONDITION_KEYS)
            self.assertEqual((check['reason'], check['past'], check['condition']),
                             (None, False, {'kind': 'pr-merged', 'number': number,
                                            'state': state, 'note': None}), key)
            [line] = [t for t in sections['measures'] if t.startswith(f'measure {key}: ')]
            self.assertIn(f'#{number}{shown[check["condition"]["state"]]}', line)
        # The budget: the story of #7, and #9 of no story.
        self.assertEqual(set(data['budget']), BUDGET_KEYS)
        self.assertTrue(data['budget']['enabled'])
        [line], [story] = sections['budget.stories'], data['budget']['stories']
        self.assertEqual(set(story), STORY_KEYS)
        # Every value, against the fixture: two turns with an outcome (one with the dollars of
        # its CLI, one without), one booked without outcome, with the reserve of claude; an
        # hour of the day of the story gone.
        self.assertEqual(dict(story, story=None), {
            'story': None, 'issue': 7, 'at': '2026-12-09T12:00:00Z',
            'turns': {'consumed': 2, 'reserved': 1, 'cap': 10, 'available': 7},
            'roles': {'implement': {'consumed': 1, 'reserved': 0, 'cap': 3, 'available': 2},
                      'review': {'consumed': 1, 'reserved': 1, 'cap': 3, 'available': 1}},
            'phases': {'implementation': {'consumed': 2, 'reserved': 1, 'cap': 10,
                                          'available': 7}},
            'usd': {'metered_usd': {'consumed': None, 'unattested': 3, 'uncovered': 1,
                                    'reserved': 0.5, 'cap': 1.0, 'available': None},
                    'cli_estimate_usd': {'consumed': 1.5, 'unattested': 2, 'uncovered': 1,
                                         'reserved': 0.5, 'cap': 5.0, 'available': None}},
            'time': {'started_at': '2026-12-09T11:00:00Z', 'deadline_at': '2026-12-10T11:00:00Z',
                     'cap': 86400, 'consumed': 3600, 'available': 82800},
            'extension': None})
        # And the line of the text says the same, value by value.
        self.assertEqual(line, f'budget {story["story"]} (radice #7, al {story["at"]}): '
                               f'{budget.describe(story, "Italian")}')
        for value in ('`implement` 1 di 3 (consumati 1, prenotati 0, disponibili 2)',
                      '`review` 2 di 3 (consumati 1, prenotati 1, disponibili 1)',
                      '`metered_usd` consumati non attestato (turni senza valore attestato: 3), '
                      'prenotati 0.50 USD, disponibili non attestato di 1.00 USD',
                      '`cli_estimate_usd` consumati almeno 1.50 USD',
                      'tempo trascorso 3600 s di 86400 s, disponibili 82800 s'):
            self.assertIn(value, line)
        self.assertEqual(data['budget']['no_story'], [9])
        self.assertEqual(sections['budget.no_story'],
                         [f'budget #9: {budget.no_story(9, "Italian")}'])

    def test_nothing_to_show_is_null_and_empty_lists(self):
        self.cfg = CFG
        d = self.make()
        self.pinner(d)  # a pinned copy at the head of the branch: nothing to say
        sections, data = self.compare(d)
        self.assertEqual({name: sections[name] for name, _ in COVERED},
                         {name: [] for name, _ in COVERED})
        self.assertEqual(data['pin'], {'behind': None, 'failed': None, 'held': []})
        self.assertEqual((data['unavailable_models'], data['unavailable_quota_groups'],
                          data['measures'], data['diagnostics']), ([], [], [], []))
        self.assertEqual(data['budget'], {'enabled': False, 'stories': [], 'no_story': []})

    def test_only_a_quota_group_unavailable_leaves_unavailable_models_empty(self):
        self.cfg = CFG
        d = self.make()
        self.pinner(d)
        unavailability.Memory(self.state, clock=lambda: NOW).record_group(
            'agy-gemini', 'RESOURCE_EXHAUSTED', FAR)
        sections, data = self.compare(d)
        self.assertEqual(data['unavailable_models'], [])
        self.assertEqual(sections['unavailable_models'], [])
        self.assertEqual(data['unavailable_quota_groups'], [
            {'group': 'agy-gemini', 'since': unavailability.iso(NOW),
             'until': unavailability.iso(FAR), 'reason': 'RESOURCE_EXHAUSTED'}])
        self.assertEqual(sections['unavailable_quota_groups'], [
            f'quota group agy-gemini unavailable until {unavailability.iso(FAR)} '
            f'(since {unavailability.iso(NOW)}: RESOURCE_EXHAUSTED)'])
        v1_reader(self, data)

    def test_the_parts_not_read_are_diagnostics(self):
        d = self.fixture()
        self.pinner(d, error=pin.PinError('git cannot read origin/main'))
        (self.state / measures.REGISTRY).write_text('{', encoding='utf-8')
        d.ledger = SimpleNamespace(journal=mock.Mock(story_of=mock.Mock(
            side_effect=JournalError('the journal is corrupt'))))
        sections, data = self.compare(d)
        self.assertEqual([f['code'] for f in data['diagnostics']],
                         ['pin_unreadable', 'measures_unreadable', 'budget_unreadable'])
        for found in data['diagnostics']:
            [line] = sections[found['code']]
            self.assertEqual(found['message'], line)
        self.assertEqual((data['pin']['behind'], data['measures'], data['budget']['stories']),
                         (None, [], []))
        v1_reader(self, data)


class ChoiceParityTests(StatusCase):
    """#1002: each information of the sections of the text on the choices of the agents (the
    runtime defaults, the implementer and the reviewers of each ready issue and open PR, the
    labels that do not show the records, the agents no longer admitted, the labels the
    repository lacks) has its field in the JSON, read from the same fixture, offline."""

    text = ParityTests.text
    compare = ParityTests.compare

    def issues(self, cfg=DEFAULT_CFG, ready_issues=True):
        """Issue 7 ready, with the implementer and the reviewers chosen by command, an
        ``impl:claude`` label without its record and the labels of the records missing; the
        runtime default of the implementer in force, that of the reviewers lapsing."""
        self.cfg = cfg
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        gh = DefaultGH()
        store = Store(self.state)
        gh.report_command('/devloop agent implementer codex the default has no quota left')
        default_dispatcher(gh, store)._agent_defaults()
        gh.command('/devloop agent implementer codex')
        gh.command('/devloop agent reviewers agy')
        default_dispatcher(gh, store)._settle_choice(7)
        entries, _ = store.read()
        entries[REVIEWERS] = agentdefault.entry(
            DEFAULT_CFG, REVIEWERS, [AGY], TRUSTED, '2026-12-01T00:00:00Z', 900,
            'agy for a week', REPORT, replaces={'default': ['gone-reviewer']})
        store.write(entries)
        d = default_dispatcher(gh, store, cfg=cfg)
        snap = Snapshot(prs=[], working_issues=[],
                        ready_issues=[ready(7, {'impl:claude'})] if ready_issues else [])
        d.snapshot = lambda: snap
        return d

    def test_the_runtime_defaults_and_the_choices_of_a_ready_issue(self):
        sections, data = self.compare(self.issues())
        for name in ('runtime_defaults.implementer', 'runtime_defaults.reviewers',
                     'choices.issues', 'choices.reviewers', 'choices.labels',
                     'choices.missing_labels'):
            self.assertTrue(sections[name], name)  # the fixture shows every section
        v1_reader(self, data)
        self.assertEqual(data['diagnostics'], [])
        # The runtime defaults: one in force, one that lapses at the next tick.
        part = data['runtime_defaults']
        self.assertEqual(set(part), RUNTIME_DEFAULTS_KEYS)
        self.assertTrue(part['enabled'])
        implementer, reviewers = part['implementer'], part['reviewers']
        self.assertEqual(set(implementer), DEFAULT_KEYS)
        self.assertEqual(dict(implementer, at=None), {
            'keys': ['codex-implementer'], 'scope': 'project', 'state': 'in_force', 'cause': None,
            'cause_text': None, 'by': TRUSTED, 'at': None, 'issue': REPORT,
            'reason': 'the default has no quota left',
            'replaces': {'default': ['claude-implementer'], 'areas': [
                {'label': label, 'key': key} for label, key in DEFAULT_CFG.implementers]}})
        [line] = sections['runtime_defaults.implementer']
        for value in ('codex-implementer', implementer['by'], implementer['at'], f'#{REPORT}',
                      'replaces roles.implementer claude-implementer',
                      *(f'{a["label"]} → {a["key"]}' for a in implementer['replaces']['areas'])):
            self.assertIn(value, line)
        self.assertEqual((reviewers['keys'], reviewers['state'], reviewers['cause'],
                          reviewers['replaces'], reviewers['issue']),
                         ([AGY], 'lapsing', 'default_changed',
                          {'default': ['gone-reviewer'], 'areas': []}, REPORT))
        [line] = sections['runtime_defaults.reviewers']
        self.assertEqual(line, f'runtime default of the reviewers: {AGY}, scope whole project, '
                               f'lapses at the next tick: {reviewers["cause_text"]}')
        # The ready issue.
        [issue] = data['choices']['issues']
        self.assertEqual(set(issue), ISSUE_CHOICE_KEYS)
        self.assertEqual(issue, {
            'number': 7,
            'implementer': {'key': 'codex-implementer', 'source': 'command', 'scope': 'issue'},
            'problem': None,
            'reviewers': {'keys': [AGY], 'source': 'command', 'scope': 'issue',
                          'target': 'issue', 'number': 7},
            'pending_reviewers': None,
            'labels': [{'label': 'impl:claude', 'role': 'implementer', 'state': 'without_record'},
                       {'label': 'impl:codex', 'role': 'implementer', 'state': 'missing'},
                       {'label': 'rev:agy', 'role': 'reviewers', 'state': 'missing'}],
            'unconfigured': {'implementer': None, 'reviewers': []}})
        [line] = sections['choices.issues']
        self.assertEqual(line, 'agents of issue #7: implementer codex-implementer, source '
                               'command, scope only #7; reviewers from the set agy-reviewer, '
                               'source command, scope only #7: each round of the PR chooses '
                               'among them')
        self.assertEqual(sections['choices.reviewers'],
                         ['reviewers of issue #7: agy-reviewer, source command, scope only #7'])
        for label, line in zip(issue['labels'], sections['choices.labels']):
            self.assertIn(label['label'], line)
            self.assertIn('the next tick adds it' if label['state'] == 'missing'
                          else 'without', line)
        [line] = sections['choices.missing_labels']
        for name in data['choices']['missing_labels']:
            self.assertIn(name, line)

    def test_the_choices_that_name_an_agent_no_longer_admitted(self):
        cfg = without(DEFAULT_CFG, 'codex-implementer')
        # A ready issue: its implementer goes to the operator, and its choice is listed.
        sections, data = self.compare(self.issues(cfg))
        [issue] = data['choices']['issues']
        self.assertIsNone(issue['implementer'])
        [line] = sections['choices.issues']
        self.assertIn(f'to the operator at the takeover: {issue["problem"]}', line)
        self.assertEqual(issue['unconfigured'],
                         {'implementer': 'codex-implementer', 'reviewers': []})
        self.assertEqual(len(sections['choices.unconfigured.implementer']), 1)
        self.assertEqual(data['choices']['others'], [])
        # Not ready: one of the other open issues.
        sections, data = self.compare(self.issues(cfg, ready_issues=False))
        self.assertEqual(data['choices']['issues'], [])
        self.assertEqual(data['choices']['others'], [
            {'number': 7, 'unconfigured': {'implementer': 'codex-implementer',
                                           'reviewers': []}}])
        [line] = sections['choices.unconfigured.implementer']
        self.assertTrue(line.startswith('issue #7: its choice names the implementer '
                                        'codex-implementer, which is not configured'), line)
        # A reviewer no longer admitted.
        sections, data = self.compare(self.issues(without(DEFAULT_CFG, AGY),
                                                  ready_issues=False))
        self.assertEqual(data['choices']['others'][0]['unconfigured'],
                         {'implementer': None, 'reviewers': [AGY]})
        self.assertEqual(len(sections['choices.unconfigured.reviewers']), 1)

    def pr(self, reviews=()):
        """PR #100 of issue 7, its reviewers chosen on the PR by command, with a ``rev:codex``
        label without its record and the ``rev:agy`` of the record missing."""
        self.cfg = PR_CFG
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        gh = PRGH()
        change = the_pr(gh, reviews)
        gh.command('/devloop agent reviewers agy')
        d = pr_dispatcher(gh)
        d._settle_pr_reviewers(change)
        change.labels = {'agent:review', 'rev:codex'}
        snap = Snapshot(prs=[change], working_issues=[], ready_issues=[])
        d.snapshot = lambda: snap
        return d, change

    def test_the_choices_of_an_open_pr(self):
        d, change = self.pr([round_record(CODEX, SHA1)])
        sections, data = self.compare(d)
        v1_reader(self, data)
        for name in ('runtime_defaults.enabled', 'choices.prs', 'choices.reviewers',
                     'choices.labels'):
            self.assertTrue(sections[name], name)
        self.assertEqual(data['runtime_defaults'], {'enabled': False, 'implementer': None,
                                                    'reviewers': None})
        [entry] = data['choices']['prs']
        self.assertEqual(set(entry), PR_CHOICE_KEYS)
        self.assertEqual(entry, {
            'number': 100, 'issue': 7,
            'implementer': {'key': IMPL, 'source': None, 'scope': None},
            'marker_implementer': IMPL, 'implementer_changes': 0,
            'latest_round': {'reviewers': [CODEX], 'level': 1, 'round': 1},
            'reviewers': {'keys': [AGY], 'source': 'command', 'scope': 'issue', 'target': 'pr',
                          'number': 100},
            'pending_reviewers': None,
            'labels': [{'label': 'rev:codex', 'role': 'reviewers', 'state': 'without_record'},
                       {'label': 'rev:agy', 'role': 'reviewers', 'state': 'missing'}],
            'unconfigured': {'implementer': None, 'reviewers': []}})
        [line] = sections['choices.prs']
        self.assertEqual(line, f'agents of PR #100 (issue #7): implementer {IMPL}, source not '
                               f'available; reviewers {CODEX} (level 1, round 1); next round: '
                               f'reviewers from the set {AGY}, source command, scope only #100')
        self.assertEqual(sections['choices.reviewers'],
                         [f'reviewers of PR #100: {AGY}, source command, scope only #100'])

    def test_a_pr_before_its_first_round_with_the_set_of_its_issue(self):
        d, change = self.pr()
        change.meta = dict(change.meta, implementer_choice={'source': 'area', 'scope': 'project'},
                           reviewer_choice={'keys': [CODEX], 'source': 'label', 'scope': 'issue',
                                            'number': 7})
        d.gh.comments.clear()  # no record of the PR: the set of its issue holds
        change.labels = {'agent:review', 'rev:codex'}
        sections, data = self.compare(d)
        [entry] = data['choices']['prs']
        self.assertEqual((entry['implementer'], entry['latest_round'], entry['reviewers'],
                          entry['labels']),
                         ({'key': IMPL, 'source': 'area', 'scope': 'project'}, None,
                          {'keys': [CODEX], 'source': 'label', 'scope': 'issue',
                           'target': 'issue', 'number': 7}, []))
        self.assertEqual(sections['choices.reviewers'], [
            f'reviewers of PR #100: {CODEX}, source label on issue #7, carried into the PR\'s '
            'marker, scope only #7 and its PR'])

    def test_a_pr_whose_implementer_changed_with_a_set_of_reviewers_pending(self):
        # PR #100 of claude-implementer: a trusted user changes its implementer to codex, then
        # at level 2 a rev:agy label leaves the set of its reviewers pending.
        self.cfg = IMPL_CFG
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        gh = PRGH()
        d = impl_dispatcher(gh)
        change = impl_pr(gh)
        gh.command('/devloop agent implementer codex la quota di claude è finita')
        d._settle_pr_reviewers(change)
        gh.level_labelers = [TRUSTED]  # reviews:2 of a trusted user
        gh.add('rev:agy')
        change.labels = set(gh.labels[100])
        d._settle_pr_reviewers(change)
        snap = Snapshot(prs=[change], working_issues=[], ready_issues=[])
        d.snapshot = lambda: snap
        sections, data = self.compare(d)
        v1_reader(self, data)
        self.assertEqual(data['diagnostics'], [])
        for name in ('choices.prs', 'choices.pending_reviewers'):
            self.assertTrue(sections[name], name)
        [entry] = data['choices']['prs']
        self.assertEqual(set(entry), PR_CHOICE_KEYS)
        [pending] = [r for r in gh.records() if r.get('outcome') == 'pending']
        self.assertEqual(
            {k: entry[k] for k in ('implementer', 'marker_implementer', 'implementer_changes',
                                   'latest_round', 'reviewers', 'pending_reviewers', 'labels',
                                   'unconfigured')},
            {'implementer': {'key': 'codex-implementer', 'source': 'command', 'scope': 'issue'},
             'marker_implementer': 'claude-implementer', 'implementer_changes': 1,
             'latest_round': None,
             'reviewers': {'keys': list(IMPL_CFG.pool()), 'source': 'default', 'scope': 'project',
                           'target': None, 'number': None},
             'pending_reviewers': {'keys': [AGY], 'missing': pending['missing']},
             'labels': [], 'unconfigured': {'implementer': None, 'reviewers': []}})
        # The text says the same: the implementer in effect with its source, its scope and the
        # count of the changes, and the set pending with what it lacks.
        [line] = sections['choices.prs']
        self.assertIn('implementer codex-implementer, source command, scope only #100, in place '
                      'of the marker\'s claude-implementer (1 change)', line)
        self.assertIn(f'from the pool {", ".join(IMPL_CFG.pool())}, source default, scope whole '
                      'project', line)
        self.assertEqual(sections['choices.pending_reviewers'], [
            f'reviewers of PR #100: set {AGY} pending: {pending["missing"]}; the rounds use the '
            'set in effect'])

    def runtime_reviewers(self):
        """Issue 7 ready, whose rev:agy label at level 2 leaves the set of its reviewers pending,
        and PR #101 of issue 8 without a choice of its reviewers: the runtime default of the
        reviewers in force, no choice of their own, on both."""
        cfg = dataclasses.replace(DEFAULT_CFG, review_policy=dataclasses.replace(
            DEFAULT_CFG.review_policy, default_level=2))
        self.cfg = cfg
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        gh = DefaultGH()
        store = Store(self.state)
        store.write({REVIEWERS: agentdefault.entry(cfg, REVIEWERS, [AGY], TRUSTED,
                                                   '2026-12-01T00:00:00Z', 900,
                                                   'agy for a week', REPORT)})
        # The label is answered with the apps of the agents: without them every agent shares
        # one identity, and no reviewer is independent of the implementer at level 2.
        gh.add('rev:agy')
        Dispatcher(cfg, gh, FakeWS(), FakeRunner(), log=lambda m: None, clock=gh.clock,
                   agent_defaults=store, identities=RoleIdentities(gh))._settle_choice(7)
        d = default_dispatcher(gh, store, cfg=cfg)
        snap = Snapshot(prs=[pr(number=101, issue=8)], working_issues=[],
                        ready_issues=[ready(7, gh.labels[7])])
        d.snapshot = lambda: snap
        return d, gh

    def test_the_runtime_default_of_the_reviewers_in_force_and_a_set_pending_on_an_issue(self):
        d, gh = self.runtime_reviewers()
        sections, data = self.compare(d)
        v1_reader(self, data)
        self.assertEqual(data['diagnostics'], [])
        for name in ('runtime_defaults.reviewers', 'choices.issues', 'choices.prs',
                     'choices.pending_reviewers'):
            self.assertTrue(sections[name], name)
        # The runtime default of the reviewers, in force.
        reviewers = data['runtime_defaults']['reviewers']
        self.assertEqual((reviewers['keys'], reviewers['state'], reviewers['cause'],
                          reviewers['reason']), ([AGY], 'in_force', None, 'agy for a week'))
        self.assertIsNone(data['runtime_defaults']['implementer'])
        [line] = sections['runtime_defaults.reviewers']
        self.assertTrue(line.startswith(f'runtime default of the reviewers: {AGY}, scope whole '
                                        'project, '), line)
        for value in (reviewers['by'], reviewers['at'], f'#{reviewers["issue"]}',
                      f'replaces the pool {", ".join(reviewers["replaces"]["default"])}'):
            self.assertIn(value, line)
        # It applies where no choice of their own holds: the issue and the PR.
        applied = {'keys': [AGY], 'source': RUNTIME, 'scope': 'project', 'target': None,
                   'number': None}
        [issue], [change] = data['choices']['issues'], data['choices']['prs']
        [pending] = [r for r in gh.records() if r.get('outcome') == 'pending']
        self.assertEqual((issue['reviewers'], issue['pending_reviewers'], issue['labels']),
                         (applied, {'keys': [AGY], 'missing': pending['missing']}, []))
        self.assertEqual((change['number'], change['reviewers'], change['pending_reviewers'],
                          change['implementer_changes']), (101, applied, None, 0))
        shown = f'next round: reviewers from the set {AGY}, source {RUNTIME}, scope whole project'
        [line] = sections['choices.issues']
        self.assertIn(f'reviewers from the set {AGY}, source {RUNTIME}, scope whole project: each '
                      'round of the PR chooses among them', line)
        [line] = sections['choices.prs']
        self.assertTrue(line.endswith(shown), line)
        self.assertEqual(sections['choices.pending_reviewers'], [
            f'reviewers of issue #7: set {AGY} pending: {pending["missing"]}; the rounds use '
            'the set in effect'])

    def test_the_parts_not_read_are_diagnostics(self):
        d = self.issues()
        (self.state / agentdefault.FILE).write_text('{', encoding='utf-8')
        d.gh.open_issue_numbers = mock.Mock(side_effect=GitHubError('HTTP 502'))
        sections, data = self.compare(d)
        self.assertEqual([f['code'] for f in data['diagnostics']],
                         ['runtime_defaults_unreadable', 'agent_labels_unreadable'])
        for found in data['diagnostics']:
            [line] = sections[found['code']]
            self.assertEqual(found['message'], line)
        # The configured defaults hold; nothing is listed of what was not read.
        self.assertEqual(data['runtime_defaults'], {'enabled': True, 'implementer': None,
                                                    'reviewers': None})
        self.assertEqual((data['choices']['others'], data['choices']['missing_labels']),
                         ([], []))
        v1_reader(self, data)


ALERT_ISSUE, DIRECTION_ISSUE, OLD_TRACKING = 11, 12, 20
OPERATOR_LOGIN = CFG.trusted_users[0]
URL = f'https://github.com/{CFG.repo}/issues/{DIRECTION_ISSUE}#issuecomment-'
# The comments of the issue of the direction: the direction in force, edited; a comment of a
# user who is not trusted, which never counts; one of the operator that looks like a direction
# without its heading, written after it, not used.
DIRECTION_COMMENTS = (
    {'author': {'login': OPERATOR_LOGIN}, 'body': '## Direzione\n1. Tema uno\n',
     'created_at': '2026-12-01T10:00:00Z', 'updated_at': '2026-12-02T09:00:00Z',
     'url': f'{URL}1'},
    {'author': {'login': 'not-trusted'}, 'body': '## Direzione\n1. Altro\n',
     'created_at': '2026-12-02T10:00:00Z', 'updated_at': '2026-12-02T10:00:00Z',
     'url': f'{URL}2'},
    {'author': {'login': OPERATOR_LOGIN}, 'body': 'Direzione:\n- forse il tema due\n',
     'created_at': '2026-12-03T10:00:00Z', 'updated_at': '2026-12-03T10:00:00Z',
     'url': f'{URL}3'})


class NoticeParityTests(StatusCase):
    """#1005: each information of the sections of the text on the operator's direction, on how
    the operator is warned and on the label of the tracking issues has its field in the JSON,
    read from the same fixture, offline."""

    text = ParityTests.text
    compare = ParityTests.compare

    def populated(self, comments=DIRECTION_COMMENTS, labels=(tracking.TRACKING_ACTIVE,),
                  labelled=(ALERT_ISSUE, OLD_TRACKING), notify=True):
        """The direction on issue 12, the alerts on issue 11, the channel of the notices and
        two logins to mention; the label on 11 and on 20, which no key names."""
        self.cfg = dataclasses.replace(
            CFG, report=dataclasses.replace(CFG.report, issue=0),
            run=dataclasses.replace(CFG.run, alert_issue=ALERT_ISSUE),
            direction=DirectionPolicy(issue=DIRECTION_ISSUE),
            notify=(NotifyPolicy(backend='telegram', chat_id='1', token_file='/x', interval=600)
                    if notify else NotifyPolicy()),
            operator_mentions=(OPERATOR_LOGIN, 'someone') if notify else ())
        d = self.make(cfg=self.cfg)
        real = d.gh.issue_comments

        def issue_comments(number, *args, **kwargs):
            if number == DIRECTION_ISSUE:
                if isinstance(comments, Exception):
                    raise comments
                return [dict(c) for c in comments]
            return real(number, *args, **kwargs)
        d.gh.issue_comments = issue_comments
        d.gh.existing_labels = list(labels)

        def labelled_numbers(label):
            if isinstance(labelled, Exception):
                raise labelled
            return list(labelled) if label == tracking.TRACKING_ACTIVE else []
        d.gh.labelled_numbers = labelled_numbers
        return d

    def test_every_section_on_the_direction_the_notices_and_the_tracking_has_its_field(self):
        sections, data = self.compare(self.populated())
        for name in ('direction.in_force', 'direction.ignored', 'notify.backend',
                     'notify.operator_mentions', 'tracking.issues', 'tracking.not_configured'):
            self.assertTrue(sections[name], name)  # the fixture shows every section
        self.assertEqual(data['diagnostics'], [])
        v1_reader(self, data)
        # The direction: the one in force, edited, and the comment not used; never the one of
        # a user who is not trusted.
        part = data['direction']
        self.assertEqual(set(part), DIRECTION_KEYS)
        self.assertEqual(set(part['in_force']), IN_FORCE_KEYS)
        self.assertEqual(part, {
            'issue': DIRECTION_ISSUE,
            'in_force': {'author': OPERATOR_LOGIN, 'created_at': '2026-12-01T10:00:00Z',
                         'edited_at': '2026-12-02T09:00:00Z', 'url': f'{URL}1'},
            'ignored': [{'author': OPERATOR_LOGIN, 'created_at': '2026-12-03T10:00:00Z',
                         'url': f'{URL}3'}]})
        self.assertEqual(set(part['ignored'][0]), IGNORED_KEYS)
        [line] = sections['direction.in_force']
        self.assertEqual(line, f'direction: issue #{DIRECTION_ISSUE}, comment of {OPERATOR_LOGIN} '
                               f'at 2026-12-01T10:00:00Z, edited 2026-12-02T09:00:00Z: {URL}1')
        [line] = sections['direction.ignored']
        for value in (OPERATOR_LOGIN, '2026-12-03T10:00:00Z', f'#{DIRECTION_ISSUE}', f'{URL}3'):
            self.assertIn(value, line)
        # The notices.
        self.assertEqual(set(data['notify']), NOTIFY_KEYS)
        self.assertEqual(data['notify'], {'backend': 'telegram', 'interval': 600,
                                          'operator_mentions': [OPERATOR_LOGIN, 'someone']})
        self.assertEqual(sections['notify.backend'],
                         ['notify: telegram, the same key at most once every 600 seconds'])
        self.assertEqual(sections['notify.operator_mentions'],
                         [f'operator mentions: @{OPERATOR_LOGIN}, @someone'])
        # The tracking issues: the alerts have the label, the direction lacks it, and #20 has
        # it with no key that names it.
        part = data['tracking']
        self.assertEqual(set(part), TRACKING_KEYS)
        self.assertEqual(part, {
            'label': 'tracking:attiva', 'label_exists': True,
            'issues': [{'number': ALERT_ISSUE, 'keys': ['[run].alert_issue'], 'labelled': True},
                       {'number': DIRECTION_ISSUE, 'keys': ['[direction] issue'],
                        'labelled': False}],
            'not_configured': [OLD_TRACKING]})
        self.assertEqual(set(part['issues'][0]), TRACKING_ISSUE_KEYS)
        [line] = sections['tracking.issues']
        self.assertTrue(line.startswith(f'tracking: issue #{DIRECTION_ISSUE} ([direction] issue) '
                                        'has no label tracking:attiva'), line)
        [line] = sections['tracking.not_configured']
        self.assertTrue(line.startswith(f'tracking: #{OLD_TRACKING} has the label'), line)

    def test_the_label_missing_from_the_repository_and_no_channel(self):
        sections, data = self.compare(self.populated(comments=(), labels=(), notify=False))
        self.assertEqual(data['diagnostics'], [])
        # No direction in force: its issue, and nothing else.
        self.assertEqual(data['direction'], {'issue': DIRECTION_ISSUE, 'in_force': None,
                                             'ignored': []})
        self.assertEqual(len(sections['direction.none']), 1)
        self.assertEqual(data['notify'], {'backend': None, 'interval': None,
                                          'operator_mentions': []})
        self.assertEqual((len(sections['notify.none']), len(sections['notify.no_mentions'])),
                         (1, 1))
        # Without the label no issue has it, and none is listed: one line for all.
        self.assertEqual(data['tracking'], {
            'label': 'tracking:attiva', 'label_exists': False,
            'issues': [{'number': ALERT_ISSUE, 'keys': ['[run].alert_issue'], 'labelled': False},
                       {'number': DIRECTION_ISSUE, 'keys': ['[direction] issue'],
                        'labelled': False}],
            'not_configured': []})
        [line] = sections['tracking.label_exists']
        self.assertIn(f'#{ALERT_ISSUE}, #{DIRECTION_ISSUE}', line)
        self.assertEqual(sections['tracking.issues'], [])
        v1_reader(self, data)

    def test_the_parts_not_read_are_diagnostics(self):
        sections, data = self.compare(self.populated(comments=GitHubError('HTTP 502'),
                                                     labelled=GitHubError('HTTP 503')))
        self.assertEqual([f['code'] for f in data['diagnostics']],
                         ['direction_unreadable', 'tracking_unreadable'])
        for found in data['diagnostics']:
            [line] = sections[found['code']]
            self.assertEqual(found['message'], line)
        # Nothing is deduced from what was not read: null, and empty lists.
        self.assertEqual(data['direction'], {'issue': DIRECTION_ISSUE, 'in_force': None,
                                             'ignored': []})
        self.assertEqual(sections['direction.none'], [])
        self.assertEqual(data['tracking'], {
            'label': 'tracking:attiva', 'label_exists': None,
            'issues': [{'number': ALERT_ISSUE, 'keys': ['[run].alert_issue'], 'labelled': None},
                       {'number': DIRECTION_ISSUE, 'keys': ['[direction] issue'],
                        'labelled': None}],
            'not_configured': []})
        v1_reader(self, data)


LEGACY = LEGACY_NEEDS_OPERATOR
# The open findings of the integrity check on PR #100: a skip added and a test removed (#820).
HITS = (integrity.Hit(rule=integrity.SKIP_ADDED, path='tests/test_a.py', line=12,
                      text='@unittest.skip'),
        integrity.Hit(rule=integrity.TEST_REMOVED, path='tests/test_b.py', line=30,
                      text='def test_x'))


class FinalParityTests(StatusCase):
    """#1012: the admitted commands, the transition of the operator label and the open findings
    of integrity have their field in the JSON, read from the same fixture, offline; and with
    them every line of the text of ``devloop status`` belongs to a section that has its field
    (``compare``), those of v1 of #956 too."""

    text = ParityTests.text
    compare = ParityTests.compare

    def populated(self, labels=(LEGACY, OPERATOR), cfg=CFG):
        """PR #100 with two open findings of integrity, issue 1 ready, an action interrupted;
        both names of the operator label in the repository."""
        self.cfg = cfg
        d = self.make(cfg=cfg)
        record = review.integrity_review(hits=list(HITS), previous_open=[], round_no=1,
                                         max_rounds=3, head_sha=SHA1, ci='pass')
        change = pr(labels=('agent:changes',), reviews=[record])
        snap = Snapshot(prs=[change], working_issues=[], ready_issues=[ready(1)])
        d.snapshot = lambda: snap
        d.gh.existing_labels = list(labels)
        (self.state / activity.FILE).write_text(json.dumps(
            {'kind': 'fix', 'number': 100, 'agent': 'claude', 'pid': 1,
             'started_at': '2026-12-09T11:00:00Z'}), encoding='utf-8')
        return d

    def test_every_section_of_the_text_has_its_field(self):
        d = self.populated()
        sections, data = self.compare(d)
        for name in ('activity.actions', 'prs', 'capacity', 'queue', 'next', 'commands',
                     'label_transition', 'prs.integrity_findings'):
            self.assertTrue(sections[name], name)  # the fixture shows every section
        self.assertEqual(data['diagnostics'], [])
        v1_reader(self, data)
        # The admitted commands: claude may not run test_cmd in its write turns, codex has no
        # list, agy admits both.
        part = data['commands']
        self.assertEqual(set(part), COMMANDS_KEYS)
        self.assertEqual(part, {
            'test_cmd': CFG.test_cmd, 'module_test_cmd': CFG.prompts.module_test_cmd,
            'turns': [{'agent': 'claude', 'mode': 'write',
                       'key': 'agents.claude.write_args (--allowedTools)', 'test_cmd': False,
                       'module_test_cmd': True},
                      {'agent': 'codex', 'mode': 'review', 'key': None, 'test_cmd': None,
                       'module_test_cmd': None},
                      {'agent': 'agy', 'mode': 'review', 'key': 'agents.agy.review_commands',
                       'test_cmd': True, 'module_test_cmd': True}]})
        for turn in part['turns']:
            self.assertEqual(set(turn), TURN_KEYS)
        [line] = sections['commands']
        self.assertEqual(line, f'agent commands: claude: test_cmd `{CFG.test_cmd}` not admitted '
                               'in its write turns (agents.claude.write_args (--allowedTools))')
        # The transition of the operator label: both names exist.
        self.assertEqual(set(data['label_transition']), TRANSITION_KEYS)
        self.assertEqual(data['label_transition'], {'old': LEGACY, 'new': OPERATOR,
                                                    'old_exists': True, 'new_exists': True,
                                                    'state': 'both'})
        [line] = sections['label_transition']
        self.assertTrue(line.startswith(f'labels: both {LEGACY} and {OPERATOR} exist'), line)
        # The open findings of integrity of the PR, each with its line under the PR.
        [entry] = data['prs']
        self.assertEqual(set(entry), PR_KEYS | PR_ADDED_KEYS)
        found = entry['integrity_findings']
        for finding in found:
            self.assertEqual(set(finding), INTEGRITY_KEYS)
        self.assertEqual([dict(f, key=None) for f in found], [
            {'key': None, 'rule': 'skip_added', 'file': 'tests/test_a.py', 'line': 12},
            {'key': None, 'rule': 'test_removed', 'file': 'tests/test_b.py', 'line': 30}])
        self.assertEqual([f['key'] for f in found],
                         list(review.integrity_findings(d.snapshot().prs[0].reviews)))
        for finding, line in zip(found, sections['prs.integrity_findings']):
            self.assertTrue(line.endswith(f'{finding["key"]} [{finding["rule"]}] '
                                          f'{finding["file"]}:{finding["line"]}'), line)
        # The sections of v1, line by line.
        [action] = data['activity']['actions']
        self.assertEqual((action['state'], action['kind'], action['number']),
                         ('interrupted', 'fix', 100))
        self.assertEqual(sections['next'], [f'next: {a["kind"]} #{a["number"]}'
                                            + (f': {a["reason"]}' if a['reason'] else '')
                                            for a in data['next']])

    def test_nothing_to_show_is_null_and_empty_lists(self):
        # No test command set, only the current name of the label, a PR without findings.
        cfg = dataclasses.replace(CFG, test_cmd='', prompts=dataclasses.replace(
            CFG.prompts, module_test_cmd=''))
        d = self.populated(labels=(OPERATOR,), cfg=cfg)
        d.snapshot().prs[0].reviews = []
        sections, data = self.compare(d)
        self.assertEqual((sections['commands'], sections['label_transition'],
                          sections['prs.integrity_findings']), ([], [], []))
        self.assertEqual((data['commands']['test_cmd'], data['commands']['module_test_cmd']),
                         (None, None))
        for turn in data['commands']['turns']:
            self.assertEqual((turn['test_cmd'], turn['module_test_cmd']), (None, None))
        self.assertEqual(data['label_transition'], {'old': LEGACY, 'new': OPERATOR,
                                                    'old_exists': False, 'new_exists': True,
                                                    'state': None})
        self.assertEqual(data['prs'][0]['integrity_findings'], [])
        v1_reader(self, data)

    def test_only_the_old_name_of_the_label(self):
        # The next setup or tick renames it; the text has nothing to say.
        sections, data = self.compare(self.populated(labels=(LEGACY,)))
        self.assertEqual(data['label_transition']['state'], 'rename')
        self.assertEqual((data['label_transition']['old_exists'],
                          data['label_transition']['new_exists']), (True, False))
        self.assertEqual(sections['label_transition'], [])

    def test_the_labels_not_read_are_a_diagnostic(self):
        # The text fails without the labels; the JSON keeps the rest, with the flags and the
        # state null and a diagnostic (those of the agents' labels and of the tracking label
        # too, which read them).
        d = self.populated()
        d.gh.repo_labels = mock.Mock(side_effect=GitHubError('HTTP 502'))
        with self.assertRaises(GitHubError):
            self.text(d)
        data = statusjson.collect(self.cfg, self.state, d, now=NOW)
        self.assertEqual([f['code'] for f in data['diagnostics']],
                         ['agent_labels_unreadable', 'tracking_unreadable',
                          'label_transition_unreadable'])
        self.assertEqual(data['diagnostics'][-1]['message'], 'labels: not checked: HTTP 502')
        self.assertEqual(data['label_transition'], {'old': LEGACY, 'new': OPERATOR,
                                                    'old_exists': None, 'new_exists': None,
                                                    'state': None})
        self.assertEqual(len(data['prs'][0]['integrity_findings']), 2)
        v1_reader(self, data)


class ChoiceTests(unittest.TestCase):
    """#1002: the parts of the choices the fixtures of the text do not reach."""

    def test_a_runtime_default_lapsed_and_not_recorded_yet(self):
        found = agentdefault.lapsing(
            agentdefault.entry(DEFAULT_CFG, IMPLEMENTER, ['codex-implementer'], TRUSTED,
                               '2026-12-01T00:00:00Z', 900, '', REPORT),
            'areas_changed', 'the area map changed')
        entry = statusjson.default_entry(DEFAULT_CFG, found)
        self.assertEqual((entry['state'], entry['cause'], entry['cause_text'], entry['reason']),
                         ('lapsed', 'areas_changed', 'the area map changed', None))
        line = agentdefault.status_lines(DEFAULT_CFG, {IMPLEMENTER: found})[0]
        self.assertIn('lapsed (areas_changed): no longer in force', line)

    def test_a_pending_set_of_reviewers(self):
        records = [{'outcome': 'pending', 'keys': [AGY], 'missing': 'level 2 requires 2'}]
        self.assertEqual(statusjson.pending_reviewers(records),
                         {'keys': [AGY], 'missing': 'level 2 requires 2'})
        self.assertIsNone(statusjson.pending_reviewers([]))
        self.assertIsNone(statusjson.pending_reviewers(
            records + [{'outcome': 'chosen', 'keys': [CODEX], 'source': 'command'}]))

    def test_an_item_whose_thread_was_not_read_has_its_choice_null(self):
        issue = {'number': 7, 'key': 'claude-implementer', 'problem': '', 'source': 'default',
                 'records': [], 'reviewers': [], 'chosen': None, 'labels': set(), 'named': [],
                 'implementer_choice': None, 'reviewer_keys': []}
        found = statusjson.choices_section(DEFAULT_CFG, (None, [issue], []), unreadable={7})
        [entry] = found['issues']
        self.assertEqual(entry, dict.fromkeys(ISSUE_CHOICE_KEYS, None) | {'number': 7})


class CompatibilityTests(StatusCase):
    """#998 and #1002 only add to v1 (#956): a reader of v1 still reads the object."""

    def test_a_reader_of_v1_reads_the_object(self):
        key = {'step': 'implement', 'base': 'b' * 40}
        d = self.make({3: ({OPERATOR}, []), 1: ({READY}, [added(READY, 1)])},
                      [(3, escalated('tool_failure', step='implement', key=key))])
        data = self.collect(d)
        v1_reader(self, data)
        self.assertEqual(data['schema_version'], statusjson.SCHEMA_VERSION)
        self.assertEqual(statusjson.KEYS[:len(V1_TYPES)], tuple(V1_TYPES))
        self.assertTrue(data['queue'] and data['escalations'] and data['next'])
        # #1002 adds after the keys of #998, #1005 after those of #1002, #1012 after those of
        # #1005, and #1090 after those of #1012: each keeps its place and its type.
        self.assertEqual(statusjson.KEYS,
                         (*V1_TYPES, *PARITY_TYPES, *CHOICE_TYPES, *NOTICE_TYPES,
                          *FINAL_TYPES, *QUOTA_GROUP_TYPES))
        self.assertEqual({k: type(data[k]) for k in PARITY_TYPES}, PARITY_TYPES)
        self.assertEqual({k: type(data[k]) for k in CHOICE_TYPES}, CHOICE_TYPES)
        self.assertEqual({k: type(data[k]) for k in FINAL_TYPES}, FINAL_TYPES)
        self.assertEqual({k: type(data[k]) for k in QUOTA_GROUP_TYPES}, QUOTA_GROUP_TYPES)

    def test_a_reader_of_v1_reads_the_object_with_every_new_field(self):
        # #1005: the fields of the direction, the notices and the tracking issues, all filled.
        d = NoticeParityTests.populated(self)
        data = statusjson.collect(self.cfg, self.state, d, now=NOW)
        v1_reader(self, data)
        self.assertEqual(data['schema_version'], 1)
        self.assertEqual({k: type(data[k]) for k in TOP_TYPES}, TOP_TYPES)
        self.assertTrue(data['direction']['in_force'] and data['tracking']['issues'])

    def test_the_codes_of_v1_stay(self):
        self.assertEqual(statusjson.DIAGNOSTIC_CODES[:2],
                         ('activity_unreadable', 'escalation_unreadable'))
        self.assertEqual(statusjson.DIAGNOSTIC_CODES[2:5],
                         ('pin_unreadable', 'measures_unreadable', 'budget_unreadable'))
        self.assertEqual(statusjson.DIAGNOSTIC_CODES[5:7],
                         ('runtime_defaults_unreadable', 'agent_labels_unreadable'))
        self.assertEqual(statusjson.DIAGNOSTIC_CODES[7:],
                         ('direction_unreadable', 'tracking_unreadable',
                          'label_transition_unreadable'))
        self.assertEqual(statusjson.ACTION_STATES, ('running', 'stalled', 'interrupted'))


def section(path, heading):
    """The raw text of the section of ``path`` under ``heading``, up to the next heading of
    its level or above (``doc_contracts.plan_section`` normalizes it)."""
    level = len(heading) - len(heading.lstrip('#'))
    lines, found = path.read_text(encoding='utf-8').splitlines(), None
    for index, line in enumerate(lines):
        if found is None and line.strip() == heading:
            found = index
        elif found is not None and re.match(r'#{1,%d} ' % level, line):
            return '\n'.join(lines[found:index])
    if found is None:
        raise AssertionError(f'{path.name}: heading not found: {heading!r}')
    return '\n'.join(lines[found:])


def guide_classes():
    """``{class: critical}`` from the table of the classes in the guide."""
    text = section(GUIDE, '### Escalations to the supervisor')
    found = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if len(cells) != 3 or not cells[0].startswith('`'):
            continue
        for cls in re.findall(r'`([a-z_]+)`', cells[0]):
            found[cls] = {'Yes': True, 'No': False}[cells[2]]
    return found


class EscalationContractTests(unittest.TestCase):
    """The classes of escalation are a contract (ADR 0013, «Interfaccia stabile»): the guide
    lists every class of the code, with the same severity, and the fields of resumption an
    escalation records keep their meaning."""

    def test_the_guide_lists_every_class_with_its_severity(self):
        documented = guide_classes()
        self.assertEqual(set(documented), set(NON_CRITICAL) | set(CRITICAL))
        self.assertEqual({c: critical(c) for c in documented}, documented)
        self.assertEqual(set(statusjson.KNOWN_CLASSES), set(documented))

    def test_any_other_class_is_critical_and_said_so(self):
        self.assertTrue(critical(None))
        self.assertTrue(critical('not_a_class'))
        docs.assert_documented(self, docs.plan_section('docs/devloop/guide.md',
                                                       '### Escalations to the supervisor'),
                               phrases=['Any other class, or none (escalations written before '
                                        '#182), is critical.',
                                        'The classes of this table are a contract'])

    def test_the_technical_classes_of_the_control_plane_are_documented(self):
        text = section(REFERENCE, '### Escalation classes as a contract')
        for cls in CONTROL_PLANE_CLASSES:
            self.assertIn(f'`{cls}`', text, cls)

    def test_the_recorded_fields_of_resumption(self):
        # To the operator: class, severity, target, and the step and key a retry runs again.
        key = {'step': 'review', 'head': SHA1, 'reviewer': 'codex'}
        record = markdown.read_marker(escalated('tool_failure', step='review', key=key,
                                                resume='agent:review'), 'notice')
        self.assertEqual(record, {'event': 'escalation', 'class': 'tool_failure',
                                  'critical': False, 'to': 'operator', 'step': 'review',
                                  'key': key, 'resume': 'agent:review'})
        # To the supervisor: the same fields; a critical class without a step records none.
        supervised = markdown.read_marker(markdown.render_escalation(
            'R.', cls='push_failed', supervised={'step': 'sync', 'key': {'step': 'sync'},
                                                 'resume': 'agent:review'}), 'notice')
        self.assertEqual((supervised['to'], supervised['critical'], supervised['resume']),
                         ('supervisor', False, 'agent:review'))
        bare = markdown.read_marker(escalated('round_limit'), 'notice')
        self.assertEqual(bare, {'event': 'escalation', 'class': 'round_limit',
                                'critical': True, 'to': 'operator'})

    def test_the_reference_documents_the_schema(self):
        text = section(REFERENCE, '### `devloop status --json`')
        for key in (*statusjson.KEYS, *ESCALATION_KEYS, *QUEUE_KEYS, *PR_KEYS, *ACTION_KEYS,
                    *statusjson.DIAGNOSTIC_CODES, *statusjson.ACTION_STATES,
                    *PIN_KEYS, *BEHIND_KEYS, *FAILED_KEYS, *HELD_KEYS, *UNAVAILABLE_KEYS,
                    *MEASURE_KEYS, *CONDITION_KEYS, *BUDGET_KEYS, *STORY_KEYS,
                    *statusjson.MEASURE_FAMILIES,
                    # #1002.
                    *RUNTIME_DEFAULTS_KEYS, *DEFAULT_KEYS, *CHOICES_KEYS, *ISSUE_CHOICE_KEYS,
                    *PR_CHOICE_KEYS, *REVIEWER_SET_KEYS, *LABEL_KEYS, *UNCONFIGURED_KEYS,
                    *statusjson.DEFAULT_STATES, *statusjson.LABEL_STATES,
                    *agentdefault.CAUSES,
                    # #1005.
                    *DIRECTION_KEYS, *IN_FORCE_KEYS, *IGNORED_KEYS, *NOTIFY_KEYS,
                    *TRACKING_KEYS, *TRACKING_ISSUE_KEYS, tracking.TRACKING_ACTIVE,
                    # #1012.
                    *COMMANDS_KEYS, *TURN_KEYS, *TRANSITION_KEYS, *INTEGRITY_KEYS,
                    *PR_ADDED_KEYS, *statusjson.TRANSITION_STATES,
                    # #1090.
                    *UNAVAILABLE_GROUP_KEYS):
            self.assertIn(f'`{key}`', text, key)


if __name__ == '__main__':
    unittest.main()
