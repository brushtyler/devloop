"""The temporary measures of the operator (#838): what, since when, why, until when, and how it is
removed, remembered while it is in force.

A temporary measure is a state the operator puts on for a while: the pause (``pause``), a role
stopped (``role stop``), the coordinator turned off (``role disable``), a key of the overlay
changed by hand in a procedure of ``ops/host/migrate.md`` (``[pin] auto = false``, say). Each has
its own state; the registry ``REGISTRY`` of the state_dir adds why and until when, never in the
overlay, which stays the operator's. ``devloop measure add`` records or completes a measure, and
``devloop measure close`` closes its record:

- the devloop command of the host records the measures it puts on, with its ``--reason`` and
  ``--until`` (``pause``, ``role stop``, ``role disable``), and closes their record with the
  inverse command (``resume``, ``role start``, ``role enable``: ``BUILTIN``);
- a key of the overlay changed by hand is recorded and closed by hand, with a key of its own
  (``pin-auto``, say), what it is (``--what``) and how it is removed (``--undo``).

``active`` joins the registry with the state of the measures devloop can read (``effective``):
the pause and the roles stopped in ``[run] rest_dir``, the coordinator turned off by ``role
disable`` (no ``[roles.coordinator]``, and the latest copy of the overlay the host command saved
for the coordinator is that of a ``disable``). A measure devloop sees in force is shown with the
start of its state, not that of its record. A measure in force without a record is shown with
its why and its end "to complete", never invented; a record whose measure devloop sees removed
is shown as no longer in force, until someone closes it.

With #845 ``active`` also joins the holds, the capacity limits and the rounds granted that
``github_measures.read`` finds on GitHub (``OBSERVED``): their why and their end come from their
own record, the registry completes them, and their state is known only when GitHub was read.
With #941 it also joins the raises of a cap in the overlay in force (``raise:<key>``, ADR 0013,
point 1): their value and their end come from the configuration, and they leave the list at
their expiry, when the cap is the default again. The extensions of the cap of the delegated
merges granted with ``/devloop merge-budget`` are a family of ``OBSERVED``
(``merge-budget:<comment>``), in force with the rules of the cap of a tick.

The end is a date (``YYYY-MM-DD``, the last day, in UTC, or ``YYYY-MM-DDTHH:MMZ``), a condition
devloop verifies (#846, ``CONDITION``), or a condition written in words ("until the merge of #N").
The conditions devloop verifies:

- ``pr-merged:<PR>``: the merge of that PR, read on GitHub. Only a merged PR meets it: a PR
  closed without merge does not, nor does an issue closed;
- ``host-step:<PR>``: the release of the step on the host of that merged PR, which holds the
  auto-pin (``pin.held``). It is met only when devloop saw that step pending (``observe``: the
  hold of the merged PR, recorded in the registry as ``SEEN``) and no longer sees it: a step
  never seen pending is not proof that it was done (with ``[pin] auto`` off no step holds).

A reference devloop cannot read (GitHub not read, a PR it cannot read, the holds of the auto-pin
not readable, a step never seen pending) stays *not verified* and is shown as such (``verify``).

Once a date is past or a condition is met, ``devloop measure check`` (the periodic check of the
host, ``devloop-maintenance@<project>.timer``, also during the pause) sends a notice to the
operator with ``devloop notify``, once per interval of ``[notify]`` while the measure stays: a
notice, never a restore. A condition in words is reminded in ``devloop status`` and in the
summary of ``[report] issue`` until someone closes it. Closing a record grants and revokes
nothing: removing a measure stays an act of the operator.
"""

import calendar
import datetime
import fcntl
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .i18n import ENGLISH, Catalog
from .pin import held, merge_known
from .rest import _root_file, operator_pause
from .supervision import until_text

