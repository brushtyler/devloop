#!/usr/bin/env python3
"""La lettura offline della quota di agy dalla schermata di ``/usage`` (ADR 0010, Q10-8, #1142).

agy non riporta la quota nei turni: la mostra solo la schermata di ``/usage`` della sessione
interattiva (ADR 0010, sezione 2), con due gruppi, "Gemini" e "Claude e GPT", e per ciascuno il
limite settimanale e quello di 5 ore, con la percentuale rimasta e il tempo alla ricarica. Questo
script:

- apre agy (``--agy``, default ``agy``) in un terminale virtuale (uno pseudo-terminale di
  ``ROWS`` x ``COLS``, disegnato da ``Screen``), aspetta che lo schermo si fermi, controlla che
  la riga dell'input (la sola che comincia con l'indicatore del prompt, ``PROMPT``) sia vuota,
  scrive ``/usage``, controlla che quella riga mostri solo ``/usage`` e lo manda con Invio:
  nessun altro tasto, quindi nessun prompt al modello; un input già scritto, o non
  riconosciuto, ferma la lettura prima di Invio;
- legge lo schermo entro ``--timeout`` secondi, quando agy smette di disegnare per ``--settle``
  secondi, e lo legge con ``parse``;
- chiude agy (SIGTERM al suo gruppo di processi, poi SIGKILL a quelli rimasti nel gruppo, anche
  dopo l'uscita di agy), qualunque sia l'esito;
- registra con ``devloop.quota.Store.record``, sotto il suo lock e con la sostituzione atomica,
  solo l'ora della lettura e, per ciascuna finestra, la percentuale usata e la ricarica (UTC),
  nei gruppi ``agy-gemini`` e ``agy-claude-gpt`` (``devloop.quota.AGY_GROUPS``) del
  ``quota-state.json`` di ``--state-dir``.

Non legge e non scrive credenziali, non tocca il ``settings.json`` di agy, non installa nulla.
Una schermata che ``parse`` non riconosce intera (un gruppo, una finestra, una riga con una
percentuale che non capisce, un valore fuori misura o sotto zero) è rifiutata: nessuna lettura
registrata, che vale come lettura assente, mai come un valore (ADR 0010, D-C, «Pesi»). Esce
con 0 se ha registrato i due gruppi, con 1 se non ha registrato nulla (CLI assente, tempo
massimo superato, schermata rifiutata, agy uscita prima, input non vuoto o non riconosciuto,
``state_dir`` non scrivibile), con il motivo su stderr e senza il testo dello schermo; con 2
per un argomento sbagliato.

devloop usa queste letture solo con ``[quota] agy_reader = true``, spenta per default, che
l'operatore accende dopo il passo sull'host di #1106 (l'onboarding della sessione interattiva,
il timer): il formato della schermata qui sotto è quello dei campi dell'ADR, e il confronto con
la schermata reale segue quel passo.
"""
import argparse
import codecs
import fcntl
import os
import pty
import re
import select
import shutil
import signal
import struct
import sys
import termios
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from devloop.quota import AGY_GROUPS, Store, normalize_entry
from devloop.unavailability import iso

# Le dimensioni del terminale virtuale.
ROWS, COLS = 50, 160
# I gruppi della schermata (ADR 0010, sezioni 2 e 3.1): il gruppo di quota di devloop e la riga
# del titolo del gruppo, intera, tolta la cornice.
GROUPS = ((AGY_GROUPS[0], re.compile(r'gemini(?:\s+models)?', re.I)),
          (AGY_GROUPS[1], re.compile(r'claude\s*(?:and|&|e)\s*gpt(?:\s+models)?', re.I)))
# Le finestre di un gruppo: il nome di devloop (``devloop.quota.WINDOWS``) e l'etichetta.
WINDOWS = (('seven_day', re.compile(r'weekly|week|7[- ]?days?|seven[- ]?days?', re.I)),
           ('five_hour', re.compile(r'5[- ]?hours?|five[- ]?hours?', re.I)))
