"""devloop: the error lines of the failed CI jobs in the `ci` finding and in the review prompt
(#873).

For each failed GitHub Actions job of the head the dispatcher reads the log of its failed step
(`gh run view --job <id> --log-failed`) and shows its last lines, under the name of the job and
within a limit per job, in the `ci` finding and in the CI section of the review and fix prompts.
A log `gh` cannot read gives its reason, without the details of the host.
"""

import json
import unittest

from devloop import markdown
from devloop.context import format_ci_summary
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.localtests import (FAILED_STEP_CHARS, FAILED_STEP_LINES, failed_step_lines,
                                rest_failed_step_lines)
from devloop.redact import HOST_KEY_FILE, HOST_PATH, Redactor, without_host_details
from devloop.review import (CI_DETAIL_BUDGET, CI_NAME_CHARS, CI_NAMES_BUDGET, TEXTS,
                            ci_failure_detail)
from helpers.devloop_fakes import SHA1, FakeGH
from test_devloop import CFG, FakeRunner, FakeWS, pr, raw_review
from test_devloop_ledger import SnapLedgerGH

RUN = 42


def check(job, name):
    return {'name': name, 'bucket': 'fail', 'conclusion': 'failure', 'run_id': RUN,
            'link': f'https://github.com/o/r/actions/runs/{RUN}/job/{job}', 'duration_s': 30}


def gh_lines(job, step, texts):
    """``texts`` as `gh run view --log-failed` prints them: job, step, timestamp, text."""
    return '\n'.join(f'{job}\t{step}\t2026-12-04T10:00:{i % 60:02d}.1234567Z {text}'
                     for i, text in enumerate(texts))


LINT = gh_lines('Lint', 'Run ruff', ['ruff check .', 'x.py:3:1: F401 `os` imported but unused',
                                     'Found 1 error.', '##[error]Process completed with exit '
                                     'code 1.'])
# A long suite: more lines than a job may show.
SUITE = gh_lines('Unit Tests', 'Run tests', [f'line {i}' for i in range(200)]
                 + ['FAILED MODULE test_x', '##[error]Process completed with exit code 1.'])
UNREADABLE = ('gh run view --job 1: failed to get run log: open /home/devloop/state/gh-tmp/'
              'gh-cli-cache/run-log-42-1.zip: permission denied')


def ci_record(gh):
    (body,) = [b for _, b in gh.comments if markdown.read_marker(b, 'review')]
    return body, markdown.read_marker(body, 'review')


class FailedStepLinesTests(unittest.TestCase):
    def test_the_lines_lose_the_prefix_of_gh_and_the_colour_codes(self):
        log = gh_lines('Lint', 'Run ruff', ['\x1b[31mred\x1b[0m', 'plain', '', ''])
        self.assertEqual(failed_step_lines(log), ['red', 'plain'])
        # A line without the prefix stays as it is.
        self.assertEqual(failed_step_lines('just a line'), ['just a line'])
        # A REST job log line loses its BOM and UTC timestamp too (#1109).
        self.assertEqual(failed_step_lines('\ufeff2026-12-11T10:00:01.1234567Z \x1b[31mboom\x1b[0m'),
                         ['boom'])
        self.assertEqual(failed_step_lines(''), [])
        self.assertEqual(failed_step_lines(None), [])

    def test_the_last_lines_within_the_limits(self):
        lines = failed_step_lines(SUITE)
        self.assertEqual(len(lines), FAILED_STEP_LINES)
        self.assertEqual(lines[-1], '##[error]Process completed with exit code 1.')
        long = failed_step_lines('\n'.join('x' * 500 for _ in range(20)))
        self.assertLessEqual(len('\n'.join(long)), FAILED_STEP_CHARS)
        # A single line longer than the limit keeps its end.
        (only,) = failed_step_lines('a' * 10 + 'b' * FAILED_STEP_CHARS)
        self.assertEqual(only, 'b' * FAILED_STEP_CHARS)


