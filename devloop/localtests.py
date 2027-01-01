"""Which tests the dispatcher runs locally after a writing turn (issue #169).

``local_tests`` is one of ``MODES``:

- ``full``: the whole ``test_cmd``, as before #169;
- ``changed``: only the test modules pertinent to the branch's diff (``select_modules``), each
  with ``python3 -m unittest discover -s tests -p '<module>'``, or more than one together in
  parallel with ``scripts/run-tests.py`` when the project has it and the runner declares that it
  accepts module names (``parallel_runner``, ``module_command``, #1182);
  none when the set is empty;
- ``none``: no local test.

The CI stays the gate before review: with ``changed`` or ``none`` a review needs the CI passed,
and a head without CI gets the full ``test_cmd`` locally first (``Dispatcher._do_review``).

The same correspondence tells whether a CI failure concerns the PR (#200): ``failed_modules``
reads the modules ``scripts/run-tests.py`` reports as failed in a CI log, and a failure none of
whose modules ``select_modules`` picks for the PR's diff is re-run once instead of becoming a
round. ``suite_summary`` reads the final lines of ``scripts/run-tests.py`` in a CI job log, for
the summary of the CI in the review and fix prompts (#300); ``failed_step_lines`` the last lines of
the failed step of a job, after those that tell which tests failed and why (#930), for the ``ci``
finding and the same summary (#873).

``failed_cases`` reads the identities of the failed tests from the whole output of a local run
(#459), and ``case_modules`` the test modules they belong to: a failure that the same modules
reproduce on the base commit of the branch is the base's, not the implementer's. Both read what
unittest prints, so the check runs only with the ``python-unittest-modules`` selection.
``case_commands`` run those failed tests alone, before the failure is the host's (#598).
``failed_suites`` reads the failed Jest suites from the same whole output (#1201), relative to
the repository, and ``suites_fields`` keeps them in the ``verification`` of the tree tested,
with how complete the list is.

A verification already green is not run again (#863, ``reusable``): the dispatcher records with
each local run the fingerprint of what decides its outcome besides the tree
(``environment_print``), the digest of the command it ran (``command_print``: the ``command``
of the record is published redacted) and the version of devloop that ran it, and a later run on
the same issue or PR, with the same tree, command, fingerprint and version, reuses a clean
``pass``.

The CPU of the host (#1200): the commands of the local verifications of one dispatcher share its
CPUs with each other and with the other projects of the host. ``runner_command`` gives the
command of the parallel runner its workers (``-j``), the CPUs the dispatcher may run on less the
load measured at its start, at least 1 (``free_jobs``); any other command, whose processes devloop
does not govern (such as Jest), runs only in the dispatcher's ``Slot``, one at a time, in the
order of the requests. A wait has a limit of its own; at its end the verification stays pending,
neither passed nor failed, and the same action examines it again, in its place in the queue: the
load is only a measure, never a condition of the start. No state is shared between projects.

The project declares both (ADR 0006, R5, ``Tests``): the selection is a strategy of the
installation, with a name, and the project's name rules as its parameters (``SELECTIONS``); the
format of the CI logs has a name too (``CI_LOG_FORMATS``). The code holds no rule of a project.
Without a selection ``changed`` is ``full``; without a format no CI log is read for the summary,
and ``ci_rerun_unrelated`` is off (``config.parse_config``).
"""

import fnmatch
import hashlib
import json
import os
import re
import shlex
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .generated import capped
from .github import FAILED_CONCLUSIONS

MODES = ('full', 'changed', 'none')
# The selection strategies of the installation (ADR 0006, R5): ``python-unittest-modules`` is the
# algorithm of #169, with its name rules as parameters (``Tests.source_prefixes`` and
# ``Tests.dir_modules``).
UNITTEST_MODULES = 'python-unittest-modules'
SELECTIONS = (UNITTEST_MODULES,)
# The formats of the CI logs the dispatcher reads (ADR 0006, R5): ``run-tests`` is what
# ``scripts/run-tests.py`` prints (``failed_modules``, ``suite_summary``).
RUN_TESTS_LOG = 'run-tests'
CI_LOG_FORMATS = (RUN_TESTS_LOG,)
# The runner that prints the ``run-tests`` format, relative to the root of the worktree, and the
# line by which it declares that it also runs a list of test modules in parallel
# (``parallel_runner``, ``module_command``, #1182): the format of its logs does not tell it.
RUN_TESTS_RUNNER = 'scripts/run-tests.py'
RUN_TESTS_MODULES = 'ACCEPTS_MODULES = True'


@dataclass(frozen=True)
class Tests:
    """``[tests]`` of the configuration (ADR 0006, R5), facts of the project. ``selection``:
    the strategy of ``local_tests = "changed"``, '' without one. ``source_prefixes``: with each
    ``<prefix>``, a changed ``<prefix><name>.py`` also selects ``test_<name>*.py``.
    ``dir_modules``: ``(directory, module prefix)`` pairs, any file under the directory
    selecting the modules whose name starts with the prefix. ``ci_log_format``: the format of
    the CI logs, '' without one."""
    selection: str = ''
    source_prefixes: tuple = ()
    dir_modules: tuple = ()
    ci_log_format: str = ''


@dataclass(frozen=True)
class Prepare:
    """``[prepare]`` of the configuration (#696), facts of the project: the step that prepares a
    worktree before its first turn or test, such as the installation of its dependencies.
    ``command``: the shell command, '' without one (nothing runs, as before #696). ``inputs``:
    relative paths of files, such as the lock files, whose change runs it again before the next
    turn or test. ``outputs``: the relative paths it produces, ignored by git, such as
    ``node_modules/`` (``prepared_output``): the check of the PR worktree after a review admits
    them, ignored, and nothing else. ``regenerable`` (#1255): the directories of ``outputs``
    that the command rebuilds from the ``inputs`` alone, such as ``node_modules/``: the only
    ones the recovery of disk space may remove (``diskspace``); every other path stays."""
    command: str = ''
    inputs: tuple = ()
    outputs: tuple = ()
    regenerable: tuple = ()


def prepared_output(name, outputs):
    """Whether ``name``, a path relative to a worktree as ``git status`` gives it (a directory
    ends in ``/``), is one of ``outputs`` or lies under one of them (#696). An output ending in
    ``/`` is a directory and covers everything under it; any other is a file. A ``*`` matches
    within one segment of the path, never a ``/``: ``packages/*/node_modules/``."""
    parts = name.rstrip('/').split('/')
    for output in outputs:
        pattern = output.rstrip('/').split('/')
        if output.endswith('/'):
            if len(parts) < len(pattern):
                continue
        elif len(parts) != len(pattern) or name.endswith('/'):
            continue
        if all(fnmatch.fnmatchcase(part, want) for part, want in zip(parts, pattern)):
            return True
    return False