# La riga di un limite: l'etichetta della finestra, la percentuale rimasta e il tempo alla
# ricarica, in quest'ordine, sulla stessa riga. Un trattino attaccato alla percentuale è il suo
# segno, non un separatore: "-5% remaining" non è un limite, e la schermata non si riconosce.
LIMIT = re.compile(
    r'\b(?P<label>weekly|week|7[- ]?days?|seven[- ]?days?|5[- ]?hours?|five[- ]?hours?)'
    r'(?:\s+(?:limit|quota|window))?[\s:·|-]+'
    r'(?<!-)(?P<left>\d{1,3}(?:\.\d+)?)\s*%\s*(?:remaining|left)[\s,;·|-]+'
    r'resets?\s+in\s+(?P<reset>.+)', re.I)
# Una riga che parla di un limite: l'etichetta di una finestra, o una percentuale rimasta o
# usata. Se non è una riga di ``LIMIT``, la schermata non si riconosce (per esempio "72% used",
# o la percentuale su un'altra riga): mai indovinare. Una percentuale d'altro, come quella del
# contesto ("95% context left"), non lo è.
MENTION = re.compile(r'\b(?:weekly|week|7[- ]?days?|seven[- ]?days?|5[- ]?hours?'
                     r'|five[- ]?hours?)\b|\d\s*%\s*(?:remaining|left|used)\b', re.I)
# Una parte del tempo alla ricarica: "3d", "4 h", "15 minutes".
PART = re.compile(r'(\d{1,4})\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b',
                  re.I)
UNIT = {'d': 86400, 'h': 3600, 'm': 60, 's': 1}
# I caratteri della cornice di un riquadro, tolti ai due capi di una riga.
FRAME = ' \t│┃║|╭╮╰╯┌┐└┘├┤─━═'
# Una sequenza di controllo completa (CSI, OSC, DCS e simili, ESC e un carattere) e una appena
# iniziata, che si tiene per il blocco successivo dello pseudo-terminale.
ESCAPE = re.compile(r'\x1b(?:\[(?P<params>[0-?]*)[ -/]*(?P<final>[@-~])'
                    r'|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\'
                    r'|[()*+\-./#%][ -~]|[ -~])')
PARTIAL = re.compile(r'\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*\x1b?|[PX^_][^\x1b]*\x1b?'
                     r'|[()*+\-./#%])?')
MAX_TAIL = 4096
# La riga dell'input di agy, tolta la cornice: l'indicatore del prompt e il testo scritto.
PROMPT = re.compile(r'[>❯›](?:\s+(?P<typed>.*))?')
# Quanto aspettare la fine di agy dopo SIGTERM, prima di SIGKILL.
STOP_SECONDS = 2


class Problem(Exception):
    """Nessuna lettura: il motivo."""


class Unrecognized(Problem):
    """Una schermata che ``parse`` non riconosce intera."""


