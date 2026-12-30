"""ops/ (issue #402), its layout and declarative files (#1017, split from tests/test_ops.py,
#977): the files of ops/, the manifests of the GitHub Apps, the units and templates, put_file and
put_shared_template of ops/lib.sh, the versions of the shared files, the cleanup of the shared
/tmp and the fakes of the host the other tests of ops/ use.

The shared constants, functions and ``OpsTestCase`` are in ``tests/helpers/ops.py``.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

from devloop import agentuser, apps
from devloop.config import load_config
from helpers import devloop_project
from helpers.ops import (AGENT, BASH, FAKE_AGENT, FAKE_SUPERVISOR, GROUP, LEVEL, ME, OPS, PREFIX,
                         REQUIRED, ROOT, SCRIPTS, SHARED_TMP_SECTION, SUDO_FLAVORS, OpsTestCase,
                         highest, host_maintenance, manifest, render, supervisor_token)


class LayoutTests(unittest.TestCase):
    def test_ops_has_the_guide_the_scripts_and_the_declarative_files(self):
        for name in ('README.md', 'params.env.example', 'lib.sh',
                     'host/setup-devloop.sh', 'host/setup-supervisor.sh', 'host/devloop.service',
                     'host/sudoers-supervisor', 'host/config.local.toml.example',
                     'host/setup-agent-user.sh', 'host/sudoers-agent',
                     'host/setup-project.sh', 'host/apply-params.sh',
                     'host/check-host.sh', 'host/clean-agent-tmp.sh', 'host/migrate.md',
                     'host/start-role.sh',
                     'host/role-wait.sh', 'host/role-watchdog.sh',
                     'host/devloop-role-watchdog@.service', 'host/devloop-role-watchdog@.timer',
                     'host/devloop-role-watchdog-failed@.service',
                     'host/role-watchdog-project.conf', 'host/role-sentinel.sh',
                     'host/devloop-role-sentinel@.service',
                     'host/devloop-role-sentinel-failed@.service',
                     'host/role-sentinel-project.conf',
                     'host/mailbox.sh', 'host/devloop-mailbox-prune@.service',
                     'host/devloop-mailbox-prune@.timer', 'host/mailbox-prune-project.conf',
                     'host/devloop-command', 'host/devloop-command-project',
                     'github/create-apps.sh', 'github/ruleset-main.json', 'github/tokens.md',
                     *(f'github/apps/{role}.json' for role in REQUIRED)):
            self.assertTrue((OPS / name).is_file(), name)

    def test_the_scripts_are_bash(self):
        # The guide runs them with `bash <script>`; the shebang says which shell they need.
        for script in SCRIPTS:
            first = (OPS / script).read_text().splitlines()[0]
            self.assertEqual(first, '#!/usr/bin/env bash', script)

    def test_no_secret_in_ops(self):
        secret = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{20,}'
                            r'|github_pat_[A-Za-z0-9_]{20,}|client_secret|webhook_secret')
        for path in OPS.rglob('*'):
            if path.is_file():
                self.assertNotIn(path.suffix, {'.pem', '.key'}, path)
                self.assertIsNone(secret.search(path.read_text()), path)

    def test_the_local_params_stay_out_of_git(self):
        if not (ROOT / '.git').exists():
            self.skipTest('not a git checkout')
        done = subprocess.run(['git', 'check-ignore', '-q', 'ops/params.env'], cwd=ROOT)
        self.assertEqual(done.returncode, 0)

    @unittest.skipIf(BASH is None, 'bash is not installed')
    def test_the_scripts_pass_bash_n(self):
        for script in ('lib.sh', *SCRIPTS):
            done = subprocess.run([BASH, '-n', str(OPS / script)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, f'{script}: {done.stderr}')

    # A permission probe run as another user through check_as, as_user or sudo with test or [ as
    # the command: /usr/bin/test of uutils (Ubuntu 26.04's) ignores the ACLs (#554). What a
    # quoted `bash -c '…'` holds is bash's builtin, which honours them, so quotes are dropped.
    PROBE_AS_USER = re.compile(r'(?:\bcheck_as|\bas_user|\bsudo)\b.*(?:^|\s)'
                               r'(?:/usr/bin/|/bin/)?(?:test|\[)\s+-[rwx]\b')

    @classmethod
    def probes_as_user(cls, text):
        lines = text.replace('\\\n', ' ').splitlines()
        return [line.strip() for line in lines
                if cls.PROBE_AS_USER.search(re.sub(r"'[^']*'", "''", line))]

    def test_no_permission_probe_as_another_user_runs_usr_bin_test(self):
        # The pattern catches the probes #554 replaced, and not bash's builtin.
        self.assertTrue(self.probes_as_user(
            'check_as "$U" "$U legge $LOG" test -r "$LOG"\n'))
        self.assertTrue(self.probes_as_user(
            'check_as "$U" "$U legge $F" \\\n        test -r "$F"\n'))
        self.assertTrue(self.probes_as_user('sudo -u "$U" -H -- /usr/bin/test -w "$F"\n'))
        self.assertTrue(self.probes_as_user('as_user "$U" [ -x "$F" ]\n'))
        self.assertFalse(self.probes_as_user(
            'check_as "$U" "$U legge $F" /usr/bin/bash -c \'[ -r "$1" ]\' _ "$F"\n'))
        for path in sorted(OPS.rglob('*.sh')):
            with self.subTest(path=str(path.relative_to(OPS))):
                self.assertEqual(self.probes_as_user(path.read_text(encoding='utf-8')), [])

    def test_the_guide_explains_another_project_and_the_migration(self):
        guide = ' '.join((OPS / 'README.md').read_text().split())
        for phrase in ('## Un altro progetto', '**devloop nel repository gestito**',
                       "**Sorgente dell'installazione a parte** (ADR 0006, R1)", '`SOURCE_REF`',
                       '`scripts/devloop-pinned`', '`core/`', '`review_policy.sensitive_path_lists`',
                       'devloop/prompts/',
                       '## Migrazione su un\'altra macchina', 'host/migrate.md',
                       'Ubuntu 26.04 LTS su aarch64', 'shellcheck', 'tokens.md'):
            self.assertIn(phrase, guide)
        migrate = (OPS / 'host/migrate.md').read_text()
        for phrase in ('ledger-open-turns.json', 'model-unavailability.json', 'activity.json',
                       'config.local.toml', 'turn-journal.jsonl', '~/supervisor',
                       'memory', '--project-config .devloop/project.toml',
                       '--local-config .devloop/config.local.toml pin origin/main',
                       'mai due dispatcher attivi', 'systemctl stop'):
            self.assertIn(phrase, migrate)

    def test_the_guide_completes_the_manifest_flow_before_the_installation(self):
        # The manifest flow ends with the exchange of the code (POST /app-manifests/<code>/
        # conversions, within an hour); its answer holds the private key, which goes to key_dir.
        guide = ' '.join((OPS / 'README.md').read_text().split())
        exchange = guide.index('https://api.github.com/app-manifests/$CODE/conversions')
        self.assertIn('entro un\'ora', guide)
        self.assertIn('umask 077', guide)
        self.assertIn('rm -rf "$work"', guide)
        self.assertLess(exchange, guide.index('*Install App*'))
        self.assertNotIn('non serve, l\'app è già creata', guide)

    def test_the_devloop_guide_links_the_ops_guide(self):
        self.assertIn('(../../ops/README.md)', (ROOT / 'docs/devloop/guide.md').read_text())


class InstallationPathsTests(unittest.TestCase):
    """#835: ops/host/migrate.md and the tests of ops/ (tests/test_ops.py, split by topic from
    #1017 to #1030 into this file and the others of FILES) name no path of a real installation
    under root's home, nor a temporary directory of a past step with the old name of the project;
    the placeholders of migrate.md stand for them, and the documented defaults stay."""

    FILES = ('ops/host/migrate.md', 'tests/helpers/ops.py', 'tests/test_ops_runbooks.py',
             'tests/test_ops_files.py', 'tests/test_ops_migrate_guides.py',
             'tests/test_ops_upgrade_guides.py', 'tests/test_ops_setup_roles.py',
             'tests/test_ops_setup_project.py', 'tests/test_ops_command_pause.py',
             'tests/test_ops_command_role.py', 'tests/test_ops_check_host.py',
             'tests/test_ops_check_host_clis.py', 'tests/test_ops_check_host_roles.py',
             'tests/test_ops_check_host_keys.py', 'tests/test_ops_wait.py',
             'tests/test_ops_mailbox.py', 'tests/test_ops_watchdog.py',
             'tests/test_ops_start_role.py', 'tests/test_ops_notify_mailbox.py',
             'tests/test_ops_role_switch_recovery.py', 'tests/test_ops_tmux_groups.py',
             'tests/test_ops_tmp_names.py')
    # A path under root's home: /root followed by a name, not the bare prefix of a list.
    ROOT_HOME = re.compile(r'(?<![\w./-])/root/[\w.-]')
    # A temporary directory with the old name of the project.
    OLD_TMP = re.compile(r'(?<![\w./-])(?:/var)?/tmp/[\w./-]*ssdlc')

    def found(self, text):
        return [m.group(0) for p in (self.ROOT_HOME, self.OLD_TMP) for m in p.finditer(text)]

    def test_no_path_of_the_installation(self):
        for name in self.FILES:
            with self.subTest(file=name):
                self.assertEqual(self.found((ROOT / name).read_text(encoding='utf-8')), [])

    def test_the_check_finds_a_path_put_back(self):
        # Synthetic paths of both kinds, built in pieces so this file does not contain them.
        for path in ('/ro' + 'ot/esempio/devloop', '/tm' + 'p/ssdlc' + '-esempio',
                     '/var/tm' + 'p/esempio/ssdlc'):
            with self.subTest(path=path):
                self.assertNotEqual(self.found(f'cd {path}\n`{path}/ops`'), [])
        # Not the placeholders, the documented defaults, a bare prefix of a list or a file of
        # the host named root.
        for text in ('<checkout>/ops/host/setup-devloop.sh', '<tmp>/r3', '<lavoro>/copie',
                     '/home/devloop/devloop', '$DEVLOOP_HOME', "('/home/', '/ro" + "ot/')",
                     '/var/spool/cron/crontabs/root', '/tmp/x'):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [])

    def test_the_defaults_and_the_placeholders_stay(self):
        migrate = (ROOT / 'ops/host/migrate.md').read_text(encoding='utf-8')
        for kept in ('/home/devloop/devloop', '/home/supervisor/devloop', 'ops/host/',
                     '**Segnaposto dei comandi.**', '`<checkout>`', '`<lavoro>`', '`<tmp>`'):
            with self.subTest(kept=kept):
                self.assertIn(kept, migrate)


class ManifestTests(unittest.TestCase):
    """The manifests of ops/github/apps cover what devloop/apps.py asks for each role."""

    def test_each_manifest_covers_the_permissions_devloop_asks_for_its_role(self):
        for role, needs in REQUIRED.items():
            granted = manifest(role)['default_permissions']
            for need in needs:
                for name, level in need.items():
                    self.assertIn(name, granted, f'{role}: {name}')
                    self.assertGreaterEqual(LEVEL[granted[name]], LEVEL[level], f'{role}: {name}')

    def test_no_workflows_to_the_implementer_and_no_contents_write_to_the_roles(self):
        self.assertNotIn('workflows', manifest('implementer')['default_permissions'])
        # #717: the apps of the roles read the contents, for the clone of a private repository,
        # and never write them.
        self.assertEqual(manifest('supervisor')['default_permissions']['contents'], 'read')
        for role in REQUIRED:  # no app pushes workflows or administers the repository
            granted = manifest(role)['default_permissions']
            self.assertNotIn('workflows', granted, role)
            self.assertNotIn('administration', granted, role)

    def test_the_retired_coordinator_has_no_manifest(self):
        # #966 (ADR 0013, step 5): no app of the coordinator to create.
        self.assertFalse((OPS / 'github/apps/coordinator.json').exists())
        self.assertNotIn('coordinator', REQUIRED)

    def test_the_supervisor_reads_with_its_app_and_reads_the_contents(self):
        # #643 (S2): the supervisor reads GitHub with its app: actions, checks and statuses to
        # read; #717: contents to read; exactly what scripts/supervisor-token.py may ask, and the
        # read permissions only with an explicit --perm.
        granted = manifest('supervisor')['default_permissions']
        self.assertEqual(granted, {'issues': 'write', 'pull_requests': 'write',
                                   'metadata': 'read', 'actions': 'read', 'checks': 'read',
                                   'statuses': 'read', 'contents': 'read'})
        self.assertEqual(granted, highest(supervisor_token().ALLOWED))
        self.assertEqual(supervisor_token().DEFAULT, {'issues': 'write', 'pull_requests': 'write'})

    def test_contents_read_to_the_roles_is_documented_with_when_it_is_needed(self):
        # #717: where the manifests and the rules of the tokens of the roles are described, that
        # contents: read is needed only for a private managed repository.
        agents = ' '.join((ROOT / 'AGENTS.md').read_text(encoding='utf-8').split())
        self.assertIn('**`contents: read` alle app di ruolo serve solo per un repository gestito '
                      'privato** (#717)', agents)
        self.assertIn('Per un repository pubblico, compreso quello di devloop, non serve', agents)
        readme = ' '.join((OPS / 'README.md').read_text(encoding='utf-8').split())
        self.assertIn('**Quando serve `contents: read` alle app di ruolo** (#717)', readme)
        self.assertIn('un insieme di app usato solo per repository pubblici può non averlo',
                      readme)
        reference = ' '.join((ROOT / 'docs/devloop/reference.md').read_text(
            encoding='utf-8').split())
        self.assertIn('#### The clone of a role', reference)
        self.assertIn('**When the permission is needed.** `contents: read` to the role apps is '
                      'needed only for a private managed repository.', reference)
        for role in ('supervisor',):
            runbook = ' '.join((ROOT / f'docs/devloop/roles/{role}.md').read_text(
                encoding='utf-8').split())
            with self.subTest(role=role):
                self.assertIn('--perm contents=read -- python3 scripts/role-git.py fetch '
                              '<your clone>', runbook)
                self.assertIn('Never ask `contents=read` for anything else.', runbook)

    def test_no_personal_token_for_the_roles(self):
        # #643: no fine-grained token of gh for the supervisor.
        tokens = (OPS / 'github/tokens.md').read_text(encoding='utf-8')
        self.assertNotIn('## Token di sola lettura del supervisore', tokens)
        for script in ('setup-supervisor.sh',):
            source = (OPS / 'host' / script).read_text(encoding='utf-8')
            self.assertNotIn('token fine-grained', source, script)
            self.assertNotIn('tokens.md', source, script)

    def page_manifests(self):
        page = (OPS / 'github/create-apps.html').read_text(encoding='utf-8')
        match = re.search(r'<script type="application/json" id="devloop-manifests">\n(.*?)'
                          r'</script>', page, re.S)
        self.assertIsNotNone(match)
        return page, json.loads(match.group(1))

    def test_the_generic_page_holds_the_manifests_of_the_repository(self):
        # #643: the static page of the apps composes in the browser the manifests of
        # ops/github/apps, which it holds: the same, one per role, and the order of APPS.
        page, manifests = self.page_manifests()
        files = {path.stem: json.loads(path.read_text())
                 for path in (OPS / 'github/apps').glob('*.json')}
        self.assertEqual(manifests, files)
        order = re.search(r"const ORDER = \[(.*?)\];", page, re.S).group(1)
        self.assertEqual(sorted(re.findall(r"'([a-z-]+)'", order)), sorted(files))
        example = (OPS / 'params.env.example').read_text()
        apps_default = re.search(r'^# APPS="(.*)"$', example, re.M).group(1).split()
        self.assertEqual(re.findall(r"'([a-z-]+)'", order), apps_default)

    def test_the_generic_page_asks_three_fields_and_reaches_nothing_but_github(self):
        # #643: the prefix of the set, the repository of return and the type of owner; the
        # values of the parameters; the apps the set already has, chosen by hand; no credential,
        # no call before a button, no resource out of the page; the exchange of the code stays on
        # the host.
        page, _ = self.page_manifests()
        for field in ('id="prefix"', 'id="repo"', 'id="owner"', 'value="user"', 'value="org"',
                      "'APP_PREFIX=' + prefix", "'APPS=\"' + missing.join(' ')",
                      "L'insieme l'ha già", 'NAME_MAX = 34',
                      "'https://github.com/organizations/'", "'https://github.com/settings/apps/new'",
                      "field.name = 'manifest'", "split('@REPO@').join(repo)",
                      'manifest.name = prefix + role'):
            self.assertIn(field, page)
        self.assertIn("form-action https://github.com", page)
        self.assertIn("default-src 'none'", page)
        self.assertNotRegex(page, r'\b(?:src|href)\s*=\s*["\']?(?:https?:)?//')
        self.assertNotRegex(page, r'\bfetch\(|XMLHttpRequest|localStorage|document\.cookie')
        text = ' '.join(page.split())
        self.assertIn('scambio del <code>code</code> sull\'host', text)
        # The same rules of ops/lib.sh for the prefix, the repository and the name of the set.
        lib = (OPS / 'lib.sh').read_text()
        self.assertIn(r'APP_PREFIX =~ ^[a-z0-9-]*$', lib)
        self.assertIn(r'const PREFIX_RE = /^[a-z0-9-]*$/;', page)
        self.assertIn(r'REPO =~ ^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$', lib)
        self.assertIn(r'const REPO_RE = /^[A-Za-z0-9-]+\/[A-Za-z0-9._-]+$/;', page)
        self.assertIn(r'APP_SET =~ ^[a-z0-9]([a-z0-9-]{0,18}[a-z0-9])?$', lib)
        self.assertIn(r'const SET_RE = /^[a-z0-9]([a-z0-9-]{0,18}[a-z0-9])?$/;', page)
        # The guide points to it, and create-apps.sh stays for whoever prefers it.
        guide = (OPS / 'README.md').read_text()
        self.assertIn('github/create-apps.html', guide)
        self.assertIn('create-apps.sh', guide)

    def test_the_merger_only_merges(self):
        self.assertEqual(manifest('merger')['default_permissions'],
                         {'metadata': 'read', **apps.MERGE})

    def test_every_app_has_metadata_no_webhook_no_events_and_no_oauth(self):
        for role in REQUIRED:
            data = manifest(role)
            self.assertEqual(data['name'], role)
            self.assertEqual(data['default_permissions'].get('metadata'), 'read', role)
            self.assertFalse(data['hook_attributes']['active'], role)
            self.assertEqual(data['default_events'], [], role)
            self.assertFalse(data['public'], role)
            self.assertFalse(data['request_oauth_on_install'], role)
            self.assertNotIn('callback_urls', data, role)
            self.assertTrue(set(data['default_permissions'].values()) <= set(LEVEL), role)

    def test_the_configured_apps_have_a_manifest_and_the_prefix_of_params(self):
        params = (OPS / 'params.env.example').read_text()
        self.assertIn(f'APP_PREFIX={PREFIX}\n', params)
        # This repository's apps are in its overlay since ADR 0006, R6.
        cfg = load_config(ROOT / 'devloop/config.toml', devloop_project.OVERLAY,
                          devloop_project.PROJECT)
        self.assertTrue(cfg.apps)
        for actor, app in cfg.apps.items():
            self.assertTrue(app.slug.startswith(PREFIX), actor)
            role = app.slug[len(PREFIX):]
            self.assertIn(role, REQUIRED, actor)
            needs = {apps.DISPATCHER: REQUIRED['dispatcher'],
                     apps.MERGER: REQUIRED['merger'],
                     apps.SUPERVISOR: REQUIRED['supervisor']}.get(actor, AGENT)
            granted = manifest(role)['default_permissions']
            for need in needs:
                for name, level in need.items():
                    self.assertGreaterEqual(LEVEL.get(granted.get(name), 0), LEVEL[level],
                                            f'{actor}: {name}')

    def test_the_ruleset_keeps_the_required_checks_of_the_ci(self):
        ruleset = json.loads((OPS / 'github/ruleset-main.json').read_text())
        rules = {rule['type']: rule.get('parameters', {}) for rule in ruleset['rules']}
        self.assertIn('deletion', rules)
        self.assertIn('non_fast_forward', rules)
        self.assertEqual(sorted(rules['pull_request']['allowed_merge_methods']),
                         ['merge', 'rebase', 'squash'])
        checks = rules['required_status_checks']['required_status_checks']
        workflow = (ROOT / '.github/workflows/test.yml').read_text()
        for check in checks:
            self.assertEqual(check['integration_id'], 15368)
            self.assertIn(f'name: {check["context"]}\n', workflow)
        # The isolated recovery gate of the SSDLC engine left with it (ADR 0007, R1, #538).
        self.assertEqual({c['context'] for c in checks}, {'Unit Tests (Python 3.12)'})
        self.assertEqual(ruleset['bypass_actors'],
                         [{'actor_id': 5, 'actor_type': 'RepositoryRole', 'bypass_mode': 'always'}])
        guide = (OPS / 'README.md').read_text()
        self.assertIn('"dismiss_stale_reviews_on_push": true', guide)
        self.assertIn('"require_last_push_approval": true', guide)


class DeclarativeFileTests(unittest.TestCase):
    def test_the_unit_is_that_of_the_current_installation(self):
        unit = (OPS / 'host/devloop.service').read_text()
        for line in ('User=@DEVLOOP_USER@', 'WorkingDirectory=@DEVLOOP_CLONE@',
                     'Environment=PYTHONUNBUFFERED=1', 'Environment=PATH=@DEVLOOP_PATH@',
                     'ExecStart=@LAUNCHER_CMD@ run',
                     'StandardOutput=append:@STATE_PATH@/run.log',
                     'StandardError=append:@STATE_PATH@/run.log',
                     'KillMode=mixed', 'TimeoutStopSec=4200', 'Restart=on-failure',
                     'RestartSec=60',
                     # #978: devloop extends the stop while turns run, from the main process.
                     'NotifyAccess=main'):
            self.assertIn(line + '\n', unit)

    @staticmethod
    def directives(*names):
        """``{(section, key): value}`` of the unit files ``names`` in order, as systemd merges a
        drop-in over its unit: a later value of a key replaces the earlier one."""
        merged = {}
        for name in names:
            section = None
            for line in (OPS / 'host' / name).read_text().splitlines():
                if not line.strip() or line.startswith('#'):
                    continue
                if line.startswith('['):
                    section = line
                    continue
                key, value = line.split('=', 1)
                if key == 'Environment':
                    key, value = f'Environment {value.split("=", 1)[0]}', value
                merged[section, key] = value
        return merged

    def test_the_template_with_the_project_drop_in_is_the_unit(self):
        # ADR 0006, R8: devloop@<project> runs as devloop.service does, with the parameters of
        # its project in the drop-in. The OnFailure= of both (#593) names the instance of the
        # project: %i of the template, OPS_INSTANCE (_default) of the unit.
        instance = self.directives('devloop@.service', 'devloop-project.conf')
        unit = self.directives('devloop.service')
        self.assertEqual(instance.pop(('[Unit]', 'OnFailure')), 'devloop-failed@%i.service')
        self.assertEqual(unit.pop(('[Unit]', 'OnFailure')),
                         'devloop-failed@@OPS_INSTANCE@.service')
        self.assertEqual(instance, unit)
        template = self.directives('devloop@.service')
        self.assertEqual(template['[Unit]', 'Description'], 'devloop continuous loop (%i)')
        # Without the drop-in an instance has no command, user or directory: it cannot start.
        for key in ('ExecStart', 'User', 'WorkingDirectory'):
            self.assertNotIn(('[Service]', key), template)
        self.assertNotRegex((OPS / 'host/devloop@.service').read_text(), r'@[A-Z_]+@')

    def test_the_directory_of_the_repository_locks(self):
        text = (OPS / 'host/tmpfiles-devloop-repos.conf').read_text()
        body = [line for line in text.splitlines() if line.strip() and not line.startswith('#')]
        # Root's, of the group of the devloop users only, setgid and sticky.
        self.assertEqual(body, ['d @REPO_LOCK_DIR@ 3770 root @REPO_LOCK_GROUP@ -'])

    def test_the_sudoers_allows_only_the_listed_commands(self):
        text = (OPS / 'host/sudoers-supervisor').read_text()
        body = [line for line in text.replace('\\\n', ' ').splitlines()
                if line.strip() and not line.startswith('#')]
        self.assertEqual(body[0], 'Defaults>@DEVLOOP_USER@ always_set_home, '
                                  'secure_path="@DEVLOOP_PATH@"')
        as_devloop = [c.strip() for c in body[1].split('NOPASSWD:', 1)[1].split(',')]
        launcher = '@LAUNCHER_CMD@ '
        self.assertTrue(body[1].startswith('@SUPERVISOR_USER@ ALL=(@DEVLOOP_USER@) NOPASSWD:'))
        # #683: no watch, the wake-up reads the stream of the events as the supervisor.
        self.assertEqual(as_devloop, [launcher + args for args in (
            'status', 'status *', 'report *', 'direction', 'tick --dry-run',
            'pin *', 'notify *')])
        self.assertNotIn(' watch', text.replace('devloop watch', ''))
        as_root = [c.strip() for c in body[2].split('NOPASSWD:', 1)[1].split(',')]
        self.assertTrue(body[2].startswith('@SUPERVISOR_USER@ ALL=(root) NOPASSWD:'))
        self.assertEqual(as_root, ['/usr/bin/systemctl start @SERVICE_NAME@',
                                   '/usr/bin/systemctl stop @SERVICE_NAME@',
                                   '/usr/bin/systemctl restart @SERVICE_NAME@',
                                   '/usr/bin/systemctl status @SERVICE_NAME@ *'])
        # #1050: devloop's user, as root, only the script of the mailbox with send --to operator,
        # with no other argument: no --file, no --params, no other mailbox.
        self.assertEqual(' '.join(body[3].split()),
                         '@DEVLOOP_USER@ ALL=(root) NOPASSWD: /usr/bin/bash '
                         '@SUPERVISOR_OPS_DIR@/host/mailbox.sh send --to operator')
        self.assertEqual(len(body), 4)
        self.assertNotIn('config.local.toml', ' '.join(body))

    def test_the_agent_sudoers_allows_only_the_clis_bash_and_kill(self):
        # #415: devloop starts as the agent user only the CLIs, the test command and the kill of
        # a stopped group, with the environment it builds (SETENV) and in its own process group.
        # #742, ADR 0011: as root, only the helper of the turn units, without SETENV.
        text = (OPS / 'host/sudoers-agent').read_text()
        body = [line for line in text.replace('\\\n', ' ').splitlines()
                if line.strip() and not line.startswith('#')]
        self.assertEqual(body[0], 'Defaults>@AGENT_USER@ !use_pty, secure_path="@AGENT_PATH@"')
        self.assertEqual(body[1], 'Defaults!@TURN_HELPER@ !use_pty')
        self.assertTrue(body[2].startswith('@DEVLOOP_USER@ ALL=(@AGENT_USER@) NOPASSWD:SETENV:'))
        allowed = [c.strip() for c in body[2].split('SETENV:', 1)[1].split(',')]
        self.assertEqual(allowed, ['@AGENT_HOME@/.local/bin/claude',
                                   '@AGENT_HOME@/.local/bin/codex',
                                   '@AGENT_HOME@/.local/bin/agy', agentuser.BASH,
                                   agentuser.KILL])
        self.assertEqual(body[3], '@DEVLOOP_USER@ ALL=(root) NOPASSWD: @TURN_HELPER@')
        self.assertEqual(len(body), 4)

    def test_the_example_overlay_is_valid_for_devloop(self):
        example = (OPS / 'host/config.local.toml.example').read_text()
        # Every commented key and table, uncommented, is accepted by devloop's config.
        active = '\n'.join(line[2:] for line in example.splitlines()
                           if re.match(r'# (\[[a-z_.-]+\]|[a-z_]+ = )', line))
        # The table of the app of the control plane (#937), whose name has a hyphen, included.
        self.assertIn('[apps.control-plane]', active)
        self.assertIn('[merge]', active)
        self.assertEqual(tomllib.loads(example), {})
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / 'config.local.toml'
            overlay.write_text(active + '\n')
            # With this repository's project file, as on its host (ADR 0006, R3).
            cfg = load_config(ROOT / 'devloop/config.toml', overlay, devloop_project.PROJECT)
        self.assertEqual(cfg.repo, 'brushtyler/devloop')


class PutFileTests(unittest.TestCase):
    """put_file of ops/lib.sh, called the way the scripts call it: in an `if` or with `|| true`,
    where bash does not apply errexit to the function's body."""

    SCRIPT = '''
. "$OPS_LIB"
DRY_RUN=0
if put_file "$1" 644 "$2" contenuto; then echo scritto; else echo aggiornato; fi
put_file "$1" 644 "$2" contenuto || true
echo dopo
'''

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='ops-put-file-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def put_file(self, dest):
        env = dict(os.environ, OPS_LIB=str(OPS / 'lib.sh'), LC_ALL='C.UTF-8')
        return subprocess.run([BASH, '-c', self.SCRIPT, 'put-file-test', str(dest), ME],
                              capture_output=True, text=True, env=env, timeout=60)

    def test_a_new_file_is_written_and_a_rerun_leaves_it(self):
        dest = self.tmp / 'unit.service'
        done = self.put_file(dest)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(dest.read_text(), 'contenuto\n')
        self.assertEqual(oct(dest.stat().st_mode & 0o777), oct(0o644))
        self.assertIn('scritto\n', done.stdout)
        self.assertIn('è già aggiornato', done.stdout)
        self.assertIn('dopo', done.stdout)
        done = self.put_file(dest)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('aggiornato\n', done.stdout)
        self.assertNotIn('scritto\n', done.stdout)

    def test_a_failed_install_stops_the_script(self):
        # The parent directory is missing: install fails, and the script stops right there
        # instead of reporting the file as written.
        dest = self.tmp / 'missing' / 'sudoers.d' / 'devloop-supervisor'
        done = self.put_file(dest)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn(f'install non riesce a scrivere {dest}', done.stderr)
        self.assertNotIn('scritto', done.stdout)
        self.assertNotIn('dopo', done.stdout)
        self.assertFalse(dest.exists())

    def test_an_unknown_owner_stops_the_script(self):
        dest = self.tmp / 'unit.service'
        env = dict(os.environ, OPS_LIB=str(OPS / 'lib.sh'), LC_ALL='C.UTF-8')
        done = subprocess.run([BASH, '-c', self.SCRIPT, 'put-file-test', str(dest),
                               'opsdry-nouser'], capture_output=True, text=True, env=env,
                              timeout=60)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("l'utente opsdry-nouser non esiste", done.stderr)
        self.assertNotIn('dopo', done.stdout)
        self.assertFalse(dest.exists())


