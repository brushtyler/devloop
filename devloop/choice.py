"""The constraints of the choice of the agents of a role (ADR 0012, section 3.7, P12-1).

One function, ``check``, evaluates every constraint of the table of section 3.7 for the choice
of an implementer or for a set of reviewers, with the data the takeover and the round use:

- the key serves the role (``<kind>-<role>``, or a key without a role);
- the agent is configured;
- the implementer is not the same agent as the readiness check (``preflight``);
- a reviewer is not the same agent as an author of the PR, at every level (since P12-6, D9 (b):
  at level 1 without ``provider_quorum`` the PR's selection passes every author as
  ``implementer``; for an issue, the implementer its takeover would choose), and at level 2, or
  with ``provider_quorum``, it is independent of every author;
- at level 2, two distinct reviewers, independent of every author;
- the independence can be verified: every record of a fix, of a sync and of a change of the
  implementer says who wrote the code, and so does, at level 1 without ``provider_quorum``, the
  PR's marker or the agent under its key, at level 2 and with ``provider_quorum`` the PR's
  marker (an empty ``implementer``, or ``authors`` None; when choosing: the review turn runs
  only after a selection that verified it, and keeps the checks of before);
- with ``provider_quorum``, a reviewer of a provider other than every author's;
- with ``fallback_provider_ban``, no fallback model of a reviewer on an author's provider;
- no reviewer that signs with a role app.

The takeover (``planning.implementer_choice``), the selection of the reviewers
(``_select``, ``_select_by_provider``) and the review turn call it in place of the checks each
of them made: the outcomes, the escalations and the texts are those of before. It returns a
``Verdict``: whether the choice holds, and otherwise the constraint it breaks (``rule``), the key
concerned and why (``reason``, in English, for the log and ``devloop status``); the callers that
publish a text keep their own, chosen by ``rule``.

``devloop status`` shows, for each ready issue and each open PR, the implementer and the
reviewers in effect with the source of the choice and its scope (ADR 0012, section 3.1,
clarification 2 of the operator): ``choice_record`` is the informative record of the source and
the scope the PR's marker keeps since P12-1; ``issue_choice_line`` and ``pr_choice_line`` are the
lines.
"""

import functools
import itertools
from dataclasses import dataclass

from .config import foreign, key_role, provider_quorum, same_agent, stands_in
from .policy import distinct, independent, receipt_of
from .review import current_round

IMPLEMENTER, REVIEWERS = 'implementer', 'reviewers'

# The constraints (``Verdict.rule``), in the order of the table of ADR 0012, section 3.7.
ROLE = 'role'
UNVERIFIABLE = 'unverifiable'
CONFIGURED = 'configured'
PREFLIGHT = 'preflight'
IMPLEMENTER_AGENT = 'implementer_agent'
AUTHOR = 'author'
DISTINCT = 'distinct'
COUNT = 'count'
PROVIDER_QUORUM = 'provider_quorum'
FALLBACK_PROVIDER = 'fallback_provider'
FALLBACK_PROVIDER_BAN = 'fallback_provider_ban'
ROLE_APP = 'role_app'
# A runtime default of the project (ADR 0012, P12-5) names an agent the configuration does not
# admit to the role: ``roles.implementer``, ``[roles.implementers]`` and every
# ``<kind>-implementer`` for the implementer, ``roles.reviewers`` for the reviewers.
ADMITTED = 'admitted'

# The stages a set of reviewers is checked at (``ReviewContext.stage``):
# - ``candidate``: one reviewer of the pool, on its own, before the groups are formed: only the
#   constraints of each reviewer;
# - ``group``: the whole group the selection would return for the level: also how many, distinct,
#   and the quorum rule;
# - ``turn``: a model the review turn is about to run for a reviewer (a fallback included), with
#   the profiles of the round's other reviewers (``peers``, distinct from it and counted in the
#   quorum) and of those not run yet (``waiting``, counted in the quorum only);
# - ``project``: a runtime default of the project (ADR 0012, P12-5, ``check_default``), without a
#   PR: only the constraints of each reviewer the configuration checks at startup.
CANDIDATE, GROUP, TURN, PROJECT = 'candidate', 'group', 'turn', 'project'

