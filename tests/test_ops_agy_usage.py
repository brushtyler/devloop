"""The offline reader of the quota of agy from its ``/usage`` screen (ADR 0010, Q10-8, #1142).

``ops/host/agy-usage.py`` opens agy in a virtual terminal, sends ``/usage``, reads the screen
within a time limit and records, with ``devloop.quota.Store``, only the percentages, the resets
and the time of the reading of the two groups of agy. These tests drive it against a simulated
agy (``tests/fixtures/fake_agy_usage.py``, which draws its screen in the terminal) and read its
parser on synthetic screens built from the fields of ADR 0010, section 2: a valid reading, a
screen not recognised, a group or a window missing, the time limit exceeded, the CLI absent, and
a reading too old for devloop. devloop counts those readings only with ``[quota] agy_reader``,
off by default. The comparison with the real screen is the trial on the host of #1106, in
``ops/host/migrate.md`` (#1198): the simulated agy writes a cache in the directory of its CLI
during ``/usage``, as a newer agy did, and with its ``HOME`` in a temporary space the
operational home of the agent user stays admissible for the next turn, with the admission
check unchanged.
"""
import contextlib
import dataclasses
import fcntl
import importlib.util
import io
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from devloop import agentuser, config, grade, quota, unavailability
from devloop.config import RunPolicy
from devloop.dispatcher import Dispatcher
from devloop.quota import AGY_GROUPS, Alerts, Store, Thresholds, findings
from helpers import devloop_project
from helpers.ops import OPS, ROOT
from test_devloop import CFG, FakeRunner, FakeWS
from test_devloop_agy_usage import BLOCKS_EXPECTED
from test_devloop_agent_user import LocalUser, cli_dirs
from test_devloop_fallback_memory import Clock
from test_devloop_grade_scale import lite, with_scale
from test_devloop_ledger import LedgerGH

SCRIPT = OPS / 'host/agy-usage.py'
SPEC = importlib.util.spec_from_file_location('agy_usage', SCRIPT)
reader = importlib.util.module_from_spec(SPEC)
# No byte code beside it: test_ops_files reads every file under ops/ as text.
_DONT_WRITE, sys.dont_write_bytecode = sys.dont_write_bytecode, True
try:
    SPEC.loader.exec_module(reader)
finally:
    sys.dont_write_bytecode = _DONT_WRITE
FAKE = ROOT / 'tests/fixtures/fake_agy_usage.py'
FAKE_TWO_PROMPTS = '› Resume the last session'  # TWO_PROMPTS of the simulated agy
NOW = 1_800_000_000  # 2027-01-15T08:00:00Z
HOUR = 3600
iso = unavailability.iso
CFG_DATA = devloop_project.data()

# A synthetic screen of /usage, with the fields of ADR 0010, section 2: per group, its models, and
# for each limit the percentage left and the time to the reset.
SCREEN = """\
Antigravity CLI
Signed in as someone@example.com
> /usage

Usage
╭──────────────────────────────────────────────╮
│ Gemini                                       │
│   Models: Neon, Carbon, Hydrogen             │
│   Weekly limit    72% remaining   Resets in 3d 4h      │
│   5-hour limit    40% remaining   Resets in 2h 15m     │
╰──────────────────────────────────────────────╯
╭──────────────────────────────────────────────╮
│ Claude and GPT                               │
│   Models: Claude Opus, Claude Sonnet         │
│   Weekly limit    90.5% remaining   Resets in 6 days   │
│   5-hour limit    100% remaining    Resets in 4 hours, 59 minutes │
╰──────────────────────────────────────────────╯
~/project   gemini-4-neon   (95% context left)
"""
EXPECTED = {
    'agy-gemini': {'read_at': iso(NOW), 'windows': {
        'seven_day': {'used_percent': 28.0, 'resets_at': iso(NOW + 3 * 86400 + 4 * HOUR)},
        'five_hour': {'used_percent': 60.0, 'resets_at': iso(NOW + 2 * HOUR + 15 * 60)}}},
    'agy-claude-gpt': {'read_at': iso(NOW), 'windows': {
        'seven_day': {'used_percent': 9.5, 'resets_at': iso(NOW + 6 * 86400)},
        'five_hour': {'used_percent': 0.0, 'resets_at': iso(NOW + 4 * HOUR + 59 * 60)}}},
}


def failure_category(reason):
    """The category of a failed reading (``quota.FAILURES``, #1239) whose message has
    ``reason``: a result absent, an input of agy, or else a format not recognised."""
    if reason in ('tempo massimo superato', 'agy è uscita prima della lettura',
                  'la CLI di agy non si trova'):
        return quota.FAILED_ABSENT
    if "l'input di agy" in reason or 'limiti riconosciuti' in reason:
        return quota.FAILED_INPUT
    return quota.FAILED_FORMAT


def screen_with(old, new):
    assert old in SCREEN, old
    return SCREEN.replace(old, new)