REGISTRY = 'measures.json'
LOCK_FILE = 'measures.lock'
# A key: one or two words of letters, digits and . _ -, joined by ':'; short enough for the key
# of the notice (``notify.KEY``, at most 100 characters).
KEY = re.compile(r'[a-z0-9][a-z0-9._-]{0,31}(:[a-z0-9][a-z0-9._-]{0,31})?')
# The author: a name of a user, as the host command passes it (SUDO_USER), or "operator".
AUTHOR = re.compile(r'[a-z_][a-z0-9_-]{0,31}')
TEXT_MAX = 300
DAY = re.compile(r'([0-9]{4})-([0-9]{2})-([0-9]{2})')
INSTANT = re.compile(r'([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?Z')
# The ends devloop verifies besides a date (#846): the merge of a PR, and the release of the step
# on the host of a merged PR that devloop saw holding the auto-pin. The ``#`` is optional, and
# not recorded.
PR_MERGED = 'pr-merged'
HOST_STEP = 'host-step'
CONDITION = re.compile(r'(pr-merged|host-step):#?([1-9][0-9]{0,8})')
# The field of a record whose end is ``host-step:<PR>``: when devloop first saw that step pending.
SEEN = 'host_step_seen'
# The state of a condition (``verify``): met, not met yet, its PR closed without merge, or not
# verified (with the reason, ``Measure.note``).
MET, WAITING, CLOSED, UNVERIFIED = 'met', 'waiting', 'closed', 'unverified'
# The measures of the devloop command of the host, with the command that removes them.
PAUSE = 'pause'
ROLE_STOP = 'role-stop:'
ROLE_DISABLE = 'role-disable:coordinator'
BUILTIN = {
    PAUSE: 'devloop resume',
    ROLE_STOP + 'supervisor': 'devloop role start supervisor',
    ROLE_STOP + 'coordinator': 'devloop role start coordinator',
    ROLE_DISABLE: 'devloop role enable coordinator',
}
# The measures devloop reads on GitHub (#845, ``github_measures.read``), one key per measure: a
# PR in ``agent:merge-hold`` (``merge-hold:<PR>``), a temporary capacity limit in force
# (``capacity:<key>``), the n-th review round granted to an open PR (``grant-round:<PR>.<n>``),
# an extension of the cap of the delegated merges in force (``merge-budget:<comment>``, #941).
# Their what and how they are removed are known, as for ``BUILTIN``; their why and their end
# come from the record each already writes, or from the registry.
OBSERVED = {
    'merge-hold': re.compile(r'merge-hold:([0-9]{1,9})'),
    'capacity': re.compile(r'capacity:([a-z][a-z0-9_]{0,30})'),
    'grant-round': re.compile(r'grant-round:([0-9]{1,9})\.([0-9]{1,4})'),
    # #941: an extension of the cap of the delegated merges in force, granted with ``/devloop
    # merge-budget``, by the id of the comment of its command, with its value and its end.
    'merge-budget': re.compile(r'merge-budget:([0-9]{1,20})'),
}
# The raises of a cap in the overlay (#941, ADR 0013, point 1): ``raise:<key>`` while the cap
# ``<key>`` of ``[delegations]`` is above the default of the code, until its expiry. devloop reads
# them from the configuration (``DelegationPolicy.raises``): their value, their default and
# their end are known, their why only from the registry.
RAISE = 'raise'
RAISED = re.compile(r'raise:([a-z][a-z0-9_]{0,30})')
# The stop of a role by the operator (#753): ``<rest_dir>/<role>.stopped``, a file of root.
STOPPED_LINE = re.compile(r'([0-9]{1,12}) fermato ?([^\n]*)\n?')
# The copies of the overlay the host command saves (#753): ``config.local.toml.role-<UTC>-
# <action>-<role>.bak`` beside it, in the state_dir.
BACKUP = re.compile(r'config\.local\.toml\.role-([0-9]{8}T[0-9]{6}Z)-(disable|enable)-coordinator'
                    r'(-[0-9]+)?\.bak')

