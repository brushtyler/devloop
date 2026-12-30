"""The pure parser of the quota screen of agy, ``/usage`` and, from agy 1.6.6, ``/status`` (ADR
0010, Q10-8, decision D-C, option (c), #1144, split from #1142; #1224).

agy does not report its quota in the turns: only a screen of its interactive session shows it
(ADR 0010, section 2), ``/usage`` and, from agy 1.6.6, ``/status``, with two groups, "Gemini" and "Claude and GPT"
(``AGY_GROUPS``, the quota groups of section 3.1), and for each the weekly limit and the 5-hour
one, with the percentage left and the time to the reset. ``parse`` reads the text of a screen
already acquired by someone else: this module opens no terminal, starts no process, sends no
key or command, and reads or writes no file. Only text in, readings out.

The expected screen, from the fields of the ADR (the frame of a box, ``FRAME``, is stripped at
both ends of each line)::

    │ Gemini                                               │
    │   Weekly limit    72% remaining   Resets in 3d 4h    │
    │   5-hour limit    40% remaining   Resets in 2h 15m   │
    │ Claude and GPT                                       │
    │   Weekly limit    90.5% remaining   Resets in 6 days │
    │   5-hour limit    100% remaining    Resets in 4 hours, 59 minutes │

- a group is a line that is only its title (``GROUPS``: "Gemini", "Gemini models", "Claude and
  GPT", "Claude & GPT", "Claude e GPT");
- a limit is a line with the label of a window (``WINDOWS``: "weekly", "week", "7-day", "seven
  days" for ``seven_day``; "5-hour", "five hours" for ``five_hour``), optionally "limit",
  "quota" or "window", then the percentage left ("remaining" or "left") and "resets in" with a
  duration (``seconds``: days, hours, minutes and seconds, each unit at most once).

The block layout of ``/status`` of agy 1.6.6 (#1224), in "Models & Quota", has the title of the
group, then per window its label, the bar with the percentage left and the reset, each on a row of
its own::

    GEMINI MODELS
      Weekly Limit Remaining
        ███████████████████░░░░░░░░░░░ 63.50%
        Refreshes in 2d 1h 4m
      Five Hour Limit Remaining
        ██████████████████████░░░░░░░░ 72.25%
        Refreshes in 37m
    CLAUDE AND GPT MODELS
      Weekly Limit Remaining
        ██████████████████████████████ 100.00%
        Quota available
      ...

- the label (``HEADING``) is the whole row: the label of a window, optionally "limit", "quota" or
  "window", and "remaining" or "left", so that the percentage is known to be the one left;
- the next row is the bar and the percentage (``BAR``): no digit and no ``%`` in the bar, the
  percentage last, with no sign attached;
- the next row is the reset: "Refreshes in" (or "Resets in") with a duration, or "Quota
  available", accepted only with 100% left, which gives no ``resets_at``: never an invented one.

Any other row inside a block, a block left incomplete, a bar or a reset outside a block once the
first group is read, refuses the screen, as for ``/usage``. Outside a block a row is known for a
field by its shape (``FIELD``), wider than the check of its value: a percentage last, even with a
sign or above 100, "Refreshes in", "Resets in" or "Quota available".

Each reading is in the format of ``devloop.quota.normalize_entry``: ``read_at`` and, per window,
``used_percent`` (100 minus the percentage left) and ``resets_at`` (UTC ISO 8601).

A screen that ``parse`` does not recognise whole raises ``Unrecognized``, and gives no reading
at all: a group or a window missing or repeated, a line that speaks of a limit (``MENTION``)
without being a recognised one (such as "72% used", or the percentage on another line), a limit
outside a group, a percentage above 100 or below 0, a time to the reset that does not read.
Never a partial value, never a guess (ADR 0010, D-C, «Pesi»): a refused screen counts as a
missing reading.

The offline reader of #1142, ``ops/host/agy-usage.py``, imports it: it acquires the screen in a
virtual terminal and records these readings for the quota groups of agy
(``devloop.quota.AGY_GROUPS``, in the order of the screen).
"""
import re

from .quota import AGY_GROUPS, normalize_entry
from .unavailability import iso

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
# Il formato a blocchi di /status (agy 1.6.6, #1224): la riga dell'etichetta di una finestra,
# intera, che dice che la percentuale è quella rimasta; la riga della barra con la percentuale,
# l'ultima cosa della riga, staccata dalla barra (che non ha cifre né ``%``) e senza un segno
# attaccato; la riga della ricarica, o della quota disponibile.
HEADING = re.compile(
    r'(?P<label>weekly|week|7[- ]?days?|seven[- ]?days?|5[- ]?hours?|five[- ]?hours?)'
    r'(?:\s+(?:limit|quota|window))?\s+(?:remaining|left):?', re.I)
