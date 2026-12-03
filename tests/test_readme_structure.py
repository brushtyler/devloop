"""The README presents devloop to newcomers and indexes its documentation (ADR 0009, Q16, #790).

The lengths of ``README.md`` and ``docs/self-hosting.md`` (#798) are guarded by ADR 0009's dual
word limit (section 4.5, P10 and P12): passing with a warning line above ``SOFT_WORD_LIMIT``, and
failing above ``HARD_WORD_LIMIT``.
"""
import io
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path

import doc_contracts as docs

README = docs.ROOT / 'README.md'
# The example of devloop's own project file, whose [prompts] instructions name a README section.
PROJECT = docs.ROOT / 'ops' / 'host' / 'devloop' / 'project.toml'
DEVELOPMENT = 'docs/development.md'
SELF_HOSTING = 'docs/self-hosting.md'
SELF_HOSTING_PATH = docs.ROOT / SELF_HOSTING
SOFT_WORD_LIMIT = 1500
HARD_WORD_LIMIT = 2000
SELF_HOSTING_SOFT_WORD_LIMIT = 1500
SELF_HOSTING_HARD_WORD_LIMIT = 2000
_HOST_PATH = re.compile(r'(?:^|[\s`("\'])/(?:home|etc|var/lib|usr/local/lib|run|root)/')


def word_count(text):
    """Count whitespace-separated tokens in ``text``, as ``wc -w`` does (ADR 0009, section 4.5)."""
    return len(text.split())


def check_word_limit(case, text, *, soft=SOFT_WORD_LIMIT, hard=HARD_WORD_LIMIT,
                     name='README.md', stream=None):
    """Enforce the dual word limit: warn over ``soft`` without failing, fail over ``hard``."""
    words = word_count(text)
    if words > hard:
        case.fail(f'{name}: {words} words, over the hard limit of {hard} (soft {soft})')
    if words > soft:
        out = sys.stderr if stream is None else stream
        print(f'{name}: {words} words, over the soft limit of {soft} (hard {hard})', file=out)
    return words


