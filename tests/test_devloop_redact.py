"""The host's details out of the published texts (#583, ``devloop/redact.py``).

The substitution of the paths, users and key files with the names of the parameters, longest
path first; the map of ops with the runtime values of the dispatcher prevailing; the clients of
``apps.Identities`` that redact every write before the outbox; and the last check of the role
scripts (``scripts/supervisor-token.py``, ``scripts/control-plane-token.py``), which refuse a text
with a path of the host unless ``--allow-host-details``, logged.
"""

import importlib.util
import io
import json
import os
import pwd
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from devloop import apps, conclave, ledger, markdown, policy, redact
from devloop.github import GitHubError
from helpers import devloop_project

ROOT = Path(__file__).resolve().parents[1]
PREFIX = 'acme-widget-'

# The map ops/host/setup-devloop.sh writes, with values that are not the defaults.
MAP = {
    'paths': {
        'STATE_DIR': '/srv/u-dl/clone/.state',
        'DEVLOOP_KEY_DIR': '/srv/u-dl/.keys',
        'SUPERVISOR_KEY_DIR': '/srv/u-sv/.keys-widget',
        'DEVLOOP_HOME': '/srv/u-dl',
        'AGENT_HOME': '/srv/u-ag',
        'SUPERVISOR_HOME': '/srv/u-sv',
        'COORDINATION_DIR': '/var/lib/box-widget',
    },
    'users': {'DEVLOOP_USER': 'u-dl', 'AGENT_USER': 'u-ag', 'SUPERVISOR_USER': 'u-sv',
              'COORDINATOR_USER': 'coordinator'},
    'app_prefix': PREFIX,
}


def redactor(**kw):
    return redact.Redactor.from_map(MAP, **kw)


# R3-1, R4-2 (#620): a service called as a step, a user called as an agent.
HOST = redact.Redactor(paths=[('DEVLOOP_HOME', '/srv/u-dl')], users=[('AGENT_USER', 'claude')],
                       names=[('SERVICE_NAME', 'fix')])


def profile(agent):
    return {'identity': f'{agent}-agent[bot]', 'kind': agent, 'model': f'm-{agent}',
            'effort': 'high', 'args': []}