class RestFailedStepTests(unittest.TestCase):
    """#1109: extracting the failed step from the single-job REST log using job metadata."""

    def test_same_second_boundaries_drop_neighbour_steps(self):
        job = {
            'status': 'completed', 'conclusion': 'failure',
            'steps': [
                {'name': 'Checkout', 'status': 'completed', 'conclusion': 'success', 'number': 1,
                 'started_at': '2026-12-11T10:00:01Z', 'completed_at': '2026-12-11T10:00:04Z'},
                {'name': 'Run tests', 'status': 'completed', 'conclusion': 'failure', 'number': 2,
                 'started_at': '2026-12-11T10:00:04Z', 'completed_at': '2026-12-11T10:00:04Z'},
                {'name': 'Post Checkout', 'status': 'completed', 'conclusion': 'success',
                 'number': 3, 'started_at': '2026-12-11T10:00:04Z',
                 'completed_at': '2026-12-11T10:00:05Z'},
            ],
        }
        log = '\n'.join((
            '\ufeff2026-12-11T10:00:04.1000000Z Checkout finished.',
            '2026-12-11T10:00:04.3000000Z ##[group]Run pytest',
            '2026-12-11T10:00:04.3100000Z pytest',
            '2026-12-11T10:00:04.3200000Z ##[endgroup]',
            '2026-12-11T10:00:04.4000000Z FAILED tests/test_a.py::test_x',
            '2026-12-11T10:00:04.5000000Z ##[error]Process completed with exit code 1.',
            '2026-12-11T10:00:04.6000000Z Post job cleanup.',
            '2026-12-11T10:00:05.1000000Z Cleaning up orphan processes',
        ))
        lines = rest_failed_step_lines(log, job)
        self.assertEqual(lines, [
            '##[group]Run pytest', 'pytest', '##[endgroup]',
            'FAILED tests/test_a.py::test_x', '##[error]Process completed with exit code 1.',
        ])

    def test_group_header_fallback_when_steps_have_no_timestamps(self):
        job = {
            'status': 'completed', 'conclusion': 'failure',
            'steps': [
                {'name': 'Set up job', 'status': 'completed', 'conclusion': 'success'},
                {'name': 'Run tests', 'status': 'completed', 'conclusion': 'success'},
                {'name': 'Run tests', 'status': 'completed', 'conclusion': 'failure'},
                {'name': 'Upload', 'status': 'completed', 'conclusion': 'success'},
            ],
        }
        log = '\n'.join((
            '##[group]Run tests',
            'passed first run',
            '##[group]Run tests',
            '##[endgroup]',
            'AssertionError: expected 1 == 2',
            '##[error]Process completed with exit code 1.',
            '##[group]Upload',
            'uploaded artifacts',
        ))
        lines = rest_failed_step_lines(log, job)
        self.assertEqual(lines, [
            '##[group]Run tests', '##[endgroup]',
            'AssertionError: expected 1 == 2', '##[error]Process completed with exit code 1.',
        ])

    def test_multiple_failed_steps_and_empty_cases(self):
        job = {
            'status': 'completed', 'conclusion': 'failure',
            'steps': [
                {'name': 'Step A', 'status': 'completed', 'conclusion': 'failure', 'number': 1,
                 'started_at': '2026-12-11T10:00:01Z', 'completed_at': '2026-12-11T10:00:02Z'},
                {'name': 'Step B', 'status': 'completed', 'conclusion': 'failure', 'number': 2,
                 'started_at': '2026-12-11T10:00:03Z', 'completed_at': '2026-12-11T10:00:04Z'},
            ],
        }
        log = '\n'.join((
            '2026-12-11T10:00:01.500Z error A',
            '2026-12-11T10:00:03.500Z error B',
        ))
        self.assertEqual(rest_failed_step_lines(log, job), ['error A', 'error B'])
        # Non-completed, passing, missing failed step, or no lines for the failed step -> empty.
        self.assertEqual(rest_failed_step_lines(log, dict(job, status='in_progress')), [])
        self.assertEqual(rest_failed_step_lines(log, dict(job, conclusion='success')), [])
        self.assertEqual(rest_failed_step_lines(log, dict(job, steps=[
            {'name': 'Ok', 'status': 'completed', 'conclusion': 'success'}])), [])
        self.assertEqual(rest_failed_step_lines('2026-12-11T10:00:00.100Z setup only', job), [])

    def test_ambiguous_shared_second_lines_without_failed_step_evidence_return_empty(self):
        job = {
            'status': 'completed', 'conclusion': 'failure',
            'steps': [
                {'name': 'Set up job', 'status': 'completed', 'conclusion': 'success', 'number': 1,
                 'started_at': '2026-12-11T10:00:00Z', 'completed_at': '2026-12-11T10:00:01Z'},
                {'name': 'Run tests', 'status': 'completed', 'conclusion': 'failure', 'number': 2,
                 'started_at': '2026-12-11T10:00:01Z', 'completed_at': '2026-12-11T10:00:05Z'},
                {'name': 'Post Checkout', 'status': 'completed', 'conclusion': 'success',
                 'number': 3, 'started_at': '2026-12-11T10:00:05Z',
                 'completed_at': '2026-12-11T10:00:06Z'},
            ],
        }
        # Only plain output from the previous passing step in the shared start second -> empty.
        self.assertEqual(rest_failed_step_lines('\n'.join((
            '2026-12-11T10:00:01.0100000Z setup completed successfully',
            '2026-12-11T10:00:06.1000000Z Cleaning up orphan processes',
        )), job), [])
        # A non-Run group from Set up job in the shared start second is not a step delimiter.
        self.assertEqual(rest_failed_step_lines('\n'.join((
            '2026-12-11T10:00:01.0100000Z ##[group]Complete job name',
            '2026-12-11T10:00:01.0200000Z Unit Tests (Python 3.12)',
            '2026-12-11T10:00:01.0300000Z ##[endgroup]',
        )), job), [])
        # Only cleanup, next-step group, or ambiguous output in the shared end second -> empty.
        for end_only in (
            '2026-12-11T10:00:05.9000000Z Post job cleanup.',
            '2026-12-11T10:00:05.9000000Z ##[group]Post Checkout\n'
            '2026-12-11T10:00:05.9500000Z cleaned up',
            '2026-12-11T10:00:05.9000000Z ##[group]Run rm -rf tmp\n'
            '2026-12-11T10:00:05.9500000Z cleaned tmp',
            '2026-12-11T10:00:01.0100000Z setup completed successfully\n'
            '2026-12-11T10:00:05.9000000Z Post checkout done',
        ):
            with self.subTest(end_only=end_only):
                self.assertEqual(rest_failed_step_lines(end_only, job), [])
        # A generic `##[group]Run ...` emitted internally by a passing previous step (e.g. a
        # composite action) started in the previous second and ending in the shared start second
        # does not match the failed step name and must still return empty without other evidence.
        prepare_job = {
            **job,
            'steps': [dict(job['steps'][0], name='Prepare environment'), *job['steps'][1:]],
        }
        composite_prev = '\n'.join((
            '2026-12-11T10:00:00.1000000Z ##[group]Run org/prepare@v1',
            '2026-12-11T10:00:01.0100000Z ##[group]Run echo prepare',
            '2026-12-11T10:00:01.0200000Z ##[endgroup]',
            '2026-12-11T10:00:01.0300000Z setup completed successfully',
            '2026-12-11T10:00:06.1000000Z Cleaning up orphan processes',
        ))
        self.assertEqual(rest_failed_step_lines(composite_prev, prepare_job), [])
        # Generic Run groups in a shared start second without failed-step confirmation (error
        # marker, exclusive-second line, or matching step name) stay empty even when multiple
        # groups appear; once confirmed, the earlier neighbour group is trimmed out.
        same_sec_prev = {
            'status': 'completed', 'conclusion': 'failure',
            'steps': [
                {'name': 'Prepare', 'status': 'completed', 'conclusion': 'success', 'number': 1,
                 'started_at': '2026-12-11T10:00:01Z', 'completed_at': '2026-12-11T10:00:01Z'},
                {'name': 'Run tests', 'status': 'completed', 'conclusion': 'failure', 'number': 2,
                 'started_at': '2026-12-11T10:00:01Z', 'completed_at': '2026-12-11T10:00:05Z'},
            ],
        }
        prev_only = '\n'.join((
            '2026-12-11T10:00:01.1000000Z ##[group]Run echo prepare',
            '2026-12-11T10:00:01.1100000Z ##[endgroup]',
            '2026-12-11T10:00:01.1200000Z prepare',
        ))
        self.assertEqual(rest_failed_step_lines(prev_only, same_sec_prev), [])
        two_generic_runs = prev_only + '\n' + '\n'.join((
            '2026-12-11T10:00:01.4000000Z ##[group]Run echo step2',
            '2026-12-11T10:00:01.5000000Z prepare step2',
        ))
        self.assertEqual(rest_failed_step_lines(two_generic_runs, same_sec_prev), [])
        both_runs_confirmed = prev_only + '\n' + '\n'.join((
            '2026-12-11T10:00:01.4000000Z ##[group]Run pytest',
            '2026-12-11T10:00:01.5000000Z FAILED test_a.py::test_x',
            '2026-12-11T10:00:01.6000000Z ##[error]Process completed with exit code 1.',
        ))
        self.assertEqual(rest_failed_step_lines(both_runs_confirmed, same_sec_prev), [
            '##[group]Run pytest', 'FAILED test_a.py::test_x',
            '##[error]Process completed with exit code 1.',
        ])
        matching_name_confirmed = prev_only + '\n' + '\n'.join((
            '2026-12-11T10:00:01.4000000Z ##[group]Run tests',
            '2026-12-11T10:00:01.5000000Z FAILED test_a.py::test_x',
        ))
        self.assertEqual(rest_failed_step_lines(matching_name_confirmed, same_sec_prev), [
            '##[group]Run tests', 'FAILED test_a.py::test_x',
        ])
        # A Set up job group followed by a Run group in the shared start second drops the setup.
        with_run = '\n'.join((
            '2026-12-11T10:00:01.0100000Z ##[group]Complete job name',
            '2026-12-11T10:00:01.0200000Z Unit Tests (Python 3.12)',
            '2026-12-11T10:00:01.0300000Z ##[endgroup]',
            '2026-12-11T10:00:01.2000000Z ##[group]Run pytest',
            '2026-12-11T10:00:02.0000000Z FAILED test_a.py::test_x',
        ))
        self.assertEqual(rest_failed_step_lines(with_run, job), [
            '##[group]Run pytest', 'FAILED test_a.py::test_x',
        ])
        # When exclusive-second lines confirm the failed step ran, keep the window even without
        # a ##[group] delimiter in the shared start second.
        confirmed = '\n'.join((
            '2026-12-11T10:00:01.1000000Z FAIL src/a.test.js',
            '2026-12-11T10:00:02.0000000Z   expected 1, received 2',
        ))
        self.assertEqual(rest_failed_step_lines(confirmed, job), [
            'FAIL src/a.test.js', '  expected 1, received 2',
        ])