# The sources of a choice shown by ``devloop status`` (ADR 0012, section 3.1): ``command`` and
# ``label`` are the dispatcher's ``agent-choice`` record of the issue (P12-2,
# ``agentchoice``); ``runtime default`` the runtime default of the project (P12-5,
# ``agentdefault``).
COMMAND, LABEL, AREA, DEFAULT = 'command', 'label', 'area', 'default'
RUNTIME = 'runtime default'
# The scope of the choice in effect (clarification 2 of the operator): the issue or the PR only,
# or the whole project.
ISSUE_SCOPE, PROJECT_SCOPE = 'issue', 'project'
SOURCE_SCOPES = {COMMAND: ISSUE_SCOPE, LABEL: ISSUE_SCOPE, AREA: PROJECT_SCOPE,
                 DEFAULT: PROJECT_SCOPE, RUNTIME: PROJECT_SCOPE}
# The key of the PR's marker with the source and the scope of the implementer's choice.
CHOICE_FIELD = 'implementer_choice'


@dataclass(frozen=True)
class Verdict:
    """The outcome of ``check``: ``ok``, or the constraint broken (``rule``), the key concerned
    (``key``, '' for a constraint of the whole set) and why (``reason``)."""
    ok: bool
    rule: str = ''
    key: str = ''
    reason: str = ''

    def __bool__(self):
        return self.ok


HOLDS = Verdict(True)


@dataclass(frozen=True)
class ReviewContext:
    """The data a set of reviewers is checked with, those the round uses.

    - ``level``: the level of the round (1 or 2);
    - ``implementer``: what a level 1 reviewer is compared with without ``provider_quorum``
      (``_implementer_agents``: since ADR 0012, P12-6, every author of the PR, empty when a
      record does not say who wrote the code);
    - ``authors``: the profiles of every author of the PR (``_authors``), or None when a marker
      does not record who wrote the code: compared at level 2 and with ``provider_quorum``, and
      read as none at ``TURN`` but by ``fallback_provider_ban``, which then admits no
      fallback; when choosing (``CANDIDATE``, ``GROUP``) an unverifiable independence
      (``UNVERIFIABLE``) is reported before any other constraint, as is, at level 1 without
      ``provider_quorum``, an empty ``implementer``;
    - ``profile``: ``profile(key, model)``, the profile of reviewer ``key`` with ``model`` (an
      ``AgentConfig`` of its chain, or None for the configured one), read only when needed;
    - ``stage``: ``CANDIDATE``, ``GROUP`` or ``TURN`` (see above);
    - ``peers``, ``waiting``: the profiles of the round's other reviewers at ``TURN``;
    - ``grade``: the work grade of the PR (ADR 0010, Q10-6), its name or its record, '' when not
      known: a reviewer is checked with the model of that grade of its scale
      (``AgentConfig.at_grade``; with a record, ``small`` when the quota of its group shifts it,
      section 5.4, Q10-7), and ``profile`` gives the profile of that grade."""
    level: int
    profile: object
    implementer: tuple = ()
    authors: object = ()
    stage: str = GROUP
    peers: tuple = ()
    waiting: tuple = ()
    grade: str = ''


def check(cfg, role, choice, context=None):
    """The ``Verdict`` of the choice ``choice`` for ``role`` under ``cfg`` (ADR 0012, section
    3.7): ``IMPLEMENTER`` with a key, or ``REVIEWERS`` with a list of keys, or of ``(key,
    model)`` pairs at ``TURN`` (``model``: the ``AgentConfig`` the turn runs), and a
    ``ReviewContext``. The first constraint broken decides: whether the independence can be
    verified (``UNVERIFIABLE``, when choosing), those of each reviewer, in order, then those of
    the whole set. An empty set at ``CANDIDATE`` checks only whether the independence can be
    verified: the selection asks it before it looks at the pool."""
    if role == IMPLEMENTER:
        return _implementer(cfg, choice)
    if role == REVIEWERS:
        return _reviewers(cfg, list(choice), context)
    raise ValueError(f'unknown role {role!r}')


