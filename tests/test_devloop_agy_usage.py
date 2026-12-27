"""The pure parser of the ``/usage`` screen of agy (ADR 0010, Q10-8, D-C, #1144, from #1142).

``devloop.agy_usage.parse`` reads a screen already acquired and gives the readings of the two
groups of agy in the format of ``devloop.quota.normalize_entry``, or refuses the whole screen
with ``Unrecognized``. These tests read it on synthetic screens built from the fields of ADR 0010,
section 2 (the ``ParserTests`` of PR #1143), and check that the module stays pure: no terminal,
process, signal or file of the operating system among its imports.
"""
import ast
import unittest
from pathlib import Path

from devloop import agy_usage, quota, unavailability
from devloop.agy_usage import AGY_GROUPS, Unrecognized, parse, seconds

MODULE = Path(agy_usage.__file__)
NOW = 1_800_000_000  # 2027-01-15T08:00:00Z
HOUR = 3600
iso = unavailability.iso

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


def screen_with(old, new):
    assert old in SCREEN, old
    return SCREEN.replace(old, new)


class ParserTests(unittest.TestCase):
    """``parse``: the two groups with their two limits, or nothing."""

    def test_a_valid_screen_gives_the_two_groups_in_the_shared_format(self):
        readings = parse(SCREEN, NOW)
        self.assertEqual(readings, EXPECTED)
        self.assertEqual(tuple(readings), AGY_GROUPS)

    def test_the_readings_pass_normalize_entry_without_losing_windows(self):
        for group, reading in parse(SCREEN, NOW).items():
            with self.subTest(group=group):
                self.assertEqual(quota.normalize_entry(reading), reading)
                self.assertEqual(set(reading['windows']), set(quota.WINDOWS))

    def test_the_variants_of_the_labels_and_of_the_durations(self):
        text = (screen_with('Claude and GPT  ', 'Claude & GPT    ')
                .replace('Weekly limit    72%', '7-day quota:   72%')
                .replace('Resets in 2h 15m', 'resets in 2 hrs, 15 mins'))
        self.assertEqual(parse(text, NOW), EXPECTED)

    def test_the_durations(self):
        for text, expected in (('3d 4h', 3 * 86400 + 4 * HOUR),
                               ('2 hours, 15 minutes', 2 * HOUR + 15 * 60),
                               ('1 day and 30 secs', 86400 + 30), ('45m', 45 * 60),
                               ('soon', None), ('3d 4d', None), ('', None), ('3d later', None)):
            with self.subTest(text=text):
                self.assertEqual(seconds(text), expected)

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
            with self.subTest(case=case), self.assertRaises(Unrecognized):
                parse(text, NOW)

    def test_a_complete_screen_with_a_repetition_or_an_unknown_line_is_refused_whole(self):
        # Each screen keeps both groups with both windows valid, so only the check of the
        # repetition or of the unknown line can refuse it: without that check parse would give
        # EXPECTED.
        second_gemini = ('│ Gemini │\n'
                         '│   Weekly limit    10% remaining   Resets in 1d │\n'
                         '│   5-hour limit    20% remaining   Resets in 1h │\n')
        cases = {
            'a complete group twice': (SCREEN + second_gemini, 'compare due volte'),
            'a limit twice, both windows kept': (screen_with(
                '│   5-hour limit    40%',
                '│   Weekly limit    10% remaining   Resets in 1d │\n'
                '│   5-hour limit    40%'), 'compare due volte'),
            'a line with a percentage used': (screen_with(
                '│   5-hour limit    40%', '│   72% used │\n│   5-hour limit    40%'),
                'non è un limite riconosciuto'),
            'a line with a label and no percentage': (screen_with(
                '│   Models: Claude Opus', '│   Weekly limit: unavailable │\n'
                                          '│   Models: Claude Opus'),
                'non è un limite riconosciuto'),
        }
        for case, (text, message) in cases.items():
            with self.subTest(case=case), self.assertRaisesRegex(Unrecognized, message):
                parse(text, NOW)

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
            with self.subTest(case=case), self.assertRaisesRegex(Unrecognized, 'manca'):
                parse(text, NOW)


class PurityTests(unittest.TestCase):
    """The module works on text only: no terminal, process, signal or operating system."""

    FORBIDDEN = {'pty', 'subprocess', 'os', 'signal', 'termios'}

    @staticmethod
    def imported(source):
        """The top-level names of the modules ``source`` imports, anywhere in it."""
        names = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names |= {alias.name.split('.')[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module.split('.')[0])
        return names

    def test_the_module_imports_no_terminal_process_signal_or_os(self):
        names = self.imported(MODULE.read_text(encoding='utf-8'))
        self.assertIn('re', names)
        self.assertEqual(names & self.FORBIDDEN, set())

    def test_the_check_sees_a_forbidden_import(self):
        for source in ('import os', 'import os.path', 'from subprocess import run',
                       'def f():\n    import pty\n', 'import signal as s, termios'):
            with self.subTest(source=source):
                self.assertTrue(self.imported(source) & self.FORBIDDEN)


if __name__ == '__main__':
    unittest.main()