class PutSharedTemplateTests(unittest.TestCase):
    """put_shared_template of ops/lib.sh (#916), for real on temporary files: a file shared by
    the projects of the host is not replaced with an older version than the installed one, nor
    when the installed one has no readable version, unless with --replace-newer. The checkout is
    a temporary OPS_DIR whose model ``shared`` has the version of each test."""

    SCRIPT = '''
. "$OPS_LIB"
OPS_DIR=$1
DRY_RUN=$3
OPS_REPLACE_NEWER=$4
OPS_TEMPLATE_VARS=''
if put_shared_template "$2" 644 "$5" shared; then echo scritto; else echo lasciato; fi
echo "avvisi: $WARNINGS"
'''

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='ops-put-shared-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / 'ops/host').mkdir(parents=True)
        self.dest = self.tmp / 'installed'

    @staticmethod
    def text(version, body):
        line = '' if version is None else f'# devloop-shared-version: {version}\n'
        return f'# un file condiviso\n{line}{body}\n'

    def model(self, version):
        """The model of the checkout, with ``version`` (None: no version line)."""
        text = self.text(version, 'dal checkout')
        (self.tmp / 'ops/host/shared').write_text(text)
        return text

    def install(self, version, body='installato'):
        self.dest.write_text(self.text(version, body))
        return self.dest.read_text()

    def put(self, dry_run=False, replace=False):
        env = dict(os.environ, OPS_LIB=str(OPS / 'lib.sh'), LC_ALL='C.UTF-8')
        done = subprocess.run([BASH, '-c', self.SCRIPT, 'put-shared-test', str(self.tmp / 'ops'),
                               str(self.dest), '1' if dry_run else '0', '1' if replace else '0',
                               ME], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def kept(self, out, why):
        self.assertIn('lasciato\n', out)
        self.assertIn('avvisi: 1\n', out)
        self.assertIn(f'  ATTENZIONE: {self.dest} {why}: lo lascia com\'è e prosegue; per '
                      'sostituirlo, --replace-newer (ops/host/migrate.md, «Le versioni dei file '
                      'condivisi dell\'host (#916)»)\n', out)
        self.assertNotIn('scriverebbe', out)

    def test_an_installed_version_newer_than_the_checkout_stays_with_a_warning(self):
        self.model(2)
        installed = self.install(3)
        why = 'ha la versione 3, più recente della 2 di ops/host/shared di questo checkout'
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                self.kept(self.put(dry_run=dry_run), why)
                self.assertEqual(self.dest.read_text(), installed)
        # The versions are compared as numbers, not as text.
        self.model(9)
        installed = self.install(10)
        self.kept(self.put(), 'ha la versione 10, più recente della 9 di ops/host/shared di '
                              'questo checkout')
        self.assertEqual(self.dest.read_text(), installed)

    def test_with_replace_newer_a_newer_version_is_replaced_and_said(self):
        model = self.model(2)
        installed = self.install(3)
        said = (f'  {self.dest} ha la versione 3, più recente della 2 di ops/host/shared di questo '
                'checkout: lo sostituisce con quello di questo checkout (--replace-newer)\n')
        out = self.put(dry_run=True, replace=True)
        self.assertIn(said, out)
        self.assertIn(f'  [dry-run] scriverebbe {self.dest} (mode 644, proprietario {ME}):', out)
        self.assertIn('scritto\n', out)
        self.assertIn('avvisi: 0\n', out)
        self.assertEqual(self.dest.read_text(), installed)
        out = self.put(replace=True)
        self.assertIn(said, out)
        self.assertIn('scritto\n', out)
        self.assertEqual(self.dest.read_text(), model)

    def test_a_file_without_a_readable_version_stays_unless_replace_newer(self):
        model = self.model(2)
        why = ('non ha una versione leggibile (la riga # devloop-shared-version: N), '
               'ops/host/shared di questo checkout ha la 2')
        for version in (None, '0', '01', '-1', 'due', '2 ', '1234567890'):
            with self.subTest(version=version):
                installed = self.install(version)
                for dry_run in (True, False):
                    self.kept(self.put(dry_run=dry_run), why)
                    self.assertEqual(self.dest.read_text(), installed)
                out = self.put(replace=True)
                self.assertIn(f'  {self.dest} {why}: lo sostituisce con quello di questo '
                              'checkout (--replace-newer)\n', out)
                self.assertEqual(self.dest.read_text(), model)

    OLD_SETUP = '''
. "$OPS_LIB"
OPS_DIR=$1
DRY_RUN=0
OPS_TEMPLATE_VARS=''
put_template "$2" 644 "$3" shared
'''

    def test_after_a_setup_without_versions_replace_newer_restores_the_newest(self):
        # #916, the setup from a tag from before #916: its put_template replaces the installed
        # file, which has a version, with the model of the tag, without one. The setup from the
        # newest checkout then keeps it with a warning, and restores its model only with
        # --replace-newer, as ops/host/migrate.md says.
        model = self.model(2)
        self.assertIn('scritto\n', self.put())
        self.assertEqual(self.dest.read_text(), model)
        old = self.tmp / 'old'
        (old / 'ops/host').mkdir(parents=True)
        (old / 'ops/host/shared').write_text(self.text(None, 'dal tag'))
        env = dict(os.environ, OPS_LIB=str(OPS / 'lib.sh'), LC_ALL='C.UTF-8')
        done = subprocess.run([BASH, '-c', self.OLD_SETUP, 'old-setup-test', str(old / 'ops'),
                               str(self.dest), ME], capture_output=True, text=True, env=env,
                              timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        tagged = self.dest.read_text()
        self.assertEqual(tagged, self.text(None, 'dal tag'))
        why = ('non ha una versione leggibile (la riga # devloop-shared-version: N), '
               'ops/host/shared di questo checkout ha la 2')
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                self.kept(self.put(dry_run=dry_run), why)
                self.assertEqual(self.dest.read_text(), tagged)
        said = (f'  {self.dest} {why}: lo sostituisce con quello di questo checkout '
                '(--replace-newer)\n')
        out = self.put(dry_run=True, replace=True)
        self.assertIn(said, out)
        self.assertEqual(self.dest.read_text(), tagged)
        out = self.put(replace=True)
        self.assertIn(said, out)
        self.assertIn('scritto\n', out)
        self.assertEqual(self.dest.read_text(), model)
        # The last setup without the option: no warning any more.
        out = self.put()
        self.assertIn(f'  ok: {self.dest} è già aggiornato\n', out)
        self.assertIn('avvisi: 0\n', out)

    def test_an_equal_or_older_version_is_replaced_as_before(self):
        # As put_template: a different content is written, the same one is left, no warning.
        model = self.model(10)
        for version in (10, 9, 1):
            for dry_run in (True, False):
                with self.subTest(version=version, dry_run=dry_run):
                    installed = self.install(version)
                    out = self.put(dry_run=dry_run)
                    self.assertIn('scritto\n', out)
                    self.assertIn('avvisi: 0\n', out)
                    self.assertNotIn('--replace-newer', out)
                    self.assertEqual(self.dest.read_text(), installed if dry_run else model)
        out = self.put()
        self.assertIn(f'  ok: {self.dest} è già aggiornato\n', out)
        self.assertIn('lasciato\n', out)
        self.assertIn('avvisi: 0\n', out)
        # A missing file is installed.
        self.dest.unlink()
        out = self.put()
        self.assertIn('scritto\n', out)
        self.assertEqual(self.dest.read_text(), model)


class SharedFileVersionTests(OpsTestCase):
    """The versions of the files shared by the projects of the host (#916): the devloop command
    and the two units of the maintenance, in setup-devloop.sh and setup-project.sh run with
    --dry-run from this checkout, with installed copies newer than it."""

    # ops/host/<file>: its version and the sha256 of its content at that version.
    VERSIONS = {
        'devloop-command':
            (9, '324f414646b8fcbcdb03f619df38e37624b81c2575e7f3ffa0de226ab41d86b2'),
        'devloop-maintenance@.service':
            (1, '018d9777dd1e2b0c0819c3117090d52aff52a9c5a504394358a1bc43836acd3b'),
        'devloop-maintenance@.timer':
            (1, 'ccaca625a760e3fc8199fb9b0ba4fef3d94c4398dcb1cd82724bf236f17d1bf7'),
    }

    def test_each_change_of_a_shared_file_raises_its_version(self):
        # The setup compares the versions only: a change without a higher version would let an
        # older copy with the same version replace a newer one.
        import hashlib
        for name, (version, digest) in self.VERSIONS.items():
            with self.subTest(file=name):
                data = (OPS / 'host' / name).read_bytes()
                lines = [line for line in data.decode().splitlines()
                         if line.startswith('# devloop-shared-version: ')]
                self.assertEqual(lines, [f'# devloop-shared-version: {version}'])
                self.assertEqual(
                    hashlib.sha256(data).hexdigest(), digest,
                    f'ops/host/{name} changed: raise its devloop-shared-version by 1, then '
                    'update its version and sha256 in SharedFileVersionTests.VERSIONS (#916)')

    def files(self):
        """Each shared file: where the parameters of the tests install it, and its model."""
        return {self.tmp / 'bin-root/devloop': 'devloop-command',
                self.tmp / 'systemd/devloop-maintenance@.service': 'devloop-maintenance@.service',
                self.tmp / 'systemd/devloop-maintenance@.timer': 'devloop-maintenance@.timer'}

    def install(self, path, model, version=None, extra=''):
        """``model`` rendered with the parameters of the tests, in ``path``, with ``version``
        in place of its own (the same with None) and ``extra`` at the end."""
        text = render(f'host/{model}', {'DEVLOOP_COMMAND': str(self.tmp / 'bin-root/devloop'),
                                        'DEVLOOP_PROJECTS_DIR':
                                            str(self.tmp / 'etc-devloop/projects')})
        if version is not None:
            text = re.sub(r'(?m)^# devloop-shared-version: \d+$',
                          f'# devloop-shared-version: {version}', text)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + extra)

    def setup(self, *args, script='host/setup-devloop.sh'):
        params = self.params(DEVLOOP_USER='opsdry-nouser')
        done = self.run_script(script, '--dry-run', '--params', str(params), *args)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])
        return done.stdout

    def test_a_newer_installed_copy_stays_and_replace_newer_replaces_it(self):
        for path, model in self.files().items():
            version = self.VERSIONS[model][0]
            self.install(path, model, version + 1)
        for path, model in self.files().items():
            version = self.VERSIONS[model][0]
            why = (f'{path} ha la versione {version + 1}, più recente della {version} di '
                   f'ops/host/{model} di questo checkout')
            with self.subTest(file=model):
                out = self.setup()
                self.assertIn(f'  ATTENZIONE: {why}: lo lascia com\'è e prosegue; per '
                              'sostituirlo, --replace-newer', out)
                self.assertNotIn(f'scriverebbe {path} ', out)
                # The setup goes on with the rest.
                self.assertIn('==> Chiavi delle GitHub App', out)
                self.assertIn('==> Fatto', out)
                out = self.setup('--replace-newer')
                self.assertIn(f'  {why}: lo sostituisce con quello di questo checkout '
                              '(--replace-newer)\n', out)
                self.assertIn(f'[dry-run] scriverebbe {path} (mode', out)
                self.assertNotIn(f'ATTENZIONE: {path} ', out)

    def test_files_without_the_version_line_stay_until_replace_newer(self):
        # #916: the three files as the setup from a tag from before #916 leaves them, without the
        # version line. The setup from this checkout keeps them with a warning each, and replaces
        # them only with --replace-newer: the recovery of ops/host/migrate.md.
        for path, model in self.files().items():
            self.install(path, model)
            path.write_text(re.sub(r'(?m)^# devloop-shared-version: \d+\n', '',
                                   path.read_text()))
        out = self.setup()
        replaced = self.setup('--replace-newer')
        for path, model in self.files().items():
            version = self.VERSIONS[model][0]
            why = (f'{path} non ha una versione leggibile (la riga # devloop-shared-version: N), '
                   f'ops/host/{model} di questo checkout ha la {version}')
            with self.subTest(file=model):
                self.assertIn(f'  ATTENZIONE: {why}: lo lascia com\'è e prosegue; per '
                              'sostituirlo, --replace-newer', out)
                self.assertNotIn(f'scriverebbe {path} ', out)
                self.assertIn(f'  {why}: lo sostituisce con quello di questo checkout '
                              '(--replace-newer)\n', replaced)
                self.assertIn(f'[dry-run] scriverebbe {path} (mode', replaced)
                self.assertNotIn(f'ATTENZIONE: {path} ', replaced)
        self.assertIn('==> Fatto', out)

    def test_an_equal_version_behaves_as_before(self):
        for path, model in self.files().items():
            self.install(path, model)
        out = self.setup()
        for path, model in self.files().items():
            with self.subTest(file=model):
                self.assertIn(f'  ok: {path} è già aggiornato\n', out)
                self.assertNotIn(f'ATTENZIONE: {path} ', out)
        for path, model in self.files().items():
            self.install(path, model, extra='# cambiato a mano\n')
        out = self.setup()
        for path, model in self.files().items():
            with self.subTest(file=model):
                self.assertIn(f'[dry-run] scriverebbe {path} (mode', out)
                self.assertNotIn(f'ATTENZIONE: {path} ', out)