# What scripts/run-tests.py prints for each failed module and at the end of a failed suite.
# In a `gh run view --log-failed` log each line starts with the job, the step and a timestamp.
_FAILED_MODULE = re.compile(r'(?:^|\s)FAILED MODULE (\S+)\s*$')
_FAILED_SUMMARY = re.compile(r'(?:^|\s)FAILED \(modules=(\d+), worker problems=(\d+)\)\s*$')
_MODULE = re.compile(r'test_\w+')
# The last lines of every run of scripts/run-tests.py (#300): "Slowest: …" and "Ran N tests in
# S (… modules, … split by class, … jobs)". unittest's own "Ran N tests in S" has no parentheses.
_SUITE_RAN = re.compile(r'(?:^|\s)(Ran \d+ tests? in [\d.]+s \(\d+ modules?, [^()`\n]*jobs?\))'
                        r'\s*$')
_SUITE_SLOWEST = re.compile(r'(?:^|\s)(Slowest: [^`\n]*?)\s*$')
SUITE_LINE_LIMIT = 300
# A failed test as unittest reports it (#459): after a line of 70 "=", "FAIL: <name> (<id>)" or
# "ERROR: <name> (<id>)", then the parameters of a subtest, if any; and the summary of a failed
# run, "FAILED (failures=N, errors=M, ...)", once per run of a TextTestRunner.
_SEPARATOR = '=' * 70
_CASE = re.compile(r'(?:FAIL|ERROR): (\S+) \(([\w.]+)\)(.*)')
_UNITTEST_FAILED = re.compile(r'FAILED \(([^()]*)\)')
_COUNT = re.compile(r'([a-z ]+)=(\d+)')
# A test module, or a test, that unittest could not load (an import error, a broken
# ``load_tests``): ``unittest.loader._FailedTest.<name>``, the same id whatever the error.
_LOAD_FAILURE = 'unittest.loader.'
# The fixtures whose failure unittest reports under their own name (#598, ``case_commands``).
_CLASS_FIXTURES = ('setUpClass', 'tearDownClass')
_MODULE_FIXTURES = ('setUpModule', 'tearDownModule')


def failed_modules(log):
    """The test modules (``test_x.py``) that a CI log of ``scripts/run-tests.py`` reports as
    failed, sorted, or None when the log does not say which failed for sure: no final summary,
    a worker problem, as many ``FAILED MODULE`` lines as the summary counts, or a name that is
    not a test module."""
    names, summary = [], None
    for line in (log or '').splitlines():
        if match := _FAILED_MODULE.search(line):
            names.append(match.group(1))
        elif match := _FAILED_SUMMARY.search(line):
            summary = (int(match.group(1)), int(match.group(2)))
    if summary is None or summary[1] or not names or summary[0] != len(names):
        return None
    # The label of a module is its dotted name (``test_x``, or ``tests.test_x``).
    modules = [name.rsplit('.', 1)[-1] for name in names]
    if not all(_MODULE.fullmatch(m) for m in modules):
        return None
    return sorted({f'{m}.py' for m in modules})


def suite_summary(log):
    """``{ran, slowest}`` of the last run of ``scripts/run-tests.py`` in a CI job log (#300):
    its final line "Ran N tests in S (… modules, … jobs)" and its "Slowest" line (None when
    missing), each cut to ``SUITE_LINE_LIMIT`` characters. None when the log has no such final
    line: the job did not run ``scripts/run-tests.py``, or did not reach its end."""
    ran = slowest = None
    for line in (log or '').splitlines():
        if match := _SUITE_RAN.search(line):
            ran = match.group(1)
        elif match := _SUITE_SLOWEST.search(line):
            slowest = match.group(1)
    if ran is None:
        return None
    return {'ran': ran[:SUITE_LINE_LIMIT],
            'slowest': slowest[:SUITE_LINE_LIMIT] if slowest is not None else None}


# The lines of its failed step shown for each failed CI job (#873): the last ones, at most
# FAILED_STEP_LINES and FAILED_STEP_CHARS characters in all, line breaks included.
FAILED_STEP_LINES = 40
FAILED_STEP_CHARS = 3000
# The lines of the output of a failed local command shown in the prompt of the next attempt and
# in the escalation (#1122, ``command_output_tail``): at most TEST_OUTPUT_LINES and
# TEST_OUTPUT_CHARS characters in all, each line cut to TEST_LINE_CHARS characters, followed by
# LINE_CUT. A single line of an AssertionError can hold a whole file: in the argument of agy's
# prompt it stopped the turn before it started (``agents.PromptTooLarge``).
TEST_OUTPUT_LINES = 60
TEST_OUTPUT_CHARS = 12000
TEST_LINE_CHARS = 1000
LINE_CUT = ' … [{count} characters cut]'
# What `gh run view --log-failed` puts before each line (job, step, timestamp), or the leading
# UTC timestamp of the REST job log endpoint (#1109), and the colour codes of a terminal.
_GH_LOG_PREFIX = re.compile(
    r'^(?:[^\t\n]*\t[^\t\n]*\t\ufeff?(?:\d{4}-\d\d-\d\dT[\d:.]+Z ?)?'
    r'|\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?)'
)
_REST_LINE_TS = re.compile(r'^\ufeff?(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) ?')
_ISO_TS = re.compile(r'^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)$')
_ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')


# The lines that tell which tests failed and why (#930), shown before the tail when the tail
# alone leaves them out: Jest's ``FAIL <file>`` and its ``● <suite> › <test>`` blocks (not
# ``● Console``), each with at most FAILURE_BLOCK_LINES lines that are not blank after it and are
# indented more than it, and the error lines of the other runners; together at most
# FAILURE_SHARE of each limit.
_JEST_FILE = re.compile(r'\s*FAIL\s+\S')
_JEST_PASS = re.compile(r'\s*PASS\s+\S')
_JEST_BLOCK = re.compile(r'\s*●\s')
_JEST_CONSOLE = re.compile(r'\s*●\s+Console\s*$')
_ERROR_LINE = re.compile(r'\bFAILED\b|Error:|AssertionError|\bTraceback\b|^(?:FAIL|ERROR): ')
FAILURE_BLOCK_LINES = 6
FAILURE_SHARE = 2 / 3
# The line between the failures and the tail when lines between them are left out.
FAILURES_GAP = '…'


