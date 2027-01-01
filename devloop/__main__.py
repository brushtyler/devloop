"""devloop command line: python3 -m devloop
{setup,status,apps,tick,run,cleanup,gc,follow,watch,pin,report,direction,fallback,token,clone,
fetch,notify,measure}."""

import argparse
import dataclasses
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext, redirect_stdout
from pathlib import Path

from . import (activity, agentdefault, agentlabels, apilimit, direction, diskspace, events,
               follow, github_measures, measures, notify, pin, quota, redact, report, rest,
               runloop, sharednotice, statusjson, stopextend, stopnotice, testcost, token, tracking,
               unavailability, waits, watch)
# ``agent_modes`` is in ``agents`` since #1012, for ``devloop status --json`` too; still here for
# its readers.
from .agents import (TEST_COMMANDS, AgentRunner, agent_modes, checked_commands, command_checks,
                     isolated_env)
from .agentuser import GH_CONFIG, SHARED_DIR, WORKTREES_DIR, AgentUser, AgentUserError, SharedDir
from .agentuser import check as check_isolation
from .turnunit import TurnUnitError, TurnUnits
from .apps import DISPATCHER, FETCH, MERGER, AppAuth, Identities, find_key, repo_url
from .config import (INSTALL_ROOT, PROJECT_CONFIG, AppConfig, Config, ConfigError, Reloader,
                     compose_sources, fingerprint, load_config,
                     missing_project_tables, quota_group_of, read_sources, read_toml,
                     effective_tests, requested_tests, tests_in_use,
                     repo_lock_name, same_quota_group_fallbacks, unknown_quota_group_models)
from .context import both_labels_warning, label_transition
from .dispatch_actions import PendingPushes
from .dispatch_advisory import AdvisoryFailures, AdvisoryResults
from .dispatch_base import MainAlerts
from .dispatch_choice import ChoiceResume, ChoiceStart
from .dispatch_integrity import status_lines as integrity_status_lines
from .dispatcher import (Dispatcher, TickLog, Workers, ensure_labels, pr_counts_line,
                         pr_status_line)
from .github import GH_TMP_DIR, GitHub, GitHubError
from .housekeeping import Housekeeping
from .i18n import ENGLISH, Catalog
from .journal import MIB, TurnJournal
from .ledger import Ledger
from .localtests import Tests
from .markdown import dispatcher_header, publishable
from .outbox import for_identities
from .planning import plan, queue_lines
from .queuenotice import QueueNotices, gap_for
from .stall import StallWatch
from .tracking import TRACKING_ACTIVE, tracking_issues
from .visual import Snapshots as VisualSnapshots
from .conditional import Selections as ConditionalSelections
from .workspace import NO_BYTECODE, Workspace, WorkspaceError
from .workspace import clone as workspace_clone

# The descriptor of the dispatcher lock, passed on by a restart from a new pinned copy (#174).
LOCK_FD = 'DEVLOOP_LOCK_FD'
# The descriptor of the repository lock (ADR 0006, R8), passed on like ``LOCK_FD``.
REPO_LOCK_FD = 'DEVLOOP_REPO_LOCK_FD'
# The state_dir given to the launcher (``scripts/devloop-pinned --state-dir``, ADR 0006, R1).
STATE_ENV = 'DEVLOOP_STATE_DIR'
# Per-worktree sparse checkout with --no-cone requires Git 2.35.
# Git merge-tree --write-tree requires 2.38.
MIN_GIT_VERSION = (2, 38)
# The tables of the project file whose absence was last reported on alert_issue (#462).
TABLES_ALERTED = 'project-tables-alerted.json'
# The record that the agents running as the dispatcher's user were reported on alert_issue (#490).
AGENT_USER_ALERTED = 'agent-user-alerted'
# The agents whose fallbacks all share the primary's quota group last reported on alert_issue
# (ADR 0010, section 3.3, #1090).
QUOTA_GROUPS_ALERTED = 'quota-groups-alerted.json'
# The warnings of the start on alert_issue in the project's ``language`` (#635); English for a
# language without translation.
WARNING_TEXTS = Catalog(
    en={
        'tables_title': 'Tables of the project file missing',
        'tables_pinned': 'The copy pinned at commit `{sha}`',
        'tables_running': 'The running copy of devloop',
        'tables_text': ('{copy} reads {listed} from the project file, but neither the project '
                        'file nor the overlay defines them. devloop starts all the same:\n\n'
                        '{effects}\n\nThey must be added to the '
                        'project file (`project.toml` in the state directory), with the loop '
                        'stopped. This warning does not repeat while the missing tables stay the '
                        'same.'),
        # What each missing table changes (#1172): one item of the alert, and a line of the log.
        'tables_prompts': 'without `[prompts]` the prompts lack the data of the project: degraded',
        'tables_tests': 'without `[tests]` the selection of the tests is degraded',
        'tables_tests_full': ('without `[tests]` the local tests do not change: '
                              '`local_tests = "full"` runs the whole `test_cmd`, which needs no '
                              'selection'),
        'tables_tests_changed': ('without `[tests] selection` `local_tests = "changed"` falls back '
                                 'to `"full"`: the local tests run the whole `test_cmd`, no test '
                                 'is lost, only time'),
        'tables_tests_none': ('without `[tests]` the local tests do not change: '
                              '`local_tests = "none"` runs none'),
        'tables_ci_rerun': ('without `[tests] selection` and `ci_log_format` `ci_rerun_unrelated` '
                            'is off: a failure of the CI is never re-run without a round, and the '
                            'summary of the CI has no suite lines'),
        'tables_ci_off': ('without `[tests] ci_log_format` the summary of the CI has no suite '
                          'lines; `ci_rerun_unrelated` is already off'),
        'tables_tests_restart': ('these effects of `[tests]` apply only after a restart: until '
                                 'then the running values stay in use, {running}, as for every '
                                 'key that needs a restart'),
        'agent_user_title': 'Agents without a dedicated user',
        'agent_user_text': ('`[agent_user] name` is empty: the agents and the test command run as '
                            'the dispatcher\'s user, and can read the keys of the GitHub Apps, '
                            'the `state_dir` and the overlay. devloop goes on.\n\nTo enable the '
                            'agent user (#415): `ops/host/migrate.md`, section "Attivazione '
                            'dell\'utente degli agent (#415)". This warning does not repeat while '
                            'the key stays empty.'),
        'quota_groups_title': 'Fallbacks in the same quota group',
        'quota_groups_item': ('- the fallbacks of `{agent}` are not a fallback against an '
                              'exhausted quota (all in quota group `{group}`)'),
        'quota_groups_text': ('These agents have fallback models that all belong to the same '
                              'quota group as their primary model:\n\n{listed}\n\ndevloop starts '
                              'all the same: those fallbacks still cover a retired or unknown '
                              'model, but an exhausted quota skips the whole group. Add a '
                              'fallback in another quota group, or rely on another reviewer in '
                              'the pool. This warning does not repeat while the configuration '
                              'stays the same.'),
    },
    it={
        'tables_title': 'Tabelle del file di progetto assenti',
        'tables_pinned': 'La copia fissata al commit `{sha}`',
        'tables_running': 'La copia di devloop in esecuzione',
        'tables_text': ('{copy} legge dal file di progetto {listed}, ma né il file di progetto '
                        'né l\'overlay le definiscono. devloop parte lo stesso:\n\n{effects}\n\n'
                        'Vanno aggiunte al file di progetto '
                        '(`project.toml` nella directory di stato), a loop fermo. Questo avviso '
                        'non si ripete finché le tabelle assenti restano le stesse.'),
        'tables_prompts': 'senza `[prompts]` i prompt non hanno i dati del progetto: degradati',
        'tables_tests': 'senza `[tests]` la selezione dei test è degradata',
        'tables_tests_full': ('senza `[tests]` i test locali non cambiano: '
                              '`local_tests = "full"` esegue tutto il `test_cmd`, che non usa '
                              'nessuna selezione'),
        'tables_tests_changed': ('senza `[tests] selection` `local_tests = "changed"` ricade su '
                                 '`"full"`: i test locali eseguono tutto il `test_cmd`, nessun '
                                 'test si perde, solo tempo'),
        'tables_tests_none': ('senza `[tests]` i test locali non cambiano: '
                              '`local_tests = "none"` non ne esegue nessuno'),
        'tables_ci_rerun': ('senza `[tests] selection` e `ci_log_format` `ci_rerun_unrelated` è '
                            'spento: un fallimento della CI non si riesegue mai senza un round, e '
                            'il riepilogo della CI non ha le righe della suite'),
        'tables_ci_off': ('senza `[tests] ci_log_format` il riepilogo della CI non ha le righe '
                          'della suite; `ci_rerun_unrelated` è già spento'),
        'tables_tests_restart': ('questi effetti di `[tests]` valgono solo dopo un riavvio: fino '
                                 'ad allora restano in uso i valori correnti, {running}, come per '
                                 'ogni chiave che richiede un riavvio'),
        'agent_user_title': 'Agent senza utente dedicato',
        'agent_user_text': ('`[agent_user] name` è vuoto: gli agent e il comando dei test girano '
                            'come l\'utente del dispatcher, e possono leggere le chiavi delle '
                            'GitHub App, lo `state_dir` e l\'overlay. devloop continua.\n\nPer '
                            'attivare l\'utente degli agent (#415): `ops/host/migrate.md`, '
                            'sezione "Attivazione dell\'utente degli agent (#415)". Questo avviso '
                            'non si ripete finché la chiave resta vuota.'),
        'quota_groups_title': 'Riserve nello stesso gruppo di quota',
        'quota_groups_item': ('- le riserve di `{agent}` non sono una riserva contro la quota '
                              '(tutte nel gruppo `{group}`)'),
        'quota_groups_text': ('Questi agent hanno riserve che ricadono tutte nello stesso gruppo '
                              'di quota del modello principale:\n\n{listed}\n\ndevloop parte lo '
                              'stesso: le riserve restano utili per un modello ritirato o '
                              'sconosciuto, ma una quota esaurita salta l\'intero gruppo. '
                              'Aggiungere una riserva di un altro gruppo, oppure fare affidamento '
                              'su un altro reviewer del pool. Questo avviso non si ripete finché '
                              'la configurazione resta la stessa.'),
    })


