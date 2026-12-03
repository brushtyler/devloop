"""The runtime default of the implementer and of the reviewers of the project (ADR 0012, P12-5).

``/devloop agent implementer|reviewers <value> [reason]``, the command that chooses the agents of
one issue or PR (P12-2, P12-3), written on the issue of the daily summary (``[report] issue``)
chooses them **for the whole project** (section 3.4, D5 (a)), without the overlay and without a
restart; ``default`` goes back to the configured default. Without ``[report] issue`` the
command does not exist. Only the implementer and the reviewers have one (D11 (a)). The grammar
and the immediate refusals are those of the command on an issue: the kind of the agent or its
whole key, a list of reviewers with commas and without spaces, never a reason whose first word
is the name of an admitted agent (clarification 3 of the operator).

The precedence (section 2, clarification 1): the choice for the issue or the PR, then the
runtime default, then (for the implementer) the area map ``[roles.implementers]``, then the
configured default. The runtime default of the implementer takes the place of the area map
too: the answer lists the areas it replaces. The runtime default of the reviewers is a subset of
the pool, used in the order of the pool; the version of the policy stays that of the pool and no
approval is voided (D7 (b)): each round records the set it used in its receipt.

A runtime default is refused as the configuration would refuse it at startup
(``choice.check_default``, which calls ``choice.check``): the takeover and the round check it
again, with the outcome of before.

The state is in ``state_dir`` (``Store``, ``FILE``), never in the overlay: for each role the
keys, the scope (the whole project), who, when, the comment that asked for it, the reason, and
what it replaces: the configured default and, for the implementer, the area map. The dispatcher
reads it at each tick. A runtime default lapses (D6 (b), clarification 1) when the configured
default of its role is no longer the one it replaced, when the area map is no longer the one it
replaced, or when it names an agent no longer admitted (``lapse``): the dispatcher says so in
its log, in the journal and with a comment on the issue of the summary. Only the trusted users
choose it (D8 (a)); the command of anyone else, the supervisor's and the coordinator's included,
is ignored and only logged.

Each answer is a dispatcher's ``agent-default`` record on the issue of the summary (``KIND``):
the role, the keys, the scope, who, when, the comment, the reason and the outcome
(``chosen``, ``refused`` or ``lapsed``).
"""

import json
import os
import threading
from pathlib import Path

from . import agentchoice, reviewerchoice
from .choice import (ADMITTED, CONFIGURED, IMPLEMENTER, PREFLIGHT, PROJECT_SCOPE, REVIEWERS,
                     ROLE_APP, check_default)
from .i18n import ENGLISH, Catalog

KIND = 'agent-default'          # the kind of the dispatcher's record
FILE = 'agent-defaults.json'    # the state, in ``state_dir``
ROLES = (IMPLEMENTER, REVIEWERS)
DEFAULT_VALUE = 'default'
CHOSEN, REFUSED, LAPSED = 'chosen', 'refused', 'lapsed'
OUTCOMES = (CHOSEN, REFUSED, LAPSED)
# Why a runtime default lapses (D6 (b), clarification 1).
DEFAULT_CHANGED, AREAS_CHANGED, NOT_ADMITTED = 'default_changed', 'areas_changed', 'not_admitted'
CAUSES = (DEFAULT_CHANGED, AREAS_CHANGED, NOT_ADMITTED)
# The changes the journal records (``TurnJournal.agent_default``).
SET, CLEARED = 'chosen', 'cleared'
# The longest reason a record keeps: the comment keeps the rest.
MAX_REASON = 2000

