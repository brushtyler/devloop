"""A simulated interactive agy for the reader of ``/usage`` (``ops/host/agy-usage.py``, #1142).

It runs only in a terminal: it draws its screen with the control sequences of a full-screen CLI
(the alternate screen, the cursor moved around, colours, a sequence split across two writes, a
line drawn out of order and overwritten), echoes what is typed in its input box and, on Enter,
draws the screen of ``/usage`` that its mode asks for, with the fields of ADR 0010, section 2:
the groups "Gemini" and "Claude and GPT", each with its weekly and five-hour limit, the
percentage left and the time to the reset. Anything else sent with Enter is a prompt to the
model: it writes ``PROMPT`` in its log. Every byte it receives goes to the log too, so the tests
see exactly what the reader typed. It stays until it is stopped.

Usage: ``fake_agy_usage.py MODE LOG``. The modes: ``valid``; ``used`` (the percentages used,
not left: a screen not recognised); ``no-group`` (no "Claude and GPT"); ``no-window`` (no
five-hour limit of "Gemini"); ``slow`` (a spinner that never ends); ``exit`` (it quits at
``/usage``).
"""
import os
import sys
import time
import tty

MODE, LOG = sys.argv[1], sys.argv[2]
ACCOUNT = 'someone@example.com'
GEMINI = ['Gemini',
          '  Models: Neon, Carbon, Hydrogen, Orchestrator',
          '  Weekly limit    \x1b[32m72%\x1b[0m remaining   Resets in 3d 4h',
          '  5-hour limit    \x1b[33m40%\x1b[0m remaining   Resets in 2h 15m']
CLAUDE_GPT = ['Claude and GPT',
              '  Models: Claude Opus, Claude Sonnet',
              '  Weekly limit    90.5% remaining   Resets in 6 days',
              '  5-hour limit    100% remaining    Resets in 4 hours, 59 minutes']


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


def usage():
    at(12, '\x1b[2mLoading usage…\x1b[0m')
    time.sleep(0.1)
    if MODE == 'slow':
        while True:
            for frame in '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏':
                at(12, f'{frame} Loading usage…')
                time.sleep(0.05)
    if MODE == 'exit':
        sys.exit(0)
    gemini, claude_gpt = list(GEMINI), list(CLAUDE_GPT)
    if MODE == 'used':
        gemini[2] = '  Weekly limit    28% used   Resets in 3d 4h'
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


def main():
    if not os.isatty(0):
        print('agy: not a terminal', file=sys.stderr)
        sys.exit(3)
    tty.setraw(0)
    out('\x1b[?1049h\x1b[2J\x1b[H\x1b[?25l')
    at(1, '\x1b[1;35mAntigravity CLI\x1b[0m')
    at(2, f'Signed in as {ACCOUNT}')
    at(50, '~/project   gemini-4-neon   (95% context left)')
    at(10, '> ')
    typed = b''
    while True:
        data = os.read(0, 1024)
        if not data:
            return
        log(data)
        for byte in data:
            char = bytes([byte])
            if char == b'\r':
                if typed == b'/usage':
                    usage()
                else:
                    log(b'\nPROMPT\n')
                    at(12, 'Thinking…')
                typed = b''
            else:
                typed += char
                at(10, '> ' + typed.decode('utf-8', 'replace'))


if __name__ == '__main__':
    main()
