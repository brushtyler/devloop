"""The labels of the agents admitted to a role (ADR 0012, P12-4, section 3.3, D4 (a) and (c)).

``devloop setup`` creates, with ``ensure_labels``, the label of every agent admitted to a role
chosen for an issue or a PR: ``impl:<kind>`` for each implementer (``roles.implementer``, the
keys of ``[roles.implementers]``, every ``<kind>-implementer``) and ``rev:<kind>`` for each
reviewer of ``roles.reviewers``, the default's included, with the description of the agent and
of the role. Only a key of the form ``<kind>-<role>`` has one: no other key is chosen for an
issue. The projection of a choice creates a label still missing (``dispatch_choice``, D4 (c)),
and neither ``tick`` nor ``run`` creates them at startup.

The label of an agent no longer admitted **stays**: devloop deletes no label and renames none
of the agents'. ``devloop setup`` only updates its description (``agent not configured``).
``devloop status`` warns of the labels of the admitted agents missing in the repository
(``missing_lines``) and lists, a line each, the open issues and PRs whose choice in effect names
an agent no longer admitted (``choice_lines``): at the takeover or at the round the choice is not
applied, as before.
"""

from . import agentchoice as impl
from . import reviewerchoice as rev
from .config import IMPLEMENTER_LABEL, REVIEWER_LABEL
from .i18n import ENGLISH, Catalog

TEXTS = Catalog(
    en={
        'unconfigured_implementer': 'Implementer of the issue: {kind}, agent not configured',
        'unconfigured_reviewer': 'Reviewer of the issue or the PR: {kind}, agent not configured',
    },
    it={
        'unconfigured_implementer': 'Implementer dell\'issue: {kind}, agent non configurato',
        'unconfigured_reviewer': ('Reviewer dell\'issue o della PR: {kind}, agent non '
                                  'configurato'),
    },
)


def _roles(cfg):
    """``(prefix, module, keys, text)`` of each role chosen for an issue or a PR: the label
    prefix, the module of its choice, the keys admitted in order (the default first) and the key
    of the description of an agent not configured."""
    implementers = dict.fromkeys([cfg.implementer, *(key for _, key in cfg.implementers),
                                  *sorted(impl.admitted_keys(cfg))])
    return ((IMPLEMENTER_LABEL, impl, tuple(implementers), 'unconfigured_implementer'),
            (REVIEWER_LABEL, rev, tuple(dict.fromkeys(cfg.pool())), 'unconfigured_reviewer'))


def admitted_labels(cfg, language=ENGLISH):
    """``{label: (color, description)}`` of the agents admitted to each role, in the order of
    the roles and of their keys: one for each key of the form ``<kind>-<role>``."""
    found = {}
    for _, module, keys, _ in _roles(cfg):
        t = module.TEXTS.texts(language)
        for key in keys:
            if module._key_of(module.kind_of(key)) == (key, ''):
                found.setdefault(module.label_of(key), (module.LABEL_COLOR,
                                                        t('label_description', agent=key)))
    return found


def unconfigured_labels(cfg, names, language=ENGLISH):
    """``{label: (color, description)}`` of the labels among ``names`` of an agent no longer
    admitted to its role: an ``impl:`` or ``rev:`` label that names an agent (its kind, or its
    whole key) whose key is not admitted, and that is not the label of an admitted key. Any
    other name is not an agent's label, and stays out."""
    found = {}
    for name in sorted(names):
        for prefix, module, keys, text in _roles(cfg):
            if not name.startswith(prefix):
                continue
            key, problem = module._key_of(name[len(prefix):])
            if (not problem and key not in keys
                    and name not in {module.label_of(k) for k in keys}):
                found[name] = (module.LABEL_COLOR, TEXTS.texts(language)(
                    text, kind=module.kind_of(key)))
    return found


def ensure(gh, cfg, language=ENGLISH):
    """Create or update the label of every admitted agent, and the description of the label of
    every agent no longer admitted that the repository has. Returns the names of the latter."""
    for name, (color, description) in admitted_labels(cfg, language).items():
        gh.ensure_label(name, color, description)
    stale = unconfigured_labels(cfg, gh.repo_labels(), language)
    for name, (color, description) in stale.items():
        gh.ensure_label(name, color, description)
    return list(stale)


def missing_labels(cfg, names):
    """The labels of the admitted agents that are not among ``names``, in their order."""
    names = set(names)
    return [name for name in admitted_labels(cfg) if name not in names]


def missing_lines(cfg, names):
    """The lines of ``devloop status`` of the labels of the admitted agents that are not among
    ``names``, the labels of the repository: one line, or none."""
    missing = missing_labels(cfg, names)
    if not missing:
        return []
    return [f'agent labels: missing {", ".join(missing)}, of the admitted agents: `devloop '
            'setup` creates them, and so does the first choice that names the agent']


def unconfigured_keys(cfg, role, keys):
    """The keys among ``keys`` that are not admitted to ``role`` (``agentchoice.ROLE`` or
    ``reviewerchoice.ROLE``), in their order."""
    admitted = next(k for _, module, k, _ in _roles(cfg) if module.ROLE == role)
    return [key for key in keys if key and key not in admitted]


def choice_lines(cfg, name, implementer=None, reviewers=(), pr=False):
    """The lines of ``devloop status`` of the issue or the PR ``name`` (``issue #7``) whose
    choice in effect names an agent no longer admitted: ``implementer``, the key of its
    implementer's choice (None without one; on a PR, ``pr``, that of its latest change, ADR
    0012, P12-6), ``reviewers``, the keys of its reviewers' set."""
    lines = []
    use = ('the next fix or sync does not run it and sends the PR' if pr
           else 'the takeover does not apply it and sends the issue')
    for key in unconfigured_keys(cfg, impl.ROLE, [implementer] if implementer else []):
        lines.append(f'{name}: its choice names the implementer {key}, which is not configured: '
                     f'{use} to the operator as configuration')
    keys = unconfigured_keys(cfg, rev.ROLE, reviewers)
    if keys:
        lines.append(f'{name}: its choice names the reviewers {", ".join(keys)}, not configured '
                     'in roles.reviewers: the rounds leave them out, and a set left without '
                     'enough reviewers goes to the operator as before')
    return lines