class WordLimitTests(unittest.TestCase):
    def test_under_or_at_soft_limit_passes_quietly(self):
        for count in (1, SOFT_WORD_LIMIT):
            buf = io.StringIO()
            words = check_word_limit(self, ' '.join(['word'] * count), stream=buf)
            self.assertEqual(words, count)
            self.assertEqual(buf.getvalue(), '')

    def test_between_soft_and_hard_limit_warns_without_failing(self):
        for count in (SOFT_WORD_LIMIT + 1, HARD_WORD_LIMIT):
            buf = io.StringIO()
            words = check_word_limit(self, ' '.join(['word'] * count), stream=buf)
            self.assertEqual(words, count)
            self.assertIn(f'README.md: {count} words, over the soft limit of {SOFT_WORD_LIMIT} '
                          f'(hard {HARD_WORD_LIMIT})', buf.getvalue())

    def test_over_hard_limit_fails(self):
        buf = io.StringIO()
        with self.assertRaises(AssertionError) as ctx:
            check_word_limit(self, ' '.join(['word'] * (HARD_WORD_LIMIT + 1)), stream=buf)
        self.assertIn(f'README.md: {HARD_WORD_LIMIT + 1} words, over the hard limit of '
                      f'{HARD_WORD_LIMIT} (soft {SOFT_WORD_LIMIT})', str(ctx.exception))
        self.assertEqual(buf.getvalue(), '')

    def test_word_limit_reports_the_given_document_name(self):
        buf = io.StringIO()
        check_word_limit(self, ' '.join(['word'] * (SELF_HOSTING_SOFT_WORD_LIMIT + 1)),
                         soft=SELF_HOSTING_SOFT_WORD_LIMIT, hard=SELF_HOSTING_HARD_WORD_LIMIT,
                         name=SELF_HOSTING, stream=buf)
        self.assertIn(f'{SELF_HOSTING}: {SELF_HOSTING_SOFT_WORD_LIMIT + 1} words, over the soft '
                      f'limit of {SELF_HOSTING_SOFT_WORD_LIMIT} '
                      f'(hard {SELF_HOSTING_HARD_WORD_LIMIT})', buf.getvalue())
        with self.assertRaises(AssertionError) as ctx:
            check_word_limit(self, ' '.join(['word'] * (SELF_HOSTING_HARD_WORD_LIMIT + 1)),
                             soft=SELF_HOSTING_SOFT_WORD_LIMIT, hard=SELF_HOSTING_HARD_WORD_LIMIT,
                             name=SELF_HOSTING, stream=io.StringIO())
        self.assertIn(f'{SELF_HOSTING}: {SELF_HOSTING_HARD_WORD_LIMIT + 1} words, over the hard '
                      f'limit of {SELF_HOSTING_HARD_WORD_LIMIT} '
                      f'(soft {SELF_HOSTING_SOFT_WORD_LIMIT})', str(ctx.exception))

    def test_soft_limit_warning_is_visible_in_unittest_and_run_tests(self):
        expected = (f'README.md: {SOFT_WORD_LIMIT + 1} words, over the soft limit of '
                    f'{SOFT_WORD_LIMIT} (hard {HARD_WORD_LIMIT})')
        tests_dir = str(Path(__file__).resolve().parent)
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / 'scripts').mkdir()
            (tmp / 'tests').mkdir()
            shutil.copy(docs.ROOT / 'scripts' / 'run-tests.py', tmp / 'scripts' / 'run-tests.py')
            (tmp / 'tests' / 'test_soft_limit.py').write_text(textwrap.dedent(f'''\
                import sys, unittest
                class SoftLimitNoticeTest(unittest.TestCase):
                    def test_over_soft_limit_warns_and_passes(self):
                        sys.path.insert(0, {tests_dir!r})
                        from test_readme_structure import SOFT_WORD_LIMIT, check_word_limit
                        check_word_limit(self, ' '.join(['word'] * (SOFT_WORD_LIMIT + 1)))
            '''), encoding='utf-8')
            serial = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'],
                                    cwd=tmp, capture_output=True, text=True, timeout=60)
            parallel = subprocess.run([sys.executable, 'scripts/run-tests.py', '-j', '1'],
                                      cwd=tmp, capture_output=True, text=True, timeout=60)
        self.assertEqual(serial.returncode, 0, serial.stderr)
        self.assertIn(expected, serial.stderr)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertIn(expected, parallel.stdout)