TEXTS = Catalog(
    en={
        'of_implementer': ' of the implementer',
        'of_reviewers': ' of the reviewers',
        'title_implementer': 'Implementer of the whole project: `{agent}`',
        'title_reviewers': 'Reviewers of the whole project: {keys}',
        'title_default_implementer': 'Implementer of the whole project: the configured default',
        'title_default_reviewers': 'Reviewers of the whole project: the configured default',
        'title_refused': 'Runtime default refused',
        'title_lapsed': 'Runtime default lapsed',
        'chosen_implementer': (
            '`{by}` chose it with `/devloop agent implementer` of {at}. Scope: the whole '
            'project. Every issue taken from now on without a choice of its own goes to '
            '`{agent}`, in place of the configured default `{default}` and of the area map '
            '`[roles.implementers]`: {areas}. A choice for one issue still prevails; an '
            'implementation already started and an open PR keep their implementer.'),
        'chosen_reviewers': (
            '`{by}` chose them with `/devloop agent reviewers` of {at}. Scope: the whole '
            'project. Each new round of a PR without a choice of its own chooses its reviewers '
            'among {keys}, in the order of the pool, in place of the configured pool {pool}. A '
            'choice for one issue or PR still prevails; an open round keeps the reviewers of its '
            'receipt, no approval is voided and the version of the policy, that of the pool, '
            'does not change.'),
        'no_areas': 'none, the map is empty',
        'cleared_implementer': (
            '`{by}` removed the runtime default with `/devloop agent implementer default` of '
            '{at}. Scope: the whole project. The takeover chooses the implementer from the '
            'configuration again: an area label of `[roles.implementers]`, otherwise '
            '`roles.implementer` (`{default}`).'),
        'cleared_reviewers': (
            '`{by}` removed the runtime default with `/devloop agent reviewers default` of {at}. '
            'Scope: the whole project. Each new round chooses its reviewers from the configured '
            'pool again: {pool}.'),
        'refused': ('The command `/devloop agent {command}` of `{by}` of {at} does not change '
                    'the runtime default: {why}. Scope: the whole project. The runtime '
                    'default{of} stays {current}.'),
        'current_none': 'none: the configured default holds',
        'lapsed': ('The runtime default{of} {keys}, chosen by `{by}` at {at}, lapsed: '
                   '{cause}. Scope: the whole project. The configured default holds again: '
                   '{now}.'),
        'cause_default_changed': ('the configured default of the role is no longer the one it '
                                  'replaced ({old}, now {new})'),
        'cause_areas_changed': ('the area map `[roles.implementers]` of the configuration is no '
                                'longer the one it replaced'),
        'cause_not_admitted': 'it names an agent no longer admitted: {why}',
        'reason': 'Reason: {reason}',
        'role': ('on the issue of the summary this command chooses the runtime default of the '
                 'implementer or of the reviewers only: `/devloop agent implementer <agent> '
                 '[reason]` or `/devloop agent reviewers <agents> [reason]`'),
        'not_admitted': ('`{agent}` is not among the admitted implementers (`roles.implementer`, '
                         '`[roles.implementers]`, the `<kind>-implementer` keys)'),
        'repeated': 'an agent is listed twice',
        'journal': ('the change cannot be recorded in the journal or in the state of devloop: '
                    'the log of devloop says why'),
        'superseded': 'a later command, of {at}, was already answered',
    },
    it={
        'of_implementer': ' dell\'implementer',
        'of_reviewers': ' dei reviewer',
        'title_implementer': 'Implementer di tutto il progetto: `{agent}`',
        'title_reviewers': 'Reviewer di tutto il progetto: {keys}',
        'title_default_implementer': 'Implementer di tutto il progetto: il default configurato',
        'title_default_reviewers': 'Reviewer di tutto il progetto: il default configurato',
        'title_refused': 'Default a runtime rifiutato',
        'title_lapsed': 'Default a runtime decaduto',
        'chosen_implementer': (
            '`{by}` l\'ha scelto con `/devloop agent implementer` del {at}. Portata: per tutto il '
            'progetto. Ogni issue presa in carico da ora senza una scelta propria va a '
            '`{agent}`, al posto del default configurato `{default}` e della mappa per area '
            '`[roles.implementers]`: {areas}. La scelta per una singola issue prevale ancora; '
            'un\'implementazione già iniziata e una PR aperta tengono il loro implementer.'),
        'chosen_reviewers': (
            '`{by}` li ha scelti con `/devloop agent reviewers` del {at}. Portata: per tutto il '
            'progetto. Ogni nuovo round di una PR senza una scelta propria sceglie i suoi '
            'reviewer fra {keys}, nell\'ordine del pool, al posto del pool configurato {pool}. '
            'La scelta per una singola issue o PR prevale ancora; un round aperto tiene i '
            'reviewer della sua ricevuta, nessuna approvazione è invalidata e la versione della '
            'policy, quella del pool, non cambia.'),
        'no_areas': 'nessuna, la mappa è vuota',
        'cleared_implementer': (
            '`{by}` ha tolto il default a runtime con `/devloop agent implementer default` del '
            '{at}. Portata: per tutto il progetto. La presa in carico torna a scegliere '
            'l\'implementer dalla configurazione: una label d\'area di `[roles.implementers]`, '
            'altrimenti `roles.implementer` (`{default}`).'),
        'cleared_reviewers': (
            '`{by}` ha tolto il default a runtime con `/devloop agent reviewers default` del '
            '{at}. Portata: per tutto il progetto. Ogni nuovo round torna a scegliere i suoi '
            'reviewer dal pool configurato: {pool}.'),
        'refused': ('Il comando `/devloop agent {command}` di `{by}` del {at} non cambia il '
                    'default a runtime: {why}. Portata: per tutto il progetto. Il default a '
                    'runtime{of} resta {current}.'),
        'current_none': 'nessuno: vale il default configurato',
        'lapsed': ('Il default a runtime{of} {keys}, scelto da `{by}` il {at}, è '
                   'decaduto: {cause}. Portata: per tutto il progetto. Torna a valere il default '
                   'configurato: {now}.'),
        'cause_default_changed': ('il default configurato del ruolo non è più quello che '
                                  'sostituiva ({old}, ora {new})'),
        'cause_areas_changed': ('la mappa per area `[roles.implementers]` della configurazione '
                                'non è più quella che sostituiva'),
        'cause_not_admitted': 'nomina un agent non più ammesso: {why}',
        'reason': 'Motivo: {reason}',
        'role': ('sull\'issue del riassunto questo comando sceglie solo il default a runtime '
                 'dell\'implementer o dei reviewer: `/devloop agent implementer <agent> '
                 '[motivo]` oppure `/devloop agent reviewers <agent> [motivo]`'),
        'not_admitted': ('`{agent}` non è fra gli implementer ammessi (`roles.implementer`, '
                         '`[roles.implementers]`, le chiavi `<kind>-implementer`)'),
        'repeated': 'un agent è nominato due volte',
        'journal': ('il cambio non si può registrare nel journal o nello stato di devloop: il '
                    'log di devloop dice perché'),
        'superseded': 'un comando successivo, del {at}, ha già avuto risposta',
    },
)


