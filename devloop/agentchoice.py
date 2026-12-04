"""The choice of the implementer of an issue with a command or a label (ADR 0012, P12-2).

``/devloop agent implementer <value> [reason]``, as the first line of a comment on an issue after
the attribution header, chooses the implementer of that issue only (section 3.2, D2 (b)):
``<value>`` is the kind of an implementer (``codex``, for the key ``codex-implementer``), the
whole key (``codex-implementer``), or ``default``, which removes the choice. The reason is the
rest of the first line and the lines below. A key that does not follow ``<kind>-implementer`` is
not chosen for an issue. A reason whose first word is the name of an admitted agent (a kind or a
whole key) is refused at once, before any constraint: the implementer is one agent only
(clarification 3 of the operator).

The dispatcher's ``agent-choice`` record on the issue is the only source of truth (section 3.1,
D1 (c)): role, key ('' for the default), scope (``issue``: only this issue, clarification 2),
who, when, reason, source (``command`` or ``label``) and outcome. An ``impl:<kind>`` label added
by whoever may choose is a request with source ``label``, validated in the same way, and the
label of the choice in effect removed by whoever may choose counts as ``default``; the latest
event, command or label, decides, in the order of the timeline. ``replay`` turns the events not
answered yet into the records to write, in their order; ``projection`` is the ``impl:`` label
the record in effect shows. The migration of the labels of before: for an issue without any
record, the ``impl:`` labels it had before the second the dispatcher first answered the choices
(``start``), each counted by the rules of before (its latest ``labeled`` event comes from
whoever may choose), are requests with source ``label``; every event of that second or later is
a request like any other, replayed in its order.

Every choice passes ``choice.check`` when it is made; the takeover checks the record in effect
again, with the outcome of before (``planning.implementer_decision``).

On an open PR (ADR 0012, P12-6, section 3.5, D9 (b)) the same command, only of the trusted users
(D8 (a)), changes the implementer of that PR from its next fix or sync, never during a turn:
``default`` goes back to the implementer of the PR's marker. Each command gets an
``agent-choice`` record on the PR (``pr_replay``), with ``target`` ``pr``: the implementer after
it (``key``), and, when it changes, the implementer it replaces (``replaced``) with its profile
(``replaced_profile``, None when it cannot be known), so that the profile of every implementer of
the PR stays: the initial one in the PR's marker, those of the fixes and of the syncs in their
records, and those replaced in these records. No record removes one. The PR's ``impl:`` labels are
not read: the record is the only source.
"""

import re
from dataclasses import dataclass

from .choice import COMMAND, CONFIGURED, IMPLEMENTER, ISSUE_SCOPE, LABEL, PREFLIGHT, check
from .config import IMPLEMENTER_LABEL
from .i18n import ENGLISH, Catalog
from .policy import valid_profile

KIND = 'agent-choice'           # the kind of the dispatcher's record
COMMAND_NAME = 'agent'          # /devloop agent <role> <value> [reason]
ROLE = IMPLEMENTER
DEFAULT_VALUE = 'default'
SOURCES = (COMMAND, LABEL)
CHOSEN, REFUSED = 'chosen', 'refused'
OUTCOMES = (CHOSEN, REFUSED)
LABELED, UNLABELED = 'labeled', 'unlabeled'
# The color of an ``impl:`` label the projection creates (D4 (c)).
LABEL_COLOR = '5319e7'
# The longest reason a record keeps: the comment keeps the rest.
MAX_REASON = 2000
_KIND_NAME = re.compile(r'[a-z][a-z0-9_]*')
_SUFFIX = f'-{IMPLEMENTER}'
# The place in the timeline of a command whose comment the timeline read lacks: after every
# label event of its second (``pending``).
_LATE = float('inf')