class Screen:
    """Un terminale virtuale minimo: il testo che resta sullo schermo dopo le sequenze di
    controllo che una CLI a tutto schermo usa (posizione e movimenti del cursore, cancellazioni,
    inserimenti e righe, schermo alternativo); colori e modalità si ignorano."""

    def __init__(self, rows=ROWS, cols=COLS):
        self.rows, self.cols = rows, cols
        self._decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self._tail = ''
        self.clear()

    def clear(self):
        self.lines = [[' '] * self.cols for _ in range(self.rows)]
        self.row = self.col = 0

    def text(self):
        return '\n'.join(''.join(line).rstrip() for line in self.lines)

    def feed(self, data):
        text = self._tail + self._decoder.decode(data)
        self._tail = ''
        i = 0
        while i < len(text):
            if text[i] != '\x1b':
                self._char(text[i])
                i += 1
                continue
            if PARTIAL.fullmatch(text, i):
                self._tail = text[i:][-MAX_TAIL:]
                return
            match = ESCAPE.match(text, i)
            if match is None:
                i += 1
                continue
            if match.group('final'):
                self._csi(match.group('params'), match.group('final'))
            i = match.end()

    def _blank(self):
        return [' '] * self.cols

    def _linefeed(self):
        if self.row == self.rows - 1:
            self.lines = self.lines[1:] + [self._blank()]
        else:
            self.row += 1

    def _char(self, ch):
        if ch == '\r':
            self.col = 0
        elif ch in '\n\x0b\x0c':
            self._linefeed()
        elif ch == '\b':
            self.col = max(0, self.col - 1)
        elif ch == '\t':
            self.col = min(self.cols - 1, (self.col // 8 + 1) * 8)
        elif ch >= ' ' and ch != '\x7f':
            if self.col >= self.cols:
                self.col = 0
                self._linefeed()
            self.lines[self.row][self.col] = ch
            self.col += 1

    def _csi(self, params, final):
        private = params[:1] in ('?', '>', '=', '<')
        nums = [int(p.split(':')[0]) if p.split(':')[0].isdigit() else 0
                for p in params.lstrip('?>=<').split(';')]
        first = nums[0] or 1
        if private:
            if final in 'hl' and set(nums) & {47, 1047, 1049}:
                self.clear()
            return
        line = self.lines[self.row]
        if final == 'A':
            self.row -= first
        elif final in 'Be':
            self.row += first
        elif final in 'Ca':
            self.col += first
        elif final == 'D':
            self.col -= first
        elif final == 'E':
            self.row, self.col = self.row + first, 0
        elif final == 'F':
            self.row, self.col = self.row - first, 0
        elif final in 'G`':
            self.col = first - 1
        elif final == 'd':
            self.row = first - 1
        elif final in 'Hf':
            self.row = first - 1
            self.col = (nums[1] if len(nums) > 1 and nums[1] else 1) - 1
        elif final in 'JK':
            start = min(self.col, self.cols)
            through = min(start + 1, self.cols)
            if nums[0] == 0:
                line[start:] = [' '] * (self.cols - start)
                below = range(self.row + 1, self.rows) if final == 'J' else ()
            elif nums[0] == 1:
                line[:through] = [' '] * through
                below = range(self.row) if final == 'J' else ()
            else:
                below = range(self.rows) if final == 'J' else (self.row,)
            for row in below:
                self.lines[row] = self._blank()
        elif final == 'X':
            start = min(self.col, self.cols)
            end = min(self.cols, start + first)
            line[start:end] = [' '] * (end - start)
        elif final == 'P':
            start = min(self.col, self.cols)
            del line[start:start + first]
            line.extend([' '] * (self.cols - len(line)))
        elif final == '@':
            start = min(self.col, self.cols)
            line[start:start] = [' '] * first
            del line[self.cols:]
        elif final in 'LM':
            count = min(first, self.rows - self.row)
            rest = self.lines[self.row:]
            if final == 'L':
                rest = [self._blank() for _ in range(count)] + rest[:len(rest) - count]
            else:
                rest = rest[count:] + [self._blank() for _ in range(count)]
            self.lines[self.row:] = rest
        elif final in 'ST':
            count = min(first, self.rows)
            blank = [self._blank() for _ in range(count)]
            self.lines = (self.lines[count:] + blank if final == 'S'
                          else blank + self.lines[:self.rows - count])
        self.row = max(0, min(self.rows - 1, self.row))
        self.col = max(0, min(self.cols, self.col))


def seconds(text):
    """I secondi di un tempo alla ricarica come "3d 4h", "2 hours, 15 minutes", "45m"; ``None``
    per un testo che contiene altro, un'unità ripetuta o nessuna parte."""
    units = []
    total = 0
    for number, unit in PART.findall(text):
        key = unit[0].lower()
        if key in units:
            return None
        units.append(key)
        total += int(number) * UNIT[key]
    rest = re.sub(r'[\s,]+|\band\b', '', PART.sub('', text), flags=re.I)
    return total if units and not rest else None


def _group_of(core):
    for group, title in GROUPS:
        if title.fullmatch(core):
            return group
    return None


def parse(text, now):
    """``{gruppo: lettura}`` dei due gruppi di agy dalla schermata ``text`` di ``/usage``, letta
    all'epoca ``now``, nel formato di ``devloop.quota.normalize_entry``: ``read_at`` e, per
    ``seven_day`` e ``five_hour``, ``used_percent`` (100 meno la percentuale rimasta) e
    ``resets_at`` (``now`` più il tempo alla ricarica). ``Unrecognized`` se manca un gruppo o una
    sua finestra, se uno dei due si ripete, o se una riga con una percentuale non è un limite
    riconosciuto: nessun valore parziale."""
    found = {}
    group = None
    for number, raw in enumerate(text.splitlines(), 1):
        core = raw.strip(FRAME)
        if not core:
            continue
        title = _group_of(core)
        if title is not None:
            if title in found:
                raise Unrecognized(f'il gruppo {title} compare due volte')
            group = title
            found[group] = {}
            continue
        limit = LIMIT.search(core)
        if limit is None:
            if MENTION.search(core):
                raise Unrecognized(f'la riga {number} non è un limite riconosciuto')
            continue
        if group is None:
            raise Unrecognized(f'la riga {number} è un limite fuori da un gruppo')
        name = next(name for name, pattern in WINDOWS if pattern.fullmatch(limit['label']))
        if name in found[group]:
            raise Unrecognized(f'il limite {name} del gruppo {group} compare due volte')
        left = float(limit['left'])
        wait = seconds(limit['reset'])
        if left > 100 or wait is None:
            raise Unrecognized(f'la riga {number} ha un valore che non si legge')
        found[group][name] = {'used_percent': round(100 - left, 2),
                              'resets_at': iso(now + wait)}
    readings = {}
    for title, _ in GROUPS:
        if title not in found:
            raise Unrecognized(f'manca il gruppo {title}')
        missing = [name for name, _ in WINDOWS if name not in found[title]]
        if missing:
            raise Unrecognized(f'manca il limite {missing[0]} del gruppo {title}')
        entry = normalize_entry({'read_at': iso(now), 'windows': found[title]})
        if entry is None or len(entry['windows']) != len(WINDOWS):
            raise Unrecognized(f'la lettura del gruppo {title} non è valida')
        readings[title] = entry
    return readings


class _Session:
    """Il lato di devloop dello pseudo-terminale di agy: legge quello che disegna nello schermo
    entro il tempo massimo."""

    def __init__(self, fd, screen, deadline, settle):
        self.fd, self.screen, self.deadline, self.settle = fd, screen, deadline, settle

    def quiet(self):
        """Legge finché agy disegna qualcosa e poi resta ferma per ``settle`` secondi.
        ``Problem`` al tempo massimo o se agy esce."""
        drawn = False
        while True:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise Problem('tempo massimo superato')
            ready, _, _ = select.select([self.fd], [], [], min(self.settle, left))
            if not ready:
                if drawn and left >= self.settle:
                    return
                continue
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                data = b''
            if not data:
                raise Problem('agy è uscita prima della lettura')
            self.screen.feed(data)
            drawn = True

    def send(self, data):
        os.write(self.fd, data)


def _input(text):
    """La riga dell'input di agy nello schermo ``text``: ``(indice, testo scritto)``, il testo
    vuoto se non c'è. ``Problem`` se nessuna riga, o più d'una, comincia con l'indicatore del
    prompt (``PROMPT``): uno stato ambiguo, in cui non si scrive e non si manda nulla."""
    rows = [(n, match['typed'] or '') for n, raw in enumerate(text.splitlines())
            if (match := PROMPT.fullmatch(raw.strip(FRAME)))]
    if len(rows) != 1:
        raise Problem(f"l'input di agy non si riconosce ({len(rows)} righe con il prompt)")
    return rows[0]


def _signal_group(pid, sig):
    """``sig`` al gruppo di processi di agy: ``False`` se il gruppo non ha più processi."""
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        return False
    return True


def _stop(pid, fd):
    """Chiude agy: il terminale, poi SIGTERM al suo gruppo di processi e, se dopo
    ``STOP_SECONDS`` il gruppo ha ancora processi, SIGKILL; raccoglie agy, perché non resti
    zombie.

    ``fd`` è del solo ``read``, che lo chiude solo qui. agy guida il suo gruppo e la sua
    sessione (``pty.fork``), quindi non lo lascia; finché non è raccolta, anche zombie, il
    gruppo c'è. Il gruppo è vuoto solo quando agy è raccolta e i suoi discendenti rimasti nel
    gruppo sono finiti: l'uscita di agy non basta, perché un discendente che ignora SIGTERM
    resterebbe vivo. Un gruppo già vuoto vuol dire agy già raccolta, e nulla da fare."""
    os.close(fd)
    reaped = False
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not _signal_group(pid, sig):
            return
        end = time.monotonic() + STOP_SECONDS
        while time.monotonic() < end:
            reaped = reaped or os.waitpid(pid, os.WNOHANG)[0] != 0
            if reaped and not _signal_group(pid, 0):
                return
            time.sleep(0.05)
    if not reaped:
        os.waitpid(pid, 0)


def read(command, timeout, settle, clock=time.time):
    """Le letture dei due gruppi dalla schermata di ``/usage`` di ``command``, o ``Problem``."""
    path = shutil.which(command)
    if path is None:
        raise Problem('la CLI di agy non si trova')
    pid, fd = pty.fork()
    if pid == 0:  # agy, nel terminale virtuale
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack('HHHH', ROWS, COLS, 0, 0))
            env = dict(os.environ, TERM='xterm-256color', COLUMNS=str(COLS), LINES=str(ROWS))
            os.execve(path, [path], env)
        finally:
            os._exit(127)
    try:
        screen = Screen()
        session = _Session(fd, screen, time.monotonic() + timeout, settle)
        session.quiet()
        row, typed = _input(screen.text())
        if typed:
            raise Problem("l'input di agy non è vuoto: non scrive nulla")
        session.send(b'/usage')
        session.quiet()
        if _input(screen.text()) != (row, '/usage'):
            raise Problem("l'input di agy non mostra solo /usage: non lo manda")
        session.send(b'\r')
        session.quiet()
        return parse(screen.text(), clock())
    finally:
        _stop(pid, fd)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='agy-usage.py',
        description='Legge la quota di agy dalla schermata di /usage e la registra nello '
                    'state_dir di devloop (#1142).')
    parser.add_argument('--state-dir', required=True, type=Path,
                        help='lo state_dir del progetto: vi registra quota-state.json')
    parser.add_argument('--agy', default='agy', help='la CLI di agy (default: agy)')
    parser.add_argument('--timeout', type=float, default=60,
                        help='il tempo massimo della lettura, in secondi (default: 60)')
    parser.add_argument('--settle', type=float, default=2,
                        help='quanti secondi agy deve restare ferma perché lo schermo si legga '
                             '(default: 2)')
    args = parser.parse_args(argv)
    if not args.timeout > 0 or not args.settle > 0:
        parser.error('--timeout e --settle vogliono un numero sopra 0')
    if not args.state_dir.is_dir():
        parser.error('--state-dir non è una directory')
    try:
        readings = read(args.agy, args.timeout, args.settle)
    except Problem as exc:
        print(f'agy-usage: {exc}: nessuna lettura registrata', file=sys.stderr)
        return 1
    store = Store(args.state_dir)
    for group, reading in readings.items():
        try:
            store.record(group, reading)
        except OSError as exc:
            print(f'agy-usage: lo state_dir non si scrive ({type(exc).__name__}): lettura di '
                  f'{group} non registrata', file=sys.stderr)
            return 1
        print(f'{group}: lettura delle {reading["read_at"]} registrata')
    return 0


if __name__ == '__main__':
    sys.exit(main())
