"""The browsers of Playwright of the agent user (#1065).

The agents run without network: the step on the host, ``ops/host/playwright-browsers.sh``,
installs the browsers of ``[playwright] browsers`` in the agent user's cache of Playwright, at the
version of playwright-core of the ``package-lock.json`` of the main branch, and
``ops/host/check-host.sh`` checks them. Both use ``ops/host/playwright-browsers.py``: the version
from the lockfile and the verdicts on the cache. These tests cover its properties and the
simulated verdicts (the option off, a browser absent, the right and the wrong revision, a lockfile
updated); the real installation and the headless launch in the agents' environment are the step
on the host of ``ops/host/migrate.md``. Not part of the split of the tests of ``ops/`` (#977).
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers.ops import ME, OPS, ROOT, CheckHostCase, OpsTestCase

SCRIPT = OPS / 'host/playwright-browsers.py'
SPEC = importlib.util.spec_from_file_location('playwright_browsers', SCRIPT)
helper = importlib.util.module_from_spec(SPEC)
# No byte code beside it: test_ops_files reads every file under ops/ as text.
_DONT_WRITE, sys.dont_write_bytecode = sys.dont_write_bytecode, True
try:
    SPEC.loader.exec_module(helper)
finally:
    sys.dont_write_bytecode = _DONT_WRITE
# The git that the scripts use, the system's: devloop requires it, so the tests that read a
# lockfile always run.
GIT = Path('/usr/bin/git')
SECTION = "I browser di Playwright dell'utente degli agent (#1065)"


def lock_v3(*versions):
    """A package-lock.json of npm 7+ with playwright-core at ``versions``: the first at the top,
    the others nested under @playwright/test."""
    packages = {'': {'name': 'web', 'devDependencies': {'@playwright/test': '^1.49.0'}}}
    for n, version in enumerate(versions):
        key = ('node_modules/playwright-core' if n == 0 else
               f'node_modules/pkg{n}/node_modules/playwright-core')
        packages[key] = {'version': version, 'dev': True}
    return json.dumps({'name': 'web', 'lockfileVersion': 3, 'packages': packages})


def dry_run(cache, revision='1148'):
    """What ``playwright install --dry-run chromium`` prints."""
    return (f'browser: chromium version 131.0.6778.33\n'
            f'  Install location:    {cache}/chromium-{revision}\n'
            f'  Download url:        https://example.invalid/chromium.zip\n\n'
            f'browser: chromium-headless-shell version 131.0.6778.33\n'
            f'  Install location:    {cache}/chromium_headless_shell-{revision}\n\n'
            f'browser: ffmpeg\n'
            f'  Install location:    {cache}/ffmpeg-1010\n\n')


class LockVersionTests(unittest.TestCase):
    def test_the_formats_of_npm_1_to_3(self):
        self.assertEqual(helper.lock_version(lock_v3('1.49.1')), '1.49.1')
        v2 = {'lockfileVersion': 2,
              'packages': {'node_modules/playwright-core': {'version': '1.48.0'}},
              'dependencies': {'playwright-core': {'version': '0.0.1'}}}
        self.assertEqual(helper.lock_version(json.dumps(v2)), '1.48.0')
        v1 = {'lockfileVersion': 1, 'dependencies': {
            '@playwright/test': {'version': '1.47.2', 'dependencies': {
                'playwright-core': {'version': '1.47.2'}}}}}
        self.assertEqual(helper.lock_version(json.dumps(v1).encode()), '1.47.2')
        # The same version nested more than once is one version.
        self.assertEqual(helper.lock_version(lock_v3('1.49.1', '1.49.1')), '1.49.1')

    def test_never_a_guess(self):
        for raw, error in (
                ('not json', 'non è JSON'),
                ('[]', 'formato non supportato'),
                (json.dumps({'packages': {}}), 'lockfileVersion None'),
                (json.dumps({'lockfileVersion': 4, 'packages': {}}), 'lockfileVersion 4'),
                (json.dumps({'lockfileVersion': True, 'packages': {}}), 'formato non supportato'),
                (json.dumps({'lockfileVersion': 3}), 'senza "packages"'),
                (lock_v3(), 'playwright-core assente'),
                (lock_v3('1.49.1', '1.48.0'), 'versioni discordanti di playwright-core: '
                                              '1.48.0, 1.49.1'),
                (lock_v3('latest'), 'non è una versione esatta'),
                (lock_v3('1.49.1 || 2'), 'non è una versione esatta')):
            with self.subTest(raw=raw[:60]), self.assertRaisesRegex(helper.Problem, error):
                helper.lock_version(raw)

    def test_the_command_reads_stdin_and_fails_with_the_reason(self):
        done = subprocess.run(['python3', '-I', '-B', str(SCRIPT), 'version'],
                              input=lock_v3('1.49.1'), capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (0, '1.49.1\n'))
        done = subprocess.run(['python3', '-I', '-B', str(SCRIPT), 'version'],
                              input=lock_v3('1.49.1', '1.50.0'), capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (1, ''))
        self.assertIn('versioni discordanti', done.stderr)


class OptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.tmp / 'project.toml'
        self.overlay = self.tmp / 'config.local.toml'

    def test_off_by_default(self):
        self.assertEqual(helper.option(self.project, self.overlay), ())
        self.project.write_text('test_cmd = "npm test"\n')
        self.overlay.write_text('[playwright]\n')
        self.assertEqual(helper.option(self.project, self.overlay), ())

    def test_the_overlay_replaces_the_project_file(self):
        self.project.write_text('[playwright]\nbrowsers = ["chromium"]\n')
        self.assertEqual(helper.option(self.project, self.overlay), ('chromium',))
        self.overlay.write_text('[playwright]\nbrowsers = []\n')
        self.assertEqual(helper.option(self.project, self.overlay), ())

    def test_a_value_devloop_refuses(self):
        for text in ('[playwright]\nbrowsers = ["chrome"]\n', '[playwright]\nbrowsers = "x"\n',
                     '[playwright]\nbrowsers = ["webkit", "webkit"]\n', 'playwright = 1\n',
                     '[playwright]\nother = 1\n', '[playwright\n'):
            self.project.write_text(text)
            with self.subTest(text=text), self.assertRaises(helper.Problem):
                helper.option(self.project, self.overlay)


class RecordTests(unittest.TestCase):
    def test_the_directories_of_the_version(self):
        cache = '/agent/.cache/ms-playwright'
        self.assertEqual(helper.record(cache, '1.49.1', ['chromium'], dry_run(cache)), {
            'playwright_core': '1.49.1', 'browsers': ['chromium'],
            'locations': ['chromium-1148', 'chromium_headless_shell-1148', 'ffmpeg-1010']})

    def test_a_directory_outside_the_cache_or_none(self):
        cache = '/agent/.cache/ms-playwright'
        with self.assertRaisesRegex(helper.Problem, 'fuori dalla cache'):
            helper.record(cache, '1.49.1', ['chromium'], dry_run('/elsewhere'))
        with self.assertRaisesRegex(helper.Problem, 'nessuna directory'):
            helper.record(cache, '1.49.1', ['chromium'], 'browser: chromium\n')
        with self.assertRaisesRegex(helper.Problem, 'versione esatta'):
            helper.record(cache, 'latest', ['chromium'], dry_run(cache))


class CheckTests(unittest.TestCase):
    """The verdicts of ``check``, on a cache of a temporary home."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.tmp / '.cache/ms-playwright'
        self.registry = self.tmp / '.cache/devloop-playwright.json'

    def install(self, version, revision='1148', complete=True):
        """What playwright-browsers.sh leaves: the directories and the registry."""
        data = helper.record(str(self.cache), version, ['chromium'],
                             dry_run(self.cache, revision))
        for name in data['locations']:
            (self.cache / name).mkdir(parents=True, exist_ok=True)
            if complete:
                (self.cache / name / helper.COMPLETE).touch()
        self.registry.write_text(json.dumps(data))

    def verdicts(self, lockfile, browsers=('chromium',)):
        return helper.check(self.registry, self.cache, list(browsers), lockfile)

    def test_a_browser_absent(self):
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual(out[0], ('ok', 'package-lock.json del ramo principale: '
                                        'playwright-core 1.49.1'))
        self.assertEqual(out[1][0], 'fail')
        self.assertIn('nessun browser di Playwright installato dal passo per chromium', out[1][1])
        self.assertIn(SECTION, out[1][1])

    def test_the_right_revision(self):
        self.install('1.49.1')
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual([v for v, _ in out], ['ok', 'ok'])
        self.assertIn('chromium di playwright-core 1.49.1 nella cache di Playwright '
                      '(chromium-1148, chromium_headless_shell-1148, ffmpeg-1010)', out[1][1])

    def test_the_wrong_revision(self):
        self.install('1.49.1')
        shutil.rmtree(self.cache / 'chromium-1148')
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual(out[1][0], 'fail')
        self.assertIn('revisioni assenti o incomplete nella cache di Playwright: chromium-1148',
                      out[1][1])
        # Downloaded in part: no INSTALLATION_COMPLETE.
        shutil.rmtree(self.cache)
        self.install('1.49.1', complete=False)
        self.assertEqual(self.verdicts(lock_v3('1.49.1'))[1][0], 'fail')

    def test_the_lockfile_updated(self):
        self.install('1.48.0', revision='1140')
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual(out[1], ('fail', 'i browser sono di playwright-core 1.48.0, il lockfile '
                                          'chiede 1.49.1: eseguire il passo sull\'host, '
                                          'ops/host/playwright-browsers.sh (ops/host/migrate.md, '
                                          f'«{SECTION}»)'))
        # The step repeated at the new version.
        self.install('1.49.1')
        self.assertEqual([v for v, _ in self.verdicts(lock_v3('1.49.1'))], ['ok', 'ok'])

    def test_a_browser_the_step_did_not_install(self):
        self.install('1.49.1')
        out = self.verdicts(lock_v3('1.49.1'), browsers=('chromium', 'firefox'))
        self.assertEqual(out[1][0], 'fail')
        self.assertIn('il passo non ha installato firefox', out[1][1])

    def test_a_lockfile_that_is_not_usable_is_an_error(self):
        self.install('1.49.1')
        out = self.verdicts(lock_v3('1.49.1', '1.48.0'))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][0], 'fail')
        self.assertIn('versioni discordanti', out[0][1])

    def test_a_registry_not_in_the_format(self):
        self.registry.parent.mkdir(parents=True)
        for text in ('{', '[]', json.dumps({'playwright_core': '1.49.1', 'browsers': ['chromium'],
                                            'locations': ['../../etc']})):
            self.registry.write_text(text)
            with self.subTest(text=text):
                self.assertEqual(self.verdicts(lock_v3('1.49.1'))[1][0], 'fail')

    def test_a_registry_that_is_not_a_regular_file_is_not_followed(self):
        """check-host.sh reads it as root from a directory the agent user writes: a link, a FIFO
        or a file too large is an error, and nothing blocks or is followed."""
        self.install('1.49.1')
        good = self.registry.read_text()
        target = self.tmp / 'elsewhere.json'
        target.write_text(good)
        self.registry.unlink()
        self.registry.symlink_to(target)
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual(out[1][0], 'fail')
        self.assertIn('il registro dei browser non si legge', out[1][1])
        self.assertNotIn(str(self.tmp), out[1][1])
        self.registry.unlink()
        os.mkfifo(self.registry)
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual(out[1][0], 'fail')
        self.assertIn('non è un file regolare', out[1][1])
        self.registry.unlink()
        self.registry.write_text(good + ' ' * helper.MAX_RECORD)
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual(out[1][0], 'fail')
        self.assertIn(f'più di {helper.MAX_RECORD} byte', out[1][1])
        # The registry is read again once it is a regular file.
        self.registry.write_text(good)
        self.assertEqual([v for v, _ in self.verdicts(lock_v3('1.49.1'))], ['ok', 'ok'])

    def test_links_in_the_cache_are_not_followed(self):
        self.install('1.49.1')
        # The directory of the registry, a link.
        real = self.tmp / 'real-cache'
        (self.tmp / '.cache').rename(real)
        (self.tmp / '.cache').symlink_to(real)
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual(out[1][0], 'fail')
        self.assertIn('la sua directory è un link', out[1][1])
        (self.tmp / '.cache').unlink()
        real.rename(self.tmp / '.cache')
        # The cache of Playwright, a link.
        moved = self.tmp / 'ms-playwright'
        self.cache.rename(moved)
        self.cache.symlink_to(moved)
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual(out[1][0], 'fail')
        self.assertIn('la cache di Playwright dell\'utente degli agent è un link', out[1][1])
        self.cache.unlink()
        moved.rename(self.cache)
        # INSTALLATION_COMPLETE, a link.
        complete = self.cache / 'chromium-1148' / helper.COMPLETE
        complete.unlink()
        complete.symlink_to(self.registry)
        out = self.verdicts(lock_v3('1.49.1'))
        self.assertEqual(out[1][0], 'fail')
        self.assertIn('revisioni assenti o incomplete nella cache di Playwright: chromium-1148',
                      out[1][1])