TEXTS = Catalog(
    en={
        'title_chosen': 'Implementer of this issue: `{agent}`',
        'title_default': 'Implementer of this issue: the default',
        'title_refused': 'Choice of the implementer refused',
        'by_command': '`{by}` chose it with `/devloop agent implementer` of {at}',
        'by_label': '`{by}` chose it with the label `{label}` of {at}',
        'by_unlabel': '`{by}` removed the label `{label}` of the choice in effect at {at}',
        'by_migration': ('the label `{label}` of `{by}` of {at}, which chose the implementer '
                         'before the `/devloop agent` command, counts as this choice'),
        'chosen': ('{how}. Scope: only #{issue}. devloop shows the choice with the label '
                   '`{label}`.'),
        'default': ('{how}. Scope: only #{issue}. The takeover chooses the implementer as for any '
                    'issue: the runtime default of the project, if any, otherwise an area label '
                    'of `[roles.implementers]`, otherwise `roles.implementer`.'),
        'reason': 'Reason: {reason}',
        'removed': ('devloop removed the `impl:` labels that do not show the choice in effect: '
                    '{labels}.'),
        'holds': ('The implementer is fixed at the takeover: an implementation already started '
                  'and an open PR keep theirs.'),
        'refused': ('The {what} of `{by}` of {at} does not change the choice: {why}. Scope: only '
                    '#{issue}. The choice in effect stays {current}.'),
        'what_command': 'command `/devloop agent implementer`',
        'what_label': 'label `{label}`',
        'current_key': '`{agent}`',
        'current_default': 'the default',
        'one_agent': ('the reason begins with `{word}`, the name of an admitted agent: the '
                      'implementer is one agent only. Write `/devloop agent implementer <agent> '
                      '[reason]` with a single agent, such as `/devloop agent implementer '
                      '{value}`'),
        'one_agent_list': ('`{value}` names more than one agent: the implementer is one agent '
                           'only. Write `/devloop agent implementer <agent> [reason]` with a '
                           'single agent'),
        'malformed': ('the command is written as `/devloop agent implementer <agent> [reason]`, '
                      'with the kind of the agent (`codex`), its whole key '
                      '(`codex-implementer`) or `default`'),
        'role': ('on an issue this command chooses only the implementer or the reviewers: '
                 '`/devloop agent implementer <agent> [reason]` or `/devloop agent reviewers '
                 '<agents> [reason]`'),
        'not_selectable': ('`{value}` is not a key of the form `<kind>-implementer`, and only '
                           'such a key is chosen for an issue'),
        'not_configured': '`{agent}` is not configured',
        'same_agent': ('`{agent}` is the same agent as the readiness check (`{preflight}`), which '
                       'may not implement'),
        'superseded': 'a later choice, of {at}, already replaced it',
        'label_description': 'Implementer of the issue: {agent} (/devloop agent implementer)',
        # On an open PR (P12-6).
        'pr_title_chosen': 'Implementer of this PR: `{agent}`',
        'pr_title_refused': 'Change of the implementer of this PR refused',
        'pr_chosen': ('{how}. Scope: only #{number}. It replaces `{replaced}`{profile}. It holds '
                      'from the next fix or sync of this PR: a turn already running keeps its '
                      'agent.'),
        'pr_default': ' (back to the implementer of the PR\'s marker)',
        'pr_profile': ', whose profile ({profile}) this record keeps',
        'pr_no_profile': (', whose profile is not known: until it is, the independence of the '
                          'reviewers of this PR cannot be verified'),
        'pr_authors': ('Every implementer of this PR stays among the authors of its code: no '
                       'reviewer of this PR, at any level, is the same agent as any of them.'),
        'pr_refused': ('The command `/devloop agent implementer` of `{by}` of {at} does not change '
                       'the implementer: {why}. Scope: only #{number}. The implementer stays '
                       '`{current}`.'),
        'pr_same': '`{agent}` is already the implementer of this PR',
        'pr_reviewers': ('with `{agent}` among the authors of the code, the next round of this PR '
                         'would have no reviewer: {problem}'),
        'pr_note': ('Note: {note}. Unless the reviewers change, the next round goes to the '
                    'operator.'),
    },
    it={
        'title_chosen': 'Implementer di questa issue: `{agent}`',
        'title_default': 'Implementer di questa issue: quello di default',
        'title_refused': 'Scelta dell\'implementer rifiutata',
        'by_command': '`{by}` l\'ha scelto con `/devloop agent implementer` del {at}',
        'by_label': '`{by}` l\'ha scelto con la label `{label}` del {at}',
        'by_unlabel': ('`{by}` ha tolto la label `{label}` della scelta in vigore il {at}'),
        'by_migration': ('la label `{label}` di `{by}` del {at}, che sceglieva l\'implementer '
                         'prima del comando `/devloop agent`, vale come questa scelta'),
        'chosen': ('{how}. Portata: solo per #{issue}. devloop mostra la scelta con la label '
                   '`{label}`.'),
        'default': ('{how}. Portata: solo per #{issue}. La presa in carico sceglie l\'implementer '
                    'come per ogni issue: il default a runtime del progetto, se c\'è, altrimenti '
                    'una label d\'area di `[roles.implementers]`, altrimenti '
                    '`roles.implementer`.'),
        'reason': 'Motivo: {reason}',
        'removed': ('devloop ha tolto le label `impl:` che non mostrano la scelta in vigore: '
                    '{labels}.'),
        'holds': ('L\'implementer si fissa alla presa in carico: un\'implementazione già '
                  'iniziata e una PR aperta tengono il loro.'),
        'refused': ('{what} di `{by}` del {at} non cambia la scelta: {why}. Portata: solo per '
                    '#{issue}. La scelta in vigore resta {current}.'),
        'what_command': 'Il comando `/devloop agent implementer`',
        'what_label': 'La label `{label}`',
        'current_key': '`{agent}`',
        'current_default': 'quella di default',
        'one_agent': ('il motivo comincia con `{word}`, il nome di un agent ammesso: '
                      'l\'implementer è un solo agent. Scrivere `/devloop agent implementer '
                      '<agent> [motivo]` con un solo agent, per esempio `/devloop agent '
                      'implementer {value}`'),
        'one_agent_list': ('`{value}` nomina più di un agent: l\'implementer è un solo agent. '
                           'Scrivere `/devloop agent implementer <agent> [motivo]` con un solo '
                           'agent'),
        'malformed': ('il comando si scrive `/devloop agent implementer <agent> [motivo]`, con il '
                      'tipo dell\'agent (`codex`), la sua chiave intera (`codex-implementer`) '
                      'oppure `default`'),
        'role': ('su un\'issue questo comando sceglie solo l\'implementer o i reviewer: '
                 '`/devloop agent implementer <agent> [motivo]` oppure `/devloop agent reviewers '
                 '<agent> [motivo]`'),
        'not_selectable': ('`{value}` non è una chiave della forma `<kind>-implementer`, e solo '
                           'una chiave così si sceglie per un\'issue'),
        'not_configured': '`{agent}` non è configurato',
        'same_agent': ('`{agent}` è lo stesso agent del controllo di prontezza (`{preflight}`), che '
                       'non può implementare'),
        'superseded': 'una scelta successiva, del {at}, l\'ha già sostituita',
        'label_description': 'Implementer dell\'issue: {agent} (/devloop agent implementer)',
        # Su una PR aperta (P12-6).
        'pr_title_chosen': 'Implementer di questa PR: `{agent}`',
        'pr_title_refused': 'Cambio dell\'implementer di questa PR rifiutato',
        'pr_chosen': ('{how}. Portata: solo per #{number}. Sostituisce `{replaced}`{profile}. '
                      'Vale dal prossimo fix o dalla prossima sync di questa PR: un turno già in '
                      'corso tiene il suo agent.'),
        'pr_default': ' (si torna all\'implementer del marker della PR)',
        'pr_profile': ', di cui questo record conserva il profilo ({profile})',
        'pr_no_profile': (', di cui il profilo non è noto: finché non lo è, l\'indipendenza dei '
                          'reviewer di questa PR non è verificabile'),
        'pr_authors': ('Ogni implementer di questa PR resta fra gli autori del suo codice: nessun '
                       'reviewer di questa PR, a qualunque livello, è lo stesso agent di uno di '
                       'loro.'),
        'pr_refused': ('Il comando `/devloop agent implementer` di `{by}` del {at} non cambia '
                       'l\'implementer: {why}. Portata: solo per #{number}. L\'implementer resta '
                       '`{current}`.'),
        'pr_same': '`{agent}` è già l\'implementer di questa PR',
        'pr_reviewers': ('con `{agent}` fra gli autori del codice, il prossimo round di questa PR '
                         'non avrebbe reviewer: {problem}'),
        'pr_note': ('Nota: {note}. Se i reviewer non cambiano, il prossimo round va '
                    'all\'operatore.'),
    },
)