def _failure_blocks(lines):
    """The failure blocks of ``lines`` (#930), as lists of indices: a Jest ``●`` block with the
    lines after it, or a single ``FAIL <file>`` or error line."""
    blocks, i = [], 0
    while i < len(lines):
        line = lines[i]
        if _JEST_BLOCK.match(line) and not _JEST_CONSOLE.match(line):
            indent = len(line) - len(line.lstrip())
            block, i = [i], i + 1
            while i < len(lines) and len(block) <= FAILURE_BLOCK_LINES:
                if (_JEST_BLOCK.match(lines[i]) or _JEST_FILE.match(lines[i])
                        or _JEST_PASS.match(lines[i])):
                    break
                if lines[i].strip() and len(lines[i]) - len(lines[i].lstrip()) <= indent:
                    break
                if lines[i].strip():
                    block.append(i)
                i += 1
            blocks.append(block)
            continue
        if _JEST_FILE.match(line) or _ERROR_LINE.search(line):
            blocks.append([i])
        i += 1
    return blocks


def _failure_lines(lines, blocks, max_lines, max_chars):
    """The indices of ``lines`` shown for ``blocks`` (#930), in order, within ``max_lines`` and
    ``max_chars`` (each line counting its line break): first the first line of as many blocks as
    fit, then their other lines, block by block. A block that comes again with the same lines
    under the same ``FAIL <file>`` (Jest's summary of the failing tests) is shown once; tests
    with the same name in other files, or with other lines, are other failures."""
    chosen, seen, lines_left, chars_left = [], set(), max_lines, max_chars
    current_file = None
    for block in blocks:
        if len(block) == 1 and _JEST_FILE.match(lines[block[0]]):
            current_file = lines[block[0]]
            key = (current_file,)
        else:
            key = (current_file, *(lines[i] for i in block))
        if key in seen:
            continue
        cost = len(lines[block[0]]) + 1
        if lines_left < 1 or cost > chars_left:
            break
        seen.add(key)
        chosen.append(block)
        lines_left, chars_left = lines_left - 1, chars_left - cost
    shown = set()
    for block in chosen:
        shown.add(block[0])
        for i in block[1:]:
            cost = len(lines[i]) + 1
            if lines_left < 1 or cost > chars_left:
                break
            shown.add(i)
            lines_left, chars_left = lines_left - 1, chars_left - cost
    return sorted(shown)


def failed_step_lines(log, max_lines=FAILED_STEP_LINES, max_chars=FAILED_STEP_CHARS):
    """The lines of ``log``, the failed log of one CI job as `gh run view --job <id>
    --log-failed` prints it (#873), without the job, step and timestamp `gh` puts before each
    line, the colour codes and the blank lines at the end: at most ``max_lines``, and
    ``max_chars`` characters in all. Empty when the log has no line.

    They are its last lines, the oldest left out first; a single line longer than that keeps its
    end. When the log has lines that tell which tests failed and why before those (#930,
    ``_failure_blocks``), they come first, within ``FAILURE_SHARE`` of each limit, then
    ``FAILURES_GAP`` when lines are left out between them and the rest, then the last lines of
    the log within what is left, where the failure lines they reach count only once."""
    return _selected_lines(step_log_lines(log), max_lines, max_chars)


def without_colour_codes(text):
    """``text`` without the colour codes of a terminal, as ``step_log_lines`` removes them:
    before the redaction of a CI log (#1199), where a code just before a path would hide it."""
    return _ANSI.sub('', text) if isinstance(text, str) else text


def step_log_lines(log):
    """Every line of ``log``, a failed log as ``failed_step_lines`` reads it, without the job,
    step and timestamp `gh` puts before each line and the colour codes: what reads the whole
    failed step, such as the classification of the artifact quota (#1146), and not the lines
    shown of it."""
    return [_ANSI.sub('', _GH_LOG_PREFIX.sub('', line, count=1)).rstrip()
            for line in (log or '').splitlines()]


def command_output_tail(output, max_lines=TEST_OUTPUT_LINES, max_chars=TEST_OUTPUT_CHARS,
                        line_chars=TEST_LINE_CHARS):
    """The lines of ``output``, the whole output of a local command (the tests, the step that
    prepares a worktree), shown in the prompt of the next attempt and in the escalation
    (#1122): without colour codes and the blank lines at the end, each line cut to
    ``line_chars`` characters (``cut_line``), then chosen as ``failed_step_lines`` chooses
    those of a failed CI step: the lines that tell which tests failed and why first, then the
    last ones, at most ``max_lines`` and ``max_chars`` characters in all. One string."""
    lines = [cut_line(_ANSI.sub('', line).rstrip(), line_chars)
             for line in (output or '').splitlines()]
    return '\n'.join(_selected_lines(lines, max_lines, max_chars))


def cut_line(line, max_chars=TEST_LINE_CHARS):
    """``line`` cut to its first ``max_chars`` characters, followed by ``LINE_CUT`` with the
    number of characters left out (#1122); as it is when not longer."""
    if len(line) <= max_chars:
        return line
    return line[:max_chars] + LINE_CUT.format(count=len(line) - max_chars)


def _selected_lines(lines, max_lines, max_chars):
    """The lines of ``lines`` that ``failed_step_lines`` shows, the blank ones at the end left
    out (#873, #930)."""
    lines = list(lines)
    while lines and not lines[-1]:
        lines.pop()
    tail = _last_lines(lines, max_lines, max_chars)
    start = len(lines) - len(tail)
    blocks = _failure_blocks(lines)
    if not blocks or blocks[0][0] >= start:
        return tail
    shown = _failure_lines(lines, blocks, int(max_lines * FAILURE_SHARE),
                           int(max_chars * FAILURE_SHARE))
    if not shown:
        return tail
    # The tail is taken from the end of the whole log, within what the failures and the gap
    # leave: a failure line it reaches is already counted, and the lines before it stay.
    picked = set(shown)
    lines_left = max_lines - len(shown) - 1
    chars_left = max_chars - sum(len(lines[i]) + 1 for i in shown) - len(FAILURES_GAP) - 1
    start = len(lines)
    while start > 0:
        if start - 1 not in picked:
            cost = len(lines[start - 1]) + 1
            if lines_left < 1 or cost > chars_left:
                break
            lines_left, chars_left = lines_left - 1, chars_left - cost
        start -= 1
    head = [lines[i] for i in shown if i < start]
    if start == len(lines):
        return head
    gap = [FAILURES_GAP] if start > 0 and start - 1 not in picked else []
    return head + gap + lines[start:]


