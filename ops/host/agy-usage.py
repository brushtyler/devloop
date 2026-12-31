#!/usr/bin/env python3
"""La lettura offline della quota di agy dalla schermata di ``/status`` o di ``/usage`` (ADR 0010,
Q10-8, #1142, #1224).

agy non riporta la quota nei turni: la mostra solo una schermata della sessione interattiva (ADR
0010, sezione 2), ``/status`` da agy 1.6.6 (in «Models & Quota», con un campo per riga) e
``/usage`` nelle versioni prima, con due gruppi, "Gemini" e "Claude e GPT", e per ciascuno il
limite settimanale e quello di 5 ore, con la percentuale rimasta e il tempo alla ricarica. Il
comando lo sceglie ``--command``, obbligatorio, fra i soli ``COMMANDS``: lo script non prova un
comando dopo l'altro. Questo script:

- apre agy (``--agy``, default ``agy``) in un terminale virtuale (uno pseudo-terminale di
  ``ROWS`` x ``COLS``, disegnato da ``Screen``), aspetta che lo schermo si fermi, controlla che
  l'intera area dell'input sia vuota (la riga dell'input, la sola che comincia con l'indicatore
  del prompt, ``PROMPT``, dopo al più il bordo di un riquadro, e le righe di continuazione fra i
  limiti dell'area: il riquadro, o due righe orizzontali senza riquadro), scrive il comando,
  controlla subito prima di Invio che l'area abbia gli stessi limiti e contenga solo il comando,
  scritto su celle vuote dopo l'indicatore, e lo manda con Invio: nessun altro tasto, quindi
  nessun prompt al modello; un input già scritto, anche solo di caratteri come ``|`` o su
  un'altra riga dell'area, una bozza che compare o si sposta con ciò che si scrive, un input o
  dei limiti non riconosciuti fermano la lettura prima di Invio. Due righe che sembrano un prompt
  sono un input ambiguo: nessuna si sceglie per posizione, e non si scrive nulla;
- legge lo schermo entro ``--timeout`` secondi, quando agy smette di disegnare per ``--settle``
  secondi, e lo legge con ``devloop.agy_usage.parse``, il parser puro di #1144;
- chiude agy (SIGTERM al suo gruppo di processi, poi SIGKILL a quelli rimasti nel gruppo, anche
  dopo l'uscita di agy), qualunque sia l'esito;
- registra con ``devloop.quota.Store.record``, sotto il suo lock e con la sostituzione atomica,
  solo l'ora della lettura e, per ciascuna finestra, la percentuale usata e la ricarica (UTC;
  nessuna per una quota disponibile, «Quota available», con il 100% rimasto), nei gruppi
  ``agy-gemini`` e ``agy-claude-gpt`` (``devloop.quota.AGY_GROUPS``) del ``quota-state.json``
  di ``--state-dir``.

Non legge e non scrive credenziali, non tocca il ``settings.json`` di agy, non installa nulla.
Una schermata che ``parse`` non riconosce intera (un gruppo, una finestra, una riga con una
percentuale che non capisce, un valore fuori misura o sotto zero) è rifiutata: nessuna lettura
registrata, che vale come lettura assente, mai come un valore (ADR 0010, D-C, «Pesi»). Esce
con 0 se ha registrato i due gruppi, con 1 se non ha registrato nulla (CLI assente, tempo
massimo superato, schermata rifiutata, agy uscita prima, input non vuoto, input o suoi limiti
non riconosciuti, ``state_dir`` non scrivibile), con il motivo su stderr e senza il testo dello
schermo; con 2 per un argomento sbagliato, ``--command`` assente o fuori da ``COMMANDS``
compreso. Una lettura fallita registra per i due gruppi, con ``devloop.quota.Store.fail`` (#1239),
l'esito: l'ora del tentativo, la categoria del motivo (``absent``: CLI assente, agy uscita prima,
tempo massimo; ``format``: schermata non riconosciuta; ``input``: input non vuoto o non
riconosciuto; ``state_dir``: ``state_dir`` non scrivibile), il messaggio e i tentativi
dall'ultima lettura valida, che resta com'è; se lo ``state_dir`` non si scrive, l'esito resta
solo su stderr, con categoria, ora e messaggio.

devloop usa queste letture solo con ``[quota] agy_reader = true``, spenta per default, che
l'operatore accende dopo il passo sull'host di #1106 (l'onboarding della sessione interattiva,
il timer): i formati della schermata sono quelli di ``devloop.agy_usage``, e il confronto con
la schermata reale è il collaudo di ``ops/host/migrate.md``, «Il collaudo del lettore della quota
di agy (#1106, #1198)», con uno ``state_dir`` temporaneo e agy in una ``HOME`` temporanea: lo
script avvia ``--agy`` con il proprio ambiente, e ciò che agy scrive durante il comando resta
nella ``HOME`` che riceve.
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

from devloop.agy_usage import Unrecognized, parse
from devloop.quota import (AGY_GROUPS, FAILED_ABSENT, FAILED_FORMAT, FAILED_INPUT,
                           FAILED_STATE_DIR, Store)
from devloop.unavailability import iso

# Le dimensioni del terminale virtuale.
ROWS, COLS = 50, 160
# Una sequenza di controllo completa (CSI, OSC, DCS e simili, ESC e un carattere) e una appena
# iniziata, che si tiene per il blocco successivo dello pseudo-terminale.
ESCAPE = re.compile(r'\x1b(?:\[(?P<params>[0-?]*)[ -/]*(?P<final>[@-~])'
                    r'|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\'
                    r'|[()*+\-./#%][ -~]|[ -~])')
PARTIAL = re.compile(r'\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*\x1b?|[PX^_][^\x1b]*\x1b?'
                     r'|[()*+\-./#%])?')
MAX_TAIL = 4096
# La riga dell'input di agy, senza gli spazi in coda: al più un bordo verticale di un riquadro
# (``border``) fra spazi, l'indicatore del prompt, e dopo uno spazio il testo scritto, intero.
# Nessun altro carattere si toglie: un ``|`` o un ``│`` dopo l'indicatore è testo dell'input,
# salvo il solo bordo destro del riquadro, uguale al sinistro e preceduto da uno spazio.
PROMPT = re.compile(r'(?P<head>[ \t]*(?:(?P<border>[│┃║])[ \t]*)?[>❯›])'
                    r'(?:[ \t]+(?P<typed>.*))?')
# I limiti dell'area dell'input: i bordi verticali di un riquadro, i suoi angoli in alto e in
# basso con i tratti orizzontali fra loro; senza riquadro, una riga di soli tratti orizzontali.
VERTICAL, HORIZONTAL = '│┃║', '─━═'
TOP, BOTTOM = ('╭┌╔┏', '╮┐╗┓'), ('╰└╚┗', '╯┘╝┛')
RULE = re.compile(r'[ \t]*[─━═]{3,}')
# I comandi della schermata della quota, che ``--command`` sceglie: nessun altro testo si scrive
# nell'input di agy (#1224). ``/status`` per agy 1.6.6, con il formato a blocchi; ``/usage`` per
# le versioni prima, con un limite per riga.
COMMANDS = ('/status', '/usage')
# Quanto aspettare la fine di agy dopo SIGTERM, prima di SIGKILL.
STOP_SECONDS = 2


class Problem(Exception):
    """Nessuna lettura: il motivo, e la sua categoria (``reason``, una di
    ``devloop.quota.FAILURES``)."""

    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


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
        return '\n'.join(''.join(line).rstrip(' ') for line in self.lines)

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
                raise Problem('tempo massimo superato', FAILED_ABSENT)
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
                raise Problem('agy è uscita prima della lettura', FAILED_ABSENT)
            self.screen.feed(data)
            drawn = True

    def send(self, data):
        os.write(self.fd, data)


def _input(text):
    """La riga dell'input di agy nello schermo ``text``: ``(indice, testo scritto, colonna)``,
    il testo vuoto se non c'è, e la colonna subito dopo l'indicatore del prompt. ``Problem`` se
    nessuna riga, o più d'una, è una riga di ``PROMPT``: uno stato ambiguo, in cui non si scrive
    e non si manda nulla. Il testo resta intero: solo il bordo destro di un riquadro, se la riga
    ha anche il sinistro, non ne fa parte."""
    rows = [(n, match) for n, raw in enumerate(text.split('\n'))
            if (match := PROMPT.fullmatch(raw.rstrip(' ')))]
    if len(rows) != 1:
        raise Problem(f"l'input di agy non si riconosce ({len(rows)} righe con il prompt)",
                      FAILED_INPUT)
    row, match = rows[0]
    typed, border = match['typed'] or '', match['border']
    if border and re.search(rf'(?:^|[ \t]){re.escape(border)}\Z', typed):
        typed = typed[:-1].rstrip(' ')
    return row, typed, match.end('head')


def _area(text, row, column):
    """L'intera area dell'input di agy nello schermo ``text``, intorno alla riga dell'input
    ``row`` (di ``_input``): ``(limiti, testo, resto)``, con i limiti ``(riga sopra, riga sotto,
    colonna sinistra, colonna destra)``, il testo della riga dell'input dopo la colonna
    ``column`` (dopo l'indicatore del prompt) e quello delle altre righe dell'area, senza gli
    spazi ai lati.

    Con il bordo sinistro sulla riga dell'input l'area è il riquadro: il bordo destro è
    l'ultimo carattere della riga, ogni riga dell'area ha i due bordi nelle stesse colonne, e la
    chiudono sopra e sotto gli angoli nelle stesse colonne con soli tratti orizzontali fra loro.
    Senza, l'area sono le righe intere fra le due righe orizzontali (``RULE``) più vicine, sopra
    e sotto. ``Problem`` se i limiti non ci sono o non si riconoscono: uno stato ambiguo, in cui
    non si scrive e non si manda nulla. Solo lo spazio è una cella vuota."""
    lines = text.split('\n')
    width = max(map(len, lines)) + 1
    lines = [line.ljust(width) for line in lines]
    match = PROMPT.fullmatch(lines[row].rstrip(' '))
    if match['border']:
        left, right = match.start('border'), len(lines[row].rstrip(' ')) - 1
        if right <= column or lines[row][right] not in VERTICAL:
            raise Problem("l'area dell'input di agy non ha un bordo destro", FAILED_INPUT)

        def side(n):
            return lines[n][left] in VERTICAL and lines[n][right] in VERTICAL

        def edge(n, corners):
            return (lines[n][left] in corners[0] and lines[n][right] in corners[1]
                    and all(ch in HORIZONTAL for ch in lines[n][left + 1:right]))
    else:
        left, right = -1, width

        def side(n):
            return not RULE.fullmatch(lines[n].rstrip(' '))

        def edge(n, corners):
            return RULE.fullmatch(lines[n].rstrip(' ')) is not None
    top, bottom = row - 1, row + 1
    while top >= 0 and side(top):
        top -= 1
    while bottom < len(lines) and side(bottom):
        bottom += 1
    if top < 0 or bottom >= len(lines) or not (edge(top, TOP) and edge(bottom, BOTTOM)):
        raise Problem("l'area dell'input di agy non ha limiti riconosciuti", FAILED_INPUT)
    rest = ''.join(lines[n][left + 1:right] for n in range(top + 1, bottom) if n != row)
    return (top, bottom, left, right), lines[row][column:right].strip(' '), rest.strip(' ')


def _only_typed(before, after, row, column, typed):
    """Se la riga ``row`` dello schermo ``after`` è la stessa dello schermo ``before`` con
    ``typed`` scritto su celle vuote dopo la colonna ``column`` (dopo l'indicatore del prompt),
    e nient'altro di cambiato nella riga. Una bozza nascosta dopo il cursore, che ciò che si
    scrive sposta o mostra, o qualunque altro cambiamento della riga, dà ``False``."""
    old, new = (screen.split('\n')[row] if row < len(screen.split('\n')) else ''
                for screen in (before, after))
    width = max(len(old), len(new))
    old, new = old.ljust(width), new.ljust(width)
    start = new.find(typed, column)
    end = start + len(typed)
    return (start >= column and not old[column:end].strip(' ')
            and new == old[:start] + typed + old[end:])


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


def read(command, slash, timeout, settle, clock=time.time):
    """Le letture dei due gruppi dalla schermata del comando ``slash`` (di ``COMMANDS``) di
    ``command``, o ``Problem``."""
    if slash not in COMMANDS:
        raise Problem(f'il comando {slash!r} non è fra quelli supportati', FAILED_INPUT)
    typed_command = slash.encode('ascii')
    path = shutil.which(command)
    if path is None:
        raise Problem('la CLI di agy non si trova', FAILED_ABSENT)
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
        before = screen.text()
        row, typed, column = _input(before)
        limits, written, rest = _area(before, row, column)
        if typed or written or rest:
            raise Problem("l'input di agy non è vuoto: non scrive nulla", FAILED_INPUT)
        session.send(typed_command)
        session.quiet()
        after = screen.text()
        # Subito prima di Invio, l'intera area dell'input: gli stessi limiti, e solo il comando.
        if (_input(after)[:2] != (row, slash)
                or _area(after, row, column) != (limits, slash, '')
                or not _only_typed(before, after, row, column, slash)):
            raise Problem(f"l'input di agy non mostra solo {slash}: non lo manda", FAILED_INPUT)
        session.send(b'\r')
        session.quiet()
        try:
            return parse(screen.text(), clock())
        except Unrecognized as exc:
            raise Problem(str(exc), FAILED_FORMAT) from None
    finally:
        _stop(pid, fd)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='agy-usage.py',
        description='Legge la quota di agy dalla schermata di /status o di /usage e la registra '
                    'nello state_dir di devloop (#1142, #1224).')
    parser.add_argument('--state-dir', required=True, type=Path,
                        help='lo state_dir del progetto: vi registra quota-state.json')
    parser.add_argument('--command', required=True, choices=COMMANDS,
                        help='il comando della schermata della quota: /status per agy 1.6.6, '
                             '/usage per le versioni prima')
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
    store = Store(args.state_dir)
    try:
        readings = read(args.agy, args.command, args.timeout, args.settle)
    except Problem as exc:
        return failed(store, exc.reason, str(exc))
    for group, reading in readings.items():
        try:
            store.record(group, reading)
        except OSError as exc:
            return failed(store, FAILED_STATE_DIR, f'lo state_dir non si scrive '
                          f'({type(exc).__name__}): lettura di {group} non registrata')
        print(f'{group}: lettura delle {reading["read_at"]} registrata')
    return 0


def failed(store, reason, message):
    """Una lettura fallita (#1239): la registra per i due gruppi con ``Store.fail``, sotto il
    lock e con la sostituzione atomica di ``Store``, con l'ora, la categoria ``reason`` e il
    messaggio, mai il testo dello schermo; le letture valide restano come sono. Quando lo
    ``state_dir`` non si lascia bloccare o scrivere, non la registra: lo dice su stderr, con la
    categoria, l'ora e il messaggio, senza percorsi, e il tentativo non conta fra quelli dopo
    l'ultima lettura valida. Esce con 1."""
    try:
        at = next(iter(store.fail(AGY_GROUPS, reason, message).values()))['at']
        kept = 'esito registrato nello stato'
    except OSError as exc:
        at = iso(time.time())
        kept = f'esito non registrato: lo state_dir non si scrive ({type(exc).__name__})'
    print(f'agy-usage: {reason} alle {at}: {message}: nessuna lettura registrata; {kept}',
          file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