def _keys_text(keys):
    return ', '.join(f'`{k}`' for k in keys)


def replaced(cfg, role):
    """What a runtime default of ``role`` replaces under ``cfg``: the configured default
    (``roles.implementer``, or the pool ``roles.reviewers``) and, for the implementer, the area
    map ``[roles.implementers]``, as ``[label, key]`` pairs in the order of the configuration."""
    if role == IMPLEMENTER:
        return {'default': cfg.implementer,
                'areas': [[label, key] for label, key in cfg.implementers]}
    return {'default': list(cfg.pool())}


def _why(cfg, role, keys, language):
    """Why the runtime default ``keys`` of ``role`` breaks a constraint of startup
    (``choice.check_default``), in ``language``; '' when it holds."""
    verdict = check_default(cfg, role, keys[0] if role == IMPLEMENTER else keys)
    if verdict:
        return ''
    own = TEXTS.texts(language)
    if role == IMPLEMENTER:
        t = agentchoice.TEXTS.texts(language)
        if verdict.rule == ADMITTED:
            return own('not_admitted', agent=verdict.key)
        if verdict.rule == CONFIGURED:
            return t('not_configured', agent=verdict.key)
        if verdict.rule == PREFLIGHT:
            return t('same_agent', agent=verdict.key, preflight=cfg.preflight)
        return verdict.reason
    t = reviewerchoice.TEXTS.texts(language)
    if verdict.rule == ADMITTED:
        return t('not_in_pool', agent=verdict.key)
    if verdict.rule == CONFIGURED:
        return t('not_configured', agent=verdict.key)
    if verdict.rule == ROLE_APP:
        return t('role_app', agent=verdict.key)
    if not verdict.key:
        return own('repeated')
    return verdict.reason