class RedactorTests(unittest.TestCase):
    def test_the_longest_path_first(self):
        # The state_dir lies in devloop's home: $STATE_DIR, never $DEVLOOP_HOME/clone/.state.
        r = redactor()
        self.assertEqual(r.redact('cd /srv/u-dl/clone/.state/worktrees/issue-570 && ls'),
                         'cd $STATE_DIR/worktrees/issue-570 && ls')
        self.assertEqual(r.redact('/srv/u-dl/clone/.git'), '$DEVLOOP_HOME/clone/.git')
        self.assertEqual(r.redact('/srv/u-sv/.keys-widget/x'), '$SUPERVISOR_KEY_DIR/x')
        self.assertEqual(r.redact('/var/lib/box-widget'), '$COORDINATION_DIR')

    def test_a_path_ends_where_a_name_does(self):
        r = redactor()
        # Another directory whose name starts as a home's: not that home.
        self.assertEqual(r.redact('/srv/u-dl2/x /srv/u-dl.old /srv/u-dl-agent'),
                         '/srv/u-dl2/x /srv/u-dl.old /srv/u-dl-agent')
        self.assertEqual(r.redact('"/srv/u-dl", (/srv/u-dl/).'),
                         '"$DEVLOOP_HOME", ($DEVLOOP_HOME/).')

    def test_several_users_in_the_same_text(self):
        # A traceback holds the homes of the dispatcher and of the agent user: $HOME alone
        # would be ambiguous.
        text = ('Traceback (most recent call last):\n'
                '  File "/srv/u-dl/clone/.state/worktrees/pr-12/tests/test_x.py", line 4\n'
                "PermissionError: [Errno 13] '/srv/u-ag/.codex/config.toml'\n"
                'sudo -n -E -u u-ag -- bash (as u-dl), owner u-sv\n')
        self.assertEqual(redactor().redact(text), (
            'Traceback (most recent call last):\n'
            '  File "$STATE_DIR/worktrees/pr-12/tests/test_x.py", line 4\n'
            "PermissionError: [Errno 13] '$AGENT_HOME/.codex/config.toml'\n"
            'sudo -n -E -u <AGENT_USER> -- bash (as <DEVLOOP_USER>), owner <SUPERVISOR_USER>\n'))

    def test_users_only_alone_and_never_the_documented_defaults(self):
        r = redactor()
        # coordinator is a default name, and a word of devloop's own texts.
        self.assertEqual(r.redact('the coordinator and devloop'), 'the coordinator and devloop')
        self.assertEqual(r.redact('u-dl-x u-dl_x xu-dl /x/u-dl u-dl.'),
                         'u-dl-x u-dl_x xu-dl /x/u-dl <DEVLOOP_USER>.')
        defaults = redact.Redactor(users=[('DEVLOOP_USER', 'devloop'), ('AGENT_USER', 'devloop-agent'),
                                          ('SUPERVISOR_USER', 'supervisor'),
                                          ('WATCHDOG_USER', 'role-watchdog'), ('X_USER', 'ab')])
        text = 'devloop, devloop-agent, supervisor, role-watchdog, role-watchdog.sh, ab'
        self.assertEqual(defaults.redact(text), text)
        # A user that is one of the trusted GitHub logins stays: the records name them.
        kept = redactor(keep=['U-DL'])
        self.assertEqual(kept.redact('u-dl u-ag'), 'u-dl <AGENT_USER>')

    def test_a_key_file_becomes_the_role_of_its_app(self):
        r = redactor(roles={'acme-merge-bot': 'merger'})
        self.assertEqual(
            r.redact(f'/srv/u-dl/.keys/{PREFIX}implementer.2026-11-23.private-key.pem: 600'),
            "$DEVLOOP_KEY_DIR/<chiave dell'app implementer>: 600")
        self.assertEqual(r.redact('acme-merge-bot.2026-01-01.private-key.pem'),
                         "<chiave dell'app merger>")
        self.assertEqual(r.redact('other.2026-01-01.private-key.pem'), "<chiave di un'app>")
        self.assertNotIn('2026', r.redact(f'{PREFIX}dispatcher.2026-11-23.private-key.pem'))

    def test_what_is_not_a_value_of_the_host_stays(self):
        r = redactor()
        for text in (None, '', 'no paths here', 'docs/devloop/guide.md', '$STATE_DIR/x'):
            self.assertEqual(r.redact(text), text)
        # Twice is once: a redacted text holds no value of the host.
        once = r.redact('/srv/u-dl/clone/.state u-ag')
        self.assertEqual(r.redact(once), once)
        # A path too short to name (/, /srv alone) is never replaced.
        short = redact.Redactor(paths=[('ROOT', '/'), ('X', '/srv'), ('Y', 'relative/path')])
        self.assertEqual(short.paths, [])
        self.assertEqual(short.redact('/srv/x relative/path'), '/srv/x relative/path')

    def test_a_record_stays_valid_json(self):
        r = redactor()
        record = json.dumps({'tail': '/srv/u-dl/clone/.state/x', 'user': 'u-ag'})
        self.assertEqual(json.loads(r.redact(record)),
                         {'tail': '$STATE_DIR/x', 'user': '<AGENT_USER>'})

    def test_the_free_texts_of_a_record_are_redacted(self):
        # #620, R4-2: the free texts of a record are redacted whatever they hold, spaces or
        # not, and read back from the marker published; the identifiers around them stay.
        r = HOST
        record = {'type': 'event', 'event': 'host_tests', 'at': '2026-11-24T00:00:00Z',
                  'error': 'fix claude /srv/u-dl/x', 'sha': 'a' * 40}
        published = r.redact(f'fix claude in /srv/u-dl/x\n{ledger.render(record)}')
        self.assertTrue(published.startswith('$SERVICE_NAME <AGENT_USER> in $DEVLOOP_HOME/x\n'))
        self.assertIn('**error:** `$SERVICE_NAME <AGENT_USER> $DEVLOOP_HOME/x`', published)
        self.assertEqual(markdown.read_marker(published, 'ledger'),
                         dict(record, error='$SERVICE_NAME <AGENT_USER> $DEVLOOP_HOME/x'))
        for error, clean in (('fix', '$SERVICE_NAME'), ('claude', '<AGENT_USER>'),
                             ('/srv/u-dl/x:claude', '$DEVLOOP_HOME/x:<AGENT_USER>')):
            with self.subTest(error=error):
                read = markdown.read_marker(r.redact(ledger.render(dict(record, error=error))),
                                            'ledger')
                self.assertEqual(read, dict(record, error=clean))
        # A turn, alone and as a section of a round's register: its kind and agent stay.
        turn = {'type': 'turn', 'state': 'closed', 'kind': 'fix', 'agent': 'claude',
                'identity': 'claude', 'started_at': 't', 'ended_at': 't', 'outcome': 'failure',
                'error': 'claude', 'last_command': 'cat /srv/u-dl/x', 'telemetry': {}}
        clean = dict(turn, error='<AGENT_USER>', last_command='cat $DEVLOOP_HOME/x')
        self.assertEqual(markdown.read_marker(r.redact(ledger.render(turn)), 'ledger'), clean)
        register = {'type': 'round', 'round': 1, 'records': [dict(turn, section=1)]}
        self.assertEqual(markdown.read_marker(r.redact(ledger.render(register)), 'ledger'),
                         dict(register, records=[dict(clean, section=1)]))

    def test_the_failed_suites_of_a_verification_are_redacted(self):
        # #1201: the failed Jest suites of a verification, alone and as a section of a fix
        # register, are free texts: a path of the host in them becomes its parameter, in the
        # readable body and in the marker; the other fields stay.
        r = HOST
        record = {'type': 'verification', 'kind': 'implement', 'attempt': 1, 'command': 'npm t',
                  'outcome': 'fail', 'duration_ms': 1, 'tree_before': 't', 'tree_after': 't',
                  'commit': None, 'at': 't',
                  'failed_suites': ['src/a.test.js', '/srv/u-dl/x/b.test.js'],
                  'failed_suites_reported': 2, 'failed_suites_completeness': 'complete'}
        clean = dict(record, failed_suites=['src/a.test.js', '$DEVLOOP_HOME/x/b.test.js'])
        published = r.redact(ledger.render(record))
        self.assertNotIn('/srv/u-dl', published)
        self.assertIn('- `$DEVLOOP_HOME/x/b.test.js`', published)
        self.assertEqual(markdown.read_marker(published, 'ledger'), clean)
        register = {'type': 'fix', 'round': 0, 'records': [dict(record, section=1)]}
        self.assertEqual(markdown.read_marker(r.redact(ledger.render(register)), 'ledger'),
                         dict(register, records=[dict(clean, section=1)]))

    def test_the_identifiers_of_a_record_stay(self):
        # R3-1: a service called as a step and a user called as an agent: the record keeps its
        # step, agent and kind, and still holds; only its texts change.
        r = HOST
        record = conclave.new_record({'kind': 'blocked', 'comment': 5, 'agent': 'claude',
                                      'step': 'fix'}, 'fix', ['claude', 'codex', 'agy'], 3,
                                     'e' * 64, 'c' * 40, 'c' * 40, 'd' * 64)
        conclave.apply_proposal(record, {'resolution': 'Usare $STATE_DIR.', 'reserved': False,
                                         'reserved_reason': '', 'operator_question': '',
                                         'options': []}, profile('claude'))
        conclave.apply_vote(record, 0, {'vote': 'APPROVA', 'reason': 'fix ok, /srv/u-dl/x',
                                        'reserved': False, 'reserved_reason': '',
                                        'operator_question': '', 'options': []},
                            record['hash'], profile('codex'))
        conclave.missing(record, 1, 'claude: fix in /srv/u-dl/x')
        record['outcome'] = conclave.outcome(record)
        read = markdown.read_marker(r.redact(conclave.render(record)), 'conclave')
        self.assertEqual(read['step'], 'fix')
        self.assertEqual(read['block'], record['block'])
        self.assertEqual([read['proposal']['agent'], *(v['agent'] for v in read['votes'])],
                         ['claude', 'codex', 'agy'])
        self.assertEqual(read['votes'][0]['reason'], '$SERVICE_NAME ok, $DEVLOOP_HOME/x')
        self.assertEqual(read['votes'][1]['missing'],
                         '<AGENT_USER>: $SERVICE_NAME in $DEVLOOP_HOME/x')
        self.assertEqual(conclave.consistent(read), (True, ''))
        # A notice of an agent that stopped: its reason, never its agent nor its step.
        notice = {'event': 'blocked', 'class': 'blocked', 'critical': True, 'to': 'operator',
                  'agent': 'claude', 'reason': 'fix', 'step': 'fix', 'head': 'a' * 40}
        read = markdown.read_marker(r.redact(markdown.publishable('x', 'notice', notice)),
                                    'notice')
        self.assertEqual(read, dict(notice, reason='$SERVICE_NAME'))

    def test_the_receipts_stay(self):
        # R4-1: the arguments a receipt binds are compared by the policy: a service called as
        # one of them leaves the receipt as it is, and the approval holds.
        r = redact.Redactor(names=[('SERVICE_NAME', 'diff')], users=[('AGENT_USER', 'claude')])
        receipt = {'pr': 1, 'base': 'b' * 40, 'head': 'a' * 40, 'policy': 'p' * 12, 'level': 1,
                   'reviewers': ['codex'], 'reasons': [{'why': 'diff'}],
                   'profiles': [{'identity': 'claude', 'kind': 'claude', 'model': 'm',
                                 'effort': 'high', 'args': ['--allowedTools',
                                                            'Bash(git diff *)']}]}
        body = markdown.publishable('diff', 'policy', {'event': 'promoted', 'receipt': receipt},
                                    records=[('merged', {'head': 'a' * 40, 'mode': 'auto',
                                                         'level': 1, 'receipt': receipt})])
        published = r.redact(body)
        self.assertEqual(markdown.split_markers(published)[1], markdown.split_markers(body)[1])
        read = markdown.read_marker(published, 'policy')['receipt']
        self.assertEqual(policy.differences(read, receipt), [])
        # A review: its texts change, its receipt and its identifiers do not.
        review = {'verdict': 'approve', 'round': 1, 'head_sha': 'a' * 40, 'source': 'agent',
                  'reviewer': 'claude', 'summary': 'git diff ok', 'human_reason': '',
                  'note': '', 'checks_performed': ['git diff'], 'receipt': receipt,
                  'blocking_findings': [], 'previous_findings': [],
                  'non_blocking_findings': [{'id': 'R1-1', 'key': 'r1-claude-R1-1',
                                             'file': 'diff', 'line': 0, 'title': 'diff',
                                             'detail': 'diff', 'suggested_fix': '',
                                             'evidence': 'claude'}]}
        read = markdown.read_marker(r.redact(markdown.publishable('x', 'review', review)),
                                    'review')
        self.assertEqual(read, dict(
            review, summary='git $SERVICE_NAME ok', checks_performed=['git $SERVICE_NAME'],
            non_blocking_findings=[dict(review['non_blocking_findings'][0],
                                        title='$SERVICE_NAME', detail='$SERVICE_NAME',
                                        evidence='<AGENT_USER>')]))

    def test_the_skipped_models_of_a_review_are_redacted(self):
        # R1-1: a review records the models it skipped (``dispatch_actions.skipped_models``)
        # as a fix does: their reasons are redacted in the marker published, their models and
        # dates stay.
        skipped = [{'model': 'claude', 'reason': 'claude: errore in /srv/u-dl/x',
                    'until': '2026-11-24T10:00:00Z'}]
        review = {'verdict': 'approve', 'round': 1, 'head_sha': 'a' * 40, 'source': 'agent',
                  'reviewer': 'claude', 'summary': 'ok', 'human_reason': '', 'note': '',
                  'checks_performed': [], 'blocking_findings': [], 'previous_findings': [],
                  'non_blocking_findings': [], 'profile': profile('claude'),
                  'skipped_models': skipped}
        client = FakeClient()
        redact.RedactingClient(client, HOST).comment(7, markdown.publishable('x', 'review',
                                                                             review))
        ((_, number, body),) = client.calls
        self.assertEqual(number, 7)
        self.assertEqual(markdown.read_marker(body, 'review'), dict(
            review, skipped_models=[dict(skipped[0],
                                         reason='<AGENT_USER>: errore in $DEVLOOP_HOME/x')]))

    def test_a_marker_with_nothing_to_replace_stays_the_same(self):
        r = HOST
        record = {'type': 'event', 'event': 'host_tests', 'at': 't', 'error': '$STATE_DIR'}
        for body in (ledger.render(record),
                     # A kind without free texts, whatever its fields hold.
                     markdown.publishable('x', 'cycle', {'cycle': ['claude', '/srv/u-dl/x']}),
                     # A payload that does not decode, or not to an object.
                     'x\n\n<!-- devloop:ledger:v1 AAAA+fix+claude/AAA= -->\n',
                     markdown.publishable('x', 'notice', ['/srv/u-dl/x'])):
            with self.subTest(body=body):
                lines = markdown.split_markers(body)[1]
                self.assertEqual(markdown.split_markers(r.redact(body))[1], lines)
        # A name that a Base64 payload holds between its own '+' or '/' stays there too.
        payload = '<!-- devloop:ledger:v1 AAAA+fix+claude/AAA= -->'
        self.assertEqual(r.redact(f'claude {payload}'), f'<AGENT_USER> {payload}')
        # A marker quoted in a free text is text: it does not hide a value of the host.
        quoted = {'type': 'event', 'event': 'x', 'at': 't',
                  'error': '<!-- devloop:x:v1 /srv/u-dl/x -->'}
        self.assertEqual(markdown.read_marker(r.redact(ledger.render(quoted)), 'ledger')['error'],
                         '<!-- devloop:x:v1 $DEVLOOP_HOME/x -->')

    def test_a_text_bound_by_a_hash_is_never_rewritten(self):
        # The proposal of a conclave is bound by its hash: a new one is redacted before it is
        # hashed (``redact_text``), and its record then has nothing left to replace; one
        # recorded with a value of the host is not published, its hashes untouched.
        r = HOST
        record = conclave.new_record({'kind': 'blocked', 'comment': 5, 'agent': 'claude',
                                      'step': 'fix'}, 'fix', ['claude', 'codex', 'agy'], 3,
                                     'e' * 64, 'c' * 40, 'c' * 40, 'd' * 64)
        text = 'Rilanciare con /srv/u-dl/x.'
        clean = r.redact_text(text)
        self.assertEqual(clean, 'Rilanciare con $DEVLOOP_HOME/x.')
        conclave.apply_proposal(record, {'resolution': clean, 'reserved': False,
                                         'reserved_reason': '', 'operator_question': '',
                                         'options': []}, profile('claude'))
        body = conclave.render(record)
        self.assertEqual(markdown.split_markers(r.redact(body))[1],
                         markdown.split_markers(body)[1])
        record['proposal']['resolution'] = text
        record['hash'] = record['proposal']['hash'] = conclave.text_hash(text)
        client = FakeClient()
        with self.assertRaises(redact.BoundTextChanged) as raised:
            redact.RedactingClient(client, r).edit_comment(9, conclave.render(record))
        self.assertIsInstance(raised.exception, GitHubError)
        self.assertNotIn('/srv/', str(raised.exception))
        self.assertEqual(client.calls, [])

    def test_the_service_name_is_a_parameter(self):
        # R1-3: the name of the service, alone and in the name of its unit, unless it is the
        # documented default.
        r = redact.Redactor.from_map(dict(MAP, paths=dict(MAP['paths'],
                                                          SYSTEMD_DIR='/etc/systemd/system'),
                                          names={'SERVICE_NAME': 'private-loop'}))
        self.assertEqual(
            r.redact('Servizio private-loop: /etc/systemd/system/private-loop.service, '
                     'private-loop@x.service, private-loop è attivo, private-loop-2'),
            'Servizio $SERVICE_NAME: $SYSTEMD_DIR/$SERVICE_NAME.service, '
            'private-loop@x.service, $SERVICE_NAME è attivo, private-loop-2')
        project = redact.Redactor(names=[('SERVICE_NAME', 'devloop@widget')])
        self.assertEqual(project.redact('devloop@widget.service.d devloop@.service'),
                         '$SERVICE_NAME.service.d devloop@.service')
        default = redact.Redactor(names=[('SERVICE_NAME', 'devloop')])
        self.assertEqual(default.redact('devloop.service'), 'devloop.service')

    def test_the_units_of_the_turns_and_of_the_project(self):
        # #929: the output of systemd-run in an escalation names the unit of a turn, with the
        # project and the id of the turn, and the other units of the project by their instance.
        r = redact.Redactor.from_map(dict(MAP, paths=dict(MAP['paths'],
                                                          SYSTEMD_DIR='/etc/systemd/system'),
                                          names={'SERVICE_NAME': 'devloop@widget'}))
        turn = ('Failed to start transient service unit: Transaction for '
                'devloop-turn-widget-0a1b2c3d4e5f.service/start is destructive '
                "(shutdown.target has 'start' job queued, but 'stop' is included in "
                'transaction).\n'
                'rm: /srv/u-dl/clone/.state/turn-tmp/'
                'devloop-turn-widget-0a1b2c3d4e5f.service/tmp\n'
                '/sys/fs/cgroup/devloop.slice/devloop-turns.slice/'
                'devloop-turn-_default-0123456789ab.service/cgroup.procs\n'
                'devloop-turn-unit: unit=devloop-turn-my-app-2-ffffffffffff.service '
                'result=success')
        self.assertEqual(r.redact(turn), (
            'Failed to start transient service unit: Transaction for '
            '<unità del turno>.service/start is destructive '
            "(shutdown.target has 'start' job queued, but 'stop' is included in "
            'transaction).\n'
            'rm: $STATE_DIR/turn-tmp/<unità del turno>.service/tmp\n'
            '/sys/fs/cgroup/devloop.slice/devloop-turns.slice/<unità del turno>.service'
            '/cgroup.procs\n'
            'devloop-turn-unit: unit=<unità del turno>.service result=success'))
        units = ('Failed to start devloop-role-watchdog@widget.timer: Transaction for '
                 'devloop-role-watchdog@widget.service/start is destructive.\n'
                 'Job for devloop-role-sentinel@widget.service failed. '
                 '/etc/systemd/system/devloop-role-boot@widget.service.d/project.conf, '
                 'devloop-maintenance@widget.timer, devloop-mailbox-prune@widget.service, '
                 'devloop-role-watchdog-notify@widget.service, devloop-failed@widget.service, '
                 'devloop-role-restart@widget.timer, devloop-role-restart@widget.service, '
                 '/etc/systemd/system/devloop-role-restart@widget.timer.d/project.conf, '
                 'devloop@widget.service')
        self.assertEqual(r.redact(units), (
            'Failed to start devloop-role-watchdog@$PROJECT.timer: Transaction for '
            'devloop-role-watchdog@$PROJECT.service/start is destructive.\n'
            'Job for devloop-role-sentinel@$PROJECT.service failed. '
            '$SYSTEMD_DIR/devloop-role-boot@$PROJECT.service.d/project.conf, '
            'devloop-maintenance@$PROJECT.timer, devloop-mailbox-prune@$PROJECT.service, '
            'devloop-role-watchdog-notify@$PROJECT.service, devloop-failed@$PROJECT.service, '
            'devloop-role-restart@$PROJECT.timer, devloop-role-restart@$PROJECT.service, '
            '$SYSTEMD_DIR/devloop-role-restart@$PROJECT.timer.d/project.conf, '
            '$SERVICE_NAME.service'))
        self.assertNotIn('widget', r.redact(turn + units))
        self.assertNotIn('0a1b2c3d4e5f', r.redact(turn + units))
        # Without a map too: the schema of the names is ops'.
        self.assertEqual(redact.Redactor().redact('devloop-turn-widget-0a1b2c3d4e5f.service '
                                                  'devloop-role-watchdog@widget.timer'),
                         '<unità del turno>.service devloop-role-watchdog@$PROJECT.timer')
        # The templates, the defaults, the placeholders of the documentation and the other
        # names of the turns stay.
        same = ('devloop-role-watchdog@.timer devloop-role-watchdog@_default.timer '
                'devloop-turn-<progetto>-<id>.service devloop-turns.slice devloop-turn-unit: '
                '/usr/local/sbin/devloop-turn-unit devloop-turn-widget-0a1b2c3d4e5 '
                'x-devloop-turn-widget-0a1b2c3d4e5f devloop-turn-widget-0a1b2c3d4e5f0 '
                'my-devloop-maintenance@widget devloop-other@widget')
        self.assertEqual(r.redact(same), same)
        # The free texts of a record too.
        record = {'type': 'event', 'event': 'prepare_failed', 'at': '2026-12-07T00:00:00Z',
                  'error': turn.splitlines()[0], 'sha': 'a' * 40}
        published = r.redact(ledger.render(record))
        self.assertNotIn('widget', published)
        self.assertEqual(markdown.read_marker(published, 'ledger'),
                         dict(record, error=r.redact(turn.splitlines()[0])))

    def test_the_units_of_the_project_are_the_templates_of_ops(self):
        # #929: every template of ops/host with the project as its instance, but the service's.
        templates = {path.name.split('@')[0]
                     for path in (ROOT / 'ops/host').glob('devloop-*@.*')}
        self.assertEqual(templates, set(redact.PROJECT_UNITS))