BAR = re.compile(r'(?:[^\d%]*\s)?(?P<left>\d{1,3}(?:\.\d+)?)\s*%')
REFRESH = re.compile(r'(?:refreshes|resets?)\s+in\s+(?P<reset>.+)', re.I)
AVAILABLE = re.compile(r'quota\s+available', re.I)
# Una riga che ha la forma di un campo del formato a blocchi, valido o no: una percentuale in
# fondo alla riga, come la barra, anche con un segno o fuori scala, o una dicitura della
# ricarica (ogni dicitura di ``REFRESH``) o della quota disponibile. Il riconoscimento è più largo
# della validazione di ``BAR`` e ``REFRESH``: fuori dal suo posto, dentro un gruppo e fuori da un
# blocco, una tale riga non si riconosce, e con lei la schermata.
FIELD = re.compile(r'\d\s*%$|\b(?:refreshes|resets?)\s+in\b|\bquota\s+available\b', re.I)
# Una parte del tempo alla ricarica: "3d", "4 h", "15 minutes".
PART = re.compile(r'(\d{1,4})\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b',
                  re.I)
UNIT = {'d': 86400, 'h': 3600, 'm': 60, 's': 1}
# I caratteri della cornice di un riquadro, tolti ai due capi di una riga.
FRAME = ' \t│┃║|╭╮╰╯┌┐└┘├┤─━═'


class Unrecognized(Exception):
    """Una schermata che ``parse`` non riconosce intera."""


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


def _window(number, left, wait, now):
    """La finestra letta alla riga ``number``: ``used_percent`` dalla percentuale rimasta
    ``left`` e ``resets_at`` dai secondi ``wait`` alla ricarica; con ``wait`` ``None``, una quota
    disponibile senza ricarica, nessun ``resets_at``, ammessa solo con il 100% rimasto.
    ``Unrecognized`` per un valore che non si legge."""
    if left > 100 or (wait is None and left != 100):
        raise Unrecognized(f'la riga {number} ha un valore che non si legge')
    window = {'used_percent': round(100 - left, 2)}
    if wait is not None:
        window['resets_at'] = iso(now + wait)
    return window


def _label(match):
    """Il nome di devloop della finestra dell'etichetta di ``match`` (``LIMIT`` o ``HEADING``)."""
    return next(name for name, pattern in WINDOWS if pattern.fullmatch(match['label']))


def parse(text, now):
    """``{gruppo: lettura}`` dei due gruppi di agy dalla schermata ``text`` di ``/usage`` o di
    ``/status``, letta all'epoca ``now``, nel formato di ``devloop.quota.normalize_entry``:
    ``read_at`` e, per ``seven_day`` e ``five_hour``, ``used_percent`` (100 meno la percentuale
    rimasta) e ``resets_at`` (``now`` più il tempo alla ricarica; nessuno per una quota
    disponibile senza ricarica). ``Unrecognized`` se manca un gruppo, una sua finestra o un campo
    di un blocco, se uno dei due si ripete, o se una riga con una percentuale non è un limite
    riconosciuto: nessun valore parziale."""
    found = {}
    group = None
    # Il blocco di una finestra in lettura (formato a blocchi): il suo nome e la percentuale
    # rimasta, ``None`` finché non si legge la riga della barra.
    block = left = None

    def window_of(number, match):
        """Il nome della finestra di ``match``, se si ammette alla riga ``number``: dentro un
        gruppo, e la prima volta."""
        name = _label(match)
        if group is None:
            raise Unrecognized(f'la riga {number} è un limite fuori da un gruppo')
        if name in found[group]:
            raise Unrecognized(f'il limite {name} del gruppo {group} compare due volte')
        return name

    for number, raw in enumerate(text.splitlines(), 1):
        core = raw.strip(FRAME)
        if not core:
            continue
        if block is not None and left is None:
            bar = BAR.fullmatch(core)
            if bar is None:
                raise Unrecognized(f'la riga {number} non è la percentuale rimasta del limite '
                                   f'{block} del gruppo {group}')
            left = float(bar['left'])
            continue
        if block is not None:
            refresh = REFRESH.fullmatch(core)
            wait = seconds(refresh['reset']) if refresh else None
            if wait is None and not AVAILABLE.fullmatch(core):
                raise Unrecognized(f'la riga {number} non è la ricarica del limite {block} del '
                                   f'gruppo {group}')
            found[group][block] = _window(number, left, wait, now)
            block = left = None
            continue
        heading = HEADING.fullmatch(core)
        if heading is not None:
            block = window_of(number, heading)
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
            # Una riga di /usage con la ricarica è un limite (``LIMIT``), non un campo fuori posto.
            if MENTION.search(core) or (group is not None and FIELD.search(core)):
                raise Unrecognized(f'la riga {number} non è un limite riconosciuto')
            continue
        name = window_of(number, limit)
        wait = seconds(limit['reset'])
        if wait is None:
            raise Unrecognized(f'la riga {number} ha un valore che non si legge')
        found[group][name] = _window(number, float(limit['left']), wait, now)
    if block is not None:
        raise Unrecognized(f'il limite {block} del gruppo {group} è incompleto')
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