# A failed Jest step (#930): the error blocks of the failed tests come first, then much output,
# then the final table; the tail alone has only the table.
JEST = gh_lines('Tests', 'Run jest', [
    '> app@1.0.0 test', '> jest --ci',
    'FAIL src/orders.test.js',
    '  ● Orders › totals the lines', '',
    '    expect(received).toBe(expected) // Object.is equality', '',
    '    Expected: 42', '    Received: 41', '',
    "      10 |   it('totals the lines', () => {",
    '    > 11 |     expect(total(lines)).toBe(42);',
    '      12 |   });', '      13 |   it(1);', '      14 |   it(2);', '      15 | });', '',
    '      at Object.<anonymous> (src/orders.test.js:11:26)', '',
    'PASS src/users.test.js',
    'FAIL src/db.test.js',
    '  ● Database › saves an order', '',
    '    error: relation "orders" does not exist', '',
    '      at Parser.parseErrorMessage (node_modules/pg-protocol/dist/parser.js:283:98)', '',
    '  ● Console', '', '    console.log', '      connected', '']
    + [f'  query {i}: SELECT * FROM table_{i} WHERE id = $1' for i in range(120)]
    + ['Test Suites: 2 failed, 1 passed, 3 total',
       'Tests:       2 failed, 30 passed, 32 total',
       'Snapshots:   0 total', 'Time:        12.3 s', 'Ran all test suites.',
       '##[error]Process completed with exit code 1.'])