class RunnerWorkspaceTests(unittest.TestCase):
    """#1199: the workspace of a GitHub Actions runner, on a host other than the dispatcher's,
    in a log of CI."""

    def test_the_workspace_becomes_its_parameter_and_the_relative_paths_stay(self):
        for workspace in ('/home/runner/work/sicur-gest/sicur-gest',
                          '/Users/runner/work/r/r',
                          '/srv/ci/actions-runner/_work/my.repo/my.repo'):
            with self.subTest(workspace=workspace):
                text = (f'  File "{workspace}/tests/test_x.py", line 7, in test_total\n'
                        f'cd {workspace}\n{workspace}/src/a.js:3:1: error')
                self.assertEqual(redact.without_runner_workspace(text),
                                 '  File "$GITHUB_WORKSPACE/tests/test_x.py", line 7, in '
                                 'test_total\ncd $GITHUB_WORKSPACE\n'
                                 '$GITHUB_WORKSPACE/src/a.js:3:1: error')

    def test_the_workspaces_of_windows_and_of_a_container(self):
        cases = (  # (workspace, separator)
            ('/__w/r/r', '/'),  # a job in a container
            ('/__w/my-repo/my-repo', '/'),
            (r'D:\a\r\r', '\\'),  # a hosted Windows runner
            (r'd:\a\my.repo\my.repo', '\\'),
            (r'C:\actions-runner\_work\r\r', '\\'),  # a self-hosted Windows runner
            ('D:/a/r/r', '/'),
            (r'D:\\a\\r\\r', '\\\\'),  # in an escaped string
        )
        for workspace, sep in cases:
            with self.subTest(workspace=workspace):
                text = (f'  File "{workspace}{sep}tests{sep}test_x.py", line 7\n'
                        f'cd {workspace}')
                self.assertEqual(redact.without_runner_workspace(text),
                                 f'  File "$GITHUB_WORKSPACE{sep}tests{sep}test_x.py", line 7\n'
                                 'cd $GITHUB_WORKSPACE')

    def test_other_paths_stay(self):
        for text in ('/home/runner/work/r/other/x.py',  # not the repository twice
                     '/home/runner/work/r/rr/x.py',
                     '/home/runner/work/_temp/x.sh',
                     '/home/runner/network/r/r/x.py',  # not the directory of the work
                     '$GITHUB_WORKSPACE/tests/x.py',
                     '$DEVLOOP_HOME/actions-runner/_work/r/r/x.py',  # already a parameter
                     'https://example.com/work/r/r/x.py',
                     'tests/work/r/r/x.py',
                     '/__w/r/other/x.py',
                     r'D:\a\r\other\x.py',
                     r'D:\b\r\r\x.py',  # not the directory of the work
                     r'$X\_work\r\r\x.py',  # no drive
                     'ID:\\a\\r\\r\\x.py', '', None):
            with self.subTest(text=text):
                self.assertEqual(redact.without_runner_workspace(text), text)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        self.keys = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.keys)
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop('DEVLOOP_APP_KEY_DIR', None)
        self.cfg = SimpleNamespace(
            app_key_dir=str(self.keys), agent_user=SimpleNamespace(name=''),
            trusted_users=('brushtyler',),
            apps={'dispatcher': SimpleNamespace(slug='acme-disp', app_id=1)})

    def test_the_runtime_values_prevail_for_state_dir_and_key_dir(self):
        (self.state / redact.MAP_FILE).write_text(json.dumps(MAP))
        lines = []
        r = redact.runtime(self.cfg, self.state, log=lines.append)
        self.assertEqual(lines, [])
        # The dispatcher's own state_dir and key_dir, not the map's.
        self.assertEqual(r.redact(f'{self.state}/worktrees/x {self.keys}/y'),
                         '$STATE_DIR/worktrees/x $DEVLOOP_KEY_DIR/y')
        self.assertEqual(r.redact('/srv/u-dl/clone/.state/x'), '$DEVLOOP_HOME/clone/.state/x')
        # The rest of the map holds.
        self.assertEqual(r.redact('/srv/u-sv/.keys-widget u-ag'),
                         '$SUPERVISOR_KEY_DIR <AGENT_USER>')
        self.assertEqual(r.redact('acme-disp.2026-01-01.private-key.pem'),
                         "<chiave dell'app dispatcher>")
        # $DEVLOOP_APP_KEY_DIR is the key_dir devloop reads its keys from (apps.Identities).
        other = self.state / 'other-keys'
        with mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': str(other)}):
            r = redact.runtime(self.cfg, self.state)
        self.assertEqual(r.redact(f'{other}/k'), '$DEVLOOP_KEY_DIR/k')

    def test_without_the_map_the_runtime_values_alone(self):
        lines = []
        me = pwd.getpwuid(os.getuid())
        r = redact.runtime(self.cfg, self.state, log=lines.append)
        self.assertEqual(len(lines), 1)
        self.assertIn('redactions.json in state_dir missing', lines[0])
        self.assertEqual(r.redact(f'{self.state}/x'), '$STATE_DIR/x')
        if redact._absolute(me.pw_dir) and not str(self.state).startswith(me.pw_dir + '/'):
            self.assertEqual(r.redact(f'{me.pw_dir}/.x'), '$DEVLOOP_HOME/.x')

    def test_a_map_not_valid_is_ignored(self):
        for data in ('{', '[]', '"x"'):
            with self.subTest(data=data):
                (self.state / redact.MAP_FILE).write_text(data)
                lines = []
                r = redact.runtime(self.cfg, self.state, log=lines.append)
                self.assertIn('not valid', lines[0])
                self.assertEqual(r.redact(f'{self.state}/x'), '$STATE_DIR/x')
        # A link is not followed.
        (self.state / redact.MAP_FILE).unlink()
        target = self.keys / 'map.json'
        target.write_text(json.dumps(MAP))
        (self.state / redact.MAP_FILE).symlink_to(target)
        self.assertIsNone(redact.read_map(self.state / redact.MAP_FILE)[0])

    def test_the_agent_user_fills_what_the_map_lacks(self):
        self.cfg.agent_user = SimpleNamespace(name='u-agent-x')
        with mock.patch.object(redact, '_home', return_value='/srv/agent-x-home'):
            r = redact.runtime(self.cfg, self.state)
        self.assertEqual(r.redact('u-agent-x /srv/agent-x-home/.claude'),
                         '<AGENT_USER> $AGENT_HOME/.claude')

    def test_the_managed_repository_is_not_a_detail_of_the_host(self):
        # #939: the repository has the name of devloop's user (PROJECT=foo): its name stays,
        # alone, in OWNER/NAME#N and in a URL of GitHub, and so does a name of the installation
        # equal to it; the home of the user and the other users of the roles are still replaced.
        (self.state / redact.MAP_FILE).write_text(json.dumps({
            'paths': {'DEVLOOP_HOME': '/home/devloop-foo', 'AGENT_HOME': '/home/devloop-foo-agent'},
            'users': {'DEVLOOP_USER': 'devloop-foo', 'AGENT_USER': 'devloop-foo-agent'},
            'names': {'SERVICE_NAME': 'devloop-foo'}}))
        self.cfg.repo = 'o/devloop-foo'
        r = redact.runtime(self.cfg, self.state)
        same = ('il repository devloop-foo, o/devloop-foo#3, '
                'https://github.com/o/devloop-foo/pull/3, `devloop-foo`.')
        self.assertEqual(r.redact(same), same)
        self.assertEqual(r.redact('/home/devloop-foo/x devloop-foo-agent /home/devloop-foo-agent/y'),
                         '$DEVLOOP_HOME/x <AGENT_USER> $AGENT_HOME/y')
        # Of another repository, the same name is replaced, as before.
        self.cfg.repo = 'o/other'
        self.assertNotIn('devloop-foo', redact.runtime(self.cfg, self.state).redact(same))
        # The user alone, without a name of the installation equal to it.
        (self.state / redact.MAP_FILE).write_text(json.dumps({
            'users': {'DEVLOOP_USER': 'devloop-foo', 'AGENT_USER': 'devloop-foo-agent'}}))
        self.assertEqual(redact.runtime(self.cfg, self.state).redact('di devloop-foo'),
                         'di <DEVLOOP_USER>')
        self.cfg.repo = 'O/Devloop-Foo'
        r = redact.runtime(self.cfg, self.state)
        self.assertEqual(r.redact('di devloop-foo, devloop-foo-agent'),
                         'di devloop-foo, <AGENT_USER>')

    def test_the_owner_of_the_managed_repository_is_not_a_detail_of_the_host(self):
        # #939: the owner of ``repo`` stays as its name does, when a user of the roles and a
        # name of the installation equal it: alone, in OWNER/NAME#N and in a URL of GitHub.
        (self.state / redact.MAP_FILE).write_text(json.dumps({
            'paths': {'DEVLOOP_HOME': '/home/owner-foo'},
            'users': {'DEVLOOP_USER': 'owner-foo', 'AGENT_USER': 'owner-foo-agent'},
            'names': {'SERVICE_NAME': 'owner-foo'}}))
        self.cfg.repo = 'owner-foo/devloop-foo'
        r = redact.runtime(self.cfg, self.state)
        same = ('di owner-foo, owner-foo/devloop-foo#3, '
                'https://github.com/owner-foo/devloop-foo/pull/3, `owner-foo`.')
        self.assertEqual(r.redact(same), same)
        self.assertEqual(r.redact('/home/owner-foo/x owner-foo-agent'),
                         '$DEVLOOP_HOME/x <AGENT_USER>')
        # Of another owner, the same name is replaced, as before.
        self.cfg.repo = 'other/devloop-foo'
        self.assertNotIn('owner-foo', redact.runtime(self.cfg, self.state).redact(same))