def resolve(cfg, command, language=ENGLISH):
    """``(role, keys, why)`` of an ``agentchoice.Command`` written on the issue of the summary:
    the role, the keys of the runtime default it chooses (``[]`` for ``default``), or ``why`` it
    is refused, in ``language``. The grammar and the immediate refusals are those of the command
    on an issue (``agentchoice``, ``reviewerchoice``)."""
    own = TEXTS.texts(language)
    role = command.role
    if role not in ROLES:
        return role, [], own('role')
    if role == IMPLEMENTER:
        t = agentchoice.TEXTS.texts(language)
        names = agentchoice.admitted_names(cfg)
    else:
        t = reviewerchoice.TEXTS.texts(language)
        names = reviewerchoice.admitted_names(cfg)
    if not command.value:
        return role, [], t('malformed')
    words = command.reason.split(None, 1)
    first = words[0].strip('.,;:!?()[]"\'`').lower() if words else ''
    if first and first in names:
        # Clarification 3: a list with spaces is never read as a reason.
        if role == IMPLEMENTER:
            return role, [], t('one_agent', word=first, value=command.value)
        return role, [], t('list_spaces', word=first, value=f'{command.value},{first}')
    if command.value.lower() == DEFAULT_VALUE:
        return role, [], ''
    if role == IMPLEMENTER:
        if ',' in command.value:
            return role, [], t('one_agent_list', value=command.value)
        parts = [command.value]
        key_of = agentchoice._key_of
    else:
        parts = command.value.split(',')
        key_of = reviewerchoice._key_of
    keys = []
    for part in parts:
        if not part:
            return role, [], t('malformed')
        key, problem = key_of(part)
        if problem:
            return role, [], t(problem, value=part)
        keys.append(key)
    if role == REVIEWERS:
        if len(set(keys)) != len(keys):
            return role, [], own('repeated')
        keys = reviewerchoice.ordered(cfg, keys)
    why = _why(cfg, role, keys, language)
    return role, [] if why else keys, why


def lapse(cfg, entry, language=ENGLISH):
    """``(cause, text)``: why the runtime default ``entry`` (of ``Store``) lapses under ``cfg``
    (D6 (b), clarification 1), and the words of the cause in ``language``; ``('', '')`` while
    it holds. The configured default of its role changed, the area map changed (the
    implementer), or it names an agent no longer admitted."""
    t = TEXTS.texts(language)
    role, before = entry['role'], entry['replaces']
    now = replaced(cfg, role)
    if before.get('default') != now['default']:
        def shown(value):
            return _keys_text(value if isinstance(value, list) else [value])
        return DEFAULT_CHANGED, t('cause_default_changed', old=shown(before.get('default')),
                                  new=shown(now['default']))
    if role == IMPLEMENTER and before.get('areas') != now['areas']:
        return AREAS_CHANGED, t('cause_areas_changed')
    why = _why(cfg, role, entry['keys'], language)
    if why:
        return NOT_ADMITTED, t('cause_not_admitted', why=why)
    return '', ''


def entry(cfg, role, keys, by, at, comment, reason, issue, replaces=None):
    """The entry of ``Store`` of the runtime default ``keys`` of ``role``: ``replaces`` what it
    replaces, by default ``replaced(cfg, role)``."""
    return {'role': role, 'keys': list(keys), 'scope': PROJECT_SCOPE, 'by': by, 'at': at,
            'comment': comment, 'reason': reason[:MAX_REASON], 'issue': issue,
            'replaces': replaces if replaces is not None else replaced(cfg, role)}


def lapsing(found, cause, text):
    """``found``, an entry of ``Store``, marked as lapsed for ``cause`` (``text`` its words in
    the project's language): no longer in force, it stays in the state only until the journal
    holds the lapse and the comment that says so is published on the issue of the summary."""
    return dict(found, lapse={'cause': cause, 'text': text})


def pending_lapse(found):
    """The ``{cause, text}`` of an entry of ``Store`` that lapsed and whose journal event or
    comment is not recorded yet, or None."""
    return found.get('lapse')


