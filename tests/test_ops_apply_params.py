"""The install record of ops/lib.sh and ops/host/apply-params.sh (#740).

The setup scripts record, for each file they install, the revision of the checkout they install it
from; apply-params.sh regenerates only the files that depend on the parameters, each from its
recorded revision, and adopts a file installed before the record. The scripts run for real here,
on a temporary git checkout holding a copy of ``ops/`` and on temporary directories, as a
simulated root: a fake ``id -u`` says 0, a fake ``install`` drops the owner, and ``visudo`` and
``systemctl`` are fakes that only record their calls.
"""
import hashlib
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which('bash')
GIT = shutil.which('git')
ID = shutil.which('id')
INSTALL = shutil.which('install')
SCRIPT = 'ops/host/apply-params.sh'
GIT_ENV = {'GIT_AUTHOR_NAME': 'ops test', 'GIT_AUTHOR_EMAIL': 'ops@example.invalid',
           'GIT_COMMITTER_NAME': 'ops test', 'GIT_COMMITTER_EMAIL': 'ops@example.invalid',
           'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1'}


def temp_dir(prefix):
    """A temporary directory whose path the parameters accept: no '_' (ops_load_params takes
    only letters, digits, '.', '-' and '/' in a path)."""
    while True:
        path = Path(tempfile.mkdtemp(prefix=prefix))
        if '_' not in str(path):
            return path
        shutil.rmtree(path)