class FakeClient:
    def __init__(self):
        self.calls = []
        self.time_left = None

    def comment(self, number, body):
        self.calls.append(('comment', number, body))
        return 1

    def edit_comment(self, comment_id, body):
        self.calls.append(('edit', comment_id, body))

    def submit_review(self, number, *, commit, event, body):
        self.calls.append(('review', number, body))

    def create_pr(self, *, base, head, title, body):
        self.calls.append(('pr', title, body))
        return 7, 'url'

    def issue(self, number):
        return {'body': '/srv/u-dl/clone/.state'}


class FakeOutbox:
    """What the outbox records: the body it is given."""

    def __init__(self):
        self.recorded = []

    def client(self, tracker, actor, permissions):
        outbox = self

        class Client:
            def __getattr__(self, name):
                return getattr(tracker, name)

            def comment(self, number, body):
                outbox.recorded.append(body)
                return tracker.comment(number, body)

            def alert(self, number, body, *, covers):
                outbox.recorded.append(body)
                return tracker.comment(number, body)
        return Client()


class ClientTests(unittest.TestCase):
    def identities(self):
        ids = apps.Identities('acme/widget', {})
        ids._ambient = FakeClient()
        return ids

    def test_every_write_is_redacted(self):
        ids = self.identities()
        ids.redactor = redactor()
        gh = ids.github(apps.DISPATCHER)
        self.assertEqual(gh.comment(5, 'log: /srv/u-dl/clone/.state/run.log'), 1)
        gh.edit_comment(9, body='u-ag')
        gh.submit_review(5, commit='c', event='COMMENT', body='/srv/u-ag/x')
        self.assertEqual(gh.create_pr(base='main', head='b', title='fix /srv/u-dl/x',
                                      body='/srv/u-sv'), (7, 'url'))
        self.assertEqual(ids._ambient.calls, [
            ('comment', 5, 'log: $STATE_DIR/run.log'), ('edit', 9, '<AGENT_USER>'),
            ('review', 5, '$AGENT_HOME/x'), ('pr', 'fix $DEVLOOP_HOME/x', '$SUPERVISOR_HOME')])
        # The reads are not touched, and attributes reach the client.
        self.assertEqual(gh.issue(1), {'body': '/srv/u-dl/clone/.state'})
        gh.time_left = 'limit'
        self.assertEqual(ids._ambient.time_left, 'limit')

    def test_the_outbox_records_the_body_published(self):
        # The outbox reconciles a write on its exact body: it gets the redacted one.
        ids = self.identities()
        ids.redactor = redactor()
        ids.outbox = outbox = FakeOutbox()
        gh = ids.github(apps.DISPATCHER)
        gh.comment(5, '/srv/u-dl/clone/.state/x')
        gh.alert(6, 'u-ag', covers=['pub-1'])
        self.assertEqual(outbox.recorded, ['$STATE_DIR/x', '<AGENT_USER>'])
        self.assertEqual([c[2] for c in ids._ambient.calls], outbox.recorded)

    def test_without_a_redactor_the_client_is_as_before(self):
        ids = self.identities()
        self.assertIs(ids.github(apps.DISPATCHER), ids._ambient)

    def test_devloop_sets_it_at_the_start(self):
        # The dispatcher, `devloop report --publish` and the summary that `devloop measure check`
        # publishes during the pause (#838): every path that publishes the summary or the turns.
        source = (ROOT / 'devloop/__main__.py').read_text(encoding='utf-8')
        self.assertEqual(source.count('identities.redactor = redact.runtime(cfg, state'), 3)