@dataclass(frozen=True)
class Command:
    """A ``/devloop agent`` command: ``role`` and ``value`` ('' when missing) and ``reason``,
    the rest of the first line and the lines below."""
    role: str
    value: str
    reason: str


def parse_command(body):
    """The ``Command`` of a comment whose first line after the attribution header is
    ``/devloop agent …``; None for any other comment."""
    lines = (body or '').strip().splitlines()
    while lines and (not lines[0].strip() or lines[0].strip().startswith('>')):
        lines.pop(0)
    if not lines:
        return None
    tokens = lines[0].strip().split(None, 4)
    if len(tokens) < 2 or tokens[0] != '/devloop' or tokens[1] != COMMAND_NAME:
        return None
    role = tokens[2] if len(tokens) > 2 else ''
    value = tokens[3] if len(tokens) > 3 else ''
    reason = '\n'.join([tokens[4] if len(tokens) > 4 else '', *lines[1:]]).strip()
    return Command(role, value, reason)


def kind_of(key):
    """The kind an ``impl:`` label names for ``key`` (``codex-implementer`` → ``codex``)."""
    return key[:-len(_SUFFIX)] if key.endswith(_SUFFIX) else key


def label_of(key):
    """The ``impl:`` label of ``key``, '' for the default."""
    return f'{IMPLEMENTER_LABEL}{kind_of(key)}' if key else ''


