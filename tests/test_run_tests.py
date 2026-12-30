"""scripts/run-tests.py must run exactly the tests of `python3 -m unittest discover -s tests`."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from helpers.processes import PR_SET_CHILD_SUBREAPER

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'run-tests.py'

# Before 3.12 the discover of `python3 -m unittest` keeps the top-level directory of a discover
# nested in a load_tests hook, and then fails the rest of the tree ("Path must be within the
# project"): the serial run itself breaks, so there is nothing to compare with (#736).
NESTED_DISCOVER = sys.version_info >= (3, 12)
# Since 3.12 `python3 -m unittest` exits with 5 when it runs no tests; before, with 0.
NO_TESTS_EXIT = sys.version_info >= (3, 12)


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text))


def ran(output):
    found = re.findall(r'^Ran (\d+) tests?', output, re.M)
    return int(found[-1]) if found else None


class ProjectMixin:
    def project(self, files):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / 'scripts').mkdir()
        shutil.copy(SCRIPT, tmp / 'scripts' / 'run-tests.py')
        for name, text in files.items():
            write(tmp, name, text)
        return tmp

    def both(self, root):
        serial = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'], cwd=root,
                                capture_output=True, text=True, timeout=120)
        parallel = subprocess.run([sys.executable, 'scripts/run-tests.py', '-j', '3'], cwd=root,
                                  capture_output=True, text=True, timeout=120)
        return serial, parallel


class RunTestsEquivalenceTests(ProjectMixin, unittest.TestCase):
    def test_same_tests_and_outcome_as_discover(self):
        # Codex review of #75: a load_tests hook that forwards the pattern, and modules with the
        # same name in two packages, were run differently from the full discover.
        passing = '''
            import unittest
            class T(unittest.TestCase):
                def test_ok(self):
                    pass
        '''
        files = {
            'tests/test_plain.py': passing,
            'tests/a/__init__.py': '',
            'tests/a/test_same.py': passing,
            'tests/b/__init__.py': '',
            'tests/b/test_same.py': passing,
        }
        if NESTED_DISCOVER:
            files.update({
                'tests/test_loader.py': '''
                    import os
                    def load_tests(loader, tests, pattern):
                        here = os.path.dirname(__file__)
                        return loader.discover(os.path.join(here, 'cases'),
                                               pattern=pattern or 'test*.py',
                                               top_level_dir=os.path.join(here, 'cases'))
                ''',
                'tests/cases/test_delegated.py': passing,
            })
        root = self.project(files)
        serial, parallel = self.both(root)
        self.assertEqual(serial.returncode, 0, serial.stderr)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertEqual(ran(serial.stderr), 4 if NESTED_DISCOVER else 3)

        cases = 'tests/cases' if NESTED_DISCOVER else 'tests'
        write(root, f'{cases}/test_regression.py', '''
            import unittest
            class T(unittest.TestCase):
                def test_fails(self):
                    self.fail('regression')
        ''')
        serial, parallel = self.both(root)
        self.assertNotEqual(serial.returncode, 0)
        self.assertNotEqual(parallel.returncode, 0)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertIn('regression', parallel.stdout)

    def test_named_modules_run_the_tests_of_their_own_discovers(self):
        # #1182: the local selection of devloop runs its modules with the runner. Each name is the
        # pattern of a discover, as `python3 -m unittest discover -s tests -p NAME`, also in the
        # packages; a module not named is not even imported.
        passing = '''
            import unittest
            class T(unittest.TestCase):
                def test_ok(self):
                    pass
                def test_also(self):
                    pass
        '''
        root = self.project({
            'tests/test_one.py': passing,
            'tests/a/__init__.py': '',
            'tests/a/test_same.py': passing,
            'tests/b/__init__.py': '',
            'tests/b/test_same.py': passing,
            'tests/test_unnamed.py': 'import does_not_exist_1182\n',
            'tests/test_red.py': '''
                import unittest
                class T(unittest.TestCase):
                    def test_fails(self):
                        self.fail('red 1182')
            ''',
        })

        def serial(name):
            done = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests',
                                   '-p', name], cwd=root, capture_output=True, text=True,
                                  timeout=120)
            return ran(done.stderr)

        def parallel(*names):
            return subprocess.run([sys.executable, 'scripts/run-tests.py', '-j', '3', *names],
                                  cwd=root, capture_output=True, text=True, timeout=120)

        done = parallel('test_one.py', 'test_same.py')
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(ran(done.stdout), serial('test_one.py') + serial('test_same.py'))
        self.assertEqual(ran(done.stdout), 6)
        self.assertNotIn('does_not_exist_1182', done.stdout)
        self.assertIn('(3 modules, 0 split by class, 3 jobs)', done.stdout)

        done = parallel('test_one.py', 'test_red.py')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(ran(done.stdout), 3)
        self.assertIn('FAILED MODULE test_red', done.stdout)
        self.assertIn('red 1182', done.stdout)
        self.assertNotIn('FAILED MODULE test_one', done.stdout)

    def test_without_jobs_the_workers_are_the_cpus_the_process_may_run_on(self):
        # #1200: the default of -j is the affinity of the process, not every CPU of the host.
        # The affinity is replaced inside the process, so the check holds on every platform.
        passing = '''
            import unittest
            class T(unittest.TestCase):
                def test_ok(self):
                    pass
        '''
        root = self.project({f'tests/test_m{i}.py': passing for i in range(3)})
        one_cpu = ('import os, runpy, sys\n'
                   'os.sched_getaffinity = lambda pid: {0}\n'
                   'sys.argv = ["scripts/run-tests.py"]\n'
                   'runpy.run_path("scripts/run-tests.py", run_name="__main__")\n')
        done = subprocess.run([sys.executable, '-c', one_cpu], cwd=root,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn('(3 modules, 0 split by class, 1 jobs)', done.stdout)

    def test_a_lost_result_fails_the_run(self):
        # Codex review of #75, round 2: an error while reading a worker's results ended its
        # thread silently, and the run reported OK with fewer tests.
        root = self.project({
            'tests/test_corrupt.py': '''
                import sys, unittest
                class T(unittest.TestCase):
                    def test_writes_into_the_results_file(self):
                        if '--results' in sys.argv:
                            with open(sys.argv[sys.argv.index('--results') + 1], 'a') as fh:
                                fh.write('{truncated\\n')
            ''',
        })
        serial, parallel = self.both(root)
        self.assertEqual(serial.returncode, 0, serial.stderr)
        self.assertNotEqual(parallel.returncode, 0, parallel.stdout)
        self.assertIn('WORKER PROBLEM', parallel.stdout)

    def test_a_test_tree_that_changes_during_discovery_fails_the_run(self):
        # Codex review of #75, round 3: workers picked children by the main process's indices, so
        # a module creating a test module on import shifted them and a failing test went unrun.
        root = self.project({
            'tests/test_a_generator.py': '''
                import os, unittest
                generated = os.path.join(os.path.dirname(__file__), 'test_0_generated.py')
                if not os.path.exists(generated):
                    with open(generated, 'w') as fh:
                        fh.write('import unittest\\nclass G(unittest.TestCase):\\n    def test_g(self):\\n        pass\\n')
                class T(unittest.TestCase):
                    def test_ok(self):
                        pass
            ''',
            'tests/test_z_failure.py': '''
                import unittest
                class T(unittest.TestCase):
                    def test_fails(self):
                        self.fail('must not be skipped')
            ''',
        })
        parallel = subprocess.run([sys.executable, 'scripts/run-tests.py', '-j', '2'], cwd=root,
                                  capture_output=True, text=True, timeout=120)
        self.assertNotEqual(parallel.returncode, 0, parallel.stdout)

    def test_the_script_directory_is_not_importable(self):
        # Codex review of #75, round 4: `python3 scripts/run-tests.py` put scripts/ on sys.path,
        # so code importing a helper from scripts/ passed here and failed with unittest.
        root = self.project({
            'scripts/runtime_helpers.py': 'VALUE = 42\n',
            'app.py': 'from runtime_helpers import VALUE\n',
            'tests/test_app.py': '''
                import unittest
                class T(unittest.TestCase):
                    def test_value(self):
                        import app
                        self.assertEqual(app.VALUE, 42)
            ''',
        })
        serial, parallel = self.both(root)
        self.assertNotEqual(serial.returncode, 0)
        self.assertNotEqual(parallel.returncode, 0, parallel.stdout)

    def test_a_local_module_shadowing_the_runner_imports_is_seen_by_the_tests(self):
        # Codex review of #75, round 5: the worker imported json before the project root was on
        # sys.path, so a root json.py broke the serial discover but not the worker.
        root = self.project({
            'json.py': 'BROKEN = True\n',
            'tests/test_uses_json.py': '''
                import unittest
                class T(unittest.TestCase):
                    def test_loads(self):
                        import json
                        self.assertEqual(json.loads('42'), 42)
            ''',
        })
        serial, parallel = self.both(root)
        self.assertNotEqual(serial.returncode, 0)
        self.assertNotEqual(parallel.returncode, 0, parallel.stdout)

    def test_a_tests_helper_shadowing_the_runner_imports_is_seen_by_the_tests(self):
        # Codex review of #75, round 6 (#78): the worker imported json before its discover put
        # tests/ first on sys.path, so tests/json.py broke the serial discover but not the worker.
        root = self.project({
            'tests/json.py': 'BROKEN = True\n',
            'tests/test_uses_json.py': '''
                import unittest
                class T(unittest.TestCase):
                    def test_loads(self):
                        import json
                        self.assertEqual(json.loads('42'), 42)
            ''',
        })
        serial, parallel = self.both(root)
        self.assertNotEqual(serial.returncode, 0)
        self.assertNotEqual(parallel.returncode, 0, parallel.stdout)
        self.assertIn('FAILED MODULE test_uses_json', parallel.stdout)
        self.assertNotIn('WORKER PROBLEM', parallel.stdout)

        # The runner itself must not pick up the helper: with no test using json, both pass.
        write(root, 'tests/test_uses_json.py', '''
            import unittest
            class T(unittest.TestCase):
                def test_ok(self):
                    pass
        ''')
        serial, parallel = self.both(root)
        self.assertEqual(serial.returncode, 0, serial.stderr)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))

    def test_the_worker_imports_nothing_after_its_discover(self):
        # Review of #89: the worker loaded the runner with runpy, which imports pkgutil after the
        # discover, so an unused tests/pkgutil.py broke the worker but not the serial discover.
        # The other names are the modules the main process imports, also unused by the tests.
        shadowed = ['pkgutil', 'runpy', 'json', 'argparse', 'ast', 'subprocess', 'tempfile',
                    'threading', 'pathlib']
        root = self.project({
            **{f'tests/{name}.py': 'BROKEN = True\n' for name in shadowed},
            'tests/test_plain.py': '''
                import unittest
                class T(unittest.TestCase):
                    def test_ok(self):
                        pass
            ''',
        })
        serial, parallel = self.both(root)
        self.assertEqual(serial.returncode, 0, serial.stderr)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertEqual(ran(serial.stderr), 1)

    def test_no_tests_is_not_a_success(self):
        # Codex review of #75, round 3: like `python3 -m unittest`, running nothing exits with 5.
        root = self.project({'tests/test_empty.py': 'import unittest\n'})
        serial, parallel = self.both(root)
        if NO_TESTS_EXIT:
            self.assertEqual(parallel.returncode, serial.returncode, parallel.stdout)
        # Before 3.12 the serial run exits with 0: run-tests.py keeps 5, the stricter outcome.
        self.assertEqual(parallel.returncode, 5, parallel.stdout)

    def test_an_unimportable_module_fails_the_run(self):
        root = self.project({'tests/test_broken.py': 'import does_not_exist_anywhere\n',
                             'tests/test_fine.py': 'import unittest\n'})
        serial, parallel = self.both(root)
        self.assertNotEqual(serial.returncode, 0)
        self.assertNotEqual(parallel.returncode, 0)
        self.assertIn('does_not_exist_anywhere', parallel.stdout)

    def test_stderr_from_passing_tests_is_visible_in_the_summary(self):
        # Issue #790 / ADR 0009 section 4.5: soft-limit warnings and warnings.warn() written to
        # stderr by passing tests must stay visible in scripts/run-tests.py as in unittest.
        root = self.project({
            'tests/test_warns.py': '''
                import sys, unittest, warnings
                class T(unittest.TestCase):
                    def test_stderr_notice(self):
                        print('README.md: 1501 words, over the soft limit of 1500 (hard 2000)',
                              file=sys.stderr)
                    def test_python_warning(self):
                        warnings.warn('advisory warning')
            ''',
            'tests/test_quiet.py': '''
                import unittest
                class T(unittest.TestCase):
                    def test_ok(self):
                        pass
            ''',
        })
        serial, parallel = self.both(root)
        self.assertEqual(serial.returncode, 0, serial.stderr)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertEqual(ran(parallel.stdout), 3)
        for text in (serial.stderr, parallel.stdout):
            self.assertIn('README.md: 1501 words, over the soft limit of 1500 (hard 2000)', text)
            self.assertIn('advisory warning', text)
        self.assertIn('MODULE STDERR test_warns', parallel.stdout)
        self.assertNotIn('MODULE STDERR test_quiet', parallel.stdout)
        self.assertLess(parallel.stdout.index('MODULE STDERR test_warns'),
                        parallel.stdout.index('\nSlowest:'))
        self.assertTrue(parallel.stdout.rstrip().endswith('\nOK'), parallel.stdout)


# A helper the test modules below import (tests/ is on sys.path in the discover): each call
# appends `<what> <pid>` to log.txt at the project root.
RECORDER = '''
    import os
    LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'log.txt')
    def record(what):
        with open(LOG, 'a') as fh:
            fh.write(f'{what} {os.getpid()}\\n')
'''


def two_classes(name, fail=False):
    """A module with classes A (with setUpClass, two tests) and B (one test, failing if ``fail``)."""
    outcome = "self.fail('split failure')" if fail else 'pass'
    return textwrap.dedent(f'''
        import unittest
        from recorder import record
        class A(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                record('{name}.A.setUpClass')
            def test_one(self):
                record('{name}.A')
            def test_two(self):
                record('{name}.A')
        class B(unittest.TestCase):
            def test_one(self):
                record('{name}.B')
                {outcome}
    ''')


# Start the command of argv[1:] as a child subreaper: it adopts the orphans of its descendants,
# as scripts/run-tests.py does when it is the PID 1 of the turn unit (#1213).
SUBREAPER = '\n'.join([
    'import ctypes, os, sys',
    f'assert ctypes.CDLL(None, use_errno=True).prctl({PR_SET_CHILD_SUBREAPER}, 1, 0, 0, 0) == 0',
    'os.execv(sys.executable, [sys.executable] + sys.argv[1:])',
])
# Tests that leave orphans to the runner, their parent: ended ones, and one still running after
# a cancellation. ``processes`` is tests/helpers/processes.py, copied into the project.
ORPHANS = '''
    import os, subprocess, threading, time, unittest
    from devloop.workspace import Cancelled, run_in_group
    from processes import running, wait_gone

    COUNT = 20

    def stat(pid):
        """(state, parent) of pid, None when it has no entry."""
        try:
            with open(f'/proc/{pid}/stat') as fh:
                fields = fh.read().rpartition(')')[2].split()
            return fields[0], int(fields[1])
        except (OSError, IndexError, ValueError):
            return None

    class T(unittest.TestCase):
        def adopted(self, pids, runner, seconds):
            """The pids still listed as children of the runner after ``seconds``, at most."""
            deadline = time.monotonic() + seconds
            while True:
                left = [(p, s) for p in pids if (s := stat(p)) and s[1] == runner]
                if not left or time.monotonic() >= deadline:
                    return left
                time.sleep(0.1)

        def test_ended_orphans_are_reaped_while_the_suite_runs(self):
            runner = os.getppid()
            read, write = os.pipe()
            pids = [int(subprocess.run(['sh', '-c', f'cat <&{read} >/dev/null & echo $!'],
                                       pass_fds=(read,), stdout=subprocess.PIPE, text=True,
                                       check=True).stdout)
                    for _ in range(COUNT)]
            os.close(read)
            # Alive, each is an orphan of the runner: its shell has ended and been reaped.
            self.assertEqual([stat(p)[1] for p in pids], [runner] * COUNT)
            self.assertTrue(all(running(p) for p in pids))
            os.close(write)  # they end
            self.assertEqual(self.adopted(pids, runner, 10), [], 'zombies left to the runner')

        def test_an_orphan_still_running_after_a_cancellation_stays_an_error(self):
            runner = os.getppid()
            out = os.path.join(os.path.dirname(__file__), 'pid')
            event = threading.Event()
            threading.Timer(0.5, event.set).start()
            with self.assertRaises(Cancelled):
                run_in_group(['sh', '-c', f'setsid sleep 60 >/dev/null 2>&1 & echo $! > {out}; '
                                          'exec sleep 60'], timeout=60, cancel=event)
            with open(out) as fh:
                pid = int(fh.read())
            time.sleep(2)  # the reaper passes: a process still running is left alone
            self.assertTrue(running(pid))
            self.assertEqual(stat(pid)[1], runner)
            with self.assertRaisesRegex(self.failureException, f'process {pid} outlived'):
                wait_gone(self, pid, seconds=1)
            # The failure killed it: ended, the runner reaps it.
            self.assertEqual(self.adopted([pid], runner, 10), [])
'''
# A worker that writes all its results and then exits with 7: the runner must still see the 7.
EXIT_STATUS = '''
    import atexit, os, unittest

    class T(unittest.TestCase):
        def test_ok(self):
            atexit.register(os._exit, 7)
'''


# The Reaper of the runner (argv[1]) against its workers: one that has ended, and one that its
# thread waits for and removes while the reaper looks at it, between ``waitid`` and the check of
# the workers (review of #1214). Then an orphan that ends must still be reaped. Prints a JSON.
REAPER_RACE = '''
import importlib.util, json, os, sys, threading

spec = importlib.util.spec_from_file_location('runner', sys.argv[1])
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
out = {}


def ended(pid):
    """Wait until pid has ended, leaving it waitable."""
    os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)


reaper = runner.Reaper(1.0)
proc = reaper.spawn(['sh', '-c', 'exit 7'])
ended(proc.pid)
reaper.reap()
out['kept'] = reaper.reaped
out['kept_status'] = proc.wait()
reaper.waited(proc.pid)

proc = reaper.spawn(['sh', '-c', 'exit 7'])
ended(proc.pid)
real, owner = os.waitid, []


def waited(owned):
    owner.append(proc.wait())
    owned.set()
    reaper.waited(proc.pid)


def waitid(*args):
    found = real(*args)
    if found is not None and found.si_pid == proc.pid and not owner:
        # The reaper has seen the worker end: its thread waits for it and removes it now, as
        # far as the lock lets it.
        owned = threading.Event()
        thread = threading.Thread(target=waited, args=(owned,))
        thread.start()
        owned.wait()
        thread.join(1)
        threads.append(thread)
    return found


threads = []
os.waitid = waitid
try:
    reaper.reap()
    out['race'] = None
except OSError as exc:
    out['race'] = type(exc).__name__
finally:
    os.waitid = real
for thread in threads:
    thread.join()
out['race_status'] = owner[0] if owner else None

orphan = os.posix_spawnp('sh', ['sh', '-c', 'exit 0'], os.environ)
ended(orphan)
reaper.start()
reaper.stop()
out['error'] = reaper.error
out['reaped'] = reaper.reaped
try:
    os.waitpid(orphan, os.WNOHANG)
    out['orphan_left'] = True
except ChildProcessError:
    out['orphan_left'] = False
print(json.dumps(out))
'''


class RunTestsReaperTests(ProjectMixin, unittest.TestCase):
    """#1213: as the PID 1 of the turn unit, the runner adopts the orphans of the tests, and
    reaps those that have ended while the suite runs, never its workers."""

    def test_the_runner_reaps_the_orphans_it_adopts_and_keeps_the_status_of_its_workers(self):
        root = self.project({'tests/test_orphans.py': ORPHANS,
                             'tests/test_status.py': EXIT_STATUS})
        shutil.copy(Path(__file__).resolve().parent / 'helpers' / 'processes.py',
                    root / 'tests' / 'processes.py')
        env = dict(os.environ, PYTHONPATH=str(SCRIPT.parent.parent))
        done = subprocess.run([sys.executable, '-c', SUBREAPER, 'scripts/run-tests.py', '-j', '2'],
                              cwd=root, capture_output=True, text=True, timeout=120, env=env)
        self.assertNotIn('FAILED MODULE', done.stdout)
        self.assertIn('ok   test_orphans (2 tests', done.stdout)
        self.assertIn('ok   test_status (1 tests', done.stdout)
        # The worker of test_status wrote its results, then exited with 7: still a problem.
        self.assertRegex(done.stdout, r'worker \d exited with 7 before finishing -')
        self.assertIn('FAILED (modules=0, worker problems=1)', done.stdout)
        self.assertEqual(done.returncode, 1, done.stdout)
        # The 20 orphans that ended and the one killed after the cancellation, at least.
        reaped = re.search(r'^Reaped (\d+) processes adopted by the runner', done.stdout, re.M)
        self.assertIsNotNone(reaped, done.stdout)
        self.assertGreaterEqual(int(reaped.group(1)), 21, done.stdout)
        self.assertLess(done.stdout.index('\nReaped'), done.stdout.index('\nSlowest:'))

    def test_a_worker_reaped_and_removed_while_the_reaper_looks_at_it_is_no_orphan(self):
        # Review of #1214: the reaper saw an ended worker, then its thread waited for it and
        # removed it from the workers before the reaper took the lock. Taken for an orphan, the
        # worker was waited for again: ChildProcessError stopped the reaper for the rest of the
        # run. The scenario runs in its own process, whose only children are its own.
        done = subprocess.run([sys.executable, '-c', REAPER_RACE, str(SCRIPT)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {
            # An ended worker is left to its thread, which gets its status.
            'kept': 0, 'kept_status': 7,
            # The race: no error, the status stays with the thread of the worker.
            'race': None, 'race_status': 7, 'error': None,
            # The reaper still reaps the orphan that ends next.
            'reaped': 1, 'orphan_left': False})


class RunTestsDistributionTests(ProjectMixin, unittest.TestCase):
    """Issue #272: slow modules are split by class across the workers, and the git index is
    refreshed once before they start."""

    def run_tests(self, root, jobs=2, env=None):
        return subprocess.run([sys.executable, 'scripts/run-tests.py', '-j', str(jobs)], cwd=root,
                              capture_output=True, text=True, timeout=120, env=env)

    def both(self, root, jobs=2):
        """The serial discover, then the runner; log.txt keeps only what the runner recorded."""
        serial = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'],
                                cwd=root, capture_output=True, text=True, timeout=120)
        (root / 'log.txt').unlink(missing_ok=True)
        return serial, self.run_tests(root, jobs)

    def history(self, root, durations):
        (root / '.devloop').mkdir(exist_ok=True)
        (root / '.devloop' / 'test-durations.json').write_text(json.dumps(durations))

    def log(self, root):
        """``{what: [pid, ...]}`` from log.txt."""
        entries = {}
        path = root / 'log.txt'
        for line in path.read_text().splitlines() if path.exists() else []:
            what, pid = line.rsplit(' ', 1)
            entries.setdefault(what, []).append(pid)
        return entries

    def test_a_slow_module_runs_its_classes_in_different_workers(self):
        root = self.project({'tests/recorder.py': RECORDER, 'tests/test_slow.py': two_classes('slow')})
        self.history(root, {'test_slow': 100})
        serial, parallel = self.both(root)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertEqual(ran(parallel.stdout), 3)
        self.assertIn('(1 modules, 1 split by class, 2 jobs)', parallel.stdout)
        # The output stays per module: one progress line for the whole module.
        self.assertEqual(len(re.findall(r'^ok   test_slow \(3 tests', parallel.stdout, re.M)), 1)
        log = self.log(root)
        self.assertEqual(len(set(log['slow.A'])), 1, log)   # a class is never split
        self.assertEqual(len(log['slow.A.setUpClass']), 1, log)
        self.assertNotEqual(log['slow.A'][0], log['slow.B'][0], log)
        durations = json.loads((root / '.devloop' / 'test-durations.json').read_text())
        self.assertIsInstance(durations['test_slow'], (int, float))
        self.assertLess(durations['test_slow'], 100)

    def test_a_module_with_a_short_history_stays_whole(self):
        root = self.project({'tests/recorder.py': RECORDER, 'tests/test_fast.py': two_classes('fast')})
        self.history(root, {'test_fast': 10})
        parallel = self.run_tests(root)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertIn('(1 modules, 0 split by class, 1 jobs)', parallel.stdout)
        log = self.log(root)
        self.assertEqual(log['fast.A'][0], log['fast.B'][0], log)

    def versioned(self, root, durations):
        (root / 'tests' / 'durations.json').write_text(json.dumps(durations))

    def test_without_any_history_no_module_is_split(self):
        # CI measure on #285: splitting every divisible module of a fresh checkout by estimate
        # made the suite about 40% slower, since each class repeats the module's imports.
        root = self.project({'tests/recorder.py': RECORDER, 'tests/test_new.py': two_classes('new')})
        serial, parallel = self.both(root)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertIn('(1 modules, 0 split by class, 1 jobs)', parallel.stdout)
        log = self.log(root)
        self.assertEqual(log['new.A'][0], log['new.B'][0], log)

    def test_without_local_history_the_versioned_durations_decide(self):
        # load_tests may select classes defined elsewhere: the discovered instances are split.
        root = self.project({
            'tests/recorder.py': RECORDER,
            'tests/cases_elsewhere.py': two_classes('elsewhere'),
            'tests/test_loader.py': '''
                import cases_elsewhere
                def load_tests(loader, tests, pattern):
                    return loader.loadTestsFromModule(cases_elsewhere)
            ''',
            'tests/test_short.py': two_classes('short'),
            'tests/test_absent.py': two_classes('absent'),
        })
        # The label of a module is the module of its first test: cases_elsewhere for test_loader.
        self.versioned(root, {'cases_elsewhere': 100, 'test_short': 10})
        serial, parallel = self.both(root, jobs=4)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertIn('(3 modules, 1 split by class, 4 jobs)', parallel.stdout)
        log = self.log(root)
        self.assertEqual(len(log['elsewhere.A.setUpClass']), 1, log)
        self.assertNotEqual(log['elsewhere.A'][0], log['elsewhere.B'][0], log)
        for name in ('short', 'absent'):
            self.assertEqual(log[f'{name}.A'][0], log[f'{name}.B'][0], log)
        # The versioned file is only read; the measured durations go to the local history.
        self.assertEqual(json.loads((root / 'tests' / 'durations.json').read_text()),
                         {'cases_elsewhere': 100, 'test_short': 10})
        local = json.loads((root / '.devloop' / 'test-durations.json').read_text())
        self.assertEqual(set(local), {'cases_elsewhere', 'test_short', 'test_absent'})

    def test_the_local_history_wins_over_the_versioned_durations(self):
        root = self.project({'tests/recorder.py': RECORDER, 'tests/test_slow.py': two_classes('slow'),
                             'tests/test_other.py': two_classes('other')})
        self.versioned(root, {'test_slow': 100, 'test_other': 100})
        # The local history has test_slow only: test_other falls back to the versioned file.
        self.history(root, {'test_slow': 10})
        parallel = self.run_tests(root, jobs=4)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertIn('(2 modules, 1 split by class, 3 jobs)', parallel.stdout)
        log = self.log(root)
        self.assertEqual(log['slow.A'][0], log['slow.B'][0], log)
        self.assertNotEqual(log['other.A'][0], log['other.B'][0], log)

    def test_module_fixtures_and_custom_suites_are_not_split(self):
        root = self.project({
            'tests/recorder.py': RECORDER,
            'tests/test_fixture.py': two_classes('fixture') + textwrap.dedent('''
                def setUpModule():
                    record('fixture.setUpModule')
            '''),
            'tests/cases_custom.py': two_classes('custom'),
            'tests/test_custom.py': '''
                import unittest, cases_custom
                class Custom(unittest.TestSuite):
                    pass
                def load_tests(loader, tests, pattern):
                    return Custom(loader.loadTestsFromModule(cases_custom))
            ''',
        })
        # The label of a module is the module of its first test: cases_custom for test_custom.
        self.history(root, {'test_fixture': 100, 'cases_custom': 100})
        serial, parallel = self.both(root, jobs=4)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertIn('(2 modules, 0 split by class, 2 jobs)', parallel.stdout)
        log = self.log(root)
        self.assertEqual(len(log['fixture.setUpModule']), 1, log)
        for name in ('fixture', 'custom'):
            self.assertEqual(log[f'{name}.A'][0], log[f'{name}.B'][0], log)

    def test_a_failure_in_a_split_module_is_reported_once_for_the_module(self):
        root = self.project({'tests/recorder.py': RECORDER,
                             'tests/test_slow.py': two_classes('slow', fail=True)})
        self.history(root, {'test_slow': 100})
        serial, parallel = self.both(root)
        self.assertNotEqual(serial.returncode, 0)
        self.assertEqual(parallel.returncode, 1, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertIn('1 split by class', parallel.stdout)
        self.assertEqual(parallel.stdout.count('FAILED MODULE test_slow'), 1, parallel.stdout)
        self.assertIn('split failure', parallel.stdout)
        self.assertIn('FAILED (modules=1, worker problems=0)', parallel.stdout)
        self.assertEqual(len(re.findall(r'^FAIL test_slow \(3 tests', parallel.stdout, re.M)), 1)
        # A failed module still records its total time.
        durations = json.loads((root / '.devloop' / 'test-durations.json').read_text())
        self.assertLess(durations['test_slow'], 100)

    def test_stderr_from_a_split_module_is_reported_once_for_the_module(self):
        root = self.project({
            'tests/recorder.py': RECORDER,
            'tests/test_slow.py': '''
                import sys, unittest
                from recorder import record
                class A(unittest.TestCase):
                    def test_one(self):
                        record('slow.A')
                        print('warning from class A', file=sys.stderr)
                class B(unittest.TestCase):
                    def test_one(self):
                        record('slow.B')
                        print('warning from class B', file=sys.stderr)
            ''',
        })
        self.history(root, {'test_slow': 100})
        serial, parallel = self.both(root)
        self.assertEqual(serial.returncode, 0, serial.stderr)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertEqual(ran(parallel.stdout), ran(serial.stderr))
        self.assertIn('1 split by class', parallel.stdout)
        self.assertEqual(parallel.stdout.count('MODULE STDERR test_slow'), 1, parallel.stdout)
        self.assertIn('warning from class A', parallel.stdout)
        self.assertIn('warning from class B', parallel.stdout)
        log = self.log(root)
        self.assertNotEqual(log['slow.A'][0], log['slow.B'][0], log)

    def fake_git(self, root, code):
        """A `git` on PATH that logs its arguments to log.txt and exits with ``code``."""
        bin_dir = root / 'fakebin'
        bin_dir.mkdir()
        git = bin_dir / 'git'
        git.write_text(f'#!/bin/sh\necho "git $*" >> "{root / "log.txt"}"\n'
                       f'echo "fatal: simulated" >&2\nexit {code}\n')
        git.chmod(0o755)
        return dict(os.environ, PATH=f'{bin_dir}{os.pathsep}{os.environ.get("PATH", "")}')

    def test_the_index_is_refreshed_once_before_the_workers_and_a_failure_is_not_fatal(self):
        root = self.project({'tests/recorder.py': RECORDER, 'tests/test_slow.py': two_classes('slow')})
        (root / '.git').mkdir()  # the root is a repository: the fake git does the rest
        parallel = self.run_tests(root, jobs=2, env=self.fake_git(root, 1))
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertIn('git update-index --refresh exited with 1, continuing: fatal: simulated',
                      parallel.stdout)
        lines = (root / 'log.txt').read_text().splitlines()
        calls = [line for line in lines if line.startswith('git ')]
        self.assertEqual(calls, ['git update-index -q --refresh'])
        self.assertEqual(lines[0], calls[0])  # before any test ran

    def test_a_root_that_is_not_a_repository_is_not_refreshed(self):
        root = self.project({'tests/recorder.py': RECORDER, 'tests/test_slow.py': two_classes('slow')})
        parallel = self.run_tests(root, jobs=2, env=self.fake_git(root, 0))
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        self.assertNotIn('git', ' '.join(self.log(root)))
        self.assertNotIn('update-index', parallel.stdout)

    @unittest.skipUnless(shutil.which('git'), 'git is not installed')
    def test_a_stale_index_is_refreshed(self):
        root = self.project({'tests/test_plain.py': '''
            import unittest
            class T(unittest.TestCase):
                def test_ok(self):
                    pass
        '''})
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
               '-c', 'commit.gpgsign=false']
        for cmd in (['init', '-q'], ['add', '-A'], ['commit', '-q', '-m', 'init']):
            subprocess.run(git + cmd, cwd=root, check=True, capture_output=True)
        # New stat data, same content: `git diff-files` does not refresh, so it lists the file
        # until the index is refreshed.
        path = root / 'tests' / 'test_plain.py'
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 100))
        stale = subprocess.run(['git', 'diff-files', '--name-only'], cwd=root, capture_output=True,
                               text=True, check=True).stdout
        self.assertIn('tests/test_plain.py', stale)
        parallel = self.run_tests(root)
        self.assertEqual(parallel.returncode, 0, parallel.stdout)
        fresh = subprocess.run(['git', 'diff-files', '--name-only'], cwd=root, capture_output=True,
                               text=True, check=True).stdout
        self.assertEqual(fresh, '')


if __name__ == '__main__':
    unittest.main()
