#!/usr/bin/env python3
"""Run the unittest suite in parallel processes, with exactly the tests of a full discover.

    python3 scripts/run-tests.py [-j N] [MODULE ...]

The suite is ``unittest.defaultTestLoader.discover('tests')``, the same as
``python3 -m unittest discover -s tests``: packages, ``load_tests`` hooks and modules with the same
name in different packages are handled by unittest itself. With MODULE names (``test_x.py``, as
devloop's local tests select them, #1182) the suite is one discover per name, with the name as its
pattern: the tests of ``python3 -m unittest discover -s tests -p MODULE`` for each of them, and
only those modules are imported. Its top-level children (one per module)
are split across N worker processes, slowest first, using the durations of the previous local run
(``.devloop/test-durations.json``, ignored by git, #563) and, for the modules it does not list,
those of the versioned ``tests/durations.json``, written from a full run: a fresh checkout, as
in CI, has no local history. A module whose duration is above SPLIT_SECONDS is split by test class when ``units``
allows it, so its classes run in different workers. A module with no duration in either file stays
whole, since each class would repeat the imports and fixtures of the module, and is estimated at
0.5 seconds per test. Each worker repeats the same discover and runs only its parts. The summary at the end gives the total, the slowest modules, any ``stderr`` written by a module (such as soft-limit warnings from passing tests) and the output of every
failed module, aggregated per module even when it was split; the exit code is non-zero if any test
failed or a worker did not finish.

Before the workers start, a root that is a git repository gets one ``git update-index -q
--refresh``: in a fresh checkout, as in CI, the index has stale stat data and every ``git status``
of the tests would otherwise rehash all files. It is only an optimisation: a failure is reported and
the run goes on.

While the workers run, the runner reaps the ended processes it adopted that are not its workers
(``Reaper``, #1213): as the PID 1 of the turn unit it adopts the orphans of the tests, and each
would otherwise stay a zombie until it ends. The summary counts them before the slowest modules.

A worker imports ``unittest`` and runs the discover before loading this file, as
``python3 -m unittest`` does: the discover puts ``tests/`` first on ``sys.path``, so a helper there
named like a standard module (``tests/json.py``) must reach the tests exactly as in the serial run.
For the same reason the module level below imports only what ``unittest`` has already loaded, and
the worker writes its results with ``repr`` instead of ``json``; the main process imports the rest.
"""

import io
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
# The declaration that this runner accepts MODULE names: devloop runs a local selection of more
# than one module with it only when the runner has this line (``localtests.parallel_runner``,
# #1182); a runner without it, such as the one before #1182, gets the modules one at a time.
ACCEPTS_MODULES = True
# A module whose recorded duration is longer than this is split by class across the workers.
SPLIT_SECONDS = 60
# The estimated cost of a test whose module has no recorded duration; such a module is not split.
SECONDS_PER_TEST = 0.5
# After the discover the boot loads this file with the builtins open, compile and exec only:
# runpy, importlib.util and the like would import modules (pkgutil, ...) that tests/ can shadow.
# Its arguments are this file, the MODULE names, "--" and the options of ``worker_main``.
WORKER_BOOT = '\n'.join([
    'import sys, unittest',
    'end = sys.argv.index("--", 2)',
    'named = sys.argv[2:end]',
    'children = [c for p in named or ["test*.py"]',
    '            for c in unittest.defaultTestLoader.discover("tests", pattern=p)',
    '            if not named or c.countTestCases()]',
    'sys.argv = sys.argv[1:2] + sys.argv[end + 1:]',
    'with open(sys.argv[0], encoding="utf-8") as fh:',
    '    source = fh.read()',
    'runner = {"__name__": "run_tests_worker", "__file__": sys.argv[0]}',
    'exec(compile(source, sys.argv[0], "exec"), runner)',
    'sys.exit(runner["worker_main"](sys.argv[1:], children))',
])


