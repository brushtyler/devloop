"""The choice of the reviewers of an issue or a PR with a command or the labels (ADR 0012, P12-3).

``/devloop agent reviewers <value> [reason]``, as the first line of a comment on an issue or a PR
after the attribution header, chooses the reviewers of that issue or PR only (section 3.2, D2
(b)): ``<value>`` is a reviewer (the kind ``codex`` for the key ``codex-reviewer``, or the whole
key), a list of them separated by commas without spaces (``codex,claude``), or ``default``. The
list is the whole set and **replaces** the one in effect; ``default`` removes the set. A reason
whose first word is the name of an admitted reviewer (a kind or a whole key) is refused at once:
a list with spaces is never read as a reason (clarification 3 of the operator), and the answer
proposes the form ``codex,claude``.

A ``rev:<kind>`` label added by whoever may choose **adds** that reviewer to the set in effect,
or opens one; a label removed **removes** it; without the last one the choice goes back to the
default (section 3.1, D1 (c)). Commands and labels are applied in the order of their events.

Every event not answered yet is validated (``replay``) in two parts, with ``choice.check``, the
one function of the constraints (section 3.7), through a ``Judge``:

- the constraints of each reviewer added (admitted in ``roles.reviewers``, configured, not
  signing with a role app, not the same agent as an author): a label that breaks one is refused
  with the reason, and removed; the other events stay;
- the sufficiency for the level (how many, distinct, independent, ``provider_quorum``) of the
  whole set. A command with a list that is not enough is refused, since the list is complete. A
  set built with the labels that is not enough yet stays **pending**: the record in effect does
  not change, the labels stay, the answer says what is missing, and the set is read again at
  each change of a ``rev:`` label. While a set is pending the rounds use the record in effect, or
  the default.

The dispatcher's ``agent-choice`` record, with ``role`` ``reviewers``, is the only source of
truth: ``keys`` (the set, in the order of the pool; ``[]`` the default), ``outcome`` (``chosen``,
``refused`` or ``pending``), the scope (``issue``: only the issue or the PR ``number``,
clarification 2), who, when, the reason and the source. The labels are its projection: those of
the pending set while there is one, else those of the set in effect. On a PR without a record of
its own the set in effect is the one the issue's choice carried into the PR's marker when the PR
opened (``MARKER_FIELD``).

The choice holds from the next round (section 3.5): the round open keeps its receipt, which
records the set it used (``RECEIPT_FIELD``); the version of the policy stays that of the pool
(D7 (b)).
"""

import itertools
import re
from dataclasses import dataclass, replace

from .choice import (AUTHOR, CANDIDATE, COMMAND, CONFIGURED, DISTINCT, IMPLEMENTER_AGENT,
                     ISSUE_SCOPE, LABEL, PROJECT_SCOPE, PROVIDER_QUORUM, REVIEWERS, ROLE_APP,
                     RUNTIME, UNVERIFIABLE, check)
from .config import REVIEWER_LABEL
from .i18n import ENGLISH, Catalog

ROLE = REVIEWERS
DEFAULT_VALUE = 'default'
CHOSEN, REFUSED, PENDING = 'chosen', 'refused', 'pending'
OUTCOMES = (CHOSEN, REFUSED, PENDING)
LABELED, UNLABELED = 'labeled', 'unlabeled'
# Where the record is: an issue or a PR.
ISSUE, PR = 'issue', 'pr'
TARGETS = (ISSUE, PR)
# The color of a ``rev:`` label the projection creates (D4 (c)).
LABEL_COLOR = '1d76db'
# The longest reason a record keeps: the comment keeps the rest.
MAX_REASON = 2000
# The field of the PR's marker with the set the issue's choice carried into it, and the field of
# a round's receipt with the set the round used: ``{keys, source, scope, number}``. Neither is a
# binding field of the receipt (``policy.BINDING``).
MARKER_FIELD = 'reviewer_choice'
RECEIPT_FIELD = 'choice'
_KIND_NAME = re.compile(r'[a-z][a-z0-9_]*')
_SUFFIX = '-reviewer'
# The place in the timeline of a command whose comment the timeline read lacks: after every
# label event of its second.
_LATE = float('inf')

