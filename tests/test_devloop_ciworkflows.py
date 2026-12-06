"""The workflows that run on a pull request towards the base branch (#788): one of the evidences
that the CI of a head without checks is expected."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from devloop.ciworkflows import (WorkflowUnreadable, applies, pull_request_trigger,
                                 pull_request_workflows)
from devloop.workspace import Workspace, WorkspaceError

ROOT = Path(__file__).resolve().parent.parent


def runs(text, branch='main'):
    trigger = pull_request_trigger(text)
    return trigger is not None and applies(trigger, branch)


class TriggerTests(unittest.TestCase):
    def test_the_forms_of_on(self):
        for text in ('on: pull_request\n',
                     'on: [push, pull_request]\n',
                     "'on': [ push, 'pull_request' ]  # comment\n",
                     'on:\n  - push\n  - pull_request\n',
                     'on:\n- push\n- pull_request\njobs: {}\n',
                     'true:\n  pull_request:\n',
                     'on:\n  push:\n    branches: [main]\n  pull_request:\n  workflow_dispatch:\n',
                     'on:\n  pull_request: {}\n',
                     'on:\n  pull_request:\n    branches: [ main ]\n',
                     'on:\n  pull_request:\n    branches:\n      - main\n',
                     'on:\n  pull_request:\n    branches:\n    - main\n    paths: [src/**]\n',
                     'on:\n  pull_request:\n    types: [opened, synchronize]\n'):
            with self.subTest(text=text):
                self.assertTrue(runs(text))

    def test_what_does_not_run_on_a_pull_request_towards_main(self):
        for text in ('on: push\n',
                     'on: [push, pull_request_target]\n',
                     'on:\n  pull_request_review:\n  push:\n',
                     'on:\n  pull_request:\n    branches: [ release/* ]\n',
                     'on:\n  pull_request:\n    branches-ignore:\n      - main\n',
                     'on:\n  pull_request:\n    branches: ["**", "!main"]\n',
                     'on:\n  pull_request:\n    types: [labeled]\n',
                     '# on: pull_request\non: push\n'):
            with self.subTest(text=text):
                self.assertFalse(runs(text))

    def test_branch_patterns(self):
        trigger = {'branches': ['release/*', 'feature/**']}
        self.assertTrue(applies(trigger, 'release/1.0'))
        self.assertFalse(applies(trigger, 'release/1.0/x'))
        self.assertTrue(applies(trigger, 'feature/a/b'))
        self.assertFalse(applies(trigger, 'main'))
        # Other glob forms are not read: in doubt the workflow applies.
        self.assertTrue(applies({'branches': ['ma[a-z]n']}, 'main'))
        self.assertTrue(applies({'branches-ignore': ['ma?n']}, 'main'))

    def test_negated_patterns_in_branches_ignore(self):
        # A `!` pattern takes back the branches a previous pattern ignored: the last match wins.
        self.assertTrue(applies({'branches-ignore': ['**', '!main']}, 'main'))
        self.assertFalse(applies({'branches-ignore': ['**', '!main']}, 'dev'))
        self.assertFalse(applies({'branches-ignore': ['!main', '**']}, 'main'))
        trigger = {'branches-ignore': ['releases/**', '!releases/**-alpha']}
        self.assertFalse(applies(trigger, 'releases/1.0'))
        self.assertTrue(applies(trigger, 'releases/1.0-alpha'))
        self.assertTrue(applies(trigger, 'main'))
        # A negated glob form not read counts as matching: in doubt the branch is not ignored.
        self.assertTrue(applies({'branches-ignore': ['main', '!ma?n']}, 'main'))
        self.assertTrue(runs("on:\n  pull_request:\n    branches-ignore:\n      - '**'\n"
                             "      - '!main'\n"))

    def test_what_cannot_be_read(self):
        for text in ('name: x\n', 'on: {pull_request: {}}\n',
                     'on:\n  pull_request: {branches: [main]}\n',
                     'on:\n  pull_request:\n    branches: [main\n'):
            with self.subTest(text=text):
                with self.assertRaises(WorkflowUnreadable):
                    pull_request_trigger(text)

    def test_yaml_constructs_that_are_not_read(self):
        # GitHub reads them, and each could hide a pull_request trigger (#788): in doubt the
        # CI is expected.
        for text in ('on: &events [push, pull_request]\n',
                     'on: *events\n',
                     'on: !!seq [push]\n',
                     'on: >-\n  pull_request\n',
                     'on: [push, [pull_request]]\n',
                     'on: [push, "pull\\u005frequest"]\n',
                     "on: [push, 'pull''_request']\n",
                     'on: [push, "pull_request]\n',
                     'on:\n  - push\n  - &x pull_request\n',
                     'on:\n  - push\n  - *x\n',
                     'on:\n  - push\n    pull_request\n',
                     'on:\n  <<: *base\n',
                     'on:\n  *k : x\n',
                     'on:\n  &p pull_request:\n',
                     'on:\n  pull_request: &pr\n    branches: [main]\n',
                     'on:\n  pull_request: *pr\n',
                     'on:\n  pull_request:\n    branches: *b\n',
                     'on:\n  pull_request:\n    branches: &b [main]\n',
                     'on:\n  pull_request:\n    branches:\n      - *b\n',
                     'on:\n  pull_request:\n    <<: *filters\n'):
            with self.subTest(text=text):
                with self.assertRaises(WorkflowUnreadable):
                    pull_request_trigger(text)
        self.assertEqual(pull_request_workflows({'t.yml': 'on: &events [push, pull_request]\n'},
                                                'main'),
                         ([], ['t.yml (YAML construct not read: &events [push, pull_request])']))

    def test_quoted_scalars_in_a_flow_list(self):
        # A comma inside quotes does not separate the items.
        self.assertFalse(runs("on: ['push, pull_request']\n"))
        self.assertTrue(runs("on: ['a,b', \"pull_request\"]\n"))
        self.assertTrue(runs('on:\n  pull_request:\n    branches: ["!x", \'**\']\n'))

    def test_the_workflows_of_a_repository(self):
        files = {'.github/workflows/b.yml': 'on: [pull_request]\n',
                 '.github/workflows/a.yml': 'on: push\n',
                 '.github/workflows/c.yaml': 'name: broken\n'}
        self.assertEqual(pull_request_workflows(files, 'main'),
                         (['.github/workflows/b.yml'],
                          ['.github/workflows/c.yaml (no on key)']))
        self.assertEqual(pull_request_workflows({}, 'main'), ([], []))

    def test_the_workflows_of_this_repository(self):
        directory = ROOT / '.github' / 'workflows'
        files = {f'.github/workflows/{p.name}': p.read_text(encoding='utf-8')
                 for p in directory.glob('*.yml')}
        found, unreadable = pull_request_workflows(files, 'main')
        self.assertEqual(unreadable, [])
        self.assertIn('.github/workflows/test.yml', found)


class BaseWorkflowsTests(unittest.TestCase):
    def git(self, root, *args):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                               '-c', 'commit.gpgsign=false', *args], cwd=root, check=True,
                              capture_output=True, text=True).stdout.strip()

    def test_the_workflows_of_the_base_branch_as_fetched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git(root, 'init', '-q', '-b', 'main')
            workflows = root / '.github' / 'workflows'
            (workflows / 'nested').mkdir(parents=True)
            (workflows / 'test.yml').write_text('on: pull_request\n')
            (workflows / 'other.yaml').write_text('on: push\n')
            (workflows / 'README.md').write_text('not a workflow\n')
            (workflows / 'nested' / 'x.yml').write_text('on: pull_request\n')
            self.git(root, 'add', '-A')
            self.git(root, 'commit', '-q', '-m', 'base')
            self.git(root, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
            # A workflow only in the working tree, not on the fetched base, does not count.
            (workflows / 'local.yml').write_text('on: pull_request\n')
            ws = Workspace(root, '.state', 'main')
            self.assertEqual(ws.base_workflows(),
                             {'.github/workflows/other.yaml': 'on: push\n',
                              '.github/workflows/test.yml': 'on: pull_request\n'})
            ws = Workspace(root, '.state', 'missing')
            with self.assertRaises(WorkspaceError):
                ws.base_workflows()


if __name__ == '__main__':
    unittest.main()
