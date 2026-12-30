"""The pure parser of the ``/usage`` screen of agy (ADR 0010, Q10-8, D-C, #1144, from #1142).

``devloop.agy_usage.parse`` reads a screen already acquired and gives the readings of the two
groups of agy in the format of ``devloop.quota.normalize_entry``, or refuses the whole screen
with ``Unrecognized``. These tests read it on synthetic screens built from the fields of ADR 0010,
section 2 (the ``ParserTests`` of PR #1143) and on the synthetic block layout of ``/status`` of
agy 1.6.6 (``BlockTests``, #1224), and check that the module stays pure: no terminal,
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


# A synthetic screen of /status of agy 1.6.6 (#1224), all its values made up: in "Models &
# Quota", per group its title and, per window, its label, the bar with the percentage left and
# the reset, each on a row of its own.
BLOCKS = """\
Antigravity CLI 1.6.6
Signed in as someone@example.com
> /status

Models & Quota
╭──────────────────────────────────────────────╮
│ GEMINI MODELS                                │
│   Weekly Limit Remaining                     │
│     ███████████████████░░░░░░░░░░░ 63.50%    │
│     Refreshes in 2d 1h 4m                    │
│   Five Hour Limit Remaining                  │
│     ██████████████████████░░░░░░░░ 72.25%    │
│     Refreshes in 37m                         │
│ CLAUDE AND GPT MODELS                        │
│   Weekly Limit Remaining                     │
│     ██████████████████████████████ 100.00%   │
│     Quota available                          │
│   Five Hour Limit Remaining                  │
│     ██████████████████████████████ 100.00%   │
│     Quota available                          │
╰──────────────────────────────────────────────╯
~/project   gemini-4-neon   (95% context left)
"""
# The four windows: the percentage used is 100 less the one left; a window with its quota
# available has no reset on the screen, and gets none.
BLOCKS_EXPECTED = {
    'agy-gemini': {'read_at': iso(NOW), 'windows': {
        'seven_day': {'used_percent': 36.5,
                      'resets_at': iso(NOW + 2 * 86400 + HOUR + 4 * 60)},
        'five_hour': {'used_percent': 27.75, 'resets_at': iso(NOW + 37 * 60)}}},
    'agy-claude-gpt': {'read_at': iso(NOW), 'windows': {
        'seven_day': {'used_percent': 0.0},
        'five_hour': {'used_percent': 0.0}}},
}


def blocks_with(old, new, count=-1):
    assert old in BLOCKS, old
    return BLOCKS.replace(old, new, count)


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


class BlockTests(unittest.TestCase):
    """``parse`` on the block layout of ``/status`` of agy 1.6.6 (#1224): the four windows, or
    nothing."""

    def test_the_block_layout_gives_the_four_windows(self):
        readings = parse(BLOCKS, NOW)
        self.assertEqual(readings, BLOCKS_EXPECTED)
        self.assertEqual(tuple(readings), AGY_GROUPS)
        for group, reading in readings.items():
            with self.subTest(group=group):
                self.assertEqual(quota.normalize_entry(reading), reading)
                self.assertEqual(set(reading['windows']), set(quota.WINDOWS))

    def test_the_reading_holds_nothing_of_the_screen_or_of_the_account(self):
        text = repr(parse(BLOCKS, NOW))
        for absent in ('example.com', 'someone', 'GEMINI', 'Refreshes', 'available', '█',
                       'project', 'neon'):
            self.assertNotIn(absent, text)

    def test_the_bar_and_the_frame_may_change(self):
        for old, new in (('███████████████████░░░░░░░░░░░ 63.50%', '[barra] 63.50%'),
                         ('███████████████████░░░░░░░░░░░ 63.50%', '63.50%'),
                         ('███████████████████░░░░░░░░░░░ 63.50%', '━━━━━━━━━──── 63.5 %')):
            with self.subTest(new=new):
                self.assertEqual(parse(blocks_with(old, new), NOW), BLOCKS_EXPECTED)
        unframed = '\n'.join(line.strip('│ ╭╮╰╯─') for line in BLOCKS.splitlines())
        self.assertEqual(parse(unframed, NOW), BLOCKS_EXPECTED)

    def test_a_reset_with_the_quota_full_is_kept(self):
        text = blocks_with('100.00%   │\n│     Quota available',
                           '100.00%   │\n│     Refreshes in 6d', count=1)
        readings = parse(text, NOW)
        self.assertEqual(readings['agy-claude-gpt']['windows']['seven_day'],
                         {'used_percent': 0.0, 'resets_at': iso(NOW + 6 * 86400)})

    def test_a_field_missing_is_refused_whole(self):
        last = '│     Quota available                          │\n╰'
        self.assertEqual(BLOCKS.count(last), 1)
        cases = {
            'no percentage': (blocks_with(
                '│     ███████████████████░░░░░░░░░░░ 63.50%    │\n', ''),
                'non è la percentuale rimasta del limite seven_day'),
            'no reset': (blocks_with('│     Refreshes in 37m                         │\n', ''),
                         'non è la ricarica del limite five_hour del gruppo agy-gemini'),
            'no reset before the next row': (BLOCKS.replace(last, '╰'),
                                             'non è la ricarica del limite five_hour'),
            'no reset at the end of the screen': (BLOCKS.split(last)[0], 'il limite five_hour '
                                                  'del gruppo agy-claude-gpt è incompleto'),
            'no window': (blocks_with(
                '│   Five Hour Limit Remaining                  │\n'
                '│     ██████████████████████░░░░░░░░ 72.25%    │\n'
                '│     Refreshes in 37m                         │\n', ''),
                'manca il limite five_hour del gruppo agy-gemini'),
            'no group': (BLOCKS.split('│ CLAUDE AND GPT MODELS')[0],
                         'manca il gruppo agy-claude-gpt'),
        }
        for case, (text, message) in cases.items():
            with self.subTest(case=case), self.assertRaisesRegex(Unrecognized, message):
                parse(text, NOW)

    def test_a_field_twice_is_refused_whole(self):
        window = ('│   Weekly Limit Remaining                     │\n'
                  '│     ███████████████████░░░░░░░░░░░ 63.50%    │\n'
                  '│     Refreshes in 2d 1h 4m                    │\n')
        cases = {
            'a window twice': (blocks_with(window, window + window), 'compare due volte'),
            'a complete group twice': (BLOCKS.replace(
                '╰', '│ GEMINI MODELS │\n' + window + '│ Five Hour Limit Remaining │\n'
                     '│ ████ 10.00% │\n│ Refreshes in 1h │\n╰'), 'compare due volte'),
            'a percentage twice': (blocks_with(
                '63.50%    │\n', '63.50%    │\n│     ████ 60.00% │\n'), 'non è la ricarica'),
            'a reset twice': (blocks_with(
                'Refreshes in 37m', 'Refreshes in 37m\nRefreshes in 37m'),
                'non è un limite riconosciuto'),
            'a percentage after the reset': (blocks_with(
                'Refreshes in 37m', 'Refreshes in 37m\n│ ████ 40.00% │'),
                'non è un limite riconosciuto'),
            'a reset in the other wording twice': (blocks_with(
                'Refreshes in 37m', 'Resets in 37m\nResets in 2h'),
                'non è un limite riconosciuto'),
            'a percentage below 0 after the reset': (blocks_with(
                'Refreshes in 37m', 'Refreshes in 37m\n│ ████ -50.00% │'),
                'non è un limite riconosciuto'),
            'a percentage below 0 with the minus sign after the reset': (blocks_with(
                'Refreshes in 37m', 'Refreshes in 37m\n│ ████ −50.00% │'),
                'non è un limite riconosciuto'),
            'a percentage above 100 after the reset': (blocks_with(
                'Refreshes in 37m', 'Refreshes in 37m\n│ ████ 150.00% │'),
                'non è un limite riconosciuto'),
        }
        for case, (text, message) in cases.items():
            with self.subTest(case=case), self.assertRaisesRegex(Unrecognized, message):
                parse(text, NOW)

    def test_an_output_not_recognised_is_refused_whole(self):
        unreadable, unknown = 'ha un valore che non si legge', 'non è un limite riconosciuto'
        not_left = 'non è la percentuale rimasta del limite five_hour del gruppo agy-gemini'
        refused = {
            'the quota available below 100': (blocks_with('100.00%', '99.00%', count=1),
                                              unreadable),
            'a percentage above 100': (blocks_with('72.25%', '172.25%'), unreadable),
            'a percentage below 0': (blocks_with('░ 72.25%', '░ -72.25%'), not_left),
            'a percentage below 0 with the minus sign': (blocks_with('░ 72.25%', '░ −72.25%'),
                                                         not_left),
            'a reset that is not a duration': (blocks_with('Refreshes in 37m', 'Refreshes soon'),
                                               'non è la ricarica'),
            'a reset in no unit': (blocks_with('Refreshes in 37m', 'Refreshes in 37'),
                                   'non è la ricarica'),
            'a label that says used': (blocks_with('Five Hour Limit Remaining',
                                                   'Five Hour Limit Used', count=1), unknown),
            'a label outside a group': ('Weekly Limit Remaining\n  ████ 63.50%\n'
                                        '  Refreshes in 2d\n' + BLOCKS, 'fuori da un gruppo'),
            'the percentage on the label row': (blocks_with(
                'Weekly Limit Remaining  ', 'Weekly Limit Remaining 63%', count=1), unknown),
            'a reset outside a block': (blocks_with(
                '│ CLAUDE AND GPT MODELS', '│ Quota available\n│ CLAUDE AND GPT MODELS'),
                unknown),
            'another screen': ('Antigravity CLI\n> /status\nUnknown command: /status\n',
                               'manca il gruppo'),
        }
        for case, (text, message) in refused.items():
            with self.subTest(case=case), self.assertRaisesRegex(Unrecognized, message):
                parse(text, NOW)

    def test_the_former_layout_still_reads(self):
        self.assertEqual(parse(SCREEN, NOW), EXPECTED)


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
