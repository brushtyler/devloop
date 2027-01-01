"""ops/host/migrate.md, "Qualificare un candidato dell'attesa sul limite dell'API (#1259)": the
read-only steps that qualify a candidate before a tag, with the names of the parameters only, the
PRs it needs, the tests of the check of the rollout (tests/test_devloop_api_limit_rollout.py),
and the commands run as they are on a candidate in a temporary repository.

Not part of the split of the tests of ops/ (#977): tests/test_ops_inventory.py leaves it out.
The shared constants, functions and ``OpsTestCase`` are in ``tests/helpers/ops.py``.
"""
import os
import re
import shlex
import subprocess
import unittest

from helpers.ops import BASH, OPS, ROOT, OpsTestCase
import test_ops_migrate_guides

# The sections and the commands of ops/host/migrate.md, with the helpers of RootStepsGuideTests
# (tests/test_ops_migrate_guides.py): an instance, since a TestCase class in this module would
# run here too.
ROOT_STEPS = test_ops_migrate_guides.RootStepsGuideTests()


class CandidateGuideTests(OpsTestCase):
    """ops/host/migrate.md, "Qualificare un candidato dell'attesa sul limite dell'API (#1259)":
    read-only steps on a candidate given as a parameter, with the names of the parameters only,
    the PRs it needs, the tests of the check of the rollout, and commands that run as they are
    written once the parameters have values."""

    HEADING = "## Qualificare un candidato dell'attesa sul limite dell'API (#1259)"
    PARAMETERS = ('<checkout del candidato>', '<checkout>', '<candidato>', '<parametri>',
                  '<DEVLOOP_COMMAND>', '<SYSTEMD_DIR>')
    MERGES = (('#1164', 'e13af519cff39d81004c56bf78f29f09c457985f'),
              ('#1222', '1221e9011300f72dd983b6a39da2c9eec1138b50'),
              ('#1229', 'f5aa1934a2b866ddd7c11423a0b7541a19d9062a'))
    MODULES = ('test_devloop_api_limit_rollout.py', 'test_devloop_api_limit_projects.py',
               'test_devloop_api_limit.py', 'test_devloop_api_pages.py',
               'test_devloop_tick_reads.py')
    SHARED = ('devloop-command', 'devloop-maintenance@.service', 'devloop-maintenance@.timer')

    def setUp(self):
        super().setUp()
        self.text = ROOT_STEPS.section(self.HEADING)
        self.intro = ' '.join(self.text[:self.text.index('\n### Comandi\n')].split())
        self.commands = ROOT_STEPS.commands(self.text, inline=False)

    def test_it_names_only_the_parameters_and_no_value_of_a_host(self):
        used = set(re.findall(r'<[^<>\n]+>', '\n'.join(self.commands)))
        self.assertEqual(used, set(self.PARAMETERS))
        for name in self.PARAMETERS:
            with self.subTest(parameter=name):
                self.assertIn(f'`{name}`', self.intro)
        for value in ('/home/', '/var/lib/', '/etc/', '/root/', '/usr/local/', '/run/', 'widget',
                      '--project'):
            with self.subTest(value=value):
                self.assertNotIn(value, self.text)

    def test_it_only_reads_and_leaves_the_host_steps_to_the_procedure_of_the_tag(self):
        for command in self.commands:
            for word in (' pin ', ' maintenance ', 'systemctl', '--replace-newer', 'git tag',
                         'git push', ' rm '):
                with self.subTest(command=command, word=word):
                    self.assertNotIn(word, f' {command} ')
        setups = [c for c in self.commands if re.search(r'ops/host/[\w-]+\.sh\b', c)]
        self.assertEqual(setups, [f'sudo bash <checkout del candidato>/ops/host/{script} '
                                  '--params <parametri> --dry-run'
                                  for script in ('setup-devloop.sh', 'setup-supervisor.sh')])
        for script in ('setup-devloop.sh', 'setup-supervisor.sh'):
            self.assertTrue((OPS / 'host' / script).is_file())
        for phrase in ('(#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)',
                       "elenco stampato prima del suo passo 1", 'non fa pin',
                       "ogni progetto resta sul proprio", 'al suo passo 3 si salta'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.intro)

    def test_the_prs_it_needs_and_the_reference_commit(self):
        self.assertIn('`37c9d438e5d9`', self.intro)
        checks = [c for c in self.commands if 'merge-base --is-ancestor' in c]
        self.assertEqual(checks, [f"git -C <checkout> merge-base --is-ancestor {sha} "
                                  "'<candidato>'" for _, sha in self.MERGES])
        for pr, _ in self.MERGES:
            self.assertIn(f'PR {pr}', self.intro)
        self.assertIn("git -C <checkout> cat-file -e "
                      "'<candidato>:tests/test_devloop_api_limit_rollout.py'", self.commands)

    def test_the_tests_it_runs_are_those_of_the_check(self):
        runs = [c for c in self.commands if c.startswith('python3 ')]
        self.assertEqual(runs, [f"python3 -m unittest discover -s tests -p '{module}'"
                                for module in self.MODULES])
        self.assertLess(self.commands.index('cd <checkout del candidato>'),
                        self.commands.index(runs[0]))
        for module in self.MODULES:
            self.assertTrue((ROOT / 'tests' / module).is_file(), module)
        rollout = (ROOT / 'tests' / self.MODULES[0]).read_text(encoding='utf-8')
        self.assertIn('class RolloutTests(', rollout)
        # The classes the section names: the broken checks, and the cases (a) and (b) with
        # their expected failures.
        for name in ('BrokenTests', 'PublicationTests', 'ExpectedPublicationTests',
                     'NoticeTests', 'ExpectedNoticeTests'):
            with self.subTest(name=name):
                self.assertIn(f'class {name}(', rollout)
                self.assertIn(f'`{name}`', self.text)
        self.assertIn(f'«{self.HEADING[3:]}»', ' '.join(rollout.split()))
        # The last line each module gives, with its expected failures: those the section names.
        # None in the rollout, whose cases (a) and (b) #1262 and #1263 corrected; one in the
        # projects, the call of the second project during the wait of the first (#1246).
        for module, failures in zip(self.MODULES[:2], (0, 1)):
            with self.subTest(module=module):
                text = (ROOT / 'tests' / module).read_text(encoding='utf-8')
                expected = text.count('@unittest.expectedFailure')
                self.assertEqual(expected, failures)
                last = f'`OK (expected failures={expected})`' if expected else '`OK`'
                self.assertIn(f"{last} per `{module}`", ' '.join(self.text.split()))

    def test_the_commands_run_as_they_are_on_a_candidate(self):
        """Every command is valid Bash with the parameters given; those of git and of the
        versions, run on a repository with a candidate and on the files of a host in a temporary
        directory, give what the section says."""
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid',
               'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        repo, systemd = self.tmp / 'checkout', self.tmp / 'systemd'
        (repo / 'ops/host').mkdir(parents=True)
        (repo / 'tests').mkdir()
        (repo / 'tests' / self.MODULES[0]).write_text('')
        systemd.mkdir()
        installed = {'devloop-command': self.tmp / 'devloop'}
        for name in self.SHARED:
            (repo / 'ops/host' / name).write_text('# devloop-shared-version: 9\nx\n')
            installed.setdefault(name, systemd / name).write_text('# devloop-shared-version: 8\n')

        def git(*args):
            return subprocess.run(['git', '-C', str(repo), *args], env=env, check=True,
                                  capture_output=True, text=True).stdout.strip()
        git('init', '-q')
        git('add', '.')
        git('commit', '-q', '-m', 'candidate')
        values = {'<checkout del candidato>': str(self.tmp / 'candidate'),
                  '<checkout>': str(repo), '<candidato>': git('rev-parse', 'HEAD'),
                  '<parametri>': str(self.tmp / 'params.env'),
                  '<DEVLOOP_COMMAND>': str(installed['devloop-command']),
                  '<SYSTEMD_DIR>': str(systemd)}
        for value in values.values():
            self.assertEqual(shlex.quote(value), value)

        def given(command):
            for name in self.PARAMETERS:  # the longest name first
                command = command.replace(name, values[name])
            return command
        for command in self.commands:
            with self.subTest(command=command):
                done = subprocess.run([BASH, '-n', '-c', given(command)], capture_output=True,
                                      text=True)
                self.assertEqual((done.returncode, done.stderr), (0, ''))
        ran = [c for c in self.commands if c.startswith('git ') and 'merge-base' not in c
               and 'checkout --detach' not in c] + [
            c for c in self.commands if c.startswith('grep ')]
        out = []
        for command in ran:
            with self.subTest(command=command):
                done = subprocess.run([BASH, '-c', given(command)], cwd=self.tmp, env=env,
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                out.append(done.stdout.strip())
        # After the worktree added, whatever git says of it: the status, empty; the test of the
        # check in the candidate; the versions of the candidate, then the installed ones.
        self.assertEqual(out[1:], ['', ''] + ['# devloop-shared-version: 9'] * 3
                         + ['# devloop-shared-version: 8'] * 3)
        # The worktree of the candidate, reused: the checkout of the following times.
        again = next(c for c in self.commands if 'checkout --detach' in c)
        subprocess.run([BASH, '-c', given(again)], cwd=self.tmp, env=env, check=True,
                       capture_output=True)


if __name__ == '__main__':
    unittest.main()