def admitted_keys(cfg):
    """The keys admitted to implement (section 2): ``roles.implementer``, the keys of
    ``[roles.implementers]``, every ``<kind>-implementer``."""
    return ({cfg.implementer} | {key for _, key in cfg.implementers}
            | {key for key in cfg.agents if key.endswith(_SUFFIX)})


def admitted_names(cfg):
    """The names of the agents admitted to implement (``admitted_keys``): each key and its
    kind."""
    names = set()
    for key in admitted_keys(cfg):
        names.add(key.lower())
        if key in cfg.agents:
            names.add(cfg.agent(key).kind.lower())
        names.add(kind_of(key).lower())
    return names


def _key_of(value):
    """``(key, problem)`` of ``value``: the key it names, or the text key of why none."""
    value = value.strip().lower()
    if value.endswith(_SUFFIX) and _KIND_NAME.fullmatch(value[:-len(_SUFFIX)]):
        return value, ''
    if _KIND_NAME.fullmatch(value):
        return f'{value}{_SUFFIX}', ''
    return '', 'not_selectable'


def _verdict(cfg, key, t):
    """Why ``key`` breaks a constraint of section 3.7 (``choice.check``), '' when it holds."""
    verdict = check(cfg, IMPLEMENTER, key)
    if verdict:
        return ''
    if verdict.rule == CONFIGURED:
        return t('not_configured', agent=key)
    if verdict.rule == PREFLIGHT:
        return t('same_agent', agent=key, preflight=cfg.preflight)
    return verdict.reason


def resolve_command(cfg, command, t):
    """``(key, why)`` of a ``Command``: ``key`` the implementer it chooses ('' for
    ``default``), or ``why`` it is refused, in the language of ``t``."""
    if command.role != ROLE:
        return '', t('role')
    if not command.value:
        return '', t('malformed')
    words = command.reason.split(None, 1)
    first = words[0].strip('.,;:!?()[]"\'`').lower() if words else ''
    names = admitted_names(cfg)
    if first and first in names:
        # Clarification 3: a list with spaces is never read as a reason.
        return '', t('one_agent', word=first, value=command.value)
    if ',' in command.value:
        return '', t('one_agent_list', value=command.value)
    if command.value.lower() == DEFAULT_VALUE:
        return '', ''
    key, problem = _key_of(command.value)
    if problem:
        return '', t(problem, value=command.value)
    return key, _verdict(cfg, key, t)


def resolve_label(cfg, label, t):
    """``(key, why)`` of a request with the label ``label`` (``impl:<kind>``)."""
    key, problem = _key_of(label[len(IMPLEMENTER_LABEL):])
    if problem:
        return '', t(problem, value=label)
    return key, _verdict(cfg, key, t)