TEXTS = Catalog(
    en={
        'what_pause': 'the pause of the operator',
        'what_role-stop:supervisor': 'the supervisor stopped by the operator (role stop)',
        'what_role-stop:coordinator': 'the coordinator stopped by the operator (role stop)',
        'what_role-disable:coordinator': 'the coordinator turned off (role disable)',
        'what_merge-hold': ('the merge, the new reviews and the fixes of PR #{number} held '
                            '(`/devloop hold`)'),
        'undo_merge-hold': '`/devloop release` on PR #{number}, or removing its label',
        'what_capacity': 'the temporary capacity limit `{setting}`{value} (`/devloop capacity`)',
        'undo_capacity': ('it ends by itself at its end; a later `/devloop capacity` of the same '
                          'key replaces it, turning its delegation off revokes it'),
        'what_grant-round': 'one more review round granted to PR #{number} (grant-round {n})',
        'undo_grant-round': 'it leaves the list when PR #{number} is closed',
        'what_merge-budget': ('an extension of the daily cap of the delegated merges{value} '
                              '(`/devloop merge-budget`)'),
        'undo_merge-budget': 'it ends by itself at its expiry, with no restart',
        'what_raise': ('the cap `{setting}` raised to {value} (default {default}) in the local '
                       'overlay'),
        'undo_raise': ('it ends by itself at its expiry, with no restart; removing the raise and '
                       '`{setting}_until` from the overlay ends it earlier'),
        'heading': '### Temporary measures in force',
        'intro': ('Recorded with `devloop measure add`, or by the devloop command of the host; '
                  'they stay until the operator removes them: an end that is past only brings a '
                  'notice.'),
        'columns': '| Measure | Since | Why | Until | Removed with |',
        'missing': '*to complete*',
        'past': '**past**',
        'gone': 'no longer in force: close the record with `devloop measure close {name}`',
        'expired': ('The temporary measure "{what}", in force since {since}, had as its end '
                    '{until}, now past: it stays in force until the operator removes it '
                    '({undo}), and the record closes with devloop measure close {name}. '
                    'Why: {reason}.'),
        'met': ('The temporary measure "{what}", in force since {since}, had as its end {until}, '
                'now come: it stays in force until the operator removes it ({undo}), and the '
                'record closes with devloop measure close {name}. Why: {reason}.'),
        'end_pr-merged': 'the merge of PR #{number}',
        'end_host-step': 'the release of the step on the host of PR #{number}',
        'state_met': '**met**',
        'state_waiting': '*not met yet*',
        'state_closed': '*PR closed without merge: not met*',
        'state_unverified': '*not verified*: {note}',
        'note_github': 'GitHub not read',
        'note_pr': 'the PR cannot be read',
        'note_holds': 'the holds of the auto-pin cannot be read',
        'note_never_seen': 'devloop never saw its step pending',
        'note_step_unsure': ('its step still holds the auto-pin, but the merge of its hold '
                             'cannot be read or is not certain'),
    },
    it={
        'what_pause': "la pausa dell'operatore",
        'what_role-stop:supervisor': "il supervisore fermato dall'operatore (role stop)",
        'what_role-stop:coordinator': "il coordinatore fermato dall'operatore (role stop)",
        'what_role-disable:coordinator': 'il coordinatore spento (role disable)',
        'what_merge-hold': ('il merge, le nuove review e le correzioni della PR #{number} '
                            'trattenuti (`/devloop hold`)'),
        'undo_merge-hold': '`/devloop release` sulla PR #{number}, o togliendo la sua label',
        'what_capacity': ('il limite temporaneo di capacità `{setting}`{value} '
                          '(`/devloop capacity`)'),
        'undo_capacity': ('finisce da sé alla sua fine; un `/devloop capacity` successivo della '
                          'stessa chiave lo sostituisce, spegnere la sua delega lo revoca'),
        'what_grant-round': ('un round di review in più concesso alla PR #{number} '
                             '(grant-round {n})'),
        'undo_grant-round': "esce dall'elenco alla chiusura della PR #{number}",
        'what_merge-budget': ('un\'estensione del tetto giornaliero dei merge delegati{value} '
                              '(`/devloop merge-budget`)'),
        'undo_merge-budget': 'finisce da sé alla sua scadenza, senza riavvio',
        'what_raise': ("il tetto `{setting}` alzato a {value} (default {default}) nell'overlay "
                       'locale'),
        'undo_raise': ('finisce da sé alla sua scadenza, senza riavvio; togliere dall\'overlay '
                       "l'aumento e `{setting}_until` lo finisce prima"),
        'heading': '### Misure temporanee attive',
        'intro': ("Registrate con `devloop measure add`, o dal comando devloop dell'host; "
                  "restano finché l'operatore non le toglie: una fine passata porta solo un "
                  'avviso.'),
        'columns': '| Misura | Da | Motivo | Fino a | Come si toglie |',
        'missing': '*da completare*',
        'past': '**passata**',
        'gone': 'non più in vigore: chiudere il registro con `devloop measure close {name}`',
        'expired': ('La misura temporanea «{what}», in vigore dal {since}, aveva come fine '
                    "{until}, ormai passata: resta in vigore finché l'operatore non la toglie "
                    '({undo}), e il registro si chiude con devloop measure close {name}. '
                    'Motivo: {reason}.'),
        'met': ('La misura temporanea «{what}», in vigore dal {since}, aveva come fine {until}, '
                "ora avvenuto: resta in vigore finché l'operatore non la toglie ({undo}), e il "
                'registro si chiude con devloop measure close {name}. Motivo: {reason}.'),
        'end_pr-merged': 'il merge della PR #{number}',
        'end_host-step': "il rilascio del passo sull'host della PR #{number}",
        'state_met': '**avvenuta**',
        'state_waiting': '*non ancora*',
        'state_closed': '*PR chiusa senza merge: non avvenuta*',
        'state_unverified': '*non verificata*: {note}',
        'note_github': 'GitHub non letto',
        'note_pr': 'la PR non si legge',
        'note_holds': "i trattenimenti dell'auto-pin non si leggono",
        'note_never_seen': 'devloop non ha mai visto il suo passo in sospeso',
        'note_step_unsure': ("il suo passo trattiene ancora l'auto-pin, ma il merge del "
                             'trattenimento non si legge o non è certo'),
    })