def admitted_implementers(cfg):
    """The keys admitted to implement (ADR 0012, section 2): ``roles.implementer``, the keys of
    ``[roles.implementers]`` and every ``<kind>-implementer`` configured."""
    return ({cfg.implementer} | {key for _, key in cfg.implementers}
            | {key for key in cfg.agents if key_role(key) == 'implementer'})


def check_default(cfg, role, choice):
    """The ``Verdict`` of a runtime default of the project (ADR 0012, P12-5, section 3.7):
    ``IMPLEMENTER`` with a key, ``REVIEWERS`` with a list of keys. It is refused as the
    configuration would be at startup, with ``check``: an admitted implementer
    (``admitted_implementers``) that meets the constraints of its choice, the readiness check's
    included; reviewers of the pool, none twice, each meeting its own constraints (the key
    serves the role, configured, no role app). The constraints of a PR (its authors, its level)
    are checked at each round, as for any choice."""
    if role == IMPLEMENTER:
        if choice not in admitted_implementers(cfg):
            return Verdict(False, ADMITTED, choice, f'`{choice}` is not an admitted implementer')
        return check(cfg, IMPLEMENTER, choice)
    keys = list(choice)
    if not keys or len(set(keys)) != len(keys):
        return Verdict(False, COUNT, '', 'a runtime default names one reviewer or more, each '
                                         'once')
    for key in keys:
        if key not in cfg.pool():
            return Verdict(False, ADMITTED, key, f'`{key}` is not in the reviewer pool')
    return check(cfg, REVIEWERS, keys, ReviewContext(level=1, profile=None, stage=PROJECT))


def _role(key, role):
    """The ``Verdict`` of the role the key names (``_check_role`` at startup)."""
    named = key_role(key)
    if named is not None and named != role:
        return Verdict(False, ROLE, key, f'`{key}` is a {named} key and serves only that role, '
                                         f'not the {role}')
    return HOLDS


def _implementer(cfg, key):
    verdict = _role(key, 'implementer')
    if not verdict:
        return verdict
    if key not in cfg.agents:
        return Verdict(False, CONFIGURED, key, f'`{key}` is not configured')
    if cfg.preflight and same_agent(cfg.agent(cfg.preflight), cfg.agent(key)):
        return Verdict(False, PREFLIGHT, key, f'`{key}` is the same agent as the readiness '
                                              f'check (`{cfg.preflight}`)')
    return HOLDS


def banned_fallback(cfg, model, profile, authors):
    """Whether ``review_policy.fallback_provider_ban`` (ADR 0005, P5-6, #410) refuses the model
    ``model`` of a reviewer: a fallback (``fallback_for``) whose profile (``profile()``) is not
    of a provider other than every one of ``authors``, or any fallback when ``authors`` is None
    (a marker does not record who wrote the code). ``check`` applies it to the reviewers; the
    review turn of the findings-only reviewer (#416), outside the quorum, too."""
    if not (stands_in(model, cfg.agents) and cfg.review_policy.fallback_provider_ban):
        return False
    return authors is None or not foreign(profile(), authors)