def script(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'),
                                                  ROOT / 'scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PublicationCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def body(self, text):
        path = self.tmp / 'body.md'
        path.write_text(text, encoding='utf-8')
        return str(path)

    def test_host_details(self):
        self.assertEqual(redact.host_details(
            'see /home/u-dl/.ghapps and `/etc/sudoers.d/x`, /var/lib/box, /usr/local/lib/d, '
            '/run/devloop/repos, /root/x, k.2026-01-01.private-key.pem'),
            ['/home/u-dl', '/etc/sudoers.d', '/var/lib/box', '/usr/local/lib/d', '/run/devloop',
             '/root/x', 'k.2026-01-01.private-key.pem'])
        # A list of paths, as PATH.
        self.assertEqual(redact.host_details('PATH=/usr/bin:/home/u-dl/.local/bin'),
                         ['/home/u-dl'])
        # The names of the parameters, the paths of the repository, URLs and the prefixes
        # alone are not details of the host.
        for text in ('$STATE_DIR/worktrees/x', '$DEVLOOP_KEY_DIR', 'ops/host/check-host.sh',
                     'https://example.com/home/x', 'actions/runs/1', 'the prefix `/home/`',
                     'docs/etc/x'):
            with self.subTest(text=text):
                self.assertEqual(redact.host_details(text), [])

    def test_the_texts_of_a_command(self):
        def bodies(*command, stdin=lambda: 'from stdin /home/x'):
            return redact._bodies(list(command), stdin)
        f = self.body('file /home/x')
        self.assertEqual(bodies('gh', 'issue', 'comment', '1', '--body-file', f), ['file /home/x'])
        self.assertEqual(bodies('gh', 'pr', 'comment', '1', f'--body-file={f}'), ['file /home/x'])
        self.assertEqual(bodies('gh', 'issue', 'comment', '1', '-F', f), ['file /home/x'])
        self.assertEqual(bodies('gh', 'issue', 'comment', '1', '-b', 'b'), ['b'])
        self.assertEqual(bodies('gh', 'issue', 'create', '--body', 'b', '--title', 't'),
                         ['b', 't'])
        self.assertEqual(bodies('gh', 'issue', 'comment', '1', '--body-file', '-'),
                         ['from stdin /home/x'])
        self.assertEqual(bodies('gh', 'api', '-X', 'POST', 'x', '--input', f), ['file /home/x'])
        self.assertEqual(bodies('gh', 'api', 'x', '-F', 'n=1', '-f', 'event=COMMENT'),
                         ['n=1', 'event=COMMENT'])
        # R1-2: the fields of gh api read with @ a file, or standard input with @-; -f never.
        self.assertEqual(bodies('gh', 'api', 'x', '-F', f'body=@{f}'), ['file /home/x'])
        self.assertEqual(bodies('gh', 'api', 'x', f'--field=body=@{f}', f'-Fb=@{f}'),
                         ['file /home/x', 'file /home/x'])
        self.assertEqual(bodies('gh', 'api', 'x', '--field', 'body=@-'), ['from stdin /home/x'])
        self.assertEqual(bodies('gh', 'api', 'x', '-f', f'body=@{f}'), [f'body=@{f}'])
        self.assertEqual(bodies('gh', 'api', 'x', '-F', 'body=@missing'), [])
        # Titles, and the short options with their value attached.
        self.assertEqual(bodies('gh', 'issue', 'create', '-t', 't /home/x', '--title=u'),
                         ['t /home/x', 'u'])
        self.assertEqual(bodies('gh', 'issue', 'comment', '1', '-b/home/x', '-tT', f'-F{f}'),
                         ['/home/x', 'T', 'file /home/x'])
        # -t of gh api is its template, -f of gh pr create its --fill: no text.
        self.assertEqual(bodies('gh', 'api', 'x', '-t', '/home/x'), [])
        self.assertEqual(bodies('gh', 'pr', 'create', '-f', '/home/x'), [])
        self.assertEqual(bodies('gh', 'run', 'view', '1', '--log-failed'), [])

    def test_every_form_is_refused(self):
        # R1-2: each form that publishes a detail of the host needs the option, standard input
        # included, which is read once and passed on.
        f = self.body('file /home/u-x/state\n')
        for command in (['gh', 'api', 'repos/o/r/issues/1/comments', '-X', 'POST', '-F',
                         f'body=@{f}'],
                        ['gh', 'api', 'repos/o/r/issues/1/comments', '-F', 'body=@-'],
                        ['gh', 'issue', 'create', '--title', 'on /home/u-x', '--body', 'ok'],
                        ['gh', 'issue', 'comment', '1', '-b/home/u-x/state']):
            with self.subTest(command=command):
                with self.assertRaises(SystemExit):
                    redact.publication_check('role-token', command, False,
                                             stdin=lambda: 'piped /home/u-x/state')
        piped = ['gh', 'api', 'x', '-F', 'body=@-']
        self.assertEqual(redact.publication_check('role-token', piped, False,
                                                  stdin=lambda: 'clean'), 'clean')

    def test_refused_unless_allowed_and_logged(self):
        command = ['gh', 'issue', 'comment', '1', '--body-file',
                   self.body('ok\n/home/u-dl/devloop/.devloop/run.log\n')]
        err, logged = io.StringIO(), []
        with self.assertRaisesRegex(SystemExit, r'role-token: .*details of the host \(1: .*'
                                    r'--allow-host-details'):
            redact.publication_check('role-token', command, False, err=err, log=logged.append)
        self.assertEqual((err.getvalue(), logged), ('', []))
        self.assertIsNone(redact.publication_check('role-token', command, True, err=err,
                                                   log=logged.append))
        self.assertEqual(len(logged), 1)
        self.assertIn('role-token: --allow-host-details: published with 1 details of the host',
                      logged[0])
        # The log names the command, never the details.
        self.assertNotIn('/home/', logged[0])
        self.assertEqual(err.getvalue(), logged[0] + '\n')
        # A clean text passes, with nothing written.
        clean = ['gh', 'issue', 'comment', '1', '--body', '$STATE_DIR/run.log']
        self.assertIsNone(redact.publication_check('role-token', clean, False, err=err,
                                                   log=logged.append))
        self.assertEqual(len(logged), 1)
        # A body read from standard input is checked, and returned to pass on.
        piped = ['gh', 'issue', 'comment', '1', '--body-file', '-']
        self.assertEqual(redact.publication_check('role-token', piped, False,
                                                  stdin=lambda: 'clean'), 'clean')

    def test_allow_option(self):
        self.assertEqual(redact.allow_option(['--allow-host-details', '--state-dir', 'd', '--',
                                              'gh', '--allow-host-details']),
                         (True, ['--state-dir', 'd', '--', 'gh', '--allow-host-details']))
        self.assertEqual(redact.allow_option(['--', 'gh', '--allow-host-details']),
                         (False, ['--', 'gh', '--allow-host-details']))


class TokenScriptTests(unittest.TestCase):
    """The supervisor's script refuses, before reading any key, a text with a detail of the
    host (the coordinator's, which did the same, is retired with #966)."""

    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        overlay = devloop_project.OVERLAY.read_text(encoding='utf-8')
        (self.state / 'config.local.toml').write_text(
            overlay + '\n[apps.coordinator]\napp_id = 7\nslug = "acme-coordinator"\n',
            encoding='utf-8')
        self.body = self.state / 'body.md'
        self.body.write_text('see /home/u-dl/.ghapps/acme-x.2026-01-01.private-key.pem\n')
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop('GH_REPO', None)

    def test_refused_before_any_key_is_read(self):
        for name in ('supervisor-token',):
            module = script(name)
            with self.subTest(script=name), \
                    mock.patch.object(module, 'find_key') as find, \
                    mock.patch.object(module.AppAuth, 'token') as mint, \
                    mock.patch.object(module.subprocess, 'run') as run:
                with self.assertRaisesRegex(SystemExit, f'{name}: the text to publish still '
                                            'holds details of the host'):
                    module.main(['--state-dir', str(self.state), '--', 'gh', 'issue', 'comment',
                                 '1', '--body-file', str(self.body)])
                find.assert_not_called()
                mint.assert_not_called()
                run.assert_not_called()

    def test_the_fields_of_gh_api_are_read(self):
        # R1-2: a body that gh api loads from a file or from standard input is checked, and
        # standard input, once read, reaches the command.
        for name in ('supervisor-token',):
            module = script(name)
            with self.subTest(script=name), \
                    mock.patch.object(module, 'find_key') as find, \
                    mock.patch.object(module.subprocess, 'run') as run:
                with self.assertRaisesRegex(SystemExit, 'details of the host'):
                    module.main(['--state-dir', str(self.state), '--', 'gh', 'api',
                                 'repos/o/r/issues/1/comments', '-F', f'body=@{self.body}'])
                with mock.patch('sys.stdin', io.StringIO('piped /home/u-dl/x')), \
                        self.assertRaisesRegex(SystemExit, 'details of the host'):
                    module.main(['--state-dir', str(self.state), '--', 'gh', 'api', 'x', '-F',
                                 'body=@-'])
                find.assert_not_called()
                run.assert_not_called()
            configured = SimpleNamespace(app_id=7, slug='acme-x')
            cfg = SimpleNamespace(repo='brushtyler/ssdlc', app_key_dir=str(self.state),
                                  apps={apps.SUPERVISOR: configured, apps.COORDINATOR: configured})
            seen = {}

            def fake_run(command, env, **kw):
                seen.update(kw, command=command)
                return SimpleNamespace(returncode=0)
            with self.subTest(script=name, stdin='clean'), \
                    mock.patch.object(module, 'load_config', return_value=cfg), \
                    mock.patch.object(module, 'find_key', return_value=self.body), \
                    mock.patch.object(module.AppAuth, 'token', return_value='t'), \
                    mock.patch.object(module.subprocess, 'run', fake_run), \
                    mock.patch('sys.stdin', io.StringIO('$STATE_DIR/run.log')):
                command = ['gh', 'api', 'x', '-F', 'body=@-']
                self.assertEqual(module.main(['--', *command]), 0)
                self.assertEqual((seen['command'], seen['input']), (command, '$STATE_DIR/run.log'))

    def test_published_anyway_with_the_option_logged(self):
        for name in ('supervisor-token',):
            module = script(name)
            configured = SimpleNamespace(app_id=7, slug='acme-x')
            cfg = SimpleNamespace(repo='brushtyler/ssdlc', app_key_dir=str(self.state),
                                  apps={apps.SUPERVISOR: configured, apps.COORDINATOR: configured})
            logged, seen = [], {}

            def fake_run(command, env):
                seen['command'] = command
                return SimpleNamespace(returncode=0)
            with self.subTest(script=name), \
                    mock.patch.object(module, 'load_config', return_value=cfg), \
                    mock.patch.object(module, 'find_key', return_value=self.body), \
                    mock.patch.object(module.AppAuth, 'token', return_value='t'), \
                    mock.patch.object(module.subprocess, 'run', fake_run), \
                    mock.patch.object(redact, '_syslog', logged.append), \
                    mock.patch('sys.stderr', io.StringIO()) as err:
                command = ['gh', 'issue', 'comment', '1', '--body-file', str(self.body)]
                self.assertEqual(module.main(['--allow-host-details', '--', *command]), 0)
                self.assertEqual(seen['command'], command)
                self.assertEqual(len(logged), 1)
                self.assertIn(f'{name}: --allow-host-details', logged[0])
                self.assertIn(logged[0], err.getvalue())


if __name__ == '__main__':
    unittest.main()