def _parse_ts(value):
    """Parse an ISO 8601 timestamp into UTC ``datetime``, truncating fractional seconds to
    microseconds (Python 3.11+ safe); None when missing or malformed."""
    if not isinstance(value, str):
        return None
    match = _ISO_TS.fullmatch(value.strip())
    if not match:
        return None
    base, frac, tz = match.groups()
    frac = '.' + frac[1:7].ljust(6, '0') if frac else ''
    tz = '+00:00' if tz == 'Z' else tz
    try:
        return datetime.fromisoformat(f'{base}{frac}{tz}').astimezone(timezone.utc)
    except ValueError:
        return None


def _same_second(first, second):
    return (first is not None and second is not None
            and first.replace(microsecond=0) == second.replace(microsecond=0))


def _boundary_overlaps(earlier, later):
    """Whether ``earlier`` (the end of one step) and ``later`` (the start of the next) share
    an ambiguous timestamp boundary: true when both fall in the same second and at least one
    has only whole-second precision, or ``earlier >= later``."""
    if not _same_second(earlier, later):
        return False
    return earlier.microsecond == 0 or later.microsecond == 0 or earlier >= later


def _window_has_confirmed_line(parsed, window, target_name, prev_passing_names,
                               next_passing_names, prev_passing, start_sec_end, end_overlap):
    """Whether ``window`` contains at least one non-empty line unambiguously belonging to the
    failed step rather than a non-failing neighbour sharing its boundary second(s)."""
    for i in window:
        _, ts, text = parsed[i]
        if not text:
            continue
        if text.startswith('##[error]'):
            return True
        in_start = prev_passing and ts < start_sec_end
        in_end = end_overlap is not None and ts >= end_overlap
        if not in_start and not in_end:
            return True
        label = _group_label(text)
        if (label is not None and _matches_step_group(label, target_name)
                and not (in_start and any(_matches_step_group(label, name)
                                          for name in prev_passing_names))
                and not (in_end and any(_matches_step_group(label, name)
                                        for name in next_passing_names))):
            return True
    return False


def _group_label(text):
    return text[len('##[group]'):].strip() if text.startswith('##[group]') else None


def _matches_step_group(label, step_name):
    if not label or not step_name:
        return False
    return label == step_name or label == f'Run {step_name}' or step_name == f'Run {label}'


def _is_cleanup_line(text, step_name):
    return ((text == 'Post job cleanup.' and not step_name.startswith('Post '))
            or (text == 'Cleaning up orphan processes' and step_name != 'Complete job'))


def _parse_rest_log(log):
    """Parse ``log`` (a plain-text GitHub Actions job log) into ``(raw, ts, text)`` triples,
    carrying the previous timestamp across continuation lines when timestamps are present."""
    parsed, last_ts = [], None
    for raw in (log or '').splitlines():
        match = _REST_LINE_TS.match(raw)
        if match:
            ts = _parse_ts(match.group(1))
            if ts is not None:
                last_ts = ts
            text = _ANSI.sub('', raw[match.end():]).rstrip()
        else:
            ts = last_ts
            text = _ANSI.sub('', raw.lstrip('\ufeff')).rstrip()
        parsed.append((raw, ts, text))
    return parsed


def _step_window_indices(parsed, steps, idx):
    """Indices in ``parsed`` for failed step ``steps[idx]`` by its ``started_at``/``completed_at``
    window, refined at same-second boundaries with ``##[group]`` and runner cleanup markers.
    Returns empty when every line in the window falls in a second shared with a non-failing
    neighbour step and no matching step-name delimiter or failure marker attributes it to the
    failed step."""
    target = steps[idx]
    target_name = (target.get('name') or '').strip()
    start_dt = _parse_ts(target.get('started_at'))
    if start_dt is None or not any(ts is not None for _, ts, _ in parsed):
        return []
    end_dt = _parse_ts(target.get('completed_at'))
    prev_ran = next((s for s in reversed(steps[:idx])
                     if _parse_ts(s.get('completed_at')) or _parse_ts(s.get('started_at'))),
                    None)
    next_ran = next((s for s in steps[idx + 1:] if _parse_ts(s.get('started_at'))), None)
    next_start = _parse_ts(next_ran.get('started_at')) if next_ran else None
    if end_dt is not None:
        if end_dt.microsecond == 0:
            upper, strict_upper = end_dt + timedelta(seconds=1), True
        else:
            upper, strict_upper = end_dt, False
    elif next_start is not None:
        upper, strict_upper = next_start + timedelta(seconds=1), True
    else:
        upper, strict_upper = None, False
    window = [i for i, (_, ts, _) in enumerate(parsed)
              if ts is not None and ts >= start_dt
              and (upper is None or (ts < upper if strict_upper else ts <= upper))]
    if not window:
        return []
    start_sec_end = start_dt.replace(microsecond=0) + timedelta(seconds=1)
    prev_end = (_parse_ts(prev_ran.get('completed_at')) or _parse_ts(prev_ran.get('started_at'))
                if prev_ran else None)
    prev_name = (prev_ran.get('name') or '').strip() if prev_ran else ''
    prev_overlaps = prev_ran is not None and _boundary_overlaps(prev_end, start_dt)
    prev_passing_names = [
        (s.get('name') or '').strip() for s in steps[:idx]
        if s.get('conclusion') not in FAILED_CONCLUSIONS
        and _boundary_overlaps(_parse_ts(s.get('completed_at')) or _parse_ts(s.get('started_at')),
                               start_dt)
    ]
    prev_passing = bool(prev_passing_names)
    next_name = (next_ran.get('name') or '').strip() if next_ran else ''
    next_overlaps = next_ran is not None and (end_dt is None
                                              or _boundary_overlaps(end_dt, next_start))
    next_passing_names = [
        (s.get('name') or '').strip() for s in steps[idx + 1:]
        if s.get('conclusion') not in FAILED_CONCLUSIONS
        and (ns := _parse_ts(s.get('started_at'))) is not None
        and _boundary_overlaps(next_start if end_dt is None else end_dt, ns)
    ] if next_overlaps else []
    next_passing = bool(next_passing_names)
    start_anchored = False
    if prev_overlaps:
        first_error = next((pos for pos, i in enumerate(window)
                            if parsed[i][2].startswith('##[error]')), len(window))
        groups = [(pos, label) for pos, i in enumerate(window)
                  if parsed[i][1] < start_sec_end
                  and (label := _group_label(parsed[i][2])) is not None]
        cut = None
        matching = [pos for pos, label in groups
                    if pos < first_error and _matches_step_group(label, target_name)]
        if matching:
            same_name_prev = sum(
                1 for s in steps[:idx]
                if _same_second(_parse_ts(s.get('started_at')), start_dt)
                and _matches_step_group((s.get('name') or '').strip(), target_name)
            )
            same_name_next = (
                sum(1 for s in steps[idx + 1:]
                    if s.get('conclusion') not in FAILED_CONCLUSIONS
                    and _same_second(_parse_ts(s.get('started_at')), start_dt)
                    and _matches_step_group((s.get('name') or '').strip(), target_name))
                if next_passing and first_error == len(window) else 0
            )
            if len(matching) > same_name_prev + same_name_next:
                cut, start_anchored = matching[same_name_prev], True
        if cut is None and groups:
            run_groups = [
                pos for pos, label in groups
                if pos < first_error and label.startswith('Run ')
                and not _matches_step_group(label, prev_name)
                and not any(_matches_step_group(label, name) for name in prev_passing_names)
                and not _matches_step_group(label, next_name)
                and not any(_matches_step_group(label, name) for name in next_passing_names)
            ]
            if run_groups and (first_error < len(window)
                               or any(parsed[i][1] >= start_sec_end for i in window)):
                cut = run_groups[-1]
        if cut is not None:
            window = window[cut:]
    end_sec_start = end_dt.replace(microsecond=0) if end_dt is not None else None
    seen_error = False
    for pos, i in enumerate(window):
        _, ts, text = parsed[i]
        if end_sec_start is None or ts >= end_sec_start:
            if _is_cleanup_line(text, target_name):
                window = window[:pos]
                break
            if next_overlaps and (label := _group_label(text)) is not None:
                is_next_group = (
                    not _matches_step_group(label, target_name)
                    and (_matches_step_group(label, next_name)
                         or (next_name.startswith('Post ') and label.startswith('Post ')
                             and not target_name.startswith('Post ')))
                )
                if is_next_group or (pos > 0 and seen_error):
                    window = window[:pos]
                    break
        if text.startswith('##[error]'):
            seen_error = True
    if not window:
        return []
    if not start_anchored and (prev_passing or next_passing):
        end_overlap = (end_dt or next_start).replace(microsecond=0) if next_passing else None
        if not _window_has_confirmed_line(
            parsed, window, target_name, prev_passing_names, next_passing_names,
            prev_passing, start_sec_end, end_overlap,
        ):
            return []
    return window