def _is_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _text_list(value, pairs=False):
    if not isinstance(value, list):
        return False
    if pairs:
        return all(isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) for x in p)
                   for p in value)
    return all(isinstance(x, str) and x for x in value)


def valid_entry(value):
    """Whether ``value`` is an entry of ``Store``."""
    if not isinstance(value, dict):
        return False
    role, keys, replaces = value.get('role'), value.get('keys'), value.get('replaces')
    if not (role in ROLES and _text_list(keys) and keys
            and (len(keys) == 1 if role == IMPLEMENTER else True)
            and value.get('scope') == PROJECT_SCOPE and _is_id(value.get('comment'))
            and _is_id(value.get('issue'))
            and all(isinstance(value.get(k), str) for k in ('by', 'at', 'reason'))
            and isinstance(replaces, dict)):
        return False
    pending = value.get('lapse')
    if 'lapse' in value and not (isinstance(pending, dict) and pending.get('cause') in CAUSES
                                 and isinstance(pending.get('text'), str)):
        return False
    if role == IMPLEMENTER:
        return (isinstance(replaces.get('default'), str)
                and _text_list(replaces.get('areas'), pairs=True))
    return _text_list(replaces.get('default'))


class Store:
    """The runtime defaults of the project in ``state_dir`` (``FILE``): ``{role: entry}``,
    written in one step (a temporary file and ``os.replace``) as the other states of the
    dispatcher, and removed when none is left; without ``state_dir`` they last as long as the
    process. An entry that is not
    valid counts as missing; a file that cannot be read counts as without any (``read`` gives
    the error): the configured defaults hold."""

    def __init__(self, state_dir=None):
        self._path = Path(state_dir) / FILE if state_dir is not None else None
        self._memory = {}
        self._lock = threading.Lock()

    @property
    def path(self):
        return self._path

    def read(self):
        """``(entries, error)``: the valid entries by role, and why the file could not be read
        ('' when it could, or does not exist)."""
        with self._lock:
            if self._path is None:
                return dict(self._memory), ''
            try:
                data = json.loads(self._path.read_text(encoding='utf-8'))
            except FileNotFoundError:
                return {}, ''
            except (OSError, ValueError) as exc:
                return {}, str(exc)
            if not isinstance(data, dict):
                return {}, 'not a JSON object'
            return {role: value for role, value in data.items()
                    if role in ROLES and valid_entry(value) and value['role'] == role}, ''

    def write(self, entries):
        """Replace the entries with ``entries`` (``{role: entry}``); without any the file is
        removed, so that ``state_dir`` keeps it only while a runtime default is in force.
        ``OSError`` when the file cannot be written: nothing changes."""
        with self._lock:
            if self._path is None:
                self._memory = dict(entries)
                return
            if not entries:
                self._path.unlink(missing_ok=True)
                return
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(f'.{self._path.name}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(entries, indent=2, sort_keys=True) + '\n',
                           encoding='utf-8')
            os.replace(tmp, self._path)


# The record and the answer ----------------------------------------------------------------
def record(role, keys, outcome, *, by, at, comment, reason='', refusal='', cause=''):
    """The ``agent-default`` record of an answer: ``keys`` the runtime default chosen (``[]``
    for the configured default; for ``lapsed``, the one that lapsed)."""
    data = {'role': role, 'keys': list(keys), 'scope': PROJECT_SCOPE, 'outcome': outcome,
            'by': by, 'at': at, 'comment': comment, 'reason': reason[:MAX_REASON],
            'refusal': refusal}
    if cause:
        data['cause'] = cause
    return data


def valid(data):
    """The structure of an ``agent-default`` record (``markdown.read_marker``)."""
    keys, outcome = data.get('keys'), data.get('outcome')
    # A command for another role is refused, and its record keeps the role it named.
    role = data.get('role')
    if not ((role in ROLES or outcome == REFUSED and isinstance(role, str))
            and _text_list(keys) and data.get('scope') == PROJECT_SCOPE
            and outcome in OUTCOMES and _is_id(data.get('comment'))
            and all(isinstance(data.get(k), str) for k in ('by', 'at', 'reason', 'refusal'))):
        return False
    if data['role'] == IMPLEMENTER and len(keys) > 1:
        return False
    if outcome == REFUSED:
        return bool(data['refusal']) and not keys and 'cause' not in data
    if outcome == LAPSED:
        return bool(keys) and not data['refusal'] and data.get('cause') in CAUSES
    return not data['refusal'] and 'cause' not in data