TEXTS = Catalog(
    en={
        'issue': 'issue',
        'pr': 'PR',
        'title_chosen': 'Reviewers of this {what}: {keys}',
        'title_default': 'Reviewers of this {what}: the default',
        'title_pending': 'Reviewers of this {what}: a set pending',
        'title_refused': 'Choice of the reviewers refused',
        'by_command': '`{by}` chose them with `/devloop agent reviewers` of {at}',
        'by_label': '`{by}` added the label `{label}` at {at}',
        'by_unlabel': '`{by}` removed the label `{label}` at {at}',
        'chosen': ('{how}. Scope: only #{number}. devloop shows the choice with the labels '
                   '{labels}.'),
        'default': ('{how}. Scope: only #{number}. Each round chooses its reviewers as for any '
                    'PR: from the runtime default of the project, if any, otherwise from the pool '
                    '`roles.reviewers`.'),
        'pending': ('{how}. Scope: only #{number}. The set {keys} is not enough yet: {missing}. '
                    'The choice in effect does not change and stays {current}: the rounds use '
                    'it. The labels stay, and devloop reads the set again at each change of a '
                    '`rev:` label.'),
        'reason': 'Reason: {reason}',
        'labels_changed': ('devloop changed the `rev:` labels to show the choice: {changes}.'),
        'holds_issue': ('The choice passes to the PR of this issue when it opens, in its '
                        'marker; a PR already open keeps its own.'),
        'holds_pr': ('It holds from the next round: an open round keeps the reviewers of its '
                     'receipt, and no approval already given is voided.'),
        'refused': ('The {what} of `{by}` of {at} does not change the choice: {why}. Scope: only '
                    '#{number}. The choice in effect stays {current}.'),
        'what_command': 'command `/devloop agent reviewers`',
        'what_label': 'label `{label}`',
        'current_default': 'the default',
        'list_spaces': ('the reason begins with `{word}`, the name of an admitted reviewer: a '
                        'list of reviewers is written with commas and without spaces, such as '
                        '`/devloop agent reviewers {value}`'),
        'malformed': ('the command is written as `/devloop agent reviewers <agents> [reason]`, '
                      'with the kinds of the agents (`codex`) or their whole keys '
                      '(`codex-reviewer`), separated by commas without spaces (`codex,claude`), '
                      'or `default`'),
        'role_pr': ('on a PR this command chooses only the implementer or the reviewers: '
                    '`/devloop agent implementer <agent> [reason]` or `/devloop agent reviewers '
                    '<agents> [reason]`'),
        'not_selectable': ('`{value}` is not a key of the form `<kind>-reviewer`, and only such a '
                           'key is chosen for an issue or a PR'),
        'not_in_pool': '`{agent}` is not among the admitted reviewers (`roles.reviewers`)',
        'not_configured': '`{agent}` is not configured',
        'role_app': '`{agent}` signs with a role app, which does not review',
        'same_implementer': ('`{agent}` is the same agent as the implementer, or as another '
                             'author of the code'),
        'author': ('`{agent}` is the same agent as an author of the code, or not independent of '
                   'one'),
        'unverifiable': ('a marker of the PR does not record who wrote the code: the '
                         'independence of `{agent}` cannot be verified'),
        'insufficient': 'the list is not enough for level {level}: {missing}',
        'second': ('at level 2 a second reviewer is needed, distinct from `{agent}` and '
                   'independent of the authors of the code'),
        'count': ('at level {level} {level} reviewers that meet the constraints are needed, and '
                  'the set has {count}'),
        'not_distinct': ('the reviewers of the set are not distinct: another identity and another '
                         'model are needed'),
        'provider_quorum': ('no reviewer of the set is of a provider other than every author\'s '
                            '(`provider_quorum`)'),
        'superseded': 'a later choice, of {at}, already replaced it',
        'label_description': 'Reviewer of the issue or the PR: {agent} (/devloop agent reviewers)',
    },
    it={
        'issue': 'issue',
        'pr': 'PR',
        'title_chosen': 'Reviewer di questa {what}: {keys}',
        'title_default': 'Reviewer di questa {what}: quelli di default',
        'title_pending': 'Reviewer di questa {what}: un insieme in sospeso',
        'title_refused': 'Scelta dei reviewer rifiutata',
        'by_command': '`{by}` li ha scelti con `/devloop agent reviewers` del {at}',
        'by_label': '`{by}` ha messo la label `{label}` il {at}',
        'by_unlabel': '`{by}` ha tolto la label `{label}` il {at}',
        'chosen': ('{how}. Portata: solo per #{number}. devloop mostra la scelta con le label '
                   '{labels}.'),
        'default': ('{how}. Portata: solo per #{number}. Ogni round sceglie i suoi reviewer come '
                    'per ogni PR: dal default a runtime del progetto, se c\'è, altrimenti dal pool '
                    '`roles.reviewers`.'),
        'pending': ('{how}. Portata: solo per #{number}. L\'insieme {keys} non basta ancora: '
                    '{missing}. La scelta in vigore non cambia e resta {current}: i round usano '
                    'quella. Le label restano, e devloop rilegge l\'insieme a ogni cambio di una '
                    'label `rev:`.'),
        'reason': 'Motivo: {reason}',
        'labels_changed': ('devloop ha cambiato le label `rev:` per mostrare la scelta: '
                           '{changes}.'),
        'holds_issue': ('La scelta passa alla PR di questa issue alla sua apertura, nel marker; '
                        'una PR già aperta tiene la sua.'),
        'holds_pr': ('Vale dal prossimo round: un round aperto tiene i reviewer della sua '
                     'ricevuta, e nessuna approvazione già data è invalidata.'),
        'refused': ('{what} di `{by}` del {at} non cambia la scelta: {why}. Portata: solo per '
                    '#{number}. La scelta in vigore resta {current}.'),
        'what_command': 'Il comando `/devloop agent reviewers`',
        'what_label': 'La label `{label}`',
        'current_default': 'quella di default',
        'list_spaces': ('il motivo comincia con `{word}`, il nome di un reviewer ammesso: una '
                        'lista di reviewer si scrive con le virgole e senza spazi, per esempio '
                        '`/devloop agent reviewers {value}`'),
        'malformed': ('il comando si scrive `/devloop agent reviewers <agent> [motivo]`, con i '
                      'tipi degli agent (`codex`) o le loro chiavi intere (`codex-reviewer`), '
                      'separati da virgole senza spazi (`codex,claude`), oppure `default`'),
        'role_pr': ('su una PR questo comando sceglie solo l\'implementer o i reviewer: '
                    '`/devloop agent implementer <agent> [motivo]` oppure `/devloop agent '
                    'reviewers <agent> [motivo]`'),
        'not_selectable': ('`{value}` non è una chiave della forma `<kind>-reviewer`, e solo una '
                           'chiave così si sceglie per un\'issue o una PR'),
        'not_in_pool': '`{agent}` non è fra i reviewer ammessi (`roles.reviewers`)',
        'not_configured': '`{agent}` non è configurato',
        'role_app': '`{agent}` firma con un\'app di ruolo, che non fa review',
        'same_implementer': ('`{agent}` è lo stesso agent dell\'implementer, o di un altro '
                             'autore del codice'),
        'author': ('`{agent}` è lo stesso agent di un autore del codice, o non ne è '
                   'indipendente'),
        'unverifiable': ('un marker della PR non registra chi ha scritto il codice: '
                         'l\'indipendenza di `{agent}` non è verificabile'),
        'insufficient': 'la lista non basta per il livello {level}: {missing}',
        'second': ('al livello 2 serve un secondo reviewer, distinto da `{agent}` e indipendente '
                   'dagli autori del codice'),
        'count': ('al livello {level} servono {level} reviewer che rispettano i vincoli, e '
                  'l\'insieme ne ha {count}'),
        'not_distinct': ('i reviewer dell\'insieme non sono distinti: servono un\'altra identità e '
                         'un altro modello'),
        'provider_quorum': ('nessun reviewer dell\'insieme è di un fornitore diverso da quello di '
                            'ogni autore (`provider_quorum`)'),
        'superseded': 'una scelta successiva, del {at}, l\'ha già sostituita',
        'label_description': ('Reviewer dell\'issue o della PR: {agent} (/devloop agent '
                              'reviewers)'),
    },
)