def old(path, days):
    """Set the modification time of ``path`` (not of what a link leads to) ``days`` ago."""
    when = time.time() - days * 86400
    os.utime(path, (when, when), follow_symlinks=False)


def shared_tmp(root):
    """A ``/tmp`` of the host under ``root`` (OPS_HOST_ROOT) as the turns leave it (#787), all of
    the user of the tests: the caches of Jest, Node and V8, old and new; another directory, old;
    a file and a link with the name of a cache; a link to a directory outside ``/tmp``, and one
    inside a cache. Returns the directory outside ``/tmp``, which the links lead to."""
    tmp = root / 'tmp'
    tmp.mkdir(parents=True)
    outside = root / 'keep'
    outside.mkdir()
    (outside / 'precious').write_text('stays\n')
    for name in ('jest_0a1b', 'node-compile-cache', 'v8-compile-cache-1000', 'pr12-pg.x'):
        (tmp / name).mkdir()
        (tmp / name / 'entry').write_text('cache\n')
    (tmp / 'jest_0a1b' / 'outside').symlink_to(outside)
    (tmp / 'jest_file').write_text('a file, not a directory\n')
    (tmp / 'jest_link').symlink_to(outside)
    old(tmp / 'jest_0a1b', 10)
    old(tmp / 'pr12-pg.x', 8)
    old(tmp / 'jest_link', 30)
    return outside