def main_checkout():
    """The main checkout of the repository containing the current directory: the managed
    repository (ADR 0006, R1)."""
    common = subprocess.run(['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                            capture_output=True, text=True, check=True).stdout.strip()
    return Path(common).parent


def state_path(cfg, root):
    """The ``state_dir`` of ``cfg``: absolute, or relative to the managed repository's main
    checkout ``root``. When the launcher was given a state_dir (``STATE_ENV``, ADR 0006, R1),
    this must be the same directory, else ``ConfigError``: the launcher reads the pinned copy and
    the overlay there, and devloop would write its pins and its state elsewhere."""
    state = root / cfg.state_dir
    given = os.environ.get(STATE_ENV)
    if given and Path(given).resolve() != state.resolve():
        raise ConfigError(f'state_dir: {state} is not the directory given to the launcher, '
                          f'{given}: set state_dir = "{given}" in its {pin.LOCAL_CONFIG}')
    return state


def project_of(args):
    """The project file given with ``--project-config`` (ADR 0006, R2), or None."""
    return getattr(args, 'project_config', None) or None


def tracked(root, path):
    """Whether git tracks ``path`` in the checkout ``root``."""
    try:
        return subprocess.run(['git', '-C', str(root), 'ls-files', '--error-unmatch', '--',
                               str(path)], capture_output=True).returncode == 0
    except OSError:
        return False


def check_project(project, state, root):
    """``ConfigError`` unless the project file ``project`` (ADR 0006, R2), if any, is
    ``<state_dir>/project.toml`` on the host, not a symbolic link, not a file the managed
    repository (its main checkout ``root``) tracks, and, at the path it resolves to (a
    state_dir reached through a link), not a file the git checkout holding it tracks: the
    project file never comes from the repository, a PR branch or the worktree of a turn. Its
    reads refuse a link too (``config.read_project_bytes``)."""
    if project is None:
        return
    expected = Path(state) / PROJECT_CONFIG
    if Path(project).resolve() != expected.resolve():
        raise ConfigError(f'project file: {project} is not {expected}: the project file is '
                          f'{PROJECT_CONFIG} in the state_dir, on the host')
    if Path(project).is_symlink() or expected.is_symlink():
        raise ConfigError(f'project file: {expected} is a symbolic link: the project file is a '
                          'regular file of the host, in the state_dir')
    if tracked(root, expected):
        raise ConfigError(f'project file: {expected} is a file of the managed repository: the '
                          'project file belongs to the host, never to the repository')
    real = expected.resolve()
    if tracked(real.parent, real):
        raise ConfigError(f'project file: {expected} is {real}, a file of a git checkout (the '
                          'repository, a worktree or another clone): the project file belongs '
                          'to the host, never to the repository')


def load_sources(args, root=None):
    """``(configuration, sources)`` of ``args``: the installation's, the project file (ADR
    0006, R2) and the overlay, with the files as they were read (``config.read_sources``). A
    project file given is checked (``check_project``) on the main checkout ``root`` (default:
    ``main_checkout()``)."""
    sources = read_sources(args.config, args.local_config, project_of(args))
    cfg = load_config(sources=sources)
    if project_of(args) is not None:
        root = root or main_checkout()
        check_project(project_of(args), state_path(cfg, root), root)
    return cfg, sources


def load(args, root=None):
    """The configuration of ``args``, as ``load_sources``."""
    return load_sources(args, root)[0]


def config_recorder(journal, when, log):
    """The trace T1 (ADR 0006, K1): ``record(fingerprint, only_if_changed=False)`` writes the
    configuration in the journal (``TurnJournal.configuration``) and says in the log what it
    recorded: the hashes and each trust key changed, before and after."""
    def short(sha):
        return sha[:12] if sha else 'none'

    def record(print_, only_if_changed=False):
        first = not journal.configurations()
        changes = journal.configuration(when, print_, only_if_changed=only_if_changed)
        if changes is None:
            return
        log(f'config ({when}): overlay {short(print_.get("overlay"))}, project file '
            f'{short(print_.get("project"))}, effective {short(print_.get("effective"))}'
            + (f': not valid, {print_["error"]}' if print_.get('error') else ''))
        if first:
            log(f'config: first record of the trust keys ({len(changes)})')
            return
        for change in changes:
            log(f'config: trust key {change["key"]} {change["old"]!r} -> {change["new"]!r}')
    return record


def record_start(dispatcher, log):
    """Record the configuration the dispatcher starts with in its journal (ADR 0006, T1): the
    ``fingerprint`` of the very files ``build`` read (``dispatcher.config_print``), never a new
    read; nothing for a dispatcher without a journal of its own. Returns the recorder of the
    reloads, or None."""
    journal = getattr(getattr(dispatcher, 'ledger', None), 'journal', None)
    if not isinstance(journal, TurnJournal):
        return None
    print_ = getattr(dispatcher, 'config_print', None)
    if print_ is None:
        raise ConfigError('the dispatcher has no record of the configuration it was built with')
    record = config_recorder(journal, 'start', log)
    record(print_)
    reload = config_recorder(journal, 'reload', log)
    # The first reload reads the files in any case: recorded only when they changed since.
    return lambda print_: reload(print_, only_if_changed=True)


def ping_alert(notifier, issue, language=ENGLISH):
    """The ping of an alert just published on ``issue``, ``[run].alert_issue`` (#593), as
    ``BaseMixin._ping_alert``: only its number, to the operator's phone. Never raises."""
    if notifier is not None:
        notifier.notify(notify.TEXTS.texts(language)('alert', issue=issue),
                        key=f'alert-issue:{issue}')


def running_tests_text(running):
    """The test modes ``running`` (``config.tests_in_use``) as the keys that set them, for the
    warning of the missing ``[tests]`` (#1172)."""
    local_tests, ci_rerun, selection, ci_log_format = running
    keys = [f'`local_tests = "{local_tests}"`',
            f'`ci_rerun_unrelated = {"true" if ci_rerun else "false"}`']
    keys += [f'`[tests] {key} = "{value}"`'
             for key, value in (('selection', selection), ('ci_log_format', ci_log_format))
             if value]
    return ', '.join(keys)


def table_effects(missing, tests=None, running=None):
    """The ``(key, fields)`` of ``WARNING_TEXTS`` that say what each table of ``missing``
    changes (#1172): for ``[tests]``, with the ``config.requested_tests`` ``tests``, whether
    the local tests stay as asked or ``changed`` falls back to ``full`` (ADR 0006, R5), and what
    the CI logs lose; without ``tests``, only that the selection is degraded. ``running``, the
    ``config.tests_in_use`` of the configuration in use: when it differs from what those
    effects give (a reload, whose test modes wait for a restart), one more item says that they
    apply only after a restart, with the values in use until then. Diagnostic only: the
    fallbacks are ``parse_config``'s."""
    keys = []
    if 'prompts' in missing:
        keys.append(('tables_prompts', {}))
    if 'tests' in missing:
        if tests is None:
            keys.append(('tables_tests', {}))
        else:
            local_tests, ci_rerun = tests
            keys.append(({'full': 'tables_tests_full', 'changed': 'tables_tests_changed',
                          'none': 'tables_tests_none'}.get(local_tests, 'tables_tests'), {}))
            keys.append(('tables_ci_rerun' if ci_rerun else 'tables_ci_off', {}))
            after = (*effective_tests(local_tests, ci_rerun, Tests()), '', '')
            if running is not None and tuple(running) != after:
                keys.append(('tables_tests_restart', {'running': running_tests_text(running)}))
    return keys


def tables_notice(warn, cfg):
    """The ``notice`` of the ``Reloader`` of ``devloop run``: the ``warn`` of
    ``project_tables_warning`` with the tables and the test modes of the files just read, and
    the test modes of ``cfg``, which stay in use until a restart (#1172)."""
    return lambda data: warn(missing_project_tables(data), requested_tests(data),
                             tests_in_use(cfg))


def project_tables_warning(alert_issue, state, gh, out=None, copy=None, language=ENGLISH,
                           notifier=None):
    """The warning of the tables of the project file that this copy knows and the configuration
    lacks (#462, ``config.missing_project_tables``): ``warn(missing)`` writes it in the log
    each time, at the start and at each reload, and on ``alert_issue`` once for each set of
    missing tables (``TABLES_ALERTED`` in ``state``; forgotten when none is missing, so that a
    later loss is reported again). One attempt; a failure is logged and tried at the next
    call. ``copy`` (default: the installation this runs from) names the copy in the alert;
    ``out`` (default: ``log``) writes the lines; ``language``, the project's, the alert
    (#635). ``tests``, the ``config.requested_tests`` of the same configuration, tells what the
    lack of ``[tests]`` changes: the local tests already full, a fallback from ``changed`` to
    ``full``, the CI logs (#1172); without it, only that the selection is degraded. ``running``,
    the ``config.tests_in_use`` of the configuration in use, tells on a reload the test modes
    that stay in use until a restart (``table_effects``)."""
    path = Path(state) / TABLES_ALERTED

    def warn(missing, tests=None, running=None):
        _warn(missing, tests, running, out or log)  # ``log`` is read at the call: defined below

    def _warn(missing, tests, running, log):
        if not missing:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                log(f'config: {TABLES_ALERTED} not removed: {exc}')
            return
        tables = ', '.join(f'[{name}]' for name in missing)
        log(f'config: this copy reads {tables} from the project file, and the configuration '
            'has none: devloop runs without them; add them to the project file')
        effects = table_effects(missing, tests, running)
        english = WARNING_TEXTS.texts(ENGLISH)
        for key, fields in effects:
            log('config: ' + english(key, **fields).replace('`', ''))
        try:
            alerted = json.loads(path.read_text(encoding='utf-8')).get('missing')
        except (OSError, ValueError, AttributeError):
            alerted = None
        if alerted == list(missing):
            return
        if not alert_issue:
            log('config: no [run].alert_issue is configured: no alert for the missing tables')
            return
        sha = pin.copy_commit(INSTALL_ROOT if copy is None else copy)
        listed = ', '.join(f'`[{name}]`' for name in missing)
        t = WARNING_TEXTS.texts(language)
        body = publishable(
            dispatcher_header() + f'\n## {t("tables_title")}\n\n'
            + t('tables_text', listed=listed,
                effects='\n'.join(f'- {t(key, **fields)}.' for key, fields in effects),
                copy=t('tables_pinned', sha=sha[:12]) if sha else t('tables_running')))
        try:
            gh.comment(alert_issue, body)
        except Exception as exc:  # one attempt only: its class, never its output
            log(f'config: the alert of the missing tables on #{alert_issue} could not be '
                f'published ({type(exc).__name__})')
            return
        log(f'config: alert of the missing tables published on #{alert_issue}')
        ping_alert(notifier, alert_issue, language)
        try:
            tmp = path.with_name(f'.{TABLES_ALERTED}-{os.getpid()}')
            tmp.write_text(json.dumps({'missing': list(missing)}) + '\n', encoding='utf-8')
            os.replace(tmp, path)
        except OSError as exc:
            log(f'config: the alert of the missing tables not recorded, it may repeat: {exc}')
    return warn


def agent_user_warning(off, alert_issue, state, gh, out=None, language=ENGLISH, notifier=None):
    """The warning of the agents running as the dispatcher's user (#490): with
    ``[agent_user] name`` empty (``off``), at the start of ``tick`` and ``run``, a line in the
    log each time and a comment on ``alert_issue`` once (``AGENT_USER_ALERTED`` in ``state``;
    forgotten when an agent user is set, so that a later return to none is reported again).
    Only a warning: devloop goes on. One attempt; a failure is logged and tried at the next
    start. ``out`` (default: ``log``) writes the lines; ``language``, the project's, the
    comment (#635)."""
    out = out or log
    path = Path(state) / AGENT_USER_ALERTED
    if not off:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            out(f'agent_user: {AGENT_USER_ALERTED} not removed: {exc}')
        return
    out('agent_user: [agent_user] name is empty: the agents and the tests run as the '
        "dispatcher's user, and can read the keys of the apps, state_dir and the overlay")
    if path.exists():
        return
    if not alert_issue:
        out('agent_user: no [run].alert_issue is configured: no alert for the agent user')
        return
    t = WARNING_TEXTS.texts(language)
    body = publishable(dispatcher_header() + f'\n## {t("agent_user_title")}\n\n'
                       + t('agent_user_text'))
    try:
        gh.comment(alert_issue, body)
    except Exception as exc:  # one attempt only: its class, never its output
        out(f'agent_user: the alert on #{alert_issue} could not be published '
            f'({type(exc).__name__})')
        return
    out(f'agent_user: alert published on #{alert_issue}')
    ping_alert(notifier, alert_issue, language)
    try:
        path.write_text('alerted\n', encoding='utf-8')
    except OSError as exc:
        out(f'agent_user: the alert not recorded, it may repeat: {exc}')


def quota_groups_warning(cfg, state, gh, out=None, language=None, notifier=None):
    """Startup warnings for quota groups (ADR 0010, sections 3.1 and 3.3, #1090):

    - log every configured model (primary or fallback) whose quota group is neither declared nor
      recognised by ``DEFAULT_QUOTA_GROUPS`` (treated as a group of its own);
    - warn for every agent whose ``fallback_models`` all share the quota group of its primary
      model: in the log each time, and once on ``[run].alert_issue`` (``QUOTA_GROUPS_ALERTED``
      in ``state``; forgotten when none matches, so a later regression warns again). Warning
      only: devloop starts all the same."""
    out = out or log
    language = cfg.language if language is None else language
    for key, model in unknown_quota_group_models(cfg):
        out(f'quota_group: {key}: model {model} has no declared or default quota_group: '
            'treated as a group of its own')
    same = same_quota_group_fallbacks(cfg)
    path = Path(state) / QUOTA_GROUPS_ALERTED
    if not same:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            out(f'quota_group: {QUOTA_GROUPS_ALERTED} not removed: {exc}')
        return
    for key, group in same:
        out(f'quota_group: all fallbacks of {key} are in quota group {group}: they are not a '
            'fallback against an exhausted quota (they still cover a retired model)')
    current = [[key, group] for key, group in same]
    try:
        alerted = json.loads(path.read_text(encoding='utf-8')).get('same_group')
    except (OSError, ValueError, AttributeError):
        alerted = None
    if alerted == current:
        return
    alert_issue = cfg.run.alert_issue
    if not alert_issue:
        out('quota_group: no [run].alert_issue is configured: no alert for fallbacks in the '
            'same quota group')
        return
    t = WARNING_TEXTS.texts(language)
    listed = '\n'.join(t('quota_groups_item', agent=key, group=group) for key, group in same)
    body = publishable(dispatcher_header() + f'\n## {t("quota_groups_title")}\n\n'
                       + t('quota_groups_text', listed=listed))
    try:
        gh.comment(alert_issue, body)
    except Exception as exc:  # one attempt only: its class, never its output
        out(f'quota_group: the alert on #{alert_issue} could not be published '
            f'({type(exc).__name__})')
        return
    out(f'quota_group: alert published on #{alert_issue}')
    ping_alert(notifier, alert_issue, language)
    try:
        tmp = path.with_name(f'.{QUOTA_GROUPS_ALERTED}-{os.getpid()}')
        tmp.write_text(json.dumps({'same_group': current}) + '\n', encoding='utf-8')
        os.replace(tmp, path)
    except OSError as exc:
        out(f'quota_group: the alert not recorded, it may repeat: {exc}')


def installation_source(cfg, root):
    """The main checkout of the installation's source (``pin.source_root``, ADR 0006, R1):
    ``root`` without ``source``. ``ConfigError`` when ``source`` is not a git checkout."""
    try:
        return pin.source_root(root, cfg.source)
    except pin.PinError as exc:
        raise ConfigError(str(exc)) from exc


def auto_pinner(cfg, root, state, local, log, **kw):
    """The pin after a merge (``pin.AutoPin``) on ``root``, or None when the installation's
    source is not the managed repository (ADR 0006, R1): a merge in another project never
    touches the installation, and ``[pin] auto`` is then off, with a line in the log."""
    source = installation_source(cfg, root)
    if source.resolve() == Path(root).resolve():
        return pin.AutoPin(root, state, local, log=log, **kw)
    if cfg.pin.auto:
        log(f'auto-pin off: the installation comes from {source}, not from the managed '
            'repository; pin a tag of the source by hand')
    return None


def _inherited_lock(lock_path, var=LOCK_FD, mode='w'):
    """The lock a process that restarted itself from a new pinned copy passed on open in ``var``
    (#174), or None. Only a descriptor of this very lock file counts."""
    value = os.environ.pop(var, None)
    if not value or not value.isdigit():
        return None
    fd = int(value)
    try:
        if not os.path.samestat(os.fstat(fd), os.stat(lock_path)):
            return None
    except OSError:
        return None
    os.set_inheritable(fd, False)
    return open(fd, mode)


class LockHeld(SystemExit):
    """The exit of a command refused because another dispatcher holds the lock of its
    state_dir: the execution of devloop run is that one, not this (#1175, ``notify_refused``)."""


@contextmanager
def single_instance(lock_path):
    """Hold ``lock_path`` while the block runs; the open file is yielded, so that a restart from
    a new pinned copy can pass it on. ``LockHeld`` when another dispatcher holds it."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _inherited_lock(lock_path) or open(lock_path, 'w') as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockHeld('devloop: another dispatcher is running (lock held)') from None
        yield fh


def repo_lock_path(cfg):
    """``<repo_lock_dir>/<owner>--<name>.lock`` of ``cfg.repo`` (ADR 0006, R8), or None when
    ``repo_lock_dir`` is not set."""
    directory = getattr(cfg, 'repo_lock_dir', '')
    if not directory:
        return None
    return Path(directory).expanduser() / repo_lock_name(cfg.repo)


def _open_repo_lock(path):
    """The descriptor of the repository lock ``path``, read-only and never through a symlink
    (ADR 0006, R8). A lock that exists is opened as it is, without ``O_CREAT``: devloop neither
    creates nor replaces it, and leaves its owner and its mode alone. Only a missing one is
    created, with ``O_EXCL``, and made readable by the other devloop users of the host whatever
    the umask: they open it too. ``OSError`` when it cannot be opened."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        return os.open(path, flags)
    except FileNotFoundError:
        pass
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        # Another dispatcher created it in between: it is theirs, opened as it is.
        return os.open(path, flags)
    try:
        os.fchmod(fd, 0o644)
    except OSError:
        os.close(fd)
        raise
    return fd


@contextmanager
def repo_lock(cfg):
    """Hold the repository lock of ``cfg`` (ADR 0006, R8) while the block runs, taken without
    waiting: while another dispatcher on the same ``repo`` holds it, whatever its state_dir and
    its user, devloop stops with a message that names the repository. The directory is the
    host's, prepared by the operator for every devloop user (ops): devloop does not create it.
    The file is opened read-only, which is enough for ``flock``, and never through a symlink;
    one that exists is opened without ``O_CREAT`` (``_open_repo_lock``). Yields the open file,
    or None without ``repo_lock_dir``."""
    path = repo_lock_path(cfg)
    if path is None:
        yield None
        return
    held = _inherited_lock(path, REPO_LOCK_FD, 'r')
    if held is None:
        if not path.parent.is_dir():
            sys.exit(f'devloop: repo_lock_dir {path.parent} is not a directory: the host has to '
                     'prepare it for every devloop user (ops/host/setup-devloop.sh)')
        try:
            fd = _open_repo_lock(path)
        except OSError as exc:
            sys.exit(f'devloop: the repository lock {path} cannot be opened: {exc.strerror}')
        held = open(fd, 'r')
    with held as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(f'devloop: another dispatcher is running on {cfg.repo} (repository lock '
                     f'{path} held)')
        yield fh


def log(message):
    print(f'{time.strftime("%H:%M:%S")} {message}', flush=True)


def agent_environment(cfg, gh_config, agent_user=None):
    """Environment for agent CLIs and the test command: :func:`isolated_env`, plus Bash time
    limits for Claude Code. A command may ask for up to the test timeout, which the full suite
    needs; one that asks for nothing stops after ``agent_command_timeout_seconds``, so a wait loop
    that never ends does not hold the turn for an hour (issue #96). An operator's own values are
    kept. With ``agent_user`` (#415): that user's HOME, USER and LOGNAME. No ``safe.directory``
    here: each turn and test run trusts only its own worktree (#500, ``AgentUser.git_env``)."""
    if agent_user is None:
        env = isolated_env(gh_config)
    else:
        env = agent_user.environment(isolated_env(gh_config))
    # The pinned copy on PYTHONPATH (#174) is devloop's own: the tests of a worktree import the
    # worktree's code.
    env.pop('PYTHONPATH', None)
    # The launcher's state_dir (ADR 0006, R1) is the dispatcher's: not that of the code under test.
    env.pop(STATE_ENV, None)
    # Python writes no bytecode (#660), whatever the operator's value: the tests an agent runs in
    # its turn leave a tracked __pycache__/ of the project as it is, out of the commit.
    env.update(NO_BYTECODE)
    for key, value in bash_limits(cfg).items():
        env.setdefault(key, value)
    return env


def bash_limits(cfg):
    """The Bash time limits of the agents' environment (#96), from ``cfg``."""
    return {'BASH_DEFAULT_TIMEOUT_MS': str(cfg.agent_command_timeout_seconds * 1000),
            'BASH_MAX_TIMEOUT_MS': str(cfg.test_timeout_seconds * 1000)}


def live_limits(dispatcher, cfg, daily=None, environ=None):
    """``devloop run`` (#980): the limits read again before a tick (``config.LIVE_KEYS`` and
    ``LIVE_TABLE_KEYS``) to the parts ``build`` made with those of the start, for what starts
    from now: the time, the stall check and the Bash limits of the turns (``AgentRunner.
    configure``; the operator's own values of ``environ``, default the process's, are kept), the
    limit of the journal, the copies a pin keeps, the interval of the notices and, with
    ``daily``, that of the summary. The dispatcher reads the others from its ``cfg``."""
    environ = os.environ if environ is None else environ
    runner = getattr(dispatcher, 'runner', None)
    if isinstance(runner, AgentRunner):
        runner.configure(cfg.agent_timeout_seconds, cfg.agent_stall_seconds,
                         cfg.agent_stall_action,
                         {k: v for k, v in bash_limits(cfg).items() if k not in environ})
    journal = getattr(getattr(dispatcher, 'ledger', None), 'journal', None)
    if isinstance(journal, TurnJournal):
        journal.max_bytes = cfg.journal_max_mib * MIB
    pinner = getattr(dispatcher, 'pinner', None)
    if isinstance(pinner, pin.AutoPin):
        pinner.keep = keep_pins(cfg)
    notifier = getattr(dispatcher, 'notifier', None)
    if isinstance(notifier, notify.Notifier) and notifier.policy.interval != cfg.notify.interval:
        notifier.policy = dataclasses.replace(notifier.policy, interval=cfg.notify.interval)
    if daily is not None:
        daily.interval = cfg.report.interval * 60


def build(args):
    root = main_checkout()
    cfg, sources = load_sources(args, root)
    state = state_path(cfg, root)
    command = getattr(args, 'command', None)
    if command in ('cleanup', 'gc'):
        worktrees = state / 'worktrees'
        try:
            owner = worktrees.stat().st_uid
        except FileNotFoundError:
            pass
        except OSError as exc:
            sys.exit(f'devloop {command}: cannot read the owner of {worktrees}: {exc}')
        else:
            uid = os.geteuid()
            if uid != owner:
                sys.exit(f'devloop {command}: run as the owner of {worktrees} '
                         f'(UID {owner}, current effective UID {uid})')
    try:
        # Every `gh` of the dispatcher with a temporary directory of its own (#545), the
        # repetitions of its reads in the log (#1081), and the wait on the limit of the GitHub
        # API of its identity, shared with `devloop watch` (#1159).
        identities = Identities.from_config(cfg, tmp_dir=state / GH_TMP_DIR, log=log,
                                            limits=apilimit.Limits(state))
    except OSError as exc:
        raise ConfigError(f'GitHub App key: {exc}. Set $DEVLOOP_APP_KEY_DIR or remove the app '
                          'from [apps] to use the ambient gh login.') from exc
    # The published texts name the parameters, not the host's paths (#583): the map of ops in
    # state_dir, with the dispatcher's own state_dir and key_dir prevailing.
    identities.redactor = redact.runtime(cfg, state, log=log)
    # Agents and the test command never see the operator's GitHub credentials. With an agent
    # user (#415) they run as that user, and what they need outside their worktree is in the
    # shared directory, the only entry of state_dir besides the worktrees that user reaches.
    agent_user = agent_user_of(cfg)
    shared = state / SHARED_DIR
    if agent_user:
        state.mkdir(parents=True, exist_ok=True)
        gh_config = SharedDir(shared).ensure(GH_CONFIG)  # no link followed
    else:
        gh_config = state / 'agent-gh-config'
        gh_config.mkdir(parents=True, exist_ok=True)
    agent_env = agent_environment(cfg, gh_config, agent_user)
    # With parallel actions (#176) each test run gets a temporary directory of its own. The
    # fetches of the managed repository, private too, go with a token of the dispatcher's app
    # limited to contents=read (#716), when [apps] has one.
    ws = Workspace(root, cfg.state_dir, cfg.base_branch, test_env=agent_env,
                   private_tmp=cfg.max_parallel_actions > 1, agent_user=agent_user,
                   fetch_auth=identities.fetch_auth)
    current = activity.Activity(state)
    # One log for the whole tick: each line whole, with the number of its action (#176).
    tick_log = TickLog(log)
    # Session transcripts are found where the agent CLIs write them, in their HOME.
    stall = StallWatch(cfg.agent_stall_seconds, cfg.agent_stall_action, log=tick_log,
                       activity=current, home=agent_env.get('HOME'))
    runner = AgentRunner(state / 'logs', cfg.agent_timeout_seconds, env=agent_env,
                         on_turn=lambda agent, prompt: current.turn(
                             agent.key, prompt, agent.model if agent.fallback_for else None),
                         stall=stall, agent_user=agent_user,
                         shared_dir=shared if agent_user else None,
                         seal=ws.seal, log=tick_log)
    ws.alert = tick_log  # the evidence kept before a worktree is replaced
    # Merges (#172) run with the merger's app (#201), the only one that gets contents=write,
    # or without it with the local gh login devloop runs with.
    # Without the dispatcher lock, status and a dry run read the journal of the turns and never
    # write it (#362): the running dispatcher keeps its chain in memory.
    read_only = command == 'status' or (command == 'tick' and getattr(args, 'dry_run', False))
    # The records written before a rename of the repository stay its own (#540).
    ledger = Ledger(None, state_dir=state, read_only=read_only,
                    journal_max_bytes=cfg.journal_max_mib * MIB,
                    repo_aliases=dict.fromkeys(cfg.repo_aliases, cfg.repo),
                    language=cfg.language)
    # With publication_outbox (#385), every client's comments, native reviews and pull requests
    # are in that journal before they are sent; never from status or a dry run, which do not
    # write it.
    if cfg.publication_outbox and not read_only:
        identities.outbox = for_identities(identities, ledger.journal, cfg.trusted_users,
                                           log=tick_log)
    gh = identities.github(DISPATCHER)
    ledger.gh = gh
    notifier = notify.from_config(cfg, state, log=tick_log)
    dispatcher = Dispatcher(cfg, gh, ws, runner, log=tick_log, identities=identities,
                            activity=current, ledger=ledger,
                            merger=identities.merger(),
                            pinner=auto_pinner(cfg, root, state, args.local_config, tick_log,
                                               project=project_of(args),
                                               fetch_lock=ws.shared_lock,
                                               keep=keep_pins(cfg)),
                            memory=unavailability.Memory(state),
                            quota_state=quota.Store(state),
                            quota_alerts=quota.Alerts(state),
                            advisory_results=AdvisoryResults(state),
                            advisory_failures=AdvisoryFailures(state),
                            main_alerts=MainAlerts(state),
                            pending_pushes=PendingPushes(state),
                            visual_snapshots=VisualSnapshots(state),
                            conditional_selections=ConditionalSelections(state),
                            choice_start=ChoiceStart(state),
                            choice_resume=ChoiceResume(state),
                            agent_defaults=agentdefault.Store(state),
                            test_cost=testcost.History(state),
                            disk_reservations=diskspace.Reservations(
                                state, registry=cfg.disk.registry_dir or None),
                            housekeeping=Housekeeping(state, ws, gh, ledger=ledger,
                                                      log=tick_log),
                            notifier=notifier,
                            # The notices of the queue (#1051): never from status or a dry
                            # run.
                            queue_notices=(None if read_only else
                                           QueueNotices(state, notifier, log=tick_log)),
                            operator_waits=waits.Episodes(state, log=tick_log))
    # What the trace T1 (ADR 0006, K1) records of the start: the files this configuration came
    # from, as they were read.
    data = compose_sources(sources)
    dispatcher.config_print = fingerprint(sources, data)
    # The tables of the project file this copy knows and the configuration lacks (#462).
    dispatcher.config_missing = missing_project_tables(data)
    # The test modes it asks for, before the fallbacks without [tests] (#1172).
    dispatcher.config_tests = requested_tests(data)
    # The agents run as the dispatcher's user (#490): a warning at the start.
    dispatcher.agent_user_off = agent_user is None
    # The roles at rest (#684): with [run] rest_dir no new work starts while a role rests.
    if not read_only:
        dispatcher.rest = rest.RestHold.from_config(cfg, state, log=tick_log,
                                                    notifier=dispatcher.notifier)
    return cfg, state, dispatcher


def agent_user_of(cfg, factory=AgentUser):
    """The ``AgentUser`` of ``[agent_user] name`` (#415), or None when it is empty. An unknown
    user is a ConfigError."""
    name = cfg.agent_user.name
    if not name:
        return None
    try:
        if cfg.agent_user.turn_helper:  # the turns in transient units (ADR 0011, #742)
            return factory(name, cli_denied=cfg.agent_user.cli_denied,
                           turn_helper=cfg.agent_user.turn_helper)
        return factory(name, cli_denied=cfg.agent_user.cli_denied)
    except AgentUserError as exc:
        raise ConfigError(str(exc)) from exc


def sweep_turn_units(agent_user, log=log):
    """At the start of ``tick`` and ``run``, under the dispatcher's lock (ADR 0011, 1.3): the
    turn units of the project that an earlier run left (a dispatcher killed, a restart of the
    host stopped halfway) are stopped and removed with their ``/tmp`` through the helper
    (``turnunit.TurnUnits.sweep``). A helper that cannot run, or a unit it cannot stop, stops
    devloop (``SystemExit``): no turn starts beside processes of an earlier one. Nothing
    without the turn units, or with a stand-in of the agent user."""
    units = getattr(agent_user, 'units', None)
    if not isinstance(units, TurnUnits):
        return
    try:
        lines = units.sweep()
    except TurnUnitError as exc:
        sys.exit(f'devloop: {exc}')
    for line in lines:
        log(f'turn units: {line}')


def check_agent_user(cfg, state, local_config, agent_user, log=log, me=None, git_dir=None,
                     env=None):
    """The startup check of the agent user (#415), before ``tick`` and ``run``
    (``agentuser.check``): an ``AgentUserError`` when it can read or enter ``key_dir`` (or
    ``$DEVLOOP_APP_KEY_DIR``) or the entries of ``state_dir``, read the local overlay, write
    ``git_dir`` (the repository's ``.git``), the worktrees directory or the fixed directories
    of the shared one, cannot write the directories of its turns, or cannot run git, with
    ``env`` (the environment of the turns), in a worktree of the dispatcher's user (#500).
    Nothing to check without an agent user; with ``[agent_user] check = false`` a warning in
    the log. Before it, also with ``check = false``: an ``AgentUserError`` when the environment
    devloop passes with ``sudo -E`` does not reach the agent user (sudo-rs, ``SETENV`` missing;
    #496)."""
    if agent_user is None:
        return
    agent_user.check_environment()
    if not cfg.agent_user.check:
        log(f'agent_user: the startup check of {agent_user.name} is off ([agent_user] check = '
            'false): for development only')
        return
    for sub in (WORKTREES_DIR, SHARED_DIR):
        (state / sub).mkdir(parents=True, exist_ok=True)
    key_dir = os.environ.get('DEVLOOP_APP_KEY_DIR') or cfg.app_key_dir
    check_isolation(agent_user, key_dir, state, local_config, me=me, git_dir=git_dir, env=env)


def check_keys(dispatcher, log=log):
    """The startup step of the agent keys (ADR 0005, P5-3, #407), before ``tick`` and ``run``:
    the memory of the models found unavailable moves from the keys before the migration
    (``claude``, ``codex``, ``agy``) to the keys that name their role
    (``unavailability.Memory.migrate``); then devloop stops (``SystemExit``) when an open PR of
    devloop has a marker that names a key not configured, or one of another role
    (``Dispatcher.key_problems``), and when the open PRs cannot be read: the keys change with
    an empty queue (D10). A dispatcher without the check (a stand-in) is left as it is."""
    check = getattr(dispatcher, 'key_problems', None)
    if not callable(check):
        return
    migrate = getattr(getattr(dispatcher, 'memory', None), 'migrate', None)
    if callable(migrate):
        for old, keys in migrate(dispatcher.cfg.agents):
            log(f'fallback memory: the models remembered unavailable for {old} now hold for '
                + ', '.join(keys))
    try:
        problems = check()
    except GitHubError as exc:
        sys.exit(f'devloop: the markers of the open PRs cannot be checked against the agent '
                 f'keys: {exc}')
    if problems:
        sys.exit('devloop: open PRs name agent keys that this configuration does not have in '
                 'that role; the keys change with an empty queue (ADR 0005, D10):\n'
                 + '\n'.join(f'  {line}' for line in problems))


def hold_lock(dispatcher, lock_fd, repo_lock_fd=None):
    """With the outbox of the publications (#385), the `gh` of each write holds the dispatcher
    lock ``lock_fd`` too, under a timeout of its own (``GitHub.KILL_AFTER``): no next dispatcher
    starts while one of them may still publish, even after this process stopped. Without it
    (#397, ADR 0004, D8) no `gh` gets the lock: a dispatcher killed while a `gh` of its runs
    leaves the lock free at once, as before #385. The repository lock (ADR 0006, R8), when held
    on ``repo_lock_fd``, passes on with it: no dispatcher with another state_dir takes over the
    repository in the middle of a publication either. Returns whether the locks were passed on."""
    identities = getattr(dispatcher, 'identities', None)
    if getattr(identities, 'outbox', None) is None:
        return False
    if repo_lock_fd is None:
        identities.hold(lock_fd)
    else:
        identities.hold(lock_fd, repo_lock_fd)
    return True


def keep_pins(cfg):
    """How many pinned copies besides ``current`` a successful pin keeps (#380), or None when
    ``[gc] pins`` is off."""
    return cfg.gc.keep_pins if cfg.gc.pins else None


def run_fallback(args):
    """``devloop fallback reset <agent>`` (#151, #1090): forget the models ``agent`` remembers
    unavailable and the quota groups of its chain, so that its next turn starts from the
    configured model. ``devloop fallback reset --group <name>`` (ADR 0010, section 3.3): forget
    one quota group by name. Local files only."""
    if bool(args.agent) == bool(args.group):
        sys.exit('devloop: fallback reset: give an agent key or --group <name>')
    try:
        root = main_checkout()
        cfg = load(args, root)
        state = state_path(cfg, root)
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')
    memory = unavailability.Memory(state)
    if args.group:
        group = args.group.strip().lower()
        configured = {g for a in cfg.agents.values() for m in a.chain()
                      if (g := quota_group_of(m))}
        remembered = {g for g, _ in memory.group_entries()}
        if not group or (group not in configured and group not in remembered):
            sys.exit(f'devloop: fallback reset: unknown quota group {args.group!r}')
        if memory.reset_group(group) is not None:
            log(f'quota group {group}: forgot its unavailability')
        else:
            log(f'quota group {group}: not remembered unavailable')
        return
    known = {key for key, _, _ in memory.entries()}
    if args.agent not in cfg.agents and args.agent not in known:
        sys.exit(f'devloop: fallback reset: unknown agent {args.agent!r}')
    removed = memory.reset(args.agent)
    chain_groups = (sorted({g for m in cfg.agent(args.agent).chain() if (g := quota_group_of(m))})
                    if args.agent in cfg.agents else [])
    removed_groups = memory.reset_groups(chain_groups)
    if removed and removed_groups:
        log(f'{args.agent}: forgot the unavailability of {", ".join(removed)} and quota groups '
            f'{", ".join(removed_groups)}')
    elif removed:
        log(f'{args.agent}: forgot the unavailability of {", ".join(removed)}')
    elif removed_groups:
        log(f'{args.agent}: forgot the unavailability of quota groups {", ".join(removed_groups)}')
    else:
        log(f'{args.agent}: no model remembered unavailable')


def run_pin(args):
    """``devloop pin [--no-smoke] [--allow-non-first-parent] <ref>`` (#174). The overlay is
    ``--local-config``, or ``<state_dir>/config.local.toml`` when it exists. ``--no-smoke`` skips
    the smoke test of a new copy (#260), and the log says so. Without ``source`` the commit must
    be on the first-parent history of ``origin/<base_branch>`` (#737), unless
    ``--allow-non-first-parent``, logged. The commit comes from the installation's source
    (``source``, ADR 0006, R1), the smoke test runs in the managed repository."""
    try:
        root = main_checkout()
        cfg = load(args, root)
        state = state_path(cfg, root)
        local = args.local_config or state / pin.LOCAL_CONFIG
        # The project file of the state_dir (ADR 0006, R2), as the launcher would pass it.
        project = project_of(args) or state / PROJECT_CONFIG
        check_project(project if Path(project).exists() or Path(project).is_symlink() else None,
                      state, root)
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')
    # The maintenance of the host (#705): no pin but that of the host command, as root. Checked
    # before the pin, then again under the lock of the pins once the commit is resolved and
    # just before ``current`` moves: a maintenance begun during the fetch or the smoke test
    # stops the pin, and ``maintenance start`` waits for the lock of the pins.
    refusal = rest.maintenance_refusal(cfg.run.rest_dir)
    if refusal:
        sys.exit(f'devloop: pin refused, the pinned copy is unchanged: {refusal}')

    def maintenance_guard(_sha):
        refused = rest.maintenance_refusal(cfg.run.rest_dir)
        if refused:
            raise pin.PinError(f'pin refused: {refused}')
    # A project whose source is the managed repository (no source, i.e. no SOURCE_REF on the
    # host, or a source naming that very checkout, as for auto_pinner) pins only a commit of the
    # first-parent history of origin/<base_branch> (#737), along which the steps on the host are
    # read; --allow-non-first-parent skips this check alone, logged.

    def check(sha):
        maintenance_guard(sha)
        if source.resolve() != Path(root).resolve():
            return
        if args.allow_non_first_parent:
            log(f'first-parent check of {sha[:12]} on origin/{cfg.base_branch} skipped '
                '(--allow-non-first-parent)')
            return
        pin.require_first_parent(source, cfg.base_branch, sha)
    # The pin by hand is the one after the step on the host (#462): it releases, under the lock
    # of the pins, the holds whose merge the pinned commit contains (#473).
    released = {}

    def release(source, sha):
        try:
            released['steps'] = pin.release(state, source, sha)
        except OSError as exc:
            released['error'] = exc
    try:
        source = installation_source(cfg, root)
        pin.pin(source, state, args.ref, local, log=log, smoke=not args.no_smoke,
                keep=keep_pins(cfg), managed=root, project=project,
                check=check, ready=maintenance_guard,
                then=lambda sha: release(source, sha))
    except (pin.PinError, ConfigError, OSError) as exc:
        sys.exit(f'devloop: pin failed, the pinned copy is unchanged: {exc}')
    if 'error' in released:
        sys.exit(f'devloop: pinned, but the hold of the auto-pin was not released: '
                 f'{released["error"]}')
    steps, left = released.get('steps'), pin.held(state)
    if steps:
        log(f'auto-pin {"still held" if left else "resumed"}: the hold after the step on the '
            f'host of {pin.held_prs(steps)} is released')
    known = [s for s in left or [] if pin.merge_known(s)]
    unknown = [s for s in left or [] if not pin.merge_known(s)]
    if known:
        log(f'auto-pin held: the pinned commit does not contain the merge of '
            f'{pin.held_prs(known)}; pin by hand a commit that contains it, after its step')
    if unknown:
        log(f'auto-pin held: the merge commit of {pin.held_prs(unknown)} is not known yet '
            '(devloop reads it on GitHub at its next tick, or the merge outcome is uncertain); '
            'pin by hand again once devloop status shows it')


def run_token(args, command):
    """``devloop token <actor> [--perm NAME=LEVEL ...] -- <command>`` (ADR 0006, R6): run
    ``command`` with a token of the actor's app, on the ``repo`` and with the ``[apps]`` of the
    configuration of the project (``token.run``): the installation's, the project file and the
    overlay of its state_dir, as the launcher passes them. The actor and the permissions are
    checked before any file is read. Exits with the command's exit code."""
    try:
        actor = token.actor_of(args.actor)
        permissions = token.permissions_of(args.perm or ())
    except token.TokenError as exc:
        sys.exit(f'devloop: token: {exc}')
    if not command:
        sys.exit('devloop: token: the command goes after --: devloop token <actor> '
                 '[--perm NAME=LEVEL ...] -- <command> [args...]')
    try:
        root = main_checkout()
    except (OSError, subprocess.CalledProcessError):
        sys.exit('devloop: token: run it from the checkout of the managed repository, or one of '
                 'its worktrees')
    try:
        cfg = load(args, root)
        state_path(cfg, root)
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')
    try:
        code = token.run(cfg, actor, permissions, command)
    except (token.TokenError, OSError, GitHubError) as exc:
        sys.exit(f'devloop: token: {exc}')
    sys.exit(code)


def clone_identity(local):
    """``(repo, app, key_dir)`` of the overlay ``local`` alone (#716): its ``repo``, its
    ``[apps.dispatcher]`` (``AppConfig``, None without it) and its ``[apps] key_dir``. The rest
    of the configuration is not needed for a clone, and the project file, which the whole
    configuration needs, may not be there yet. ``ConfigError`` for a value that is not valid."""
    if not local:
        raise ConfigError('clone: give the overlay with --local-config: its repo and '
                          '[apps.dispatcher]')
    data = read_toml(local, 'local config')
    repo = data.get('repo')
    if repo is None:
        raise ConfigError(f"config: missing 'repo': set it in the overlay {local}")
    repo_lock_name(repo)  # owner/name, or ConfigError
    table = data.get('apps') or {}
    if not isinstance(table, dict):
        raise ConfigError('apps: expected a table')
    key_dir = table.get('key_dir', Config.app_key_dir)
    if not isinstance(key_dir, str):
        raise ConfigError('apps.key_dir: expected str')
    app = table.get(DISPATCHER)
    if app is None:
        return repo, None, key_dir
    if (not isinstance(app, dict) or not isinstance(app.get('app_id'), int)
            or isinstance(app.get('app_id'), bool) or not isinstance(app.get('slug'), str)):
        raise ConfigError(f'apps.{DISPATCHER}: expected a table with app_id (int) and slug (str)')
    return repo, AppConfig(app_id=app['app_id'], slug=app['slug']), key_dir


def run_clone(args, auth=AppAuth, clone=workspace_clone):
    """``devloop clone DEST`` (#716): the first clone of the managed repository, private too,
    into ``DEST``, with a token of the dispatcher's app limited to ``contents=read``
    (``apps.FETCH``) and the defences of the fetches (``workspace.clone``). The repository and
    the app are ``repo`` and ``[apps.dispatcher]`` of the overlay given with ``--local-config``,
    read alone (``clone_identity``); the key is read from ``$DEVLOOP_APP_KEY_DIR`` or ``[apps]
    key_dir``. No checkout is needed and the project file is not read: the clone may come
    before them. ``auth`` and ``clone`` are there for the tests. Returns 0, or exits with a
    message."""
    try:
        repo, configured, key_dir = clone_identity(args.local_config)
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')
    if configured is None:
        sys.exit(f'devloop: clone: no GitHub App of the dispatcher in [apps] of the overlay of '
                 f'{repo}: set [apps.dispatcher] and its key first')
    key_dir = os.environ.get('DEVLOOP_APP_KEY_DIR') or key_dir
    try:
        app = auth(configured.app_id, configured.slug, find_key(key_dir, configured.slug), repo)
        secret = app.token(FETCH)
    except (OSError, GitHubError, ValueError, KeyError) as exc:
        sys.exit(f'devloop: clone: no token of the dispatcher app: {exc}')
    try:
        clone(repo_url(repo), secret, args.dest)
    except WorkspaceError as exc:
        sys.exit(f'devloop: clone: {exc}')
    log(f'clone: {repo} in {args.dest}')
    return 0


def run_fetch(args, auth=AppAuth, run=subprocess.run):
    """``devloop fetch [--check]`` (#718): the fetch of the base branch of the managed
    repository into the clone, as the loop makes it (``Workspace.fetch_base``), with a token of
    the dispatcher's app limited to ``contents=read`` (``apps.FETCH``): what ``check-host.sh``
    verifies for a private repository. ``--check`` writes nothing: ``git ls-remote`` of the base
    branch, with the same token and defences. It runs from the checkout of the managed
    repository, with the configuration of the project, and stops without the dispatcher's app
    or its key. ``auth`` and ``run`` are there for the tests. Returns 0, or exits with a
    message."""
    try:
        root = main_checkout()
    except (OSError, subprocess.CalledProcessError):
        sys.exit('devloop: fetch: run it from the checkout of the managed repository')
    try:
        cfg = load(args, root)
        state_path(cfg, root)
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')
    configured = cfg.apps.get(DISPATCHER)
    if configured is None:
        sys.exit(f'devloop: fetch: no GitHub App of the dispatcher in [apps] of the overlay of '
                 f'{cfg.repo}: set [apps.dispatcher] and its key first')
    key_dir = os.environ.get('DEVLOOP_APP_KEY_DIR') or cfg.app_key_dir
    try:
        app = auth(configured.app_id, configured.slug, find_key(key_dir, configured.slug),
                   cfg.repo)
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f'devloop: fetch: no token of the dispatcher app: {exc}')
    url = repo_url(cfg.repo)
    ws = Workspace(root, cfg.state_dir, cfg.base_branch, run=run,
                   fetch_auth=lambda: {'url': url, 'token': app.token(FETCH)})
    try:
        ws.fetch_base(check=args.check)
    except WorkspaceError as exc:
        sys.exit(f'devloop: fetch: {exc}')
    done = 'reached' if args.check else f'fetched into origin/{cfg.base_branch}'
    log(f'fetch: {cfg.base_branch} of {cfg.repo} {done}, with the token of the dispatcher app '
        '(contents=read)')
    return 0


def run_watch(parser, args):
    """``devloop watch`` (#173). It reads GitHub with the identity of the ticks' reads (#197):
    the dispatcher's app when ``[apps]`` has one, else the ambient ``gh`` login."""
    if args.interval < 1:
        parser.error('watch: --interval must be at least 1 second')
    if args.timeout is not None and args.timeout < 1:
        parser.error('watch: --timeout must be a positive number of seconds')
    if args.timeout is not None and args.exec_command is not None:
        parser.error('watch: --timeout applies only to --until-change')
    exec_argv = None
    if args.exec_command is not None:
        try:
            exec_argv = watch.parse_exec(args.exec_command)
        except ValueError as exc:
            parser.error(f'watch: {exc}')
    try:
        cfg = load(args)
        project_state = state_path(cfg, main_checkout())
        state = Path(args.state) if args.state else project_state / watch.STATE_FILE
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')
    try:
        # The wait on the limit of the GitHub API (#1159) in the state_dir of the project, the
        # one of its `devloop run`, whatever directory ``--state`` gives the cursor.
        limits = apilimit.Limits(project_state)
        gh = Identities.from_config(cfg, limits=limits).github(DISPATCHER)
    except OSError as exc:
        sys.exit(f'devloop: invalid config: GitHub App key: {exc}. Set $DEVLOOP_APP_KEY_DIR or '
                 'remove the app from [apps] to use the ambient gh login.')
    watcher = watch.Watcher(gh, watch.Trust.from_config(cfg), state,
                            interval=args.interval, timeout=args.timeout, exec_argv=exec_argv)
    gh.time_left = watcher.time_left  # no gh call outlasts --timeout
    try:
        return watcher.run()
    except KeyboardInterrupt:
        return 130


def idle_timeout(parser, args):
    """The ``--idle-timeout`` of ``devloop run`` (#177); ``--interval`` is its deprecated alias,
    and the two together are refused."""
    if args.idle_timeout is not None and args.interval is not None:
        parser.error('run: --interval is a deprecated alias of --idle-timeout: use only one')
    value = args.idle_timeout if args.interval is None else args.interval
    if value is None:
        return runloop.IDLE_TIMEOUT
    if value < 1:
        parser.error('run: --idle-timeout must be at least 1 second')
    return value


def run_report(parser, args):
    """``devloop report [--day YYYY-MM-DD] [--publish]`` (#256): print the summary of a day
    (default: today, UTC) from devloop's records, or publish it on ``[report] issue`` as the
    dispatcher. Reads GitHub with the identity of the ticks' reads, as ``devloop watch``."""
    day = None
    if args.day is not None:
        try:
            day = report.parse_day(args.day)
        except ValueError:
            parser.error(f'report: --day must be a day in the form YYYY-MM-DD, not {args.day!r}')
    try:
        cfg = load(args)
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')
    if args.publish and not cfg.report.issue:
        sys.exit('devloop: report --publish: no [report] issue is configured. Set the number of '
                 'the dedicated issue as "issue" in [report] of the local overlay.')
    try:
        state = state_path(cfg, main_checkout()) if args.publish else None
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')
    try:
        identities = Identities.from_config(cfg)
    except OSError as exc:
        sys.exit(f'devloop: invalid config: GitHub App key: {exc}. Set $DEVLOOP_APP_KEY_DIR or '
                 'remove the app from [apps] to use the ambient gh login.')
    if state is not None:
        identities.redactor = redact.runtime(cfg, state, log=log)  # #583
    gh = identities.github(DISPATCHER)
    trust = watch.Trust.from_config(cfg)
    try:
        if args.publish:
            report.build(cfg, gh, trust, state, log=log).publish(day)
            return
        day = day or report.utc_today()
        summary = report.Records(gh, trust, day, day, cfg.review_keys(),
                                 cfg.language).summary(day)
        print(report.render_text(summary), end='', flush=True)
    except (GitHubError, report.ReportError) as exc:
        sys.exit(f'devloop: report: {exc}')


def measure_lines(cfg, state, now=None, gh=None):
    """The lines of ``devloop status`` on the temporary measures in force (#838): with ``gh``,
    also the holds, the capacity limits and the rounds granted read on GitHub (#845), and the
    merge of the PRs the ends ``pr-merged:<PR>`` name (#846)."""
    now = time.time() if now is None else now
    observed = (None if gh is None else
                github_measures.read(cfg, gh, watch.Trust.from_config(cfg), now, log=log))
    try:
        found = measures.active(cfg, state, observed=observed, now=now)
    except measures.MeasureError as exc:
        return [f'measures: {exc}']
    measures.verify(found, measures.pending_in(state),
                    None if gh is None else github_measures.pr_states(gh, log=log))
    return measures.status_lines(found, now)


def measure_pr_states(cfg):
    """The reader of the state of the PRs of the ends ``pr-merged:<PR>`` for ``devloop measure
    check`` (#846, ``github_measures.pr_states``), with the dispatcher's client, made at the
    first PR to read: without such an end the check does not read GitHub. The client only
    reads, so it needs no redactor. A key that cannot be read leaves the PRs not readable."""
    reader = []

    def read(number):
        if not reader:
            try:
                identities = Identities.from_config(cfg)
            except OSError as exc:
                log(f'measures: the PRs of the ends cannot be read: GitHub App key: {exc}')
                reader.append(lambda n: None)
            else:
                reader.append(github_measures.pr_states(identities.github(DISPATCHER), log=log))
        return reader[0](number)
    return read


def run_measure(args):
    """``devloop measure add|close|list|check`` (#838): the registry of the temporary measures of
    the state_dir (``measures``). ``add`` records a measure or completes its record, ``close``
    closes it, ``list`` prints the measures in force; ``check``, from the periodic check of the
    host, sends the notice of the measures whose end date is past or whose end devloop verifies
    is met (#846: ``pr-merged:<PR>``, read on GitHub, and ``host-step:<PR>``, whose step pending
    it records in the registry) and, during the pause of the operator, publishes the summary of
    ``[report] issue`` at most every ``[report] interval`` minutes. None of them puts on or
    removes a measure. The exit code, or the message of the error."""
    try:
        root = main_checkout()
        cfg = load(args, root)
        state = state_path(cfg, root)
    except ConfigError as exc:
        return f'devloop: invalid config: {exc}'
    registry = measures.Registry(state)
    command = args.measure_command
    try:
        if command == 'add':
            record, created = registry.add(args.key, by=args.by, reason=args.reason,
                                           until=args.until, what=args.what, undo=args.undo)
            log(f'measure {args.key}: {"recorded" if created else "record updated"}')
            # #846: a step on the host its end names, pending now, is seen pending at once.
            if args.key in measures.observe(registry, measures.pending_in(state)):
                log(f'measure {args.key}: the step on the host of its end is pending now')
            missing = [name for name in ('reason', 'until') if name not in record]
            if missing:
                log(f'measure {args.key}: {" and ".join(missing)} to complete: devloop measure '
                    f'add {args.key} --reason <why> --until <date or condition>')
            return 0
        if command == 'close':
            if registry.close(args.key) is None:
                log(f'measure {args.key}: no record to close')
            else:
                log(f'measure {args.key}: record closed')
            return 0
        pending = measures.pending_in(state)
        if command == 'check':
            # #846: the steps on the host the ends name, seen pending by this periodic check.
            measures.observe(registry, pending)
        found = measures.active(cfg, state)
    except measures.MeasureError as exc:
        return f'devloop: measure: {exc}'
    now = time.time()
    if command == 'list':
        measures.verify(found, pending)  # without GitHub: the merges stay not verified
        for line in measures.status_lines(found, now) or ['no temporary measure in force']:
            log(line)
        return 0
    measures.verify(found, pending, measure_pr_states(cfg))
    measures.check(found, notify.from_config(cfg, state, log=log), cfg.language, now)
    report_in_pause(cfg, state)
    return 0


def report_in_pause(cfg, state):
    """During the pause of the operator, when no tick publishes it (#838): the summary of
    ``[report] issue``, at most every ``[report] interval`` minutes, as ``devloop run`` does
    (``report.AutoReport``, the same state of the last attempt). Whether it tried."""
    if not cfg.report.issue or not cfg.run.rest_dir:
        return False
    if rest.operator_pause(cfg.run.rest_dir) is None:
        return False
    try:
        identities = Identities.from_config(cfg)
    except OSError as exc:
        log(f'report: not published in the pause: GitHub App key: {exc}')
        return False
    identities.redactor = redact.runtime(cfg, state, log=log)  # #583
    publisher = report.build(cfg, identities.github(DISPATCHER), watch.Trust.from_config(cfg),
                             state, log=log)
    return report.AutoReport(publisher, state, cfg.report.interval, log=log).after_tick()


def run_direction(args):
    """``devloop direction`` (#604): print the operator's direction in force, from the comments
    of ``[direction] issue``, with its author, its date and its link, or say why there is none.
    Reads GitHub with the identity of the ticks' reads, as ``devloop report``; writes nothing."""
    try:
        cfg = load(args)
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')
    if not cfg.direction.issue:
        print(direction.missing(cfg), flush=True)
        return
    try:
        gh = Identities.from_config(cfg).github(DISPATCHER)
    except OSError as exc:
        sys.exit(f'devloop: invalid config: GitHub App key: {exc}. Set $DEVLOOP_APP_KEY_DIR or '
                 'remove the app from [apps] to use the ambient gh login.')
    try:
        found = direction.read(cfg, gh, log=log)
    except GitHubError as exc:
        sys.exit(f'devloop: direction: {exc}')
    if found is None:
        print(direction.missing(cfg), flush=True)
        return
    print(found.header(), flush=True)
    print(found.body.rstrip('\n'), flush=True)


def direction_line(cfg, gh):
    """The line of ``devloop status`` on the operator's direction (#604): where the direction in
    force is, or why there is none. GitHub is read only with ``[direction] issue``; a failed
    read is a line too."""
    if not cfg.direction.issue:
        return direction.missing(cfg)
    try:
        found = direction.read(cfg, gh, log=log)
    except GitHubError as exc:
        return f'direction: not read from issue #{cfg.direction.issue}: {exc}'
    return found.header() if found else direction.missing(cfg)


def tracking_lines(cfg, gh):
    """The warnings of ``devloop status`` on the label ``tracking:attiva`` (#690), which finds
    the tracking issues still in use: they may stay closed, since devloop uses them by number.
    A line for an issue of the configuration without the label, one for the label on an issue
    the configuration does not name, one only when the repository has no such label. Read only:
    the labels are the operator's, and the outcome of ``status`` does not change."""
    configured = tracking_issues(cfg)
    try:
        exists, labelled = tracking.read(gh)
    except GitHubError as exc:
        return [f'tracking: the label {TRACKING_ACTIVE} not checked: {exc}']
    if not exists:
        if not configured:
            return []
        numbers = ', '.join(f'#{n}' for n in configured)
        return [f'tracking: the label {TRACKING_ACTIVE} does not exist in {cfg.repo}: create '
                f'it (gh label create {TRACKING_ACTIVE} -R {cfg.repo}) and add it to the '
                f'tracking issues in use: {numbers}']
    lines = [f'tracking: issue #{n} ({", ".join(keys)}) has no label {TRACKING_ACTIVE}: add it; '
             'the issue may stay closed' for n, keys in configured.items() if n not in labelled]
    lines += [f'tracking: #{n} has the label {TRACKING_ACTIVE} and no key of the configuration '
              '([report] issue, [run].alert_issue, [direction] issue) names it: remove the label '
              'if it is no longer in use' for n in sorted(labelled - set(configured))]
    return lines


def agent_label_lines(cfg, dispatcher, snap):
    """The warnings of ``devloop status`` on the labels of the agents (ADR 0012, P12-4): the
    labels of the admitted agents the repository lacks, and the open issues, other than the ready
    ones of ``snap`` (``Dispatcher.choice_lines`` covers them), whose choice names an agent no
    longer configured. Read only: ``devloop setup`` creates the labels, and the outcome of
    ``status`` does not change."""
    try:
        names = dispatcher.gh.repo_labels()
        return (agentlabels.missing_lines(cfg, names) + dispatcher.unconfigured_choice_lines(
            [issue['number'] for issue in snap.ready_issues]))
    except GitHubError as exc:
        return [f'agent labels: not checked: {exc}']


def command_lines(cfg):
    """The warnings of ``devloop status`` on the test commands of the agents (#697): a line for
    each agent whose turns may not run ``test_cmd``, or the command of one test module that the
    prompts give (``[prompts] module_test_cmd``), with the key that admits them. Only a
    warning: what an agent may run stays what its configuration says, and the loop goes on.
    The same checks are ``commands`` of ``devloop status --json`` (``command_checks``, #1012)."""
    values = checked_commands(cfg)
    parts = {}
    for turn in command_checks(cfg):
        missing = [f'{config_key} `{values[name]}`' for name, config_key in TEST_COMMANDS
                   if turn['admitted'][name] is False]
        if missing:
            parts.setdefault(turn['agent'], []).append(
                ' and '.join(missing) + f' not admitted in its {turn["mode"]} turns '
                f'({turn["key"]})')
    return [f'agent commands: {key}: ' + '; '.join(found) for key, found in parts.items()]


def attention_lines(cfg):
    """The lines of ``devloop status`` on how the operator is warned (#593): the channel of the
    notices, and the logins the requests for a decision mention, which the roles mention too."""
    channel = (f'notify: {cfg.notify.backend}, the same key at most once every '
               f'{cfg.notify.interval} seconds' if cfg.notify.enabled()
               else 'notify: no channel ([notify] of the overlay): the notices are only lines '
                    'of the log')
    mentions = ('operator mentions: ' + ', '.join(f'@{login}' for login in cfg.operator_mentions)
                if cfg.operator_mentions
                else 'operator mentions: none (operator_mentions of the overlay): the requests '
                     'for a decision mention nobody')
    return [channel, mentions]


def run_loop(cfg, state, dispatcher, timeout, reloader=None):
    """``devloop run`` (#177): ``runloop.Loop`` with the dispatcher's ticks, a watcher with the
    identity of the ticks' reads (as ``devloop watch``) on a state file of its own, read every
    minute by the producer of the stream of the events (#683, ``events.Producer``), and the
    alert on ``[run].alert_issue`` as the dispatcher. With ``max_parallel_actions`` above 1 the
    loop runs in continuous mode (#227): the dispatcher's ticks start their actions in
    ``Workers`` and do not wait for them. Before each tick ``reloader`` (``config.Reloader``,
    #278), when given, gives the dispatcher the limits of the configuration files as they are
    now, and ``live_limits`` the parts built with those of the start (#980); the actions
    already running go on with the limits they started with. With ``[report] issue`` (#256)
    the daily summary is published at the end of a tick, at most every ``[report] interval``
    minutes; a failure is logged and does not fail the tick. After a signal, ``stopextend.StopExtender`` asks the
    service for more time to stop while the runner's turns are within their limits (#978).
    The execution is a new episode of the notices of a stop (#1175, ``stopnotice.begin``).
    Returns the exit code."""
    trust = watch.Trust.from_config(cfg)
    if getattr(dispatcher, 'queue_notices', None) is not None:
        # The stopped queue (#1051): the wait of this loop between two ticks is not a stop.
        dispatcher.queue_notices.gap = gap_for(timeout)
    workers = None
    if cfg.max_parallel_actions > 1:
        workers = dispatcher.workers = Workers(cfg.max_parallel_actions)
    gh = dispatcher.identities.github(DISPATCHER) if dispatcher.identities else dispatcher.gh
    publisher = report.build(cfg, gh, trust, state, log=log)
    daily = (report.AutoReport(publisher, state, cfg.report.interval, log=log)
             if publisher is not None else None)

    # The one reader of GitHub of the loop (#683): a thread that writes the stream of the events
    # of the state_dir, which the roles' wake-ups read, and wakes the loop on news.
    watcher = watch.Watcher(gh, trust, state / runloop.WATCH_STATE_FILE,
                            out=lambda line: log(f'news: {line}'), err=log)
    stream = events.Stream(state)
    producer = events.Producer(watcher, stream, log=log)
    if getattr(dispatcher, 'queue_notices', None) is not None:
        # The saturation of the queue (#1156): its episodes in the stream too, for the
        # supervisor, who does not read the mailbox of the operator.
        dispatcher.queue_notices.publish = producer.publish
    issue = cfg.run.alert_issue
    # #684: the issue of the alerts for the sentinel of the roles at rest, which reads the
    # stream but not the overlay.
    try:
        stream.alert_issue(issue)
    except OSError as exc:
        log(f'events: the issue of the alerts not written to the stream '
            f'({type(exc).__name__}): the sentinel of the roles at rest does not tell the diary '
            'of a role on it from the other comments')
    # #751: the roles turned on, for the watchdog and the sentinel of the roles, which read the
    # stream but not the overlay: without the file they stop, as on an error of the installation.
    try:
        stream.roles(rest.enabled_roles(cfg))
    except OSError as exc:
        log(f'events: the roles turned on not written to the stream ({type(exc).__name__}): '
            'the watchdog and the sentinel of the roles stop on it as on an error of the '
            'installation')
    # #1050: the backend of [notify], for the watchdog of the roles: with "mailbox" its notice to
    # the operator goes to to-operator/ through devloop notify alone, once.
    try:
        stream.notify_backend(cfg.notify.backend)
    except OSError as exc:
        log(f'events: the backend of [notify] not written to the stream ({type(exc).__name__}): '
            'the watchdog of the roles writes its notices to to-operator/ itself')
    alert =(lambda body: dispatcher.gh.comment(issue, body)) if issue else None
    # #978: a stop of the service waits for the turns running at the signal, within their limits.
    runner = getattr(dispatcher, 'runner', None)
    deadlines = getattr(runner, 'deadlines', None) or (lambda started_by: [])
    extender = stopextend.StopExtender(deadlines, stopextend.notify_socket(), log=log)

    def tick():
        if reloader is not None:
            before, dispatcher.cfg = getattr(dispatcher, 'cfg', cfg), reloader.refresh()
            if dispatcher.cfg is not before:  # the limits of what starts from this tick (#980)
                live_limits(dispatcher, dispatcher.cfg, daily)
        actions = dispatcher.tick()
        if daily is not None:
            daily.after_tick()
        return actions

    return runloop.Loop(tick, producer.wait, state / runloop.STOP_FILE, log=log,
                        alert=alert, alert_issue=issue, idle_timeout=timeout,
                        workers=workers, language=cfg.language,
                        notify=getattr(dispatcher, 'notifier', None), producer=producer,
                        rest=getattr(dispatcher, 'rest', None), extender=extender,
                        episode=stopnotice.begin(state, log=log)).run()


def main(argv=None):
    parser = argparse.ArgumentParser(prog='devloop', description=__doc__)
    parser.add_argument('--config', help='TOML config (default: devloop/config.toml)')
    parser.add_argument('--local-config', metavar='PATH',
                        help='local overlay: only the keys it sets replace those of the config '
                             '(scripts/devloop-pinned passes <state_dir>/config.local.toml)')
    parser.add_argument('--project-config', metavar='PATH',
                        help='project file on the host, <state_dir>/project.toml: the facts and '
                             'the added restrictions of the managed repository (scripts/'
                             'devloop-pinned passes it when it exists)')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('setup', help='create or update the agent:* labels')
    status_cmd = sub.add_parser('status', help='show the running action, devloop PRs, ready '
                                               'issues and the planned actions')
    status_cmd.add_argument('--json', action='store_true',
                            help=f'print one JSON object of schema v{statusjson.SCHEMA_VERSION} '
                                 'on stdout, the diagnostics on stderr')
    sub.add_parser('apps', help='check the GitHub App of each actor and its installation')
    tick = sub.add_parser('tick', help='plan and run one round of actions')
    tick.add_argument('--dry-run', action='store_true', help='only print the planned actions')
    run = sub.add_parser('run', help='tick continuously: a tick with actions is followed by '
                                     'another at once, one without waits for news on GitHub')
    run.add_argument('--idle-timeout', type=int, metavar='SECONDS',
                     help='after a tick without actions, run the next one after this many '
                          'seconds without news (default 900)')
    run.add_argument('--interval', type=int, metavar='SECONDS',
                     help='deprecated alias of --idle-timeout')
    sub.add_parser('cleanup', help='remove devloop worktrees left by failed steps')
    sub.add_parser('gc', help='clean up state_dir now as [gc] sets: old pinned copies, '
                              'worktrees of closed issues and PRs, old log files')
    follow_cmd = sub.add_parser('follow', help='follow live the agent working in a devloop worktree')
    follow_cmd.add_argument('target', help='the worktree: issue-<N> (implementer) or pr-<N> '
                                           '(reviewer or fixer)')
    watch_cmd = sub.add_parser('watch', help='poll GitHub and report what changed, to wake the '
                                             'agent that supervises devloop')
    watch_cmd.add_argument('--interval', type=int, default=60,
                           help='seconds between two reads of GitHub (default 60)')
    mode = watch_cmd.add_mutually_exclusive_group()
    mode.add_argument('--until-change', action='store_true',
                      help='(default) exit 0 at the first round with news, printing its lines')
    mode.add_argument('--exec', dest='exec_command', metavar='COMMAND',
                      help='keep running and run COMMAND (no shell) with the lines of each round '
                           'with news on its stdin, one at a time')
    watch_cmd.add_argument('--timeout', type=int,
                           help='with --until-change: exit 3 after this many seconds without '
                                'news (default: wait forever)')
    watch_cmd.add_argument('--state', help='state file (default: <state_dir>/watch-state.json in '
                                           'the main checkout)')
    pin_cmd = sub.add_parser('pin', help='pin a commit of origin: verified read-only copy in '
                                         '<state_dir>/pinned-<sha12>, pointed at by '
                                         '<state_dir>/current')
    pin_cmd.add_argument('ref', help='a branch or tag of origin, or a commit reachable from '
                                     'them or of a copy already pinned (rollback)')
    pin_cmd.add_argument('--no-smoke', action='store_true',
                         help='skip the smoke test of a new copy (tick --dry-run and a round of '
                              'watch from the copy); for exceptional cases, logged')
    pin_cmd.add_argument('--allow-non-first-parent', action='store_true',
                         help='pin a commit that is not on the first-parent history of '
                              'origin/<base_branch>, such as one inside a merged branch (a '
                              'project without source refuses it otherwise); logged')
    report_cmd = sub.add_parser('report', help='print the summary of a day from devloop\'s '
                                               'records, or publish it on [report] issue')
    report_cmd.add_argument('--day', metavar='YYYY-MM-DD',
                            help='the UTC day to summarize (default: today)')
    report_cmd.add_argument('--publish', action='store_true',
                            help='publish as the dispatcher on [report] issue: today in the body, '
                                 'a past day in its archive comment')
    sub.add_parser('direction', help='print the operator\'s direction in force, the latest '
                                     'comment of a trusted user on [direction] issue that starts '
                                     'with the line "## Direzione"')
    fallback_cmd = sub.add_parser('fallback',help='the memory of the models found unavailable')
    fallback_sub = fallback_cmd.add_subparsers(dest='fallback_command', required=True)
    reset_cmd = fallback_sub.add_parser('reset', help='forget the models and quota groups an '
                                                      'agent remembers unavailable, or one quota '
                                                      'group by name')
    reset_cmd.add_argument('agent', nargs='?', help='the agent key, as in [agents.<key>]')
    reset_cmd.add_argument('--group', metavar='GROUP',
                           help='forget a quota group by name (for example agy-gemini)')
    token_cmd = sub.add_parser('token', help='run a command after -- as an agent\'s GitHub App '
                                             'of the project, with a token limited to --perm '
                                             '(default issues=write, pull_requests=write)')
    token_cmd.add_argument('actor', help=f'one of {", ".join(token.ACTORS)}')
    token_cmd.add_argument('--perm', action='append', metavar='NAME=LEVEL',
                           help='a permission of the token; repeat it for more')
    clone_cmd = sub.add_parser('clone', help='clone the managed repository (repo of the '
                                             'configuration) with a token of the dispatcher '
                                             'app limited to contents=read')
    clone_cmd.add_argument('dest', help='the directory of the clone: absent, or empty')
    fetch_cmd = sub.add_parser('fetch', help='fetch the base branch of the managed repository '
                                             'into its clone, as the loop does, with a token of '
                                             'the dispatcher app limited to contents=read')
    fetch_cmd.add_argument('--check', action='store_true',
                           help='write nothing: only check that the base branch is reached '
                                '(git ls-remote)')
    notify_cmd = sub.add_parser('notify', help='send a notice to the operator on the channel '
                                               'of [notify] of the overlay (Telegram, or '
                                               'to-operator/ of the mailbox; outbound only), '
                                               'once per key and interval')
    notify_cmd.add_argument('message', nargs='?',
                            help='the text of the notice: never a secret, nor the details of '
                                 'a vulnerability')
    notify_cmd.add_argument('--key', help='the key of the notice, not sent again within the '
                                          'interval of [notify] (default: the hash of the '
                                          'message)')
    notify_cmd.add_argument('--test', action='store_true',
                            help='send a test notice, whatever the interval: exit code 1 when '
                                 'it is not sent')
    notify_cmd.add_argument('--service-failed', metavar='PROJECT',
                            help='the notice of the service of PROJECT in the failed state '
                                 '(the OnFailure= unit of the service)')
    notify_cmd.add_argument('--sentinel-failed', metavar='PROJECT',
                            help='the notice of the sentinel of the roles at rest of PROJECT in '
                                 'the failed state (the OnFailure= unit of the sentinel)')
    notify_cmd.add_argument('--require-channel', action='store_true',
                            help='exit code 1 also without a channel (#1050: the notice of the '
                                 'watchdog of the roles, which otherwise writes it itself)')
    notify_cmd.add_argument('--condition', choices=sorted(sharednotice.CONDITIONS),
                            help='send the message under the key of the open episode of this '
                                 'condition in the state of devloop, the one of the notices of '
                                 'the dispatcher (#1120), in the mailbox alone: exit code 3, '
                                 'nothing sent, without that episode')
    notify_cmd.add_argument('--issue', type=int, metavar='N',
                            help='with --condition: the issue of the episode')
    notify_cmd.add_argument('--pr', type=int, metavar='N',
                            help='with --condition: the pull request of the episode')
    measure_cmd = sub.add_parser('measure', help='the temporary measures of the operator (#838): '
                                                 'what, since when, why, until when, and how '
                                                 'each is removed')
    measure_sub = measure_cmd.add_subparsers(dest='measure_command', required=True)
    add_cmd = measure_sub.add_parser('add', help='record a measure, or complete its record')
    add_cmd.add_argument('key', help='pause, role-stop:<role> and role-disable:coordinator for '
                                     'those of the devloop command of the host; merge-hold:<PR>, '
                                     'capacity:<key> and grant-round:<PR>.<n> for those read on '
                                     'GitHub (#845); another key (pin-auto, say) for a key of '
                                     'the overlay changed by hand')
    add_cmd.add_argument('--reason', help='why the measure is in force')
    add_cmd.add_argument('--until', help='until when: a date (YYYY-MM-DD, the last day, or '
                                         'YYYY-MM-DDTHH:MMZ), pr-merged:<PR> (the merge of the '
                                         'PR), host-step:<PR> (the step on the host of the '
                                         'merged PR, seen pending, released), or a condition in '
                                         'words')
    add_cmd.add_argument('--what', help='what the measure is (a key other than those of the '
                                        'host command and of GitHub)')
    add_cmd.add_argument('--undo', help='how the measure is removed (a key other than those of '
                                        'the host command and of GitHub)')
    add_cmd.add_argument('--by', default='operator', help='who put it on (default: operator)')
    close_cmd = measure_sub.add_parser('close', help='close the record of a measure, once it is '
                                                     'removed: it removes nothing itself')
    close_cmd.add_argument('key')
    measure_sub.add_parser('list', help='the measures in force, with their record')
    measure_sub.add_parser('check', help='the notice of the measures whose end date is past or '
                                         'whose verified end is met, and '
                                         'during the pause the summary of [report] issue (the '
                                         'periodic check of the host)')
    argv = sys.argv[1:] if argv is None else list(argv)
    # The command of `token` (ADR 0006, R6) is everything after its --, options included.
    command = None
    if '--' in argv and 'token' in argv[:argv.index('--')]:
        split = argv.index('--')
        argv, command = argv[:split], argv[split + 1:]
    args = parser.parse_args(argv)

    timeout = None
    if args.command == 'run':
        timeout = idle_timeout(parser, args)
        if args.interval is not None:
            log('run: --interval is deprecated, use --idle-timeout')
        # A refused start, a stop with a message or a crash (#593): a notice to the operator's
        # phone. A crash names only the class of its error: the traceback stays in the log.
        try:
            return _command(parser, args, argv, command, timeout)
        except SystemExit as exc:
            if isinstance(exc.code, str):
                notify_refused(args, exc.code, new_execution=not isinstance(exc, LockHeld))
            raise
        except Exception as exc:
            notify_refused(args, f'unexpected error {type(exc).__name__}')
            raise
    return _command(parser, args, argv, command, timeout)


def notify_refused(args, reason, new_execution=True):
    """The notice of a ``devloop run`` that did not start, or stopped, with ``reason``, its
    message (#593): with the ``[notify]`` of the overlay alone, read again, so that a
    configuration that does not load, the most common cause, still has its channel. Once per
    interval of ``[notify]``: a service restarted every minute does not repeat it. The refused
    start is a new execution (#1175, ``stopnotice.begin``): a failed state of the service that
    follows is not the stop of the loop before it. Not with ``new_execution`` False, a start
    refused because another dispatcher holds the lock: the record stays that of its execution,
    which may be telling its stop."""
    notifier, language = notify.from_overlay(args.local_config, log=log)
    if args.command == 'run' and new_execution:
        stopnotice.begin(notifier.state_dir, clock=notifier.clock, log=log)
    reason = ' '.join(str(reason).split())
    notifier.notify(notify.TEXTS.texts(language)('refused', command=args.command,
                                                 reason=reason[:1000]),
                    key=f'{args.command}-refused')


def run_notify(parser, args):
    """``devloop notify`` (#593): send a notice to the operator on the channel of ``[notify]``
    of the overlay (read alone, ``notify.from_overlay``), once per key and interval. Exit code
    0 when sent, not sent again within the interval or without a channel (a line in the log);
    1 when the send failed. ``--test`` sends a test notice whatever the interval, and exits
    with 1 also without a channel; ``--service-failed PROJECT`` is the notice of the unit of a
    service in the failed state (``ops/host/devloop-failed@.service``), under the key of the
    episode of the execution of devloop run (#1175, ``stopnotice.failed_notice``),
    ``--sentinel-failed PROJECT`` that of the sentinel of the roles at rest (#684,
    ``ops/host/devloop-role-sentinel-failed@.service``). ``--require-channel`` (#1050) exits with
    1 also without a channel: the notice of the watchdog of the roles, which the devloop command
    of the host then writes in ``to-operator/`` as the watchdog. ``--condition`` (#1120,
    ``sharednotice``) sends the message under the key of the open episode of the condition
    (``--issue`` or ``--pr`` for the waits of the operator), the dispatcher's, and exits with
    ``sharednotice.NOT_SHARED``, nothing sent, without it."""
    if args.key is not None and not notify.KEY.fullmatch(args.key):
        parser.error('notify: --key takes letters, digits and _ . : @ / - (at most 100)')
    for option, value in (('--service-failed', args.service_failed),
                          ('--sentinel-failed', args.sentinel_failed)):
        if value is not None and not notify.PROJECT.fullmatch(value):
            parser.error(f'notify: {option} takes the name of a project')
    given = [args.message is not None, args.test, args.service_failed is not None,
             args.sentinel_failed is not None]
    if sum(given) != 1:
        parser.error('notify: give one of a message, --test, --service-failed PROJECT or '
                     '--sentinel-failed PROJECT')
    if args.message is not None and not args.message.strip():
        parser.error('notify: the message is empty')
    if args.condition is None and (args.issue is not None or args.pr is not None):
        parser.error('notify: --issue and --pr go with --condition')
    if args.condition is not None:
        subjects = sharednotice.CONDITIONS[args.condition]
        given_subjects = [kind for kind, number in (('issue', args.issue), ('pr', args.pr))
                          if number is not None]
        if args.message is None or args.key is not None or args.require_channel:
            parser.error('notify: --condition takes a message, without --key nor '
                         '--require-channel')
        if any((n is not None and n < 1) for n in (args.issue, args.pr)):
            parser.error('notify: --issue and --pr take a number')
        if (len(given_subjects) != (1 if subjects else 0)
                or any(kind not in subjects for kind in given_subjects)):
            wanted = ' or '.join(f'--{kind}' for kind in subjects) or 'neither --issue nor --pr'
            parser.error(f'notify: --condition {args.condition} takes {wanted}')
    notifier, language = notify.from_overlay(args.local_config, log=log)
    if args.condition is not None:
        return sharednotice.send(notifier, args.message, args.condition, args.issue or 0,
                                 args.pr or 0, language, log)
    t = notify.TEXTS.texts(language)
    if args.test:
        if not notifier.enabled():
            log('notify: no channel is configured ([notify] of the overlay): nothing to test')
            return 1
        return 0 if notifier.notify(t('test'), key='test', force=True) == notify.SENT else 1
    notice = None
    if args.service_failed is not None:
        message = t('service_failed', project=args.service_failed)
        # The episode of the execution of devloop run, and the key of its stop when the loop
        # told it (#1175, ``stopnotice``).
        key, notice = ((args.key, None) if args.key
                       else stopnotice.failed_notice(notifier.state_dir))
    elif args.sentinel_failed is not None:
        message = t('sentinel_failed', project=args.sentinel_failed)
        key = args.key or f'sentinel-failed:{args.sentinel_failed}'
    else:
        message, key = args.message, args.key
    outcome = notifier.notify(message, key=key, notice=notice)
    return 1 if outcome == notify.FAILED or (args.require_channel and outcome == notify.OFF) else 0


def check_git_version():
    """Require the Git version needed for sparse worktrees and merge checks before a tick."""
    minimum = '.'.join(map(str, MIN_GIT_VERSION))
    requirement = f'devloop requires Git {minimum} or newer for sparse worktrees and merge checks'
    try:
        version = subprocess.check_output(['git', '--version'], text=True).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        sys.exit(f'{requirement}: git --version failed: {exc}')
    match = re.match(r'git version (\d+)\.(\d+)', version)
    if match is None:
        sys.exit(f'{requirement}: cannot determine the installed Git version')
    if tuple(map(int, match.groups())) < MIN_GIT_VERSION:
        sys.exit(f'{requirement} (found {version})')


@contextmanager
def stdout_to_stderr():
    """Everything written on stdout goes to stderr while it holds (#956): the lines of
    ``log`` and of the dispatcher, and those of a child process that inherits the descriptor
    of stdout too, when stdout has one."""
    sys.stdout.flush()
    try:
        out, err = sys.stdout.fileno(), sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):  # no descriptor: a stream of a test
        saved = None
    else:
        sys.stderr.flush()
        saved = os.dup(out)
        os.dup2(err, out)
    try:
        with redirect_stdout(sys.stderr):
            yield
    finally:
        if saved is not None:
            os.dup2(saved, out)
            os.close(saved)