def discover(modules=()):
    """The top-level children of the full discover, as ``python3 -m unittest discover -s tests``;
    with ``modules``, of one discover per name, with the name as its pattern, in order, without
    the empty suites (such as the one of each package of ``tests/``, which every discover
    repeats). WORKER_BOOT repeats the same."""
    os.chdir(ROOT)
    # Same import path as `python3 -m unittest`: the working directory first, and not the
    # directory of this script, which `python3 scripts/run-tests.py` would otherwise add.
    here = os.path.dirname(os.path.realpath(__file__))
    sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != here]
    sys.path.insert(0, ROOT)
    return [c for p in modules or ['test*.py']
            for c in unittest.defaultTestLoader.discover('tests', pattern=p)
            if not modules or c.countTestCases()]


def label(child):
    """A stable name for a child suite: the module of its first test."""
    stack = [child]
    while stack:
        item = stack.pop(0)
        if isinstance(item, unittest.TestSuite):
            stack = list(item) + stack
        else:
            return item.id().rsplit('.', 2)[0] if item.id().count('.') >= 2 else item.id()
    return None


def test_ids(suite):
    """Every test id in ``suite``, in order."""
    if isinstance(suite, unittest.TestSuite):
        return [i for item in suite for i in test_ids(item)]
    return [suite.id()]


def inventory(children):
    """The discovered tests, child by child, as one line of text: workers must see the same suite."""
    return repr([test_ids(c) for c in children])


def units(child):
    """The test classes of a module's suite, in order, each as the list of its tests; None when the
    suite cannot be split by class without changing how it runs.

    Only the instances the discover already found are used, so a ``load_tests`` hook keeps its
    selection, also of classes defined in other modules. The suite stays whole when: it or a nested
    suite is not a plain ``unittest.TestSuite`` (a custom suite may run its tests its own way); an
    item is not a ``TestCase``; the tests of a class are not contiguous; a module of its classes has
    ``setUpModule`` or ``tearDownModule`` (each worker would run them again); it has fewer than two
    classes. A class is never split, so ``setUpClass`` runs once, as in the serial discover."""
    tests = []

    def flatten(suite):
        if type(suite) is not unittest.TestSuite:
            return False
        for item in suite:
            if isinstance(item, unittest.TestSuite):
                if not flatten(item):
                    return False
            elif isinstance(item, unittest.TestCase):
                tests.append(item)
            else:
                return False
        return True

    if not flatten(child):
        return None
    groups, seen = [], set()
    for test in tests:
        cls = type(test)
        if groups and type(groups[-1][0]) is cls:
            groups[-1].append(test)
            continue
        module = sys.modules.get(cls.__module__)
        if (cls in seen or module is None or hasattr(module, 'setUpModule')
                or hasattr(module, 'tearDownModule')):
            return None
        seen.add(cls)
        groups.append([test])
    return groups if len(groups) > 1 else None


class _Tee:
    """Forward writes to ``target`` while recording a copy in ``buf``."""

    def __init__(self, target, buf):
        self._target = target
        self._buf = buf

    def write(self, data):
        self._buf.write(data)
        return self._target.write(data)

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        self._buf.flush()
        self._target.flush()

    def __getattr__(self, name):
        return getattr(self._target, name)


def worker(children, parts, results_file, expected_file):
    """Run each part: ``(i, None)`` is ``children[i]``, ``(i, u)`` its class ``units(...)[u]``.
    ``children`` comes from the discover in WORKER_BOOT."""
    with open(expected_file, encoding='utf-8') as fh:
        expected = fh.read()
    if inventory(children) != expected:
        print('The discovered tests differ from the ones the main process found: a module changes '
              'the test tree while it is imported, or discovery is not deterministic.', flush=True)
        return 3
    # Every suite is built before any runs: running a suite empties it.
    split = {i: units(children[i]) for i, u in parts if u is not None}
    suites = [children[i] if u is None else unittest.TestSuite(split[i][u]) for i, u in parts]
    with open(results_file, 'a', encoding='utf-8') as out:
        for (index, unit), suite in zip(parts, suites):
            stream, stderr = io.StringIO(), io.StringIO()
            start = time.monotonic()
            saved_stderr = sys.stderr
            sys.stderr = _Tee(saved_stderr, stderr)
            try:
                result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
            finally:
                sys.stderr = saved_stderr
            # One Python literal per line, read back with ast.literal_eval: json is not loaded yet.
            out.write(repr(dict(index=index, unit=unit, run=result.testsRun,
                                ok=result.wasSuccessful(), skipped=len(result.skipped),
                                seconds=round(time.monotonic() - start, 1),
                                output=stream.getvalue(),
                                stderr=stderr.getvalue())) + '\n')
            out.flush()
    return 0