class MeasureError(Exception):
    """A measure not recorded, or a registry that cannot be read."""


def check_text(value, name):
    """``value`` as a field of a measure: one line of at most ``TEXT_MAX`` characters, without
    control characters, not empty; ``MeasureError`` otherwise."""
    value = value.strip() if isinstance(value, str) else value
    if (not isinstance(value, str) or not value or len(value) > TEXT_MAX
            or any(not c.isprintable() for c in value)):
        raise MeasureError(f'{name}: one line of text, at most {TEXT_MAX} characters, without '
                           'control characters')
    return value


def parse_until(text):
    """The end ``text`` and the time it is past (seconds since the epoch), or None for a
    condition: a day ``YYYY-MM-DD`` is the last day, past at the start of the next UTC day;
    ``YYYY-MM-DDTHH:MM[:SS]Z`` an instant. A condition devloop verifies (``CONDITION``) is
    written without its ``#``. A date that does not exist, or a ``pr-merged:`` or ``host-step:``
    without a PR number, is a ``MeasureError``."""
    text = check_text(text, 'until')
    match = CONDITION.fullmatch(text)
    if match:
        return f'{match.group(1)}:{match.group(2)}', None
    if ':' in text and text.split(':', 1)[0] in (PR_MERGED, HOST_STEP):
        raise MeasureError(f'until: {text} is not {PR_MERGED}:<PR> nor {HOST_STEP}:<PR>')
    day, instant = DAY.fullmatch(text), INSTANT.fullmatch(text)
    try:
        if day:
            date = datetime.date(*map(int, day.groups()))
            return text, calendar.timegm((date + datetime.timedelta(days=1)).timetuple())
        if instant:
            parts = [int(p) if p else 0 for p in instant.groups()]
            return text, calendar.timegm(datetime.datetime(*parts).timetuple())
    except ValueError:
        raise MeasureError(f'until: {text} is not a date') from None
    return text, None


def condition(until):
    """``(kind, number)`` of an end devloop verifies (``CONDITION``: ``PR_MERGED`` or
    ``HOST_STEP``, and the PR), or None for a date or a condition in words."""
    match = CONDITION.fullmatch(until or '')
    return (match.group(1), int(match.group(2))) if match else None


def stamp(seconds):
    return time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(seconds))


def family(key):
    """The family of ``OBSERVED`` of ``key`` (``merge-hold``, ``capacity``, ``grant-round``), or
    None for another key. A key of a family that does not have its form is a
    ``MeasureError``."""
    name = key.split(':', 1)[0] if ':' in key else None
    if name not in OBSERVED:
        return None
    if not OBSERVED[name].fullmatch(key):
        raise MeasureError(f'{key}: a measure of {name} has the key '
                           + {'merge-hold': 'merge-hold:<PR>', 'capacity': 'capacity:<key>',
                              'grant-round': 'grant-round:<PR>.<n>',
                              'merge-budget': 'merge-budget:<comment>'}[name])
    return name


def raised(key):
    """The cap of a raise ``raise:<key>`` (#941), or None for another key. A key ``raise:``
    without the name of a cap is a ``MeasureError``."""
    if key.split(':', 1)[0] != RAISE or ':' not in key:
        return None
    match = RAISED.fullmatch(key)
    if match is None:
        raise MeasureError(f'{key}: a raise of a cap has the key raise:<key>')
    return match.group(1)