def _step_group_indices(parsed, steps, idx):
    """Fallback for ``_step_window_indices`` when timestamps are absent: find the
    ``##[group]`` header matching ``steps[idx]['name']`` up to the next step or cleanup marker."""
    target_name = (steps[idx].get('name') or '').strip()
    if not target_name:
        return []
    skip = sum(1 for s in steps[:idx] if (s.get('name') or '').strip() == target_name)
    start_i = None
    for i, (_, _, text) in enumerate(parsed):
        if _matches_step_group(_group_label(text), target_name):
            if skip == 0:
                start_i = i
                break
            skip -= 1
    if start_i is None:
        return []
    later_names = [(s.get('name') or '').strip() for s in steps[idx + 1:]
                   if (s.get('name') or '').strip()]
    seen_error = False
    end_i = len(parsed)
    for i in range(start_i + 1, len(parsed)):
        text = parsed[i][2]
        if _is_cleanup_line(text, target_name):
            end_i = i
            break
        if (label := _group_label(text)) is not None:
            if (any(_matches_step_group(label, name) for name in later_names)
                    or (seen_error and label.startswith('Run '))):
                end_i = i
                break
        if text.startswith('##[error]'):
            seen_error = True
    return list(range(start_i, end_i))


def extract_failed_step_log(log, job):
    """The slice of ``log`` (a single GitHub Actions job's plain-text REST log) that belongs to
    the failed step(s) of ``job`` (``CI.job_details``), in order (#1109). Empty when ``job`` is
    not a completed failed job, has no failed step in its metadata, or none of its failed steps
    has lines in ``log``."""
    return '\n'.join(line for _, line in failed_step_slices(log, job))


def failed_step_slices(log, job):
    """The lines of ``extract_failed_step_log``, in order, each as ``(step, line)``: the name of
    the failed step it belongs to (the first, for a line two of them claim) and the line as
    ``log`` has it. ``CI.failed_log`` (#1159) reads them to print each line after its job and
    step, as `gh run view --log-failed` did."""
    if not log or not isinstance(job, dict):
        return []
    if job.get('status') != 'completed' or job.get('conclusion') not in FAILED_CONCLUSIONS:
        return []
    steps = [s for s in (job.get('steps') or ()) if isinstance(s, dict)]
    steps = [s for _, s in sorted(
        enumerate(steps),
        key=lambda item: (item[1]['number'] if isinstance(item[1].get('number'), int) else item[0],
                          item[0]),
    )]
    failed_indices = [i for i, s in enumerate(steps) if s.get('conclusion') in FAILED_CONCLUSIONS]
    if not failed_indices:
        return []
    parsed = _parse_rest_log(log)
    has_ts = any(ts is not None for _, ts, _ in parsed)
    chosen = {}
    for idx in failed_indices:
        if has_ts and _parse_ts(steps[idx].get('started_at')) is not None:
            indices = _step_window_indices(parsed, steps, idx)
        else:
            indices = _step_group_indices(parsed, steps, idx)
        for i in indices:
            chosen.setdefault(i, (steps[idx].get('name') or '').strip())
    return [(chosen[i], parsed[i][0]) for i in sorted(chosen)]


def rest_failed_step_lines(log, job, max_lines=FAILED_STEP_LINES, max_chars=FAILED_STEP_CHARS):
    """The failed step lines extracted from the REST job log ``log`` using ``job`` metadata
    (#1109), passed through ``failed_step_lines`` with the same selection and limits."""
    return failed_step_lines(extract_failed_step_log(log, job),
                             max_lines=max_lines, max_chars=max_chars)


def _last_lines(lines, max_lines, max_chars):
    """The last of ``lines``, at most ``max_lines`` and ``max_chars`` characters with the line
    breaks between them; a single line longer than that keeps its end."""
    if max_lines < 1 or max_chars < 1:
        return []
    kept, size = [], 0
    for line in reversed(lines[-max_lines:]):
        if size + len(line) + (1 if kept else 0) > max_chars:
            if not kept:
                kept.append(line[-max_chars:])
            break
        size += len(line) + (1 if kept else 0)
        kept.append(line)
    return kept[::-1]


