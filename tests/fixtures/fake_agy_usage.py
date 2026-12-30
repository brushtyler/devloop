"""A simulated interactive agy for the reader of ``/usage`` (``ops/host/agy-usage.py``, #1142).

It runs only in a terminal: it draws its screen with the control sequences of a full-screen CLI
(the alternate screen, the cursor moved around, colours, a sequence split across two writes, a
line drawn out of order and overwritten), echoes what is typed in its input box (a box framed
like those of ``/usage``, one row per line of the input, which grows with them) and, on Enter,
draws the screen of ``/usage`` that its mode asks for, with the fields of ADR 0010, section 2:
the groups "Gemini" and "Claude and GPT", each with its weekly and five-hour limit, the
percentage left and the time to the reset, on one row; on ``/status``, the same groups and
limits in the block layout of agy 1.6.6 (#1224), with synthetic values: per window its label,
the bar with the percentage left and the reset ("Refreshes in", or "Quota available" with 100%
left), each on a row of its own. Anything else sent with Enter is a prompt to the model: it
writes ``PROMPT`` in its log. Every byte it receives goes to the log too, so the tests
see exactly what the reader typed. It stays until it is stopped.

At ``/usage`` and ``/status``, in every mode and before it draws anything, it writes a cache in the directory of
its CLI under its ``HOME``, as a newer agy did on the host on 2026-12-21 (#1106, #1198):
``$HOME/.gemini/antigravity-cli/media_cas/<name>``, an entry that the list of the entries of the
CLIs (``CLI_ALLOWED`` of ``devloop/agentuser.py``) does not admit. The tests start it with a
``HOME`` of their own, never the one of who runs them.

Usage: ``fake_agy_usage.py MODE LOG``. The modes, the same for both screens: ``valid``;
``used`` (the percentages used, not left: a screen not recognised); ``negative`` (a percentage
left below 0); ``no-group`` (no "Claude and GPT"); ``no-window`` (no five-hour limit of
"Gemini"); only for ``/status``, ``reset-twice`` (the five-hour reset of "Gemini" as
"Resets in", then a second "Resets in" outside the block) and ``stray-negative`` (a second bar
of "Gemini", with a percentage below 0, outside the block); ``slow`` (a spinner that never ends); ``exit`` (it quits at the command);
``two-prompts`` (a second row like a prompt, above the empty input box); ``draft`` (its input starts with a draft, shown);
``hidden-draft`` (the same draft, shown only once a key is typed); ``frame-draft`` (its input
starts with the draft ``|||``, made of characters of a box frame, shown, with the cursor before
it, so that what is typed goes before the draft); ``hidden-frame-draft`` (the same, the draft
shown only once a key is typed); ``lines-draft`` (its input starts with a draft whose first line
is empty and whose second line is text, shown, with the cursor at the end of the first line);
``hidden-lines-draft`` (the same, its second line shown only once a key is typed);
``unframed`` (an empty input without a box or rules around it); ``stubborn-child`` (a valid
screen, and a child in its process group that ignores SIGHUP and SIGTERM and appends a byte to
``LOG.heartbeat`` every 0.1 seconds, its pid in ``LOG.child``).
"""
import os
import signal
import sys
import time
import tty

MODE, LOG = sys.argv[1], sys.argv[2]
ACCOUNT = 'someone@example.com'
DRAFT = b'Explain this code '
FRAME_DRAFT = b'|||'
LINES_DRAFT = b'\nExplain this code'
INPUT = 9  # the top row of the input box
# A second row like a prompt, above the input box, as a local attempt found (#1224).
TWO_PROMPTS = '› Resume the last session'
MEDIA_CAS = 'media_cas'  # the cache of a newer agy (#1198)
GEMINI = ['Gemini',
          '  Models: Neon, Carbon, Hydrogen, Orchestrator',
          '  Weekly limit    \x1b[32m72%\x1b[0m remaining   Resets in 3d 4h',
          '  5-hour limit    \x1b[33m40%\x1b[0m remaining   Resets in 2h 15m']
CLAUDE_GPT = ['Claude and GPT',
              '  Models: Claude Opus, Claude Sonnet',
              '  Weekly limit    90.5% remaining   Resets in 6 days',
              '  5-hour limit    100% remaining    Resets in 4 hours, 59 minutes']
# The block layout of /status of agy 1.6.6 (#1224), its values made up: per window, its label,
# the bar with the percentage left and the reset, each on a row of its own.
BAR = '\x1b[32m' + '█' * 19 + '\x1b[0m' + '░' * 11
FULL = '\x1b[32m' + '█' * 30 + '\x1b[0m'
GEMINI_BLOCKS = ['GEMINI MODELS',
                 '  Weekly Limit Remaining', f'    {BAR} 63.50%', '    Refreshes in 2d 1h 4m',
                 '  Five Hour Limit Remaining', f'    {BAR} 72.25%', '    Refreshes in 37m']
CLAUDE_GPT_BLOCKS = ['CLAUDE AND GPT MODELS',
                     '  Weekly Limit Remaining', f'    {FULL} 100.00%', '    Quota available',
                     '  Five Hour Limit Remaining', f'    {FULL} 100.00%', '    Quota available']


def out(text):
    os.write(1, text.encode('utf-8'))


def log(data):
    with open(LOG, 'ab') as fh:
        fh.write(data)