class ParserTests(unittest.TestCase):
    """``parse``: the two groups with their two limits, or nothing."""

    def test_a_valid_screen_gives_the_two_groups_in_the_shared_format(self):
        readings = reader.parse(SCREEN, NOW)
        self.assertEqual(readings, EXPECTED)
        for group, reading in readings.items():
            self.assertEqual(quota.normalize_entry(reading), reading, group)
        self.assertEqual(tuple(readings), AGY_GROUPS)

    def test_the_variants_of_the_labels_and_of_the_durations(self):
        text = (screen_with('Claude and GPT  ', 'Claude & GPT    ')
                .replace('Weekly limit    72%', '7-day quota:   72%')
                .replace('Resets in 2h 15m', 'resets in 2 hrs, 15 mins'))
        self.assertEqual(reader.parse(text, NOW), EXPECTED)

    def test_a_screen_not_recognised_is_refused_whole(self):
        refused = {
            'the percentage used, not left': screen_with('72% remaining', '28% used'),
            'the percentage on another line': screen_with(
                '72% remaining   Resets in 3d 4h', '\n│   72% remaining   Resets in 3d 4h'),
            'a percentage above 100': screen_with('40% remaining', '140% remaining'),
            'a percentage below 0': screen_with('72% remaining', '-5% remaining'),
            'a percentage below 0 within 100': screen_with('72% remaining', '-72% remaining'),
            'a percentage below 0 after a dash': screen_with('72% remaining', '- -5% remaining'),
            'a percentage below 0 with the minus sign': screen_with('72% remaining',
                                                                    '−5% remaining'),
            'a reset that is not a duration': screen_with('Resets in 2h 15m', 'Resets in soon'),
            'a unit repeated': screen_with('Resets in 3d 4h', 'Resets in 3d 4d'),
            'a limit outside a group': 'Weekly limit  72% remaining  Resets in 3d\n' + SCREEN,
            'a group twice': SCREEN + '│ Gemini │\n',
            'a limit twice': screen_with('│   5-hour limit    40%', '│   Weekly limit    40%'),
            'another screen': 'Antigravity CLI\n> /usage\nUnknown command: /usage\n',
            'an empty screen': '',
        }
        for case, text in refused.items():
            with self.subTest(case=case), self.assertRaises(reader.Unrecognized):
                reader.parse(text, NOW)

    def test_a_group_or_a_window_missing_is_refused_whole(self):
        head, gemini, claude_gpt = SCREEN.split('╭', 2)
        cases = {
            'no group Claude and GPT': f'{head}╭{gemini}',
            'no group Gemini': f'{head}╭{claude_gpt}',
            'no five-hour window': screen_with(
                '│   5-hour limit    40% remaining   Resets in 2h 15m     │\n', ''),
            'no weekly window': screen_with(
                '│   Weekly limit    90.5% remaining   Resets in 6 days   │\n', ''),
        }
        for case, text in cases.items():
            with self.subTest(case=case), self.assertRaisesRegex(reader.Unrecognized, 'manca'):
                reader.parse(text, NOW)


class ScreenTests(unittest.TestCase):
    """``Screen``: what stays on the screen after the control sequences of a full-screen CLI."""

    def test_cursor_erase_and_sequences_split_across_reads(self):
        screen = reader.Screen(rows=4, cols=20)
        for chunk in (b'\x1b[?1049hjunk\x1b[2J\x1b[H\x1b[1mHello\x1b[0m', b'\x1b[3;5Hab',
                      b'\x1b', b'[2;1Hxyz\x1b[2D\x1b[K', b'\x1b]0;title\x07',
                      'café'.encode()[:4], 'café'.encode()[4:],
                      b'\x1b[4;1H12345\x1b[4;2H\x1b[2P\x1b[1G\x1b[1@'):
            screen.feed(chunk)
        self.assertEqual(screen.text().splitlines(), ['Hello', 'xcafé', '    ab', ' 145'])

    def test_lines_scroll_and_wrap(self):
        screen = reader.Screen(rows=3, cols=4)
        screen.feed(b'one\r\ntwo\r\nthree')
        self.assertEqual(screen.text(), 'two\nthre\ne')


class InputTests(unittest.TestCase):
    """The input row of agy: found by its structure, its text kept whole, and ``/usage`` sent
    only when it is the one change of the row; the whole input area, read between the limits
    of a box or of two horizontal rules, ambiguous without them."""

    BOX = '│ >' + ' ' * 40 + '│'

    def test_the_text_of_the_input_is_kept_whole(self):
        for line, typed in (('> ', ''), ('❯', ''), ('> |||', '|||'), ('> /usage|||', '/usage|||'),
                            ('  > a | b', 'a | b'), (self.BOX, ''),
                            ('│ > |||' + ' ' * 37 + '│', '|||'),
                            ('│ > /usage│' + ' ' * 33 + '│', '/usage│'),
                            ('│ > ' + ' ' * 39 + '│', '')):
            with self.subTest(line=line):
                self.assertEqual(reader._input(f'Antigravity CLI\n\n{line}\nfooter')[:2],
                                 (2, typed))

    def test_no_input_row_or_more_than_one_is_ambiguous(self):
        for text in ('Antigravity CLI\n', '> \n> \n', '╭─> \n', '>a\n'):
            with self.subTest(text=text), self.assertRaises(reader.Problem):
                reader._input(text)

    def test_usage_is_sent_only_when_it_is_the_one_change_of_the_row(self):
        for before in ('> ', self.BOX):
            row, typed, column = reader._input(f'top\n{before}\n')
            self.assertEqual((row, typed), (1, ''))
            after = before[:column] + ' /usage' + before[column + 7:]
            self.assertTrue(reader._only_typed(f'top\n{before}\n', f'top\n{after}\n', row,
                                               column, '/usage'), before)
        moved = ('> /usage|||', '> /usage x', '│ > /usage' + ' ' * 34 + '│', '│ > /usage')
        for after in moved:
            with self.subTest(after=after):
                self.assertFalse(reader._only_typed(f'top\n{self.BOX}\n', f'top\n{after}\n', 1,
                                                    3, '/usage'))

    def area(self, *rows):
        text = '\n'.join(('top',) + rows + ('footer',))
        row, _, column = reader._input(text)
        return reader._area(text, row, column)

    TOP, BOTTOM = '╭' + '─' * 42 + '╮', '╰' + '─' * 42 + '╯'

    def boxed(self, text):
        return '│' + text.ljust(42) + '│'

    def test_the_whole_area_of_the_input_is_read_between_its_limits(self):
        top, bottom = self.TOP, self.BOTTOM
        self.assertEqual(self.area(top, self.BOX, bottom), ((1, 3, 0, 43), '', ''))
        self.assertEqual(self.area(top, self.boxed(' > /usage'), bottom),
                         ((1, 3, 0, 43), '/usage', ''))
        # The continuation rows of the box, above and below the input row, are in the area.
        draft = self.boxed('   Explain this code')
        self.assertEqual(self.area(top, self.BOX, draft, bottom),
                         ((1, 4, 0, 43), '', 'Explain this code'))
        self.assertEqual(self.area(top, draft, self.BOX, self.boxed(''), bottom),
                         ((1, 5, 0, 43), '', 'Explain this code'))
        # Without a box, the whole rows between two horizontal rules.
        self.assertEqual(self.area('─' * 40, '> ', '─' * 40), ((1, 3, -1, 41), '', ''))
        self.assertEqual(self.area('─' * 40, '> ', 'Explain this code', '', '─' * 40)[1:],
                         ('', 'Explain this code'))
        # A cell that is not a space is text, even a space of another kind.
        self.assertEqual(self.area(top, self.boxed(' > ' + chr(0xa0)), bottom)[1], chr(0xa0))

    def test_an_area_without_recognised_limits_is_ambiguous(self):
        top, bottom = self.TOP, self.BOTTOM
        for rows in (('> ',), ('> ', 'Explain this code'), ('─' * 40, '> '), ('> ', '─' * 40),
                     ('─' * 40, '> ', '─ title ─'),
                     (top, '│ >', bottom), (top, self.BOX), (self.BOX, bottom),
                     (top, self.BOX, '│   Explain this code', bottom),
                     ('╭' + '─' * 30 + '╮', self.BOX, bottom),
                     ('╭─ Input ' + '─' * 34 + '╮', self.BOX, bottom),
                     (bottom, self.BOX, bottom)):
            with self.subTest(rows=rows), self.assertRaises(reader.Problem):
                self.area(*rows)