def in_effect(records):
    """The record in effect: the latest ``chosen`` one, or None."""
    return next((r for r in reversed(records) if r.get('outcome') == CHOSEN), None)


def current_key(records):
    """The key the record in effect chooses, '' for none or for the default."""
    record = in_effect(records)
    return record.get('key') or '' if record else ''


def _answered(records):
    comments, events = set(), set()
    for record in records:
        if record.get('source') == COMMAND:
            comments.add(record.get('comment'))
        else:
            events.add((record.get('label'), record.get('event'), record.get('at'),
                        record.get('by')))
    return comments, events


def pending(records, commands, events, labels, start=None):
    """The events not answered yet, oldest first, as ``(at, seq, kind, data)``.

    ``commands``: the ``/devloop agent`` comments of the issue (``{id, by, at, command}``);
    ``events``: the ``labeled`` and ``unlabeled`` events of its ``impl:`` labels (``{event,
    label, by, at}``, oldest first); ``labels``: its labels now; ``start``: the time of the
    migration of the labels of before (``dispatch_choice.ChoiceStart``), None for now. A
    command is pending until a record names its comment. Without any record, the label
    requests of the migration are the latest ``labeled`` event of each ``impl:`` label the
    issue had before the second of ``start`` (read from the events before it; without
    ``start``, those it has now), and every event of that second or later is a request, in its
    order, since GitHub's time cannot tell whether it came before the first answer; after a
    record, the events at or after
    the time of the latest record that no record answers. The events of the same second keep
    the order of the timeline (``seq``, the place of a command or of a label event in it): a
    command without it comes after the label events of its second, in the order of the
    comments."""
    comments, answered = _answered(records)
    found = [(c['at'], c.get('seq', _LATE), COMMAND, c) for c in commands
             if c['id'] not in comments]
    placed = [(e['at'], e.get('seq', i), LABEL, e) for i, e in enumerate(events)]
    if not records:
        # GitHub writes the time to the second: an event of the second of ``start`` may come
        # after the first answer, so it is a request, replayed in its order, and never part of
        # the migration.
        latest, had = {}, set()
        for item in placed:
            event = item[3]
            if start is not None and event['at'] >= start:
                continue
            if event['event'] == LABELED:
                latest[event['label']] = item
                had.add(event['label'])
            else:
                had.discard(event['label'])
        if start is None:
            had = set(labels)
        found += [(at, seq, kind, dict(e, migrated=True))
                  for name, (at, seq, kind, e) in latest.items() if name in had]
        found += [item for item in placed if start is not None and item[0] >= start]
    else:
        mark = max(r.get('at') or '' for r in records)
        found += [item for item in placed
                  if item[0] >= mark
                  and (item[3]['label'], item[3]['event'], item[0], item[3]['by'])
                  not in answered]
    return sorted(found, key=lambda item: (item[0], item[1]))


def replay(cfg, number, records, commands, events, labels, may_choose, start=None):
    """``(written, ignored)``: the records to write for the events not answered yet
    (``pending``, with ``start``), in their order, from the record in effect; and the commands
    of whoever may not choose (``may_choose(login)`` false), ignored, for the log. The latest
    event decides: a request that does not change the choice (the label of the choice in
    effect, the removal of another label) writes nothing."""
    t = TEXTS.texts(getattr(cfg, 'language', ENGLISH))
    current = current_key(records)
    mark = max((r.get('at') or '' for r in records), default='')
    written, ignored = [], []
    for at, _, kind, data in pending(records, commands, events, labels, start):
        if not may_choose(data['by']):
            if kind == COMMAND:
                ignored.append(data)
            continue
        base = {'role': ROLE, 'scope': ISSUE_SCOPE, 'issue': number, 'by': data['by'],
                'at': at}
        if kind == COMMAND:
            record = dict(base, source=COMMAND, comment=data['id'],
                          reason=data['command'].reason[:MAX_REASON])
            if at < mark:
                key, why = '', t('superseded', at=mark)
            else:
                key, why = resolve_command(cfg, data['command'], t)
        elif data['event'] == LABELED:
            record = dict(base, source=LABEL, label=data['label'], event=LABELED, reason='')
            if data.get('migrated'):
                record['migrated'] = True
            key, why = resolve_label(cfg, data['label'], t)
            if not why and key == current:
                continue
        else:
            if not current or data['label'] != label_of(current):
                continue
            record = dict(base, source=LABEL, label=data['label'], event=UNLABELED, reason='')
            key, why = '', ''
        if why:
            record.update(key='', outcome=REFUSED, refusal=why)
        else:
            record.update(key=key, outcome=CHOSEN, refusal='')
            current = key
        mark = max(mark, at)
        written.append(record)
    return written, ignored


