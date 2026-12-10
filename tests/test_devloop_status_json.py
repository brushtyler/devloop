"""devloop: ``devloop status --json``, schema v1, and the escalation classes as a contract (#956,
ADR 0013, «Interfaccia stabile»). Every test is offline: fixtures in memory, no credentials."""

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
from devloop import activity, markdown, statusjson
from devloop.config import ConfigError
from devloop.dispatcher import Dispatcher
from devloop.github import GitHubError
from devloop.planning import Action, PullRequest
from devloop.supervision import CONTROL_PLANE_CLASSES, CRITICAL, NON_CRITICAL, critical
from helpers.devloop_fakes import META, SHA1
from test_devloop import CFG, FakeRunner, FakeWS
from test_devloop_priority import QueueGH, added, at

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / 'docs' / 'devloop' / 'guide.md'
REFERENCE = ROOT / 'docs' / 'devloop' / 'reference.md'
READY, OPERATOR, SUPERVISOR = 'agent:ready', 'agent:needs-operator', 'agent:needs-supervisor'
NOW = 1796817600  # 2026-12-09T12:00:00Z
# The type of each key of the object: the values a reader may find, ``None`` among them where
# devloop may have none.
TOP_TYPES = {'schema_version': int, 'generated_at': str, 'project': dict, 'activity': dict,
             'prs': list, 'issues': list, 'queue': list, 'escalations': list, 'capacity': dict,
             'next': list, 'diagnostics': list}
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
    def make(self, queue=None, comments=()):
        self.gh = QueueGH(queue or {})
        self.gh.comments.extend(comments)
        self.logs = []
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        return Dispatcher(CFG, self.gh, FakeWS(), FakeRunner(), log=self.logs.append)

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
                                            'max_parked_prs': CFG.max_parked_prs})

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
        self.assertEqual(data['diagnostics'], [{'code': 'escalation_unreadable',
                                                'message': '#100: HTTP 502'}])
        [pr] = data['prs']
        self.assertIsNone(pr['rounds'])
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
        self.assertEqual(set(first), PR_KEYS)
        self.assertEqual(first, {'number': 100, 'issue': 7, 'title': 'Title', 'head_sha': SHA1,
                                 'labels': ['agent:review'],
                                 'rounds': {'counted': 0, 'limit': CFG.max_review_rounds,
                                            'granted': 0, 'not_counted': 0},
                                 'ci': 'pending', 'merge_state': 'clean', 'parked': False})
        self.assertEqual((second['labels'], second['parked']),
                         (['agent:changes', OPERATOR], True))  # only the agent:* labels
        self.assertEqual(data['issues'], [{'number': 7, 'state': 'working'},
                                          {'number': 9, 'state': 'working'}])
        self.assertEqual(data['capacity']['open_prs'], 1)
        self.assertEqual(data['capacity']['parked_prs'], 1)
        self.assertEqual(data['next'], [{'kind': 'review', 'number': 100, 'reason': None}])
        self.assertEqual((data['escalations'][0]['class'], data['escalations'][0]['critical'],
                          data['escalations'][0]['technical'], data['escalations'][0]['head'],
                          data['escalations'][0]['resume']),
                         ('round_limit', True, False, 'd' * 40, 'agent:changes'))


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
                    *statusjson.DIAGNOSTIC_CODES, *statusjson.ACTION_STATES):
            self.assertIn(f'`{key}`', text, key)


if __name__ == '__main__':
    unittest.main()