class ReaderCase(unittest.TestCase):
    """The reader against the simulated agy, in a virtual terminal."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.state = self.tmp / 'state'
        self.state.mkdir()
        self.log = self.tmp / 'typed.log'
        # The runtime state of the CLI, in a temporary space (#1198): what agy writes there.
        self.runtime = self.tmp / 'runtime'
        self.runtime.mkdir()

    def agy(self, mode, home=None):
        """A command that starts the simulated agy in ``mode``, as the wrapper of the procedure
        of ``ops/host/migrate.md`` (#1198) starts the real one: in ``home``, by default the
        temporary one, which is also its ``HOME``."""
        home = home or self.runtime
        path = self.tmp / f'agy-{mode}'
        path.write_text(f'#!/bin/sh\ncd "{home}" || exit 1\nHOME="{home}" exec '
                        f'"{sys.executable}" "{FAKE}" {mode} "{self.log}"\n')
        path.chmod(0o755)
        return str(path)

    def run_reader(self, mode=None, timeout=20, agy=None, command='/usage', **kw):
        argv = [sys.executable, str(SCRIPT), '--state-dir', str(self.state), '--command', command,
                '--agy', agy or self.agy(mode), '--timeout', str(timeout), '--settle', '0.4']
        return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, **kw)

    def finish(self, proc):
        out, err = proc.communicate(timeout=60)
        return proc.returncode, out, err

    def typed(self):
        return self.log.read_bytes() if self.log.exists() else b''

    def assert_nothing_recorded(self, code, err, reason):
        """No reading recorded, and the failed reading recorded for the two groups (#1239),
        with the category of ``reason``, its time and its message, never the screen."""
        self.assertEqual(code, 1)
        self.assertIn(reason, err)
        self.assertIn('nessuna lettura registrata', err)
        self.assertNotIn('example.com', err)  # never the text of the screen
        store = Store(self.state)
        self.assertEqual(store.groups(), {})
        category = failure_category(reason)
        self.assertIn(f'agy-usage: {category} alle ', err)
        self.assertIn('esito registrato nello stato', err)
        failures = store.failures()
        self.assertEqual(sorted(failures), sorted(AGY_GROUPS))
        for failure in failures.values():
            self.assertEqual(failure['reason'], category)
            self.assertIn(reason, failure['message'])
            self.assertIsNotNone(unavailability.parse_iso(failure['at']))
        text = (self.state / quota.FILE).read_text(encoding='utf-8')
        for absent in ('example.com', 'someone', 'Neon', 'Opus', 'Gemini', 'GEMINI'):
            self.assertNotIn(absent, text)
        self.assertNotIn(b'PROMPT', self.typed())


class ReaderTests(ReaderCase):
    def test_a_valid_reading_is_recorded_with_only_percentages_resets_and_time(self):
        before = int(time.time())
        code, out, err = self.finish(self.run_reader('valid'))
        self.assertEqual(code, 0, err)
        self.assertIn('agy-gemini: lettura delle', out)
        # Only /usage and Enter were typed: no prompt to the model.
        self.assertEqual(self.typed(), b'/usage\r')
        groups = Store(self.state).groups()
        self.assertEqual(sorted(groups), sorted(AGY_GROUPS))
        read_at = unavailability.parse_iso(groups['agy-gemini']['read_at'])
        self.assertTrue(before <= read_at <= time.time() + 1)
        seven = groups['agy-gemini']['windows']['seven_day']
        self.assertEqual(seven['used_percent'], 28.0)
        self.assertEqual(unavailability.parse_iso(seven['resets_at']) - read_at,
                         3 * 86400 + 4 * HOUR)
        self.assertEqual(groups['agy-claude-gpt']['windows']['five_hour']['used_percent'], 0.0)
        # Nothing of the account, of the models or of the screen in the recorded reading.
        text = (self.state / quota.FILE).read_text(encoding='utf-8')
        for absent in ('example.com', 'someone', 'Neon', 'Opus', 'Gemini', 'project'):
            self.assertNotIn(absent, text)
        data = json.loads(text)
        for group in data['groups'].values():
            self.assertEqual(set(group), {'read_at', 'windows'})
            for window in group['windows'].values():
                self.assertEqual(set(window), {'used_percent', 'resets_at'})
        # Written atomically, under the lock of Store: no temporary file left.
        self.assertEqual(sorted(p.name for p in self.state.iterdir()),
                         [quota.FILE, quota.LOCK])

    def test_the_reading_waits_for_the_lock_of_store(self):
        lock = self.state / quota.LOCK
        with open(lock, 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            proc = self.run_reader('valid')
            deadline = time.monotonic() + 20
            while self.typed() != b'/usage\r' and time.monotonic() < deadline:
                time.sleep(0.1)
            time.sleep(1.5)  # the screen read and parsed: the record waits for the lock
            self.assertIsNone(proc.poll())
            self.assertFalse((self.state / quota.FILE).exists())
        code, _, err = self.finish(proc)
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(Store(self.state).groups()), sorted(AGY_GROUPS))

    def test_a_newer_reading_already_recorded_stays(self):
        newer = {'read_at': iso(time.time() + 10 * HOUR),
                 'windows': {'seven_day': {'used_percent': 50.0}}}
        Store(self.state).record('agy-gemini', newer)
        code, _, err = self.finish(self.run_reader('valid'))
        self.assertEqual(code, 0, err)
        self.assertEqual(Store(self.state).get('agy-gemini'), newer)

    def test_a_screen_not_recognised_records_nothing(self):
        code, _, err = self.finish(self.run_reader('used'))
        self.assert_nothing_recorded(code, err, 'non è un limite riconosciuto')
        self.assertEqual(self.typed(), b'/usage\r')

    def test_a_percentage_below_0_records_nothing(self):
        code, _, err = self.finish(self.run_reader('negative'))
        self.assert_nothing_recorded(code, err, 'non è un limite riconosciuto')
        self.assertEqual(self.typed(), b'/usage\r')

    def test_a_draft_in_the_input_types_nothing(self):
        code, _, err = self.finish(self.run_reader('draft'))
        self.assert_nothing_recorded(code, err, "l'input di agy non è vuoto")
        self.assertEqual(self.typed(), b'')

    def test_a_draft_shown_only_once_typed_sends_no_enter(self):
        code, _, err = self.finish(self.run_reader('hidden-draft'))
        self.assert_nothing_recorded(code, err, "l'input di agy non mostra solo /usage")
        self.assertEqual(self.typed(), b'/usage')

    def test_a_draft_of_frame_characters_before_the_cursor_types_nothing(self):
        code, _, err = self.finish(self.run_reader('frame-draft'))
        self.assert_nothing_recorded(code, err, "l'input di agy non è vuoto")
        self.assertEqual(self.typed(), b'')

    def test_a_hidden_draft_of_frame_characters_after_the_cursor_sends_no_enter(self):
        code, _, err = self.finish(self.run_reader('hidden-frame-draft'))
        self.assert_nothing_recorded(code, err, "l'input di agy non mostra solo /usage")
        self.assertEqual(self.typed(), b'/usage')

    def test_a_draft_on_another_line_of_the_input_types_nothing(self):
        code, _, err = self.finish(self.run_reader('lines-draft'))
        self.assert_nothing_recorded(code, err, "l'input di agy non è vuoto")
        self.assertEqual(self.typed(), b'')

    def test_a_draft_on_another_line_shown_only_once_typed_sends_no_enter(self):
        code, _, err = self.finish(self.run_reader('hidden-lines-draft'))
        self.assert_nothing_recorded(code, err, "l'input di agy non mostra solo /usage")
        self.assertEqual(self.typed(), b'/usage')

    def test_an_input_without_limits_types_nothing(self):
        code, _, err = self.finish(self.run_reader('unframed'))
        self.assert_nothing_recorded(code, err, 'non ha limiti riconosciuti')
        self.assertEqual(self.typed(), b'')

    def test_a_descendant_that_ignores_sigterm_is_stopped_too(self):
        child = Path(f'{self.log}.child')
        heartbeat = Path(f'{self.log}.heartbeat')
        self.addCleanup(self.kill_left, child)
        code, _, err = self.finish(self.run_reader('stubborn-child'))
        self.assertEqual(code, 0, err)
        self.assertTrue(child.exists())
        size = heartbeat.stat().st_size
        time.sleep(0.5)
        self.assertEqual(heartbeat.stat().st_size, size)
        # Gone, or a zombie that its new parent has still to reap: never running.
        self.assertIn(self.state_of(child), ('', 'Z'))

    @staticmethod
    def state_of(child):
        """The state of the child of ``stubborn-child`` in ``/proc``, empty once it is gone."""
        stat = Path(f'/proc/{child.read_text()}/stat')
        return stat.read_text().rsplit(')', 1)[1].split()[0] if stat.exists() else ''

    @staticmethod
    def kill_left(child):
        """Kills the child of ``stubborn-child`` if the reader left it alive: it never exits
        on its own, so it is alive exactly when its ``/proc`` entry is there and not a
        zombie."""
        if child.exists() and ReaderTests.state_of(child) not in ('', 'Z'):
            os.kill(int(child.read_text()), signal.SIGKILL)

    def test_a_group_or_a_window_missing_records_nothing(self):
        for mode, reason in (('no-group', 'manca il gruppo agy-claude-gpt'),
                             ('no-window', 'manca il limite five_hour del gruppo agy-gemini')):
            with self.subTest(mode=mode):
                self.log.unlink(missing_ok=True)
                code, _, err = self.finish(self.run_reader(mode))
                self.assert_nothing_recorded(code, err, reason)

    def test_the_time_limit_exceeded_stops_agy_and_records_nothing(self):
        start = time.monotonic()
        code, _, err = self.finish(self.run_reader('slow', timeout=3))
        self.assertLess(time.monotonic() - start, 15)
        self.assert_nothing_recorded(code, err, 'tempo massimo superato')
        self.assertEqual(self.typed(), b'/usage\r')
        # The simulated agy is stopped: nothing still writes its log.
        size = self.log.stat().st_size
        time.sleep(0.5)
        self.assertEqual(self.log.stat().st_size, size)

    def test_agy_quitting_before_the_screen_records_nothing(self):
        code, _, err = self.finish(self.run_reader('exit'))
        self.assert_nothing_recorded(code, err, 'agy è uscita prima della lettura')

    def test_the_cli_absent_records_nothing(self):
        code, _, err = self.finish(self.run_reader(agy=str(self.tmp / 'missing-agy')))
        self.assert_nothing_recorded(code, err, 'la CLI di agy non si trova')
        self.assertEqual(self.typed(), b'')

    def test_a_failed_reading_keeps_the_latest_valid_one_and_counts_the_attempts(self):
        code, _, err = self.finish(self.run_reader('valid'))
        self.assertEqual(code, 0, err)
        valid = Store(self.state).groups()
        for attempts, (mode, category) in enumerate(
                (('used', 'format'), ('exit', 'absent'), ('draft', 'input')), start=1):
            with self.subTest(mode=mode):
                self.log.unlink(missing_ok=True)
                before = int(time.time())
                code, _, err = self.finish(self.run_reader(mode))
                self.assertEqual(code, 1)
                self.assertIn('esito registrato nello stato', err)
                store = Store(self.state)
                self.assertEqual(store.groups(), valid)  # a failed reading is never a value
                self.assertEqual(sorted(store.failures()), sorted(AGY_GROUPS))
                for failure in store.failures().values():
                    self.assertEqual((failure['reason'], failure['attempts']),
                                     (category, attempts))
                    at = unavailability.parse_iso(failure['at'])
                    self.assertTrue(before <= at <= time.time() + 1)
        # The first valid reading clears them.
        code, _, err = self.finish(self.run_reader('valid'))
        self.assertEqual(code, 0, err)
        self.assertEqual(Store(self.state).failures(), {})

    def test_a_wrong_argument_exits_with_2(self):
        for extra in (['--timeout', '0'], ['--state-dir', str(self.tmp / 'none')]):
            with self.subTest(extra=extra):
                done = subprocess.run([sys.executable, str(SCRIPT), '--state-dir',
                                       str(self.state), '--command', '/usage',
                                       '--agy', self.agy('valid'), *extra],
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn(extra[0], done.stderr)
                self.assertEqual(self.typed(), b'')

    def test_the_command_is_chosen_explicitly_among_the_supported_ones(self):
        self.assertEqual(reader.COMMANDS, ('/status', '/usage'))
        for extra in ([], ['--command', '/help'], ['--command', 'status'],
                      ['--command', '/status x']):
            with self.subTest(extra=extra):
                done = subprocess.run([sys.executable, str(SCRIPT), '--state-dir',
                                       str(self.state), '--agy', self.agy('valid'), *extra],
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn('--command', done.stderr)
                self.assertEqual(self.typed(), b'')
        with self.assertRaisesRegex(reader.Problem, 'non è fra quelli supportati'):
            reader.read(self.agy('valid'), '/help', 5, 0.4)
        self.assertEqual(self.typed(), b'')


class StateDirTests(unittest.TestCase):
    """A ``state_dir`` whose lock cannot be taken or whose file cannot be written (#1239): exit
    1, and the outcome only on stderr, with its category, its time and its message, without
    paths; no other store, no change of permissions."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def main(self, **outcome):
        err = io.StringIO()
        with (mock.patch.object(reader, 'read', **outcome), contextlib.redirect_stderr(err),
              contextlib.redirect_stdout(io.StringIO())):
            code = reader.main(['--state-dir', str(self.state), '--command', '/status'])
        return code, err.getvalue()

    def assert_only_on_stderr(self, code, err, category, error):
        self.assertEqual(code, 1)
        self.assertRegex(err, rf'^agy-usage: {category} alle '
                              r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ: ')
        self.assertIn('nessuna lettura registrata; esito non registrato: lo state_dir non si '
                      f'scrive ({error})', err)
        self.assertNotIn(str(self.state), err)
        self.assertNotIn('/', err.replace('/status', ''))  # no path at all
        self.assertFalse((self.state / quota.FILE).exists())

    def test_a_lock_that_cannot_be_taken(self):
        (self.state / quota.LOCK).mkdir()
        code, err = self.main(return_value=EXPECTED)
        self.assert_only_on_stderr(code, err, 'state_dir', 'IsADirectoryError')
        code, err = self.main(side_effect=reader.Problem('tempo massimo superato',
                                                         quota.FAILED_ABSENT))
        self.assert_only_on_stderr(code, err, 'absent', 'IsADirectoryError')
        self.assertIn('tempo massimo superato', err)

    def test_a_file_that_cannot_be_written(self):
        denied = PermissionError(13, 'Permission denied', str(self.state / quota.FILE))
        with mock.patch.object(quota.LockedState, '_replace', side_effect=denied):
            code, err = self.main(return_value=EXPECTED)
        self.assert_only_on_stderr(code, err, 'state_dir', 'PermissionError')
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), [quota.LOCK])


class StatusTests(ReaderCase):
    """The reader with ``--command /status``, against the simulated agy 1.6.6 and its block
    layout (#1224): the same checks of the input, and the four windows or nothing."""

    def test_the_four_windows_are_recorded_with_only_percentages_resets_and_time(self):
        before = int(time.time())
        code, out, err = self.finish(self.run_reader('valid', command='/status'))
        self.assertEqual(code, 0, err)
        self.assertEqual([line.split(':')[0] for line in out.splitlines()], list(AGY_GROUPS))
        # Only /status and Enter were typed: no prompt to the model.
        self.assertEqual(self.typed(), b'/status\r')
        groups = Store(self.state).groups()
        self.assertEqual(sorted(groups), sorted(AGY_GROUPS))
        for group, reading in groups.items():
            read_at = unavailability.parse_iso(reading['read_at'])
            self.assertTrue(before <= read_at <= time.time() + 1)
            expected = BLOCKS_EXPECTED[group]['windows']
            self.assertEqual(sorted(reading['windows']), sorted(expected), group)
            for name, window in reading['windows'].items():
                with self.subTest(group=group, window=name):
                    self.assertEqual(set(window), set(expected[name]))
                    self.assertEqual(window['used_percent'], expected[name]['used_percent'])
                    if 'resets_at' in expected[name]:
                        self.assertEqual(
                            unavailability.parse_iso(window['resets_at']) - read_at,
                            unavailability.parse_iso(expected[name]['resets_at']) - NOW)
        # The quota available: no use, and no reset invented.
        self.assertEqual(groups['agy-claude-gpt']['windows'],
                         {'seven_day': {'used_percent': 0.0},
                          'five_hour': {'used_percent': 0.0}})
        # Nothing of the account, of the models or of the screen in the recorded reading.
        text = (self.state / quota.FILE).read_text(encoding='utf-8')
        for absent in ('example.com', 'someone', 'GEMINI', 'Gemini', 'Refreshes', 'available',
                       'Quota', '█', 'project', 'neon'):
            self.assertNotIn(absent, text)
        self.assertEqual(sorted(p.name for p in self.state.iterdir()),
                         [quota.FILE, quota.LOCK])

    def test_a_screen_not_recognised_records_nothing(self):
        for mode, reason in (('used', 'non è un limite riconosciuto'),
                             ('negative', 'non è la percentuale rimasta del limite seven_day'),
                             ('no-group', 'manca il gruppo agy-claude-gpt'),
                             ('no-window', 'manca il limite five_hour del gruppo agy-gemini'),
                             ('reset-twice', 'non è un limite riconosciuto'),
                             ('stray-negative', 'non è un limite riconosciuto')):
            with self.subTest(mode=mode):
                self.log.unlink(missing_ok=True)
                code, _, err = self.finish(self.run_reader(mode, command='/status'))
                self.assert_nothing_recorded(code, err, reason)
                self.assertEqual(self.typed(), b'/status\r')

    def test_the_input_checks_hold_for_status(self):
        for mode, reason, typed in (
                ('draft', "l'input di agy non è vuoto", b''),
                ('lines-draft', "l'input di agy non è vuoto", b''),
                ('unframed', 'non ha limiti riconosciuti', b''),
                ('hidden-draft', "l'input di agy non mostra solo /status", b'/status'),
                ('hidden-lines-draft', "l'input di agy non mostra solo /status", b'/status')):
            with self.subTest(mode=mode):
                self.log.unlink(missing_ok=True)
                code, _, err = self.finish(self.run_reader(mode, command='/status'))
                self.assert_nothing_recorded(code, err, reason)
                self.assertEqual(self.typed(), typed)

    def test_two_rows_like_a_prompt_type_nothing(self):
        # A local attempt found two rows like a prompt (#1224): neither is chosen by its
        # position, and nothing is typed, with either command.
        self.assertTrue(reader.PROMPT.fullmatch(FAKE_TWO_PROMPTS))
        for command in reader.COMMANDS:
            with self.subTest(command=command):
                self.log.unlink(missing_ok=True)
                code, _, err = self.finish(self.run_reader('two-prompts', command=command))
                self.assert_nothing_recorded(
                    code, err, "l'input di agy non si riconosce (2 righe con il prompt)")
                self.assertEqual(self.typed(), b'')


MEDIA_CAS = '.gemini/antigravity-cli/media_cas'


class HostTrialTests(ReaderCase):
    """The trial of the reader on the host (#1106, #1198, ``ops/host/migrate.md``): the reading
    in a temporary ``state_dir``, the runtime state of the CLI in a temporary space, never in
    the operational home of the agent user, whose admission check before each turn
    (``AgentUser.cli_state``) stays as it is; and the comparison with the expected screen."""

    def setUp(self):
        super().setUp()
        # The operational home of the agent user, as setup-agent-user.sh leaves it, with its
        # login: what the next turn is admitted on, read with the real probe of the turns.
        self.home = self.tmp / 'agent-home'
        cli_dirs(self.home)
        (self.home / '.gemini/antigravity-cli/antigravity-oauth-token').write_text('x\n')
        self.user = LocalUser(self.home)
        self.assertEqual(self.user.cli_state(), [])

    def listing(self, root):
        return sorted(str(p.relative_to(root)) for p in root.rglob('*'))

    def test_the_cache_agy_writes_during_usage_does_not_stop_the_next_turn(self):
        before = self.listing(self.home)
        for command, (mode, code) in itertools.product(
                reader.COMMANDS, (('valid', 0), ('used', 1), ('exit', 1))):
            with self.subTest(command=command, mode=mode):
                shutil.rmtree(self.runtime / '.gemini', ignore_errors=True)
                (self.state / quota.FILE).unlink(missing_ok=True)
                self.log.unlink(missing_ok=True)
                done, _, err = self.finish(self.run_reader(mode, command=command))
                self.assertEqual(done, code, err)
                self.assertEqual(self.typed(), command.encode() + b'\r')
                # The simulated agy wrote its cache during /usage, in the temporary space only.
                self.assertTrue(any((self.runtime / MEDIA_CAS).iterdir()))
                self.assertEqual(self.listing(self.home), before)
                # The next turn is admitted, with the check of every turn, unchanged.
                self.assertEqual(self.user.cli_state(), [])

    def test_the_admission_check_still_refuses_the_cache_in_the_operational_home(self):
        # The reading of 2026-12-21: agy with the operational home as its HOME. The reading
        # succeeds, and the next turn is refused for the cache: no exception for it.
        self.assertNotIn('media_cas', {name.rpartition('/')[2].rstrip('*')
                                       for name, _ in agentuser.CLI_ALLOWED})
        code, _, err = self.finish(self.run_reader(agy=self.agy('valid', home=self.home)))
        self.assertEqual(code, 0, err)
        (problem,) = self.user.cli_state()
        self.assertIn(f"{self.home / '.gemini/antigravity-cli'} holds 'media_cas' (type 'd'), "
                      'which is not in the list', problem)

    def test_the_comparison_with_the_expected_screen(self):
        # The expected screen of the reference, recognised: the two groups, with the
        # percentages used (100 less the ones left) and the resets of the screen.
        code, out, err = self.finish(self.run_reader('valid'))
        self.assertEqual(code, 0, err)
        self.assertEqual([line.split(':')[0] for line in out.splitlines()], list(AGY_GROUPS))
        groups = Store(self.state).groups()
        self.assertEqual(sorted(groups), sorted(AGY_GROUPS))
        for group, reading in groups.items():
            read_at = unavailability.parse_iso(reading['read_at'])
            expected = EXPECTED[group]['windows']
            self.assertEqual(sorted(reading['windows']), sorted(expected), group)
            for name, window in reading['windows'].items():
                with self.subTest(group=group, window=name):
                    self.assertEqual(window['used_percent'], expected[name]['used_percent'])
                    self.assertEqual(unavailability.parse_iso(window['resets_at']) - read_at,
                                     unavailability.parse_iso(expected[name]['resets_at'])
                                     - NOW)
        # A screen not recognised records no reading, only the outcome of the attempt (#1239):
        # no group, and the two groups in failures, as step 5 of the procedure says.
        for mode in ('used', 'no-group', 'no-window'):
            with self.subTest(mode=mode):
                shutil.rmtree(self.state)
                self.state.mkdir()
                code, out, err = self.finish(self.run_reader(mode))
                self.assertEqual((code, out), (1, ''), err)
                self.assertIn('nessuna lettura registrata; esito registrato nello stato', err)
                data = json.loads((self.state / quota.FILE).read_text(encoding='utf-8'))
                self.assertEqual(data['groups'], {})
                self.assertEqual(sorted(data['failures']), sorted(AGY_GROUPS))
                for failure in data['failures'].values():
                    self.assertEqual(set(failure), {'at', 'reason', 'message', 'attempts'})
                    self.assertEqual(failure['reason'], 'format')
                self.assertEqual(self.user.cli_state(), [])


class ProcedureTests(unittest.TestCase):
    """The section of ``ops/host/migrate.md`` for the trial of the reader (#1198): commands and
    expected outcomes for each step, the reading and the runtime state of the CLI in
    temporary spaces, the restore, and last the switch of ``agy_reader``, the operator's."""

    HEADING = '## Il collaudo del lettore della quota di agy (#1106, #1198)'

    def section(self):
        text = (OPS / 'host/migrate.md').read_text(encoding='utf-8')
        self.assertIn(f'\n{self.HEADING}\n', text)
        return text.split(f'\n{self.HEADING}\n', 1)[1].split('\n## ', 1)[0]

    def test_the_section_has_commands_and_outcomes_for_each_step(self):
        section = self.section()
        steps = re.findall(r'^(\d+)\. \*\*(.+?)\*\*', section, re.M)
        self.assertEqual([int(n) for n, _ in steps], list(range(1, len(steps) + 1)))
        body = re.split(r'^\d+\. \*\*', section, flags=re.M)[1:]
        for (number, title), text in zip(steps, body):
            with self.subTest(step=title):
                self.assertRegex(text, r'`[^`]+`|```bash', 'a command')
                self.assertRegex(text, r'[Dd]eve|deve dare|esce con|stampa|Esito',
                                 'an expected outcome')
        # The last step is the switch of agy_reader, which stays the operator's.
        self.assertIn('agy_reader', steps[-1][1])
        self.assertIn("dell'operatore", body[-1])

    def test_the_reading_and_the_runtime_state_are_temporary(self):
        section = self.section()
        self.assertIn('--state-dir <tmp>/state', section)
        self.assertIn('HOME=<home-tmp>', section)
        self.assertIn('quota-state.json', section)
        for code in ('0', '1', '2'):
            self.assertIn(f'esce con {code}', section)
        self.assertIn('**il ripristino', section)
        self.assertIn('check-host.sh --params <parametri> --no-apps --read-only', section)
        # The trial never records in the state_dir of devloop.
        self.assertNotIn('--state-dir <STATE_DIR>', section)

    def test_the_command_and_the_structure_of_the_input_are_in_the_trial(self):
        # #1224: the command chosen explicitly, /status for agy 1.6.6, and the structure of the
        # input noted before typing, two rows like a prompt being an ambiguous input.
        section = self.section()
        self.assertIn('--state-dir <tmp>/state --command /status --agy <tmp>/agy', section)
        self.assertIn('--command /usage', section)
        self.assertIn('struttura del campo di input', section)
        self.assertIn("l'input di agy non si riconosce (2\n   righe con il prompt)", section)
        self.assertIn('non si sceglie una riga per posizione', section)
        for text in ('GEMINI MODELS', 'Weekly Limit Remaining', 'Refreshes in',
                     'Quota available'):
            self.assertIn(text, section)


def agy_reading(at=NOW, seven=None, five=None):
    windows = {}
    for name, used in (('seven_day', seven), ('five_hour', five)):
        if used is not None:
            windows[name] = {'used_percent': used, 'resets_at': iso(at + 3 * 86400)}
    return {'read_at': iso(at), 'windows': windows}


class OptionTests(unittest.TestCase):
    """``[quota] agy_reader``: off by default, and the groups of agy count only with it on."""

    def test_the_groups_of_agy_are_the_defaults_of_the_config(self):
        self.assertEqual({config.default_quota_group('agy', 'gemini-4-neon'),
                          config.default_quota_group('agy', 'claude-opus-4-6'),
                          config.default_quota_group('agy', 'gpt-5')}, set(AGY_GROUPS))

    def test_off_by_default_and_a_boolean(self):
        data = {k: v for k, v in CFG_DATA.items() if k != 'quota'}
        self.assertFalse(config.parse_config(data).quota.agy_reader)
        self.assertEqual(quota.readers(Thresholds()), frozenset({'claude', 'codex'}))
        on = config.parse_config(dict(data, quota={'agy_reader': True, 'max_age_hours': 3}))
        self.assertEqual(on.quota, Thresholds(agy_reader=True, max_age_hours=3))
        self.assertEqual(quota.readers(on.quota), frozenset({'claude', 'codex', 'agy'}))
        for bad in ({'agy_reader': 1}, {'agy_reader': 'true'}):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse_config(dict(data, quota=bad))
        # The operator turns it on in the project file, or in the overlay.
        project = {'test_cmd': 'npm test', 'quota': {'agy_reader': True}}
        overlay = {'quota': {'week_percent': 75}}
        cfg = config.parse_config(config.compose(CFG_DATA, project, overlay))
        self.assertEqual(cfg.quota, Thresholds(week_percent=75, agy_reader=True))
        cfg = config.parse_config(config.compose(CFG_DATA, {'test_cmd': 'npm test'},
                                                 {'quota': {'agy_reader': True}}))
        self.assertTrue(cfg.quota.agy_reader)

    def test_with_the_option_off_no_alert_changes(self):
        readings = {'agy-gemini': agy_reading(at=NOW - 30 * HOUR, seven=95),
                    'agy-claude-gpt': agy_reading(seven=99, five=99)}
        expected = {'agy-gemini': {'since': iso(NOW - 30 * HOUR),
                                   'missed_at': iso(NOW - 30 * HOUR)}}
        exhausted = [('agy-gemini', {'since': iso(NOW - HOUR), 'until': iso(NOW + HOUR)})]
        self.assertEqual(findings(readings, [], expected, Thresholds(), NOW), {})
        # A group without quota is alerted as before, without the reading of the reader.
        self.assertEqual(findings(readings, exhausted, expected, Thresholds(), NOW),
                         findings({}, exhausted, {}, Thresholds(), NOW))

    def test_with_the_option_on_the_readings_count_only_within_max_age_hours(self):
        on = Thresholds(agy_reader=True)
        fresh = {'agy-claude-gpt': agy_reading(at=NOW - HOUR, seven=85)}
        self.assertEqual(set(findings(fresh, [], {}, on, NOW)), {'quota_week:agy-claude-gpt'})
        # Too old: no threshold, and the reading is stale.
        old = {'agy-claude-gpt': agy_reading(at=NOW - 3 * HOUR, seven=85, five=95)}
        found = findings(old, [], {}, on, NOW)
        self.assertEqual(set(found), {'quota_stale:agy-claude-gpt'})
        self.assertEqual(found['quota_stale:agy-claude-gpt']['read_at'], iso(NOW - 3 * HOUR))


class DispatcherTests(unittest.TestCase):
    """The turns of agy wait for a reading only with the option on."""

    def make(self, thresholds):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.clock = Clock(NOW)
        self.gh = LedgerGH()
        self.alerts = Alerts(self.state, clock=self.clock)
        self.store = Store(self.state, clock=self.clock)
        cfg = dataclasses.replace(CFG, run=RunPolicy(alert_issue=99), quota=thresholds)
        d = Dispatcher(cfg, self.gh, FakeWS(), FakeRunner(), log=lambda line: None,
                       quota_state=self.store, quota_alerts=self.alerts, clock=self.clock)
        d.runner.last_quota = None
        return d

    def agy(self):
        agent = config.parse_config(CFG_DATA).agent('agy')
        self.assertIn(config.quota_group_of(agent), AGY_GROUPS)
        return agent

    def published(self):
        return [body for number, body in self.gh.comments if number == 99]

    def test_off_a_turn_of_agy_is_not_expected_and_no_alert_is_given(self):
        d = self.make(Thresholds())
        d._record_quota(self.agy())
        self.assertEqual(self.alerts.expected(), {})
        # Even with a reading of the reader in the state_dir, long stale.
        self.store.record('agy-gemini', agy_reading(at=NOW - 30 * HOUR, seven=95))
        self.clock.now = NOW + 30 * HOUR
        d._watch_quota()
        self.assertEqual(self.published(), [])

    def test_on_a_turn_of_agy_waits_and_the_reading_of_the_reader_meets_it(self):
        d = self.make(Thresholds(agy_reader=True))
        agent = self.agy()
        group = config.quota_group_of(agent)
        d._record_quota(agent)
        self.assertEqual(list(self.alerts.expected()), [group])
        self.store.record(group, agy_reading(at=NOW + HOUR, seven=10))
        self.clock.now = NOW + 2 * HOUR + 1
        d._watch_quota()
        self.assertEqual(self.published(), [])
        self.clock.now = NOW + 4 * HOUR
        d._watch_quota()
        (body,) = self.published()
        self.assertIn(f'`quota_stale`, lettura troppo vecchia: gruppo `{group}`', body)

    def test_a_fresh_reading_of_the_reader_shifts_the_grade_only_with_the_option_on(self):
        # agy with a valid scale, and a fresh reading of the reader with 5% of its week left.
        base = config.parse_config(CFG_DATA)
        agent = base.agent('agy')
        small = lite(agent, 'lite')
        group = config.quota_group_of(agent)
        low = reader.parse(screen_with('72% remaining', '5% remaining'), NOW)[group]
        changed, numstat = [{'path': 'x.py', 'links': []}], [('x.py', 100, 0)]
        for on in (False, True):
            with self.subTest(agy_reader=on):
                cfg = with_scale(dataclasses.replace(base, quota=Thresholds(agy_reader=on)),
                                 'agy', small=small)
                self.make(cfg.quota)
                self.store.record(group, low)
                d = Dispatcher(cfg, self.gh, FakeWS(), FakeRunner(), log=lambda line: None,
                               quota_state=self.store, clock=self.clock)
                shifts = d._quota_shifts(['agy'])
                record = grade.pr_grade(changes=changed, numstat=numstat,
                                        quota=shifts).to_record()
                self.assertEqual(record['grade'], 'normal')
                scaled = cfg.agent('agy')
                if on:
                    self.assertEqual([r['group'] for r in shifts], [group])
                    self.assertEqual(grade.agent_grade(record, scaled), 'small')
                    self.assertEqual(scaled.at_grade(record).model, small.model)
                else:
                    # Off: the behaviour of today, the configured profile at normal.
                    self.assertEqual(shifts, [])
                    self.assertEqual(grade.agent_grade(record, scaled), 'normal')
                    self.assertIs(scaled.at_grade(record), scaled)


if __name__ == '__main__':
    unittest.main()