def projection(records):
    """The ``impl:`` labels the record in effect shows: its label, or none."""
    label = label_of(current_key(records))
    return {label} if label else set()


def mismatch_lines(number, records, labels):
    """The lines of ``devloop status`` for issue ``number`` whose ``impl:`` labels (among
    ``labels``) are not the projection of its ``records``: one for each ``impl:`` label without
    the record that chooses it, one for a record in effect without its label. The next tick
    settles both: a label of whoever may choose is a request, any other is removed; the label
    of the record is added."""
    want = projection(records)
    present = {name for name in labels if name.startswith(IMPLEMENTER_LABEL)}
    record = in_effect(records)
    lines = [f'issue #{number}: label {name} without an agent-choice record that chooses it: '
             'the next tick reads it as a request, or removes it'
             for name in sorted(present - want)]
    lines += [f'issue #{number}: the agent-choice record chooses {record["key"]} (source '
              f'{record["source"]}, scope only #{number}) without its label {name}: the next '
              'tick adds it' for name in sorted(want - present)]
    return lines


def response(record, current, removed, language=ENGLISH):
    """The Markdown of the dispatcher's answer to ``record``: ``current`` the key in effect
    after it ('' for the default), ``removed`` the other ``impl:`` labels devloop removed."""
    t = TEXTS.texts(language)
    at, by, issue = record['at'], record['by'], record['issue']
    if record['outcome'] == REFUSED:
        what = (t('what_command') if record['source'] == COMMAND
                else t('what_label', label=record['label']))
        now = t('current_key', agent=current) if current else t('current_default')
        text = (f'## {t("title_refused")}\n\n'
                + t('refused', what=what, by=by, at=at, why=record['refusal'], issue=issue,
                    current=now))
    else:
        if record['source'] == COMMAND:
            how = t('by_command', by=by, at=at)
        elif record.get('event') == UNLABELED:
            how = t('by_unlabel', by=by, at=at, label=record['label'])
        elif record.get('migrated'):
            how = t('by_migration', by=by, at=at, label=record['label'])
        else:
            how = t('by_label', by=by, at=at, label=record['label'])
        if record['key']:
            text = (f'## {t("title_chosen", agent=record["key"])}\n\n'
                    + t('chosen', how=how, issue=issue, label=label_of(record['key'])))
        else:
            text = f'## {t("title_default")}\n\n' + t('default', how=how, issue=issue)
        text += ' ' + t('holds')
    if record.get('reason'):
        text += '\n\n' + t('reason', reason=record['reason'])
    if removed:
        text += '\n\n' + t('removed', labels=', '.join(f'`{name}`' for name in sorted(removed)))
    return text + '\n'


def valid(record):
    """The structure of an ``agent-choice`` record (``markdown.read_marker``)."""
    def text(name):
        return isinstance(record.get(name), str)
    number = record.get('issue')
    base = (record.get('role') == ROLE and text('key') and record.get('scope') == ISSUE_SCOPE
            and isinstance(number, int) and not isinstance(number, bool) and number > 0
            and text('by') and text('at') and text('reason') and text('refusal')
            and record.get('outcome') in OUTCOMES and record.get('source') in SOURCES
            and (not record['refusal'] if record['outcome'] == CHOSEN
                 else bool(record['refusal']) and not record['key'])
            and isinstance(record.get('migrated', False), bool))
    if not base:
        return False
    if record['source'] == COMMAND:
        comment = record.get('comment')
        return isinstance(comment, int) and not isinstance(comment, bool) and comment > 0
    return (text('label') and record['label'].startswith(IMPLEMENTER_LABEL)
            and record.get('event') in (LABELED, UNLABELED))