class SharedTmpTests(OpsTestCase):
    """#787: the /tmp shared by the users of the host. check-host.sh warns for a tmpfs over the
    threshold and for the old directories of the agent user; clean-agent-tmp.sh removes the
    caches of the agent user only in the maintenance, with the service stopped and no process of
    that user."""

    def lib(self, command, *args):
        env = dict(os.environ, OPS_HOST_ROOT=str(self.host_root), LC_ALL='C.UTF-8')
        return subprocess.run([BASH, '-c', f'. {OPS / "lib.sh"}; {command}', '_', *args],
                              capture_output=True, text=True, env=env, timeout=60)

    def test_the_directories_of_the_agent_user_in_tmp(self):
        # The old ones (more than 7 days): directories only, of the user, not a link, whatever
        # the name; the caches: only the directories jest_* and *-compile-cache*, of any age.
        shared_tmp(self.host_root)
        # Each one terminated by NUL (R2-1 of PR #868).
        done = self.lib('shared_tmp_dirs "$1" 7', ME)
        self.assertEqual((done.returncode, done.stdout),
                         (0, '/tmp/jest_0a1b\0/tmp/pr12-pg.x\0'))
        done = self.lib('shared_tmp_dirs "$1"', ME)
        self.assertEqual((done.returncode, done.stdout),
                         (0, '/tmp/jest_0a1b\0/tmp/node-compile-cache\0'
                             '/tmp/v8-compile-cache-1000\0'))
        # Another user's are not the agent user's.
        other = 'root' if ME != 'root' else 'daemon'
        self.assertEqual(self.lib('shared_tmp_dirs "$1"', other).stdout, '')
        # No /tmp, nothing; a user find does not know, a failure.
        shutil.rmtree(self.host_root / 'tmp')
        self.assertEqual((self.lib('shared_tmp_dirs "$1" 7', ME).returncode,
                          self.lib('shared_tmp_dirs "$1" 7', ME).stdout), (0, ''))
        (self.host_root / 'tmp').mkdir()
        self.assertEqual(self.lib('shared_tmp_dirs opsdry-nobody-787').returncode, 1)

    def test_check_host_names_each_old_directory_of_the_agent_user(self):
        # The message of each old directory, as check-host.sh composes it: the lines of
        # shared_tmp_dirs with the days and the cleanup.
        text = (OPS / 'host/check-host.sh').read_text(encoding='utf-8')
        self.assertIn("mapfile -d '' tmp_old < <(shared_tmp_dirs \"$AGENT_USER\" "
                      '"$SHARED_TMP_MAX_DAYS")', text)
        self.assertIn('warn "$(shared_tmp_shown "$entry") è una directory di $AGENT_USER non '
                      'modificata da più di '
                      '$SHARED_TMP_MAX_DAYS giorni: un residuo dei turni o dei loro test; le cache '
                      '(${AGENT_TMP_CACHES[*]}) le toglie clean-agent-tmp.sh a loop fermo, il resto '
                      "l'operatore ($CLEAN_AGENT_TMP)\"", text)
        self.assertIn(f'CLEAN_AGENT_TMP="ops/host/migrate.md, «{SHARED_TMP_SECTION}»"', text)
        lib = (OPS / 'lib.sh').read_text(encoding='utf-8')
        for line in ('SHARED_TMP=/tmp\n', 'SHARED_TMP_MAX_PERCENT=80\n', 'SHARED_TMP_MAX_DAYS=7\n',
                     "AGENT_TMP_CACHES=('jest_*' '*-compile-cache*')\n"):
            self.assertIn(line, lib)

    # clean-agent-tmp.sh ----------------------------------------------------------------------
    def clean(self, *args, maintenance=True, service='inactive', processes=False, root=True):
        """clean-agent-tmp.sh with ``args``, the user of the tests as the agent user, in a fake
        host: the maintenance of the project (root's file), the service in state ``service``,
        processes of the agent user or not; with ``root``, as root for ``require_root`` only."""
        params = self.params(DEVLOOP_USER='opsdry-devloop', SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=ME)
        rest = self.tmp / 'coordination/rest'
        rest.mkdir(parents=True, exist_ok=True)
        (rest / 'maintenance').unlink(missing_ok=True)
        if maintenance:
            host_maintenance(self, rest, 1764115200, 1764122400)
        self.shim('systemctl', f'[ "$1" = is-active ] && echo {service}\n'
                               f'[ {service} = active ]')
        self.shim('pgrep', f'exit {0 if processes else 1}')
        real_id = shutil.which('id') or '/usr/bin/id'
        (self.bin / 'id').unlink(missing_ok=True)
        if root:
            self.shim('id', f'if [ $# -eq 1 ] && [ "$1" = -u ]; then echo 0; exit 0; fi\n'
                            f'exec {shlex.quote(real_id)} "$@"')
        return self.run_script('host/clean-agent-tmp.sh', '--params', str(params), *args)

    def remaining(self):
        return sorted(p.name for p in (self.host_root / 'tmp').iterdir())

    def test_clean_removes_only_the_caches_of_the_agent_user(self):
        outside = shared_tmp(self.host_root)
        done = self.clean('--dry-run')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        tmp = self.host_root / 'tmp'
        for name in ('jest_0a1b', 'node-compile-cache', 'v8-compile-cache-1000'):
            self.assertIn(f'  [dry-run] rm -rf --one-file-system -- {tmp / name}\n', done.stdout)
        self.assertEqual(done.stdout.count('[dry-run] rm '), 3)
        self.assertIn('  fatto (--dry-run: niente tolto)\n', done.stdout)
        before = self.remaining()
        self.assertEqual(len(before), 6)
        done = self.clean()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('  ok: in manutenzione dal 2025-11-26T00:00:00Z', done.stdout)
        self.assertIn('  ok: devloop è fermo (inactive)\n', done.stdout)
        self.assertIn(f'  ok: nessun processo di {ME} in corso\n', done.stdout)
        # The other directory, the file and the link with the names of caches stay; what the
        # links lead to, inside a cache or not, stays.
        self.assertEqual(self.remaining(), ['jest_file', 'jest_link', 'pr12-pg.x'])
        self.assertEqual((outside / 'precious').read_text(), 'stays\n')
        self.assertTrue((tmp / 'jest_link').is_symlink())
        # Nothing left to remove: a second run says so.
        done = self.clean()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'  ok: nessuna cache di {ME} in /tmp\n', done.stdout)

    def test_clean_does_not_split_a_name_with_a_newline(self):
        # Finding R2-1 of PR #868: a directory of the agent user named "jest_cache\nvictim" must
        # stay one entry. Read line by line it gave also "victim", relative to the / of the
        # script, and a directory there, of anyone, went away. Now the names stay delimited by
        # NUL up to the removal, and each one is checked again before it.
        tmp = self.host_root / 'tmp'
        tmp.mkdir(parents=True)
        cache = tmp / 'jest_cache\nvictim'
        cache.mkdir()
        (cache / 'entry').write_text('cache\n')
        victim = Path(self.lib('host_path victim').stdout)
        victim.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, victim, ignore_errors=True)
        (victim / 'sentinel').write_text('stays\n')
        done = self.lib('shared_tmp_dirs "$1" | od -An -c', ME)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.split(), ['/', 't', 'm', 'p', '/', 'j', 'e', 's', 't', '_',
                                               'c', 'a', 'c', 'h', 'e', '\\n', 'v', 'i', 'c',
                                               't', 'i', 'm', '\\0'])
        done = self.clean('--dry-run')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.count('[dry-run] rm '), 1)
        self.assertIn(f"  [dry-run] rm -rf --one-file-system -- $'{tmp}/jest_cache\\nvictim'\n",
                      done.stdout)
        done = self.clean()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((victim / 'sentinel').read_text(), 'stays\n')
        self.assertEqual(self.remaining(), [])

    def test_each_entry_is_checked_again_before_the_removal(self):
        # What shared_tmp_dirs gives, clean-agent-tmp.sh checks again (shared_tmp_is_cache): a
        # directory directly under /tmp, not a link, of the agent user, with the name of a cache.
        shared_tmp(self.host_root)
        (self.host_root / 'tmp' / 'jest_cache\nvictim').mkdir()
        (self.host_root / 'tmp' / 'jest_..').mkdir()
        check = 'shared_tmp_is_cache "$1" "$2"'
        for entry in ('/tmp/jest_0a1b', '/tmp/node-compile-cache', '/tmp/v8-compile-cache-1000',
                      '/tmp/jest_cache\nvictim', '/tmp/jest_..'):
            with self.subTest(entry=entry):
                self.assertEqual(self.lib(check, ME, entry).returncode, 0)
        other = 'root' if ME != 'root' else 'daemon'
        self.assertEqual(self.lib(check, other, '/tmp/jest_0a1b').returncode, 1)
        for entry in ('/tmp/pr12-pg.x', '/tmp/jest_link', '/tmp/jest_file', '/tmp/jest_missing',
                      '/tmp/jest_0a1b/outside', '/tmp/jest_0a1b/', '/tmp/', '/tmp', 'jest_0a1b',
                      'victim', '/keep', '/tmp/../keep', '/tmp/jest_0a1b/..', ''):
            with self.subTest(entry=entry):
                self.assertEqual(self.lib(check, ME, entry).returncode, 1)
        # In the messages, a name with a newline stays on one line.
        self.assertEqual(self.lib('shared_tmp_shown "$1"', '/tmp/jest_cache\nvictim').stdout,
                         "$'/tmp/jest_cache\\nvictim'")
        self.assertEqual(self.lib('shared_tmp_shown "$1"', '/tmp/jest_0a1b').stdout,
                         '/tmp/jest_0a1b')

    def test_clean_stops_without_the_conditions(self):
        shared_tmp(self.host_root)
        before = self.remaining()
        for kwargs, error in (
                ({'maintenance': False}, "il progetto non è nella manutenzione dell'host: "
                                         'aprirla prima con devloop --project <progetto> '
                                         'maintenance start'),
                ({'service': 'active'}, 'devloop non è fermo (active)'),
                ({'service': 'activating'}, 'devloop non è fermo (activating)'),
                ({'processes': True}, f'processi di {ME} in corso (pgrep -u {ME}): un turno o un '
                                      'comando dei test; riprovare quando sono finiti')):
            with self.subTest(**kwargs):
                done = self.clean(**kwargs)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f'  ERRORE: {error}\n', done.stdout)
                self.assertIn('condizioni non accertate (1): nulla è stato tolto', done.stderr)
                self.assertNotIn(' rm ', done.stdout)
                self.assertEqual(self.remaining(), before)
                # --dry-run says it would stop, and lists what it would remove.
                done = self.clean('--dry-run', **kwargs)
                self.assertEqual(done.returncode, 1)
                self.assertIn('  (--dry-run) condizioni non accertate (1): senza --dry-run si '
                              'fermerebbe qui\n', done.stdout)
                self.assertEqual(done.stdout.count('[dry-run] rm '), 3)
                self.assertEqual(self.remaining(), before)
        # Not as root, and without --dry-run: nothing.
        done = self.clean(root=False)
        self.assertEqual(done.returncode, 1)
        self.assertIn('va eseguito come root', done.stderr)
        self.assertEqual(self.remaining(), before)

    def test_the_section_of_the_migration_guide(self):
        # Imported here, not at the top: a test class in this module's namespace would run here
        # too, twice in the suite.
        from test_ops_migrate_guides import RootStepsGuideTests
        section = ' '.join(RootStepsGuideTests().section(f'## {SHARED_TMP_SECTION}').split())
        steps = [f'maintenance start "{SHARED_TMP_SECTION}"',
                 'ops/host/setup-supervisor.sh --params <parametri> --dry-run',
                 'ops/host/setup-coordinator.sh --params <parametri>',
                 'devloop --project <progetto> pin origin/main',
                 'ops/host/check-host.sh --params <parametri> --no-apps',
                 'ops/host/clean-agent-tmp.sh --params <parametri> --dry-run',
                 'ops/host/clean-agent-tmp.sh --params <parametri>',
                 'devloop --project <progetto> maintenance end',
                 "stat -c '%a %U' <STATE_DIR>/dispatcher-tmp", '**Rollback**']
        positions = [section.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        for phrase in ('solo se l\'operatore l\'ha chiesta', 'Nessuna automazione periodica',
                       'senza riempire `/tmp`', 'il codice di uscita non cambia',
                       'non si forza: ci si ferma e si chiede all\'operatore'):
            self.assertIn(phrase, section)
        self.assertIn(SHARED_TMP_SECTION, (OPS / 'host/clean-agent-tmp.sh').read_text())


@unittest.skipIf(BASH is None, 'bash is not installed')
class FakeHostTests(OpsTestCase):
    """The fakes of ``fake_host`` (#497): the scripts see the simulated host, whoever runs the
    tests and whatever sudo the host has."""

    def sh(self, command):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls))
        return subprocess.run([BASH, '-c', command], capture_output=True, text=True, env=env,
                              timeout=60)

    def test_the_fakes_simulate_an_unprivileged_user_and_either_sudo(self):
        for sudo, version in SUDO_FLAVORS.items():
            with self.subTest(sudo):
                self.fake_host(sudo, users=(FAKE_AGENT,))
                for command, out in [('id -u', '1000'), ('id -un', ME), (f'id -gn {ME}', GROUP),
                                     (f'id -nG {ME}', GROUP), (f'id -u {FAKE_AGENT}', '1001'),
                                     (f'id -gn {FAKE_AGENT}', FAKE_AGENT),
                                     (f'getent group {GROUP}', f'{GROUP}:x:1000:'),
                                     ('sudo --version', version), ('getfacl -p /x', 'user::rwx\n'
                                                                   'group::r-x\nother::---')]:
                    done = self.sh(command)
                    self.assertEqual((done.returncode, done.stdout.strip()), (0, out), command)
                # A user or a group the simulated host does not have, whatever the real one has.
                others = [u for u in ('root', 'nobody', 'devloop', 'devloop-agent', 'supervisor')
                          if u != ME]
                for command in [f'id -u {u}' for u in others] + ['getent group nogroup']:
                    self.assertNotEqual(self.sh(command).returncode, 0, command)
                self.assertEqual(self.sh('sudo -u x -H -- true').returncode, 0)
        self.assertEqual(self.mutating_calls(), ['sudo -u x -H -- true'] * len(SUDO_FLAVORS))


if __name__ == '__main__':
    unittest.main()