class Registry:
    """The registry of the measures in ``state_dir`` (``REGISTRY``), written under ``LOCK_FILE``,
    from a temporary file replaced at once. ``clock`` gives the current time."""

    def __init__(self, state_dir, clock=time.time):
        self.path = Path(state_dir) / REGISTRY
        self.lock = Path(state_dir) / LOCK_FILE
        self.clock = clock

    def entries(self):
        """``{key: record}``; ``{}`` without the file, ``MeasureError`` on one that is not the
        registry."""
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise MeasureError(f'{REGISTRY} is not readable ({type(exc).__name__})') from None
        found = data.get('measures') if isinstance(data, dict) else None
        if not isinstance(found, dict):
            raise MeasureError(f'{REGISTRY} is not the registry of the measures')
        return {key: value for key, value in found.items()
                if KEY.fullmatch(str(key)) and isinstance(value, dict)}

    def _write(self, entries):
        tmp = self.path.with_name(f'.{REGISTRY}.{os.getpid()}.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump({'measures': entries}, fh, indent=1, sort_keys=True, ensure_ascii=False)
            fh.write('\n')
        os.replace(tmp, self.path)

    def _save(self, entries):
        try:
            self._write(entries)
        except OSError as exc:
            raise MeasureError(f'{REGISTRY} not written '
                               f'({exc.strerror or type(exc).__name__})') from None

    def _locked(self):
        try:
            fd = os.open(self.lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600)
        except OSError as exc:
            raise MeasureError(f'{LOCK_FILE} cannot be opened in the state_dir '
                               f'({exc.strerror or type(exc).__name__})') from None
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def add(self, key, *, by='operator', reason=None, until=None, what=None, undo=None):
        """Record the measure ``key``, or complete its record: the fields given replace those
        recorded, the others stay, and so does its start. A measure of the host command
        (``BUILTIN``) has its own what and undo; another needs ``what`` when it is new.
        ``(record, created)``."""
        if not KEY.fullmatch(key or ''):
            raise MeasureError('key: one or two words of a-z, 0-9, . _ -, joined by ":" '
                               '(pin-auto, say)')
        if not AUTHOR.fullmatch(by or ''):
            raise MeasureError('by: the name of a user')
        fields = {}
        if reason is not None:
            fields['reason'] = check_text(reason, 'reason')
        if until is not None:
            fields['until'], fields['until_at'] = parse_until(until)
        known = key in BUILTIN or family(key) is not None or raised(key) is not None
        if key in BUILTIN:
            if what is not None or undo is not None:
                raise MeasureError(f'{key} is a measure of the devloop command of the host: '
                                   'its what and how it is removed are known')
        elif known:
            if what is not None or undo is not None:
                raise MeasureError(f'{key} is a measure devloop reads on GitHub or in the '
                                   'configuration: its what and how it is removed are known')
        else:
            if what is not None:
                fields['what'] = check_text(what, 'what')
            if undo is not None:
                fields['undo'] = check_text(undo, 'undo')
        fd = self._locked()
        try:
            entries = self.entries()
            created = key not in entries
            if created and not known and 'what' not in fields:
                raise MeasureError(f'{key} is new: say what it is with --what')
            record = entries.get(key, {'since': int(self.clock())})
            if 'until' in fields and fields['until'] != record.get('until'):
                # Another end: what devloop saw of the step of the earlier one does not count.
                record.pop(SEEN, None)
            record.update(fields)
            record['by'] = by
            entries[key] = record
            self._save(entries)
        finally:
            os.close(fd)
        return record, created

    def see(self, key, until):
        """Record that devloop sees pending the step on the host of the end ``until``
        (``host-step:<PR>``) of ``key`` (#846), once: only while its end is still ``until``.
        Whether it recorded it now."""
        fd = self._locked()
        try:
            entries = self.entries()
            record = entries.get(key)
            if record is None or record.get('until') != until or _int(record.get(SEEN)):
                return False
            record[SEEN] = int(self.clock())
            self._save(entries)
        finally:
            os.close(fd)
        return True

    def close(self, key):
        """Close the record of ``key``: the record removed, or None without one."""
        fd = self._locked()
        try:
            entries = self.entries()
            record = entries.pop(key, None)
            if record is not None:
                self._save(entries)
        finally:
            os.close(fd)
        return record


@dataclass
class Measure:
    """A measure to show: ``registered`` when it has a record; ``in_force`` True or False when
    devloop reads its state, None when it cannot (a measure of the operator by hand)."""
    key: str
    since: int | None
    by: str
    reason: str | None
    until: str | None
    until_at: int | None
    what: str | None
    undo: str | None
    registered: bool
    in_force: bool | None
    # A measure of ``OBSERVED`` read on GitHub: the value of a capacity limit (#845).
    value: int | None = None
    # An end ``host-step:<PR>`` (#846): when devloop first saw its step pending, from its record.
    seen: int | None = None
    # The state of an end devloop verifies (``verify``: ``MET``, ``WAITING``, ``CLOSED`` or
    # ``UNVERIFIED``), and why it is not verified (a key of ``TEXTS``: ``note_<note>``).
    condition: str | None = None
    note: str | None = None
    # A raise of a cap (#941): the default of the code it goes back to at its end.
    default: int | None = None

    def past(self, now):
        """Whether its end is a date already past."""
        return self.until_at is not None and now >= self.until_at

    def end_text(self, language=ENGLISH):
        """Its end in words: that of a condition devloop verifies (#846), else as written."""
        found = condition(self.until)
        if found is None:
            return self.until
        return TEXTS.texts(language)(f'end_{found[0]}', number=found[1])

    def state_text(self, language=ENGLISH):
        """The state of its end devloop verifies, in Markdown; '' for another end."""
        if self.condition is None:
            return ''
        t = TEXTS.texts(language)
        return t(f'state_{self.condition}', note=t(f'note_{self.note}') if self.note else '')

    def _observed(self, kind, language):
        """The text ``kind`` (``what`` or ``undo``) of a measure of ``OBSERVED``, in Markdown;
        None for another key."""
        name = self.key.split(':', 1)[0]
        if name == RAISE and RAISED.fullmatch(self.key):
            return TEXTS.texts(language)(f'{kind}_{RAISE}', setting=self.key.split(':', 1)[1],
                                         value=self.value, default=self.default)
        match = OBSERVED[name].fullmatch(self.key) if name in OBSERVED else None
        if match is None:
            return None
        fields = {'merge-hold': lambda: {'number': match.group(1)},
                  'capacity': lambda: {'setting': match.group(1),
                                       'value': '' if self.value is None else f' = {self.value}'},
                  'grant-round': lambda: {'number': match.group(1), 'n': match.group(2)},
                  'merge-budget': lambda: {
                      'value': '' if self.value is None else f' +{self.value}'}}[name]()
        return TEXTS.texts(language)(f'{kind}_{name}', **fields)

    def what_text(self, language=ENGLISH, markdown=False):
        if self.key in BUILTIN:
            return TEXTS.texts(language)(f'what_{self.key}')
        observed = self._observed('what', language)
        if observed is not None:
            return observed if markdown else observed.replace('`', '')
        return self.what or self.key

    def undo_text(self, language=ENGLISH):
        if self.key in BUILTIN:
            return BUILTIN[self.key]
        observed = self._observed('undo', language)
        if observed is not None:
            return observed.replace('`', '')
        return self.undo or f'devloop measure close {self.key}'

    def undo_markdown(self, language=ENGLISH):
        """How it is removed, in Markdown: a command as code, the text of a measure of
        ``OBSERVED`` as it is."""
        observed = None if self.key in BUILTIN else self._observed('undo', language)
        if observed is not None:
            return observed
        return '`' + self.undo_text().replace('`', "'") + '`'


def effective(cfg, state_dir):
    """``(found, known)``: ``{key: (since, by)}`` of the measures of the host command devloop sees
    in force, and the keys whose state it reads. The pause and the stops of the roles with ``[run]
    rest_dir``; the coordinator turned off when the overlay has no ``[roles.coordinator]`` and the
    latest copy the host command saved for it is that of a ``disable``."""
    found, known = {}, set()
    rest_dir = getattr(getattr(cfg, 'run', None), 'rest_dir', '')
    if rest_dir and Path(rest_dir).is_dir():
        known |= {PAUSE, ROLE_STOP + 'supervisor', ROLE_STOP + 'coordinator'}
        start = operator_pause(rest_dir)
        if start is not None:
            found[PAUSE] = (start, '')
        for role in ('supervisor', 'coordinator'):
            match = STOPPED_LINE.fullmatch(_root_file(Path(rest_dir) / f'{role}.stopped', 200)
                                           or '')
            if match:
                found[ROLE_STOP + role] = (int(match.group(1)), match.group(2).strip())
    known.add(ROLE_DISABLE)
    if getattr(cfg, 'coordinator', None) is None:
        try:
            copies = [m for m in map(BACKUP.fullmatch, os.listdir(state_dir)) if m]
        except OSError:
            copies = []
        if copies:
            latest = max(copies, key=lambda m: (m.group(1), m.group(3) or ''))
            if latest.group(2) == 'disable':
                at = calendar.timegm(time.strptime(latest.group(1), '%Y%m%dT%H%M%SZ'))
                found[ROLE_DISABLE] = (at, '')
    return found, known


def active(cfg, state_dir, entries=None, observed=None, now=None):
    """The measures to show, oldest first: those of the registry (``entries``, default: read from
    ``state_dir``) and those devloop sees in force without a record. A measure devloop sees in
    force starts when its state says, not when its record was written: completing its why and its
    end later does not move its start.

    ``observed`` (#845): ``(seen, families)`` as ``github_measures.read`` gives them, the
    measures of ``OBSERVED`` in force on GitHub (``{key: {since, by, reason, until, value}}``)
    and the families it could read; None when GitHub was not read. The why and the end their
    own record gives come first, those of the registry complete them. A record of a family read
    whose measure is no longer on GitHub is no longer in force; of a family not read, its state
    is not known.

    The raises of a cap in the overlay in force at ``now`` (#941, default: the current time,
    ``DelegationPolicy.raises``) are read from ``cfg``, as a family always read: with their
    value, their default and their end; their why only from the registry."""
    if entries is None:
        entries = Registry(state_dir).entries()
    found, known = effective(cfg, state_dir)
    seen, families = observed if observed is not None else ({}, set())
    now = time.time() if now is None else now
    in_force = getattr(getattr(cfg, 'delegations', None), 'raises', None)
    raises = {f'{RAISE}:{key}': raise_ for key, raise_
              in (in_force(now) if in_force is not None else {}).items()}
    seen = {**seen, **{key: {'until': until_text(until), 'value': value}
                       for key, (value, _, until) in raises.items()}}
    families = families | {RAISE}
    measures = []
    for key, record in entries.items():
        until, until_at = _str(record.get('until')), _int(record.get('until_at'))
        obs = seen.get(key) or {}
        if obs.get('until'):
            until, until_at = _until(obs['until'])
        since = (found[key][0] if key in found else obs.get('since')
                 or _int(record.get('since')))
        in_force = ((key in found) if key in known
                    else (key in seen) if key.split(':', 1)[0] in families else None)
        measures.append(Measure(
            key=key, since=since, by=str(obs.get('by') or record.get('by') or ''),
            reason=obs.get('reason') or _str(record.get('reason')), until=until,
            until_at=until_at, what=_str(record.get('what')),
            undo=_str(record.get('undo')), registered=True, in_force=in_force,
            value=obs.get('value'),
            seen=_int(record.get(SEEN)) if until == record.get('until') else None))
    for key, (since, by) in found.items():
        if key not in entries:
            measures.append(Measure(key=key, since=since, by=by, reason=None, until=None,
                                    until_at=None, what=None, undo=None, registered=False,
                                    in_force=True))
    for key, obs in seen.items():
        if key not in entries:
            until, until_at = _until(obs['until']) if obs.get('until') else (None, None)
            measures.append(Measure(key=key, since=obs.get('since'), by=obs.get('by') or '',
                                    reason=obs.get('reason'), until=until, until_at=until_at,
                                    what=None, undo=None, registered=False, in_force=True,
                                    value=obs.get('value')))
    for m in measures:
        if m.key in raises:
            m.default = raises[m.key][1]
    return sorted(measures, key=lambda m: (m.since or 0, m.key))


def pending_steps(steps):
    """The PRs whose step on the host holds the auto-pin (#846), from its holds ``steps``
    (``pin.held``: None when nothing holds it), each with whether devloop sees that step pending:
    only for the hold of a merged PR whose merge commit is known and not uncertain. Only a pin by
    hand releases those; a hold whose merge is not known yet, or uncertain, may go because its
    PR was closed without merge, and one whose commit cannot be read is no proof of a step. A PR
    held either way is not released. None when the holds cannot be read."""
    if steps is None:
        return {}
    if any(_int(s.get('pr')) is None for s in steps):
        return None
    pending = {}
    for s in steps:
        pending[s['pr']] = (pending.get(s['pr'], False)
                            or bool(merge_known(s) and not s.get('uncertain')))
    return pending


def pending_in(state_dir):
    """``pending_steps`` of the holds of the auto-pin of ``state_dir``."""
    return pending_steps(held(state_dir))


def observe(registry, pending):
    """Record in ``registry`` the steps on the host of the ends ``host-step:<PR>`` that devloop
    sees pending now (``pending``, of ``pending_steps``), from the periodic check of the host and
    from ``devloop measure add``: only a step seen pending, once no longer held, meets its end.
    The keys recorded now."""
    if not pending:
        return []
    recorded = []
    for key, record in registry.entries().items():
        until = _str(record.get('until'))
        found = condition(until)
        if (found and found[0] == HOST_STEP and pending.get(found[1])
                and _int(record.get(SEEN)) is None and registry.see(key, until)):
            recorded.append(key)
    return recorded


def verify(measures, pending, pr_state=None):
    """Set the state of each end devloop verifies (#846, ``Measure.condition``): ``pr_state``
    gives the state of a PR on GitHub (``MERGED``, ``OPEN``, ``CLOSED``, or None when it cannot
    be read), None when GitHub is not read; ``pending`` the steps on the host held
    (``pending_steps``). A step is released only when its PR is absent from holds that can be
    read: a hold still there, even one whose merge commit cannot be read or is uncertain, is
    not a release. A reference devloop cannot read stays ``UNVERIFIED``, with its reason. The
    measures."""
    for m in measures:
        found = condition(m.until)
        if found is None:
            continue
        kind, number = found
        m.note = None
        if kind == PR_MERGED:
            state = None if pr_state is None else pr_state(number)
            m.condition = {'MERGED': MET, 'OPEN': WAITING, 'CLOSED': CLOSED}.get(state,
                                                                              UNVERIFIED)
            if m.condition == UNVERIFIED:
                m.note = 'github' if pr_state is None else 'pr'
        elif pending is None:
            m.condition, m.note = UNVERIFIED, 'holds'
        elif pending.get(number):
            m.condition = WAITING
        elif number in pending:
            # Still held, but its hold is no proof of a pending step: neither waiting nor met.
            m.condition, m.note = UNVERIFIED, 'step_unsure' if m.seen else 'never_seen'
        elif m.seen:
            m.condition = MET
        else:
            m.condition, m.note = UNVERIFIED, 'never_seen'
    return measures


def _until(text):
    """``(until, until_at)`` of an end read on GitHub; a text that is not an end is not shown."""
    try:
        return parse_until(text)
    except MeasureError:
        return None, None


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str(value):
    return value if isinstance(value, str) and value else None


def status_lines(measures, now):
    """The lines of ``devloop status``: one per measure, with what, since when, by whom, why,
    until when and how it is removed."""
    lines = []
    for m in measures:
        since = stamp(m.since) if m.since else 'unknown'
        by = f' by {m.by}' if m.by else ''
        until = m.until or 'to complete'
        if m.past(now):
            until += ' (past: a notice to the operator, nothing is undone)'
        if condition(m.until):
            until += f' ({m.end_text()}'
            if m.condition == MET:
                until += ': met: a notice to the operator, nothing is undone'
            elif m.condition is not None:
                until += ': ' + m.state_text().replace('*', '')
            until += ')'
        line = (f'measure {m.key}: {m.what_text()}, since {since}{by}; why: '
                f'{m.reason or "to complete"}; until: {until}; removed with: {m.undo_text()}')
        if not (m.reason and m.until):
            line += (f'; complete it with devloop measure add {m.key} --reason <why> '
                     '--until <date or condition>')
        if m.in_force is False:
            line += (f'; no longer in force: close the record with devloop measure close '
                     f'{m.key}')
        lines.append(line)
    return lines


def _cell(value):
    return str(value).replace('|', '\\|').replace('\n', ' ')


def markdown(measures, language, now):
    """The section of the summary of ``[report] issue`` with the measures, '' without any."""
    if not measures:
        return ''
    t = TEXTS.texts(language)
    parts = [t('heading'), '', t('intro'), '', t('columns'), '|---|---|---|---|---|']
    for m in measures:
        until = _cell(m.end_text(language)) if m.until else t('missing')
        if m.past(now):
            until += ' ' + t('past')
        if m.condition is not None:
            until += ' ' + _cell(m.state_text(language))
        undo = _cell(m.undo_markdown(language))
        if m.in_force is False:
            undo = t('gone', name=m.key)
        since = stamp(m.since) if m.since else '—'
        parts.append(f'| {_cell(m.what_text(language, markdown=True))} | {since} '
                     f'| {_cell(m.reason) if m.reason else t("missing")} | {until} | {undo} |')
    return '\n'.join(parts)


def check(measures, notifier, language, now):
    """The notice of each measure in force whose end is a date already past, or a condition
    ``verify`` found met (#846), with ``notifier`` (``notify.Notifier``): its key names the
    measure and its end, so that ``devloop notify`` sends it at most once per interval while the
    measure stays. The keys sent."""
    t = TEXTS.texts(language)
    sent = []
    for m in measures:
        if m.in_force is False:
            continue
        if m.past(now):
            kind, key = 'expired', f'measure-expired:{m.key}:{m.until_at}'
        elif m.condition == MET:
            kind, key = 'met', f'measure-met:{m.key}:{m.until}'
        else:
            continue
        text = t(kind, what=m.what_text(language),
                 since=stamp(m.since) if m.since else '?', until=m.end_text(language),
                 undo=m.undo_text(language),
                 name=m.key, reason=m.reason or t('missing').strip('*'))
        notifier.notify(text, key=key)
        sent.append(key)
    return sent