def response(data, *, current=(), replaces=None, cause_text='', language=ENGLISH):
    """The Markdown of the dispatcher's answer to ``data`` (an ``agent-default`` record):
    ``current`` the runtime default of its role in effect after it, ``replaces`` what a runtime
    default of its role replaces under the configuration of now (``replaced``), ``cause_text``
    the words of why a runtime default lapsed."""
    t = TEXTS.texts(language)
    role, by, at, keys = data['role'], data['by'], data['at'], data['keys']
    of = t(f'of_{role}') if role in ROLES else ''
    replaces = replaces or {}
    default = replaces.get('default')
    pool = _keys_text(default if isinstance(default, list) else [])
    if data['outcome'] == REFUSED:
        now = _keys_text(current) if current else t('current_none')
        text = (f'## {t("title_refused")}\n\n'
                + t('refused', command=role or '…', of=of, by=by, at=at, why=data['refusal'],
                    current=now))
    elif data['outcome'] == LAPSED:
        now = (f'`{default}`' if role == IMPLEMENTER else pool)
        text = (f'## {t("title_lapsed")}\n\n'
                + t('lapsed', of=of, keys=_keys_text(keys), by=by, at=at, cause=cause_text,
                    now=now))
    elif not keys:
        text = (f'## {t(f"title_default_{role}")}\n\n'
                + t(f'cleared_{role}', by=by, at=at, default=default, pool=pool))
    elif role == IMPLEMENTER:
        areas = replaces.get('areas') or []
        listed = (', '.join(f'`{label}` → `{key}`' for label, key in areas) if areas
                  else t('no_areas'))
        text = (f'## {t("title_implementer", agent=keys[0])}\n\n'
                + t('chosen_implementer', by=by, at=at, agent=keys[0], default=default,
                    areas=listed))
    else:
        text = (f'## {t("title_reviewers", keys=_keys_text(keys))}\n\n'
                + t('chosen_reviewers', by=by, at=at, keys=_keys_text(keys), pool=pool))
    if data.get('reason'):
        text += '\n\n' + t('reason', reason=data['reason'])
    return text + '\n'


# devloop status -----------------------------------------------------------------------------
def status_lines(cfg, entries, unreadable=''):
    """The lines of ``devloop status`` of the runtime default of each role, with its scope
    (clarification 2): the one in force, with who chose it and what it replaces; one that
    lapses at the next tick, with why; or none, and the configured default holds."""
    lines = []
    if unreadable:
        lines.append(f'runtime defaults: {FILE} cannot be read ({unreadable}): the configured '
                     'defaults hold')
    for role in ROLES:
        found = entries.get(role)
        if found is None:
            lines.append(f'runtime default of the {role}: none, scope whole project: the '
                         'configured default holds')
            continue
        what = ', '.join(found['keys'])
        pending = pending_lapse(found)
        if pending:
            lines.append(f'runtime default of the {role}: {what}, scope whole project, lapsed '
                         f'({pending["cause"]}): no longer in force, the comment on '
                         f'#{found["issue"]} or the journal event that says so is not '
                         'recorded yet')
            continue
        cause, text = lapse(cfg, found)
        if cause:
            lines.append(f'runtime default of the {role}: {what}, scope whole project, lapses at '
                         f'the next tick: {text}')
            continue
        replaces = found['replaces']
        if role == IMPLEMENTER:
            areas = ', '.join(f'{label} → {key}' for label, key in replaces['areas']) or 'none'
            over = f'replaces roles.implementer {replaces["default"]} and the areas {areas}'
        else:
            over = f'replaces the pool {", ".join(replaces["default"])}'
        lines.append(f'runtime default of the {role}: {what}, scope whole project, by '
                     f'{found["by"]} at {found["at"]} on #{found["issue"]}, {over}')
    return lines