def parse_part(text):
    """``I`` is the whole child I, ``I.U`` its class U: the inverse of ``format_part``."""
    index, _, unit = text.partition('.')
    return int(index), int(unit) if unit else None


def format_part(part):
    return str(part[0]) if part[1] is None else f'{part[0]}.{part[1]}'


def worker_main(argv, children):
    """Entry point of WORKER_BOOT: ``--worker P,Q,... --results FILE --inventory FILE``."""
    opts = dict(zip(argv[::2], argv[1::2]))
    return worker(children, [parse_part(p) for p in opts['--worker'].split(',') if p],
                  opts['--results'], opts['--inventory'])


def plan(children, labels, previous):
    """The parts to run with their estimated cost: ``[((index, unit), seconds), ...]``.
    ``previous`` maps a module label to its recorded duration; a module without one is not split."""
    parts = []
    for i, child in enumerate(children):
        seconds = previous.get(labels[i])
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
            seconds = None
        groups = units(child) if seconds is not None and seconds > SPLIT_SECONDS else None
        if groups:
            total = sum(len(g) for g in groups)
            for u, group in enumerate(groups):
                parts.append(((i, u), seconds * len(group) / total))
        else:
            parts.append(((i, None), seconds if seconds is not None
                          else child.countTestCases() * SECONDS_PER_TEST))
    return parts


def allowed_cpus():
    """The default of ``-j``: the CPUs this process may run on (its affinity, #1200), not all
    those of the host; ``os.cpu_count()`` where the affinity cannot be read, 2 without either."""
    try:
        return len(os.sched_getaffinity(0)) or 2
    except (AttributeError, OSError):
        return os.cpu_count() or 2


def refresh_index():
    """One ``git update-index -q --refresh`` on a root that is a git repository; a failure is
    reported and ignored."""
    import subprocess  # here, not at module level: see the module docstring
    if not os.path.exists(os.path.join(ROOT, '.git')):
        return
    try:
        done = subprocess.run(['git', 'update-index', '-q', '--refresh'], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'git update-index --refresh failed, continuing: {type(exc).__name__}: {exc}',
              flush=True)
        return
    if done.returncode != 0:
        print(f'git update-index --refresh exited with {done.returncode}, continuing: '
              f'{done.stdout.strip()}', flush=True)


class Reaper:
    """Reaps the children of the runner that are not its workers (#1213).

    As the PID 1 of the turn unit (``PrivatePIDs=``, ADR 0011), or as a child subreaper, the runner
    adopts every orphan of the tests: a process whose parent ended before it. Unreaped, each stays
    a zombie until the runner ends. Every ``REAP_SECONDS`` the reaper looks at the first ended
    child with ``WNOWAIT``, which leaves it waitable, and reaps it only when it is not a worker: a
    worker's status belongs to the thread that waits for it. ``spawn`` starts and records a worker
    under the same lock, so a worker that ends at once is never taken for an orphan; the reaper
    looks, checks and reaps under it too, so ``waited`` cannot remove a worker it has seen ended
    before it checks the workers (review of #1214). Without
    ``os.waitid`` (not Linux) it does nothing: there, an init reaps the orphans."""

    def __init__(self, interval):
        import threading  # here, not at module level: see the module docstring
        self.interval = interval
        self.lock = threading.Lock()
        self.workers = set()
        self.reaped = 0
        self.error = None
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def spawn(self, *args, **kwargs):
        """``subprocess.Popen(*args, **kwargs)`` of a worker, recorded before the reaper can see
        it end."""
        import subprocess
        with self.lock:
            proc = subprocess.Popen(*args, **kwargs)
            self.workers.add(proc.pid)
        return proc

    def waited(self, pid):
        """The worker ``pid`` has been waited for: its number may now go to another process."""
        with self.lock:
            self.workers.discard(pid)

    def reap(self):
        """Reap the ended children that are not workers, until the first ended child is a worker
        or none has ended."""
        while True:
            # The lock covers the look too: a worker seen ended and then waited for and removed
            # by its thread before the check would be taken for an orphan, and waited for again.
            with self.lock:
                try:
                    found = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                except ChildProcessError:
                    return
                if found is None or found.si_pid == 0:
                    return
                if found.si_pid in self.workers:
                    return  # the thread of the worker reaps it; the others at the next pass
                os.waitpid(found.si_pid, 0)
                self.reaped += 1

    def loop(self):
        last = False
        while not last:
            last = self.stopped.wait(self.interval)
            try:
                self.reap()
            except OSError as exc:  # the run goes on: only the orphans stay zombies
                self.error = f'{type(exc).__name__}: {exc}'
                return

    def start(self):
        if hasattr(os, 'waitid'):
            self.thread.start()

    def stop(self):
        """Stop the reaper after one last pass."""
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join()