def _reviewers(cfg, members, ctx):
    rp = cfg.review_policy
    by_provider = rp.provider_quorum
    if ctx.stage not in (TURN, PROJECT):
        # When choosing, an independence that cannot be verified holds no reviewer: the
        # selection reports it before anything else (``select_unverifiable``). The review turn
        # runs only after a selection that verified it, and keeps the checks of before.
        if (by_provider or ctx.level > 1) and ctx.authors is None:
            return Verdict(False, UNVERIFIABLE, '', 'a marker of the PR does not record who '
                                                    'wrote the code: the independence of the '
                                                    'reviewers cannot be verified')
        if not by_provider and ctx.level == 1 and not ctx.implementer:
            return Verdict(False, UNVERIFIABLE, '', 'neither the PR\'s marker nor the '
                                                    'implementer\'s key gives the implementer, '
                                                    'or a record of the PR does not say who '
                                                    'wrote the code: the independence of the '
                                                    'reviewer cannot be verified')
    authors = list(ctx.authors or [])
    cache = {}

    def profile(i, key, model):
        # Read only when a constraint needs it, once for each reviewer.
        if i not in cache:
            cache[i] = ctx.profile(key, model)
        return cache[i]
    checked = []
    for i, member in enumerate(members):
        key, model = member if isinstance(member, tuple) else (member, None)
        verdict = _role(key, 'reviewer')
        if not verdict:
            return verdict
        if key not in cfg.agents:
            return Verdict(False, CONFIGURED, key, f'`{key}` is not configured')
        if cfg.signs_for_role(key):
            return Verdict(False, ROLE_APP, key, f'`{key}` signs with a role app')
        if ctx.stage == PROJECT:
            continue
        # The model the reviewer runs: at ``TURN`` the turn's, else the one of the grade of the
        # PR (ADR 0010, Q10-6), the configured one without a scale.
        agent = model or cfg.agent(key).at_grade(ctx.grade)
        own = functools.partial(profile, i, key, model)
        # A fallback, or a grade model of another provider (``stands_in``).
        fallback = stands_in(agent, cfg.agents)
        # With fallback_provider_ban (#410), and with provider_quorum (#409), a fallback model
        # is never of an author's provider; unverifiable authors admit none under the ban.
        if banned_fallback(cfg, agent, own, ctx.authors):
            return Verdict(False, FALLBACK_PROVIDER_BAN, key,
                           f'a fallback of `{key}` is of the provider of an author of the PR, '
                           'or the authors are not known (fallback_provider_ban)')
        if fallback and by_provider and not foreign(own(), authors):
            return Verdict(False, FALLBACK_PROVIDER, key,
                           f'a fallback of `{key}` is of the provider of an author of the PR')
        if by_provider:
            if not all(independent(own(), a) for a in authors):
                return Verdict(False, AUTHOR, key,
                               f'`{key}` is not independent of an author of the PR')
        elif ctx.level == 1:
            if any(same_agent(agent, a) for a in ctx.implementer):
                return Verdict(False, IMPLEMENTER_AGENT, key,
                               f'`{key}` is the same agent as the implementer')
        elif (any(same_agent(agent, a) for a in authors)
              or not all(independent(own(), a) for a in authors)):
            return Verdict(False, AUTHOR, key,
                           f'`{key}` is the same agent as an author of the PR, or not '
                           'independent of one')
        checked.append((key, own))
    if ctx.stage in (CANDIDATE, PROJECT):
        return HOLDS
    keys = [key for key, _ in checked]
    if ctx.stage == GROUP and (len(set(keys)) != len(keys) or len(keys) != ctx.level):
        return Verdict(False, COUNT, '', f'level {ctx.level} requires {ctx.level} distinct '
                                         'reviewers')
    if not by_provider and ctx.level == 1:
        return HOLDS
    profiles = [own() for _, own in checked]
    peers = list(ctx.peers)
    if not all(distinct(a, b) for a, b in itertools.combinations(profiles, 2)) or not all(
            distinct(p, q) for p in profiles for q in peers):
        return Verdict(False, DISTINCT, '', 'the reviewers are not distinct')
    if by_provider and not provider_quorum(peers + list(ctx.waiting) + profiles, authors):
        return Verdict(False, PROVIDER_QUORUM, '', 'no reviewer is of a provider other than '
                                                   'every author\'s (provider_quorum)')
    return HOLDS


# devloop status (ADR 0012, section 3.1) ---------------------------------------------------
def choice_record(source):
    """The informative record of the PR's marker (``CHOICE_FIELD``) of an implementer chosen
    from ``source``: ``{source, scope}``. No receipt nor approval depends on it."""
    return {'source': source, 'scope': SOURCE_SCOPES[source]}


def _scope(scope, number):
    return f'only #{number}' if scope == ISSUE_SCOPE else 'whole project'


def _pool(cfg):
    return ', '.join(cfg.pool())


def runtime_set(keys):
    """The runtime default of the reviewers of the project (ADR 0012, P12-5) as a set of
    ``reviewerchoice.valid_set``: ``{keys, source, scope}``, with source ``runtime default`` and
    scope the whole project; None without one."""
    return {'keys': list(keys), 'source': RUNTIME, 'scope': PROJECT_SCOPE} if keys else None