def kind_of(key):
    """The kind a ``rev:`` label names for ``key`` (``codex-reviewer`` → ``codex``)."""
    return key[:-len(_SUFFIX)] if key.endswith(_SUFFIX) else key


def label_of(key):
    """The ``rev:`` label of ``key``."""
    return f'{REVIEWER_LABEL}{kind_of(key)}'


def admitted_names(cfg):
    """The names a reason may not begin with (clarification 3): those of the admitted reviewers
    (``roles.reviewers``) and of every other agent configured, each key and its kind, so that
    ``codex claude`` is never read as ``codex`` with the reason ``claude``, whatever role
    ``claude`` has."""
    names = set()
    for key in (*cfg.pool(), *cfg.agents):
        names.add(key.lower())
        names.add(key.lower().rsplit('-', 1)[0])
        if key in cfg.agents:
            names.add(cfg.agent(key).kind.lower())
    return names


def ordered(cfg, keys):
    """``keys`` without repetitions, in the order of the pool; those outside it last."""
    pool = list(cfg.pool())
    keys = list(dict.fromkeys(keys))
    return [k for k in pool if k in keys] + [k for k in keys if k not in pool]


def _key_of(value):
    """``(key, problem)`` of ``value``: the key it names, or the text key of why none."""
    value = value.strip().lower()
    if value.endswith(_SUFFIX) and _KIND_NAME.fullmatch(value[:-len(_SUFFIX)]):
        return value, ''
    if _KIND_NAME.fullmatch(value):
        return f'{value}{_SUFFIX}', ''
    return '', 'not_selectable'