# How often the reaper reaps the ended orphans the runner adopted, in seconds.
REAP_SECONDS = 1.0


def main(argv):
    # Imported here, not at module level: a worker loads this file after its discover (see the
    # module docstring), when these names would resolve to tests/ first.
    import argparse
    import ast
    import json
    import subprocess
    import tempfile
    import threading
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('-j', '--jobs', type=int, default=allowed_cpus())
    parser.add_argument('modules', nargs='*', metavar='MODULE',
                        help='only these test modules (test_x.py), each the pattern of a discover')
    args = parser.parse_args(argv)

    def read(path):
        try:
            found = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    durations = Path(ROOT) / '.devloop' / 'test-durations.json'
    refresh_index()
    children = discover(args.modules)
    labels = [label(c) or f'#{i}' for i, c in enumerate(children)]
    previous = read(durations)
    # The local history wins; the versioned file covers what it lacks, as in a fresh checkout.
    parts = plan(children, labels, {**read(Path(ROOT) / 'tests' / 'durations.json'), **previous})
    expected_parts = {}
    for (i, u), _ in parts:
        expected_parts.setdefault(i, []).append(u)
    jobs = max(1, min(args.jobs, len(parts)))
    bins = [[] for _ in range(jobs)]
    load = [0.0] * jobs
    for part, cost in sorted(parts, key=lambda p: p[1], reverse=True):
        k = load.index(min(load))
        bins[k].append(part)
        load[k] += cost

    def module(i, partial=False):
        """The results of child i, its parts merged; None until every part has one, unless
        ``partial`` (then None only without any)."""
        found = [rows[(i, u)] for u in expected_parts[i] if (i, u) in rows]
        if not found or (len(found) < len(expected_parts[i]) and not partial):
            return None
        return dict(run=sum(r['run'] for r in found), ok=all(r['ok'] for r in found),
                    skipped=sum(r.get('skipped', 0) for r in found),
                    seconds=round(sum(r['seconds'] for r in found), 1),
                    output='\n'.join(r['output'].rstrip() for r in found),
                    stderr='\n'.join(s for r in found if (s := r.get('stderr', '').rstrip())))

    start = time.monotonic()
    rows, problems, printed = {}, [], set()
    lock = threading.Lock()
    reaper = Reaper(REAP_SECONDS)
    with tempfile.TemporaryDirectory() as tmp:
        expected = Path(tmp) / 'inventory.txt'
        expected.write_text(inventory(children), encoding='utf-8')

        def run(k):
            try:
                collect(k)
            except Exception as exc:  # any failure here must fail the run, never vanish
                with lock:
                    problems.append(f'worker {k}: {type(exc).__name__}: {exc}')

        def collect(k):
            results, log = Path(tmp) / f'w{k}.results', Path(tmp) / f'w{k}.log'
            with open(log, 'w') as fh:
                # `python3 -c` puts the working directory first on sys.path before any import, as
                # `python3 -m unittest` does; WORKER_BOOT then runs the discover before loading
                # this file, so the tests see the same modules as in the serial discover.
                proc = reaper.spawn([sys.executable, '-c', WORKER_BOOT, __file__, *args.modules,
                                     '--', '--worker',
                                     ','.join(map(format_part, bins[k])), '--results', str(results),
                                     '--inventory', str(expected)],
                                    cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT)
                try:
                    code = proc.wait()
                except BaseException:  # as subprocess.run: the worker does not outlive its thread
                    proc.kill()
                    proc.wait()
                    raise
                finally:
                    reaper.waited(proc.pid)
            done = ([ast.literal_eval(line) for line in results.read_text(encoding='utf-8').splitlines()]
                    if results.exists() else [])
            with lock:
                for row in done:
                    rows[(row['index'], row['unit'])] = row
                # A split module is reported once, when the last of its parts is in.
                for i in sorted({row['index'] for row in done} - printed):
                    if (merged := module(i)) is not None:
                        printed.add(i)
                        print(f'{"ok  " if merged["ok"] else "FAIL"} {labels[i]} '
                              f'({merged["run"]} tests, {merged["seconds"]:.0f}s)', flush=True)
                missing = list(dict.fromkeys(labels[i] for i, u in bins[k] if (i, u) not in rows))
                if code != 0 or missing:
                    tail = '\n'.join(log.read_text(errors='replace').splitlines()[-40:])
                    problems.append(f'worker {k} exited with {code} before finishing '
                                    f'{", ".join(missing) or "-"}\n{tail}')
        threads = [threading.Thread(target=run, args=(k,)) for k in range(jobs) if bins[k]]
        reaper.start()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        reaper.stop()
    elapsed = time.monotonic() - start
    modules = {i: m for i in range(len(children)) if (m := module(i)) is not None}
    missing = [labels[i] for i in range(len(children)) if i not in modules]
    if missing and not problems:
        problems.append('no result for ' + ', '.join(missing))

    try:
        durations.parent.mkdir(exist_ok=True)
        durations.write_text(json.dumps({**previous, **{labels[i]: m['seconds'] for i, m in modules.items()}},
                                        indent=1, sort_keys=True))
    except OSError:
        pass

    # A module split by class still counts once, with the output of all its parts, so a CI log
    # keeps one FAILED MODULE line per failed module (devloop/localtests.py reads them).
    # A module with only some parts done (its worker died) is reported if one of them failed.
    reported = {i: m for i in range(len(children)) if (m := module(i, partial=True)) is not None}
    noted = [i for i, m in sorted(reported.items()) if m['stderr']]
    for i in noted:
        print(f'\n{"-" * 70}\nMODULE STDERR {labels[i]}\n{"-" * 70}\n{reported[i]["stderr"]}')
    failed = [i for i, m in sorted(reported.items()) if not m['ok']]
    for i in failed:
        print(f'\n{"=" * 70}\nFAILED MODULE {labels[i]}\n{"=" * 70}\n{reported[i]["output"].rstrip()}')
    for problem in problems:
        print(f'\n{"=" * 70}\nWORKER PROBLEM\n{"=" * 70}\n{problem}')
    # The orphans of the tests that the runner adopted and reaped, apart from the tests (#1213).
    if reaper.reaped:
        print(f'\nReaped {reaper.reaped} processes adopted by the runner, not its workers')
    if reaper.error:
        print(f'\nThe reaper of the adopted processes stopped, continuing: {reaper.error}')
    slowest = sorted(modules.items(), key=lambda item: item[1]['seconds'], reverse=True)[:5]
    print('\nSlowest: ' + ', '.join(f'{labels[i]} {m["seconds"]:.0f}s' for i, m in slowest))
    print('-' * 70)
    split = sum(1 for us in expected_parts.values() if us != [None])
    print(f'Ran {sum(r["run"] for r in rows.values())} tests in {elapsed:.3f}s '
          f'({len(children)} modules, {split} split by class, {jobs} jobs)')
    if failed or problems:
        print(f'\nFAILED (modules={len(failed)}, worker problems={len(problems)})')
        return 1
    if not sum(r['run'] for r in rows.values()) and not sum(r.get('skipped', 0) for r in rows.values()):
        print('\nNO TESTS RAN')
        return 5  # as `python3 -m unittest` does since Python 3.12
    print('\nOK')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