def _chosen(choice):
    """The words of ``devloop status`` for a set of reviewers chosen for an issue or a PR (ADR
    0012, P12-3, ``reviewerchoice.valid_set``), or for the whole project (P12-5,
    ``runtime_set``)."""
    return (f'reviewers from the set {", ".join(choice["keys"])}, source {choice["source"]}, '
            f'scope {_scope(choice["scope"], choice.get("number"))}')


def issue_choice_line(cfg, number, key, problem, source, reviewers=None, runtime=None):
    """The line of ``devloop status`` of the ready issue ``number``: the implementer ``key`` the
    takeover would choose now (``implementer_decision``), with its ``source`` and scope, or why
    it would go to the operator (``problem``, in the project's language, the text of its
    escalation); and the set of reviewers chosen for the issue (``reviewers``, ADR 0012,
    P12-3), which passes to its PR, or else the runtime default of the reviewers (``runtime``,
    ``runtime_set``, P12-5), or else the reviewer pool in order, from the configuration, both for
    the whole project: the reviewers are chosen on the PR, for each round."""
    if problem:
        implementer = f'implementer not determined, to the operator at the takeover: {problem}'
    else:
        implementer = (f'implementer {key}, source {source}, scope '
                       f'{_scope(SOURCE_SCOPES[source], number)}')
    chosen = reviewers or runtime
    chosen = (_chosen(chosen) if chosen
              else f'reviewers from the pool {_pool(cfg)}, source default, scope whole project')
    return (f'agents of issue #{number}: {implementer}; {chosen}: each round of the PR chooses '
            'among them')


def pr_choice_line(cfg, pr, reviews, runtime=None):
    """The line of ``devloop status`` of the open PR ``pr``: the implementer of its marker, with
    the source and the scope the marker records (``CHOICE_FIELD``; a PR opened before P12-1
    records none, and the source is not deduced from the labels or the configuration of now),
    or, after a change of its implementer (ADR 0012, P12-6, ``implementer_records``), the one
    in effect, with source ``command`` and scope only the PR;
    the reviewers of the receipt of its latest round (``reviews``), or, before its first
    round, the pool they will be chosen from; and the set of reviewers chosen for the PR in
    effect (``PullRequest.reviewer_choice``, ADR 0012, P12-3), or else the runtime default of
    the reviewers (``runtime``, ``runtime_set``, P12-5), among which the next round chooses,
    with its source and scope."""
    meta = pr.meta or {}
    record = meta.get(CHOICE_FIELD)
    if (isinstance(record, dict) and record.get('source') in SOURCE_SCOPES
            and record.get('scope') in (ISSUE_SCOPE, PROJECT_SCOPE)):
        known = f'source {record["source"]}, scope {_scope(record["scope"], pr.issue)}'
    else:
        known = 'source not available'
    implementer = f'implementer {meta.get("implementer") or "?"}, {known}'
    # A change of the implementer of the PR in effect (ADR 0012, P12-6).
    changes = [r for r in getattr(pr, 'implementer_records', None) or ()
               if r.get('outcome') == 'chosen']
    if changes:
        implementer = (f'implementer {changes[-1]["key"]}, source {COMMAND}, scope '
                       f'{_scope(ISSUE_SCOPE, pr.number)}, in place of the marker\'s '
                       f'{meta.get("implementer") or "?"} ({len(changes)} change'
                       f'{"s" if len(changes) > 1 else ""})')
    records = [r for r in current_round(reviews) if r.get('source') == 'agent']
    receipt = receipt_of(records[0]) if records else None
    chosen = getattr(pr, 'reviewer_choice', None) or runtime
    if receipt is not None and receipt['reviewers']:
        reviewers = (f'reviewers {", ".join(receipt["reviewers"])} (level {receipt["level"]}, '
                     f'round {records[0].get("round")})')
    elif chosen:
        reviewers = 'reviewers not chosen yet: the first round chooses them on the diff of the PR'
    else:
        reviewers = (f'reviewers not chosen yet: the first round chooses them on the diff of '
                     f'the PR, from the pool {_pool(cfg)}')
    if chosen:
        return (f'agents of PR #{pr.number} (issue #{pr.issue}): {implementer}; {reviewers}; '
                f'next round: {_chosen(chosen)}')
    return (f'agents of PR #{pr.number} (issue #{pr.issue}): {implementer}; {reviewers}, '
            'source default, scope whole project')