def git(cwd, *args):
    subprocess.run([str(GIT), *args], cwd=cwd, check=True, capture_output=True,
                   env={'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
                        'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid',
                        'HOME': str(cwd), 'PATH': '/usr/bin:/bin'})


def clone_with_lockfile(clone, lockfile):
    """The clone of devloop with ``lockfile`` as package-lock.json of origin/main, the local
    ref of the main branch; the checked out branch has another, which is never read."""
    clone.mkdir(parents=True, exist_ok=True)
    if not (clone / '.git').exists():
        git(clone, 'init', '-q', '-b', 'work')
    if lockfile is not None:
        (clone / 'package-lock.json').write_text(lockfile)
        git(clone, 'add', 'package-lock.json')
    else:
        (clone / 'README').write_text('no lockfile\n')
        git(clone, 'add', 'README')
        git(clone, 'rm', '-q', '--cached', '--ignore-unmatch', 'package-lock.json')
    git(clone, 'commit', '-q', '-m', 'main')
    git(clone, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
    (clone / 'package-lock.json').write_text(lock_v3('0.0.1'))


class CheckHostPlaywrightTests(CheckHostCase):
    """The step of check-host.sh, with the user of the tests as devloop's: the lockfile is read
    without sudo, so --dry-run too checks it."""

    STEP = '==> Browser di Playwright di root ([playwright] browsers, #1065)'

    def step(self, done):
        lines = done.stdout.splitlines()
        start = lines.index(self.STEP)
        end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith('==> '))
        return [line for line in lines[start + 1:end] if line]

    def turn_on(self):
        (self.state / 'project.toml').write_text('[playwright]\nbrowsers = ["chromium"]\n')

    def install(self, version):
        cache = self.agent / '.cache/ms-playwright'
        data = helper.record(str(cache), version, ['chromium'], dry_run(cache))
        for name in data['locations']:
            (cache / name).mkdir(parents=True, exist_ok=True)
            (cache / name / helper.COMPLETE).touch()
        (self.agent / '.cache/devloop-playwright.json').write_text(json.dumps(data))

    def test_the_option_off_checks_nothing(self):
        done, _ = self.check()
        self.assertEqual(self.step(done), ['  [playwright] browsers è spenta (il default): '
                                           'nessun browser da verificare'])

    def test_a_browser_absent_is_an_error(self):
        self.turn_on()
        clone_with_lockfile(self.devloop / 'devloop', lock_v3('1.49.1'))
        done, errors = self.check()
        step = self.step(done)
        self.assertEqual(step[0], '  ok: package-lock.json del ramo principale: '
                                  'playwright-core 1.49.1')
        self.assertTrue(step[1].startswith('  ERRORE: nessun browser di Playwright installato'),
                        step)
        self.assertIn(step[1], errors)
        self.assertEqual(done.returncode, 1)

    def test_the_right_and_the_wrong_revision(self):
        self.turn_on()
        clone_with_lockfile(self.devloop / 'devloop', lock_v3('1.49.1'))
        self.install('1.49.1')
        done, _ = self.check()
        self.assertEqual(self.step(done)[1], '  ok: chromium di playwright-core 1.49.1 nella '
                         'cache di Playwright (chromium-1148, chromium_headless_shell-1148, '
                         'ffmpeg-1010)')
        shutil.rmtree(self.agent / '.cache/ms-playwright/chromium_headless_shell-1148')
        done, _ = self.check()
        self.assertEqual(self.step(done)[1], '  ERRORE: revisioni assenti o incomplete nella '
                         'cache di Playwright: chromium_headless_shell-1148: eseguire il passo '
                         'sull\'host, ops/host/playwright-browsers.sh (ops/host/migrate.md, '
                         f'«{SECTION}»)')

    def test_a_lockfile_updated_asks_for_the_step_again(self):
        self.turn_on()
        clone_with_lockfile(self.devloop / 'devloop', lock_v3('1.48.0'))
        self.install('1.48.0')
        done, _ = self.check()
        self.assertTrue(self.step(done)[1].startswith('  ok: chromium di playwright-core 1.48.0'))
        clone_with_lockfile(self.devloop / 'devloop', lock_v3('1.49.1'))
        done, _ = self.check()
        self.assertIn('  ERRORE: i browser sono di playwright-core 1.48.0, il lockfile chiede '
                      '1.49.1: eseguire il passo sull\'host', self.step(done)[1])

    def test_no_lockfile_on_the_main_branch_is_an_error(self):
        self.turn_on()
        clone_with_lockfile(self.devloop / 'devloop', None)
        done, _ = self.check()
        self.assertEqual(self.step(done), [
            f'  ERRORE: package-lock.json non si legge da origin/main di {self.devloop}/devloop: '
            'con [playwright] browsers il lockfile del ramo principale è richiesto'])

    def test_as_another_user_dry_run_only_prints_the_read(self):
        self.turn_on()
        params = self.params(DEVLOOP_USER='opsdry-devloop', SUPERVISOR_USER=ME, AGENT_USER='root')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        step = self.step(done)
        self.assertIn('sudo -u opsdry-devloop -H -- env GIT_OPTIONAL_LOCKS=0 /usr/bin/git',
                      step[0])
        self.assertIn('(--dry-run)', step[1])
        self.assertNotIn('sudo -u opsdry-devloop', ''.join(self.mutating_calls()))

    def test_the_output_names_the_parameters(self):
        self.turn_on()
        clone_with_lockfile(self.devloop / 'devloop', None)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        line = next(line for line in done.stdout.splitlines()
                    if 'package-lock.json non si legge' in line)
        self.assertIn('origin/main di $', line)
        self.assertNotIn(str(self.home), line)