_AGENT_RULES = {CONFIGURED: 'not_configured', ROLE_APP: 'role_app',
                IMPLEMENTER_AGENT: 'same_implementer', AUTHOR: 'author',
                UNVERIFIABLE: 'unverifiable'}
_GROUP_RULES = {DISTINCT: 'not_distinct', PROVIDER_QUORUM: 'provider_quorum'}


@dataclass(frozen=True)
class Judge:
    """The constraints of a set of reviewers for an issue or a PR (section 3.7): ``context`` the
    ``choice.ReviewContext`` of the round the set is for (its ``level``, the implementer and the
    authors), as the selection would read them now; ``t`` the texts of the answer."""
    cfg: object
    context: object
    t: object

    @property
    def level(self):
        return self.context.level

    def agent(self, key):
        """Why reviewer ``key`` breaks a constraint of its own, '' when it meets them."""
        if key not in self.cfg.pool():
            return self.t('not_in_pool', agent=key)
        verdict = check(self.cfg, REVIEWERS, [key], replace(self.context, stage=CANDIDATE))
        if verdict:
            return ''
        rule = _AGENT_RULES.get(verdict.rule)
        return self.t(rule, agent=key) if rule else verdict.reason

    def missing(self, keys):
        """What the set ``keys`` lacks for the level, '' when it is enough: a group of as many
        reviewers of it as the level, in the order of the pool, that meets every constraint
        together."""
        ok = [key for key in ordered(self.cfg, keys) if not self.agent(key)]
        level = self.level
        verdict = None
        for group in itertools.combinations(ok, level):
            verdict = check(self.cfg, REVIEWERS, list(group), self.context)
            if verdict:
                return ''
        if len(ok) < level:
            if level == 2 and len(ok) == 1:
                return self.t('second', agent=ok[0])
            return self.t('count', level=level, count=len(ok))
        rule = _GROUP_RULES.get(verdict.rule)
        return self.t(rule) if rule else verdict.reason