def run_status_json(args):
    """``devloop status --json`` (#956): one JSON object of schema v1 on stdout, everything
    else on stderr, each diagnostic of the object among it, ``<code>: <message>``. On a
    failure nothing goes on stdout: the message goes on stderr and the exit code is 1."""
    with stdout_to_stderr():
        try:
            cfg, state, dispatcher = build(args)
        except ConfigError as exc:
            sys.exit(f'devloop: invalid config: {exc}')
        try:
            data = statusjson.collect(cfg, state, dispatcher)
        except (GitHubError, WorkspaceError, OSError) as exc:
            sys.exit(f'devloop: status --json: {exc}')
        for found in data['diagnostics']:  # in the object, and on stderr for a person
            print(f'devloop: status --json: {found["code"]}: {found["message"]}',
                  file=sys.stderr)
        text = json.dumps(data, ensure_ascii=False)
    sys.stdout.write(text + '\n')
    sys.stdout.flush()


def _command(parser, args, argv, command, timeout):
    if args.command == 'status' and args.json:
        return run_status_json(args)
    if args.command == 'notify':
        sys.exit(run_notify(parser, args))
    if args.command == 'pin':
        return run_pin(args)
    if args.command == 'token':
        return run_token(args, command)
    if args.command == 'clone':
        sys.exit(run_clone(args))
    if args.command == 'fetch':
        sys.exit(run_fetch(args))
    if args.command == 'fallback':
        return run_fallback(args)
    if args.command == 'report':
        return run_report(parser, args)
    if args.command == 'measure':
        sys.exit(run_measure(args))
    if args.command == 'direction':
        return run_direction(args)
    if args.command == 'watch':
        sys.exit(run_watch(parser, args))
    if args.command == 'follow':
        # Local files only: no GitHub identities needed.
        if not follow.NAME.fullmatch(args.target):
            sys.exit(f'devloop: follow needs issue-<N> or pr-<N>, not {args.target!r}')
        try:
            cfg = load(args)
            root = state_path(cfg, main_checkout()) / 'worktrees'
        except ConfigError as exc:
            sys.exit(f'devloop: invalid config: {exc}')
        try:
            # The transcripts are in the HOME of the user the agents run as (#415).
            agent_user = agent_user_of(cfg)
        except ConfigError as exc:
            sys.exit(f'devloop: invalid config: {exc}')
        extra = {'home': agent_user.home} if agent_user else {}
        try:
            sys.exit(follow.follow(follow.worktrees(root, args.target), **extra))
        except KeyboardInterrupt:
            sys.exit(0)

    if args.command in ('tick', 'run'):
        check_git_version()
    try:
        cfg, state, dispatcher = build(args)
    except ConfigError as exc:
        sys.exit(f'devloop: invalid config: {exc}')

    if args.command == 'setup':
        note = ensure_labels(dispatcher.gh, cfg.labels, cfg.review_policy, cfg.language, cfg)
        if note:
            log(f'labels: {note}')
        rp = cfg.review_policy
        log('labels ready: ' + ', '.join((*cfg.labels.all(), rp.label,
                                          *((rp.zero_label,) if rp.zero_enabled() else ()),
                                          *agentlabels.admitted_labels(cfg))))
        return
    if args.command == 'apps':
        failed = False
        # The project's set of apps (ADR 0006, D3): those of its repo, with its key_dir.
        log(f'apps of {cfg.repo}, keys in '
            f'{os.environ.get("DEVLOOP_APP_KEY_DIR") or cfg.app_key_dir}')
        if MERGER in cfg.apps and not cfg.merge.enabled():
            log(f'{MERGER}: [merge] mode is off: the merger app is only for a repository where '
                'devloop merges (ADR 0006, D3)')
        # Each app once, by the actor of its table: the agents' declared apps, the implementer's
        # role app among them (#407).
        for actor in dict.fromkeys([DISPATCHER, MERGER, *map(cfg.app_of, cfg.agents)]):
            app = dispatcher.identities.apps.get(actor)
            if app is None:
                log(f'{actor}: no app, uses the ambient gh login')
                continue
            try:
                info = app.describe()
            except GitHubError as exc:
                failed = True
                log(f'{actor}: {exc}')
                continue
            perms = ', '.join(f'{k}={v}' for k, v in sorted(info['permissions'].items()))
            log(f'{actor}: {info["login"]} installation {info["installation"]} '
                f'({info["repository_selection"]}): {perms}')
            # #570: an installation on all the owner's repositories is a warning, not a
            # failure. The count of a 'selected' one would need a token not limited to the
            # project's repository, which devloop never mints.
            if info['repository_selection'] == 'all':
                log(f'{actor}: warning: installation {info["installation"]} covers all the '
                    f'repositories of {cfg.repo.split("/", 1)[0]} (repository_selection all): '
                    'the app has its permissions on each of them; choose Only select '
                    'repositories in its settings on GitHub')
        if failed:
            sys.exit(1)
        return
    if args.command == 'status':
        for line in (activity.describe(state) or 'no action running').split('\n'):
            log(line)
        restart = activity.describe_restart(state)
        if restart:
            log(restart)
        # #430: the copy this runs from, behind the base branch in the installation's files.
        try:
            behind = dispatcher.pinner and dispatcher.pinner.behind(cfg.base_branch,
                                                                    cfg.pin.touches)
        except (pin.PinError, OSError) as exc:
            behind = f'pinned copy: not compared with origin/{cfg.base_branch}: {exc}'
        if behind:
            log(behind)
        failed = pin.failed_line(state)  # #453: why the last auto-pin did not move current
        if failed:
            log(failed)
        steps = pin.held(state)  # #462: a step on the host holds the auto-pin
        if steps:
            log(f'auto-pin held: the step on the host of {pin.held_prs(steps)} waits for a pin '
                f'by hand ({pin.HAND_PIN})')
            for line in pin.describe_held(steps):  # #473: each hold with its step
                log(line)
        for line in unavailability.describe(state):
            log(line)
        # #838, #845: the temporary measures in force, those read on GitHub too.
        for line in measure_lines(cfg, state, gh=dispatcher.gh):
            log(line)
        log(direction_line(cfg, dispatcher.gh))  # #604: the operator's direction in force
        for line in attention_lines(cfg):  # #593: how the operator is warned
            log(line)
        if label_transition(dispatcher.gh, cfg.labels) == 'both':
            log(f'labels: {both_labels_warning(cfg.labels)}')
        for line in tracking_lines(cfg, dispatcher.gh):  # #690: only warnings
            log(line)
        for line in command_lines(cfg):  # #697: only warnings
            log(line)
        snap = dispatcher.snapshot()
        reviews = {}
        for pr in snap.prs:
            reviews[pr.number] = dispatcher.status_reviews(pr)
            log(pr_status_line(pr, cfg, reviews[pr.number]))
            # #820: the open findings of the integrity check of the diff, one per line.
            for line in integrity_status_lines(reviews[pr.number], pr.closures, cfg.language):
                log(line)
        # With the budget on (#393), the budget of the stories in progress; nothing when off.
        for line in dispatcher.budget_status(list(snap.working_issues)
                                             + [pr.issue for pr in snap.prs]):
            log(line)
        # The supervisor's temporary capacity limits in force (#412), as a tick plans with them;
        # read only, like a dry run: no command is answered here.
        planned = dispatcher._capacity(dry_run=True)
        log(pr_counts_line(snap, planned))
        for line in queue_lines(snap):
            log(line)
        # ADR 0012, P12-5: the runtime default of each role, with its scope.
        for line in dispatcher.default_status_lines():
            log(line)
        # ADR 0012, P12-1: the implementer and the reviewers in effect, with source and scope.
        for line in dispatcher.choice_lines(snap, reviews):
            log(line)
        for line in agent_label_lines(cfg, dispatcher, snap):  # P12-4: only warnings
            log(line)
        for action in plan(snap, planned):
            log(f'next: {action.kind} #{action.number}'
                + (f': {action.reason}' if action.reason else ''))
        return
    if args.command == 'tick' and args.dry_run:
        # It plans and writes nothing: no dispatcher lock, so that the smoke test of a pin (#260)
        # runs it while a dispatcher runs. Its git commands do not fetch and write nothing to the
        # repository: the objects of merge-tree go to a temporary directory.
        with tempfile.TemporaryDirectory(prefix='devloop-dry-run-') as objects:
            dispatcher.ws.read_only(objects)
            log('[dry-run] read-only repository: the remote branches are those last fetched')
            dispatcher.tick(dry_run=True)
        return
    if args.command in ('tick', 'run'):
        # Before any agent turn (#415): an agent user that can read the keys stops devloop.
        ws = getattr(dispatcher, 'ws', None)
        agent_user = getattr(ws, 'agent_user', None)
        try:
            if isinstance(agent_user, AgentUser):
                common = getattr(ws, 'common_dir', None)
                check_agent_user(cfg, state, args.local_config, agent_user,
                                 git_dir=common() if callable(common) else None,
                                 env=getattr(ws, 'test_env', None))
        except AgentUserError as exc:
            sys.exit(f'devloop: {exc}')
    # tick and run, which act on the repository, hold its lock too (ADR 0006, R8): two
    # dispatchers on the same repository with different state_dirs never run together.
    acting = args.command in ('tick', 'run')
    with single_instance(state / 'dispatcher.lock') as lock, \
            (repo_lock(cfg) if acting else nullcontext()) as repo:
        hold_lock(dispatcher, lock.fileno(), repo.fileno() if repo is not None else None)
        if acting:
            # The turn units an earlier run left, under the lock, before any turn (ADR 0011).
            sweep_turn_units(getattr(getattr(dispatcher, 'ws', None), 'agent_user', None))
        recorder = None
        if args.command in ('tick', 'run'):
            # The trace T1 of the configuration (ADR 0006, K1), under the lock: no record, no
            # tick.
            try:
                recorder = record_start(dispatcher, log)
            except (ConfigError, GitHubError) as exc:
                sys.exit(f'devloop: the configuration was not recorded in the journal: {exc}')
        warn = None
        missing = getattr(dispatcher, 'config_missing', None)
        if args.command in ('tick', 'run') and missing is not None:
            # The tables of the project file this copy knows and lacks (#462): at the start
            # and at each reload of `run`.
            warn = project_tables_warning(cfg.run.alert_issue, state, dispatcher.gh,
                                          language=cfg.language,
                                          notifier=getattr(dispatcher, 'notifier', None))
            warn(missing, getattr(dispatcher, 'config_tests', None))
        off = getattr(dispatcher, 'agent_user_off', None)
        if args.command in ('tick', 'run') and isinstance(off, bool):
            # Without an agent user (#490): a warning, once on alert_issue; devloop goes on.
            agent_user_warning(off, cfg.run.alert_issue, state, dispatcher.gh,
                               language=cfg.language,
                               notifier=getattr(dispatcher, 'notifier', None))
        if args.command in ('tick', 'run') and isinstance(cfg, Config) and dispatcher is not None:
            # Quota groups (ADR 0010, sections 3.1 and 3.3, #1090): log unknown models, and warn
            # once on alert_issue when every fallback of an agent shares its primary's group.
            quota_groups_warning(cfg, state, dispatcher.gh, language=cfg.language,
                                 notifier=getattr(dispatcher, 'notifier', None))
        if args.command == 'cleanup':
            ws = dispatcher.ws
            kept = ws.kept_paths()
            failed = bool(kept)
            for path in kept:
                log(f'kept worktree {path} needs operator inspection')
            for name in ws.names():
                result = ws.remove(name)
                if result is not None:
                    log(f'worktree {name} {result}')
                    failed = True
                else:
                    log(f'removed worktree {name}')
            if failed:
                sys.exit(1)
            return
        if args.command == 'gc':
            # Under the dispatcher lock: no action runs (#380).
            if not cfg.gc.enabled():
                log('gc: every cleanup is off in [gc]')
                return
            dispatcher.housekeeping.run(cfg, verbose=True)
            return
        # Before any action (ADR 0005, P5-3, #407): the keys of the agents, renamed by role, and
        # the open PRs that name the keys of before.
        check_keys(dispatcher)
        try:
            if args.command == 'tick':
                dispatcher.tick(dry_run=args.dry_run)
            elif args.command == 'run':
                project = project_of(args)
                # Each reload checks the project file again before reading it (ADR 0006, D2).
                check = (lambda: check_project(project, state, dispatcher.ws.repo_root)
                         ) if project else None
                code = run_loop(cfg, state, dispatcher, timeout,
                                Reloader(cfg, args.config, args.local_config, project,
                                         log=log, record=recorder, check=check,
                                         notice=tables_notice(warn, cfg) if warn else None))
                if code:
                    sys.exit(code)
        except pin.PinError as exc:
            sys.exit(f'devloop: {exc}')
        except pin.Repinned as exc:
            # Configuration, policy and dispatcher load again from the new copy, with the same
            # arguments and the lock still held (#174).
            log(f'restarting from {exc.copy}')
            if repo is not None:
                # The repository lock passes on open as well: no other dispatcher in between.
                os.set_inheritable(repo.fileno(), True)
                os.environ[REPO_LOCK_FD] = str(repo.fileno())
            pin.reexec(exc.copy, argv, lock.fileno(), LOCK_FD)


if __name__ == '__main__':
    main()