class FailureLinesFirstTests(unittest.TestCase):
    """#930: the lines that tell which tests failed and why come before the tail."""

    def test_a_jest_log_shows_both_failed_tests_and_their_assertions(self):
        lines = failed_step_lines(JEST)
        self.assertLessEqual(len(lines), FAILED_STEP_LINES)
        self.assertLessEqual(len('\n'.join(lines)), FAILED_STEP_CHARS)
        for wanted in ('FAIL src/orders.test.js', '  ● Orders › totals the lines',
                       '    Expected: 42', '    Received: 41', 'FAIL src/db.test.js',
                       '  ● Database › saves an order',
                       '    error: relation "orders" does not exist'):
            self.assertIn(wanted, lines)
        # The failures come first, in the order of the log, then the tail with the table.
        self.assertEqual(lines[0], 'FAIL src/orders.test.js')
        self.assertLess(lines.index('  ● Orders › totals the lines'),
                        lines.index('  ● Database › saves an order'))
        self.assertLess(lines.index('    error: relation "orders" does not exist'),
                        lines.index('Tests:       2 failed, 30 passed, 32 total'))
        self.assertIn('Test Suites: 2 failed, 1 passed, 3 total', lines)
        self.assertEqual(lines[-1], '##[error]Process completed with exit code 1.')
        # The console output of Jest is not a failure, and a block has a limited number of lines.
        self.assertNotIn('  ● Console', lines)
        self.assertNotIn('      15 | });', lines)
        self.assertNotIn('', lines[:lines.index('…')])

    def test_other_runners_show_their_error_lines(self):
        log = gh_lines('Tests', 'Run pytest', [
            'FAILED tests/test_a.py::test_one - AssertionError: assert 1 == 2',
            'Traceback (most recent call last):', 'ValueError: Error: bad value']
            + [f'noise {i}' for i in range(100)] + ['=== 1 failed in 0.1s ==='])
        lines = failed_step_lines(log)
        self.assertEqual(lines[:4], ['FAILED tests/test_a.py::test_one - AssertionError: '
                                     'assert 1 == 2', 'Traceback (most recent call last):',
                                     'ValueError: Error: bad value', '…'])
        self.assertEqual(lines[-1], '=== 1 failed in 0.1s ===')
        self.assertEqual(len(lines), FAILED_STEP_LINES)

    def test_without_failure_lines_before_the_tail_the_tail_stays(self):
        # SUITE's FAILED MODULE line is already among its last lines.
        self.assertEqual(failed_step_lines(SUITE)[0], 'line 162')
        log = gh_lines('Tests', 'Run', [f'noise {i}' for i in range(100)])
        self.assertEqual(failed_step_lines(log), [f'noise {i}' for i in range(60, 100)])

    def test_many_failures_stay_within_the_limits(self):
        log = gh_lines('Tests', 'Run jest', [
            line for i in range(60) for line in (
                f'FAIL src/t{i}.test.js', f'  ● T{i} › case {i}', '    ' + 'x' * 200, '')]
            + [f'noise {i}' for i in range(100)] + ['Tests:       60 failed, 60 total'])
        lines = failed_step_lines(log)
        self.assertLessEqual(len(lines), FAILED_STEP_LINES)
        self.assertLessEqual(len('\n'.join(lines)), FAILED_STEP_CHARS)
        self.assertEqual(lines[:2], ['FAIL src/t0.test.js', '  ● T0 › case 0'])
        self.assertEqual(lines[-1], 'Tests:       60 failed, 60 total')
        # The same block repeated (the summary of Jest) is shown once.
        twice = gh_lines('T', 'R', ['FAIL a.test.js', '  ● A › b', '    boom', '']
                         + [f'noise {i}' for i in range(100)]
                         + ['FAIL a.test.js', '  ● A › b', '    boom', '']
                         + [f'more {i}' for i in range(100)])
        self.assertEqual(failed_step_lines(twice).count('  ● A › b'), 1)

    def test_same_test_name_in_two_files_shows_both_assertions(self):
        # Two tests with the same full name in different files are two failures, not the
        # summary repeating one.
        log = gh_lines('Tests', 'Run jest', [
            'FAIL src/orders.test.js', '  ● API › returns success', '',
            '    Expected: 200', '    Received: 500', '',
            'FAIL src/users.test.js', '  ● API › returns success', '',
            '    Expected: 201', '    Received: 403', '']
            + [f'noise {i}' for i in range(120)] + ['Tests:       2 failed, 2 total'])
        lines = failed_step_lines(log)
        for wanted in ('    Expected: 200', '    Received: 500', '    Expected: 201',
                       '    Received: 403'):
            self.assertIn(wanted, lines)
        self.assertEqual(lines.count('  ● API › returns success'), 2)

    def test_a_failure_line_near_the_end_keeps_the_tail_before_it(self):
        # unittest's final FAILED line is a failure line among the last ones: the lines before
        # it (the frame of the test, the duration) stay in the tail.
        log = gh_lines('Tests', 'Run unittest', [
            'FAIL: test_total (tests.test_orders.T)', 'Traceback (most recent call last):']
            + [f'  stack {i}' for i in range(70)]
            + ['  File "tests/test_orders.py", line 18, in test_total',
               '    self.assertEqual(total, 42)', 'AssertionError: 41 != 42', '',
               'Ran 1 test in 0.010s', '', 'FAILED (failures=1)',
               '##[error]Process completed with exit code 1.'])
        lines = failed_step_lines(log)
        self.assertLessEqual(len(lines), FAILED_STEP_LINES)
        self.assertLessEqual(len('\n'.join(lines)), FAILED_STEP_CHARS)
        self.assertEqual(lines[:3], ['FAIL: test_total (tests.test_orders.T)',
                                     'Traceback (most recent call last):', '…'])
        for wanted in ('  File "tests/test_orders.py", line 18, in test_total',
                       '    self.assertEqual(total, 42)', 'Ran 1 test in 0.010s',
                       'FAILED (failures=1)'):
            self.assertIn(wanted, lines)
        self.assertEqual(lines.count('FAILED (failures=1)'), 1)
        self.assertEqual(lines[-1], '##[error]Process completed with exit code 1.')
        self.assertGreater(len(lines), 30)