def resolve_command(cfg, command, judge, target):
    """``(keys, why)`` of a ``agentchoice.Command`` on a ``target``: the set it chooses (``[]``
    for ``default``), or why it is refused."""
    t = judge.t
    if command.role != ROLE:
        return [], t('role_pr') if target == PR else t('malformed')
    if not command.value:
        return [], t('malformed')
    words = command.reason.split(None, 1)
    first = words[0].strip('.,;:!?()[]"\'`').lower() if words else ''
    if first and first in admitted_names(cfg):
        # Clarification 3: a list with spaces is never read as a reason.
        return [], t('list_spaces', word=first, value=f'{command.value},{first}')
    if command.value.lower() == DEFAULT_VALUE:
        return [], ''
    keys = []
    for part in command.value.split(','):
        if not part:
            return [], t('malformed')
        key, problem = _key_of(part)
        if problem:
            return [], t(problem, value=part)
        keys.append(key)
    keys = ordered(cfg, keys)
    for key in keys:
        why = judge.agent(key)
        if why:
            return [], why
    missing = judge.missing(keys)
    if missing:
        return [], t('insufficient', level=judge.level, missing=missing)
    return keys, ''


def valid_set(value):
    """The set of a marker's ``MARKER_FIELD`` or of a receipt's ``RECEIPT_FIELD``: ``{keys,
    source, scope, number}`` with at least one key; or, in a receipt or as the set a round uses,
    the runtime default of the reviewers of the project (ADR 0012, P12-5,
    ``choice.runtime_set``): ``{keys, source, scope}`` with source ``runtime default`` and scope
    ``project``. None for anything else."""
    if not isinstance(value, dict):
        return None
    keys, number = value.get('keys'), value.get('number')
    if not (isinstance(keys, list) and keys and all(isinstance(k, str) and k for k in keys)):
        return None
    if (value.get('source') == RUNTIME and value.get('scope') == PROJECT_SCOPE
            and 'number' not in value):
        return value
    if (value.get('source') in (COMMAND, LABEL) and value.get('scope') == ISSUE_SCOPE
            and isinstance(number, int) and not isinstance(number, bool) and number > 0):
        return value
    return None


def chosen_set(record):
    """The set of the record ``record`` in effect, as ``MARKER_FIELD`` and ``RECEIPT_FIELD``
    keep it; None for the default."""
    if record is None or not record.get('keys'):
        return None
    return {'keys': list(record['keys']), 'source': record['source'], 'scope': ISSUE_SCOPE,
            'number': record['number']}


def in_effect(records):
    """The record in effect: the latest ``chosen`` one, or None."""
    return next((r for r in reversed(records) if r.get('outcome') == CHOSEN), None)


def pending_set(records):
    """The set pending after ``records``, or None: a ``pending`` record opens it, until a
    ``chosen`` record or a command, even refused, closes it. A refused label leaves it."""
    keys = None
    for record in records:
        if record.get('outcome') == PENDING:
            keys = list(record['keys'])
        elif record.get('outcome') == CHOSEN or record.get('source') == COMMAND:
            keys = None
    return keys


def effect_keys(records, base=None):
    """The keys in effect: those of the record in effect (``[]`` for the default), or, without
    one, those of ``base`` (the set the issue carried into the PR's marker, ``valid_set``)."""
    record = in_effect(records)
    if record is not None:
        return list(record['keys'])
    return list(base['keys']) if base else []


def effect_set(records, base=None):
    """The set in effect as ``MARKER_FIELD`` keeps it, or None for the default: that of the
    record in effect, or, without one, ``base``."""
    record = in_effect(records)
    return chosen_set(record) if record is not None else base


def working_keys(records, base=None):
    """The set a label changes: the pending one if any, else the one in effect."""
    keys = pending_set(records)
    return keys if keys is not None else effect_keys(records, base)


def projection(records, base=None):
    """The ``rev:`` labels the records show: those of the pending set while there is one, else
    those of the set in effect."""
    return {label_of(key) for key in working_keys(records, base)}