# The implementer of an open PR (ADR 0012, P12-6, section 3.5, D9 (b)) ----------------------
PR_TARGET = 'pr'


def pr_records(records):
    """The ``agent-choice`` records of the implementer of a PR among ``records``."""
    return [r for r in records if r.get('target') == PR_TARGET]


def pr_changes(records):
    """The changes of the implementer of a PR: its ``chosen`` records, oldest first."""
    return [r for r in pr_records(records) if r.get('outcome') == CHOSEN]


def pr_implementer(meta, records):
    """The implementer in effect of a PR whose marker is ``meta``: the key of its latest change
    (``records``, its ``agent-choice`` records), or else the implementer of its marker."""
    changes = pr_changes(records)
    return changes[-1]['key'] if changes else (meta or {}).get('implementer')


def pr_implementers(meta, records):
    """Every implementer of a PR, without repetitions: that of its marker, then each one a change
    chose, in order. Each may have written its fixes and syncs."""
    keys = [(meta or {}).get('implementer'), *(r['key'] for r in pr_changes(records))]
    return [key for key in dict.fromkeys(keys) if key]


def pr_periods(meta, records, answered):
    """When each implementer of a PR could run its fixes and syncs (#834), as ``(key, since,
    until)``, ISO times, None where unbounded: that of its marker up to the first change, then
    the one each change chose, up to the next change. ``records``: the PR's records of the
    implementer, oldest first; ``answered``: the time of the dispatcher's comment that carries
    each of them, None when not known. A change holds from the next fix or sync, never during a
    turn, and the dispatcher answers it only at a tick: the implementer it replaces may start a
    turn until the answer, and the one it chooses from the command (its ``at``). Without the
    answer the change holds from the command."""
    periods, key, since = [], (meta or {}).get('implementer'), None
    for record, answer in zip(records, answered):
        if record.get('target') != PR_TARGET or record.get('outcome') != CHOSEN:
            continue
        command = record.get('at') if isinstance(record.get('at'), str) else None
        until = answer if isinstance(answer, str) and answer else command
        if command and until and until < command:
            until = command  # an answer stamped before its command: the clocks differ
        periods.append((key, since, until))
        key, since = record.get('key'), command
    periods.append((key, since, None))
    return [period for period in periods if period[0]]


def replaced_profiles(records):
    """The profiles of the implementers the changes of a PR replaced, one per change, None for a
    change whose record does not know it."""
    return [r.get('replaced_profile') if valid_profile(r.get('replaced_profile')) else None
            for r in pr_changes(records)]


def resolve_pr_command(cfg, command, initial, current, t):
    """``(key, why)`` of a ``Command`` for the implementer of a PR whose marker names
    ``initial`` and whose implementer in effect is ``current``: ``key`` the implementer after it
    (``default`` gives ``initial``), or ``why`` it is refused, with the grammar and the refusals
    of an issue and the constraints of the implementer (``choice.check``)."""
    key, why = resolve_command(cfg, command, t)
    if why:
        return '', why
    if not key:
        key = initial
        why = _verdict(cfg, key, t) if key != current else ''
    if key == current:
        return '', t('pr_same', agent=key)
    return key, why


def pr_pending(records, commands):
    """The commands for the implementer of a PR no record answers yet, oldest first, in the
    order of the PR's timeline (``seq``) within a second."""
    answered = {r.get('comment') for r in pr_records(records)}
    return sorted((c for c in commands if c['id'] not in answered),
                  key=lambda c: (c['at'], c.get('seq', _LATE)))