@unittest.skipIf(None in (BASH, GIT, ID, INSTALL), 'bash, git, id or install missing')
class ApplyParamsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = temp_dir('ops-apply-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.checkout = self.tmp / 'checkout'
        shutil.copytree(ROOT / 'ops', self.checkout / 'ops')
        self.git('init', '-q')
        self.rev_a = self.commit('A')
        self.bin = self.tmp / 'bin'
        self.bin.mkdir()
        self.calls = self.tmp / 'calls'
        # root, for require_root and for the owner of the files; any other question to the
        # real id.
        self.shim('id', f'if [ "$1" = -u ] && [ $# -eq 1 ]; then echo 0; exit 0; fi\n'
                        f'exec {shlex.quote(ID)} "$@"')
        # install as root, without changing the owner (the tests are not root).
        self.shim('install', f'''exec {shlex.quote(BASH)} -c 'args=()
while [ $# -gt 0 ]; do
    case $1 in -o | -g) shift 2 ;; *) args+=("$1"); shift ;; esac
done
exec "$0" "${{args[@]}}"' {shlex.quote(INSTALL)} "$@"''')
        for name in ('visudo', 'systemctl'):
            self.shim(name, 'echo "$(basename "$0") $*" >> "$OPS_TEST_CALLS"')
        self.release = self.tmp / 'os-release'
        self.release.write_text('ID=ubuntu\nVERSION_ID="26.04"\n')
        self.record = self.tmp / 'record' / 'installed.tsv'
        self.old = self.params('old')

    def git(self, *args):
        done = subprocess.run([GIT, '-C', str(self.checkout), *args], capture_output=True,
                              text=True, env=dict(os.environ, **GIT_ENV), timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-q', '--no-gpg-sign', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def shim(self, name, body):
        path = self.bin / name
        path.write_text(f'#!/bin/sh\n{body}\n')
        path.chmod(0o755)

    def params(self, name, **overrides):
        t = self.tmp
        values = {
            'REPO': 'brushtyler/widget',
            'APP_PREFIX': 'brushtyler-devloop-',
            'PROJECT': 'widget',
            'DEVLOOP_HOME': f'{t}/home/devloop',
            'AGENT_HOME': f'{t}/home/agent',
            'SUPERVISOR_HOME': f'{t}/home/supervisor',
            'COORDINATOR_HOME': f'{t}/home/coordinator',
            'SYSTEMD_DIR': f'{t}/systemd',
            'SUDOERS_FILE': f'{t}/sudoers.d/devloop-supervisor-widget',
            'AGENT_SUDOERS_FILE': f'{t}/sudoers.d/devloop-agent-widget',
            'COORDINATOR_SUDOERS_FILE': f'{t}/sudoers.d/devloop-coordinator-widget',
            'COORDINATOR_OPS_DIR': f'{t}/lib/devloop-coordinator-widget',
            'SUPERVISOR_OPS_DIR': f'{t}/lib/devloop-supervisor-widget',
            'WATCHDOG_OPS_DIR': f'{t}/lib/devloop-role-watchdog-widget',
            'COORDINATION_DIR': f'{t}/coordination',
            'REPO_LOCK_DIR': f'{t}/locks/repos',
            'TMPFILES_FILE': f'{t}/tmpfiles.d/devloop-repos.conf',
            'DEVLOOP_PROJECTS_DIR': f'{t}/etc-devloop/projects',
            'DEVLOOP_COMMAND': f'{t}/bin-root/devloop',
            'INSTALL_RECORD': str(self.record),
        }
        values.update(overrides)
        path = self.tmp / f'params-{name}.env'
        path.write_text(''.join(f'{k}={v}\n' for k, v in values.items()))
        return path

    def env(self):
        return dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                    OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                    OPS_ARCH='aarch64', LC_ALL='C.UTF-8')

    def bash(self, script, params):
        """``script`` after ops/lib.sh of the checkout and the parameters ``params``, as a setup
        script runs (not --dry-run)."""
        lib = self.checkout / 'ops' / 'lib.sh'
        done = subprocess.run(
            [BASH, '-c', f'. {shlex.quote(str(lib))}; PARAMS_FILE={shlex.quote(str(params))}; '
                         f'ops_load_params >/dev/null\n{script}'],
            capture_output=True, text=True, env=self.env(), stdin=subprocess.DEVNULL,
            timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def install(self, params=None):
        """The files that depend on the parameters, as the setup scripts install them: the
        project file of the devloop command, the drop-in of the service, the sudoers of the
        supervisor and of the agents, and the root copy of the watchdog's parameters (no
        coordinator)."""
        return self.bash('''
mkdir -p "$DEVLOOP_PROJECTS_DIR" "$(dirname "$DROPIN_FILE")" "$(dirname "$SUDOERS_FILE")" \
    "$WATCHDOG_OPS_DIR"
put_template "$DEVLOOP_PROJECT_FILE" 644 root devloop-command-project || true
put_template "$DROPIN_FILE" 644 root devloop-project.conf || true
put_file "$SUDOERS_FILE" 440 root "$(render "$OPS_DIR/host/sudoers-supervisor")" \
    "$OPS_DIR/host/sudoers-supervisor" || true
put_file "$AGENT_SUDOERS_FILE" 440 root "$(render "$OPS_DIR/host/sudoers-agent")" \
    "$OPS_DIR/host/sudoers-agent" || true
ops_copy_file "$PARAMS_FILE" "$WATCHDOG_OPS_DIR/params.env"
''', params or self.old)

    def records(self):
        lines = self.record.read_text().splitlines() if self.record.exists() else []
        return {fields[0]: fields for fields in (line.split('\t') for line in lines)}

    def apply(self, *args):
        return subprocess.run([BASH, str(self.checkout / SCRIPT), *args], capture_output=True,
                              text=True, env=self.env(), stdin=subprocess.DEVNULL, timeout=120)

    def installed(self):
        """What the installation holds: every file under the temporary directory but the
        checkout, the fakes and the record."""
        skip = (self.checkout, self.bin)
        return {str(p): p.read_bytes() for p in self.tmp.rglob('*')
                if p.is_file() and not any(p.is_relative_to(s) for s in skip)
                and p.parent != self.tmp and p != self.record}

    def change_template(self, name, marker):
        """A commit after A that changes the template ``name`` of ops/host/."""
        path = self.checkout / 'ops' / 'host' / name
        path.write_text(path.read_text() + f'# {marker}\n')
        return self.commit(marker)

    @property
    def files(self):
        t = self.tmp
        return {
            'project': t / 'etc-devloop/projects/params-widget.env',
            'dropin': t / 'systemd/devloop@widget.service.d/project.conf',
            'supervisor': t / 'sudoers.d/devloop-supervisor-widget',
            'agent': t / 'sudoers.d/devloop-agent-widget',
            'params': t / 'lib/devloop-role-watchdog-widget/params.env',
        }


class InstallRecordTests(ApplyParamsCase):
    def test_the_setup_functions_record_the_revision_of_each_installed_file(self):
        self.install()
        records = self.records()
        sources = {'project': 'ops/host/devloop-command-project',
                   'dropin': 'ops/host/devloop-project.conf',
                   'supervisor': 'ops/host/sudoers-supervisor',
                   'agent': 'ops/host/sudoers-agent'}
        for key, source in sources.items():
            path = self.files[key]
            fields = records[str(path)]
            self.assertEqual(fields[1:4], [self.rev_a, source,
                                           hashlib.sha256(path.read_bytes()).hexdigest()], key)
        # The copy of the parameters comes from outside the checkout: no revision.
        self.assertEqual(records[str(self.files['params'])][1:3], ['-', str(self.old)])
        self.assertEqual(oct(self.record.stat().st_mode & 0o777), oct(0o644))

    def test_a_template_changed_in_the_checkout_has_no_revision(self):
        path = self.checkout / 'ops' / 'host' / 'sudoers-agent'
        path.write_text(path.read_text() + '# local change\n')
        self.install()
        self.assertEqual(self.records()[str(self.files['agent'])][1], '-')
        self.assertEqual(self.records()[str(self.files['supervisor'])][1], self.rev_a)

    def test_an_unknown_revision_keeps_the_recorded_one_of_the_same_content(self):
        self.install()
        path = self.checkout / 'ops' / 'host' / 'sudoers-agent'
        # A local change the rendered file does not show (render drops the trailing newlines):
        # the template is no longer HEAD's, so its revision is not known.
        path.write_text(path.read_text() + '\n\n')
        done = self.bash('ops_source_revision "$OPS_DIR/host/sudoers-agent"', self.old)
        self.assertEqual(done.stdout, '-')
        self.bash('put_file "$AGENT_SUDOERS_FILE" 440 root "$(render "$OPS_DIR/host/sudoers-agent")" '
                  '"$OPS_DIR/host/sudoers-agent" || true', self.old)
        self.assertEqual(self.records()[str(self.files['agent'])][1], self.rev_a)

    def agent_setup_block(self, start, end):
        """The lines of setup-agent-user.sh of the checkout from the one that holds ``start`` to
        the one before the next that holds ``end``, unchanged."""
        lines = (self.checkout / 'ops/host/setup-agent-user.sh').read_text().splitlines()
        first = next(i for i, line in enumerate(lines) if start in line)
        last = next(i for i in range(first + 1, len(lines)) if end in lines[i])
        return '\n'.join(lines[first:last])

    def agent_setup(self, *blocks, then=''):
        """The blocks of setup-agent-user.sh, run as the setup runs them, then ``then``."""
        home = self.tmp / 'home/agent'
        for sub in ('.codex', '.gemini/antigravity-cli'):
            (home / sub).mkdir(parents=True, exist_ok=True)
        script = '\n'.join(self.agent_setup_block(*block) for block in blocks)
        return self.bash(f'AGENT_GROUP=agent\nSTATE=$STATE_PATH\n{script}\n{then}', self.old)

    def test_the_direct_installs_of_the_agent_setup_are_recorded(self):
        home = self.tmp / 'home/agent'
        placeholder = ('    placeholder() {', '    # Le voci sigillate delle directory delle CLI e')
        codex = ('    CODEX_CONFIG=', 'step "codex: le skill di sistema')
        agy = ('    AGY_SETTINGS=', 'step "Processi di')
        # The placeholders, then codex's and agy's settings written over them, as on a home
        # without them: the record follows the file to its final content.
        self.agent_setup(placeholder,
                         then='placeholder .codex/AGENTS.md\nplaceholder .gemini/settings.json\n'
                              'placeholder .codex/config.toml\n'
                              'placeholder .gemini/antigravity-cli/settings.json\n'
                              # #792: the type of AGENT_HOME_SEALED, not the name, decides.
                              'placeholder .bashrc f')
        records = self.records()
        self.assertTrue((home / '.bashrc').is_file())
        for path, source in [('.codex/AGENTS.md', 'ops/host/setup-agent-user.sh'),
                             ('.gemini/settings.json', 'ops/host/placeholder.json'),
                             ('.codex/config.toml', 'ops/host/setup-agent-user.sh'),
                             ('.bashrc', 'ops/host/setup-agent-user.sh')]:
            self.assertEqual(records[str(home / path)][1:4],
                             [self.rev_a, source,
                              hashlib.sha256((home / path).read_bytes()).hexdigest()], path)
        self.agent_setup(codex, agy)
        records = self.records()
        for path in ('.codex/config.toml', '.gemini/antigravity-cli/settings.json'):
            content = (home / path).read_bytes()
            self.assertTrue(content, path)
            self.assertEqual(records[str(home / path)][1:4],
                             [self.rev_a, 'ops/lib.sh', hashlib.sha256(content).hexdigest()],
                             path)
        self.assertIn(b'memories = false', (home / '.codex/config.toml').read_bytes())
        # A codex configuration that the setup does not write is not recorded.
        (home / '.codex/config.toml').unlink()
        self.record.unlink()
        (home / '.codex/config.toml').write_text('[features]\nmemories = false\n')
        self.agent_setup(codex)
        self.assertNotIn(str(home / '.codex/config.toml'), self.records())

    def test_the_codex_configuration_written_on_a_home_without_it_is_recorded(self):
        home = self.tmp / 'home/agent'
        self.agent_setup(('    CODEX_CONFIG=', 'step "codex: le skill di sistema'))
        path = home / '.codex/config.toml'
        self.assertIn(b'memories = false', path.read_bytes())
        self.assertEqual(self.records()[str(path)][1:4],
                         [self.rev_a, 'ops/lib.sh', hashlib.sha256(path.read_bytes()).hexdigest()])

    def test_dry_run_records_nothing(self):
        self.bash('DRY_RUN=1\nmkdir -p "$DEVLOOP_PROJECTS_DIR"\n'
                  'put_template "$DEVLOOP_PROJECT_FILE" 644 root devloop-command-project || true',
                  self.old)
        self.assertFalse(self.record.exists())


class ApplyParamsTests(ApplyParamsCase):
    def new_params(self, **overrides):
        values = {'DEVLOOP_PATH': '/opt/devloop/bin:/usr/bin:/bin',
                  'AGENT_PATH': '/opt/agent/bin:/usr/bin:/bin',
                  'REST_DAILY_CHECK': '01:15'}
        values.update(overrides)
        return self.params('new', **values)

    def test_the_files_are_regenerated_from_their_recorded_revision(self):
        self.install()
        # main moves on: the template of the agents' sudoers changes after the installation.
        rev_b = self.change_template('sudoers-agent', 'MARKER-B')
        new = self.new_params()
        untouched = self.files['supervisor'].read_bytes()
        done = self.apply('--params', str(new), '--previous', str(self.old), '--yes')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        agent = self.files['agent'].read_text()
        self.assertIn('secure_path="/opt/agent/bin:/usr/bin:/bin"', agent)
        self.assertNotIn('MARKER-B', agent)
        self.assertIn('DEVLOOP_PATH=/opt/devloop/bin:/usr/bin:/bin\n',
                      self.files['project'].read_text())
        self.assertIn('Environment=PATH=/opt/devloop/bin:/usr/bin:/bin\n',
                      self.files['dropin'].read_text())
        self.assertIn('secure_path="/opt/devloop/bin:/usr/bin:/bin"',
                      self.files['supervisor'].read_text())
        self.assertNotEqual(self.files['supervisor'].read_bytes(), untouched)
        self.assertEqual(self.files['params'].read_bytes(), new.read_bytes())
        records = self.records()
        self.assertEqual(records[str(self.files['agent'])][1], self.rev_a)
        self.assertNotEqual(records[str(self.files['agent'])][1], rev_b)
        self.assertEqual(records[str(self.files['agent'])][3],
                         hashlib.sha256(self.files['agent'].read_bytes()).hexdigest())
        # The coordinator is not installed: nothing written for it.
        self.assertFalse((self.tmp / 'sudoers.d/devloop-coordinator-widget').exists())
        calls = self.calls.read_text()
        self.assertIn('systemctl daemon-reload', calls)
        self.assertIn('visudo -cf', calls)
        self.assertIn('systemctl restart devloop@widget', done.stdout)

    def test_dry_run_changes_nothing(self):
        self.install()
        before = self.installed()
        done = self.apply('--params', str(self.new_params()), '--previous', str(self.old),
                          '--dry-run')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('[dry-run] scriverebbe', done.stdout)
        self.assertEqual(self.installed(), before)
        self.assertFalse(self.calls.exists())

    def test_no_changed_parameter_is_nothing_to_do(self):
        self.install()
        done = self.apply('--params', str(self.old), '--previous', str(self.old), '--yes')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('nessun parametro cambiato', done.stdout)

    def test_a_parameter_that_moves_files_is_refused(self):
        self.install()
        before = self.installed()
        for name, value in [('SUPERVISOR_OPS_DIR', f'{self.tmp}/lib/other'),
                            ('STATE_DIR', '/var/lib/devloop/widget'),
                            ('DEVLOOP_PROJECTS_DIR', f'{self.tmp}/etc-other/projects'),
                            ('DEVLOOP_USER', 'devloop-other')]:
            with self.subTest(name):
                new = self.new_params(**{name: value})
                done = self.apply('--params', str(new), '--previous', str(self.old), '--yes')
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn(name, done.stderr)
                self.assertIn('niente cambiato', done.stderr)
                self.assertEqual(self.installed(), before)

    def test_the_parameters_of_the_retired_coordinator_change_or_go_without_a_refusal(self):
        # #994 (ADR 0013, step 5): no script reads the parameters of the retired coordinator
        # any more. Removed from the parameters, or changed, they are no move: the other
        # changes apply, and nothing is written for the coordinator.
        self.install()
        new = self.new_params(COORDINATOR_OPS_DIR=f'{self.tmp}/lib/other',
                              COORDINATOR_WAIT_PERIOD='60', EVENTS_STALE_AFTER='60')
        new.write_text(''.join(line for line in new.read_text().splitlines(keepends=True)
                               if not line.startswith(('COORDINATOR_HOME=',
                                                       'COORDINATOR_SUDOERS_FILE='))))
        done = self.apply('--params', str(new), '--previous', str(self.old), '--yes')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for name in ('COORDINATOR_HOME', 'COORDINATOR_SUDOERS_FILE', 'COORDINATOR_OPS_DIR',
                     'COORDINATOR_WAIT_PERIOD', 'EVENTS_STALE_AFTER'):
            self.assertIn(f'ok: {name} cambiato: è del coordinatore ritirato, nessuno lo legge '
                          'più\n', done.stdout)
        self.assertIn('DEVLOOP_PATH=/opt/devloop/bin:/usr/bin:/bin\n',
                      self.files['project'].read_text())
        self.assertNotIn('COORDINATOR', self.files['project'].read_text())
        self.assertFalse((self.tmp / 'lib/other').exists())
        self.assertFalse((self.tmp / 'sudoers.d/devloop-coordinator-widget').exists())

    def test_a_file_without_a_recorded_revision_is_refused(self):
        self.install()
        self.record.unlink()
        before = self.installed()
        done = self.apply('--params', str(self.new_params()), '--previous', str(self.old),
                          '--yes')
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn('--adopt', done.stdout)
        self.assertIn('niente cambiato', done.stderr)
        self.assertEqual(self.installed(), before)

    def test_a_file_changed_after_the_installation_is_refused(self):
        self.install()
        self.files['supervisor'].chmod(0o640)
        with open(self.files['supervisor'], 'a') as fh:
            fh.write('# edited by hand\n')
        before = self.installed()
        done = self.apply('--params', str(self.new_params()), '--previous', str(self.old),
                          '--yes')
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn('è cambiato dopo l\'installazione', done.stdout)
        self.assertEqual(self.installed(), before)

    def test_the_rollback_with_a_separate_copy_restores_the_files(self):
        self.install()
        before = self.installed()
        previous = self.tmp / 'previous-copy.env'
        shutil.copyfile(self.files['params'], previous)
        new = self.new_params()
        done = self.apply('--params', str(new), '--previous', str(previous), '--yes')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.files['params'].read_bytes(), new.read_bytes())
        self.assertNotEqual(self.installed(), before)
        # The rollback: the same command with the two files swapped.
        done = self.apply('--params', str(previous), '--previous', str(new), '--yes')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('nessun parametro cambiato', done.stdout)
        self.assertEqual(self.installed(), before)
        for key in ('project', 'dropin', 'supervisor', 'agent'):
            self.assertEqual(self.records()[str(self.files[key])][3],
                             hashlib.sha256(self.files[key].read_bytes()).hexdigest(), key)

    def test_a_root_copy_of_the_parameters_as_previous_is_refused(self):
        self.install()
        link = self.tmp / 'previous-link.env'
        link.symlink_to(self.files['params'])
        hard = self.tmp / 'previous-hard.env'
        os.link(self.files['params'], hard)
        for previous in (self.files['params'], link, hard):
            with self.subTest(str(previous)):
                before = self.installed()
                done = self.apply('--params', str(self.new_params()), '--previous',
                                  str(previous), '--yes')
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn('copia a parte', done.stderr)
                self.assertIn('niente cambiato', done.stderr)
                self.assertEqual(self.installed(), before)

    def test_previous_parameters_that_are_not_the_installed_ones_are_refused(self):
        self.install()
        before = self.installed()
        wrong = self.params('wrong', MAINTENANCE_TIMEOUT='3600')
        done = self.apply('--params', str(self.new_params()), '--previous', str(wrong), '--yes')
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn('non riproduce', done.stdout)
        self.assertEqual(self.installed(), before)


class AdoptTests(ApplyParamsCase):
    def setUp(self):
        super().setUp()
        self.install()
        self.record.unlink()
        self.rev_b = self.change_template('sudoers-agent', 'MARKER-B')

    def adopt(self, path, revision, params=None, *extra):
        return self.apply('--params', str(params or self.old), '--adopt', str(path),
                          '--revision', revision, '--yes', *extra)

    def test_a_file_is_adopted_at_the_revision_that_reproduces_it(self):
        before = self.installed()
        done = self.adopt(self.files['agent'], self.rev_a[:12])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        fields = self.records()[str(self.files['agent'])]
        self.assertEqual(fields[1:4], [self.rev_a, 'ops/host/sudoers-agent',
                                       hashlib.sha256(self.files['agent'].read_bytes()).hexdigest()])
        self.assertEqual(self.installed(), before)

    def test_a_revision_that_does_not_reproduce_the_file_records_nothing(self):
        done = self.adopt(self.files['agent'], self.rev_b)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn('niente registrato', done.stderr)
        self.assertFalse(self.record.exists())

    def test_parameters_that_do_not_reproduce_the_file_record_nothing(self):
        other = self.params('other', AGENT_PATH='/opt/agent/bin:/usr/bin:/bin')
        done = self.adopt(self.files['agent'], self.rev_a, other)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn('non riproduce', done.stderr)
        self.assertFalse(self.record.exists())

    def test_an_unknown_revision_or_file_records_nothing(self):
        for path, revision, message in [
                (self.files['agent'], '0' * 40, 'non è un commit'),
                (self.tmp / 'sudoers.d/unknown', self.rev_a, 'non è un file che dipende'),
                (self.files['params'], self.rev_a, 'copia dei parametri')]:
            with self.subTest(str(path)):
                done = self.adopt(path, revision)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn(message, done.stderr)
                self.assertFalse(self.record.exists())

    def test_dry_run_records_nothing(self):
        done = self.adopt(self.files['agent'], self.rev_a, None, '--dry-run')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('[dry-run] registrerebbe', done.stdout)
        self.assertFalse(self.record.exists())

    def test_adopted_files_then_take_the_new_parameters_from_their_revision(self):
        for key in ('project', 'dropin', 'supervisor', 'agent'):
            done = self.adopt(self.files[key], self.rev_a)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        new = self.params('new', AGENT_PATH='/opt/agent/bin:/usr/bin:/bin')
        done = self.apply('--params', str(new), '--previous', str(self.old), '--yes')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        agent = self.files['agent'].read_text()
        self.assertIn('secure_path="/opt/agent/bin:/usr/bin:/bin"', agent)
        self.assertNotIn('MARKER-B', agent)


if __name__ == '__main__':
    unittest.main()