def _answered(records):
    comments, events = set(), set()
    for record in records:
        if record.get('source') == COMMAND:
            comments.add(record.get('comment'))
        else:
            events.add((record.get('label'), record.get('event'), record.get('at'),
                        record.get('by')))
    return comments, events


def pending(records, commands, events):
    """The events not answered yet, oldest first, as ``(at, seq, kind, data)``: the commands no
    record names, and the label events at or after the latest record that no record answers.
    The events of the same second keep the order of the timeline (``seq``); a command without
    it comes after the label events of its second."""
    comments, answered = _answered(records)
    mark = max((r.get('at') or '' for r in records), default='')
    found = [(c['at'], c.get('seq', _LATE), COMMAND, c) for c in commands
             if c['id'] not in comments]
    found += [(e['at'], e.get('seq', i), LABEL, e) for i, e in enumerate(events)
              if e['at'] >= mark
              and (e['label'], e['event'], e['at'], e['by']) not in answered]
    return sorted(found, key=lambda item: (item[0], item[1]))


def replay(cfg, number, target, records, commands, events, may_choose, judge, base=None):
    """``(written, ignored)``: the records to write for the events not answered yet
    (``pending``), in their order; and the commands of whoever may not choose, ignored, for the
    log. ``commands``: the ``/devloop agent`` commands for the reviewers (``{id, by, at,
    command}``); ``events``: the ``labeled`` and ``unlabeled`` events of the ``rev:`` labels
    (``{event, label, by, at}``); ``base``: the set the issue carried into the PR's marker. A
    label that does not change the set (one already in it, the removal of one not in it)
    writes nothing."""
    t = judge.t
    done = list(records)
    mark = max((r.get('at') or '' for r in records), default='')
    written, ignored = [], []
    for at, _, kind, data in pending(records, commands, events):
        if not may_choose(data['by']):
            if kind == COMMAND:
                ignored.append(data)
            continue
        record = {'role': ROLE, 'scope': ISSUE_SCOPE, 'target': target, 'number': number,
                  'by': data['by'], 'at': at, 'missing': ''}
        working = working_keys(done, base)
        if kind == COMMAND:
            record.update(source=COMMAND, comment=data['id'],
                          reason=data['command'].reason[:MAX_REASON])
            if at < mark:
                keys, why = [], t('superseded', at=mark)
            else:
                keys, why = resolve_command(cfg, data['command'], judge, target)
            missing = ''
        else:
            record.update(source=LABEL, label=data['label'], event=data['event'], reason='')
            key, problem = _key_of(data['label'][len(REVIEWER_LABEL):])
            if data['event'] == LABELED:
                why = t(problem, value=data['label']) if problem else judge.agent(key)
                if not why and key in working:
                    continue
                keys = [] if why else ordered(cfg, working + [key])
            else:
                if problem or key not in working:
                    continue
                why, keys = '', [k for k in working if k != key]
            missing = judge.missing(keys) if keys and not why else ''
        if why:
            record.update(keys=[], outcome=REFUSED, refusal=why)
        elif missing:
            record.update(keys=keys, outcome=PENDING, refusal='', missing=missing)
        else:
            record.update(keys=keys, outcome=CHOSEN, refusal='')
        mark = max(mark, at)
        done.append(record)
        written.append(record)
    return written, ignored


def _keys_text(keys):
    return ', '.join(f'`{k}`' for k in keys)