def pr_replay(cfg, number, meta, records, commands, may_choose, profile_of, judge):
    """``(written, ignored)`` for the commands for the implementer of PR ``number`` not answered
    yet (``pr_pending``), oldest first: the ``agent-choice`` records to write, and the commands
    of whoever may not choose, ignored, for the log. ``meta``: the PR's marker; ``records``: its
    records of the implementer; ``profile_of(key, records)``: the profile of the implementer
    ``key`` that a change replaces, ``records`` those before the change, or None when it cannot
    be known; ``judge(key, records)``: ``(why,
    note)`` with ``key`` the implementer after ``records`` (the records before the change, the
    change included): ``why`` the change is refused, because the set of reviewers chosen for
    the PR would no longer be enough with ``key`` among the authors, or ``note``, why the next
    round would have no reviewer all the same (no set chosen: the round goes to the operator
    then, as for any PR), kept in the record (``note``). A command older than the latest record
    is refused: a later choice replaced it."""
    t = TEXTS.texts(getattr(cfg, 'language', ENGLISH))
    done = pr_records(records)
    initial = (meta or {}).get('implementer') or ''
    mark = max((r.get('at') or '' for r in done), default='')
    written, ignored = [], []
    for data in pr_pending(done, commands):
        if not may_choose(data['by']):
            ignored.append(data)
            continue
        at = data['at']
        current = pr_implementer(meta, done) or ''
        record = {'role': ROLE, 'scope': ISSUE_SCOPE, 'target': PR_TARGET, 'number': number,
                  'by': data['by'], 'at': at, 'source': COMMAND, 'comment': data['id'],
                  'reason': data['command'].reason[:MAX_REASON],
                  'default': data['command'].value.lower() == DEFAULT_VALUE}
        if at < mark:
            key, why = '', t('superseded', at=mark)
        else:
            key, why = resolve_pr_command(cfg, data['command'], initial, current, t)
        if not why:
            change = dict(record, key=key, replaced=current,
                          replaced_profile=profile_of(current, list(done)),
                          outcome=CHOSEN, refusal='', note='')
            problem, note = judge(key, done + [change])
            if problem:
                why = t('pr_reviewers', agent=key, problem=problem)
            else:
                record = dict(change, note=t('pr_reviewers', agent=key, problem=note)
                              if note else '')
        if why:
            record.update(key='', replaced='', replaced_profile=None, outcome=REFUSED,
                          refusal=why, note='')
        mark = max(mark, at)
        done.append(record)
        written.append(record)
    return written, ignored


def _profile_text(profile):
    return ' '.join(str(profile[k]) for k in ('kind', 'model', 'effort') if profile.get(k))


def pr_response(record, current, language=ENGLISH):
    """The Markdown of the dispatcher's answer to the ``record`` of a change of the implementer
    of a PR: ``current`` the implementer in effect after it."""
    t = TEXTS.texts(language)
    at, by, number = record['at'], record['by'], record['number']
    if record['outcome'] == REFUSED:
        text = (f'## {t("pr_title_refused")}\n\n'
                + t('pr_refused', by=by, at=at, why=record['refusal'], number=number,
                    current=current))
    else:
        profile = record.get('replaced_profile')
        how = t('by_command', by=by, at=at) + (t('pr_default') if record.get('default') else '')
        text = (f'## {t("pr_title_chosen", agent=record["key"])}\n\n'
                + t('pr_chosen', how=how, number=number, replaced=record['replaced'],
                    profile=(t('pr_profile', profile=_profile_text(profile))
                             if valid_profile(profile) else t('pr_no_profile')))
                + ' ' + t('pr_authors'))
        if record.get('note'):
            text += '\n\n' + t('pr_note', note=record['note'])
    if record.get('reason'):
        text += '\n\n' + t('reason', reason=record['reason'])
    return text + '\n'


def valid_pr(record):
    """The structure of an ``agent-choice`` record of the implementer of a PR (``pr_replay``)."""
    def text(name):
        return isinstance(record.get(name), str)
    number, comment = record.get('number'), record.get('comment')
    profile, outcome = record.get('replaced_profile'), record.get('outcome')
    if not (record.get('role') == ROLE and record.get('target') == PR_TARGET
            and record.get('scope') == ISSUE_SCOPE and record.get('source') == COMMAND
            and isinstance(number, int) and not isinstance(number, bool) and number > 0
            and isinstance(comment, int) and not isinstance(comment, bool) and comment > 0
            and text('key') and text('replaced') and text('by') and text('at')
            and text('reason') and text('refusal') and text('note')
            and isinstance(record.get('default'), bool)
            and (profile is None or valid_profile(profile)) and outcome in OUTCOMES):
        return False
    if outcome == CHOSEN:
        return bool(record['key']) and bool(record['replaced']) and not record['refusal']
    return (bool(record['refusal']) and not record['key'] and not record['replaced']
            and profile is None and not record['note'])
