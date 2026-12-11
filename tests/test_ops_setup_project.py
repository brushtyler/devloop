"""ops/, the setup of a project with ``--dry-run`` (#1021, split from tests/test_ops.py, #977):
``ops/github/create-apps.sh``, the platform, the ``state_dir`` and the other parameters of
``ops/lib.sh``, the separate source and its launcher, the directory of the repository locks,
the paths and the users of a project, the clones of the roles of a private repository, the
project devloop of this host (#563) and ``ops/host/setup-project.sh``.

The scripts run here only with ``--dry-run`` and on temporary directories: a ``PATH`` of shims
records any command that would change the host (``sudo``, ``apt-get``, ``useradd``, …), and the
tests check that none ran. The shared constants, functions and ``OpsTestCase`` are in
``tests/helpers/ops.py``.
"""
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import unittest
from pathlib import Path

from helpers.ops import (BASH, FAKE_SUPERVISOR, FAKE_WATCHDOG, GROUP, OPS, PREFIX, REQUIRED,
                         OpsTestCase, host_maintenance, manifest, render)


class SetupProjectDryRunTests(OpsTestCase):
    def test_create_apps_dry_run_lists_the_apps_and_writes_nothing(self):
        page = self.tmp / 'page.html'
        done = self.run_script('github/create-apps.sh', '--dry-run', '--params', str(self.params()),
                               '--out', str(page))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'[dry-run] scriverebbe {page}', done.stdout)
        self.assertIn('brushtyler-devloop-supervisor: actions: read, checks: read, contents: read, '
                      'issues: write, metadata: read, pull_requests: write, statuses: read',
                      done.stderr)
        self.assertFalse(page.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_create_apps_dry_run_lists_the_apps_without_the_coordinators(self):
        # #966: the app of the retired coordinator is no longer among the default APPS, and
        # ops/github/apps has no manifest of it.
        done = self.run_script('github/create-apps.sh', '--dry-run', '--params', str(self.params()),
                               '--out', str(self.tmp / 'page.html'))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('brushtyler-devloop-coordinator', done.stderr)
        listed = re.findall(r'^  brushtyler-devloop-([a-z-]+): ', done.stderr, re.M)
        self.assertEqual(sorted(listed), sorted(REQUIRED))
        self.assertEqual(self.mutating_calls(), [])

    def test_create_apps_stops_on_a_name_longer_than_github_takes(self):
        # #573: GitHub takes app names of at most 34 characters. With the default APPS the
        # longest role is claude-agent (12): a prefix of 22 fits, one of 23 does not, and the
        # script stops before the page, with or without --dry-run, naming the apps too long.
        page = self.tmp / 'page.html'
        fits, too_long = 'a' * 21 + '-', 'a' * 22 + '-'
        for args in (('--dry-run',), ()):
            with self.subTest(args=args):
                done = self.run_script('github/create-apps.sh', *args, '--params',
                                       str(self.params(APP_PREFIX=too_long)), '--out', str(page))
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f'  troppo lungo: {too_long}claude-agent (35)\n', done.stdout)
                # 34 characters, as codex-agent, implementer and coordinator: they fit.
                self.assertEqual(done.stdout.count('troppo lungo:'), 1, done.stdout)
                self.assertIn('GitHub accetta per una GitHub App un nome di al più 34 caratteri',
                              done.stderr)
                self.assertIn('nessuna pagina scritta', done.stderr)
                self.assertNotIn('[dry-run] scriverebbe', done.stdout)
                self.assertFalse(page.exists())
                done = self.run_script('github/create-apps.sh', *args, '--params',
                                       str(self.params(APP_PREFIX=fits)), '--out', str(page))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'  {fits}claude-agent: ', done.stderr)
                page.unlink(missing_ok=True)
        # Only the apps of APPS count: without claude-agent the longer prefix fits.
        done = self.run_script('github/create-apps.sh', '--dry-run', '--params',
                               str(self.params(APP_PREFIX=too_long,
                                               APPS='"dispatcher supervisor"')),
                               '--out', str(page))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'  {too_long}supervisor: ', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_create_apps_writes_a_page_with_one_form_per_manifest(self):
        page = self.tmp / 'page.html'
        done = self.run_script('github/create-apps.sh', '--params', str(self.params()),
                               '--out', str(page))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = page.read_text()
        forms = re.findall(r'name="manifest" value="([^"]*)"', text)
        self.assertEqual(len(forms), len(REQUIRED))
        names = []
        for value in forms:
            data = json.loads(html.unescape(value))
            names.append(data['name'])
            self.assertEqual(data['url'], 'https://github.com/brushtyler/devloop')
            self.assertEqual(data['default_permissions'],
                             manifest(data['name'][len(PREFIX):])['default_permissions'])
        self.assertEqual(sorted(names), sorted(PREFIX + role for role in REQUIRED))
        self.assertIn('action="https://github.com/settings/apps/new"', text)
        self.assertIn('POST /app-manifests/&lt;code&gt;/conversions', text)
        self.assertEqual(self.mutating_calls(), [])

    def test_another_platform_warns_and_goes_on_in_dry_run(self):
        self.release.write_text('ID=debian\nVERSION_ID="13"\n')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                               str(self.params(DEVLOOP_USER='opsdry-nouser')), arch='x86_64')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('piattaforma non verificata: debian 13 su x86_64', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_without_dry_run_another_platform_asks_for_a_confirmation(self):
        # No terminal and no --yes: the script stops before any action.
        self.release.write_text('ID=debian\nVERSION_ID="13"\n')
        done = self.run_script('host/setup-devloop.sh', '--params',
                               str(self.params(DEVLOOP_USER='opsdry-nouser')), arch='x86_64')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('rieseguire con --yes', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_value_unfit_for_sudoers_stops_the_script(self):
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                               str(self.params(SUPERVISOR_USER='"evil ALL=(ALL) ALL"')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('SUPERVISOR_USER non è un nome utente valido', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_state_dir_of_unknown_form_is_refused(self):
        # It ends up in the unit and in the sudoers (ADR 0006, R1): only known forms.
        for value in ('../elsewhere', '/var/lib/../x', 'with space', './state', '/var//x'):
            for script in ('host/setup-devloop.sh', 'host/setup-supervisor.sh',
                           'host/setup-agent-user.sh', 'host/check-host.sh'):
                with self.subTest(value=value, script=script):
                    done = self.run_script(script, '--dry-run', '--params',
                                           str(self.params(STATE_DIR=f"'{value}'")))
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn('STATE_DIR deve essere un percorso assoluto o relativo',
                                  done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_another_state_dir_reaches_the_launcher_as_a_parameter(self):
        # ADR 0006, R1: the state_dir of the host, absolute or relative to the clone, is passed
        # to the launcher, which then runs in the managed clone.
        clone = f'{self.home}/devloop/devloop'
        for value, path in (('/var/lib/devloop/devloop', '/var/lib/devloop/devloop'),
                            ('custom-state', f'{clone}/custom-state')):
            with self.subTest(value=value):
                params = self.params(DEVLOOP_USER='opsdry-nouser', STATE_DIR=value)
                done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                command = (f'/usr/bin/env -C {clone} /usr/bin/python3 {clone}/scripts/'
                           f'devloop-pinned --state-dir {path}')
                self.assertIn(f'    | ExecStart={command} run\n', done.stdout)
                self.assertIn(f'    | StandardOutput=append:{path}/run.log\n', done.stdout)
                self.assertIn(f'da fare a mano: scrivere state_dir = "{path}" in '
                              f'{path}/config.local.toml', done.stdout)
                self.assertNotIn('scrivere source', done.stdout)
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'    {command} tick --dry-run, \\\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def source_params(self, **overrides):
        values = dict(REPO='acme/widget', DEVLOOP_USER='opsdry-nouser',
                      SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0',
                      STATE_DIR=str(self.tmp / 'state' / 'widget'),
                      LAUNCHER_DIR=str(self.tmp / 'lib' / 'devloop'))
        values.update(overrides)
        return self.params(**values)

    def lib(self, params, code, env=None):
        """``code`` of bash after ops/lib.sh and the parameters ``params``, with --dry-run."""
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), LC_ALL='C.UTF-8', **(env or {}))
        return subprocess.run(
            [BASH, '-c', f'. {shlex.quote(str(OPS / "lib.sh"))}; '
             f'PARAMS_FILE={shlex.quote(str(params))}; ops_load_params; DRY_RUN=1; {code}'],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)

    def test_a_public_repository_is_one_github_gives_without_credentials(self):
        # #718: repo_public, an anonymous git ls-remote: no config file of git, no credential
        # helper, no prompt, only HTTPS. Its exit status decides.
        seen, status = self.tmp / 'git-env', self.tmp / 'git-status'
        self.shim('git', f'{{ echo "PWD=$PWD ARGS=$*"; env; }} > {shlex.quote(str(seen))}\n'
                         f'exit "$(cat {shlex.quote(str(status))})"')
        params = self.source_params()
        for code, expected in (('0', 'public'), ('128', 'private')):
            with self.subTest(code=code):
                status.write_text(code)
                done = self.lib(params, 'if repo_public "$REPO"; then echo public; '
                                        'else echo private; fi',
                                env={'GIT_CONFIG_PARAMETERS': "'credential.helper'='store'",
                                     'GIT_CONFIG_COUNT': '1'})
                self.assertEqual(done.stdout, f'{expected}\n', done.stderr)
                lines = seen.read_text().splitlines()
                self.assertEqual(lines[0], 'PWD=/ ARGS=ls-remote '
                                           'https://github.com/acme/widget.git HEAD')
                for line in ('HOME=/nonexistent', 'GIT_CONFIG_NOSYSTEM=1',
                             'GIT_CONFIG_GLOBAL=/dev/null', 'GIT_TERMINAL_PROMPT=0',
                             'GIT_ASKPASS=false', 'GIT_ALLOW_PROTOCOL=https'):
                    self.assertIn(line, lines)
                self.assertFalse([line for line in lines
                                  if line.startswith(('GIT_CONFIG_PARAMETERS=',
                                                      'GIT_CONFIG_COUNT='))])
        self.assertEqual(self.mutating_calls(), [])

    def test_a_private_repository_is_cloned_with_the_dispatcher_token(self):
        # #718: token_clone, after the overlay and the key of the dispatcher: devloop clone from
        # the clone of the source, as devloop's user. Until then, a step by hand.
        params = self.source_params()
        overlay = self.tmp / 'state/widget/config.local.toml'
        overlay.parent.mkdir(parents=True)
        overlay.write_text('repo = "acme/widget"\n')
        keys = self.home / 'devloop/.ghapps'
        doc = 'ops/README.md, «Un repository privato»'
        done = self.lib(params, f'token_clone {shlex.quote(str(overlay))}')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, '  da fare a mano: il clone di acme/widget, privato: '
                                      f'[apps.dispatcher] in {overlay} e la chiave di '
                                      f'{PREFIX}dispatcher in {keys}, poi rieseguire questo '
                                      f'script ({doc})\n')
        with overlay.open('a') as fh:
            fh.write('[apps.dispatcher]\napp_id = 1\nslug = "brushtyler-devloop-dispatcher"\n')
        done = self.lib(params, f'token_clone {shlex.quote(str(overlay))}')
        self.assertEqual(done.stdout, '  da fare a mano: il clone di acme/widget, privato: la '
                                      f'chiave di {PREFIX}dispatcher in {keys}, poi rieseguire '
                                      f'questo script ({doc})\n')
        keys.mkdir(parents=True)
        (keys / f'{PREFIX}dispatcher.2026-11-27.private-key.pem').write_text('not a key\n')
        done = self.lib(params, f'token_clone {shlex.quote(str(overlay))}')
        source = self.home / 'devloop/devloop-source'
        self.assertEqual(done.stdout,
                         f'  [dry-run] sudo -u opsdry-nouser -H -- /usr/bin/env -C {source} '
                         f'PYTHONPATH={source} /usr/bin/python3 -P -m devloop --local-config '
                         f'{overlay} clone {self.home}/devloop/widget\n')
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_devloop_dry_run_names_the_clone_of_a_private_repository(self):
        # #718: --dry-run does not ask GitHub: it prints the clone of today and how a private
        # repository is cloned instead.
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                               str(self.source_params()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('[dry-run] sudo -u opsdry-nouser -H -- git clone '
                      f'https://github.com/acme/widget.git {self.home}/devloop/widget\n',
                      done.stdout)
        self.assertIn('  se GitHub non dà acme/widget senza credenziali (un repository privato), '
                      'il clone lo fa invece devloop clone, con il token del dispatcher, dopo '
                      'overlay e chiavi (ops/README.md, «Un repository privato»)\n', done.stdout)
        self.assertNotIn('Clone di acme/widget, privato', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_separate_source_installs_the_launcher_from_its_tag(self):
        # ADR 0006, R1 and section 3.5: the launcher on the host, from the source at the pinned
        # tag, outside the pinned copy and the managed repository.
        params = self.source_params()
        before = self.tree()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        home, lib, state = self.home / 'devloop', self.tmp / 'lib/devloop', self.tmp / 'state/widget'
        self.assertIn('[dry-run] sudo -u opsdry-nouser -H -- git clone '
                      f'https://github.com/acme/widget.git {home}/widget', out)
        self.assertIn('[dry-run] sudo -u opsdry-nouser -H -- git clone '
                      f'https://github.com/brushtyler/devloop.git {home}/devloop-source', out)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g root {lib}', out)
        self.assertIn(f'[dry-run] installerebbe {lib}/devloop-pinned (mode 755, proprietario '
                      'root): scripts/devloop-pinned del tag v1.2.0 di origin', out)
        # #573: the state_dir 750, the overlay 600.
        self.assertIn(f'[dry-run] install -d -m 750 -o opsdry-nouser -g opsdry-nouser {state}\n',
                      out)
        self.assertIn(f'[dry-run] scriverebbe {state}/config.local.toml (mode 600', out)
        command = (f'/usr/bin/env -C {home}/widget /usr/bin/python3 {lib}/devloop-pinned '
                   f'--state-dir {state}')
        self.assertIn(f'    | ExecStart={command} run\n', out)
        self.assertIn(f'    | WorkingDirectory={home}/widget\n', out)
        self.assertIn(f'    | StandardError=append:{state}/run.log\n', out)
        self.assertIn(f'scrivere source = "{home}/devloop-source" in {state}/config.local.toml',
                      out)
        self.assertIn('primo pin del tag v1.2.0', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_a_separate_source_needs_a_tag_and_another_repository(self):
        for overrides, message in (({'SOURCE_REF': ''}, 'SOURCE_REF deve essere il tag'),
                                   ({'SOURCE_REF': 'v1..2'}, 'SOURCE_REF deve essere il tag'),
                                   ({'SOURCE_REPO': 'Acme/Widget'}, 'SOURCE_REPO è il repository '
                                                                    'gestito'),
                                   ({'SOURCE_REPO': 'not a repo'}, 'SOURCE_REPO deve essere')):
            with self.subTest(overrides=overrides):
                done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                       str(self.source_params(**{
                                           k: f"'{v}'" for k, v in overrides.items()})))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(message, done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    @unittest.skipUnless(os.access('/usr/bin/git', os.X_OK), '/usr/bin/git is not installed')
    def test_check_host_warns_when_its_checkout_is_not_at_the_pinned_tag(self):
        # #687: for a project with SOURCE_REPO, check-host.sh compares the root copies of ops/
        # with those of the checkout it runs from, so it warns when that checkout is not at the
        # tag SOURCE_REF (or lacks it). Without SOURCE_REPO it compares nothing with a tag.
        # check-host.sh reads the state of the service: a read, not a change of the host.
        self.shim('systemctl', 'echo inactive')
        checkout = self.tmp / 'checkout'
        shutil.copytree(OPS, checkout / 'ops')
        git_env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                       GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid',
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

        def git(*args):
            done = subprocess.run(['/usr/bin/git', '-C', str(checkout), *args],
                                  capture_output=True, text=True, env=git_env, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.strip()

        git('init', '--quiet')
        git('add', '-A')
        git('commit', '--quiet', '-m', 'v1.2.0')
        git('tag', 'v1.2.0')
        tagged = git('rev-parse', 'HEAD')

        def check(params, ops=checkout / 'ops'):
            env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                       OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                       OPS_ARCH='aarch64', LC_ALL='C.UTF-8')
            return subprocess.run([BASH, str(ops / 'host/check-host.sh'), '--dry-run',
                                   '--params', str(params)],
                                  capture_output=True, text=True, env=env,
                                  stdin=subprocess.DEVNULL, timeout=120).stdout

        step = '==> Checkout di check-host.sh e tag SOURCE_REF v1.2.0 (#687)\n'
        out = check(self.source_params())
        self.assertIn(f'{step}  ok: il checkout di questo script è al tag v1.2.0 fissato '
                      f'({tagged[:12]})\n', out)
        self.assertNotIn('ATTENZIONE: il checkout di questo script', out)
        # A later commit, as origin/main after the tag.
        (checkout / 'ops/later.txt').write_text('after the tag\n')
        git('add', '-A')
        git('commit', '--quiet', '-m', 'later')
        head = git('rev-parse', 'HEAD')
        out = check(self.source_params())
        self.assertIn(f'{step}  ATTENZIONE: il checkout di questo script è a {head[:12]}, non al '
                      f'tag v1.2.0 fissato ({tagged[:12]}): le copie di root di ops/ si '
                      'confrontano con quelle del checkout, non del tag; per questo progetto '
                      'check-host.sh e setup-*.sh si eseguono dal checkout del tag '
                      '(ops/host/migrate.md, #687)\n', out)
        # A tag the checkout has not fetched.
        out = check(self.source_params(SOURCE_REF='v1.3.0'))
        self.assertIn(f'  ATTENZIONE: il checkout di questo script ({head[:12]}) non ha il tag '
                      'v1.3.0 fissato (git fetch origin --tags)', out)
        # No path of the host in the lines of the step.
        self.assertNotIn(str(checkout), out)
        # A copy of ops/ outside a checkout, as the coordinator's root copy: nothing to compare.
        copy = self.tmp / 'copy'
        shutil.copytree(OPS, copy / 'ops')
        out = check(self.source_params(), ops=copy / 'ops')
        self.assertIn(f'{step}  questo script non gira da un checkout di git: nessun confronto '
                      'con il tag v1.2.0\n', out)
        # Without SOURCE_REPO, as devloop's repository on main: no step, no warning.
        out = check(self.params())
        self.assertNotIn('Checkout di check-host.sh', out)
        self.assertNotIn('il checkout di questo script', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_devloop_prepares_the_directory_of_the_repository_locks(self):
        # ADR 0006, R8: a group of the devloop users, the directory from tmpfiles.d, the overlay.
        params = self.params(DEVLOOP_USER='opsdry-nouser', REPO_LOCK_GROUP='opsdry-nogroup')
        before = self.tree()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        locks, tmpfiles = self.tmp / 'locks/repos', self.tmp / 'tmpfiles.d/devloop-repos.conf'
        self.assertIn('[dry-run] groupadd --system opsdry-nogroup\n', out)
        self.assertIn('[dry-run] usermod -aG opsdry-nogroup opsdry-nouser\n', out)
        self.assertIn(f'scriverebbe {tmpfiles} (mode 644, proprietario root)', out)
        self.assertIn(f'    | d {locks} 3770 root opsdry-nogroup -\n', out)
        self.assertIn(f'[dry-run] systemd-tmpfiles --create {tmpfiles}\n', out)
        self.assertIn(f'da fare a mano: scrivere repo_lock_dir = "{locks}" in {self.home}/devloop/'
                      'devloop/.devloop/config.local.toml', out)
        # ADR 0006, R6: the repository is the overlay's, devloop/config.toml has none.
        self.assertIn(f'da fare a mano: scrivere repo = "brushtyler/devloop" in {self.home}/'
                      'devloop/devloop/.devloop/config.local.toml', out)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_a_foreign_directory_is_never_taken_for_the_locks(self):
        locks = self.tmp / 'locks/repos'
        locks.mkdir(parents=True)
        (locks / 'something').write_text('not ours\n')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                               str(self.params(DEVLOOP_USER='opsdry-nouser')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f'{locks} esiste già, non è vuota e non è di root:{GROUP}', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_directory_of_the_locks_of_unknown_form_is_refused(self):
        home = f'{self.home}/devloop'
        for value, message in (('/locks', 'REPO_LOCK_DIR deve essere un percorso assoluto'),
                               ('locks/repos', 'REPO_LOCK_DIR deve essere un percorso assoluto'),
                               ('/run/../x', 'REPO_LOCK_DIR deve essere un percorso assoluto'),
                               (f'{home}/locks', f'REPO_LOCK_DIR non può stare dentro né '
                                                 f'contenere {home}'),
                               (str(self.home), 'REPO_LOCK_DIR non può stare dentro né')):
            for script in ('host/setup-devloop.sh', 'host/check-host.sh'):
                with self.subTest(value=value, script=script):
                    done = self.run_script(script, '--dry-run', '--params',
                                           str(self.params(REPO_LOCK_DIR=f"'{value}'")))
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn(message, done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_path_with_relative_or_empty_components_is_refused(self):
        # #738: an empty component ('::', a leading or trailing ':') is the current directory,
        # and a relative one lies under it: git and the CLIs started in a worktree would resolve
        # their executables there, even one tracked in the managed repository.
        empty = "un componente vuoto ('::', ':' iniziale o finale)"
        cases = [(':/usr/bin:/bin', empty), ('/usr/bin:/bin:', empty),
                 ('/usr/bin::/bin', empty), ('/usr/bin:.:/bin', "il componente relativo '.'"),
                 ('bin:/usr/bin', "il componente relativo 'bin'"),
                 ('/usr/bin:./node_modules/.bin', "il componente relativo './node_modules/.bin'")]
        scripts = ('host/setup-devloop.sh', 'host/setup-agent-user.sh',
                   'host/setup-supervisor.sh', 'host/setup-project.sh')
        for var in ('DEVLOOP_PATH', 'AGENT_PATH'):
            for value, problem in cases:
                for script in scripts:
                    with self.subTest(var=var, value=value, script=script):
                        done = self.run_script(script, '--dry-run', '--params',
                                               str(self.params(**{var: value})))
                        self.assertEqual(done.returncode, 1, done.stdout)
                        self.assertIn(f'{var} ha {problem}: ogni componente deve essere una '
                                      'directory assoluta, perché git e le CLI lanciati nel '
                                      'worktree risolverebbero lì un componente relativo o '
                                      f"vuoto (#738): '{value}'", done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_ops_path_problem_names_the_first_bad_component(self):
        # #738: the check of ops/lib.sh, on its own.
        cases = {'/usr/bin': '', '/a/.local/bin:/usr/local/bin:/usr/bin:/bin': '',
                 '': "un componente vuoto ('::', ':' iniziale o finale)",
                 ':': "un componente vuoto ('::', ':' iniziale o finale)",
                 '/bin::/usr/bin': "un componente vuoto ('::', ':' iniziale o finale)",
                 '/bin:x:y': "il componente relativo 'x'", '..:/bin': "il componente relativo '..'"}
        for value, problem in cases.items():
            with self.subTest(value=value):
                done = subprocess.run(
                    [BASH, '-c', f'. {shlex.quote(str(OPS / "lib.sh"))}; ops_path_problem "$1"',
                     '_', value], capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, 1 if problem else 0, done.stderr)
                self.assertEqual(done.stdout, problem)

    def test_a_project_gets_the_paths_of_its_name(self):
        # ADR 0006, R8; #566: the paths params.env leaves unset are those of PROJECT, whether
        # they exist on the host or not.
        params = self.project_params(SUDOERS_FILE='', AGENT_SUDOERS_FILE='',
                                     COORDINATION_DIR='')
        self.assertEqual(self.resolved(params, 'SERVICE_NAME', 'DEVLOOP_USER', 'AGENT_USER',
                                       'SUDOERS_FILE', 'AGENT_SUDOERS_FILE',
                                       'COORDINATION_DIR'), {
            'SERVICE_NAME': 'devloop@widget', 'DEVLOOP_USER': 'devloop-widget',
            'AGENT_USER': 'devloop-widget-agent',
            'SUDOERS_FILE': '/etc/sudoers.d/devloop-supervisor-widget',
            'AGENT_SUDOERS_FILE': '/etc/sudoers.d/devloop-agent-widget',
            'COORDINATION_DIR': '/var/lib/devloop-coordination-widget'})
        self.assertEqual(self.resolved(params, 'LAUNCHER_DIR'),
                         {'LAUNCHER_DIR': '/usr/local/lib/devloop/widget'})

    def test_the_installation_without_project_is_not_the_project_default(self):
        # #602: the instance of the watchdog of the roles without PROJECT is _default, a name no
        # PROJECT can have ('_' is not allowed): the project "default" of the same host has its
        # own unit, drop-ins and state, and the check of the other installations sees the
        # drop-in of the installation without PROJECT.
        names = ('OPS_INSTANCE', 'WATCHDOG_INSTANCE', 'WATCHDOG_UNIT', 'WATCHDOG_DROPIN',
                 'WATCHDOG_FAILED_DROPIN')
        plain = self.resolved(self.params(), *names)
        systemd = self.tmp / 'systemd'
        self.assertEqual(plain, {
            'OPS_INSTANCE': '_default', 'WATCHDOG_INSTANCE': '_default',
            'WATCHDOG_UNIT': 'devloop-role-watchdog@_default',
            'WATCHDOG_DROPIN': f'{systemd}/devloop-role-watchdog@_default.service.d/project.conf',
            'WATCHDOG_FAILED_DROPIN': f'{systemd}/devloop-role-watchdog-failed@_default.service.d/'
                                      'project.conf'})
        named = self.resolved(self.project_params(PROJECT='default', REPO='acme/default'), *names)
        self.assertEqual(named['WATCHDOG_UNIT'], 'devloop-role-watchdog@default')
        for name in names:
            self.assertNotEqual(plain[name], named[name], name)
        # The installation without PROJECT has its watchdog: its user is refused to the project
        # "default", another one is accepted.
        dropin = Path(plain['WATCHDOG_DROPIN'])
        dropin.parent.mkdir(parents=True)
        dropin.write_text(render('host/role-watchdog-project.conf',
                                 {'REPO': 'acme/plain', 'WATCHDOG_USER': FAKE_WATCHDOG,
                                  'COORDINATION_DIR': str(self.tmp / 'coordination'),
                                  'WATCHDOG_OPS_DIR': str(self.tmp / 'lib/devloop-role-watchdog')}))

        def load(**overrides):
            params = self.project_params(PROJECT='default', REPO='acme/default', **overrides)
            return subprocess.run(
                [BASH, '-c', f'. {OPS / "lib.sh"}; PARAMS_FILE=$1; ops_load_params; '
                             'echo "$WATCHDOG_UNIT"', '_', str(params)],
                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        done = load()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"WATCHDOG_USER '{FAKE_WATCHDOG}' è già l'utente watchdog di un'altra "
                      f"installazione di devloop dell'host ({dropin})", done.stderr)
        done = load(WATCHDOG_USER=f'{FAKE_WATCHDOG}-default')
        self.assertEqual((done.returncode, done.stdout),
                         (0, 'devloop-role-watchdog@default\n'), done.stderr)

    def test_two_projects_with_different_tags_have_each_its_launcher(self):
        # #573: with PROJECT the launcher of the separate source is the project's, from its own
        # tag, in a directory of its own: the setup of a second project with another tag never
        # overwrites the launcher that the unit, the sudoers and check-host.sh of the first call.
        launchers = set()
        # check-host.sh reads the state of the service: a read, not a change of the host.
        self.shim('systemctl', 'echo inactive')
        for project, ref in (('widget', 'v1.2.0'), ('gadget', 'v2.0.0')):
            with self.subTest(project=project):
                sudoers = self.tmp / 'sudoers.d'
                params = self.project_params(
                    PROJECT=project, REPO=f'acme/{project}',
                    DEVLOOP_HOME=str(self.home / f'devloop-{project}'),
                    AGENT_HOME=str(self.home / f'devloop-{project}-agent'),
                    SUDOERS_FILE=str(sudoers / f'devloop-supervisor-{project}'),
                    AGENT_SUDOERS_FILE=str(sudoers / f'devloop-agent-{project}'),
                    SOURCE_REPO='brushtyler/devloop', SOURCE_REF=ref,
                    STATE_DIR=str(self.tmp / 'state' / project))
                p = self.resolved(params, 'LAUNCHER_DIR', 'LAUNCHER', 'LAUNCHER_CMD')
                launcher = f'/usr/local/lib/devloop/{project}/devloop-pinned'
                self.assertEqual(p['LAUNCHER_DIR'], f'/usr/local/lib/devloop/{project}')
                self.assertEqual(p['LAUNCHER'], launcher)
                self.assertIn(f' {launcher} --state-dir {self.tmp}/state/{project}',
                              p['LAUNCHER_CMD'])
                launchers.add(p['LAUNCHER'])
                done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertIn(f'[dry-run] installerebbe {launcher} (mode 755, proprietario root): '
                              f'scripts/devloop-pinned del tag {ref} di origin', out)
                self.assertIn(f'    | ExecStart={p["LAUNCHER_CMD"]} run\n', out)
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'    {p["LAUNCHER_CMD"]} tick --dry-run, \\\n', done.stdout)
                done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
                self.assertIn(f'==> Avviatore ({launcher})\n', done.stdout)
        self.assertEqual(len(launchers), 2)
        # Without PROJECT, the one installation of the host keeps the launcher of before.
        self.assertEqual(self.resolved(self.source_params(LAUNCHER_DIR=''), 'LAUNCHER'),
                         {'LAUNCHER': '/usr/local/lib/devloop/devloop-pinned'})
        self.assertEqual(self.mutating_calls(), [])

    def test_the_roles_of_a_project_have_the_users_of_its_set_of_apps(self):
        # #629, made precise by #643 (S1): with PROJECT, the supervisor has a user
        # per set of apps, named after the set (APP_SET, by default APP_PREFIX without its last
        # '-'), with its home and its one key_dir; the mailbox, its group and the clones are the
        # project's. Two projects of a set share the users; two sets never do. Without PROJECT,
        # the names of before.
        set_wide = ('SUPERVISOR_USER', 'SUPERVISOR_HOME', 'SUPERVISOR_KEY_DIR')
        per_project = ('COORDINATION_GROUP', 'SUPERVISOR_CLONE')
        unset = dict.fromkeys(('SUPERVISOR_HOME', 'COORDINATION_GROUP'), '')
        resolved = {}
        for project, prefix in (('widget', 'acme-devloop-'), ('gadget', 'acme-devloop-'),
                                ('gizmo', 'other-')):
            resolved[project] = self.resolved(
                self.project_params(PROJECT=project, REPO=f'acme/{project}', APP_PREFIX=prefix,
                                    **unset), *set_wide, *per_project)
            name = prefix[:-1]
            self.assertEqual(resolved[project], {
                'SUPERVISOR_USER': f'supervisor-{name}',
                'SUPERVISOR_HOME': f'/home/supervisor-{name}',
                'SUPERVISOR_KEY_DIR': f'/home/supervisor-{name}/.ghapps',
                'COORDINATION_GROUP': f'devloop-roles-{project}',
                'SUPERVISOR_CLONE': f'/home/supervisor-{name}/devloop-{project}'})
        for name in set_wide:
            self.assertEqual(resolved['widget'][name], resolved['gadget'][name], name)
            self.assertNotEqual(resolved['widget'][name], resolved['gizmo'][name], name)
        for name in per_project:
            self.assertNotEqual(resolved['widget'][name], resolved['gadget'][name], name)
        # APP_SET written in the parameters names the set, whatever the prefix.
        self.assertEqual(self.resolved(self.project_params(APP_SET='tools', **unset),
                                       'SUPERVISOR_USER'),
                         {'SUPERVISOR_USER': 'supervisor-tools'})
        plain = self.resolved(self.params(**unset), 'SUPERVISOR_USER', 'COORDINATION_GROUP')
        self.assertEqual(plain, {'SUPERVISOR_USER': 'supervisor',
                                 'COORDINATION_GROUP': 'devloop-roles'})
        # The example of the parameters writes none of them: the defaults decide.
        example = (OPS / 'params.env.example').read_text()
        for name in ('SUPERVISOR_USER', 'SUPERVISOR_HOME', 'COORDINATOR_USER',
                     'COORDINATION_GROUP'):
            self.assertNotRegex(example, rf'(?m)^{name}=')
        self.assertEqual(self.mutating_calls(), [])

    def test_a_project_installs_the_template_and_the_drop_in_of_its_instance(self):
        params = self.project_params()
        before = self.tree()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        systemd, home = self.tmp / 'systemd', self.home / 'devloop-widget'
        # A system user per project (D6), with its clone, state_dir and key_dir.
        self.assertIn(f'[dry-run] useradd --create-home --home-dir {home} --shell /bin/bash '
                      'devloop-widget\n', out)
        self.assertIn(f'install -d -m 700 -o devloop-widget -g devloop-widget {home}/.ghapps', out)
        self.assertIn(f'[dry-run] usermod -aG {GROUP} devloop-widget\n', out)
        self.assertIn(f'scriverebbe {systemd}/devloop@.service (mode 644', out)
        self.assertIn('    | Description=devloop continuous loop (%i)\n', out)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g root '
                      f'{systemd}/devloop@widget.service.d\n', out)
        self.assertIn(f'scriverebbe {systemd}/devloop@widget.service.d/project.conf (mode 644', out)
        self.assertIn('    | Description=devloop continuous loop (acme/widget)\n', out)
        self.assertIn('    | User=devloop-widget\n', out)
        self.assertIn(f'    | WorkingDirectory={home}/widget\n', out)
        self.assertIn(f'    | ExecStart=/usr/bin/python3 {home}/widget/scripts/devloop-pinned run\n',
                      out)
        self.assertIn(f'    | StandardOutput=append:{home}/widget/.devloop/run.log\n', out)
        self.assertNotIn(f'{systemd}/devloop.service', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        # The supervisor: one sudoers per unit, the key_dir of the project.
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-supervisor-widget (mode 440',
                      out)
        # #629, #643: the supervisor of the project, with the user of its set of apps.
        self.assertIn('    | supervisor-acme-devloop ALL=(devloop-widget) NOPASSWD:', out)
        self.assertIn('    /usr/bin/systemctl restart devloop@widget, \\\n', out)
        self.assertIn('    /usr/bin/systemctl status devloop@widget *\n', out)
        self.assertIn(f'{self.home}/supervisor/.ghapps\n', out)
        # The agent user of the project.
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-agent-widget (mode 440',
                      done.stdout)
        self.assertIn('    | devloop-widget ALL=(devloop-widget-agent) NOPASSWD:SETENV:',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_a_project_has_a_valid_name_and_the_instance_of_the_template(self):
        for overrides, message in (({'PROJECT': 'Widget'}, 'PROJECT ammette minuscole'),
                                   ({'PROJECT': 'widget-'}, 'PROJECT ammette minuscole'),
                                   ({'PROJECT': 'a' * 17}, 'PROJECT ammette minuscole'),
                                   ({'SERVICE_NAME': 'devloop'}, "l'istanza devloop@widget")):
            with self.subTest(overrides=overrides):
                done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                       str(self.project_params(**overrides)))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(message, done.stderr)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                               str(self.params(SERVICE_NAME='devloop@widget')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("SERVICE_NAME non valido: 'devloop@widget'", done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_names_of_a_project_never_take_those_of_another_role(self):
        # R1-1: devloop-<p>-agent is the agent user of project p, devloop-agent that of the
        # installation without PROJECT: no project takes those names for its devloop user.
        for project in ('agent', 'widget-agent'):
            with self.subTest(project=project):
                done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                       str(self.project_params(PROJECT=project)))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("PROJECT non può essere 'agent' né finire con '-agent'",
                              done.stderr)
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                               str(self.params(AGENT_USER='supervisor')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('AGENT_USER deve essere diverso da SUPERVISOR_USER', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def other_project(self, unit_user='devloop-gadget', agent_line=None, supervisor_line=None):
        """Another project of the host, gadget, as its unit and its sudoers describe it."""
        dropin = self.tmp / 'systemd/devloop@gadget.service.d/project.conf'
        dropin.parent.mkdir(parents=True, exist_ok=True)
        dropin.write_text('[Unit]\nDescription=devloop continuous loop (acme/gadget)\n\n'
                          f'[Service]\nUser={unit_user}\nGroup={unit_user}\n')
        sudoers = self.tmp / 'sudoers.d'
        sudoers.mkdir(exist_ok=True)
        (sudoers / 'devloop-agent-gadget').write_text(
            'Defaults>devloop-gadget-agent !use_pty\n\n'
            + (agent_line or 'devloop-gadget ALL=(devloop-gadget-agent) NOPASSWD:SETENV: \\')
            + '\n    /usr/bin/bash\n')
        (sudoers / 'devloop-supervisor-gadget').write_text(
            'Defaults>devloop-gadget always_set_home\n\n'
            + (supervisor_line or 'supervisor ALL=(devloop-gadget) NOPASSWD: \\')
            + '\n    /usr/bin/true\n\nsupervisor ALL=(root) NOPASSWD: \\\n'
              '    /usr/bin/systemctl start devloop@gadget\n')

    def test_the_users_of_a_project_are_of_no_other_installation_of_the_host(self):
        # R1-1: the scripts refuse a user that another installation of the host already has,
        # in the same role or in another; since #629 the supervisor too is the project's.
        self.other_project()
        for script in ('host/setup-devloop.sh', 'host/setup-supervisor.sh',
                       'host/setup-agent-user.sh'):
            with self.subTest(script=script):
                done = self.run_script(script, '--dry-run', '--params',
                                       str(self.project_params()))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sudoers = self.tmp / 'sudoers.d'
        for kwargs, message in (
                ({'unit_user': 'devloop-widget'},
                 "DEVLOOP_USER 'devloop-widget' è già l'utente devloop di un'altra installazione "
                 f"di devloop dell'host ({self.tmp}/systemd/devloop@gadget.service.d/"
                 "project.conf)"),
                ({'agent_line': 'devloop-gadget ALL=(devloop-widget) NOPASSWD:SETENV: \\'},
                 "DEVLOOP_USER 'devloop-widget' è già l'utente agent di un'altra installazione "
                 f"di devloop dell'host ({sudoers}/devloop-agent-gadget)"),
                ({'agent_line': 'devloop-widget-agent ALL=(devloop-gadget-agent) '
                                'NOPASSWD:SETENV: \\'},
                 "AGENT_USER 'devloop-widget-agent' è già l'utente devloop"),
                ({'supervisor_line': 'devloop-widget-agent ALL=(devloop-gadget) NOPASSWD: \\'},
                 "AGENT_USER 'devloop-widget-agent' è già l'utente supervisor"),
                ({'supervisor_line': 'supervisor-gadget ALL=(supervisor-acme-devloop) '
                                     'NOPASSWD: \\'},
                 "SUPERVISOR_USER 'supervisor-acme-devloop' è già l'utente devloop di un'altra "
                 "installazione di devloop dell'host "
                 f"({sudoers}/devloop-supervisor-gadget): ogni progetto ha i suoi utenti "
                 '(il supervisore si condivide solo nello stesso ruolo, fra progetti dello '
                 'stesso insieme di app, #643)')):
            # #643: the supervisor of another project in the same role is this project's only
            # within a set of apps (test_the_users_of_the_roles_are_shared_only_within_a_set_of_apps).
            with self.subTest(**kwargs):
                self.other_project(**kwargs)
                for script in ('host/setup-devloop.sh', 'host/check-host.sh'):
                    done = self.run_script(script, '--dry-run', '--params',
                                           str(self.project_params()))
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn(message, done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_supervisor_has_a_clone_per_project(self):
        # R1-4: the supervisor's clone is the project's; since #643 its key_dir is the set's.
        clone = self.home / 'supervisor/devloop-widget'
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                               str(self.project_params()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'git clone https://github.com/acme/widget.git {clone}\n', done.stdout)
        self.assertIn(f'{self.home}/supervisor/.ghapps\n', done.stdout)
        # Without PROJECT, the clone of before.
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                               str(self.params()))
        self.assertIn(f'git clone https://github.com/brushtyler/devloop.git '
                      f'{self.home}/supervisor/devloop\n', done.stdout)
        # A clone already there of another repository is another project's: never shared.
        (clone / '.git').mkdir(parents=True)
        config = clone / '.git/config'
        for url, refused in (('https://github.com/acme/gadget.git', True),
                             ('git@github.com:Acme/Widget.git', False),
                             ('https://github.com/acme/widget', False)):
            with self.subTest(url=url):
                config.write_text('[core]\n\tbare = false\n[remote "origin"]\n'
                                  f'\turl = {url}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n')
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(self.project_params()))
                if refused:
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn(f"{clone} è un clone di '{url}', non di acme/widget",
                                  done.stderr)
                else:
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn(f'ok: {clone} è già un clone di acme/widget', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_roles_of_a_project_with_its_source_get_a_clone_of_the_source(self):
        # #571: the managed repository of a project with SOURCE_REPO does not hold devloop, nor
        # scripts/supervisor-token.py: the supervisor gets a clone of the source of the project,
        # at its tag SOURCE_REF, and the command that mints its tokens from it, with its key_dir
        # and the project's state_dir.
        source = dict(SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0',
                      STATE_DIR='/var/lib/devloop/widget')
        params = self.project_params(**source)
        sup = self.home / 'supervisor'
        for script, user, home, name in (
                ('host/setup-supervisor.sh', 'supervisor-acme-devloop', sup,
                 'supervisor-token.py'),):
            with self.subTest(script=script):
                done = self.run_script(script, '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                clone = home / 'devloop-source-widget'
                git = f'[dry-run] sudo -u {user} -H -- git'
                self.assertIn(f'{git} clone --quiet https://github.com/brushtyler/devloop.git '
                              f'{clone}\n', out)
                self.assertIn(f'{git} -C {clone} fetch --quiet --no-tags origin '
                              '+refs/tags/v1.2.0:refs/tags/v1.2.0\n', out)
                self.assertIn(f'{git} -C {clone} checkout --quiet --detach refs/tags/v1.2.0\n',
                              out)
                self.assertIn(f'dal clone {clone}', out)
                self.assertIn(f'{git} clone https://github.com/acme/widget.git '
                              f'{home}/devloop-widget\n', out)
                self.assertIn(f'  DEVLOOP_APP_KEY_DIR={home}/.ghapps python3 '
                              f'scripts/{name} --state-dir /var/lib/devloop/widget -- <comando>\n',
                              out)
        # Without SOURCE_REPO the supervisor mints them from its clone of the managed repository,
        # which holds devloop, and no clone of the source is made.
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                               str(self.project_params()))
        self.assertIn(f'dal clone {sup}/devloop-widget,', done.stdout)
        self.assertNotIn('devloop-source', done.stdout)
        # A clone already there of another repository is refused; one of the source is reused.
        params = self.project_params(**source)
        clone = sup / 'devloop-source-widget'
        (clone / '.git').mkdir(parents=True)
        for url, refused in (('https://github.com/acme/widget.git', True),
                             ('git@github.com:brushtyler/devloop.git', False)):
            with self.subTest(url=url):
                (clone / '.git/config').write_text(f'[remote "origin"]\n\turl = {url}\n')
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                if refused:
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn(f"{clone} è un clone di '{url}', non di brushtyler/devloop",
                                  done.stderr)
                else:
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn(f'ok: {clone} è già un clone di brushtyler/devloop', done.stdout)
                    self.assertNotIn('git clone --quiet', done.stdout)
                    self.assertIn(f'-C {clone} checkout --quiet --detach refs/tags/v1.2.0',
                                  done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_clone_of_each_role_of_a_private_repository_is_made_with_its_app(self):
        # #717: a dry run does not reach GitHub: beside the clone without credentials, the clone
        # with the role's app for a private repository, contents=read asked explicitly, from the
        # clone of the token script (the source's with SOURCE_REPO); with the clone already there,
        # its fetch. The source is cloned first: the token script is there.
        source = dict(SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0',
                      STATE_DIR='/var/lib/devloop/widget')
        params = self.project_params(**source)
        sup = self.home / 'supervisor'
        for script, role, user, home, clone in (
                ('host/setup-supervisor.sh', 'supervisor', 'supervisor-acme-devloop', sup,
                 sup / 'devloop-widget'),):
            with self.subTest(script=script):
                done = self.run_script(script, '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                source_clone = home / 'devloop-source-widget'
                command = (f'[dry-run] sudo -u {user} -H -- env -C {source_clone} '
                           f'DEVLOOP_APP_KEY_DIR={home}/.ghapps /usr/bin/python3 '
                           f'scripts/{role}-token.py --state-dir /var/lib/devloop/widget '
                           '--perm contents=read -- /usr/bin/python3 scripts/role-git.py')
                self.assertIn(f'==> Clone di acme/widget per {user}\n'
                              f'  [dry-run] sudo -u {user} -H -- git clone '
                              f'https://github.com/acme/widget.git {clone}\n'
                              '  se acme/widget non si legge senza credenziali (repository '
                              f'privato, #717), il clone con l\'app {role} (contents: read):\n'
                              f'  {command} clone {clone}\n', out)
                self.assertLess(out.index(f'clone --quiet https://github.com/brushtyler/'
                                          f'devloop.git {source_clone}'),
                                out.index(f'==> Clone di acme/widget per {user}'))
                (clone / '.git').mkdir(parents=True)
                (clone / '.git/config').write_text(
                    '[remote "origin"]\n\turl = https://github.com/acme/widget.git\n')
                done = self.run_script(script, '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'  ok: {clone} è già un clone di acme/widget\n'
                              '  se acme/widget non si legge senza credenziali (repository '
                              f'privato, #717), il fetch con l\'app {role} (contents: read):\n'
                              f'  {command} fetch {clone}\n', done.stdout)
                self.assertNotIn(f'git clone https://github.com/acme/widget.git', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_clone_of_a_role_reads_github_to_choose_the_app(self):
        # #717, ensure_role_clone of ops/lib.sh outside a dry run: a repository that reads
        # without credentials is cloned as before; a private one with the role's app, once its
        # key and scripts/role-git.py are there, else a step to do; an existing clone of a
        # private repository is fetched, of a public one left as it is.
        self.fake_host('classic sudo', users=(FAKE_SUPERVISOR,))
        real_git = shutil.which('git')
        self.shim('git', 'for a in "$@"; do [ "$a" = ls-remote ] && exit "$OPS_TEST_LS"; done\n'
                         f'exec {shlex.quote(real_git)} "$@"')
        clone, keys, tokens = self.tmp / 'clone', self.tmp / 'keys', self.tmp / 'source'
        keys.mkdir()

        def ensure(public):
            env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                       OPS_TEST_CALLS=str(self.calls), OPS_TEST_LS='0' if public else '128',
                       LC_ALL='C.UTF-8')
            script = (f'. {shlex.quote(str(OPS / "lib.sh"))}; DRY_RUN=0; WARNINGS=0; '
                      'REPO=acme/widget; APP_PREFIX=acme-devloop-; STATE_PATH=/srv/state; '
                      f'ensure_role_clone supervisor {FAKE_SUPERVISOR} {clone} {keys} {tokens} '
                      'SUPERVISOR_CLONE')
            if self.calls.exists():
                self.calls.unlink()
            return subprocess.run([BASH, '-c', script], capture_output=True, text=True, env=env,
                                  stdin=subprocess.DEVNULL, timeout=60)

        sudo = f'sudo -u {FAKE_SUPERVISOR} -H --'
        app = (f'{sudo} env -C {tokens} DEVLOOP_APP_KEY_DIR={keys} /usr/bin/python3 '
               'scripts/supervisor-token.py --state-dir /srv/state --perm contents=read -- '
               '/usr/bin/python3 scripts/role-git.py')
        done = ensure(public=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.mutating_calls(),
                         [f'{sudo} git clone https://github.com/acme/widget.git {clone}'])
        # Private: without role-git.py in the clone of the token script, nothing but a step.
        done = ensure(public=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('  acme/widget non si legge senza credenziali: repository privato, il '
                      "clone con l'app supervisor (contents: read, #717)\n", done.stdout)
        self.assertIn(f'  da fare a mano: {tokens} non ha scripts/role-git.py', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        # Without the key of the role, a step too.
        (tokens / 'scripts').mkdir(parents=True)
        (tokens / 'scripts/role-git.py').write_text('')
        done = ensure(public=False)
        self.assertIn(f'  da fare a mano: copiare la chiave di acme-devloop-supervisor in {keys}, '
                      'poi rieseguire questo script', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        (keys / 'acme-devloop-supervisor.2026-11-27.private-key.pem').write_text('k')
        done = ensure(public=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.mutating_calls(), [f'{app} clone {clone}'])
        # The clone there: fetched with the app when private, left as it is when public.
        (clone / '.git').mkdir(parents=True)
        (clone / '.git/config').write_text(
            '[remote "origin"]\n\turl = https://github.com/acme/widget.git\n')
        done = ensure(public=False)
        self.assertIn(f'  ok: {clone} è già un clone di acme/widget\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [f'{app} fetch {clone}'])
        done = ensure(public=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.mutating_calls(), [])
        # A fetch that fails is a warning, and the script goes on.
        self.shim('sudo', 'echo "sudo $*" >> "$OPS_TEST_CALLS"; exit 1')
        done = ensure(public=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("  ATTENZIONE: il fetch di acme/widget con l'app acme-devloop-supervisor non "
                      'è riuscito', done.stdout)

    # The users of the host of this repository (#563): written in params.env beside PROJECT.
    HOST_USERS = {'DEVLOOP_USER': 'devloop', 'AGENT_USER': 'devloop-agent',
                  'SUPERVISOR_USER': 'supervisor', 'COORDINATOR_USER': 'coordinator'}

    # The paths of the host that params.env leaves to the defaults of PROJECT at step 10 of
    # ops/host/migrate.md: empty is unset for ops/lib.sh.
    PROJECT_DEFAULTS = dict.fromkeys(('SUDOERS_FILE', 'AGENT_SUDOERS_FILE',
                                      'COORDINATOR_SUDOERS_FILE', 'COORDINATOR_OPS_DIR',
                                      'COORDINATION_DIR'), '')

    def devloop_project(self, **paths):
        """The host of this repository after #563, with the moves of ops/host/migrate.md done:
        ``params.env`` as at its step 10 (PROJECT=devloop with the users, the supervisor's clone
        and the key_dirs of before written), the clones and the state_dir at their new paths,
        and the users already there (fake_host).

        The paths that are the defaults of PROJECT on the host (sudoers, mailbox) are those of
        ``params`` under the temporary directory, unless ``paths`` sets them
        (PROJECT_DEFAULTS): the dry runs read them, and on the operator's host they exist
        (#566). The parameters of the coordinator that step 10 still wrote are read no more
        (#994): they stay, as on that host."""
        home = self.home
        for clone in (home / 'devloop/devloop', home / 'supervisor/devloop'):
            (clone / '.git').mkdir(parents=True)
            (clone / '.git/config').write_text(
                '[remote "origin"]\n\turl = https://github.com/brushtyler/devloop.git\n')
        state = home / 'devloop/devloop/.devloop'
        state.mkdir()
        (state / 'run.log').touch()
        (state / 'config.local.toml').write_text(
            f'repo = "brushtyler/devloop"\nrepo_lock_dir = "{self.tmp / "locks/repos"}"\n')
        (state / 'project.toml').write_text('')
        self.fake_host('classic sudo', users=tuple(self.HOST_USERS.values()))
        return self.params(
            PROJECT='devloop', REPO='brushtyler/devloop', **self.HOST_USERS,
            DEVLOOP_HOME=str(home / 'devloop'), AGENT_HOME=str(home / 'devloop-agent'),
            SUPERVISOR_HOME=str(home / 'supervisor'), COORDINATOR_HOME=str(home / 'coordinator'),
            SUPERVISOR_CLONE=str(home / 'supervisor/devloop'),
            DEVLOOP_KEY_DIR=str(home / 'devloop/.ghapps'),
            SUPERVISOR_KEY_DIR=str(home / 'supervisor/.ghapps'),
            COORDINATOR_KEY_DIR=str(home / 'coordinator/.ghapps'),
            **paths)

    def test_the_project_devloop_gets_the_paths_of_the_host_of_its_project(self):
        # #563, #566: the paths params.env leaves unset are those of PROJECT, as ops/lib.sh
        # resolves them, whether they exist on the host or not. The check of the other
        # installations, which reads the host's units and sudoers, is not part of it.
        params = self.devloop_project(**self.PROJECT_DEFAULTS)
        self.assertEqual(self.resolved(params, 'SERVICE_NAME', 'DEVLOOP_USER', 'AGENT_USER',
                                       'SUDOERS_FILE', 'AGENT_SUDOERS_FILE',
                                       'COORDINATOR_OPS_DIR', 'COORDINATION_DIR'), {
            'SERVICE_NAME': 'devloop@devloop', 'DEVLOOP_USER': 'devloop',
            'AGENT_USER': 'devloop-agent',
            'SUDOERS_FILE': '/etc/sudoers.d/devloop-supervisor-devloop',
            'AGENT_SUDOERS_FILE': '/etc/sudoers.d/devloop-agent-devloop',
            # The copy of the retired coordinator has no default any more (#994).
            'COORDINATOR_OPS_DIR': '',
            'COORDINATION_DIR': '/var/lib/devloop-coordination-devloop'})

    def test_this_host_as_the_project_devloop_keeps_its_users(self):
        # #563: PROJECT=devloop with the users of today gives the instance devloop@devloop, the
        # clones .../devloop and no new user, nor a key_dir or a supervisor's clone of PROJECT.
        # #566: the sudoers, the mailbox and root's copy are not the host's (devloop_project),
        # so the dry runs do not depend on them; the test above checks their defaults.
        params = self.devloop_project()
        home, systemd = self.home, self.tmp / 'systemd'
        sudoers, box = self.tmp / 'sudoers.d', self.tmp / 'coordination'
        clone, state = home / 'devloop/devloop', home / 'devloop/devloop/.devloop'
        before = self.tree()
        outs = {}
        for script in ('setup-devloop.sh', 'setup-agent-user.sh', 'setup-supervisor.sh'):
            with self.subTest(script=script):
                done = self.run_script(f'host/{script}', '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                outs[script] = out = done.stdout
                # Only the watchdog of the roles (#602) and the sentinel of the roles at rest
                # (#684, its default of PROJECT), which the host has not yet.
                self.assertEqual([line for line in out.splitlines() if 'useradd' in line
                                  and not line.endswith(f' {FAKE_WATCHDOG}')
                                  and not line.endswith(' role-sentinel-devloop')], [])
                self.assertNotIn('.ghapps-devloop', out)
                self.assertNotIn('devloop-devloop', out)
                for old in ('devloop/ssdlc', 'supervisor/ssdlc', 'coordinator/ssdlc'):
                    self.assertNotIn(f'{home}/{old}', out)
                self.assertNotRegex(out, r'@[A-Z_]+@')
        out = outs['setup-devloop.sh']
        self.assertIn("ok: l'utente devloop esiste\n", out)
        self.assertIn(f'ok: {clone} è già un clone', out)
        self.assertIn(f'ok: {state} esiste\n', out)
        self.assertIn(f'scriverebbe {systemd}/devloop@.service (mode 644', out)
        self.assertIn(f'scriverebbe {systemd}/devloop@devloop.service.d/project.conf (mode 644',
                      out)
        for line in ('Description=devloop continuous loop (brushtyler/devloop)', 'User=devloop',
                     f'WorkingDirectory={clone}',
                     f'ExecStart=/usr/bin/python3 {clone}/scripts/devloop-pinned run',
                     f'StandardOutput=append:{state}/run.log'):
            self.assertIn(f'    | {line}\n', out)
        self.assertIn(f'install -d -m 700 -o devloop -g devloop {home}/devloop/.ghapps\n', out)
        self.assertNotIn(f'{systemd}/devloop.service', out)
        out = outs['setup-agent-user.sh']
        self.assertIn(f'scriverebbe {sudoers}/devloop-agent (mode 440', out)
        self.assertIn('    | devloop ALL=(devloop-agent) NOPASSWD:SETENV:', out)
        out = outs['setup-supervisor.sh']
        self.assertIn("ok: l'utente supervisor esiste\n", out)
        self.assertIn(f'scriverebbe {sudoers}/devloop-supervisor (mode 440', out)
        self.assertIn('    | supervisor ALL=(devloop) NOPASSWD:', out)
        self.assertIn('    /usr/bin/systemctl restart devloop@devloop, \\\n', out)
        self.assertIn(f'    /usr/bin/python3 {clone}/scripts/devloop-pinned tick --dry-run, \\\n',
                      out)
        self.assertIn(f'ok: {home}/supervisor/devloop è già un clone di brushtyler/devloop', out)
        self.assertIn(f'-o supervisor -g supervisor {home}/supervisor/.ghapps\n', out)
        self.assertIn(f'install -d -m 3770 -o root -g {GROUP} {box}\n', out)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def run_as_root(self, script, *args):
        """``script`` as the scripts see root (``id -u`` is 0), with the fakes of the host."""
        (self.bin / 'id').rename(self.bin / 'id-fake')
        self.shim('id', 'if [ "$#" = 1 ] && [ "$1" = -u ]; then echo 0; exit 0; fi\n'
                        'exec "$(dirname "$0")/id-fake" "$@"')
        return self.run_script(script, *args)

    def test_setup_project_passes_replace_newer_to_setup_devloop(self):
        # #916: the devloop command installed newer than this checkout stays, and
        # setup-project.sh --replace-newer passes the option to setup-devloop.sh only.
        params = self.devloop_project()
        command = self.tmp / 'bin-root/devloop'
        command.parent.mkdir()
        text = render('host/devloop-command',
                      {'DEVLOOP_PROJECTS_DIR': str(self.tmp / 'etc-devloop/projects')})
        command.write_text(re.sub(r'(?m)^# devloop-shared-version: (\d+)$',
                                  lambda m: f'# devloop-shared-version: {int(m[1]) + 1}', text))
        outs = {}
        for args in ((), ('--replace-newer',)):
            with self.subTest(args=args):
                done = self.run_script('host/setup-project.sh', '--dry-run', '--params',
                                       str(params), *args)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                outs[args] = done.stdout
        self.assertIn(f'  ATTENZIONE: {command} ha la versione', outs[()])
        self.assertNotIn(f'scriverebbe {command} ', outs[()])
        replaced = outs[('--replace-newer',)]
        self.assertIn('lo sostituisce con quello di questo checkout (--replace-newer)', replaced)
        self.assertIn(f'[dry-run] scriverebbe {command} (mode', replaced)
        self.assertNotIn(f'ATTENZIONE: {command} ', replaced)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_project_runs_every_dry_run_first_in_order(self):
        # #643: one script for a project: the dry runs of setup-devloop.sh, setup-agent-user.sh
        # and setup-supervisor.sh, in this order, then the steps left by hand in one block. With
        # --dry-run nothing else runs. #966: --coordinator is refused, the role is retired.
        params = self.devloop_project()
        before = self.tree()
        done = self.run_script('host/setup-project.sh', '--dry-run', '--params', str(params),
                               '--coordinator')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("--coordinator non c'è più: il coordinatore è ritirato", done.stderr)
        for args, scripts in (((), ('setup-devloop.sh', 'setup-agent-user.sh',
                                    'setup-supervisor.sh')),):
            with self.subTest(args=args):
                done = self.run_script('host/setup-project.sh', '--dry-run', '--params',
                                       str(params), *args)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                starts = [out.index(f'==> {script} --dry-run\n') for script in scripts]
                self.assertEqual(starts, sorted(starts))
                if 'setup-coordinator.sh' not in scripts:
                    self.assertNotIn('setup-coordinator.sh --dry-run', out)
                block = out[out.index('==> Passi a mano rimasti\n'):]
                self.assertGreater(block.index('==> Passi a mano rimasti'), -1)
                self.assertGreater(min(block.find(f'  [{s}] ') for s in scripts[:1]), 0)
                for line in out[:out.index('==> Passi a mano rimasti')].splitlines():
                    if line.startswith('  da fare a mano: '):
                        self.assertIn(line[len('  da fare a mano: '):], block)
                for step in ('ops/github/create-apps.html', 'check-host.sh --params',
                             'systemctl start devloop@devloop',
                             'start-role.sh --params'):
                    self.assertIn(step, block)
                self.assertIn('==> Fatto (--dry-run: niente eseguito)', out)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_project_inside_a_maintenance_says_maintenance_end(self):
        # #741: inside a maintenance of the host (#705) the steps left by hand end with
        # `maintenance end`, which restarts the service, instead of systemctl start and the
        # start of the roles. Only root's file is a maintenance (ops_maintenance).
        params = self.devloop_project()
        rest = self.tmp / 'coordination/rest'
        rest.mkdir(parents=True)
        for root in (False, True):
            with self.subTest(root=root):
                host_maintenance(self, rest, 1764115200, 1764122400, root=root)
                done = self.run_script('host/setup-project.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                block = done.stdout[done.stdout.index('==> Passi a mano rimasti\n'):]
                self.assertIn('check-host.sh --params', block)
                if not root:
                    self.assertIn('systemctl start devloop@devloop', block)
                    self.assertIn('start-role.sh --params', block)
                    self.assertNotIn('maintenance end', block)
                    continue
                self.assertIn('  - la fine della manutenzione (dal 2025-11-26T00:00:00Z, sezioni: '
                              'Il riposo dei ruoli (#684), scadenza 2025-11-26T02:00:00Z), finito '
                              'il passo: devloop --project devloop maintenance end, che riavvia '
                              'il servizio; i ruoli aspettano in manutenzione e non vanno '
                              'avviati\n', block)
                self.assertNotIn('systemctl start', block)
                self.assertNotIn('start-role.sh', block)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_project_asks_one_confirmation_after_the_dry_runs(self):
        # #643: the real runs come after every dry run and one confirmation; without a terminal
        # and without --yes nothing runs.
        params = self.devloop_project()
        before = self.tree()
        done = self.run_as_root('host/setup-project.sh', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('==> setup-supervisor.sh --dry-run\n', done.stdout)
        self.assertIn('serve una conferma e non c\'è un terminale; rieseguire con --yes',
                      done.stderr)
        self.assertNotIn('==> setup-devloop.sh\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_project_stops_on_a_failed_dry_run(self):
        # #643: a dry run that fails stops the script before any real run.
        params = self.devloop_project()
        (self.home / 'supervisor/devloop/.git/config').write_text(
            '[remote "origin"]\n\turl = https://github.com/acme/gadget.git\n')
        done = self.run_as_root('host/setup-project.sh', '--yes', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('setup-supervisor.sh --dry-run non riesce: nessuno script eseguito, niente '
                      'cambiato', done.stderr)
        self.assertNotIn('==> setup-devloop.sh\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_units_of_before_stop_the_scripts_until_they_are_removed(self):
        # #563: devloop.service of before names the same user: with PROJECT it is another
        # installation's, so the scripts stop until migrate.md removes it (step 11).
        params = self.devloop_project()
        (self.tmp / 'systemd').mkdir()
        unit = self.tmp / 'systemd/devloop.service'
        unit.write_text('[Service]\nUser=devloop\n')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("DEVLOOP_USER 'devloop' è già l'utente devloop di un'altra installazione di "
                      f'devloop dell\'host ({unit})', done.stderr)
        migrate = ' '.join((OPS / 'host/migrate.md').read_text(encoding='utf-8').split())
        self.assertIn("(`DEVLOOP_USER 'devloop' è già l'utente devloop di un'altra installazione "
                      "di devloop dell'host`)", migrate)
        unit.unlink()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_missing_params_file_is_explained(self):
        done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                               str(self.tmp / 'missing.env'))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('params.env.example', done.stderr)