class InstallScriptTests(OpsTestCase):
    """playwright-browsers.sh --dry-run, with the user of the tests as devloop's and root as the
    agent user: the option and the lockfile are read, the commands as the agent user only
    printed."""

    def setUp(self):
        super().setUp()
        self.clone = self.home / 'devloop/devloop'
        (self.clone / '.devloop').mkdir(parents=True)

    def install(self, *args):
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER='opsdry-supervisor',
                             AGENT_USER='root')
        return self.run_script('host/playwright-browsers.sh', '--params', str(params), *args)

    def test_the_option_off_installs_nothing(self):
        done = self.install('--dry-run')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('[playwright] browsers è spenta (il default): nessun browser da installare',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_version_of_the_lockfile_of_the_main_branch(self):
        (self.clone / '.devloop/project.toml').write_text(
            '[playwright]\nbrowsers = ["chromium"]\n')
        clone_with_lockfile(self.clone, lock_v3('1.49.1'))
        done = self.install('--dry-run')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('  ok: playwright-core 1.49.1\n', done.stdout)
        for command in ('install chromium', 'install --dry-run chromium'):
            self.assertIn('  [dry-run] sudo -u root -H -- env -u PLAYWRIGHT_BROWSERS_PATH -u '
                          'XDG_CACHE_HOME PATH=', done.stdout)
            self.assertIn(f' npx --yes playwright@1.49.1 {command}\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_lockfile_with_two_versions_installs_nothing(self):
        (self.clone / '.devloop/project.toml').write_text(
            '[playwright]\nbrowsers = ["chromium"]\n')
        clone_with_lockfile(self.clone, lock_v3('1.49.1', '1.50.0'))
        done = self.install('--dry-run')
        self.assertEqual(done.returncode, 1)
        self.assertIn('versioni discordanti di playwright-core: 1.49.1, 1.50.0', done.stderr)
        self.assertIn('nulla è stato installato', done.stderr)
        self.assertNotIn('npx', done.stdout)


class GuideTests(unittest.TestCase):
    def test_the_section_of_the_step_on_the_host(self):
        migrate = (OPS / 'host/migrate.md').read_text(encoding='utf-8')
        start = migrate.index(f'## {SECTION}')
        section = migrate[start:migrate.index('\n## ', start + 1)]
        for phrase in ('[playwright]', 'browsers = ["chromium"]',
                       'ops/host/playwright-browsers.sh --params <parametri> --dry-run',
                       'check-host.sh', 'refs/remotes/origin/', 'package-lock.json',
                       '~/.cache/ms-playwright', 'headless', '**Rollback**'):
            self.assertIn(phrase, section)
        # Only the names of the parameters: no value of a real installation.
        for value in ('/home/', '/var/lib/', 'devloop-agent'):
            self.assertNotIn(value, section)

    def test_the_reference_documents_the_key(self):
        reference = (ROOT / 'docs/devloop/reference.md').read_text(encoding='utf-8')
        self.assertIn('[playwright]', reference)
        self.assertIn('ops/host/playwright-browsers.sh', reference)


if __name__ == '__main__':
    unittest.main()