def failed_cases(output):
    """The identities of the failed tests in ``output``, the whole output of a failed run of
    unittest or of ``scripts/run-tests.py`` (#459), as a sorted list of ``<id>`` followed by the
    parameters of a subtest, if any (``test_x.Case.test_y (i=1)``); None when they cannot be
    told for sure: no failed test reported, no summary of unittest, a count that differs from
    its summaries (``failures`` plus ``errors``), an unexpected success, which has no report of
    its own, a worker problem of ``scripts/run-tests.py``, or a module that unittest could not
    load: its synthetic id (``unittest.loader._FailedTest.<module>``) is the same whatever the
    error, so it tells nothing of which tests fail, and a module that does not start stays a
    failure of the branch."""
    lines = (output or '').splitlines()
    cases, counted, summaries = [], 0, 0
    for before, line in zip([''] + lines, lines):
        line = line.strip()
        if line == 'WORKER PROBLEM':
            return None
        if (match := _UNITTEST_FAILED.fullmatch(line)) and 'modules=' not in line:
            summaries += 1
            counts = {k.strip(): int(v) for k, v in _COUNT.findall(match.group(1))}
            if counts.get('unexpected successes'):
                return None
            counted += counts.get('failures', 0) + counts.get('errors', 0)
        elif before.strip() == _SEPARATOR and (match := _CASE.fullmatch(line)):
            name, test_id, rest = match.groups()
            if test_id.startswith(_LOAD_FAILURE):
                return None
            if not test_id.endswith(f'.{name}'):
                test_id = f'{test_id}.{name}'  # before Python 3.11: "(module.Case)"
            cases.append(test_id + (f' {rest.strip()}' if rest.strip() else ''))
    if not cases or not summaries or counted != len(cases):
        return None
    return sorted(set(cases))


# The failed Jest suites of a local run (#1201): the path of each ``FAIL <path>`` line (the one
# #930 recognises, ``_JEST_FILE``), spaces included, after an optional project name and before
# the optional details of Jest's reporter (``getResultHeader``: ``(<time> s)``, ``(<n> MB heap
# size)`` with ``--logHeapUsage``, or both, comma separated), and the failed suites of Jest's
# final ``Test Suites:`` line. In colour Jest prints the project name in reverse video, as the
# label ``FAIL``: ``_suite_path`` leaves it out by that.
_JEST_DETAIL = r'\d+(?:\.\d+)?\s*(?:[nμm]?s|MB heap size)'
_JEST_DETAILS = re.compile(rf'\s+(?:\({_JEST_DETAIL}(?:,\s*{_JEST_DETAIL})*\)|{_JEST_DETAIL})$')
_JEST_LABEL = re.compile(r'^\s*FAIL\s+')
_ANSI_SPLIT = re.compile(f'({_ANSI.pattern})')
_JEST_SUITES = re.compile(r'^\s*Test Suites:(.*)$')
_JEST_SUITES_FAILED = re.compile(r'(\d+) failed')
# Whether the list of a record holds every failed suite (``suites_fields``).
SUITES_COMPLETE = 'complete'
SUITES_INCOMPLETE = 'incomplete'
SUITES_UNVERIFIABLE = 'unverifiable'
SUITES_COMPLETENESS = (SUITES_COMPLETE, SUITES_INCOMPLETE, SUITES_UNVERIFIABLE)


def failed_suites(output, root=None):
    """The failed Jest suites of ``output``, the whole output of a failed local run (#1201), as
    ``{'suites': [...], 'reported': N}``: the paths of its ``FAIL <path>`` lines
    (``_suite_path``), colour codes, project name and details of the reporter left out, each once in the order of its first line (Jest names a failed suite again in its
    summary), relative to the repository when they start with ``root``, the worktree that ran
    them (as given or resolved), or with ``./``; ``reported`` the failed suites of Jest's last
    ``Test Suites:`` line, None without one (Jest stopped before its end). None when the output has
    neither a failed suite nor a count of them: not a Jest run, or one with no failed suite."""
    roots = []
    if root is not None:
        roots = list(dict.fromkeys(str(p).rstrip('/') + '/'
                                   for p in (root, Path(root).resolve())))
    suites, reported = {}, None
    for raw in (output or '').splitlines():
        line = _ANSI.sub('', raw).rstrip()
        if match := _JEST_SUITES.match(line):
            counted = _JEST_SUITES_FAILED.search(match.group(1))
            reported = int(counted.group(1)) if counted else 0
            continue
        if _JEST_FILE.match(line) and (name := _suite_path(raw, roots, root)):
            suites.setdefault(name, None)
    if not suites and not reported:
        return None
    return {'suites': list(suites), 'reported': reported}


def _without_project(raw):
    """``raw``, a ``FAIL`` line of Jest in colour, without colour codes and without the text in
    reverse video other than the label ``FAIL``: the project name (``printDisplayName``)."""
    kept, segment, inverse = [], [], False
    for piece in _ANSI_SPLIT.split(raw):
        if not _ANSI.fullmatch(piece):
            (segment if inverse else kept).append(piece)
            continue
        if not piece.endswith('m'):
            continue
        for code in piece[2:-1].split(';'):
            if code == '7':
                inverse = True
            elif code in ('', '0', '27') and inverse:
                inverse = False
                if ''.join(segment).strip() == 'FAIL':
                    kept += segment
                segment = []
    if ''.join(segment).strip() == 'FAIL':
        kept += segment
    return ''.join(kept)


def _suite_path(raw, roots, root):
    """The path of the suite of ``raw``, a ``FAIL`` line of Jest (``failed_suites``), spaces
    included, without the details of the reporter, relative to the repository when it starts
    with one of ``roots`` or with ``./``; '' when it names none. The project name, when Jest
    prints one before the path, is left out: in colour by its reverse video
    (``_without_project``); without colour the path is the longest end of the line that is a
    file of ``root``, else the end from the first word that holds a ``/``, else the last word."""
    coloured = bool(_ANSI.search(raw))
    text = _without_project(raw) if coloured else raw
    rest = _JEST_LABEL.sub('', _JEST_DETAILS.sub('', text.rstrip())).strip()
    for prefix in roots:
        at = rest.find(prefix)
        if at == 0 or (at > 0 and rest[at - 1] == ' '):
            return rest[at + len(prefix):]
    if not coloured and rest:
        words = rest.split(' ')
        ends = [' '.join(words[i:]) for i in range(len(words)) if words[i]]
        # ``os.path.isfile`` and not ``Path.is_file``: a candidate it cannot stat, one too long
        # with the project name before the path for one, is no file, where ``Path.is_file`` of
        # Python 3.11 and 3.12 raises ``ENAMETOOLONG`` up to ``Workspace.run_tests``.
        rest = (next((end for end in ends if root is not None and not end.startswith('/')
                      and os.path.isfile(os.path.join(root, end))), None)
                or next((end for end in ends if '/' in end.split(' ', 1)[0]), ends[-1]))
    return rest[2:] if rest.startswith('./') else rest