class ReadmeStructureTests(unittest.TestCase):
    def test_the_readme_stays_within_its_word_limits(self):
        check_word_limit(self, README.read_text(encoding='utf-8'))

    def test_the_self_hosting_page_stays_within_its_word_limits(self):
        check_word_limit(self, SELF_HOSTING_PATH.read_text(encoding='utf-8'),
                         soft=SELF_HOSTING_SOFT_WORD_LIMIT,
                         hard=SELF_HOSTING_HARD_WORD_LIMIT,
                         name=SELF_HOSTING)

    def test_the_readme_presents_devloop_without_history(self):
        text = README.read_text(encoding='utf-8')
        self.assertEqual(text.splitlines()[0], '# devloop')
        for forbidden in ('github.com/brushtyler/ssdlc', '**History.**',
                          'The project started as **ssdlc**', 'ssdlc-engine-final',
                          '.ssdlc/', '## Direction', '## Components'):
            self.assertNotIn(forbidden, text)
        self.assertIsNone(_HOST_PATH.search(text), 'README.md must not contain real host paths')

        intro = text.split('\n## ', 1)[0]
        for phrase in ('explicit authority of an operator', 'independent reviewers',
                       '`SOURCE_REPO=brushtyler/devloop`', '(docs/devloop/quickstart.md)'):
            self.assertIn(phrase, intro)

        loop = docs.plan_section('README.md', 'How an issue becomes a merged PR', root=docs.ROOT)
        self.assertIn('```mermaid', text)
        docs.assert_documented(self, loop, [
            'mermaid', 'agent:ready', 'agent:working', 'agent:review', 'agent:changes',
            'agent:ready-to-merge', 'agent:needs-operator', 'operator'])

        controls = docs.plan_section('README.md', 'What you control', root=docs.ROOT)
        docs.assert_documented(self, controls, [
            'agent:ready', 'agent:review', 'agent:changes', 'agent:ready-to-merge',
            'agent:needs-operator', '/devloop approve', '/devloop fix', '/devloop rereview',
            '/devloop retry', '/devloop grant-round', '(docs/devloop/guide.md'])

        setup = docs.plan_section('README.md', 'Set up devloop on a new project', root=docs.ROOT)
        docs.assert_documented(self, setup, [
            'SOURCE_REPO=brushtyler/devloop', 'ops/params.env.example', 'STATE_DIR',
            '(docs/devloop/quickstart.md#1-parameters)', '(docs/devloop/quickstart.md#9-start)'])

        trouble = docs.plan_section('README.md', 'When something goes wrong', root=docs.ROOT)
        docs.assert_documented(self, trouble, [
            'agent:needs-operator', '/devloop retry', '/devloop grant-round', '/devloop fix',
            '/devloop rereview', 'resume', '(docs/devloop/guide.md#'])

        status = docs.plan_section('README.md', 'Status and limits', root=docs.ROOT)
        docs.assert_documented(self, status, [
            'Agent reviews do not replace operator judgment',
            'Merges are explicit by default',
            'Single Linux host',
            'Cost accounting is partial',
            'ops/host/devloop/project.toml'], issues=[14, 43])

        audience = docs.plan_section('README.md', 'Documentation by audience', root=docs.ROOT)
        docs.assert_documented(self, audience, [
            'devloop/', 'core/', 'Operator', 'Installer', 'Roles', 'Developers', 'Decisions',
            '(docs/adr/README.md)', '(docs/devloop.md)'])

    def test_the_development_guide_is_linked_and_covers_its_scope(self):
        # Issue #246 (ADR 0003, I9): tests, documentation tests, devloop CI, map, pinned controller.
        self.assertIn(DEVELOPMENT, docs.user_facing_docs().names)
        # ADR 0009, Q3 (#797): the section is "Developing devloop", the name the project file
        # gives in [prompts] instructions.
        developing = docs.plan_section('README.md', 'Developing devloop', root=docs.ROOT)
        docs.assert_documented(self, developing, [
            'devloop is developed by devloop',
            "project owner's direction",
            '(docs/self-hosting.md)',
            '(docs/development.md)',
        ])
        self.assertNotIn('## Developing SSDLC', README.read_text(encoding='utf-8'))
        project = tomllib.loads(PROJECT.read_text(encoding='utf-8'))
        self.assertIn('the README section "Developing devloop"', project['prompts']['instructions'])
        sections = {
            'Running the tests': ['scripts/run-tests.py', '-j N',
                                  "python3 -m unittest discover -s tests -p 'test_name.py'",
                                  'tests/test_engine_removed.py'],
            'Documentation tests': ['tests/test_doc_links.py', 'tests/doc_contracts.py',
                                    '<!-- doc-links: ignore -->', 'user_facing_docs()',
                                    'records of their time'],
            'CI': ['.github/workflows/devloop.yml', '.github/workflows/test.yml',
                   'without installing the requirements', 'Isolated A5 Recovery Benchmark'],
            'Documents follow the code': ['[docs.map]', '#203',
                                          'Who changes a mapped file updates its documents',
                                          'blocking finding'],
            'The pinned controller': ['(self-hosting.md)'],
        }
        for heading, phrases in sections.items():
            docs.assert_documented(self, docs.plan_section(DEVELOPMENT, heading, root=docs.ROOT),
                                   phrases)

    def test_the_self_hosting_page_is_linked_and_covers_its_scope(self):
        # Issue #798 (ADR 0009): dedicated self-hosting page, present tense, no history,
        # linked from README.md and docs/development.md, with ADR 0001/0006/0007 pointers.
        self.assertIn(SELF_HOSTING, docs.user_facing_docs().names)
        text = SELF_HOSTING_PATH.read_text(encoding='utf-8')
        self.assertEqual(text.splitlines()[0], '# How devloop develops itself')
        self.assertIsNone(_HOST_PATH.search(text), f'{SELF_HOSTING} must not contain real host paths')
        sections = {
            'Who does what': ['agent:ready', 'docs/adr/', 'independent reviewers',
                              'Supervisor', 'Coordinator',
                              '(adr/0002-ruoli-e-responsabilita.md)'],
            'The pinned controller': ['python3 -m devloop pin <ref>', 'scripts/devloop-pinned',
                                      'read-only copy', 'smoke test',
                                      '(devloop/guide.md#run-from-a-pinned-installation)'],
            'Pinning after a merge': ['[pin] auto', 'devloop/', 'core/',
                                      'sensitive_path_lists', 'auto = false',
                                      '(devloop/guide.md#pin-after-a-merge)'],
            'Rules a PR cannot change for itself': [
                'devloop/config.toml', 'devloop/schemas/', 'devloop/prompts/',
                'sensitive_paths', 'protected_paths', 'operator_only_paths',
                'two independent reviewers',
                '(devloop/guide.md#changes-to-the-trust-policy)',
            ],
            'Host configuration, host steps, and maintenance': [
                'ops/host/devloop/project.toml', 'ops/host/devloop/overlay.toml',
                'ops/host/migrate.md', 'host_step', 'maintenance start',
                '(devloop/reference.md#project-file)',
                '(devloop/guide.md#the-maintenance-of-the-host)',
            ],
            'Limits': [
                'Agent reviews do not replace operator judgment',
                'smoke test is not full runtime verification',
                'Prompt injection', 'Host isolation boundaries',
                '(devloop/guide.md#limits)',
            ],
        }
        for heading, phrases in sections.items():
            docs.assert_documented(self, docs.plan_section(SELF_HOSTING, heading, root=docs.ROOT),
                                   phrases)
        for adr in ('adr/0001-prodotto-unico-fasi-su-tracker.md',
                    'adr/0006-devloop-su-altri-repository.md',
                    'adr/0007-da-ssdlc-a-devloop.md'):
            self.assertIn(adr, text)

    def test_the_minimum_python_version_is_declared(self):
        # Issue #736: Python 3.11 is the minimum supported version, in the README, in the
        # installation guide and in the development guide, with the workflows that test it.
        status = docs.plan_section('README.md', 'Status and limits', root=docs.ROOT)
        docs.assert_documented(self, status, ['with Python 3.11 or later, the minimum supported '
                                              'version'])
        platform = docs.plan_section('ops/README.md', 'Piattaforma verificata', root=docs.ROOT)
        docs.assert_documented(self, platform, ['**Python 3.11 o successivo.** È la versione '
                                                'minima supportata di devloop'], issues=[736])
        ci = docs.plan_section(DEVELOPMENT, 'CI', root=docs.ROOT)
        docs.assert_documented(self, ci, ['The minimum supported version is Python 3.11',
                                          '`shutil.rmtree` with `onerror`',
                                          '`test.yml` runs the suite on Python 3.12 and on '
                                          'Python 3.11, with the job `Unit Tests (Python 3.11)`',
                                          '`devloop.yml` stays on Python 3.12'],
                               issues=[736])

    def test_the_multi_agent_requirement_is_declared(self):
        # Issue #799: devloop requires at least two agents from different providers, declared
        # before the installation steps and in Status and limits, with the link to the reference
        # and without claiming OpenRouter as a supported backend.
        text = README.read_text(encoding='utf-8')
        before_setup = text.split('\n## Set up devloop on a new project\n', 1)[0]
        self.assertIn('at least two agents from different providers', before_setup)
        self.assertIn('(docs/devloop/reference.md#author-and-reviewer-independence)', before_setup)
        self.assertNotIn('OpenRouter', before_setup)
        status = docs.plan_section('README.md', 'Status and limits', root=docs.ROOT)
        docs.assert_documented(self, status, [
            'At least two agents from different providers are required',
            'does not work with a single agent',
            '(docs/devloop/reference.md#author-and-reviewer-independence)',
            'open an issue',
            'OpenRouter is not a supported backend'])
        self.assertNotIn('OpenRouter reports metered usage', text)

    def test_every_documentation_page_stays_reachable_from_the_readme(self):
        names = set(docs.user_facing_docs().names)
        pages = sorted(path.relative_to(docs.ROOT).as_posix()
                       for pattern in ('docs/*.md', 'docs/devloop/*.md')
                       for path in docs.ROOT.glob(pattern))
        self.assertEqual([page for page in pages if page not in names], [])


if __name__ == '__main__':
    unittest.main()