class HostDetailsTests(unittest.TestCase):
    def test_paths_and_key_files_leave_the_text(self):
        text = without_host_details(UNREADABLE + ' (key /etc/devloop/x.2026-01-01.private-key.pem;'
                                    ' see https://api.github.com/repos/o/r)')
        self.assertNotIn('/home/', text)
        self.assertNotIn('/etc/', text)
        self.assertNotIn('private-key', text)
        self.assertIn(f'open {HOST_PATH}: permission denied', text)
        self.assertIn(f'key {HOST_PATH};', text)
        self.assertIn('https://api.github.com/repos/o/r', text)
        self.assertEqual(without_host_details('read x.2026-01-01.private-key.pem'),
                         f'read {HOST_KEY_FILE}')

    def test_the_redactor_names_the_parameters_first(self):
        redactor = Redactor(paths=[('STATE_DIR', '/home/devloop/state')])
        self.assertIn('open $STATE_DIR/gh-tmp/gh-cli-cache/run-log-42-1.zip: permission denied',
                      without_host_details(UNREADABLE, redactor))


class CIFindingTests(unittest.TestCase):
    def make(self, details, logs=None, errors=None):
        self.gh = FakeGH()
        self.gh.details = details
        self.gh.logs = dict(logs or {})
        self.gh.log_errors = dict(errors or {})
        self.lines, self.now = [], 1_795_000_000.0
        return Dispatcher(CFG, self.gh, FakeWS(), FakeRunner(), log=self.lines.append,
                          clock=lambda: self.now)

    def test_an_unreadable_log_gives_its_reason_without_host_details(self):
        # No ci finding without the log (#1055): after the wait, the escalation says why.
        d = self.make([check(1, 'Lint')], errors={(RUN, 1): UNREADABLE})
        d._do_ci_failed(pr(checks='fail'))
        self.assertEqual(self.gh.comments, [])
        self.now += CFG.ci.required_timeout_minutes * 60
        d._do_ci_failed(pr(checks='fail'))
        ((_, body),) = self.gh.comments
        self.assertEqual(markdown.read_marker(body, 'notice')['class'], 'ci_infrastructure')
        self.assertIn('`Lint`', body)
        self.assertIn(f'failed to get run log: open {HOST_PATH}: permission denied', body)
        self.assertNotIn('/home/', body)
        # The whole reason stays in the run.log.
        self.assertTrue(any(UNREADABLE in line for line in self.lines))

    def test_an_unreadable_log_of_a_run_without_jobs_gives_its_reason_too(self):
        # No failed check with a job in its link: the tail of the run, as before #873.
        d = self.make([], errors={'42': UNREADABLE.replace('--job 1', '42')})
        d._do_ci_failed(pr(checks='fail'))
        body, record = ci_record(self.gh)
        detail = record['blocking_findings'][0]['detail']
        self.assertIn('42', detail)
        self.assertIn(f'open {HOST_PATH}: permission denied', detail)
        self.assertNotIn('/home/', body)

    def test_the_tail_of_a_run_without_jobs_names_the_workspace_of_the_runner(self):
        # #1199: the traceback of a runner on another host, in the tail of the run.
        d = self.make([], logs={'42': gh_lines('Unit Tests', 'Run tests', [
            '  File "/home/runner/work/r/r/tests/test_x.py", line 7, in test_total',
            '  File "\x1b[31m/__w/r/r/tests/test_k.py\x1b[0m", line 9, in test_container',
            '  File "D:\\a\\r\\r\\tests\\test_w.py", line 4, in test_windows',
            'AssertionError: 3 != 4'])})
        d._do_ci_failed(pr(checks='fail'))
        body, record = ci_record(self.gh)
        for text in (body, record['blocking_findings'][0]['detail']):
            self.assertIn('File "$GITHUB_WORKSPACE/tests/test_x.py", line 7', text)
            self.assertIn('File "$GITHUB_WORKSPACE/tests/test_k.py", line 9', text)
            self.assertIn('File "$GITHUB_WORKSPACE\\tests\\test_w.py", line 4', text)
            for workspace in ('/home/runner', '/__w/', 'D:\\a\\', '\x1b['):
                self.assertNotIn(workspace, text)

    def test_each_failed_job_with_its_error_lines_within_the_limit(self):
        d = self.make([check(1, 'Lint'), check(2, 'Unit Tests')],
                      logs={(RUN, 1): LINT, (RUN, 2): SUITE})
        d._do_ci_failed(pr(checks='fail'))
        _, record = ci_record(self.gh)
        detail = record['blocking_findings'][0]['detail']
        lint, suite = detail.split('`Unit Tests`')
        self.assertIn('`Lint`', lint)
        self.assertIn('x.py:3:1: F401 `os` imported but unused', lint)
        self.assertIn('Found 1 error.', lint)
        self.assertNotIn('line 199', lint)
        self.assertIn('FAILED MODULE test_x', suite)
        self.assertIn('line 199', suite)
        # The oldest lines of the long job are left out: only the last ones fit.
        self.assertNotIn('line 100\n', suite)
        block = suite.split('```text\n', 1)[1].split('\n```', 1)[0]
        self.assertEqual(len(block.splitlines()), FAILED_STEP_LINES)
        self.assertLessEqual(len(block), FAILED_STEP_CHARS)
        # No prefix of gh in the lines.
        self.assertNotIn('\tRun tests\t', detail)

    def test_a_failed_step_without_lines_says_so(self):
        # The ci finding waits for its lines (#1055): none goes out without them.
        d = self.make([check(1, 'Lint')], logs={(RUN, 1): ''})
        d._do_ci_failed(pr(checks='fail'))
        self.assertEqual(self.gh.comments, [])
        self.assertTrue(any('the log of the failed step of Lint is not available yet' in line
                            for line in self.lines))
        # The detail of a job without lines, as the summary of the CI shows it.
        self.assertEqual(ci_failure_detail([{'name': 'Lint', 'bucket': 'fail',
                                             'failed_step': {'lines': []}}], CFG.language),
                         TEXTS.texts(CFG.language)('ci_job_no_lines', job='Lint'))

    def test_every_failed_job_has_its_lines(self):
        # Five jobs, one line each: each one is shown, none only named.
        count = 5
        d = self.make([check(i, f'J{i}') for i in range(1, count + 1)],
                      logs={(RUN, i): gh_lines(f'J{i}', 's', [f'ERROR_UNIQUE_{i}'])
                            for i in range(1, count + 1)})
        d._do_ci_failed(pr(checks='fail'))
        _, record = ci_record(self.gh)
        detail = record['blocking_findings'][0]['detail']
        for i in range(1, count + 1):
            self.assertIn(f'`J{i}`', detail)
            self.assertIn(f'ERROR_UNIQUE_{i}', detail)
        self.assertEqual(ci_failure_detail([{'name': 'ok', 'bucket': 'pass'}]), '')

    def test_unicode_lines_of_many_jobs_fit_the_comment(self):
        # The marker escapes each character that is not ASCII (``\\u00e9``) before Base64: the
        # lines of many jobs are cut on their serialized size, and the round is applied.
        count = 6
        d = self.make([check(i, f'J{i}') for i in range(1, count + 1)],
                      logs={(RUN, i): gh_lines(f'J{i}', 's',
                                               ['é' * 70] * 39 + [f'ÉRREUR_{i}'])
                            for i in range(1, count + 1)})
        d._do_ci_failed(pr(checks='fail'))
        body, record = ci_record(self.gh)
        self.assertLessEqual(len(body), markdown.MAX_BODY)
        self.assertNotIn(markdown.TEXTS.texts(CFG.language)('truncated'), body)
        detail = record['blocking_findings'][0]['detail']
        for i in range(1, count + 1):
            # The last line of each job, the most recent, stays.
            self.assertIn(f'`J{i}`', detail)
            self.assertIn(f'ÉRREUR_{i}', detail)
        self.assertIn('agent:changes', self.gh.labels[100])

    def test_many_jobs_with_long_names_fit_the_comment(self):
        # The names of the failed checks are in the title and in the summary too: the detail
        # gets the room the whole record leaves, and the round is applied (R2-1).
        count = 80
        names = [f'J{i:02d}-' + 'n' * 196 for i in range(count)]
        d = self.make([check(i, names[i]) for i in range(count)],
                      logs={(RUN, i): gh_lines(names[i], 's', [f'ERROR_UNIQUE_{i}'])
                            for i in range(count)})
        failing = pr(checks='fail')
        failing.failed_checks = list(names)
        d._do_ci_failed(failing)
        body, record = ci_record(self.gh)
        self.assertLessEqual(len(body), markdown.MAX_BODY)
        detail = record['blocking_findings'][0]['detail']
        self.assertIn('ERROR_UNIQUE_0\n', detail)
        self.assertIn('agent:changes', self.gh.labels[100])

    def test_many_jobs_share_the_budget_instead_of_leaving_some_out(self):
        # Eighty jobs with a long line each: every one keeps the end of its last line, with
        # its error, rather than the last jobs being only named (R2-2).
        count = 80
        d = self.make([check(i, f'J{i}') for i in range(count)],
                      logs={(RUN, i): gh_lines(f'J{i}', 's',
                                               ['x' * 280 + f' ERROR_UNIQUE_{i}'])
                            for i in range(count)})
        d._do_ci_failed(pr(checks='fail'))
        body, record = ci_record(self.gh)
        self.assertLessEqual(len(body), markdown.MAX_BODY)
        detail = record['blocking_findings'][0]['detail']
        for i in range(count):
            self.assertIn(f'`J{i}`', detail)
            self.assertIn(f'ERROR_UNIQUE_{i}\n', detail)
        self.assertNotIn(TEXTS.texts(CFG.language)('ci_jobs_more', jobs='X').split('X')[0],
                         detail)
        self.assertIn('agent:changes', self.gh.labels[100])

    def test_many_jobs_with_short_lines_are_all_shown(self):
        # Two hundred jobs with a short line each: no job books more room than its lines need,
        # so all of them fit and none is only named (R3-1).
        count = 200
        names = [f'J{i}' for i in range(count)]
        d = self.make([check(i, names[i]) for i in range(count)],
                      logs={(RUN, i): gh_lines(names[i], 's', [f'ERROR_UNIQUE_{i}'])
                            for i in range(count)})
        failing = pr(checks='fail')
        failing.failed_checks = list(names)
        d._do_ci_failed(failing)
        body, record = ci_record(self.gh)
        self.assertLessEqual(len(body), markdown.MAX_BODY)
        self.assertNotIn(markdown.TEXTS.texts(CFG.language)('truncated'), body)
        detail = record['blocking_findings'][0]['detail']
        for i in range(count):
            self.assertIn(f'`J{i}`', detail)
            self.assertIn(f'ERROR_UNIQUE_{i}\n', detail)
        self.assertNotIn(TEXTS.texts(CFG.language)('ci_jobs_more', jobs='X').split('X')[0],
                         detail)
        self.assertIn('agent:changes', self.gh.labels[100])

    def test_the_jobs_keep_their_lines_before_any_is_left_out(self):
        def size(text):
            return len(json.dumps(text)) - 2

        # The names of all the jobs fit with little room for their lines: every job keeps the
        # end of its last line, shorter than before, rather than the last ones being named.
        jobs = [{'name': f'job {i}', 'bucket': 'fail',
                 'failed_step': {'lines': ['x' * 200 + f'E{i:03d}']}} for i in range(100)]
        # The names and the separators, then five characters of lines for each job.
        alone = [size(ci_failure_detail([j], budget=10 ** 6)) for j in jobs]
        budget = sum(a - 204 for a in alone) + size('\n\n') * 99 + 100 * 5
        detail = ci_failure_detail(jobs, budget=budget)
        self.assertLessEqual(size(detail), budget)
        for i in range(100):
            self.assertIn(f'`job {i}`', detail)
            self.assertIn(f'E{i:03d}\n', detail)
        self.assertNotIn(TEXTS.texts('en')('ci_jobs_more', jobs='X').split('X')[0], detail)

    def test_the_detail_stays_within_its_budget(self):
        def size(text):
            return len(json.dumps(text)) - 2

        jobs = [{'name': f'job {i}', 'bucket': 'fail',
                 'failed_step': {'lines': ['😀' * 70] * FAILED_STEP_LINES}} for i in range(8)]
        detail = ci_failure_detail(jobs)
        self.assertLessEqual(size(detail), CI_DETAIL_BUDGET)
        for i in range(8):
            self.assertIn(f'`job {i}`', detail)
        # A smaller budget, the one the rest of the record leaves: fewer lines, every job.
        detail = ci_failure_detail(jobs, budget=3000)
        self.assertLessEqual(size(detail), 3000)
        for i in range(8):
            self.assertIn(f'`job {i}`', detail)
        self.assertEqual(ci_failure_detail(jobs, budget=0), '')
        # So many jobs that the budget has no room for their lines: the last ones are named.
        many = [{'name': f'job {i}', 'bucket': 'fail', 'failed_step': {'lines': ['x']}}
                for i in range(2000)]
        detail = ci_failure_detail(many)
        self.assertLessEqual(size(detail), CI_DETAIL_BUDGET)
        self.assertLessEqual(size(detail.rsplit('\n\n', 1)[1]), CI_NAMES_BUDGET)
        self.assertIn('`job 0`', detail)
        self.assertIn(TEXTS.texts('en')('ci_jobs_more', jobs='X').split('X')[0], detail)
        self.assertIn('`job 1999`', detail)
        # Every job shown keeps its line, none an empty block (R4-1).
        self.assertEqual(detail.count('```text\n\n```'), 0)
        shown = detail.count('```text\n')
        self.assertGreater(shown, 200)
        self.assertEqual(detail.count('```text\nx\n```'), shown)
        # A name too long is cut.
        (long,) = [{'name': 'n' * 500, 'bucket': 'fail', 'failed_step': {'lines': ['x']}}]
        self.assertIn('`' + 'n' * CI_NAME_CHARS + '…`', ci_failure_detail([long]))

    def test_a_job_shown_has_at_least_the_end_of_its_lines(self):
        def size(text):
            return len(json.dumps(text)) - 2

        def blocks(detail):
            return [part.split('\n```', 1)[0] for part in detail.split('```text\n')[1:]]

        more = TEXTS.texts('en')('ci_jobs_more', jobs='X').split('X')[0]
        # A small budget: the names of the jobs left out take a quarter of it at most, and the
        # jobs shown keep their lines (R4-1).
        jobs = [{'name': f'J{i}', 'bucket': 'fail', 'failed_step': {'lines': [f'ERROR_{i}']}}
                for i in range(30)]
        detail = ci_failure_detail(jobs, budget=500)
        self.assertLessEqual(size(detail), 500)
        self.assertIn(more, detail)
        self.assertLessEqual(size(detail.rsplit('\n\n', 1)[1]), 500 // 4)
        self.assertTrue(blocks(detail))
        for i, block in enumerate(blocks(detail)):
            self.assertTrue(block.endswith(f'_{i}'), block)
        # A last character that is not ASCII takes six characters or twelve in the marker: a job
        # shown keeps at least that one.
        for last in ('é', '😀'):
            jobs = [{'name': f'job {i}', 'bucket': 'fail', 'failed_step': {'lines': ['a' + last]}}
                    for i in range(1000)]
            detail = ci_failure_detail(jobs)
            self.assertLessEqual(size(detail), CI_DETAIL_BUDGET)
            self.assertIn(more, detail)
            self.assertGreater(len(blocks(detail)), 100)
            for block in blocks(detail):
                self.assertTrue(block.endswith(last), repr(block))
        # Empty lines after the last one with text do not leave the block without it.
        jobs = [{'name': f'job {i}', 'bucket': 'fail', 'failed_step': {'lines': ['abc', '']}}
                for i in range(1000)]
        detail = ci_failure_detail(jobs)
        self.assertLessEqual(size(detail), CI_DETAIL_BUDGET)
        for block in blocks(detail):
            self.assertTrue(block.strip(), repr(block))


class ReviewPromptTests(unittest.TestCase):
    def test_the_review_prompt_shows_the_error_lines_of_a_failed_job(self):
        gh = SnapLedgerGH()
        gh.details = [dict(c) for c in gh.details] + [check(5, 'Lint')]
        gh.logs = {(RUN, 5): LINT}
        gh.labels[100] = {'agent:review'}
        runner = FakeRunner(raw_review())
        d = Dispatcher(CFG, gh, FakeWS(), runner, log=lambda m: None, ledger=Ledger(gh))
        d._do_review(d.snapshot().prs[0])
        prompt = runner.calls[0][3]
        section = prompt.split('## CI of the head', 1)[1]
        lint = section.split('- `Lint`: failure', 1)[1]
        self.assertIn('the lines of its failed step:', lint)
        self.assertIn("x.py:3:1: F401 `os` imported but unused", lint)
        self.assertIn('##[error]Process completed with exit code 1.', lint)
        self.assertNotIn('\tRun ruff\t', prompt)
        # The jobs that passed have none.
        self.assertIn('- `Unit Tests`: success, 372s (6m 12s)\n- `ext`: success', section)

    def test_an_unreadable_failed_step_in_the_prompt(self):
        jobs = [{'name': 'Lint', 'outcome': 'failure', 'bucket': 'fail', 'duration_s': 3,
                 'failed_step': {'unreadable': f'open {HOST_PATH}: permission denied'}}]
        text = format_ci_summary(SHA1, 'fail', jobs)
        self.assertIn('- `Lint`: failure, 3s\n  - the log of its failed step could not be read: '
                      f'open {HOST_PATH}: permission denied', text)


if __name__ == '__main__':
    unittest.main()