def at(row, text, col=1):
    out(f'\x1b[{row};{col}H\x1b[2K{text}')


def boxed(row, lines):
    at(row, '╭' + '─' * 70 + '╮')
    for n, line in enumerate(lines, 1):
        at(row + n, f'│ {line}')
        out(f'\x1b[{row + n};72H│')
    at(row + len(lines) + 1, '╰' + '─' * 70 + '╯')


def prompt(text):
    """The input box with ``text``, one row per line, the first after the prompt marker."""
    lines = text.decode('utf-8', 'replace').split('\n')
    rows = ['> ' + lines[0]] + ['  ' + line for line in lines[1:]]
    if MODE == 'unframed':
        at(INPUT + 1, rows[0])
    else:
        boxed(INPUT, rows)


def cache():
    """The cache a newer agy writes during ``/usage`` in the directory of its CLI (#1198)."""
    path = os.path.join(os.environ['HOME'], '.gemini', 'antigravity-cli', MEDIA_CAS)
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, 'a3f1c2'), 'wb') as fh:
        fh.write(b'\x89PNG cached media\n')


def loading():
    """The cache, then the spinner of the screen; in ``slow``, a spinner that never ends."""
    cache()
    at(12, '\x1b[2mLoading usage…\x1b[0m')
    time.sleep(0.1)
    if MODE == 'slow':
        while True:
            for frame in '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏':
                at(12, f'{frame} Loading usage…')
                time.sleep(0.05)
    if MODE == 'exit':
        sys.exit(0)


def status():
    """The screen of /status of agy 1.6.6, in the block layout, with the same modes."""
    loading()
    gemini, claude_gpt = list(GEMINI_BLOCKS), list(CLAUDE_GPT_BLOCKS)
    if MODE == 'used':
        gemini[1] = '  Weekly Limit Used'
    if MODE == 'negative':
        gemini[2] = f'    {BAR} -5.00%'
    if MODE == 'no-window':
        del gemini[4:7]
    if MODE == 'reset-twice':
        gemini[6:7] = ['    Resets in 37m', '    Resets in 2h']
    if MODE == 'stray-negative':
        gemini.insert(7, f'    {BAR} -50.00%')
    lines = gemini + (claude_gpt if MODE != 'no-group' else [])
    at(12, '\x1b[1mModels & Quota\x1b[0m')
    boxed(14, lines)
    # The bar of a row drawn again, split in the middle of a control sequence.
    out('\x1b[')
    time.sleep(0.05)
    out(f'17;3H\x1b[K{gemini[2]}')
    out('\x1b[17;72H│')


def usage():
    loading()
    gemini, claude_gpt = list(GEMINI), list(CLAUDE_GPT)
    if MODE == 'used':
        gemini[2] = '  Weekly limit    28% used   Resets in 3d 4h'
    if MODE == 'negative':
        gemini[2] = '  Weekly limit    -5% remaining   Resets in 3d 4h'
    if MODE == 'no-window':
        del gemini[3]
    at(12, '\x1b[1mUsage\x1b[0m')
    boxed(14, gemini)
    if MODE != 'no-group':
        boxed(21, claude_gpt)
    # A line drawn again, split in the middle of a control sequence.
    out('\x1b[')
    time.sleep(0.05)
    out(f'17;3H\x1b[K{gemini[2]}')
    out('\x1b[17;72H│')


def stubborn_child():
    """A child in the process group of agy that outlives SIGHUP and SIGTERM."""
    if os.fork():
        return
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open(f'{LOG}.child', 'w') as fh:
        fh.write(str(os.getpid()))
    while True:
        with open(f'{LOG}.heartbeat', 'ab') as fh:
            fh.write(b'.')
        time.sleep(0.1)


def main():
    if not os.isatty(0):
        print('agy: not a terminal', file=sys.stderr)
        sys.exit(3)
    tty.setraw(0)
    if MODE == 'stubborn-child':
        stubborn_child()
    out('\x1b[?1049h\x1b[2J\x1b[H\x1b[?25l')
    at(1, '\x1b[1;35mAntigravity CLI\x1b[0m')
    at(2, f'Signed in as {ACCOUNT}')
    at(50, '~/project   gemini-4-neon   (95% context left)')
    if MODE == 'two-prompts':
        at(5, TWO_PROMPTS)
    # The input: ``typed`` before the cursor, ``rest`` after it, sent together with Enter.
    typed = DRAFT if MODE in ('draft', 'hidden-draft') else b''
    rest = {'frame-draft': FRAME_DRAFT, 'hidden-frame-draft': FRAME_DRAFT,
            'lines-draft': LINES_DRAFT, 'hidden-lines-draft': LINES_DRAFT}.get(MODE, b'')
    prompt(typed + rest if MODE in ('draft', 'frame-draft', 'lines-draft') else b'')
    while True:
        data = os.read(0, 1024)
        if not data:
            return
        log(data)
        for byte in data:
            char = bytes([byte])
            if char == b'\r':
                if typed + rest == b'/usage':
                    usage()
                elif typed + rest == b'/status':
                    status()
                else:
                    log(b'\nPROMPT\n')
                    at(12, 'Thinking…')
                typed = rest = b''
            else:
                typed += char
                prompt(typed + rest)


if __name__ == '__main__':
    main()