def response(record, records, base=None, changes=(), language=ENGLISH):
    """The Markdown of the dispatcher's answer to ``record``: ``records`` every record up to it
    included, ``base`` the set carried into the PR's marker, ``changes`` the ``rev:`` labels
    devloop added (``+name``) or removed (``-name``)."""
    t = TEXTS.texts(language)
    at, by, number = record['at'], record['by'], record['number']
    what = t(record['target'])
    now = effect_keys(records, base)
    current = _keys_text(now) if now else t('current_default')
    if record['outcome'] == REFUSED:
        source = (t('what_command') if record['source'] == COMMAND
                  else t('what_label', label=record['label']))
        text = (f'## {t("title_refused")}\n\n'
                + t('refused', what=source, by=by, at=at, why=record['refusal'],
                    number=number, current=current))
    else:
        if record['source'] == COMMAND:
            how = t('by_command', by=by, at=at)
        elif record.get('event') == UNLABELED:
            how = t('by_unlabel', by=by, at=at, label=record['label'])
        else:
            how = t('by_label', by=by, at=at, label=record['label'])
        if record['outcome'] == PENDING:
            text = (f'## {t("title_pending", what=what)}\n\n'
                    + t('pending', how=how, number=number, keys=_keys_text(record['keys']),
                        missing=record['missing'], current=current))
        elif record['keys']:
            text = (f'## {t("title_chosen", what=what, keys=_keys_text(record["keys"]))}\n\n'
                    + t('chosen', how=how, number=number,
                        labels=', '.join(f'`{label_of(k)}`' for k in record['keys'])))
        else:
            text = f'## {t("title_default", what=what)}\n\n' + t('default', how=how,
                                                                  number=number)
        if record['outcome'] == CHOSEN:
            text += ' ' + t('holds_issue' if record['target'] == ISSUE else 'holds_pr')
    if record.get('reason'):
        text += '\n\n' + t('reason', reason=record['reason'])
    if changes:
        text += '\n\n' + t('labels_changed', changes=', '.join(f'`{c}`' for c in changes))
    return text + '\n'


def status_lines(number, target, records, labels, base=None):
    """The lines of ``devloop status`` of the reviewers chosen for issue or PR ``number``: the
    set in effect with its source and scope, when there is one; the pending set with what it
    lacks; and one line for each ``rev:`` label that does not show the records, which the next
    tick settles."""
    lines = []
    record = in_effect(records)
    name = f'{"PR" if target == PR else "issue"} #{number}'
    if record is not None and record['keys']:
        lines.append(f'reviewers of {name}: {", ".join(record["keys"])}, source '
                     f'{record["source"]}, scope only #{number}')
    elif record is None and base:
        lines.append(f'reviewers of {name}: {", ".join(base["keys"])}, source {base["source"]} '
                     f'on issue #{base["number"]}, carried into the PR\'s marker, scope only '
                     f'#{base["number"]} and its PR')
    keys = pending_set(records)
    if keys is not None:
        why = next((r['missing'] for r in reversed(records) if r.get('outcome') == PENDING), '')
        lines.append(f'reviewers of {name}: set {", ".join(keys)} pending: {why}; the rounds use '
                     'the set in effect')
    want = projection(records, base)
    present = {n for n in labels if n.startswith(REVIEWER_LABEL)}
    lines += [f'{name}: label {n} without the agent-choice record that shows it: the next tick '
              'reads it as a request, or removes it' for n in sorted(present - want)]
    lines += [f'{name}: the agent-choice records show the label {n}, which is missing: the next '
              'tick adds it' for n in sorted(want - present)]
    return lines


def valid(record):
    """The structure of an ``agent-choice`` record of the reviewers (``markdown.read_marker``)."""
    def text(name):
        return isinstance(record.get(name), str)
    number, keys = record.get('number'), record.get('keys')
    outcome = record.get('outcome')
    base = (record.get('role') == ROLE and record.get('scope') == ISSUE_SCOPE
            and record.get('target') in TARGETS
            and isinstance(number, int) and not isinstance(number, bool) and number > 0
            and isinstance(keys, list) and all(isinstance(k, str) and k for k in keys)
            and text('by') and text('at') and text('reason') and text('refusal')
            and text('missing') and outcome in OUTCOMES and record.get('source') in (COMMAND, LABEL)
            and (bool(record['refusal']) and not keys if outcome == REFUSED
                 else not record['refusal'])
            and (bool(record['missing']) and bool(keys) if outcome == PENDING
                 else not record['missing']))
    if not base:
        return False
    if record['source'] == COMMAND:
        comment = record.get('comment')
        return (isinstance(comment, int) and not isinstance(comment, bool) and comment > 0
                and outcome != PENDING)
    return (text('label') and record['label'].startswith(REVIEWER_LABEL)
            and record.get('event') in (LABELED, UNLABELED))