def suites_fields(found):
    """The fields of a ``verification`` for ``found``, the failed suites of ``failed_suites``
    (#1201): ``failed_suites``, those ``generated.capped`` keeps, ``failed_suites_omitted``, how
    many it left out, when any, ``failed_suites_reported``, Jest's count, when there is one, and
    ``failed_suites_completeness``: ``SUITES_COMPLETE`` only when nothing is left out and the
    suites are as many as Jest's count, ``SUITES_UNVERIFIABLE`` without a count and with nothing
    left out, ``SUITES_INCOMPLETE`` otherwise. ``{}`` without ``found``."""
    if not found:
        return {}
    suites, reported = list(found.get('suites') or []), found.get('reported')
    kept = capped(suites)
    fields = {'failed_suites': kept}
    if len(kept) < len(suites):
        fields['failed_suites_omitted'] = len(suites) - len(kept)
    if reported is not None:
        fields['failed_suites_reported'] = reported
    fields['failed_suites_completeness'] = (
        SUITES_INCOMPLETE if len(kept) < len(suites)
        else SUITES_UNVERIFIABLE if reported is None
        else SUITES_COMPLETE if reported == len(suites) else SUITES_INCOMPLETE)
    return fields


def case_modules(cases):
    """The test modules (``test_x.py``) of the failed tests ``cases`` (``failed_cases``), sorted,
    or None when one of them belongs to no module of ``tests/``: its id does not start with
    ``test_<name>.``."""
    modules = set()
    for case in cases:
        test_id = case.split(' ', 1)[0]
        module = test_id.split('.', 1)[0] if '.' in test_id else ''
        if not _MODULE.fullmatch(module):
            return None
        modules.add(f'{module}.py')
    return sorted(modules)


def _prefixes(stem, source_prefixes):
    """The name prefixes of the test modules of a source module named ``stem``: ``test_<stem>``,
    and for ``<prefix><name>``, with ``<prefix>`` one of ``source_prefixes``, also
    ``test_<name>``."""
    prefixes = [f'test_{stem}']
    for prefix in source_prefixes:
        if stem.startswith(prefix) and len(stem) > len(prefix):
            prefixes.append(f'test_{stem[len(prefix):]}')
    return prefixes


def select_modules(changed, modules, tests):
    """The names among ``modules`` (the ``tests/test_*.py`` files of the worktree) that the
    changed paths ``changed`` make pertinent with the strategy of ``tests`` (``Tests``), sorted.
    With ``python-unittest-modules``:

    - a changed or added ``tests/test_*.py`` that still exists;
    - for every other changed ``X.py`` (or ``pkg/X.py``), the modules ``test_X*.py``, and for
      ``<prefix><name>.py``, with ``<prefix>`` one of ``source_prefixes``, also
      ``test_<name>*.py``;
    - for any file under a directory of ``dir_modules``, the modules whose name starts with
      its prefix.

    Without a strategy nothing can tell which modules are pertinent: ValueError. The
    configuration makes ``changed`` ``full`` then, and turns ``ci_rerun_unrelated`` off."""
    if tests.selection != UNITTEST_MODULES:
        raise ValueError(f'no test selection strategy {tests.selection!r}')
    available = set(modules)
    chosen = set()
    for path in changed:
        name = path.rsplit('/', 1)[-1]
        for directory, prefix in tests.dir_modules:
            if path.startswith(directory):
                chosen.update(m for m in available if m.startswith(prefix))
        if path == f'tests/{name}' and name.startswith('test_') and name.endswith('.py'):
            if name in available:
                chosen.add(name)
            continue
        stem = name[:-len('.py')] if name.endswith('.py') else ''
        if stem:
            prefixes = _prefixes(stem, tests.source_prefixes)
            chosen.update(m for m in available if m.startswith(tuple(prefixes)))
    return sorted(chosen)


def parallel_runner(path, tests):
    """Whether ``module_command`` may run the modules of the worktree ``path`` with
    ``RUN_TESTS_RUNNER`` (#1182): the project declares the ``run-tests`` format of its CI logs
    (``tests``, ``Tests``), what that runner prints, and the worktree has a runner with the line
    ``RUN_TESTS_MODULES``, its declaration that it accepts module names. A project without
    either, or with a runner that does not declare it (such as the one before #1182, which
    refuses the names), keeps the serial command."""
    if tests.ci_log_format != RUN_TESTS_LOG:
        return False
    try:
        source = (Path(path) / RUN_TESTS_RUNNER).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return False
    return any(line.strip() == RUN_TESTS_MODULES for line in source.splitlines())


def module_command(modules, parallel=False):
    """One shell command running ``modules``. With ``parallel`` (``parallel_runner``) and more
    than one module, ``RUN_TESTS_RUNNER`` runs them all in parallel processes, as the whole
    suite (#1182), and ends its output with each failed module under a ``FAILED MODULE`` line.
    Otherwise, as a single module always, one at a time, stopping at the first that fails, so
    that its output ends the tail the implementer gets back."""
    if parallel and len(modules) > 1:
        return f'python3 {RUN_TESTS_RUNNER} ' + ' '.join(shlex.quote(m) for m in modules)
    return ' && '.join(f'python3 -m unittest discover -s tests -p {shlex.quote(m)}'
                       for m in modules)


def free_jobs(cpus, load_per_cpu):
    """The workers of the parallel runner (#1200): the CPUs the dispatcher may run on (``cpus``,
    ``testcost.cpus``) less the one-minute load measured right before the start
    (``load_per_cpu``, ``testcost.load_per_cpu``, per CPU), rounded down, never more than
    ``cpus`` nor less than 1. Without ``cpus``, 1; without the load, ``cpus``."""
    if not cpus:
        return 1
    busy = load_per_cpu * cpus if isinstance(load_per_cpu, (int, float)) else 0
    return max(1, min(cpus, int(cpus - busy)))


