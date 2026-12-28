"""The pure parser of the ``/usage`` screen of agy (ADR 0010, Q10-8, decision D-C, option (c),
#1144, split from #1142).

agy does not report its quota in the turns: only the ``/usage`` screen of its interactive
session shows it (ADR 0010, section 2), with two groups, "Gemini" and "Claude and GPT"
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