def runner_command(command, jobs):
    """``command`` with ``-j jobs`` when it is the parallel runner alone (#1200):
    ``python3 scripts/run-tests.py``, as ``test_cmd`` or ``module_command`` give it, followed
    only by names of test modules. None for any other command (an option of its own, a shell
    operator, another program): devloop does not govern its processes, and it runs in the
    ``Slot``. Whether the worktree has a runner that accepts the names is ``parallel_runner``'s."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if words[:2] != ['python3', RUN_TESTS_RUNNER] or not all(
            word.endswith('.py') and _MODULE.fullmatch(word[:-len('.py')])
            for word in words[2:]):
        return None
    return ' '.join(['python3', RUN_TESTS_RUNNER, '-j', str(int(jobs)),
                     *(shlex.quote(word) for word in words[2:])])


@dataclass(frozen=True)
class Waited:
    """How long a request waited for the ``Slot`` (#1200): ``seconds``, and ``expired``, how
    many of its waits reached their limit, each leaving the verification pending until the
    next one, in the same action."""
    seconds: float = 0.0
    expired: int = 0


class Slot:
    """The one local verification at a time of a dispatcher (#1200) for the commands whose
    processes devloop does not govern (``runner_command`` None): its threads, those of the
    parallel actions, take it in the order they ask for it (``request``, a place at the end of
    the queue), and the release of the holder gives it to the first one waiting, whatever the
    load of the host. ``wait`` is one wait of a request, of at most ``limit`` seconds from its
    start, an absolute end that no wake-up moves, or until its ``cancel`` is set: at its end the
    caller examines the request again, and the request keeps its place for the next wait until
    it holds the slot or ``leave`` takes it out of the queue, so that it still gets the slot
    under a persistent load."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._ready = threading.Condition()
        self._queue = deque()
        self._held = False

    def request(self):
        """A place at the end of the queue: the ticket of ``wait`` and ``leave``."""
        ticket = object()
        with self._ready:
            self._queue.append(ticket)
        return ticket

    def wait(self, ticket, limit, cancel=None, poll=1.0):
        """One wait of ``ticket`` for the slot: True once it holds it, which ``release`` gives
        back; False at the end of ``limit`` seconds, or as soon as ``cancel`` (a
        ``threading.Event``, looked at every ``poll`` seconds and right before the slot is
        given, even when a release made it free before the wake-up) is set, the ticket still in
        its place."""
        with self._ready:
            if ticket not in self._queue:
                raise ValueError('the request is not in the queue of the slot')
            until = self._clock() + limit
            while True:
                if cancel is not None and cancel.is_set():
                    return False
                if not self._held and self._queue[0] is ticket:
                    break
                left = until - self._clock()
                if left <= 0:
                    return False
                self._ready.wait(left if cancel is None else min(left, poll))
            self._queue.popleft()
            self._held = True
            return True

    def leave(self, ticket):
        """Take ``ticket`` out of the queue, its wait cancelled or ended by an error: the next
        request goes on. Nothing for a ticket no longer queued."""
        with self._ready:
            if ticket in self._queue:
                self._queue.remove(ticket)
                self._ready.notify_all()

    def release(self):
        with self._ready:
            self._held = False
            self._ready.notify_all()

    def busy(self):
        """Whether a request holds the slot or waits for it now."""
        with self._ready:
            return self._held or bool(self._queue)


def case_commands(cases):
    """The shell commands that run again only the failed tests ``cases`` (``failed_cases``), one
    per test module, sorted (#598): each runs on its own, with its own time limit. Each test is
    selected with ``-k`` by a pattern that ends with its id, so that ``test_a`` does not select
    ``test_ab`` too; a subtest runs its whole test. A failed fixture has no test of its own: one
    of a class (``setUpClass``, ``tearDownClass``) runs every test of its class, one of a module
    (``setUpModule``, ``tearDownModule``) the whole module. ``cases`` belong to test modules
    (``case_modules``)."""
    ids = {}
    for case in cases:
        test_id = case.split(' ', 1)[0]
        module = test_id.split('.', 1)[0]
        owner, name = test_id.rsplit('.', 1)
        selected = ids.setdefault(f'{module}.py', {})
        if name in _MODULE_FIXTURES and owner == module:
            selected[None] = None  # the whole module
        elif name in _CLASS_FIXTURES and owner != module:
            selected[f'{owner}.*'] = None
        else:
            selected[test_id] = None
    commands = []
    for module in sorted(ids):
        command = f'python3 -m unittest discover -s tests -p {shlex.quote(module)}'
        if None not in ids[module]:
            command += ''.join(f' -k {shlex.quote("*" + i)}' for i in ids[module])
        commands.append(command)
    return commands


# The measures of a ``verification`` that are a warning of cost by themselves (#863): a run with
# one of them, or with ``oom_kills`` above 0, is never reused.
_COST_SIGNS = ('timeout', 'signal', 'child_signal', 'shell_signal')


def environment_print(facts):
    """The fingerprint of what decides the outcome of a local run besides the tree tested (#863):
    the SHA-256 of ``facts`` (the mode of ``local_tests``, ``test_cmd``, ``[tests]``,
    ``[prepare]``, the time limit, the environment of the command and who runs it), as
    canonical JSON. Only the digest is recorded, never a value of the environment."""
    data = json.dumps(facts, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def command_print(command):
    """The SHA-256 of ``command`` as it runs (#863). The ``command`` of a ``verification`` is a
    free text, published redacted (``redact.TEXT_FIELDS``): a path of the host in it becomes the
    name of its parameter, so the text recorded is never compared. This digest is."""
    return hashlib.sha256(command.encode('utf-8')).hexdigest()


def clean_pass(record):
    """Whether ``record``, a ``verification``, is a ``pass`` that may be reused (#863): its tree
    after is the one before, the tests changed no file, it is not the retry alone of failed
    tests (#598), and it had no warning of cost (#761): no threshold of ``[test_cost]``
    exceeded (``cost_warnings``), no timeout, no signal, no OOM kill."""
    measures = record.get('measures') if isinstance(record.get('measures'), dict) else {}
    ooms = measures.get('oom_kills')
    return (record.get('outcome') == 'pass' and bool(record.get('tree_before'))
            and record.get('tree_before') == record.get('tree_after')
            and 'retried' not in record and not record.get('changed_by_tests')
            and not record.get('cost_warnings')
            and not any(measures.get(key) for key in _COST_SIGNS)
            and not (isinstance(ooms, int) and ooms > 0))


def reusable(found, tree, command, environment, version):
    """``(comment id, record)`` of the verification of ``found`` (``ledger.entries`` of one issue
    or PR) that the run of ``command`` on ``tree`` may reuse instead of running (#863), or None.
    The candidates are the runs, never a reuse itself, with that tree before, that command (its
    digest, ``command_print``, never the text recorded, which is redacted), the fingerprint ``environment`` (``environment_print``) and the version ``version`` of devloop;
    the latest of them is reused only when it is a clean ``pass`` (``clean_pass``): a later
    ``fail`` on the same tree runs the tests again. Without a tree, a fingerprint or a version,
    None."""
    if not (tree and environment and version):
        return None
    digest = command_print(command)
    same = [(cid, r) for cid, r in found
            if r.get('type') == 'verification' and r.get('kind') != 'prepare'
            and not r.get('reused') and r.get('tree_before') == tree
            and r.get('command_print') == digest and r.get('environment') == environment
            and r.get('devloop') == version]
    if not same or not clean_pass(same[-1][1]):
        return None
    return same[-1]
