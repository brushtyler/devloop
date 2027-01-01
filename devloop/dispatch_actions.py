"""The work actions of the dispatcher: the mixin ``ActionsMixin`` of ``Dispatcher``.

Moved from ``devloop/dispatcher.py`` without changes (#296, step S6 of #261): the implementation
of an issue (``_do_implement``), a failed CI (``_do_ci_failed``, ``_current_receipt``,
``_last_round_allowed``) and its re-run when the failure does not concern the PR
(``_rerun_unrelated``), the review (``_do_review``, ``_open_round``, ``_together``,
``_full_suite_without_ci``), the fixes (``_do_fix``, ``_align_fix``, ``_publish_fix``,
``_do_requested_fix``) and the sync with the base branch (``_do_sync``). ``Dispatcher`` inherits
the methods. The module-level helpers they need (``rerun_of``, ``synced_from``,
``skipped_models``, ``Models``, ``ready_approval``) moved with them; since #297 (step S7) they are
imported from here, not re-exported by ``devloop/dispatcher.py``.
"""

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

from .acceptance import acceptance_criteria, format_criteria, format_map, latest_map, render_map
from .agents import AgentError, ModelsUnavailable, NoOutput, PermissionDenied, TurnCancelled
from .apps import DISPATCHER, IMPLEMENT, PR_COMMENT, RERUN, REVIEW
from .budget import BudgetRefused
from .choice import (CHOICE_FIELD, IMPLEMENTER, REVIEWERS, TURN, ReviewContext,
                     banned_fallback, choice_record)
from .choice import check as check_choice
from .agentchoice import in_effect, pr_changes
from .dispatch_base import BaseBroken, BaseInstructions, HostTests, InstructionsChanged
from .dispatch_supervision import CI_ARTIFACT_QUOTA, CI_LOG_MISSING, UntrustedChange
from .context import (MAX_CITED_LOGS, _cli_state_refused, _failure_text, _format_conflicts,
                      _format_findings, _review_failure, _start_failure, _template,
                      _trusted_comments, _worktree_config_refused, _worktree_left, cited_runs,
                      docs_diff_section, docs_map_section, docs_review_section, format_ci_summary,
                      format_adr_decisions, format_cited_logs,
                      format_fix_requests, format_operator_comments, format_operator_decisions,
                      format_preflight_references, format_previous_rounds,
                      format_readiness_decisions, format_round_grants, format_supervisor_notes, owner_assessments, prompt_values)
from .generated import generated_record, render_generated
from .github import (FAILED_CONCLUSIONS, GitHubError, GitHubUncertain, LogUnreadable,
                     artifact_quota_hit, artifact_quota_refused, infrastructure_reason,
                     job_id, rate_limited)
from .grade import agent_record, conflict_text
from .i18n import ENGLISH, ITALIAN, Catalog
from .journal import JournalError, pick_ci_log_wait
from .hoststep import format_step, render_step
from .hoststep import latest as latest_host_step
from .operatorstep import format_step as format_operator_step
from .operatorstep import latest as latest_operator_step
from .operatorstep import render_step as render_operator_step
from .ledger import FixRegister, attempt_branch, attempt_marker, fix_register
from .localtests import (RUN_TESTS_LOG, extract_failed_step_log, failed_modules,
                         failed_step_lines, select_modules, step_log_lines, suite_summary,
                         without_colour_codes)
from .markdown import (dispatcher_header, marker_room, publishable, read_marker, render_fix,
                       render_native_review, render_review, rewrite_declarations,
                       split_markers, with_record, without_attribution)
from .conditional import Unsaved as ConditionalUnsaved
from .conditional import active_groups as active_conditional
from .conditional import instructions as conditional_fragments
from .config import foreign, same_agent
from .planning import (BASE_CHANGED, FIX_COMMAND, RESYNC_AFTER_APPROVAL, RESYNC_CONFLICTS,
                       carried_resync, ci_joins_round, closed_by_first, counted_rounds,
                       findings_reviewers, implementer_decision, next_requested, pending_reviewers,
                       preflight_state, prerequisite_list, prerequisite_number, voided_approval,
                       waived_rounds, waiver, waiting_reviewers)
from .planning import TEXTS as PLANNING_TEXTS
from .policy import (PARALLEL_CANCEL, SEQUENTIAL, ZERO_LEVEL, another_model, independent,
                     profile_of)
from .ports import summarize_checks
from .redact import without_host_details, without_runner_workspace
from .review import (CI_DETAIL_BUDGET, FINDINGS_ONLY, ci_failure_detail, ci_failure_review,
                     current_round, excluded_owners, findings_only, flow_verdict, last_round,
                     normalize_review, open_findings, owner_of, round_verdict)
from .reviewerchoice import MARKER_FIELD as REVIEWER_CHOICE_FIELD
from .review import TEXTS as REVIEW_TEXTS
from .supervision import (CI_INFRASTRUCTURE, ESCALATE, PREREQUISITE, RETRY, SYNC_FAILED,
                          TOOL_FAILURE, changed_input)
from .turnunit import TurnNotClosed
from .visual import ATTACH, IMAGE_INPUT
from .visual import FIX as VISUAL_FIX
from .visual import IMPLEMENT as VISUAL_IMPLEMENT
from .visual import MARKER_FIELD as VISUAL_FIELD
from .visual import VisualError, declared_views, has_section, resolve, valid_record
from .visual import record as visual_record
from .visualci import MAX_ARTIFACT, Unavailable, choose_artifact, choose_run, compare
from .visualci import REVIEW as VISUAL_REVIEW
from .visualci import note as visual_note
from .visualci import read_artifact, skipped_reason, skipped_section
from .workspace import PrepareFailed, TransientPushError, WorkspaceError, instruction_file


# The texts of the actions the dispatcher composes itself (implementation, CI rerun, full suite
# without CI, fix, sync), in the project's ``language`` (#635); English for a language without
# translation.
TEXTS = Catalog(
    en={
        # The text of the readiness check's constraint is the one ``planning`` gives the
        # takeover (ADR 0012, P12-1), kept here under its key as before.
        'same_agent': PLANNING_TEXTS.tables[ENGLISH]['same_agent'],
        'no_implementer': ('The implementer of the issue cannot be determined: {problem}. A '
                           'decision on who implements it is needed.'),
        'veto_implement': ('the implementation produced with that resolution is not published: '
                           'the commit stays in the local worktree.'),
        'veto_review': 'the review given with that resolution is not published.',
        'veto_fix': 'the correction produced with that resolution is not published.',
        'rerun_title': 'CI run again',
        'rerun_text': ('The CI of `{head}` failed only in test modules not pertinent to the diff '
                       'of the PR ({modules}): the dispatcher ran the failed jobs again once '
                       '(run {runs}), without opening a round. If the new run fails too, the '
                       'failure counts as a round.'),
        'infra_text': ('The CI of `{head}` failed for the infrastructure, not for the code: every '
                       'failed job never started, ran no step, or failed only because GitHub '
                       'Actions refused to store its artifact. No `ci` finding is opened and '
                       'no review round is counted. When the CI of this same head runs again '
                       '(re-run from GitHub), the PR resumes by itself, without '
                       '`/devloop grant-round`.\n\nFailed jobs:\n\n{jobs}'),
        'infra_job': '- `{name}` ({conclusion}): {why}',
        'infra_startup_failure': 'the workflow did not start (`startup_failure`)',
        'infra_no_steps': 'no step was run',
        'infra_no_runner': 'no runner was assigned',
        'infra_artifact_quota': ('its steps ran, and its only failed step was refused by the '
                                 'artifact service of GitHub Actions: the artifact storage quota '
                                 'is hit (`Failed to CreateArtifact`)'),
        'infra_annotations': 'The annotations of the jobs:',
        'infra_no_annotations': ('The jobs have no annotations: the cause is not in the data '
                                 'GitHub gives devloop.'),
        'infra_unreadable': ('The annotations of `{name}` cannot be read: {reason}.'),
        'infra_resumed_title': 'CI running again',
        'infra_resumed': ('The CI of `{head}` is no longer a failure of the infrastructure (now '
                          '`{state}`): the PR goes back to `{label}`, without a round granted.'),
        'log_missing_text': ('The CI of `{head}` failed, but the log of the failed step of these '
                             'jobs was still not available after {minutes} minutes of waiting '
                             '(`[ci] required_timeout_minutes`), read again at each tick: devloop '
                             'does not send the implementer a `ci` finding without the log. It is '
                             'a technical failure of the CI, not a decision: no `ci` finding is '
                             'opened and no review round is counted. A `/devloop fix` that '
                             'reports the log, or a `/devloop retry`, which reads the log again, '
                             'unblocks it; when the CI of this same head runs again (re-run '
                             'from GitHub), the PR resumes by itself.\n\nJobs without the log:'
                             '\n\n{jobs}'),
        'log_missing_job': '- `{name}`: {why}',
        'log_missing_empty': 'the log of its failed step has no lines',
        'log_missing_unreadable': 'the log cannot be read ({reason})',
        'suite_promotion': ('promotion, fails: the approval, given before the CI was known, does '
                            'not bring the PR to the merge.'),
        'suite_review': 'review, fails: the review does not start.',
        'suite_failed': ('On head `{head}` there is no CI and, with `local_tests = "{mode}"`, the '
                         'local tests did not run the full suite. The full suite (`{command}`), '
                         'run locally before the {then}'),
        'no_review': 'Changes requested but no devloop review to correct.',
        'no_findings': 'Changes requested but no open finding.',
        'fix_unconfigured': ('The implementer of the PR (`{agent}`) is no longer configured: a '
                             'decision on who corrects is needed.'),
        'requested_unconfigured': ('The implementer of the PR (`{agent}`) is no longer configured: '
                                   'a decision on who runs `{command}` is needed.'),
        'changed_refused': ('The implementer of the PR (`{agent}`), chosen with `/devloop agent '
                            'implementer`, no longer meets the constraints of the implementer: '
                            '{why}. A decision on who works on the PR is needed.'),
        'granted_more': ' plus {granted} granted',
        'sync_free': ('The review of the new head **will not count** as a round: it differs from '
                      'the approved one only by the merge without conflicts of the base (it '
                      'counts instead if the CI fails or if a new review is asked with '
                      '`/devloop rereview`).'),
        'then_over': ('{counted} rounds of {limit} already counted ({what}), none left: the PR '
                      'will go to the escalation for the limit of the rounds (`round_limit`), as '
                      'for every round beyond the limit'),
        'then_last': 'it will be round {number} of {limit} ({what}), the last one left',
        'then_left': ('it will be round {number} of {limit} ({what}); after it {left} will be '
                      'left'),
        'sync_conflicts_approved': ('The review of the new head starts even with no round left '
                                    'and **will not count** as a round if it approves: it differs '
                                    'from the approved one only by the merge of the base, with '
                                    'the conflicts the agent resolved; approved, the PR is ready '
                                    'for the merge again without an escalation for the limit of '
                                    'the rounds. If instead it opens blocking findings it **will '
                                    'count**: {then} (it counts also if the CI fails or if a new '
                                    'review is asked with `/devloop rereview`).'),
        'which_fix': 'after the correction',
        'which_next': 'that follows',
        'why_fix': 'as every review after a correction',
        'why_conflicts': 'since the agent resolved conflicts and the content of the PR changed',
        'why_plain': 'as it would have counted without the synchronisation',
        'where_over': ('{counted} rounds of {limit} already counted ({what}); no round left: the '
                       'review {which} will need a decision of the operator'),
        'where_last': 'round {number} of {limit} ({what}), the last one left',
        'where_left': 'round {number} of {limit} ({what}); after it {left} will be left',
        'sync_counts': 'The review {which} **will count** as a round, {why}: {where}.',
        'sync_unconfigured': ('The PR conflicts with `{branch}` and its implementer (`{agent}`) is '
                              'no longer configured: a decision on who resolves the conflicts is '
                              'needed.'),
        'sync_failed': ('Synchronisation with `{branch}` failed. {reason}\n\n'
                        'Files in conflict:\n\n{listed}'),
        'sync_step_failed': 'The step `sync` failed: {failure}{hint}',
        'sync_blocked': '\n\nFiles in conflict with `{branch}`:\n\n',
        'sync_merge_moved': ('The merge in progress was concluded or aborted during the '
                             'resolution of the conflicts, so it is not published.'),
        'sync_markers': 'Conflict markers are left in {files}.',
        'sync_cli_config': ('The conflicts touch the configuration of the agent CLIs ({files}), '
                            'which the worktrees of devloop leave out (advisory '
                            'GHSA-3xpr-v9h8-27jh): no agent resolves them, the operator does.'),
        'sync_instructions': ('The conflicts touch instruction files of the agent CLIs '
                              '({files}), which the turn of the sync finds as they are in the '
                              'base of the branch (#759): no agent resolves them, the operator '
                              'does.'),
        'sync_review': 'The PR goes back to review on the new head',
        'sync_fix': 'The waiting correction starts from the new head at the next tick',
        'sync_title': 'Synchronisation with `{branch}`',
        'sync_text': ('Merge of `{base}` (`{target}`) into the branch, new head `{head}`. '
                      '{then}; the synchronisation spends no review round. {note}'),
        'sync_resolved': 'Files in conflict resolved:',
        'sync_clean': 'The local merge had no conflicts.',
        'declarations_title': 'Description not updated',
        'declarations_failed': ('devloop could not update the description of the PR with the '
                                'declarations of the fix of round {round}, commit `{head}` '
                                '(`host_step`, `operator_step`): the sections "Step on the host" '
                                'and "Operator steps" of the description and its marker may still '
                                'show the earlier ones. The record of the fix holds.'),
        'visual_invalid': ('The visual reference cannot be used: {problem}. No turn started '
                           'with references that may be wrong: correct the section "Viste '
                           'visive" of the issue or the index of the reference images '
                           '(`[visual_references]` of the overlay).'),
        'visual_unsaved': ('The visual reference of the issue could not be written in '
                           '`<state_dir>/visual-references.json`: no turn started, since a '
                           'restart would lose it and a retry would read another one. Check '
                           'that the state directory of devloop is writable and has free '
                           'space, then run the step again.'),
        'conditional_unsaved': ('The conditional instructions of the issue could not be written '
                                'in `<state_dir>/conditional-instructions.json`: no turn '
                                'started, since a restart would lose them and a retry could get '
                                'other groups. Check that the state directory of devloop is '
                                'writable and has free space, then run the step again.'),
    },
    it={
        'same_agent': PLANNING_TEXTS.tables[ITALIAN]['same_agent'],
        'no_implementer': ('L\'implementer dell\'issue non è determinabile: {problem}. Serve una '
                           'decisione su chi la implementa.'),
        'veto_implement': ('l\'implementazione prodotta con quella risoluzione non è pubblicata: '
                           'il commit resta nel worktree locale.'),
        'veto_review': 'la review data con quella risoluzione non è pubblicata.',
        'veto_fix': 'la correzione prodotta con quella risoluzione non è pubblicata.',
        'rerun_title': 'CI rilanciata',
        'rerun_text': ('La CI di `{head}` è fallita solo in moduli di test non pertinenti al diff '
                       'della PR ({modules}): il dispatcher ha rilanciato una volta i job falliti '
                       '(run {runs}), senza aprire un round. Se anche il rilancio fallisce, il '
                       'fallimento conta come round.'),
        'infra_text': ('La CI di `{head}` è fallita per l\'infrastruttura, non per il codice: '
                       'ogni job fallito non è mai partito, non ha eseguito nessun passo o è '
                       'fallito solo perché GitHub Actions ha rifiutato di archiviarne '
                       'l\'artefatto. Non si apre un finding `ci` e non si conta un round di '
                       'review. Quando la CI di questo stesso head torna a girare (rilancio da GitHub), la PR '
                       'riprende da sola, senza `/devloop grant-round`.\n\nJob falliti:\n\n'
                       '{jobs}'),
        'infra_job': '- `{name}` ({conclusion}): {why}',
        'infra_startup_failure': 'il workflow non è partito (`startup_failure`)',
        'infra_no_steps': 'nessun passo eseguito',
        'infra_no_runner': 'nessun runner assegnato',
        'infra_artifact_quota': ('i passi sono stati eseguiti, e il solo passo fallito è stato '
                                 'rifiutato dal servizio artefatti di GitHub Actions: la quota '
                                 'di archiviazione degli artefatti è esaurita (`Failed to '
                                 'CreateArtifact`)'),
        'infra_annotations': 'Le annotazioni dei job:',
        'infra_no_annotations': ('I job non hanno annotazioni: la causa non è nei dati che '
                                 'GitHub dà a devloop.'),
        'infra_unreadable': ('Le annotazioni di `{name}` non si leggono: {reason}.'),
        'infra_resumed_title': 'CI di nuovo in esecuzione',
        'infra_resumed': ('La CI di `{head}` non è più un fallimento dell\'infrastruttura (ora '
                          '`{state}`): la PR torna in `{label}`, senza un round concesso.'),
        'log_missing_text': ('La CI di `{head}` è fallita, ma il log del passo fallito di questi '
                             'job non era ancora disponibile dopo {minutes} minuti di attesa '
                             '(`[ci] required_timeout_minutes`), riletto a ogni tick: devloop non '
                             'manda all\'implementer un finding `ci` senza log. È un guasto '
                             'tecnico della CI, non una decisione: non si apre un finding `ci` e '
                             'non si conta un round di review. La sblocca un `/devloop fix` che '
                             'riporta il log, o un `/devloop retry`, che rilegge il log; quando '
                             'la CI di questo stesso head torna a girare (rilancio da GitHub), la '
                             'PR riprende da sola.\n\nJob senza log:\n\n{jobs}'),
        'log_missing_job': '- `{name}`: {why}',
        'log_missing_empty': 'il log del passo fallito non ha righe',
        'log_missing_unreadable': 'il log non si legge ({reason})',
        'suite_promotion': ('promozione, fallisce: l\'approvazione, data prima che la CI fosse '
                            'nota, non porta la PR al merge.'),
        'suite_review': 'review, fallisce: la review non parte.',
        'suite_failed': ('Sul head `{head}` non risulta alcuna CI e, con `local_tests = '
                         '"{mode}"`, i test locali non hanno eseguito la suite completa. La suite '
                         'completa (`{command}`), eseguita in locale prima della {then}'),
        'no_review': 'Modifiche richieste ma nessuna review devloop da correggere.',
        'no_findings': 'Modifiche richieste ma nessun finding aperto.',
        'fix_unconfigured': ('L\'implementer della PR (`{agent}`) non è più configurato: serve una '
                             'decisione su chi corregge.'),
        'requested_unconfigured': ('L\'implementer della PR (`{agent}`) non è più configurato: '
                                   'serve una decisione su chi esegue `{command}`.'),
        'changed_refused': ('L\'implementer della PR (`{agent}`), scelto con `/devloop agent '
                            'implementer`, non rispetta più i vincoli dell\'implementer: {why}. '
                            'Serve una decisione su chi lavora sulla PR.'),
        'granted_more': ' più {granted} concessi',
        'sync_free': ('La review del nuovo head **non conterà** come round: differisce da quello '
                      'approvato solo per il merge senza conflitti della base (conta invece se la '
                      'CI fallisce o se viene chiesta una nuova review con `/devloop '
                      'rereview`).'),
        'then_over': ('contati già {counted} round di {limit} ({what}), nessuno rimasto: la PR '
                      'andrà all\'escalation per il limite dei round (`round_limit`), come per '
                      'ogni round oltre il limite'),
        'then_last': 'sarà il round {number} di {limit} ({what}), l\'ultimo rimasto',
        'then_left': ('sarà il round {number} di {limit} ({what}); dopo questo ne resteranno '
                      '{left}'),
        'sync_conflicts_approved': ('La review del nuovo head parte anche senza round rimasti e '
                                    '**non conterà** come round se approva: differisce da quello '
                                    'approvato solo per il merge della base, con i conflitti '
                                    'risolti dall\'agent; approvata, la PR torna pronta per il '
                                    'merge senza un\'escalation per il limite dei round. Se '
                                    'invece apre finding bloccanti **conterà**: {then} (conta '
                                    'anche se la CI fallisce o se viene chiesta una nuova review '
                                    'con `/devloop rereview`).'),
        'which_fix': 'dopo la correzione',
        'which_next': 'successiva',
        'why_fix': 'come ogni review dopo una correzione',
        'why_conflicts': ('perché l\'agent ha risolto dei conflitti e il contenuto della PR è '
                          'cambiato'),
        'why_plain': 'come avrebbe contato senza la sincronizzazione',
        'where_over': ('contati già {counted} round di {limit} ({what}); nessun round rimasto: '
                       'la review {which} richiederà una decisione dell\'operatore'),
        'where_last': 'round {number} di {limit} ({what}), l\'ultimo rimasto',
        'where_left': 'round {number} di {limit} ({what}); dopo questo ne resteranno {left}',
        'sync_counts': 'La review {which} **conterà** come round, {why}: {where}.',
        'sync_unconfigured': ('La PR è in conflitto con `{branch}` e il suo implementer '
                              '(`{agent}`) non è più configurato: serve una decisione su chi '
                              'risolve i conflitti.'),
        'sync_failed': ('Sincronizzazione con `{branch}` non riuscita. {reason}\n\n'
                        'File in conflitto:\n\n{listed}'),
        'sync_step_failed': 'Il passo `sync` è fallito: {failure}{hint}',
        'sync_blocked': '\n\nFile in conflitto con `{branch}`:\n\n',
        'sync_merge_moved': ('Il merge in corso è stato concluso o annullato durante la '
                             'risoluzione dei conflitti, quindi non viene pubblicato.'),
        'sync_markers': 'Restano marcatori di conflitto in {files}.',
        'sync_cli_config': ('I conflitti toccano la configurazione delle CLI degli agent '
                            '({files}), che i worktree di devloop lasciano fuori (advisory '
                            'GHSA-3xpr-v9h8-27jh): nessun agent li risolve, li risolve '
                            'l\'operatore.'),
        'sync_instructions': ('I conflitti toccano file di istruzioni delle CLI degli agent '
                              '({files}), che il turno della sync trova come sono nella base '
                              'del branch (#759): nessun agent li risolve, li risolve '
                              'l\'operatore.'),
        'sync_review': 'La PR torna in review sul nuovo head',
        'sync_fix': 'La correzione in attesa parte dal nuovo head al prossimo tick',
        'sync_title': 'Sincronizzazione con `{branch}`',
        'sync_text': ('Merge di `{base}` (`{target}`) nel branch, nuovo head `{head}`. {then}; '
                      'la sincronizzazione non consuma un round di review. {note}'),
        'sync_resolved': 'File in conflitto risolti:',
        'sync_clean': 'Il merge locale non aveva conflitti.',
        'declarations_title': 'Descrizione non aggiornata',
        'declarations_failed': ('devloop non ha potuto aggiornare la descrizione della PR con le '
                                'dichiarazioni del fix del round {round}, commit `{head}` '
                                '(`host_step`, `operator_step`): le sezioni «Passo sull\'host» e '
                                '«Azioni dell\'operatore» della descrizione e il suo marker '
                                'possono mostrare ancora quelle precedenti. Vale il registro del '
                                'fix.'),
        'visual_invalid': ('Il riferimento visivo non è utilizzabile: {problem}. Nessun turno '
                           'è partito con riferimenti forse sbagliati: va corretta la sezione '
                           '«Viste visive» dell\'issue o l\'indice delle immagini di riferimento '
                           '(`[visual_references]` dell\'overlay).'),
        'visual_unsaved': ('Il riferimento visivo dell\'issue non si è potuto scrivere in '
                           '`<state_dir>/visual-references.json`: nessun turno è partito, perché '
                           'un riavvio lo perderebbe e un retry ne leggerebbe un altro. Va '
                           'verificato che la directory di stato di devloop sia scrivibile e '
                           'abbia spazio libero, poi il passo va eseguito di nuovo.'),
        'conditional_unsaved': ('Le istruzioni condizionali dell\'issue non si sono potute '
                                'scrivere in `<state_dir>/conditional-instructions.json`: nessun '
                                'turno è partito, perché un riavvio le perderebbe e un retry '
                                'potrebbe ricevere altri gruppi. Va verificato che la directory '
                                'di stato di devloop sia scrivibile e abbia spazio libero, poi '
                                'il passo va eseguito di nuovo.'),
    })

# The native review of an agent with an app is its review record (#325): a failed submission
# is tried again, after a pause doubled each time, before the step escalates.
REVIEW_ATTEMPTS = 3
REVIEW_RETRY_PAUSE = 5  # seconds before the second attempt
# The push of a step's branch that fails for a transient error of the remote (#645) is tried once
# more, after this pause in seconds.
PUSH_RETRY_PAUSE = 10
def failed_jobs(details):
    """The ids of the failed GitHub Actions jobs among the checks ``details``
    (``check_details``), sorted (#1055): a re-run of the failed jobs has new ones."""
    return sorted({job_id(c.get('link')) for c in details
                   if c.get('bucket') == 'fail' and c.get('run_id') is not None} - {None})


# The steps whose push a retry repeats (#645), and what each publishes after it.
PUSH_STEPS = ('implement', 'fix', 'sync')


class PublicationConflict(GitHubError):
    """The branch of an implementation resumed by a retry (#1160) has an open devloop PR whose
    head is not the commit kept, or was changed by someone else after the push of that commit,
    or the PR of that commit is no longer open: nothing is pushed nor opened, and the
    publication kept is dropped, since a push would overwrite that head or publish again what
    was closed. To the operator, as a ``failure``."""


@dataclass
class PendingPush:
    """The push of a step's branch (#645): ``step`` (``PUSH_STEPS``) of issue or PR ``number``,
    the ``key`` of the step's input (for an issue the key of its implementation, ``_issue_key``;
    for a PR ``{'head': ...}``, the head the step started from), the worktree ``name`` at
    ``path``, the ``commit`` to push to ``branch`` with the app of ``agent`` (``replace``:
    ``--force``), and ``data``, what the step publishes after the push, prepared before it
    (``_after_push``) together with what its veto check reads (``_push_vetoed``). Every field is
    JSON, so that the push survives a restart (``PendingPushes``). A push that fails twice for a
    transient error of the remote is kept until a retry of the same step and key ``armed`` it,
    or the step runs again; so is a publication that a GitHub error stops between the commit
    tested and the end of what the step publishes after the push (#1160)."""
    step: str
    number: int
    key: dict
    name: str
    path: str
    commit: str
    branch: str
    agent: str
    data: dict
    replace: bool = False
    armed: bool = False

    @property
    def pr(self):
        """Whether the step is a PR's (a fix or a sync)."""
        return self.step != 'implement'

    @classmethod
    def from_entry(cls, entry):
        """The push kept as ``entry`` (``asdict``), or None when it is not valid."""
        if not isinstance(entry, dict) or set(entry) != {f.name for f in fields(cls)}:
            return None
        pending = cls(**entry)
        texts = (pending.name, pending.path, pending.commit, pending.branch, pending.agent)
        if (pending.step not in PUSH_STEPS or not isinstance(pending.number, int)
                or not isinstance(pending.key, dict) or not isinstance(pending.data, dict)
                or not all(isinstance(v, str) and v for v in texts)
                or not isinstance(pending.replace, bool) or not isinstance(pending.armed, bool)):
            return None
        return pending

    def matches(self, step, key):
        """Whether a retry of ``step`` with ``key`` is the retry of this push: an implementation
        of the same input for an issue, a fix or a sync of the same head for a PR (a sync that a
        fix started fails as the fix, #250)."""
        if not isinstance(key, dict):
            return False
        if self.pr:
            return step in ('fix', 'sync') and key.get('head') == self.key.get('head')
        return step == 'implement' and key == self.key


class PendingPushes:
    """The pushes of a step's branch kept after a transient error of the remote (#645), one per
    issue or PR, in ``state_dir`` (``FILE``), so that a restart does not lose them; without
    ``state_dir`` they last as long as the process, and so does one that cannot be written (it
    prevails over the file). A file that cannot be read counts as empty, and an entry that is not
    valid as missing. Parallel actions (#176) share it under a lock."""

    FILE = 'pending-pushes.json'

    def __init__(self, state_dir=None):
        self._path = Path(state_dir) / self.FILE if state_dir is not None else None
        self._memory = {}
        self._dropped = set()  # dropped in this process, still in a file that was not written
        self._lock = threading.Lock()

    def _load(self):
        if self._path is None:
            return {}
        try:
            data = json.loads(self._path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if k not in self._dropped}

    def _store(self, data):
        """Write ``data``; ``OSError`` when the file cannot be written."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f'.{self._path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(tmp, self._path)

    def get(self, number):
        """The push kept for issue or PR ``number``, or None."""
        with self._lock:
            entry = self._memory.get(str(number)) or self._load().get(str(number))
        return PendingPush.from_entry(entry)

    def numbers(self):
        """The issues and PRs with a push kept."""
        with self._lock:
            keys = set(self._memory) | set(self._load())
        return sorted(int(k) for k in keys if k.isdigit())

    def put(self, pending):
        """Keep ``pending``, in place of the one before of its item. False when it could not be
        written in ``state_dir``: it is kept in this process only."""
        number, entry = str(pending.number), asdict(pending)
        with self._lock:
            self._dropped.discard(number)
            if self._path is None:
                self._memory[number] = entry
                return True
            try:
                data = self._load()
                data[number] = entry
                self._store(data)
            except (OSError, TypeError, ValueError):
                self._memory[number] = entry
                return False
            self._memory.pop(number, None)
            self._dropped.clear()  # the file written leaves them out
            return True

    def drop(self, number):
        """Forget the push kept for issue or PR ``number``. False when the file could not be
        written: the entry left there counts as missing in this process."""
        with self._lock:
            self._memory.pop(str(number), None)
            data = self._load()
            if data.pop(str(number), None) is None:
                return True
            try:
                self._store(data)
            except OSError:
                self._dropped.add(str(number))
                return False
            self._dropped.clear()
            return True


# What the findings-only reviewer (ADR 0005, D8, #416) reads after the review prompt.
FINDINGS_ONLY_NOTE = '''

## Your role in this round: findings only

You review this round besides the reviewers of the quorum, as a findings-only reviewer. Your
blocking findings go to the fix like theirs, with the same rules on evidence. Your verdict does
not count: your approval approves nothing, and only the reviewers of the quorum decide whether
your earlier findings are resolved. Report concrete, verifiable defects; do not repeat a finding
of yours that is still open.
'''


def rerun_of(reruns, head):
    """The re-run recorded for ``head`` among ``reruns`` (#200), or None: one per head."""
    return next((r for r in reruns if r['head'] == head), None)


def synced_from(syncs, head, reviewed, limit=10):
    """Whether ``head`` comes from ``reviewed`` only through syncs whose conflicts an agent
    resolved (#250): walking back from ``head``, each step is a ``sync`` marker whose
    ``head_sha`` is the current commit and whose ``from`` is the previous one, up to
    ``reviewed`` (at most ``limit`` steps). A head that someone else moved is not."""
    back = {s['head_sha']: s.get('from') for s in syncs if isinstance(s.get('from'), str)}
    for _ in range(limit):
        if head not in back:
            return False
        head = back[head]
        if head == reviewed:
            return True
    return False


def skipped_models(used):
    """``{"skipped_models": [{model, reason, until}]}`` for the marker of a turn that ran with
    ``used`` after skipping models remembered unavailable (#151), or ``{}``. Informative only:
    no receipt, independence check nor approval reads it."""
    if not used.skipped:
        return {}
    return {'skipped_models': [{'model': model, 'reason': reason, 'until': until}
                               for model, reason, until in used.skipped]}


# The longest title GitHub accepts for a pull request.
MAX_PR_TITLE = 256


def new_pr_title(title, current):
    """The title a fix gives for its pull request (#880), on one line and within
    ``MAX_PR_TITLE``: '' when it gives none, or the ``current`` one."""
    title = ' '.join(title.split())[:MAX_PR_TITLE].strip() if isinstance(title, str) else ''
    return '' if title == ' '.join((current or '').split()) else title


class Models:
    """The models one action may still run ``agent`` with (``AgentConfig.chain``), in order, and
    those it tried or left out, as ``(model, why)`` pairs (#121); ``skipped``, those it left out
    because remembered unavailable, ``(model, reason, until)`` each (#151); ``exhausted_groups``,
    the quota groups found exhausted during this action (ADR 0010, section 3.3)."""

    def __init__(self, agent):
        self.agent = agent
        self.left = agent.chain()
        self.tried = []
        self.skipped = []
        self.exhausted_groups = {}


def ready_approval(labeled, ready_label, admitters):
    """The ``(login, at)`` of the latest ``labeled`` event of ``ready_label`` in ``labeled``
    (``(label, login, at)``, oldest first) when one of ``admitters`` added it, else None. The
    latest event decides (#178), as for the queue: an approval replaced since by someone else's
    label no longer counts."""
    latest = [(who, at) for name, who, at in labeled if name == ready_label][-1:]
    return latest[0] if latest and latest[0][0] in admitters else None


class ActionsMixin:
    """The work actions of ``Dispatcher``: implement, CI failure, review, fix and sync (#296).
    They use the dispatcher state and its other methods through ``self``."""

    def _story_root(self, number, comments):
        """With ``story_identity`` (#363), the repository of which issue ``number`` is the root
        of a story at its takeover, for its ``request`` record; None when the identity is off,
        and for a child, which inherits its story only from the dispatcher's marker
        (``Ledger.story_of``) and does not become a root. A story declared in any text is not
        inherited: the issue is the root of a story of its own."""
        if not self.cfg.story_identity:
            return None
        story = self.ledger.story_of(number, comments, self.cfg.repo)
        if story is not None and story['issue'] != number:
            self.log(f'  #{number} is a child of story {story["story"]} (root '
                     f'#{story["issue"]})')
            return None
        return self.cfg.repo

    push_retry_pause = PUSH_RETRY_PAUSE

    def _push(self, path, branch, *, commit, replace=False, auth=None, check=None, lease=None):
        """Push ``commit`` of worktree ``path`` to ``branch`` and record it (``_pushed``).
        Return True when pushed. A push that fails for a transient error of the remote
        (#645, ``TransientPushError``: a 5xx answer, a connection lost) is tried once more after
        ``push_retry_pause`` seconds, and the log records both attempts; a second transient error
        propagates, as does any other failure at once. ``check``, run again before the second
        attempt: when true it stopped the step (a veto of the conclave written during the pause,
        which it handled), and nothing is pushed (False). ``lease``: the commit the branch must
        still be at on the remote (``Workspace.push``, #1160); a first attempt that reached it
        anyway is not repeated, since the lease would refuse it."""
        extra = {'lease': lease} if lease is not None else {}
        try:
            self.ws.push(path, branch, replace=replace, auth=auth, commit=commit, **extra)
        except TransientPushError as exc:
            self.log(f'  push of {branch} failed with a transient error of the remote ({exc}); '
                     f'second attempt in {self.push_retry_pause}s')
            time.sleep(self.push_retry_pause)
            if check is not None and check():
                self.log(f'  second attempt of the push of {branch} not made: the step stopped')
                return False
            if lease is not None and self.ws.remote_head(path, branch, auth=auth) == commit:
                self.log(f'  the first attempt of the push of {branch} had reached it')
                self._pushed(commit)
                return True
            try:
                self.ws.push(path, branch, replace=replace, auth=auth, commit=commit, **extra)
            except TransientPushError as again:
                self.log(f'  second attempt of the push of {branch} failed too: {again}')
                raise
            self.log(f'  push of {branch} done at the second attempt')
        self._pushed(commit)
        return True

    @contextmanager
    def _publication(self, pending):
        """Keep ``pending`` (``PendingPush``) in ``pending_pushes``, not armed, while the block
        publishes it (#1160): from the first check that reads GitHub after the commit tested to
        the end of what its step publishes after the push. A transient error of the push
        (#645) or a GitHub error (a limit of the API on a check, the PR created but its answer
        lost, its labels) leaves it there for a retry of the same step and key
        (``_arm_pending_push``) and propagates, with the commit kept (``exc.kept_push``) and the
        key of an implementation (``exc.key``), so that the escalation records the step to
        retry, in its class: ``push_failed`` for the push, ``failure`` otherwise. Any other
        outcome drops it: published, stopped by a check, refused (a rule of the branch, a
        ``PublicationConflict``); a stop of the process leaves it, as a restart finds it.

        An implementation stopped by a limit of the GitHub API (``github.rate_limited``, #1262)
        is kept with ``data['limited']``, and its error says it resumes (``exc.resumes``): no
        escalation, and after the wait the check of an issue in ``agent:working`` without a PR
        resumes it (``_resume_limited``), without a new turn."""
        pending.armed = False
        if not self.pending_pushes.put(pending):
            self.log(f'  the push of {pending.commit[:12]} kept is not written in state_dir: '
                     'a restart loses it, and a retry then runs the step again')
        try:
            yield
        except (TransientPushError, GitHubError) as exc:
            if isinstance(exc, PublicationConflict):
                self.pending_pushes.drop(pending.number)
                raise
            self._keep_failed(pending, exc)
            raise
        except Exception:
            self.pending_pushes.drop(pending.number)
            raise
        self.pending_pushes.drop(pending.number)

    def _keep_failed(self, pending, exc):
        """Keep ``pending`` after ``exc``, a transient error of the push or a GitHub error of
        its publication (``_publication``) or of the checks before it resumes
        (``_resume_limited``, #1262): the commit kept (``exc.kept_push``) and, for an
        implementation, its key (``exc.key``), ``data['limited']`` after a limit of the GitHub
        API and whether it resumes after the wait (``exc.resumes``)."""
        if not pending.pr:
            exc.key = pending.key
            if rate_limited(exc) is not None:
                pending.data['limited'] = True
            else:
                pending.data.pop('limited', None)
            # Not written in state_dir, a restart would lose it: escalated as before.
            exc.resumes = self.pending_pushes.put(pending) and 'limited' in pending.data
        exc.kept_push = pending.commit

    def _push_step(self, pending, auth=None, before=None, resumed=False):
        """Push the commit of ``pending`` (``PendingPush``, #645), then publish what its step
        prepared for after the push (``_after_push``), keeping it meanwhile for a retry
        (``_publication``, #1160). ``before``: the checks before the push (a veto, protected
        paths), whose GitHub errors keep it too; when one returns true it stopped the step, and
        nothing is pushed. Its veto check (``_push_vetoed``) runs again before a second attempt.
        The records of the turn a limit of the GitHub API refused are written first, after the
        lease (``_write_kept``, #1262).
        ``resumed``: the push a retry repeats, for which an implementation first looks for the
        PR its branch may have got already (``_open_pr``). An implementation reads its branch on
        the remote (``_lease``) before its first check, or, resumed, after the PRs: the lease of
        its push. ``auth``: the credentials of the push; None takes them again from the app of
        ``pending.agent``, since a retry may come after the token of the turn expired, or after
        a restart."""
        with self._publication(pending):
            implementation, lease = not pending.pr, None
            if implementation and not resumed:
                # What the branch holds when the publication begins, kept before any push
                # (#1160): a retry tells it from the commit kept, whatever the push did.
                if auth is None:
                    auth = self._git_auth(pending.agent, IMPLEMENT)
                lease = self._lease(pending, auth)
            self._write_kept(pending)
            if before is not None and before():
                return None
            found = self._open_pr(pending) if implementation and resumed else None
            if found is not None:
                # The PR was opened, and its answer, or what follows it, lost (#1160): it is
                # recorded, with no new push nor a second PR.
                self.log(f'  PR #{found} of {pending.branch} is already open at '
                         f'{pending.commit[:12]}: recorded, without a new push nor a new PR')
                return self._publish_pr(pending.number, pending.name, pending.branch,
                                        pending.agent, pending.data['pr'], found=found)
            if auth is None:
                auth = self._git_auth(pending.agent, IMPLEMENT)
            if implementation and resumed:
                lease = self._lease(pending, auth)
            if lease == pending.commit:
                self.log(f'  {pending.branch} is already at {pending.commit[:12]}: the PR '
                         'opens without a new push')
                self._confirm_pushed(pending)
                return self._after_push(pending)
            pushed = self._push(Path(pending.path), pending.branch, replace=pending.replace,
                                auth=auth, commit=pending.commit, lease=lease,
                                check=lambda: (self._push_vetoed(pending)
                                               or self._push_protected(pending)))
            if not pushed:
                return None
            self._confirm_pushed(pending)
            return self._after_push(pending)

    def _write_kept(self, pending):
        """Write the records of the turn of ``pending`` that a limit of the GitHub API refused
        after it ended (``data['records']``, ``Ledger.keeping``, #1262): the close of the turn
        record and its verification, in order, before the checks and the push, so that the
        outcomes of the turn are recorded whatever the publication does next. Each leaves
        ``pending`` once written, so that a resumption writes none twice."""
        records = pending.data.get('records')
        while records and self.ledger is not None:
            self.ledger.write_kept(pending.number, records[0])
            records.pop(0)
            if not self.pending_pushes.put(pending):
                self.log(f'  a record of the turn of {pending.commit[:12]} is written, but still '
                         'kept in state_dir: a restart writes it again')
        pending.data.pop('records', None)

    def _confirm_pushed(self, pending):
        """Keep with ``pending`` that its commit reached the branch (``data['pushed']``,
        #1160), before what follows the push, whether this push sent it or a read found it
        there: from then on a retry that finds the branch elsewhere, even back at the commit
        read when the publication began, stops (``_lease``)."""
        pending.data['pushed'] = True
        if not self.pending_pushes.put(pending):
            self.log(f'  the push of {pending.commit[:12]} done is not written in state_dir')

    def _lease(self, pending, auth):
        """The commit the branch of ``pending``, an implementation, is at on the remote
        (#1160), '' when it has none: the lease of its push, so that an update of the branch
        between this read and the push is not overwritten. The first read is kept with
        ``pending`` (``data['lease']``) before any push: an earlier attempt, which the push
        replaces, as the step does. A retry accepts only that commit, or the commit kept, which
        a push reached already, even when its answer was lost; a branch at another commit, or
        gone, was changed by someone else meanwhile, as is one no longer at the commit kept
        after a push confirmed: ``PublicationConflict``, nothing pushed nor opened. A record
        without that read (before #1160) takes the commit read now."""
        remote = self.ws.remote_head(Path(pending.path), pending.branch, auth=auth)
        if remote == pending.commit:
            return remote
        data, where = pending.data, f'at {remote[:12]}' if remote else 'deleted'
        if data.get('pushed'):
            raise PublicationConflict(
                f'the branch {pending.branch} is {where} since the push of the commit kept '
                f'{pending.commit[:12]}: nothing is pushed over it nor opened')
        read = data.get('lease')
        if read is not None and remote != read:
            was = f'at {read[:12]}' if read else 'absent'
            raise PublicationConflict(
                f'the branch {pending.branch} is {where}, and was {was} when the publication '
                f'of the commit kept {pending.commit[:12]} began: nothing is pushed over it '
                'nor opened')
        if read is None:
            data['lease'] = remote
            if not self.pending_pushes.put(pending):
                self.log(f'  the branch read for the push of {pending.commit[:12]} is not '
                         'written in state_dir')
        return remote

    def _open_pr(self, pending):
        """The number of the open devloop PR of the issue of ``pending``, an implementation,
        from its branch, when its head is the commit kept (#1160): the PR is already published.
        None when the branch has none. ``PublicationConflict`` when it has one open at another
        head, or when the PR of the commit kept is no longer open (closed, merged): a closed PR
        at another head is that of an earlier attempt, and does not count."""
        for raw in self.gh.branch_prs(pending.branch):
            pr = self._devloop_pr(dict(raw, headRefOid=raw.get('headRefOid') or ''))
            if pr is None or pr.issue != pending.number:
                continue
            state = (raw.get('state') or 'OPEN').upper()
            if pr.head_sha == pending.commit and state != 'OPEN':
                raise PublicationConflict(
                    f'PR #{pr.number} of the commit kept {pending.commit[:12]} is '
                    f'{state.lower()} since it was opened: nothing is pushed nor opened again')
            if state != 'OPEN':
                continue
            if pr.head_sha == pending.commit:
                return pr.number
            raise PublicationConflict(
                f'the branch {pending.branch} has PR #{pr.number} open at {pr.head_sha[:12]}, '
                f'not at the commit kept {pending.commit[:12]}: nothing is pushed nor opened')
        return None

    def _push_vetoed(self, pending, remove=()):
        """Whether a veto of the conclave decision whose resolution the turn of ``pending`` had
        (#142) was written since: then nothing it produced is published, and the step is
        suspended (``_veto_suspend``), removing also the labels ``remove``. Checked before the
        push, before its second attempt, before the push a retry repeats and before a retry
        completes a push that already reached GitHub (#645). A sync has no such decision."""
        data, lb = pending.data, self.cfg.labels
        decision = data.get('conclave')
        if pending.step == 'sync' or decision is None:
            return False
        if pending.pr:
            veto = self._veto_after(data['issue'], pending.number, decision)
            labels, what = list(data['remove']), 'veto_fix'
        else:
            veto = self._veto_after(pending.number, None, decision)
            labels, what = [lb.working], 'veto_implement'
        if veto:
            labels += [label for label in remove if label not in labels]
            self._veto_suspend(pending.number, decision, veto, labels,
                               TEXTS.texts(self.cfg.language)(what))
        return bool(veto)

    def _push_protected(self, pending):
        """Whether what the push of ``pending`` would send now touches protected paths, or the
        configuration of the agent CLIs (``_protected_changes``), over the spans its step checked
        before the first push (``data['checked']``): then nothing is pushed, and the step goes
        to the operator (``protected_paths``). Checked again before the second attempt and
        before the push a retry repeats (advisory GHSA-3xpr-v9h8-27jh), since the policy may
        have changed in between: a retry after a new pin, for example."""
        path, found = Path(pending.path), []
        # The commit the refspec sends, never HEAD, which may have moved during the pause; and
        # the starts saved as commits when the step checked them, so that a base advanced since
        # changes nothing. A ``None`` start, which no step records any longer, is the branch
        # against the current base.
        for since in pending.data.get('checked') or [None]:
            found += [f for f in self._protected_changes(path, since=since, until=pending.commit)
                      if f not in found]
        if found:
            lb = self.cfg.labels
            remove = (pending.data.get('remove', [lb.review, lb.ready_to_merge])
                      if pending.pr else [lb.working])
            self.log(f'  the push of {pending.commit[:12]} touches protected paths: not made')
            self._escalate_protected(pending.number, found, remove=remove,
                                     operator_step=pending.data.get('operator_step') or '')
        return bool(found)

    def _after_push(self, pending):
        """Publish what the step of ``pending`` prepared for after its push (#645): the PR of an
        implementation, the record of a fix or of a sync."""
        if pending.step == 'implement':
            return self._publish_pr(pending.number, pending.name, pending.branch, pending.agent,
                                    pending.data['pr'])
        if pending.step == 'fix':
            return self._publish_fix_record(pending.number, pending.name, pending.agent,
                                            pending.data['record'])
        return self._publish_sync_record(pending.number, pending.name, pending.agent,
                                         pending.data['record'])

    def _arm_pending_push(self, number, step, key):
        """On a retry of ``step`` with ``key`` applied on issue or PR ``number``, arm the push
        kept for it after a transient error of the remote (#645), and return it (None when there
        is none): the step, when it runs, pushes those commits again instead of starting a new
        turn. The push is kept in ``state_dir``, so a restart in between does not lose it."""
        pending = self.pending_pushes.get(number)
        if pending is None or not pending.matches(step, key):
            return None
        pending.armed = True
        if not self.pending_pushes.put(pending):
            self.log('  the retry of the push kept is not written in state_dir')
        self.log(f'  the retry pushes {pending.commit[:12]} again, without a new turn')
        return pending

    def _landed_push(self, number, head):
        """The push kept for PR ``number`` (#645) when the head of its branch on GitHub, ``head``,
        is its commit: the connection lost on both attempts lost the answer, not the push. None
        otherwise."""
        pending = self.pending_pushes.get(number)
        if pending is not None and pending.pr and head == pending.commit:
            return pending
        return None

    def _complete_landed(self, pending, remove=()):
        """Complete the step of ``pending``, armed by a retry, whose push already reached GitHub
        (``_landed_push``, #645): what it prepared for after the push is published, with no new
        push and no new turn. A veto of the resolution its turn had, written since, publishes
        nothing and suspends the step (``_push_vetoed``), removing also the labels ``remove``:
        those the retry gave back to the PR. A GitHub error keeps it again (``_publication``,
        #1160)."""
        with self._publication(pending):
            if self._push_vetoed(pending, remove):
                return None
            self.log(f'  the push of {pending.commit[:12]} had already reached {pending.branch}: '
                     'the step is recorded, without a new push nor a new turn')
            return self._after_push(pending)

    def _take_pending_push(self, number, head=None):
        """The push kept for issue or PR ``number`` that a retry armed (#645), taken, or None. A
        step that runs again replaces any other kept push of the item: one not armed, or kept
        for another head of a PR (``head``, the head the step starts from, which may be the
        commit kept when its push reached GitHub already), is dropped."""
        pending = self.pending_pushes.get(number)
        if pending is None:
            return None
        self.pending_pushes.drop(number)
        landed = pending.pr and head == pending.commit
        if 'checked' not in pending.data and not landed:
            # Kept by a version of devloop that did not record the spans its protected paths
            # were checked over (advisory GHSA-3xpr-v9h8-27jh): the step runs again, with a new
            # turn and every check of the current policy.
            self.log(f'  the push of {pending.commit[:12]} kept after a transient error has no '
                     'record of its checks: dropped, the step runs again')
            return None
        if pending.armed and (head is None or head in (pending.key.get('head'), pending.commit)):
            return pending
        self.log(f'  the push of {pending.commit[:12]} kept after a transient error is dropped: '
                 'the step runs again')
        return None

    def _resume_push(self, pending, head=None):
        """Push again the commit of ``pending``, armed by a retry (#645), without a new turn: in
        its worktree, recreated at that commit when it is gone or moved (a restart, a cleanup),
        after its veto check and that of the protected paths, with the current policy. A PR
        whose ``head`` is that commit already got it: the step is only recorded
        (``_complete_landed``); an implementation whose branch has its PR open at that commit
        already is only recorded too, without a second PR (``_open_pr``, #1160)."""
        if pending.pr and head == pending.commit:
            return self._complete_landed(pending)
        try:
            moved = self.ws.head(Path(pending.path)) != pending.commit
        except WorkspaceError:  # the worktree is gone
            moved = True
        if moved:
            pending.path = str(self.ws.commit_copy(pending.name, pending.commit))
        self.log(f'  retry of the push: {pending.commit[:12]} to {pending.branch}, the commits '
                 'of the turn already done')
        return self._push_step(pending, resumed=True,
                               before=lambda: (self._push_vetoed(pending)
                                               or self._push_protected(pending)))

    def _resume_limited(self, number):
        """Resume the publication of the implementation of issue ``number`` that a limit of the
        GitHub API stopped after its turn ended (#1262, ``data['limited']``), without a new turn
        and without an escalation: the push kept, with the records of the turn still to write,
        goes through ``_resume_push`` and its checks, the veto, the protected paths, the branch
        and the PR. True when it resumed. The checks of trust of an implementation run first,
        on the issue read now: an ``agent:ready`` of the supervisor no longer authorized
        (``_unauthorized_ready``, #943) drops it and stops the issue as ``_do_implement`` does;
        a text changed by an untrusted author after ``agent:ready``, even put back as it was
        (``_issue_context``), drops it and raises ``UntrustedChange``. A request changed since
        the turn (``changed_input``, as for a retry) drops it, and False leaves the issue to the
        escalation of an interrupted implementation, as for any other issue in
        ``agent:working`` without a PR. An error of the publication resumed, or a GitHub error
        of the reads of those checks, keeps the commit and carries the step of the
        implementation (``exc.key``, ``_keep_failed``), so that its escalation is that of
        ``implement``, for a retry (``_escalate_failure``); a limit of the GitHub API again
        waits again, without an escalation (``exc.resumes``)."""
        pending = self.pending_pushes.get(number)
        if pending is None or pending.pr or not pending.data.get('limited'):
            return False
        try:
            unauthorized = self._unauthorized_ready(number)
            if not unauthorized:
                issue, _ = self._issue_context(number)
        except UntrustedChange:
            self.log(f'  the publication of {pending.commit[:12]} kept after a limit of the '
                     'GitHub API is dropped: the issue is no longer trusted')
            self.pending_pushes.drop(number)
            raise
        except GitHubError as exc:
            # A read of the checks of trust failed: nothing refused, the commit stays kept, as
            # for an error of the publication (#1262), for the wait or a retry of the step.
            self._keep_failed(pending, exc)
            raise
        if unauthorized:
            self.pending_pushes.drop(number)
            self._stop_unauthorized(number, unauthorized)
            return True
        # The input as a retry reads it (``_current_key``), the base left out (``UNBOUND``), so
        # that it is not fetched.
        current = dict(pending.key, request=issue['request'])
        changed = changed_input(current, pending.key)
        if changed:
            self.log(f'  the publication of {pending.commit[:12]} kept after a limit of the '
                     f'GitHub API is dropped: its input changed ({", ".join(changed)})')
            self.pending_pushes.drop(number)
            return False
        self.log(f'  the publication of {pending.commit[:12]} stopped by a limit of the GitHub '
                 'API resumes, without a new turn')
        self._resume_push(pending)
        return True

    def _do_implement(self, number):
        cfg, lb = self.cfg, self.cfg.labels
        # The supervisor's agent:ready on an issue it opened admits it only with its reason for
        # the current text (#943), at every start: a text changed after the snapshot voids it,
        # and so does one changed while the implementation waited for the base branch (#459).
        unauthorized = self._unauthorized_ready(number)
        if unauthorized:
            return self._stop_unauthorized(number, unauthorized)
        # #1068: the positive check that admits the issue, whose references the implementer gets.
        readiness = self._preflight_view(number, ()) if cfg.preflight else None
        if readiness is not None and preflight_state(readiness)[0] != 'ready':
            # The text changed, or a new check was asked, after the snapshot.
            self.log('  the readiness check does not cover the current text; next tick')
            return
        # The supervisor's agent:ready on an issue it opened is its authorization (#943):
        # counted here, after the readiness check, within its daily cap.
        if not self._supervisor_authorization(number):
            return
        # The choices of the implementer not answered yet, answered first (ADR 0012, P12-2):
        # the record in effect is the only data the takeover reads for it.
        records, _ = self._settle_choice(number)
        issue, comments = self._issue_context(number)
        pending = self._take_pending_push(number)
        if pending is not None:
            # A retry of a push that failed for a transient error of the remote (#645): the
            # commit of the turn already done, pushed again, without a new turn.
            self.gh.edit_labels(number, add=[lb.working], remove=[lb.ready])
            return self._resume_push(pending)
        # The views of the section "Viste visive" (#1061), with [visual_references] only: a
        # section that is not valid stops the issue before any turn. A retry of an
        # implementation that has no PR yet, on the same request, takes the record of its
        # first turn instead, whatever the base and the overlay say now.
        views, kept = None, self.visual_snapshots.get(number, issue['request'])
        if kept is None and cfg.visual_references.enabled:
            try:
                views = declared_views(issue.get('body'))
            except VisualError as exc:
                return self._escalate(number, TEXTS.texts(cfg.language)('visual_invalid',
                                                                        problem=exc),
                                      remove=[lb.ready], cls='configuration')
        # The implementer is chosen at the takeover (ADR 0005, D7, #407) and recorded in the
        # request and in the PR marker: a choice made later does not change it. The
        # constraints of the choice (ADR 0012, section 3.7), the readiness check's included, are
        # those of ``choice.check``, checked again here on the record in effect. The runtime
        # default of the project (ADR 0012, P12-5) comes after the choice for the issue and
        # before the area map.
        key, why, problem, chosen_from = implementer_decision(
            cfg, issue.get('labels') or [], issue['labeled'], issue['admitters'],
            in_effect(records or []), self._runtime_implementer())
        if problem:
            return self._escalate(number, TEXTS.texts(cfg.language)('no_implementer',
                                                                    problem=problem),
                                  remove=[lb.ready], cls='configuration')
        agent = cfg.agent(key)
        if why != 'default':
            self.log(f'  implementer {key} ({why})')
        # ADR 0010, Q10-5 (#1103): work grade of the issue at takeover (label, preflight or
        # default, with section 5.3 exceptions). Incompatible grade labels escalate as
        # ``configuration`` before taking over. The grade assigned to the implementer: ``small``
        # with the source ``quota`` when the quota of its group shifts a ``normal`` issue (ADR
        # 0010, section 5.4, Q10-7).
        grade_decision = self._issue_grade(issue, readiness, implementer=key)
        if grade_decision.conflict:
            return self._escalate(
                number, conflict_text(grade_decision.conflict, pr=False, language=cfg.language),
                remove=[lb.ready], cls='configuration')
        grade_record = agent_record(grade_decision.to_record(), agent)
        if self.ledger is not None:
            # The request as the implementer gets it, at the takeover (#133): not necessarily
            # the text at the time of the label.
            self.ledger.request(number, title=issue['title'], body=issue.get('body') or '',
                                implementer=key, grade=grade_record,
                                labeled=ready_approval(issue['labeled'], lb.ready,
                                                       issue['admitters']),
                                comments=_trusted_comments(issue.get('comments') or [],
                                                           cfg.trusted_users)
                                + issue['accepted']
                                # #1063: the delegated decisions the implementer gets.
                                + [c for c, _ in issue.get('delegated') or ()],
                                story_repo=self._story_root(number, issue['thread']))
        # The attempt (#384), before the first turn: a second active one is refused.
        attempt = self._take_attempt(number)
        self.gh.edit_labels(number, add=[lb.working], remove=[lb.ready])
        # One branch per attempt (#384, ADR 0004 §3.2 (i)): the first keeps that of today, a
        # later one has its own, and never overwrites the branch of the previous attempt.
        name = f'issue-{number}'
        branch = attempt_branch(cfg.branch_prefix, number, attempt['n'] if attempt else 1)
        path = self.ws.new_branch(name, branch)
        # The input the turn runs on (#182), bound before it runs: the commit its branch starts
        # from and the request its prompt gets.
        start = self.ws.head(path)
        key = self._issue_key('implement', start, issue['request'])
        # The reference images of the views (#1061), of the commit the branch of the first turn
        # starts from: kept for the retries before the PR (``visual.Snapshots``), then
        # recorded by the PR, and its fixes read the same index and images.
        visual, recorded = None, None
        if kept is not None or views:
            recorded = kept or visual_record(start, cfg.visual_references, views)
            try:
                visual = (resolve(self.ws.commit_entry, self.ws.commit_blob, recorded),
                          VISUAL_IMPLEMENT)
            except VisualError as exc:
                self.ws.remove(name)
                return self._escalate(number, TEXTS.texts(cfg.language)('visual_invalid',
                                                                        problem=exc),
                                      remove=[lb.working], cls='configuration')
            if kept is not None:
                self.log(f'  the visual reference of the earlier turns of #{number}: base '
                         f'{kept["base"][:12]}')
            elif not self.visual_snapshots.put(number, issue['request'], recorded):
                # Without it a restart would lose the reference of a turn already run, and its
                # retry would read another one from its own base: no turn starts (#1061).
                self.log('  the visual reference cannot be written in state_dir: no turn')
                self.ws.remove(name)
                return self._escalate(number, TEXTS.texts(cfg.language)('visual_unsaved'),
                                      remove=[lb.working],
                                      retry=self._retry_payload('implement', key=key))
        criteria = acceptance_criteria(issue.get('body'))
        # The verified resolution of a unanimous conclave on this issue, if any (#142).
        decision, _, resolution = self._resolution_for(number, issue)
        # #1074: the groups of conditional instructions frozen at the readiness check of this
        # request, or frozen here without one. A selection that cannot be written starts no
        # turn: a restart would lose it, and a retry could get other groups.
        try:
            conditional = self._conditional_instructions(
                number, issue['request'], issue.get('title'), issue.get('body'),
                lambda: issue.get('labels') or [],
                'implement')
        except ConditionalUnsaved:
            self.ws.remove(name)
            return self._escalate(number, TEXTS.texts(cfg.language)('conditional_unsaved'),
                                  remove=[lb.working],
                                  retry=self._retry_payload('implement', key=key))

        def prompt(attempt):
            # #203: the first attempt has no diff yet and gets the whole map; a later one the
            # documents mapped to the diff it left.
            docs = (docs_map_section(self._mapped_entries(path)) if attempt == 0
                    else docs_diff_section(self._mapped_docs(path)))
            return _template('implement', **prompt_values(cfg, conditional), repo=cfg.repo,
                             base_branch=cfg.base_branch,
                             issue_number=number, issue_title=issue['title'],
                             issue_body=issue.get('body') or '', issue_comments=comments,
                             acceptance_criteria=format_criteria(criteria),
                             test_cmd=cfg.test_cmd, language=cfg.language, docs=docs,
                             conclave=resolution,
                             # #1063: the delegated decisions of the assistant.
                             delegated_decisions=self._delegated_section(
                                 issue.get('delegated') or (), 'implement'),
                             # #1068: what the readiness check cites for the implementer.
                             preflight_references=format_preflight_references(
                                 readiness and readiness['record']))
        # The records of the turn that a limit of the GitHub API refuses once it ended, the close
        # of the turn and the verification, kept with the commit for its publication (#1262).
        keeping = self.ledger.keeping(number) if self.ledger is not None else nullcontext([])
        try:
            # With the model and effort of the grade of the issue (ADR 0010, Q10-6).
            with keeping as kept:
                result, failure, used, tested, local = self._write_turn(
                    agent.at_grade(grade_record['grade']), prompt, 'implement', path,
                    f'issue-{number}-implement',
                    where=(number, 'implement'), base_check=True,
                    **({'visual': visual} if visual else {}), grade=grade_record)
        except (AgentError, BudgetRefused) as exc:
            # A turn the budget refused (#411) keeps its input too: the escalation that the
            # supervisor may answer with an extension is bound to it, as a retry is.
            exc.key = key
            raise
        if result['status'] == 'blocked':
            reason = result['blocked_reason']
            if (result.get('prerequisite') or '').strip():
                # A missing prerequisite (#672): a "blocked by", or an escalation the supervisor
                # decides, in place of the block to the operator; failing that, the block.
                handled, why = self._implement_prerequisite(number, result, key, name)
                if handled:
                    return None
                if why:
                    reason = reason.rstrip() + '\n\n' + self._texts()('prereq_stopped', why=why)
            return self._blocked(number, used, reason, remove=[lb.working],
                                 on_pr=False, step='implement', head=start, conclave=decision,
                                 operator_step=result.get('operator_step') or '')
        if isinstance(failure, HostTests):
            # The host's failure (#497): to the operator, no wait for the base branch.
            return self._escalate_host(number, 'implement', failure, remove=[lb.working])
        if isinstance(failure, BaseBroken):
            # The base's failure, not the implementer's (#459): the issue keeps agent:working
            # and starts again once the base branch advances.
            self._wait_base(number, 'implement', failure, head=start)
            self.ws.remove(name)
            return
        if failure:
            return self._escalate(number, failure[0], failure[1], remove=[lb.working],
                                  cls='tests_failed')
        auth = self._git_auth(agent.key, IMPLEMENT)
        commit = self.ws.commit_all(
            path, self._commit_message(agent, result['commit_message'], number), author=auth)
        self._bind_tested(tested, path, commit)
        # Against the merge base with the base as it is now, saved as a commit for the checks
        # before a second attempt and a retry (advisory GHSA-3xpr-v9h8-27jh).
        branch_base = self.ws.branch_base(path, commit)
        protected = self._protected_changes(path, since=branch_base, until=commit)
        if protected:
            return self._escalate_protected(number, protected, remove=[lb.working],
                                            operator_step=result.get('operator_step') or '')
        generated = self._generated(path, start, commit, tested)
        # The PR is prepared before the push, without reading GitHub, and kept with the commit
        # when the push fails twice for a transient error of the remote (#645), or a GitHub
        # error stops its publication (#1160): a retry pushes it again and opens the PR, without
        # a new turn, after a restart too; so are the records of the turn a limit of the GitHub
        # API refused (#1262), written first.
        pending = PendingPush(
            'implement', number, key, name, str(path), commit, branch, agent.key,
            {'conclave': decision, 'checked': [branch_base],
             'operator_step': result.get('operator_step') or '',
             **({'records': kept} if kept else {}),
             'pr': self._pr_request(number, agent, used, result, local, decision, attempt,
                                    generated, chosen_from, visual=recorded, grade=grade_record)},
            replace=True)
        # Nothing produced with a vetoed resolution is published (#142): checked again before
        # a second attempt of the push, and before the push a retry repeats (#645). The check
        # reads GitHub, so the publication is kept already (#1160).
        self._push_step(pending, auth=auth, before=lambda: self._push_vetoed(pending))

    def _implement_prerequisite(self, number, result, key, name):
        """An implementer that stopped as ``blocked`` for a missing ``prerequisite`` (#672):
        ``(handled, why)``. With the number of its issue (``blocked_by``) the dispatcher adds it
        as "blocked by" (``_add_prerequisites``): the issue keeps ``agent:working``, its
        worktree ``name`` is removed, and the implementation starts again once the block is
        closed (``_prerequisite_wait``). Without a number, a ``prerequisite`` escalation the
        supervisor decides in merge mode "auto" (``_supervised``, bound to the input ``key`` of
        the turn), with the agent's reason. ``handled`` False: the agent's block to the
        operator stays, and ``why`` says why no "blocked by" was added ('' when none was
        asked)."""
        lb = self.cfg.labels
        wanted = prerequisite_number(result)
        if wanted:
            added, why = self._add_prerequisites(number, [wanted], 'implement')
            if not added:
                self.log(f'  the prerequisite is not added as "blocked by": {why}')
                return False, why
            self.ws.remove(name)
            return True, ''
        supervised, why = self._supervised(number, PREREQUISITE, 'implement', key=key)
        if not supervised:
            if why:
                self.log(f'  the prerequisite stays with the operator: {why}')
            return False, ''
        t = self._texts()
        self._escalate(number, t('prerequisite_implement', listed=prerequisite_list([result]))
                       + ' ' + t('prerequisite_supervisor', retry=RETRY, escalate=ESCALATE),
                       result.get('blocked_reason') or '', remove=[lb.working],
                       cls=PREREQUISITE, supervised=supervised)
        return True, ''

    def _pr_request(self, number, agent, used, result, local, decision, attempt, generated,
                    chosen_from='', visual=None, grade=None):
        """The PR of the implementation of issue ``number``, with the marker and the text of its
        turn: ``{title, text, meta, attempt}`` (``attempt``: the id of the attempt to bind the PR
        to, or None), all JSON, for ``_publish_pr`` after the push, prepared without reading
        GitHub (#1160): the set of reviewers chosen on the issue joins the marker when the PR
        opens (``_pr_body``). ``chosen_from``: the source of
        the choice of the implementer at the takeover (``implementer_decision``), recorded with
        its scope in the marker for ``devloop status`` (ADR 0012, P12-1). ``visual``: the
        record of the visual reference of the turn (#1061), which the fixes read."""
        cfg = self.cfg
        # The marker keeps the map the reviewer checks until a fix replaces it (#134). Its
        # reviewer is the first of the pool that is not the implementer's agent (#407); with the
        # reviewer rules of P5-5 (#409), the first of another provider and another tuple.
        profile = self._profile(agent.key, 'write', used)
        if cfg.review_policy.provider_quorum:
            # Every model of the implementer, at every grade of its scale (ADR 0010, D-A).
            authors = [profile] + [self._profile(agent.key, 'write', m)
                                   for m in agent.every_model()]
            reviewer = next((k for k in cfg.pool() if not cfg.signs_for_role(k)
                             and foreign(self._profile(k, 'review'), authors)
                             and all(independent(self._profile(k, 'review'), a)
                                     for a in authors)), cfg.reviewer)
        else:
            reviewer = next((k for k in cfg.pool() if not cfg.signs_for_role(k)
                             and not same_agent(cfg.agent(k), agent)), cfg.reviewer)
        meta = {'issue': number, 'implementer': agent.key, 'reviewer': reviewer,
                'profile': profile,
                'acceptance_map': result['acceptance_map'],
                # Informative only (#169): no receipt nor approval depends on it.
                'local_tests': local, **skipped_models(used)}
        if chosen_from:
            # Informative only (ADR 0012, P12-1): no receipt nor approval depends on it.
            meta[CHOICE_FIELD] = choice_record(chosen_from)
        if grade is not None:
            # ADR 0010, §5.5 (Q10-5, #1103): grade assigned to the implementer at takeover.
            meta['grade'] = grade
        if decision is not None:
            meta['conclave'] = decision  # the resolution its prompt had (#142)
        if visual is not None:
            meta[VISUAL_FIELD] = visual  # the base, paths and views of its reference (#1061)
        if attempt is not None:
            meta['attempt'] = attempt_marker(attempt)  # the PR of this attempt (#384)
        # The step on the host the PR declares (#462): its merge holds the auto-pin.
        step = (result.get('host_step') or '').strip()
        if step:
            meta['host_step'] = step
        # The actions of the operator the PR declares (#762): its merge waits for the
        # operator's confirmation.
        operator_step = (result.get('operator_step') or '').strip()
        if operator_step:
            meta['operator_step'] = operator_step
        if generated:
            # Pointed out, not left out (#627): a tracked file may be wanted. Informative only.
            meta.update(generated_record(generated))
        language = cfg.language
        text = (self.runner.header(used) + '\n' + result['pr_body'].strip()
                + (('\n\n' + render_step(step, language)) if step else '')
                + (('\n\n' + render_operator_step(operator_step, language))
                   if operator_step else '')
                + (('\n\n' + render_generated(generated, language)) if generated else '')
                + '\n\n' + render_map(result['acceptance_map'], language)
                + f'\n\nCloses #{number}')
        return {'title': result['pr_title'], 'text': text, 'meta': meta,
                'attempt': attempt['attempt'] if attempt is not None else None}

    def _pr_body(self, number, request):
        """The body of the PR ``request`` (``_pr_request``) of issue ``number``, with its marker.
        The set of reviewers chosen on the issue passes to the PR when it opens (ADR 0012,
        P12-3), read now: its rounds choose their reviewers among it, until a choice on the PR.
        A ``request`` kept with its ``body`` already (before #1160) is opened as it is."""
        if 'body' in request:
            return request['body']
        meta = dict(request['meta'])
        reviewers = self._issue_reviewer_set(number)
        if reviewers is not None:
            meta[REVIEWER_CHOICE_FIELD] = reviewers
        return publishable(request['text'], 'pr', meta)

    def _publish_pr(self, number, name, branch, agent_key, request, found=None):
        """Open the PR ``request`` (``_pr_request``) of the implementation of issue ``number``
        whose branch ``branch`` was just pushed from worktree ``name`` by agent ``agent_key``.
        ``found``: the number of the PR the branch already has open at the commit kept, after
        a GitHub error once it was opened (``_open_pr``, #1160): no second PR, the rest of the
        step only."""
        cfg, lb = self.cfg, self.cfg.labels
        if found is None:
            pr_number, url = self._as(agent_key, IMPLEMENT).create_pr(
                base=cfg.base_branch, head=branch, title=request['title'],
                body=self._pr_body(number, request))
        else:
            pr_number, url = found, f'#{found}'
        # The visual reference of the retries (#1061) is in the marker of the PR from now on.
        if not self.visual_snapshots.drop(number):
            self.log(f'  the visual reference of #{number} is not removed from state_dir')
        attempt = request.get('attempt')
        if attempt is not None:
            try:
                self.ledger.journal.bind_pr(attempt, pr_number)
            except GitHubError as exc:
                # The PR is open: the first turn on it records it (``_turn_attempt``), and so
                # does a new implementation of the issue before resuming the attempt
                # (``_take_attempt``), whatever the state of the PR by then.
                self.log(f'  PR #{pr_number} of attempt {attempt} not recorded: {exc}')
        self.gh.edit_labels(pr_number, add=[lb.review])
        self.gh.edit_labels(number, remove=[lb.working])
        self.ws.remove(name)
        self.log(f'  opened {url}')

    def _current_receipt(self, pr):
        """``(receipt, paths)`` of the snapshot's head (see ``_receipt_and_paths``), or
        ``(None, None)`` (logged) when the head moved since."""
        receipt, paths = self._receipt_and_paths(pr)
        if receipt['head'] != pr.head_sha:
            self.log('  head moved since the snapshot; retrying next tick')
            return None, None
        return receipt, paths

    def _do_ci_failed(self, pr):
        if self._pr_grade_conflict(pr, [self.cfg.labels.review]):
            return
        receipt, paths = self._current_receipt(pr)
        if receipt is None:
            return
        if receipt['level'] > 1 and len(receipt['reviewers']) < receipt['level']:
            return self._escalate_level(pr, receipt)
        details = self.gh.check_details(pr.head_sha)
        # A CI that never ran is no finding of the code, nor a round (#879).
        infrastructure = self._ci_infrastructure(details)
        if infrastructure is not None:
            return self._escalate_ci_infrastructure(pr, infrastructure)
        if self._rerun_unrelated(pr, paths):
            return
        jobs = self._ci_jobs(details)
        # Nor is the artifact service refusing the upload once the steps ran (#1146).
        infrastructure = self._ci_artifact_quota(details, jobs)
        if infrastructure is not None:
            return self._escalate_ci_infrastructure(pr, infrastructure, details)
        # No ci finding without the log of the failed step (#1055): it waits for it.
        if self._ci_log_wait(pr, details, jobs):
            return
        # One head, one round (#352, #359): a failure on the head of a round that asked for
        # changes, or approved, is a ci finding of that round, not a round of its own.
        joined = ci_joins_round(pr)
        voided = bool(joined) and voided_approval(joined)
        round_no = joined[0]['round'] if joined else last_round(pr.reviews) + 1
        earlier = [r for r in pr.reviews if r['round'] < round_no]
        review = ci_failure_review(failed_checks=pr.failed_checks, log_tail='',
                                   previous_open=open_findings(earlier, pr.closures),
                                   round_no=round_no,
                                   max_rounds=self._last_round_allowed(pr.reviews,
                                                                       pr.granted_rounds,
                                                                       pr.fixes, pr.closures),
                                   head_sha=pr.head_sha, language=self.cfg.language)
        # The notes in the project's language (#632).
        t = REVIEW_TEXTS.texts(self.cfg.language)
        notes = []
        if voided:
            notes.append(t('ci_voided', round=round_no))
        elif joined:
            notes.append(t('ci_joined', round=round_no))
        rerun = rerun_of(pr.reruns, pr.head_sha)
        if rerun is not None:
            notes.append(t('ci_rerun', runs=', '.join(str(r) for r in rerun['runs']),
                           modules=', '.join(rerun['modules']) or t('ci_no_modules'),
                           outcome=t('ci_rerun_joined' if joined else 'ci_rerun_round')))
        review['note'] = ' '.join(notes)
        review['receipt'] = receipt
        self._ci_detail(pr, review, jobs)
        if self.ledger is not None:
            # The event of a joined round is a section of that round's register (#325).
            # Its approval voided by the failure leaves a trace in the event (#359).
            self._record_ci(pr, pr.head_sha, summarize_checks(details)[0], details,
                            review['round'], jobs=jobs, voided_approval=voided)
        self.gh.comment(pr.number, render_review(review, dispatcher_header(),
                                                 language=self.cfg.language))
        records = joined + [review]
        if joined and waiting_reviewers(records, self.cfg.conclave):
            # The round still waits for its other reviewers: it is applied after them.
            self.log(f'  CI failure joins round {round_no}, which waits for '
                     + ', '.join(waiting_reviewers(records, self.cfg.conclave)))
            return
        if joined:
            self.log(f'  CI failure joins round {round_no}'
                     + (', voiding its approval' if voided else ''))
        self._apply_round(pr, records, announce=True, reviews=earlier + records)

    def _infrastructure_checks(self, details, jobs=None):
        """The failed checks of ``details`` (``check_details``) as ``{name, conclusion, why,
        job}`` when the CI failed for the infrastructure and not for the code (#879, the
        operator's decision on the issue); None otherwise. Every failed check must be a GitHub
        Actions job with conclusion ``startup_failure``, or one whose data, read with the API,
        establish that it had no runner or ran no step (``infrastructure_reason``): a
        ``cancelled`` job too, only so. A failed check that is not such a job, such as a commit
        status, makes the failure one of the code, as before. With ``jobs`` (``_ci_jobs`` of
        ``details``, in their order) a job whose only failed step the artifact service refused
        counts too (#1146). Raises ``GitHubError`` when the data of a job cannot be read."""
        steps = ([job.get('failed_step') for job in jobs] if jobs is not None
                 else [None] * len(details))
        failed = [(c, s) for c, s in zip(details, steps) if c.get('bucket') == 'fail']
        if not failed:
            return None
        found = []
        for check, step in failed:
            number = job_id(check.get('link')) if check.get('run_id') is not None else None
            job = None
            if number is not None and check.get('conclusion') != 'startup_failure':
                job = self.gh.job_details(number)
            why = infrastructure_reason(check.get('conclusion'), job,
                                        isinstance(step, dict)
                                        and step.get('artifact_quota') is True)
            if why is None:
                return None
            found.append({'name': check.get('name'), 'conclusion': check.get('conclusion'),
                          'why': why, 'job': number})
        return found

    def _ci_artifact_quota(self, details, jobs):
        """The failed checks of ``details`` as ``_ci_infrastructure`` gives them when the CI
        failed for the infrastructure once the steps ran too (#1146): some failed job of
        ``jobs`` (``_ci_jobs`` of ``details``) has a failed step that the artifact service
        refused (``artifact_quota`` of ``_failed_step``, read on its whole log and not on the
        lines shown), and every failed job is either such a job, with that step its only failed
        one, or one of #879. None otherwise: a red test beside it, the phrase in another line or
        step, or a log missing (``_ci_log_wait`` waits for it)."""
        if not any(isinstance(job.get('failed_step'), dict)
                   and job['failed_step'].get('artifact_quota') is True for job in jobs):
            return None
        return self._ci_infrastructure(details, jobs)

    def _ci_infrastructure(self, details, jobs=None):
        """The failed checks of ``details`` when the CI failed for the infrastructure
        (``_infrastructure_checks``, #879, with ``jobs`` #1146 too), as ``{name, conclusion,
        why, annotations}``; None otherwise, and when the data of a job cannot be read: the
        failure is then one of the code, as before. ``annotations``: the annotations of the
        job, ``{unreadable}`` with the reason `gh` gives when they cannot be read, None for a
        check without a job."""
        try:
            found = self._infrastructure_checks(details, jobs)
        except GitHubError as exc:
            self.log(f'  the jobs of the failed CI cannot be read: {exc}; the failure is not '
                     'one of the infrastructure')
            return None
        for entry in found or ():
            number = entry.pop('job')
            if number is None:
                entry['annotations'] = None
                continue
            try:
                entry['annotations'] = self.gh.check_annotations(number)
            except GitHubError as exc:
                self.log(f'  the annotations of the job {entry["name"]} cannot be read: {exc}')
                entry['annotations'] = {'unreadable': self._public_reason(exc)}
        return found

    def _escalate_ci_infrastructure(self, pr, jobs, details=None):
        """Escalate ``pr``, whose head's CI failed for the infrastructure (``jobs``,
        ``_ci_infrastructure``, #879): no ci finding, no round. Class ``ci_infrastructure``,
        non-critical: to the supervisor when the delegation applies (``_supervised``), who may
        only check it again with ``/devloop retry`` or hand it to the operator; otherwise to the
        operator, who may retry it too. The escalation names the failed jobs and why, with the
        text of their annotations when they can be read; it records the head, and the label the
        PR resumes from (``_round_resume``) when its CI runs again (``_ci_resume``) or at a
        retry. When the artifact service refused one of them (#1146) its record has ``cause``
        ``ci_artifact_quota`` and the failed jobs of the head (``details``): that failure, read
        again, is still the same one, and the PR resumes only when the CI runs again."""
        lb = self.cfg.labels
        t = TEXTS.texts(self.cfg.language)
        listed = '\n'.join(t('infra_job', name=job['name'], conclusion=job['conclusion'],
                             why=t(f'infra_{job["why"]}')) for job in jobs)
        redactor = getattr(self.identities, 'redactor', None)
        notes = []
        for job in jobs:
            annotations = job['annotations']
            if isinstance(annotations, dict):
                notes.append(t('infra_unreadable', name=job['name'],
                               reason=annotations['unreadable']))
                continue
            for note in annotations or ():
                text = ' '.join(str(note.get(k) or '') for k in ('title', 'message')).strip()
                if text:
                    notes.append(f'[{job["name"]}] {note.get("level") or "failure"}: '
                                 f'{without_host_details(text, redactor)[:1000]}')
        # The annotations are GitHub's text, not devloop's: in a block of code, as the log of a
        # failed step, so that nothing in them renders as Markdown.
        block = '\n'.join(notes)[-6000:].replace('```', "'''")
        reason = t('infra_text', head=pr.head_sha[:12], jobs=listed) + '\n\n' + (
            t('infra_annotations') + f'\n\n```text\n{block}\n```' if notes
            else t('infra_no_annotations'))
        resume = self._round_resume(pr)
        cause = ({'cause': CI_ARTIFACT_QUOTA, 'jobs': failed_jobs(details or ())}
                 if any(job['why'] == 'artifact_quota' for job in jobs) else {})
        route, why = self._supervised(pr.number, CI_INFRASTRUCTURE, 'review', pr)
        retry = None
        if route is not None:
            route = dict(route, resume=resume, **cause)
        else:
            retry = dict(self._retry_payload('review', pr), resume=resume, **cause)
        self.log(f'  CI of {pr.head_sha[:12]} failed for the infrastructure ('
                 + ', '.join(f'{job["name"]}: {job["why"]}' for job in jobs)
                 + '): no ci finding, no round')
        self._escalate(pr.number, reason, remove=[lb.review, lb.changes, lb.ready_to_merge],
                       cls=CI_INFRASTRUCTURE, supervised=route, why=why, retry=retry)

    def _ci_log_wait(self, pr, details, jobs):
        """Whether the ci finding of ``pr``'s head waits for the log of a failed step (#1055,
        the operator's decision on the issue): some failed GitHub Actions job of ``jobs``
        (``_ci_jobs`` of the checks ``details``, in their order) has a failed step without
        lines, its log empty or not readable, as GitHub gives it while the run still has jobs
        in progress. The finding then does not go to the implementer: the action ends, and the
        next tick reads the logs again, without holding the dispatcher. The wait counts from
        the first read without the log on this head and attempt of the run of such a job (the
        attempt the job ran in, ``_run_attempt``; ``_ci_log_started``, recorded in the journal,
        across the restarts too), also when another job of the same attempt fails later without
        the log, and lasts ``[ci] required_timeout_minutes``; after it the PR escalates
        ``ci_infrastructure`` (``_escalate_ci_log_missing``). A re-run from GitHub, of all the
        failed jobs or of some of them, is a new attempt of the run, with a wait of its own."""
        missing = [(check, job_id(check.get('link')), job['failed_step'])
                   for check, job in zip(details, jobs)
                   if isinstance(job.get('failed_step'), dict)
                   and not job['failed_step'].get('lines')]
        if not missing:
            return False
        now = self.clock()
        since = min(self._ci_log_started(pr, check.get('run_id'), self._run_attempt(check, job),
                                         job, now)
                    for check, job, _ in missing)
        waited, timeout = max(0, int(now - since)), self.cfg.ci.required_timeout_minutes
        names = ', '.join(str(check.get('name')) for check, _, _ in missing)
        if waited < timeout * 60:
            self.log(f'  the log of the failed step of {names} is not available yet: the ci '
                     f'finding waits for it ({waited} s of [ci] required_timeout_minutes = '
                     f'{timeout})')
            return True
        self._escalate_ci_log_missing(pr, details, missing, timeout)
        return True

    def _run_attempt(self, check, job):
        """The attempt of the run of ``check`` that its failed job ``job`` ran in (#1055), as
        ``job_details`` reads it: GitHub numbers the attempts of a run from 1, and a re-run, of
        all its failed jobs or of some of them, is a new attempt, whose jobs are new ones. None
        when it cannot be read (``_ci_log_started``)."""
        try:
            attempt = self.gh.job_details(job).get('run_attempt')
        except (GitHubError, AttributeError) as exc:
            self.log(f'  the attempt of run {check.get("run_id")} of the job '
                     f'{check.get("name")} cannot be read: {exc}')
            return None
        return attempt if isinstance(attempt, int) and attempt >= 1 else None

    def _ci_log_started(self, pr, run, attempt, job, now):
        """Since when the ci finding of ``pr``'s head waits for the log of the failed job
        ``job`` of attempt ``attempt`` of run ``run`` (#1055): the ``ci_log_wait`` of the
        journal, written at the first read without the log of this attempt (``now``,
        ``TurnJournal.record_ci_log_wait``). An attempt that cannot be read (None) counts as
        the wait already recorded for the job, else as the latest one of the run, else as a
        provisional wait of the job, which becomes that of its attempt, with its ``since``, once
        the attempt is read (``pick_ci_log_wait``): a read that fails, and the one that succeeds
        after it, do not start the wait again. In memory only, logged, without a journal that
        records it."""
        journal = getattr(self.ledger, 'journal', None)
        if journal is not None:
            try:
                found = journal.record_ci_log_wait(self.cfg.repo, pr.number, pr.head_sha, run,
                                                   attempt, now, job=job)
                return float(found.get('since') or now)
            except (JournalError, TypeError, ValueError) as exc:
                self.log(f'  the wait for the log of run {run} is not recorded in the journal, '
                         f'only in memory: {exc}')
        waits = self._ci_log_since.setdefault((pr.number, pr.head_sha, run), [])
        found, new = pick_ci_log_wait(waits, attempt, job, now)
        if new is not None:
            waits.append(new)
            found = new
        return float(found.get('since') or now)

    def _escalate_ci_log_missing(self, pr, details, missing, timeout):
        """Escalate ``pr``, whose failed jobs ``missing`` (``(check, job, failed_step)``) still
        have no log of their failed step after ``timeout`` minutes (#1055, ``_ci_log_wait``):
        no ci finding, no round. A technical failure of the CI, class ``ci_infrastructure``
        (the operator's decision on the issue), routed as ``_escalate_ci_infrastructure`` does:
        to the supervisor when the delegation applies, otherwise to the operator, with the
        retry and the other technical unblocks of that class. Its record has ``cause``
        ``ci_log_missing`` and the failed jobs of the head (``jobs``): the PR resumes by itself
        only when the CI of the head runs again (``_ci_resumable``), not while it stays the
        failure without the log."""
        lb = self.cfg.labels
        t = TEXTS.texts(self.cfg.language)
        listed = []
        for check, _, step in missing:
            if 'unreadable' in step:
                reason = ' '.join(str(step['unreadable']).split()).replace('`', "'")
                why = t('log_missing_unreadable', reason=reason)
            else:
                why = t('log_missing_empty')
            listed.append(t('log_missing_job', name=check.get('name'), why=why))
        reason = t('log_missing_text', head=pr.head_sha[:12], minutes=timeout,
                   jobs='\n'.join(listed))
        cause = {'cause': CI_LOG_MISSING, 'jobs': failed_jobs(details)}
        resume = self._round_resume(pr)
        route, why = self._supervised(pr.number, CI_INFRASTRUCTURE, 'review', pr)
        retry = None
        if route is not None:
            route = dict(route, resume=resume, **cause)
        else:
            retry = dict(self._retry_payload('review', pr), resume=resume, **cause)
        self.log(f'  the log of the failed step of '
                 + ', '.join(str(check.get('name')) for check, _, _ in missing)
                 + f' is still not available after [ci] required_timeout_minutes = {timeout}: '
                 'no ci finding, escalated ci_infrastructure')
        self._escalate(pr.number, reason, remove=[lb.review, lb.changes, lb.ready_to_merge],
                       cls=CI_INFRASTRUCTURE, supervised=route, why=why, retry=retry)

    def _ci_resumable(self, head, comments, operator):
        """``(escalation, state, comment)`` when the PR of ``comments``, in
        ``agent:needs-supervisor`` or, with ``operator``, in ``agent:needs-operator``, waits
        there only for a ``ci_infrastructure`` escalation (#879) of its head ``head`` that the
        dispatcher routed there, not yet concluded, and the CI of that head runs again:
        ``state`` is ``pending`` or ``pass``, or ``fail`` no longer for the infrastructure (for
        a ``cause`` of the logs, ``ci_log_missing`` or ``ci_artifact_quota``, with other failed
        jobs than those it records); ``comment`` is the comment of the escalation. None
        otherwise: another escalation, one
        the supervisor handed to the operator, one that already resumed the PR (its record has
        ``resumed``: the label is no longer its own, but one put back since, by hand or by
        another escalation), one the PR moved on from (``_moved_since``: a ``/devloop retry``
        applied, for one, which already gave the PR back its label), a head moved since, a CI
        that is still the failure of the escalation, or checks that cannot be read."""
        found = self._ci_escalation(head, comments, operator)
        if found is None:
            return None
        position, record = found
        comment = comments[position]
        try:
            details = self.gh.check_details(head)
            state = summarize_checks(details)[0]
            if record.get('cause') in (CI_LOG_MISSING, CI_ARTIFACT_QUOTA):
                # The failure without the log (#1055) is still a failure of the code, and the
                # one of the artifact quota (#1146) is read only from the logs: the CI runs
                # again only with other failed jobs, such as those of a re-run.
                if state == 'fail' and failed_jobs(details) == record.get('jobs'):
                    return None
                return record, state, comment
            if state == 'fail' and self._infrastructure_checks(details) is None:
                return record, state, comment
        except GitHubError as exc:
            self.log(f'  the CI of {head[:12]} cannot be read: {exc}')
            return None
        return (record, state, comment) if state in ('pending', 'pass') else None

    def _ci_escalation(self, head, comments, operator):
        """``(position, record)`` of the ``ci_infrastructure`` escalation (#879) of the head
        ``head`` that the PR of ``comments`` still waits on, in ``agent:needs-supervisor`` or,
        with ``operator``, in ``agent:needs-operator``: the latest one the dispatcher routed
        there, not resumed nor moved on from (``_moved_since``). None otherwise. Only a read of
        ``comments``: nothing of GitHub is read again."""
        if operator:
            position, anchor = self._operator_anchor(comments)
            record = anchor['record'] if anchor['kind'] == 'notice' else {}
        else:
            escalations = self._dispatcher_records(comments, 'notice', 'escalation')
            position, record = escalations[-1] if escalations else (-1, {})
        key = record.get('key')
        if (record.get('event') != 'escalation' or record.get('class') != CI_INFRASTRUCTURE
                or record.get('to') != ('operator' if operator else 'supervisor')
                or 'resumed' in record
                or not isinstance(key, dict) or key.get('head') != head
                or self._moved_since(comments, position)):
            return None
        return position, record

    def _ci_block(self, head, comments, operator):
        """The cause of the ``ci_infrastructure`` escalation of ``head`` the PR still waits on
        (#1156, ``_ci_escalation``), for the saturation of the queue
        (``queuenotice.saturation``): its ``cause`` (``ci_artifact_quota``, ``ci_log_missing``),
        ``ci_infrastructure`` for one of #879 without a cause; '' without one."""
        found = self._ci_escalation(head, comments, operator)
        if found is None:
            return ''
        cause = found[1].get('cause')
        return cause if cause in (CI_ARTIFACT_QUOTA, CI_LOG_MISSING) else CI_INFRASTRUCTURE

    def _moved_since(self, comments, position):
        """Whether the item of ``comments`` moved on after the comment at ``position``, as
        ``_operator_anchor`` reads it: a command the dispatcher applied (a ``supervision``
        record applied, accepted, decided or granted, not ``trace_only``), or a review, fix or
        sync record. An escalation it moved on from is concluded: a label put back since is not
        its own (#879)."""
        if any(p > position and r.get('outcome') in ('applied', 'accepted', 'decided', 'granted')
               and r.get('trace_only') is not True
               for p, r in self._dispatcher_records(comments, 'supervision')):
            return True
        return any(
            any(read_marker(comment.get('body', ''), kind) is not None
                for kind in ('review', 'fix', 'sync'))
            and self._writes_records((comment.get('author') or {}).get('login'))
            for comment in comments[position + 1:])

    def _ci_resume(self, number, fresh, comments, operator):
        """Give PR ``number`` back the label of its ``ci_infrastructure`` escalation (#879) when
        the CI of the same head runs again (``_ci_resumable``), read now (``fresh``, its
        ``comments``): no round granted, no command needed. Whether it did. The comment of the
        escalation is edited first: its text says that the PR resumed, and its record carries
        ``resumed``, the state of the CI, which concludes it, so that a label put back later on
        the same head is never taken for its own and removed. A label that cannot be removed
        after it fails the step, which escalates the PR."""
        lb = self.cfg.labels
        head = fresh.get('headRefOid') or ''
        found = self._ci_resumable(head, comments, operator)
        if found is None:
            return False
        record, state, escalation = found
        resume = record.get('resume')
        resume = resume if resume in (lb.review, lb.changes) else lb.review
        t = TEXTS.texts(self.cfg.language)
        section = (f'## {t("infra_resumed_title")}\n\n'
                   + t('infra_resumed', head=head[:12], state=state, label=resume))
        body = escalation.get('body') or ''
        self.gh.edit_comment(escalation['id'], with_record(
            body, 'notice', dict(record, resumed=state),
            text=split_markers(body)[0].rstrip() + '\n\n' + section + '\n'))
        self.gh.comment(number, publishable(dispatcher_header() + '\n' + section))
        self.gh.edit_labels(number, add=[resume],
                            remove=[lb.needs_supervisor] + ([lb.needs_operator] if operator
                                                            else []))
        self.log(f'  CI of {head[:12]} running again ({state}): back to {resume}')
        return True

    def _ci_detail(self, pr, review, jobs):
        """The detail of the ci finding of ``review``, the record of the CI failure of ``pr``,
        complete but for it: the lines of the failed step of each failed job of ``jobs`` (#873),
        within the room the rest of the record leaves in the comment (``marker_room``: its
        receipt, title, summary and earlier findings), at most ``CI_DETAIL_BUDGET``. Without a
        job to read, such as a commit status, the tail of the failed runs, as before."""
        finding = review['blocking_findings'][0]
        finding['detail'] = ''
        if any(isinstance(job.get('failed_step'), dict) for job in jobs):
            room = marker_room(dispatcher_header(), 'review', review,
                               language=self.cfg.language)
            detail = ci_failure_detail(jobs, self.cfg.language,
                                       budget=max(0, min(CI_DETAIL_BUDGET, room)))
        else:
            detail = '\n'.join(self._failed_log(run) for run in pr.failed_runs[:2])
        finding['detail'] = (detail.strip()
                             or REVIEW_TEXTS.texts(self.cfg.language)('ci_no_log'))

    def _failed_log(self, run):
        """The tail of the failed log of run ``run`` for the CI finding. When `gh` cannot read
        it the run.log has the reason (#545), and the finding too, without the details of the
        host (#873)."""
        try:
            return self._redact_step_log(self.gh.failed_log(run))
        except LogUnreadable as exc:
            self.log(f'  the failed log of run {run} cannot be read: {exc}')
            return REVIEW_TEXTS.texts(self.cfg.language)(
                'ci_run_unreadable', run=run, reason=self._public_reason(exc))

    def _public_reason(self, exc):
        """The message of ``exc``, an error of `gh`, fit for GitHub (#873): without the details
        of the host, the names of the parameters in place of those the redactor knows (#583)."""
        return without_host_details(str(exc), getattr(self.identities, 'redactor', None))

    def _redact_step_log(self, log):
        """A log of a CI run without the details of the hosts, before ``failed_step_lines``
        enforces its character limit: without the colour codes, which would hide a path just
        after one, then ``$GITHUB_WORKSPACE`` in place of the workspace of the runner, which may
        be another host (#1199, ``without_runner_workspace``), then the names of the parameters
        in place of the values of the dispatcher's host, when a redactor is configured (#583,
        #1109)."""
        log = without_runner_workspace(without_colour_codes(log))
        redactor = getattr(self.identities, 'redactor', None)
        if redactor is None or not log:
            return log
        return redactor.redact_text(log)

    def _step_record(self, log):
        """The failed step whose log is ``log`` as ``_failed_step`` gives it: ``{lines}``, the
        lines shown of it (``failed_step_lines``), and ``artifact_quota`` when its whole log,
        not only those lines, is the refusal of the artifact service (#1146,
        ``artifact_quota_hit``): an error of the step that the limits leave out still counts."""
        log = self._redact_step_log(log)
        step = {'lines': failed_step_lines(log)}
        if step['lines'] and artifact_quota_hit(step_log_lines(log)):
            step['artifact_quota'] = True
        return step

    def _failed_step_rest(self, check, job):
        """Fallback for ``_failed_step`` (#1109): when ``job`` is a completed failed job, read
        its plain-text log via REST and extract the failed step using ``job_details``. Returns
        ``(step, error)``: ``step`` is the step extracted (``_step_record``, its lines possibly
        empty), ``error`` is the ``GitHubError`` if reading metadata or the REST log failed
        (None otherwise)."""
        try:
            details = self.gh.job_details(job)
        except GitHubError as exc:
            self.log(f'  the metadata of job {job} cannot be read for the REST log '
                     f'(job {check.get("name")}): {exc}')
            return {'lines': []}, exc
        if (not isinstance(details, dict) or details.get('status') != 'completed'
                or details.get('conclusion') not in FAILED_CONCLUSIONS):
            return {'lines': []}, None
        try:
            rest_log = self.gh.job_rest_log(job)
        except GitHubError as exc:
            self.log(f'  the REST log of job {job} cannot be read (job '
                     f'{check.get("name")}): {exc}')
            return {'lines': []}, exc
        step = self._step_record(extract_failed_step_log(rest_log, details))
        if step['lines']:
            self.log(f'  the failed step of job {check.get("name")} (job {job}) was read via '
                     'the REST job log')
        return step, None

    def _failed_step(self, check, job):
        """The failed step of the failed job ``job`` of ``check`` (#873), as ``{lines}``, its
        last lines (``failed_step_lines``), with ``artifact_quota`` when its whole log is the
        refusal of the artifact service (#1146, ``_step_record``), or ``{unreadable}``, the
        reason `gh` gives without the details of the host; the run.log has the whole reason.
        When the primary read
        (``gh run view --job --log-failed``) fails or returns no lines for a completed failed
        job, falls back to the single-job REST log endpoint using ``job_details`` (#1109)."""
        primary_error = None
        try:
            log = self.gh.failed_log(check['run_id'], max_lines=None, job_id=job)
        except GitHubError as exc:
            self.log(f'  the failed log of run {check["run_id"]} cannot be read (job '
                     f'{check.get("name")}): {exc}')
            primary_error = exc
        else:
            step = self._step_record(log)
            if step['lines']:
                return step
        rest_step, rest_error = self._failed_step_rest(check, job)
        if rest_step['lines']:
            return rest_step
        if primary_error is not None and rest_error is not None:
            return {'unreadable': f'{self._public_reason(primary_error)}; '
                                  f'{self._public_reason(rest_error)}'}
        if primary_error is not None:
            return {'unreadable': self._public_reason(primary_error)}
        if rest_error is not None:
            return {'unreadable': self._public_reason(rest_error)}
        return {'lines': []}

    def _cited_logs(self, requests):
        """The section of a requested fix's prompt with the logs of the GitHub Actions runs and
        jobs its ``requests`` cite (#880, ``format_cited_logs``): the turn has no network. The
        error lines of their failed jobs, with the limit of the ``ci`` finding
        (``CI.failed_log``), for at most ``MAX_CITED_LOGS`` of them; a run or a job of another
        repository is ignored, and so is any beyond that limit, each with a warning in the
        run.log and in the prompt."""
        cited, foreign = cited_runs(requests, self.cfg.repo)
        for url in foreign:
            self.log(f'  {FIX_COMMAND} cites {url}, not of {self.cfg.repo}: its log is ignored')
        left_out = cited[MAX_CITED_LOGS:]
        if left_out:
            self.log(f'  {FIX_COMMAND} cites {len(cited)} runs or jobs: only the first '
                     f'{MAX_CITED_LOGS} logs are read')
        logs = []
        for run, job in cited[:MAX_CITED_LOGS]:
            try:
                log = self.gh.failed_log(run, job_id=job)
            except LogUnreadable as exc:
                # Why `gh` could not read it stays in the run.log, as for the CI finding (#545).
                self.log(f'  the failed log of run {run}' + (f', job {job},' if job else '')
                         + f' cited by {FIX_COMMAND} cannot be read: {exc}')
                log = None
            logs.append({'run': run, 'job': job, 'log': log})
        return format_cited_logs(logs, foreign, left_out)

    def _rerun_unrelated(self, pr, paths):
        """Re-run once the failed jobs of the head's CI when its failure does not concern the
        PR (#200); whether it did. Only at the first failure of a head (``rerun`` marker), with
        ``ci_rerun_unrelated``, when every failed check is a GitHub Actions job whose own log
        names the failed test modules (``failed_modules``) and none of them is pertinent to
        ``paths``,
        the PR's diff, as ``local_tests = "changed"`` would select them (``select_modules``).
        A re-run that GitHub refuses, such as a 403 without ``actions: write``, is logged and
        the failure is a round, as before. It needs the format of the CI logs and the selection
        of the project (``[tests]``, ADR 0006, R5), without which the configuration turns
        ``ci_rerun_unrelated`` off."""
        tests = self.cfg.tests
        if (not self.cfg.ci_rerun_unrelated or tests.ci_log_format != RUN_TESTS_LOG
                or not tests.selection or rerun_of(pr.reruns, pr.head_sha) is not None):
            return False
        details = self.gh.check_details(pr.head_sha)
        failed = [c for c in details if c.get('bucket') == 'fail']
        runs = sorted({c.get('run_id') for c in failed}, key=str)
        if not failed or None in runs:
            self.log('  CI rerun: ' + ('no failed check read again' if not failed else
                                       'not every failed check is a GitHub Actions run')
                     + '; CI round')
            return False
        # Each failed job on its own: a run whose suite fails only in modules not pertinent to
        # the PR may hold another failed job, such as a benchmark, that names none.
        modules = set()
        for check in failed:
            job = job_id(check.get('link'))
            try:
                log = (None if job is None
                       else self.gh.failed_log(check['run_id'], max_lines=None, job_id=job))
            except LogUnreadable as exc:
                # Why `gh` could not read it stays in the run.log (#545).
                self.log(f'  CI rerun: the log of the failed job {check.get("name")} (run '
                         f'{check["run_id"]}) cannot be read: {exc}; CI round')
                return False
            # A re-run would meet the same quota of the artifacts (#1146): every line of the
            # log, without the prefixes of `gh`.
            if artifact_quota_refused(step_log_lines(log)):
                self.log(f'  CI rerun: the failed job {check.get("name")} (run '
                         f'{check["run_id"]}) hit the artifact storage quota; no re-run')
                return False
            found = None if job is None else failed_modules(log)
            if found is None:
                self.log(f'  CI rerun: the log of the failed job {check.get("name")} (run '
                         f'{check["run_id"]}) does not tell which test modules failed; CI round')
                return False
            modules.update(found)
        modules = sorted(modules)
        pertinent = select_modules(paths, modules, self.cfg.tests)
        if pertinent:
            self.log(f'  CI rerun: failed modules pertinent to the PR: {", ".join(pertinent)}; '
                     'CI round')
            return False
        try:
            rerunner = self._as(DISPATCHER, RERUN)
            for run in runs:
                rerunner.rerun_failed_jobs(run)
        except GitHubError as exc:
            self.log(f'  CI rerun refused, the failure is a round as before (the dispatcher\'s '
                     f'app needs actions: write): {exc}')
            return False
        record = {'head': pr.head_sha, 'runs': runs, 'modules': modules,
                  'checks': sorted(c['link'] for c in failed)}
        t = TEXTS.texts(self.cfg.language)
        self.gh.comment(pr.number, publishable(
            dispatcher_header() + f'\n## {t("rerun_title")}\n\n'
            + t('rerun_text', head=pr.head_sha[:12], modules=', '.join(f'`{m}`' for m in modules),
                runs=', '.join(str(r) for r in runs)), 'rerun', record))
        self._ledger_event(pr.number, 'ci_rerun', head=pr.head_sha, runs=runs, modules=modules)
        self.log(f'  CI rerun of {", ".join(str(r) for r in runs)}: failed modules not '
                 f'pertinent to the PR ({", ".join(modules)})')
        return True

    def _ci_jobs(self, details):
        """The checks ``details`` (``check_details``) as the summary of the CI shows them
        (#300): ``{name, outcome, bucket, duration_s}``, and for a completed GitHub Actions job
        ``tests``, the final lines of ``scripts/run-tests.py`` its log holds
        (``suite_summary``, None when it holds none), or ``log: unavailable`` when the log
        could not be read: that only leaves the summary out, it never stops the action. Without
        the format of the CI logs (``[tests] ci_log_format``, ADR 0006, R5) no whole log is
        read: each job has its outcome and duration only. A failed GitHub Actions job has
        ``failed_step`` too, whatever the format (#873, ``_failed_step``): the last lines of its
        failed step, or why they could not be read."""
        jobs = []
        readable = self.cfg.tests.ci_log_format == RUN_TESTS_LOG
        for check in details:
            job = {'name': check.get('name'), 'outcome': check.get('conclusion')
                   or check.get('bucket'), 'bucket': check.get('bucket'),
                   'duration_s': check.get('duration_s')}
            number = job_id(check.get('link')) if check.get('run_id') is not None else None
            if number is not None and check.get('bucket') == 'fail':
                job['failed_step'] = self._failed_step(check, number)
            if readable and number is not None and check.get('bucket') != 'pending':
                try:
                    log = self.gh.job_log(number)
                except GitHubError as exc:
                    self.log(f'  log of the job {check.get("name")} not readable: {exc}')
                    log = None
                if log:
                    job['tests'] = suite_summary(log)
                else:
                    job['log'] = 'unavailable'
            jobs.append(job)
        return jobs

    def _ci_summary(self, pr):
        """``(section, jobs)``: the summary of the CI of ``pr``'s head for the review and fix
        prompts (#300, ``format_ci_summary``) and its jobs (``_ci_jobs``, None when the checks
        could not be read). The checks of the snapshot when it read them."""
        try:
            details = (pr.check_details if pr.check_details is not None
                       else self.gh.check_details(pr.head_sha))
        except GitHubError as exc:
            self.log(f'  checks of {pr.head_sha[:12]} not readable for the CI summary: {exc}')
            return format_ci_summary(pr.head_sha, pr.checks, None), None
        jobs = self._ci_jobs(details)
        conflict = self.cfg.base_branch if pr.merge_state == 'conflict' else None
        return format_ci_summary(pr.head_sha, summarize_checks(details)[0], jobs,
                                 conflict_base=conflict), jobs

    def _last_round_allowed(self, reviews, granted=0, fixes=(), closures=()):
        """The number of the last round ``max_review_rounds`` allows, given the waived rounds
        among ``reviews`` (with the PR's ``fixes`` and finding ``closures``, #536) and the
        rounds the supervisor ``granted`` (#405): what records and prompts show as the limit."""
        return (self.cfg.max_review_rounds + granted
                + len(waived_rounds(reviews, **waiver(self.cfg, fixes, closures))))

    def _open_round(self, pr, records):
        """Whether the round ``records`` is still open for this head: an agent round of the
        same head, not answered by a fix nor voided by a rereview request, still waiting for a
        reviewer (not one a ``needs_operator`` suspended, with the conclave, #141). Whether a
        new review joins it depends on the receipt (``_do_review``)."""
        return (bool(records) and records[0]['source'] == 'agent'
                and records[0]['head_sha'] == pr.head_sha and not pr.rereview
                and not any(f['round'] == records[0]['round'] for f in pr.fixes)
                and bool(waiting_reviewers(records, self.cfg.conclave)))

    def _do_review(self, pr):
        """One review by one reviewer: each review call is an action of its own. The first
        reviewer of a round opens it; the next ones, on later actions, join it while it reviews
        the same head under the same receipt. The round is applied once every required reviewer
        has reviewed; a review already recorded in it is never run again.

        With ``max_parallel_actions`` above 1 (#176) the action runs at once every reviewer the
        round still waits for, each in its own copy of the worktree and on the same prompt, and
        records each verdict as before. A reviewer that fails leaves the others' verdicts
        recorded, and the round waits only for it; its failure ends the action as before. A
        fallback model must also be distinct from the profiles the other reviewers of the
        action have reserved.

        With ``review_policy.second_reviewer`` other than ``parallel`` (#521), as the receipt of a
        round with two reviewers records it: ``sequential`` runs the first reviewer of the
        receipt alone, and the others only once it approved; ``parallel_cancel`` runs them
        together, and a verdict of the first that does not approve stops the turns of the others
        (``TurnCancelled``: closed ``cancelled``, never a failure). Either way a round whose first
        reviewer does not approve is closed with its verdict (``closed_by_first``), and the
        failure of a reviewer it no longer waits for does not escalate.

        When only the base changed since the round's reviews (#160), the round continues if no
        commit of the base branch in between reached the PR's files, and the review records the
        check (``bases``). Otherwise the round restarts, and the new one records which round it
        replaces (``restarts``): that round does not count against ``max_review_rounds``.

        A new round on a head that a clean sync moved from the approved one (#235,
        ``PullRequest.resync``), or on the approved head after the base touching the PR revoked
        its approval (#252), records ``resync`` and does not count either. A round replacing one
        of these only because the base advanced records ``resync`` again (#458,
        ``carried_resync``), so that it does not count under the same condition."""
        cfg = self.cfg
        if self._pr_grade_conflict(pr, [cfg.labels.review]):
            return
        receipt, paths = self._current_receipt(pr)
        if receipt is None:
            return
        if receipt['level'] == ZERO_LEVEL:
            return self._promote_zero(pr, receipt)
        latest = current_round(pr.reviews)
        # A receipt without enough reviewers never joins the open round: ``reviewers`` binds,
        # and the round was opened with enough. The new round checks the sufficiency below,
        # with the choice in effect now (ADR 0012, P12-3): the set of the old round may name a
        # reviewer no longer admitted.
        bases = self._base_checks(latest, receipt, paths) if self._open_round(pr, latest) else None
        if bases and any(c['outcome'] == 'conflict' for c in bases):
            # Neither continued nor restarted: the sync merges the base and changes the head,
            # once GitHub reports the conflict too.
            self.log('  the PR conflicts with the new base; no review until the sync')
            return
        joins = bases is not None and all(c['outcome'] == 'disjoint' for c in bases)
        restarts = resync = requested = None
        waive = waiver(cfg, pr.fixes, pr.closures)
        if joins:
            round_no, done, comments = latest[0]['round'], latest, pr.round_comments
            notes = pr.round_supervisor_notes
            counted = counted_rounds(pr.reviews, **waive)
        else:
            round_no, done, comments = last_round(pr.reviews) + 1, [], pr.operator_comments
            notes = pr.supervisor_notes
            counted = counted_rounds(pr.reviews, **waive) + 1
            # A new round chooses its reviewers again (#409): one whose chain is remembered
            # unavailable gives its place to the next valid one of the pool.
            receipt = self._fresh_receipt(pr, receipt)
            if len(receipt['reviewers']) < receipt['level']:
                # The set of reviewers chosen for the PR is no longer enough (ADR 0012,
                # P12-3): the check at the use, with the outcome of before.
                return self._escalate_level(pr, receipt, fresh=True)
            if bases:
                # Abandoned only because the base advanced: the round does not count.
                restarts = {'round': latest[0]['round'], 'bases': bases}
                if latest[0]['round'] not in waived_rounds(pr.reviews, **waive):
                    counted -= 1  # it counted until now; replaced, it does not
                self.log(f'  round {latest[0]["round"]} restarts: the base touched the PR')
                # The round it replaces reviewed a resync or a revocation for the base (#458):
                # this one reviews the same change, records the same resync and does not count
                # under the same condition (only if it approves, after a sync with conflicts).
                resync = carried_resync(pr.reviews, latest)
                if resync:
                    counted -= 1
                    self.log(f'  it keeps the resync after round {resync["round"]}: this round '
                             'does not count'
                             + (' if it approves' if resync['reason'] == RESYNC_CONFLICTS
                                else ''))
            elif pr.resync and not pr.rereview:
                # Only a clean sync moved the approved head (#235), or only the base touching
                # the PR revoked its approval (#252): this round does not count. After a sync
                # with conflicts the implementer resolved (#458) it starts also beyond the
                # limit, and counts only if it does not approve.
                resync = pr.resync
                counted -= 1
                why = ('approval was revoked because the base touched the PR'
                       if resync['reason'] == BASE_CHANGED
                       else 'head was synced with the base, with conflicts resolved'
                       if resync['reason'] == RESYNC_CONFLICTS
                       else 'head was synced with the base')
                self.log(f'  the {why} after round {resync["round"]}: this round does not count'
                         + (' if it approves' if resync['reason'] == RESYNC_CONFLICTS else ''))
            if not resync:
                # The review of a correction a trusted user asked with /devloop fix on a head
                # the quorum approved (#536), within max_requested_fix_rounds: this round does
                # not count, as its records will say (``requested_rounds``). One that replaces
                # such a round because the base advanced does not count either.
                requested = next_requested(
                    pr.reviews, **waive, replacing=latest[0]['round'] if bases else None)
                if requested:
                    counted -= 1
                    self.log('  a correction asked with /devloop fix by '
                             + ', '.join(requested) + ' on an approved head: this round does '
                             'not count')
        # The limit of this PR: max_review_rounds plus the rounds the supervisor granted (#405).
        limit = cfg.max_review_rounds + pr.granted_rounds
        if counted > limit:
            return self._do_round_limit(pr)
        max_rounds = limit + round_no - counted
        if not joins:
            # The integrity check of the diff (#820), before any reviewer of a new round: it
            # closes the integrity findings the head no longer has, and new hits are a round of
            # their own, which sends the PR to the fix as a CI failure does.
            record = self._integrity_check(pr, receipt, round_no, max_rounds,
                                           'pending' if pr.ci_wait else pr.checks)
            if record is not None:
                self._apply_round(pr, [record], announce=True, reviews=pr.reviews + [record])
                return
        # The findings-only reviewer (ADR 0005, D8, #416): the one the round recorded when it
        # joins one, else the one a new round chooses now. It is never a required reviewer: the
        # receipt names it apart (``findings``), outside the fields an approval must match.
        findings = (findings_reviewers(latest) if joins
                    else self._findings_reviewers(pr, receipt))
        findings = [key for key in findings if key in cfg.agents and not cfg.signs_for_role(key)]
        if findings:
            receipt = dict(receipt, findings=findings)
        reviewed = {owner_of(r) for r in done}
        waited = [key for key in receipt['reviewers'] + findings if key not in reviewed]
        # The mode of the second reviewer of a round with two (#521), as its receipt records
        # it: none in ``parallel``, the default.
        mode = receipt.get('second_reviewer')
        first = receipt['reviewers'][0] if mode else None
        if mode == SEQUENTIAL and first in waited:
            # Only the first of the pair: the others start on the same head once it approved.
            keys = [first]
        else:
            # One reviewer per action, or with parallel actions (#176) every one the round
            # waits for, each in a thread of its own.
            keys = waited if cfg.max_parallel_actions > 1 else waited[:1]
        # With ``parallel_cancel`` (#521) the first reviewer's verdict that does not approve
        # stops the turns of the others running alongside it.
        stop = (threading.Event() if mode == PARALLEL_CANCEL and first in keys and len(keys) > 1
                else None)
        issue, _ = self._issue_context(pr.issue)
        name = f'pr-{pr.number}'
        path = self.ws.existing_branch(name, pr.head_ref)
        if self.ws.head(path) != pr.head_sha:
            self.log('  head moved since the snapshot; retrying next tick')
            return
        # #1075: the groups of conditional instructions of the issue and those the PR added.
        selection = self._pr_conditional(pr, issue, path, 'review', [cfg.labels.review])
        if selection is None:
            return
        # #1076: an item of the review for each active group, and the verifiable rules of the
        # documents of each, read on the base branch, that a blocking finding of it cites.
        conditional, groups = conditional_fragments(selection), active_conditional(selection)
        group_rules = self._group_rules(selection) if groups else None
        # The tests the integrity check took as renamed in place (#857): each review record of
        # the round names them, so that a reviewer can look at them.
        renamed = self._integrity_renames(receipt)
        # Within the window of a just pushed head (#263) the review starts as if its CI were
        # pending (#271): the reviewer is told so, and no full suite runs locally in its place.
        ci = 'pending' if pr.ci_wait else pr.checks
        if not joins and cfg.local_tests != 'full' and ci == 'none':
            # The first reviewer of a round runs it; the next ones review the same head.
            if not self._full_suite_without_ci(pr, path, name):
                return
        # Each reviewer of a round judges the head on its own: earlier rounds only.
        earlier = [r for r in pr.reviews if r['round'] < round_no]
        previous_open = open_findings(earlier, pr.closures)
        # The owners of open findings the set of reviewers chosen for the PR left out (ADR 0012,
        # P12-3, D10 (a)): the reviewers of the round close their findings together.
        excluded = excluded_owners(receipt, previous_open)
        # The criteria of the issue text read now, and the latest map of the PR (#134).
        criteria = acceptance_criteria(issue.get('body'))
        acceptance_map = latest_map(pr.meta, pr.fixes)
        # The jobs of the head's CI, their durations and test summaries (#300).
        ci_summary, ci_jobs = self._ci_summary(pr)
        # The verified resolution of a unanimous conclave on the issue or the PR (#142).
        decision, _, resolution = self._resolution_for(pr.issue, issue, pr, pr.head_sha)
        # Blind to the author (#389): no implementer key, no attribution header, no marker. The
        # key stays in the PR's marker and in the ledger, for the selection of the reviewers.
        prompt = _template('review', **prompt_values(cfg, conditional, groups), repo=cfg.repo,
                           base_branch=cfg.base_branch,
                           pr_number=pr.number, round=round_no, max_rounds=max_rounds,
                           ci=ci, ci_summary=ci_summary, test_cmd=cfg.test_cmd,
                           issue_number=pr.issue, issue_title=issue['title'],
                           issue_body=without_attribution(issue.get('body')),
                           operator_decisions=format_operator_decisions(issue['decisions']),
                           # The decisions of the ADRs the issue cites, read on the base branch,
                           # never in the PR (#942).
                           adr_decisions=format_adr_decisions(
                               f'{issue["title"]}\n\n{issue.get("body") or ""}', cfg.prompts,
                               cfg.base_branch, self.ws.base_text),
                           readiness_decisions=format_readiness_decisions(issue['accepted']),
                           # #1063: the delegated decisions of the assistant, written before
                           # the takeover.
                           delegated_decisions=self._delegated_section(
                               issue.get('delegated_review') or (), 'review'),
                           pr_body=without_attribution(pr.body),
                           acceptance_criteria=format_criteria(criteria),
                           acceptance_map=format_map(acceptance_map),
                           host_step=format_step(latest_host_step(pr.meta, pr.fixes)),
                           operator_step=format_operator_step(
                               latest_operator_step(pr.meta, pr.fixes)),
                           docs=docs_review_section(self._mapped_docs(path)),
                           diff_stat=self.ws.diff_stat(path),
                           previous=format_previous_rounds(earlier, pr.fixes, pr.closures,
                                                           excluded),
                           operator_comments=format_operator_comments(comments),
                           supervisor_notes=format_supervisor_notes(notes),
                           language=cfg.language, conclave=resolution)
        # The visual comparison of this head (#1062), acquired again at every review: what
        # cannot be compared is a non-blocking note of devloop in each review of the action.
        comparison, skipped = self._review_comparison(pr, issue)
        if comparison is None and skipped:
            prompt += skipped_section(skipped)
        skip_note = (visual_note(skipped, pr.head_sha, cfg.language,
                                 partial=comparison is not None) if skipped else None)
        # The note of each reviewer whose CLI failed with the images attached, and that ran
        # again without them (``_without_images``).
        refused_notes = {}
        level2 = receipt['level'] > 1
        by_provider = cfg.review_policy.provider_quorum
        # The findings-only reviewer's profile never counts among the quorum's (#416).
        peers = [profile_of(r) for r in done if profile_of(r) and not findings_only(r)]
        # The profile each reviewer of this action runs with, reserved before any turn starts
        # and replaced atomically when a fallback model takes over (#176); a reviewer that
        # fails gives its reservation up.
        # The reviewers review at the work grade of the receipt (ADR 0010, Q10-6, D-F): the model,
        # effort and fallbacks of that grade of their scale, which its profiles bind.
        grade = self._receipt_grade(receipt)
        reserved = {key: self._profile(key, 'review', grade=grade) for key in keys}
        reserving = threading.Lock()
        # Every model a review turn actually runs, fallbacks included, meets the constraints of
        # the choice of the reviewers (``choice.check``, ADR 0012, section 3.7) with the data of
        # the selection: never the same agent in effect as an author (ADR 0005, P5-3, #407), at
        # level 1 as the selection reads the implementer (``_implementer_agents``), at level 2
        # every author; at level 2 and with the reviewer rules of P5-5 (#409) independent by
        # tuple of every author and distinct from the round's other reviewers, as their records
        # show them and as the reviewers running alongside it in this action reserved them;
        # with P5-5 the quorum rule (ii) of D8 on the round with this model in it, the reviewers
        # not yet run counted with the model they would run now, and a fallback model never of
        # an author's provider, whatever the quorum (D8, "Fallback dello stesso fornitore"). The
        # ban of ADR 0005, P5-6 (#410), with ``review_policy.fallback_provider_ban``: at both
        # levels and whatever the quorum rule, a reviewer's fallback model is never of the
        # provider of an author of the PR, the fallbacks the implementer, the fixers and the
        # syncs actually ran included, as their markers record them; when a marker does not
        # record who wrote the code no fallback is admitted. With no model admitted the turn
        # fails as ``tool_failure``.
        authors = (self._authors(pr) if level2 or by_provider or findings
                   or cfg.review_policy.fallback_provider_ban else [])
        context = ReviewContext(level=receipt['level'],
                                profile=lambda key, model: self._profile(key, 'review', model,
                                                                         grade=grade),
                                implementer=tuple(self._implementer_agents(pr)),
                                authors=authors, stage=TURN, peers=tuple(peers),
                                grade=grade or '')

        def allowed_reviewer(key):
            def allowed(candidate):
                with reserving:
                    others = [q for k, q in reserved.items() if k != key and k not in findings]
                    waiting = [self._profile(k, 'review', grade=grade)
                               for k in receipt['reviewers']
                               if k not in reviewed and k not in reserved and k != key]
                    verdict = check_choice(cfg, REVIEWERS, [(key, candidate)], replace(
                        context, peers=context.peers + tuple(others),
                        waiting=tuple(waiting) if by_provider else ()))
                    if verdict and (level2 or by_provider):
                        reserved[key] = self._profile(key, 'review', candidate)
                    return bool(verdict)
            return allowed

        # The findings-only reviewer (#416): every model it runs, fallbacks included, is
        # independent of every author and of another model than theirs, whatever the effort
        # (``another_model``); the rules of the quorum do not apply to it, since it is not
        # part of the quorum. The ban of P5-6 (#410) applies to it as to the others
        # (``choice.banned_fallback``).
        everyone = authors if findings else []

        def allowed_findings(key):
            def allowed(candidate):
                p = self._profile(key, 'review', candidate)
                if banned_fallback(cfg, candidate, lambda: p, authors):
                    return False
                return everyone is not None and all(another_model(p, a) for a in everyone)
            return allowed

        def admitted(key):
            return allowed_findings(key) if key in findings else allowed_reviewer(key)

        def normalized(key, raw):
            note = refused_notes.get(key, skip_note)
            if (note is not None and isinstance(raw, dict)
                    and isinstance(raw.get('non_blocking_findings'), list)):
                raw = dict(raw, non_blocking_findings=raw['non_blocking_findings'] + [note])
            return normalize_review(raw, previous_open=previous_open, round_no=round_no,
                                    max_rounds=max_rounds, head_sha=pr.head_sha,
                                    ci=ci, reviewer=key, criteria=criteria,
                                    acceptance_map=acceptance_map,
                                    role=FINDINGS_ONLY if key in findings else None,
                                    excluded=excluded, language=cfg.language,
                                    groups=group_rules)

        def approves(key, raw):
            # Whether the verdict of the first reviewer leaves the round open (#521), as the
            # round reads it once recorded (``closed_by_first``); an output that cannot be
            # read cancels nothing.
            try:
                return flow_verdict(normalized(key, raw)) == 'approve'
            except Exception:  # read again, and reported, with the round's records
                return True

        def review_turn(key):
            # The reviewer works in a disposable copy, where its tests may write; the PR
            # worktree must come out of the review untouched, or the verdict is discarded.
            copy_name, copy = (self.ws.review_copy(path, key) if len(keys) > 1
                               else self.ws.review_copy(path))
            # The findings-only reviewer (#416) reads its role, and its turns are recorded as
            # findings-only in the round's register.
            extra = {'role': FINDINGS_ONLY} if key in findings else {}
            keep = False
            try:
                # Every turn of the round goes to the round's register (#325).
                with (self._cancellable(stop) if stop is not None and key != first
                      else nullcontext()):
                    text = prompt + FINDINGS_ONLY_NOTE if extra else prompt

                    def turn(text, label, **visual_):
                        # The instruction files of the base, not those of the PR (#759).
                        return self._turn(Models(self._graded(key, grade)), 'review', text,
                                          'review', copy, label, admitted(key),
                                          where=(pr.number, 'review', round_no),
                                          instructions=BaseInstructions(),
                                          grade=agent_record(grade, cfg.agent(key)),
                                          **extra, **visual_)

                    label = f'pr-{pr.number}-review'
                    if comparison is None:
                        result = turn(text, label)
                    else:
                        try:
                            result = turn(text, label, visual=(comparison, VISUAL_REVIEW))
                        except AgentError as exc:
                            reason = self._without_images(cfg.agent(key), exc)
                            if reason is None:
                                raise
                            refused_notes[key] = visual_note(
                                '; '.join(filter(None, (reason, skipped))), pr.head_sha,
                                cfg.language)
                            result = turn(text + skipped_section(reason),
                                          f'{label}-without-images')
                if stop is not None and key == first and not approves(key, result[0]):
                    self.log(f'  {key} did not approve: the other reviewers of the round are '
                             'cancelled (second_reviewer = "parallel_cancel")')
                    stop.set()
                return result
            except BaseException as exc:
                with reserving:
                    reserved.pop(key, None)
                if isinstance(exc, AgentError):
                    exc.reviewer = key  # part of the key of the supervisor's retries (#182)
                # What could not be moved out of the copy is evidence (advisory
                # GHSA-3xpr-v9h8-27jh): the copy stays for the operator, also when the turn
                # failed or was cancelled for another reason (``worktree_refused``).
                keep = _worktree_left(exc)
                raise
            finally:
                if keep:
                    self.log(f'  the review copy {copy_name} is kept: it holds configuration of '
                             'the agent CLIs that could not be moved out of it')
                else:
                    self.ws.remove(copy_name)

        if len(keys) == 1:
            turns = [(keys[0], review_turn(keys[0]), None)]
        else:
            turns = self._together(keys, review_turn)
        # A turn cancelled because the first reviewer did not approve (#521) is no failure: the
        # round it belonged to is closed, and nothing escalates.
        for key, _, exc in turns:
            if isinstance(exc, TurnCancelled):
                self.log(f'  review by {key} cancelled: the first reviewer did not approve')
        failures = [(key, exc) for key, _, exc in turns
                    if exc is not None and not isinstance(exc, TurnCancelled)]
        for key, exc in failures:
            self.log(f'  review by {key} failed: {exc}')
        # Only the ignored outputs of the step that prepares a worktree are admitted (#696): a
        # tracked file changed, or any other new file, ignored or not, discards the verdict.
        if not self.ws.pristine(path, pr.head_sha, cfg.prepare.outputs):
            raise WorkspaceError(f'the worktree of PR #{pr.number} changed during the review; '
                                 'verdict discarded')
        if level2 and self.gh.pr_head(pr.number) != pr.head_sha:
            # A verdict on a superseded head joins no round: the new head is reviewed afresh.
            self.log('  head moved during the review; verdict discarded')
            self.ws.remove(name)
            if failures:
                raise _review_failure(failures)
            return
        veto = (self._veto_after(pr.issue, pr.number, decision)
                if decision is not None and len(failures) < len(turns) else None)
        if veto:
            # A verdict given with a vetoed resolution is not published (#142).
            self.ws.remove(name)
            return self._veto_suspend(pr.number, decision, veto,
                                      [self.cfg.labels.review, self.cfg.labels.changes,
                                       self.cfg.labels.ready_to_merge],
                                      TEXTS.texts(self.cfg.language)('veto_review'))
        records = list(done)
        for key, (raw, used), _ in (turn for turn in turns if turn[2] is None):
            review = normalized(key, raw)
            review['receipt'] = receipt
            if renamed:
                review['renamed_tests'] = renamed
            if joins and bases:
                review['bases'] = bases  # the round's earlier bases, checked up to this one
            if restarts:
                review['restarts'] = restarts
            if resync:
                review['resync'] = resync
            review['profile'] = self._profile(key, 'review', used)
            review.update(skipped_models(used))
            if decision is not None:
                review['conclave'] = decision  # the resolution its prompt had (#142)
            reviewer_gh = self._as(key, REVIEW)
            if self._app_login(key):
                # One native review under the reviewer's own app (#325): its body is the
                # record devloop reads, and its event the verdict branch protection sees.
                self._submit_review(reviewer_gh, pr, key,
                                    render_native_review(review, self.runner.header(used),
                                                         language=self.cfg.language))
            else:
                # An agent without an app publishes with the operator's login: the comment
                # stays its record, as before.
                reviewer_gh.comment(pr.number, render_review(review, self.runner.header(used),
                                                             language=self.cfg.language))
            records.append(review)
        new = records[len(done):]
        # An integrity finding a reviewer withdraws with a citation devloop finds is closed
        # before the round is applied (#820); without one it stays open.
        self._integrity_withdrawals(pr, new)
        if new and ci != 'pending':
            # The CI the round reviewed, whatever its verdict (#133).
            self._record_ci(pr, pr.head_sha, pr.checks, pr.check_details, round_no,
                            jobs=ci_jobs)
        # With the conclave (#141) the first needs_operator suspends the round: it is applied
        # now, and the reviewers it still waited for are not asked.
        waiting = waiting_reviewers(records, cfg.conclave)
        if new and not waiting:
            self._apply_round(pr, records, announce=True, reviews=earlier + records)
        self.ws.remove(name)
        for position, review in enumerate(new):
            last = position == len(new) - 1
            self.log(f'  verdict of {review["reviewer"]}: {review["verdict"]}'
                     + (f'; the round waits for {", ".join(waiting)}' if waiting and last
                        else ''))
        if failures and closed_by_first(records):
            # The first reviewer closed the round without approving (#521): it waits for no
            # other reviewer, and the failure of one it no longer waits for escalates nothing.
            # A failed step that prepares a copy (#696) still does: it is a fault of the
            # project's step, a critical escalation to the operator, whatever the round. So does
            # the configuration of the agent CLIs that could not be moved out of a copy
            # (advisory GHSA-3xpr-v9h8-27jh): a ``configuration`` with its ALERT. And so does a
            # turn whose unit is not proven closed (``TurnNotClosed``, ADR 0011, 1.3), a
            # cancelled one included: a critical condition of the host, of class ``failure``.
            prepare = [(key, exc) for key, exc in failures
                       if isinstance(exc, (PrepareFailed, TurnNotClosed))
                       or _worktree_config_refused(exc)]
            if prepare:
                raise _review_failure(prepare)
            self.log('  the round is closed by its first reviewer: the failures above do not '
                     'escalate')
            return
        if failures:
            # The verdicts above stay recorded: the round waits only for these reviewers.
            raise _review_failure(failures)

    review_retry_pause = REVIEW_RETRY_PAUSE

    def _submit_review(self, reviewer_gh, pr, key, native):
        """Publish ``native`` (``render_native_review``), the review record of ``key``, as a
        native review of ``pr``'s head with the reviewer's client (#325). A failure is tried
        again up to ``REVIEW_ATTEMPTS`` times in all, after a pause doubled each time; before
        each new attempt the reviews are read again, and a review already published with the
        same body by the reviewer's app ends the retries. After the last failure it raises
        ``GitHubError``: the step escalates like any failed write, and the verdicts already
        published stay recorded.

        With the outbox of the publications (#385) an uncertain outcome (``GitHubUncertain``)
        ends the retries at once: the outbox already reconciled it, and only it may decide
        whether the review is sent again. A certain failure is still tried again: nothing was
        written."""
        outbox = getattr(self.identities, 'outbox', None) is not None
        login = self._app_login(key)
        error = None
        for attempt in range(1, REVIEW_ATTEMPTS + 1):
            if attempt > 1:
                time.sleep(self.review_retry_pause * 2 ** (attempt - 2))
                try:
                    published = any(r.get('login') == login and r.get('body') == native['body']
                                    for r in self.gh.pr_reviews(pr.number))
                except GitHubError as exc:
                    self.log(f'  reviews of #{pr.number} not readable: {exc}')
                    published = False
                if published:
                    self.log(f'  native review of {key} found published after the error')
                    return
            try:
                reviewer_gh.submit_review(pr.number, commit=pr.head_sha, **native)
                return
            except GitHubError as exc:
                error = exc
                self.log(f'  native review of {key} not submitted (attempt {attempt} of '
                         f'{REVIEW_ATTEMPTS}): {exc}')
                if outbox and isinstance(exc, GitHubUncertain):
                    # Left pending in the outbox, which settles it before any later write
                    # on this PR: a new submission here could duplicate it.
                    raise GitHubError(f'the review of {key} was not published: the outcome of '
                                      f'its native review, the record devloop reads, is '
                                      f'uncertain, left to the outbox ({exc})') from exc
        raise GitHubError(f'the review of {key} was not published: its native review, the '
                          f'record devloop reads, failed {REVIEW_ATTEMPTS} times ({error})')

    def _cancellable(self, event):
        """The block in which the turns of this thread stop once ``event`` is set (#521): the
        runner's ``cancellable``; nothing with a runner without it."""
        hook = getattr(self.runner, 'cancellable', None)
        return hook(event) if hook is not None else nullcontext()

    def _together(self, keys, turn):
        """``(key, result, exception)`` of ``turn(key)`` for each of ``keys``, in order, run
        at once in threads of their own that share the action's log prefix (#176) and the limits
        the action holds (#980): its operating limits and those of its turns, not those
        ``devloop run`` read since it started."""
        prefix = self.log.prefix
        now = getattr(self, '_holding_now', None)
        holding = now() if now is not None else nullcontext

        def call(key):
            with self.log.prefixed(prefix), holding():
                try:
                    return key, turn(key), None
                except Exception as exc:  # returned to the action
                    return key, None, exc
        with ThreadPoolExecutor(max_workers=len(keys),
                                thread_name_prefix='devloop-review') as pool:
            return list(pool.map(call, keys))

    def _full_suite_without_ci(self, pr, path, name, approved=False):
        """The CI gate when the local tests may not have covered the whole suite (#169): with
        ``local_tests`` other than ``full`` a review needs the CI passed, and a head without CI
        gets the full ``test_cmd`` locally first, in a disposable copy of the PR worktree.
        Returns whether the review may start; a failure escalates the PR. ``approved``: the
        review already approved the head while its CI was not known (#271), and the suite
        runs before the promotion instead."""
        lb = self.cfg.labels
        when = 'promotion' if approved else 'review'
        self.log(f'  no CI on {pr.head_sha[:12]} with local_tests = {self.cfg.local_tests}: '
                 f'full suite before the {when}')
        copy_name, copy = self.ws.review_copy(path)
        unclosed = False
        try:
            passed, tail, _ = self._run_tests((pr.number, 'review'), copy, 1, self.cfg.test_cmd)
        except TurnNotClosed:
            # Its processes may still write (ADR 0011, 1.3): the copy stays as it is.
            unclosed = True
            self.log(f'  the copy {copy_name} is kept: the unit of the full suite is not proven '
                     'closed')
            raise
        finally:
            if not unclosed:
                self.ws.remove(copy_name)
        if passed:
            return True
        self.ws.remove(name)
        t = TEXTS.texts(self.cfg.language)
        self._escalate(pr.number, t('suite_failed', head=pr.head_sha[:12],
                                    mode=self.cfg.local_tests, command=self.cfg.test_cmd,
                                    then=t('suite_promotion' if approved else 'suite_review')),
                       tail, remove=[lb.review], cls='tests_failed')
        return False

    def _do_fix(self, pr):
        cfg, lb = self.cfg, self.cfg.labels
        pending = self._take_pending_push(pr.number, pr.head_sha)
        if pending is not None:
            # A retry of a push that failed for a transient error of the remote (#645): the
            # commits of the fix, or of the sync it started, pushed again without a new turn.
            return self._resume_push(pending, pr.head_sha)
        if pr.fix_requests:
            return self._do_requested_fix(pr)
        t = TEXTS.texts(cfg.language)
        if not pr.reviews:
            return self._escalate(pr.number, t('no_review'), remove=[lb.changes],
                                  cls='inconsistent')
        # One fix answers the whole round, with every finding still open, whoever owns it.
        latest = current_round(pr.reviews)[0]
        findings = open_findings(pr.reviews, pr.closures)
        if not findings:
            return self._escalate(pr.number, t('no_findings'), remove=[lb.changes],
                                  cls='inconsistent')
        # The implementer in effect (ADR 0012, P12-6): a change holds from this fix on.
        key = self._pr_implementer(pr)
        if key not in cfg.agents:
            return self._escalate(
                pr.number, t('fix_unconfigured', agent=key),
                remove=[lb.changes], cls='configuration')
        if self._changed_implementer_refused(pr, key, [lb.changes]):
            return
        if self._pr_grade_conflict(pr, [lb.changes]):
            return
        agent = cfg.agent(key)
        issue, _ = self._issue_context(pr.issue)
        try:
            visual = self._pr_visual(pr, issue)
        except VisualError as exc:
            return self._escalate(pr.number, t('visual_invalid', problem=exc),
                                  remove=[lb.changes], cls='configuration')
        name = f'pr-{pr.number}'
        path = self.ws.existing_branch(name, pr.head_ref)
        head = self.ws.head(path)
        # A sync that a fix started, because the base conflicted with the branch, moved the
        # reviewed head on purpose (#250): the fix answers the round on the synced head.
        if head != latest['head_sha'] and not synced_from(pr.syncs, head, latest['head_sha']):
            self.log('  branch changed after the review; sending it back to review')
            self.gh.edit_labels(pr.number, add=[lb.review], remove=[lb.changes])
            return
        # #1075: the groups of conditional instructions of the issue and those the PR added.
        selection = self._pr_conditional(pr, issue, path, 'fix', [lb.changes])
        if selection is None:
            return
        conditional = conditional_fragments(selection)
        # The resolution of a unanimous conclave, bound to the head the fix starts from (#142).
        decision, _, resolution = self._resolution_for(pr.issue, issue, pr, head)
        start, merged = self._align_fix(pr, agent, path, remove=[lb.changes])
        if start is None:
            return
        ci_summary = self._ci_summary(pr)[0]

        def prompt(attempt):
            # The documents mapped to the diff each attempt starts from (#203).
            return _template('fix', **prompt_values(cfg, conditional), repo=cfg.repo,
                             pr_number=pr.number,
                             pr_title=pr.title, issue_number=pr.issue,
                             issue_title=issue['title'], issue_body=issue.get('body') or '',
                             findings=_format_findings(findings,
                                                       owner_assessments(pr.reviews)),
                             test_cmd=cfg.test_cmd, ci_summary=ci_summary,
                             acceptance_criteria=format_criteria(
                                 acceptance_criteria(issue.get('body'))),
                             acceptance_map=format_map(latest_map(pr.meta, pr.fixes)),
                             host_step=format_step(latest_host_step(pr.meta, pr.fixes)),
                             operator_step=format_operator_step(
                                 latest_operator_step(pr.meta, pr.fixes)),
                             docs=docs_diff_section(self._mapped_docs(path)),
                             requests='', base_branch=cfg.base_branch, language=cfg.language,
                             conclave=resolution, **self._fix_operator_values(issue, pr))
        # One register for the fix's turns, local tests and sync (#355).
        where = self._fix_where(pr.number, latest['round'])
        grade_record = self._pr_grade_record(pr, issue_comments=issue['thread'])
        # The instruction files of the base, not those of the PR (#759); the model and effort
        # of the grade of the PR (ADR 0010, Q10-6).
        result, failure, used, tested, local = self._write_turn(
            self._fixer(agent, grade_record), prompt, 'fix', path,
            f'pr-{pr.number}-fix-r{latest["round"]}', where=where, base_check=True, instructions=True, **({'visual': visual} if visual else {}),
            grade=agent_record(grade_record, agent))
        self._publish_fix(pr, agent, name, path, (result, failure, used, tested, local),
                          since=start, round_no=latest['round'], remove=[lb.changes],
                          merged=merged, conclave=decision, where=where, grade=grade_record)

    @staticmethod
    def _fixer(agent, grade_record):
        """The configuration the fixer ``agent`` works with on a PR whose grade record is
        ``grade_record`` (ADR 0010, section 5.2, Q10-6): the profile of that grade of its scale,
        ``small`` when the quota of its group shifts a ``normal`` PR (section 5.4, Q10-7); the
        configured one without a record (incompatible grade labels) or without a scale."""
        return agent.at_grade(grade_record) if grade_record else agent

    def _pr_conditional(self, pr, issue, path, step, remove):
        """The selection of the conditional instructions of the turn of ``step`` on ``pr``
        (``_pr_conditional_selection``, #1075), or None when it cannot be written in
        ``state_dir``: then no turn starts, and the PR escalates, without the labels
        ``remove``, with a retry of ``step``."""
        try:
            return self._pr_conditional_selection(pr, issue, path, step)
        except ConditionalUnsaved:
            self._escalate(pr.number, TEXTS.texts(self.cfg.language)('conditional_unsaved'),
                           remove=remove, retry=self._retry_payload(step, pr))
            return None

    def _pr_visual(self, pr, issue):
        """``(Reference, step)`` of the visual reference of PR ``pr`` for its fixes (#1061), or
        None without one: the record of its marker (``visual.MARKER_FIELD``), read in the commit
        it names, whatever the overlay says now. A PR without the record whose issue has the
        section "Viste visive" while ``[visual_references]`` is on (opened before #1061), or
        with a record not valid, gets none, with a line in the log: no base is rebuilt from the
        base branch of now. Raises VisualError when the recorded index or images cannot be
        used."""
        recorded = pr.meta.get(VISUAL_FIELD)
        if recorded is None:
            if self.cfg.visual_references.enabled and has_section(issue.get('body')):
                self.log(f'  PR #{pr.number} records no visual reference (opened before '
                         '#1061): the fix runs without it')
            return None
        if not valid_record(recorded):
            self.log(f'  PR #{pr.number}: the visual reference of its marker is not valid: '
                     'the fix runs without it')
            return None
        return resolve(self.ws.commit_entry, self.ws.commit_blob, recorded), VISUAL_FIX

    def _review_comparison(self, pr, issue):
        """``(Comparison, reason)`` of the reviewers of the head of PR ``pr`` (#1062,
        ``visualci``): the references of the record of its marker, read as its fixes read them
        (``_pr_visual``), beside the screenshots of that head, acquired again at every review
        from the artifact ``ci_artifact`` of the latest successful run of ``ci_workflow`` on it;
        ``reason`` says which views were left out, '' when none was. ``(None, reason)`` when
        nothing can be compared: the references cannot be read, or the screenshots are missing,
        invalid, of another commit or not ready yet. ``(None, '')`` when the comparison is
        off: without ``ci_workflow``, or for a PR without the record whose issue declares no
        view. Never raises for what it reads: the review goes on without the comparison."""
        refs = self.cfg.visual_references
        if not refs.screenshots:
            return None, ''
        recorded, head = pr.meta.get(VISUAL_FIELD), pr.head_sha
        if recorded is None and not has_section(issue.get('body')):
            return None, ''
        if not valid_record(recorded):
            reason = 'the PR records no valid visual reference'
        else:
            try:
                reference = resolve(self.ws.commit_entry, self.ws.commit_blob, recorded)
                run = choose_run(self.gh.workflow_head_runs(refs.ci_workflow, head), head,
                                 refs.ci_workflow)
                artifact = choose_artifact(self.gh.run_artifacts(run['id']), refs.ci_artifact,
                                           run['id'], head)
                data = self.gh.artifact_zip(artifact['id'])
                if len(data) > MAX_ARTIFACT:
                    raise Unavailable(f'the artifact `{refs.ci_artifact}` is larger than '
                                      f'{MAX_ARTIFACT} bytes')
                comparison = compare(reference, read_artifact(data, head), head, run['id'],
                                     refs.ci_workflow)
            except (VisualError, WorkspaceError) as exc:
                # WorkspaceError: git cannot read the recorded base (a commit missing here).
                reason = f'the reference images cannot be read: {exc}'
            except Unavailable as exc:
                reason = str(exc)
            except GitHubError as exc:
                reason = f'the CI of the head cannot be read: {exc}'
            else:
                self.log(f'  PR #{pr.number}: visual comparison of {len(comparison.pairs)} '
                         f'views with the screenshots of run {run["id"]}')
                partial = skipped_reason(comparison)
                if partial:
                    self.log(f'  PR #{pr.number}: views left out of the visual comparison: '
                             f'{partial}')
                return comparison, partial
        self.log(f'  PR #{pr.number}: the visual comparison is skipped: {reason}')
        return None, reason

    def _without_images(self, agent, exc):
        """The reason of the note when the review turn of ``agent`` that failed with ``exc``
        runs again without the images of the visual comparison (#1062), or None when it does
        not. devloop checks the structure of the images (``visualci._image_problem``), not
        all that a CLI may refuse in them: a CLI that gets them attached (``visual.ATTACH``,
        codex) fails its turn on an image it cannot decode, and its error has no form devloop
        can tell from the others. So such a turn that failed by itself runs once more without
        them, its comparison skipped with a non-blocking note. Not a turn stopped after the
        timeout, cancelled, whose models were all unavailable, of a CLI that reads the images
        with its tool or takes none, or that left configuration of the CLIs in its copy (the
        copy is evidence): those fail as without the comparison."""
        if (IMAGE_INPUT.get(agent.kind) != ATTACH or exc.timed_out or _worktree_left(exc)
                or isinstance(exc, (TurnCancelled, NoOutput, PermissionDenied))
                or (isinstance(exc, ModelsUnavailable) and not exc.last_failed)):
            return None
        self.log(f'  {agent.key}: the review failed with the images of the visual comparison '
                 f'attached ({str(exc).splitlines()[0][:200] if str(exc) else "no message"}); '
                 'it runs again without them')
        return (f'the CLI {agent.kind} of the reviewer failed with the images attached, maybe '
                'refusing one it cannot decode: the review ran again without them')

    def _fix_operator_values(self, issue, pr, requests=(), answered=()):
        """The decisions of the operator on the issue and the comments of trusted users since
        the latest verdict for a fix prompt (#786), with the selection of the review
        (``issue['decisions']``, ``pr.operator_comments``): the reason of a
        ``/devloop grant-round`` included. The comments of the ``FIX_COMMAND`` this fix answers
        are left out, since ``requests`` already carries them, and so are those of the fixes
        asked with it that already ran (``answered``, #874), which the prompt gives apart. Apart
        too, the reasons of the rounds granted since that verdict by the supervisor or the
        coordinator, from the dispatcher's records (``pr.round_grants``, #881), and the
        delegated decisions of the assistant with the selection of the review
        (``issue['delegated_review']``, written before the takeover, #1063)."""
        asked = {r.get('comment') for r in (*requests, *(q for fix in answered
                                                         for q in fix['requests']))} - {None}
        comments = [c for c in pr.operator_comments if c.get('id') not in asked]
        return {'operator_decisions': format_operator_decisions(issue.get('decisions') or [],
                                                                fix=True),
                'operator_comments': format_operator_comments(comments, fix=True),
                'round_grants': format_round_grants(pr.round_grants),
                'delegated_decisions': self._delegated_section(
                    issue.get('delegated_review') or (), 'fix')}

    def _changed_implementer_refused(self, pr, key, remove):
        """Whether the implementer ``key`` of ``pr`` that a change chose (ADR 0012, P12-6) no
        longer meets the constraints of the implementer (``choice.check``: they are checked when
        the change is written, and again at its use): then the PR goes to the operator as
        ``configuration``, removing ``remove``. Any change counts, ``default`` too, which goes
        back to the implementer of the PR's marker by a choice; without one, that implementer
        keeps the checks of before."""
        if not pr_changes(pr.implementer_records):
            return False
        verdict = check_choice(self.cfg, IMPLEMENTER, key)
        if verdict:
            return False
        self._escalate(pr.number, TEXTS.texts(self.cfg.language)('changed_refused', agent=key,
                                                                 why=verdict.reason),
                       remove=remove, cls='configuration')
        return True

    def _align_fix(self, pr, agent, path, remove):
        """Bring the branch of a fix in ``path`` up to ``origin/<base>`` before its agent starts
        (#250): CI runs on the PR's merge commit with the base, so a branch behind the base may
        fail for code the fix would not see. Returns ``(start, merged)``: the head the agent
        starts from, and the ``{base, head, from}`` of the merge commit the dispatcher made, or
        None when the branch already contained the base. A merge without conflicts is committed
        with the implementer's identity, as a sync's, and pushed with the fix. With conflicts
        the fix does not start: the usual sync runs instead, leaving the PR's labels as they are,
        and the fix runs on a later tick. ``start`` is None when the fix does not start (the
        sync, or a merge that touches ``protected_paths``, escalated with ``remove``)."""
        base = f'origin/{self.cfg.base_branch}'
        previous = self.ws.head(path)
        if self.ws.contains_base(path):
            return previous, None
        auth = self._git_auth(agent.key, IMPLEMENT)
        files = self.ws.start_merge(path, author=auth)
        if files is None:
            return previous, None
        if files:
            self.log(f'  the branch is behind {base} with conflicts in {", ".join(files)}: '
                     'sync first, the fix runs on a later tick')
            self._do_sync(pr, fix_remove=remove)
            return None, None
        target = self.ws.merge_head(path)
        head = self.ws.commit_all(path, f'Merge {base} into {pr.head_ref}\n\nRefs #{pr.issue}\n',
                                  author=auth)
        # As for a sync, the merge never differs from the base under protected_paths: from the
        # commit merged (``target``, ``merged['base']``), the one the push checks again
        # (advisory GHSA-3xpr-v9h8-27jh), not ``origin/<base>``, which a fetch may move.
        protected = self._protected_changes(path, since=target, until=head)
        if protected:
            self._escalate_protected(pr.number, protected, remove=remove,
                                     operator_step=latest_operator_step(pr.meta, pr.fixes))
            return None, None
        self.log(f'  merged {base} ({target[:12]}) into {pr.head_ref} before the fix: {head[:12]}')
        return head, {'base': target, 'head': head, 'from': previous}

    def _publish_fix(self, pr, agent, name, path, turn, since, round_no, remove, extra=None,
                     merged=None, conclave=None, where=None, grade=None):
        """Publish the outcome of a fix ``turn`` (``_write_turn``'s result) in worktree
        ``path``: escalate a blocked agent or failing tests (removing ``remove``), otherwise
        commit and push the changes made since commit ``since``, record the fix of round
        ``round_no`` (with ``extra`` fields in its marker) and send the PR back to review; a fix
        that changed nothing, with only ci findings open and the CI of the head still failed,
        escalates ``round_limit`` again instead (``_ci_unchanged``, #1088).
        ``merged``: the merge of the base the dispatcher made before the turn (``_align_fix``),
        pushed with the fix even when the agent changed nothing. ``conclave``: the comment of
        the conclave decision whose resolution the turn had (#142), recorded with the fix or the
        block; a veto of it written meanwhile publishes nothing. ``where``: the one the turn
        ran with (``_fix_where``), whose register gets the ``sync`` event of ``merged`` (#355).
        A push that fails twice for a transient error of the remote keeps the commits for a
        retry that pushes them again, without a new turn (#645, ``_push_step``)."""
        result, failure, used, tested, local = turn
        if result['status'] == 'blocked':
            return self._blocked(pr.number, used, result['blocked_reason'], remove=remove,
                                 on_pr=True, step='fix', head=pr.head_sha, conclave=conclave,
                                 operator_step=result.get('operator_step') or '')
        if isinstance(failure, HostTests):
            # The host's failure (#497): to the operator, nothing pushed.
            return self._escalate_host(pr.number, 'fix', failure, remove=remove)
        if isinstance(failure, BaseBroken):
            # The base's failure, not the fix's (#459): nothing is pushed, the labels stay, and
            # the fix runs again once the base branch advances.
            self._wait_base(pr.number, 'fix', failure, head=pr.head_sha)
            self.ws.remove(name)
            return
        if failure:
            # A turn that changed instruction files of the agent CLIs (#759): to the operator.
            return self._escalate(pr.number, failure[0], failure[1], remove=remove,
                                  cls=('instruction_files'
                                       if isinstance(failure, InstructionsChanged)
                                       else 'tests_failed'))
        # The new title the fix gives (#880): one line, '' when it is the current one.
        result = dict(result, title=new_pr_title(result.get('title'), pr.title))

        def pending(commit):
            # The fix's push (#645): what its veto check reads, and the record it publishes
            # after the push, prepared before it so that a retry needs no new turn.
            # ``checked``: the spans of the checks of protected paths, the merge of the base
            # (``_align_fix``) and the fix, all checked against the candidate before sending it.
            return PendingPush('fix', pr.number, {'head': pr.head_sha}, name, str(path),
                               commit, pr.head_ref, agent.key,
                               {'conclave': conclave, 'issue': pr.issue, 'remove': list(remove),
                                'checked': [*([merged['base']] if merged else []), since],
                                'operator_step': result.get('operator_step') or ''})

        # Checked again before a second attempt of the push, and before the push a retry
        # repeats (#645).
        if self._push_vetoed(pending(since)):
            return None
        changes = self.ws.has_changes(path)
        generated = []
        # The declarations that held before the fix: its comment says when it changes one, or
        # withdraws it (#875).
        previous = {'host_step': latest_host_step(pr.meta, pr.fixes, self.cfg.language),
                    'operator_step': latest_operator_step(pr.meta, pr.fixes, self.cfg.language)}

        def record(commit):
            return self._fix_record(agent, commit, result, used, local, round_no, extra, merged,
                                    conclave, where, generated, previous, grade=grade)

        if not (changes or merged):
            head = self.ws.head(path)
            self._publish_fix_record(pr.number, name, agent.key, record(head))
            # Only ci findings open and the CI of the same head still failed (#1088): the
            # round_limit escalation comes back, without a review of the same head.
            self._ci_unchanged(pr, head)
            return None
        auth = self._git_auth(agent.key, IMPLEMENT)
        if changes:
            before = self.ws.head(path)
            commit = self.ws.commit_all(
                path, self._commit_message(agent, result['commit_message'], pr.issue),
                author=auth)
            self._bind_tested(tested, path, commit)
        else:
            commit = merged['head']
        candidate = pending(commit)
        if self._push_protected(candidate):
            return
        if changes:
            generated = self._generated(path, before, commit, tested)
        # A push that fails twice for a transient error of the remote keeps the commits for a
        # retry that pushes them again, without a new turn (#645).
        candidate.data['record'] = record(commit)
        return self._push_step(candidate, auth=auth)

    def _fix_record(self, agent, commit, result, used, local, round_no, extra, merged, conclave,
                    where, generated, previous=None, grade=None):
        """The record of the fix of round ``round_no`` at ``commit``: what
        ``_publish_fix_record`` publishes, all JSON (#645): ``body``, the comment of the record;
        ``merged``, the merge of the base made before the turn, ``register``, the fix
        register of ``where`` (#355) its ``sync`` event goes to, and ``declared``, the
        declarations of the fix for the description of the PR (#875,
        ``_rewrite_declarations``). ``previous``: the declarations that held before the fix
        (``render_fix``). ``grade``: the PR work grade decided for the fix (ADR 0010, §5.2,
        §5.5, #1103), persisted in the ``fix`` marker so monotonic recovery does not depend on
        the optional ledger."""
        fix = dict(result, head_sha=commit,
                   profile=self._profile(agent.key, 'write', used), local_tests=local,
                   **skipped_models(used), **(extra or {}))
        if grade is not None:
            fix['grade'] = grade
        if merged:
            fix['base_merge'] = dict(merged, branch=self.cfg.base_branch)
        if generated:
            fix['generated_files'] = generated  # pointed out, not left out (#627)
        if conclave is not None:
            fix['conclave'] = conclave
        register = fix_register(where)
        # The declarations as they are published (#583, #620: the record and the marker carry
        # them redacted): the comparisons with the declarations before the fix, in the comment
        # and in the rewrite of the description, are between published texts (#875, R1-2).
        redactor = getattr(self.identities, 'redactor', None)
        for key in ('host_step', 'operator_step'):
            if redactor is not None and isinstance(fix.get(key), str):
                fix[key] = redactor.redact_text(fix[key])
        declared = {key: fix[key].strip() for key in ('host_step', 'operator_step')
                    if isinstance(fix.get(key), str)}
        record = {'body': render_fix(fix, self.runner.header(used), round_no,
                                     language=self.cfg.language, previous=previous),
                  'merged': merged,
                  'register': asdict(register) if register is not None else None,
                  'declared': dict(declared, round=round_no, head=commit)}
        if fix.get('title'):
            # The new title of the PR (#880), applied before the comment, and the comment to
            # publish instead when GitHub refuses it or its outcome stays unknown.
            record['title'] = fix['title']
            for outcome in ('title_refused', 'title_unknown'):
                record[outcome] = render_fix(dict(fix, **{outcome: True}),
                                             self.runner.header(used), round_no,
                                             language=self.cfg.language, previous=previous)
        return record

    def _publish_fix_record(self, number, name, agent_key, record):
        """Publish the ``record`` (``_fix_record``) of the fix of PR ``number`` in worktree
        ``name``, pushed when it changed anything, and send the PR back to review
        (``_publish_fix``). The new title it gives (#880) is applied first, with the identity
        that writes the comment: when GitHub refuses it, the comment says so, and when its
        outcome stays unknown (``GitHubUncertain``: GitHub may have applied it and lost the
        answer) the comment says that, not that the title stayed."""
        lb = self.cfg.labels
        body = record['body']
        if record.get('title'):
            try:
                self._as(agent_key, PR_COMMENT).edit_pr_title(number, title=record['title'])
                self.log(f'  title of PR #{number} changed by the fix: {record["title"]}')
            except GitHubUncertain as exc:
                self.log(f'  the outcome of the title the fix gave to PR #{number} is unknown: '
                         f'{exc}')
                body = record['title_unknown']
            except GitHubError as exc:
                self.log(f'  the title the fix gave was not applied to PR #{number}: {exc}')
                body = record['title_refused']
        merged = record['merged']
        if merged:
            # As for a sync without an agent (#133): an event, not a turn, in the fix's
            # register (#355).
            register = record['register']
            self._ledger_event(number, 'sync',
                               register=FixRegister(**register) if register else None,
                               base=merged['base'], head=merged['head'],
                               previous_head=merged['from'])
        self._as(agent_key, PR_COMMENT).comment(number, body)
        self._rewrite_declarations(number, agent_key, record.get('declared'))
        self.gh.edit_labels(number, add=[lb.review], remove=[lb.changes])
        self.ws.remove(name)

    def _rewrite_declarations(self, number, agent_key, declared):
        """The description of PR ``number`` with the declarations of the fix just recorded,
        ``declared`` (``_fix_record``), in the sections and in the marker devloop wrote, when
        the fix changed or withdrew one (#875, decision of the operator,
        ``markdown.rewrite_declarations``); the rest of the description stays the implementer's
        (#825). Written by the implementer's ``agent_key``, as the description. The PR is read
        again first, and its marker must hold (``_devloop_pr``). A failure is logged and said on
        the PR by the dispatcher (``_declarations_not_rewritten``): the comment of the fix
        already says what holds, and the fix records rule the merge."""
        if not declared:
            return  # a record prepared before #875
        try:
            raw = self.gh.find_pr(number)
            pr = (self._devloop_pr(dict(raw, headRefOid=raw.get('headRefOid') or ''))
                  if raw is not None else None)
            if pr is None or not pr.meta:
                self.log(f'  PR #{number}: no devloop marker to rewrite the declarations in')
                return
            body = rewrite_declarations(raw.get('body') or '', pr.meta, declared,
                                        self.cfg.language)
            if body is None:
                return
            self._as(agent_key, PR_COMMENT).edit_pr_body(number, body)
            self.log(f'  PR #{number}: the declarations of the description rewritten')
        except GitHubError as exc:
            self.log(f'  PR #{number}: the declarations of the description not rewritten, the '
                     f'fix record holds: {exc}')
            self._declarations_not_rewritten(number, declared)

    def _declarations_not_rewritten(self, number, declared):
        """Say on PR ``number``, as the dispatcher, that the description was not updated with
        the declarations of the fix ``declared`` (``_rewrite_declarations``) and that the record
        of the fix holds (#875). A failure of this comment too is only logged."""
        t = TEXTS.texts(self.cfg.language)
        head = declared.get('head')
        text = t('declarations_failed', round=declared.get('round'),
                 head=head[:12] if isinstance(head, str) else head)
        try:
            self.gh.comment(number, publishable(
                dispatcher_header() + f'\n## {t("declarations_title")}\n\n' + text))
        except GitHubError as exc:
            self.log(f'  PR #{number}: the notice of the description not rewritten not '
                     f'published: {exc}')

    def _do_requested_fix(self, pr):
        """A fix of the current head asked with ``FIX_COMMAND`` by a trusted user or the
        supervisor (#195), on a PR in ``agent:review`` or ``agent:changes``: the implementer gets
        the requests as requirements, and in ``agent:changes`` the findings still open too. It
        follows the rules of every fix (local tests, protected paths, push, back to
        ``agent:review``) and writes no review record, so it spends no round. Its record carries
        the comments that asked for it and the head it ran on: they are spent, and a new command
        counts on that head only after a new commit (``_fix_requests``). The record belongs to
        the latest round, which it answers, so the next tick reviews the head again; before any
        review it belongs to round 0."""
        cfg, lb = self.cfg, self.cfg.labels
        remove = [lb.review, lb.changes]
        key = self._pr_implementer(pr)
        if key not in cfg.agents:
            return self._escalate(
                pr.number, TEXTS.texts(cfg.language)('requested_unconfigured',
                                                     agent=key, command=FIX_COMMAND),
                remove=remove, cls='configuration')
        if self._changed_implementer_refused(pr, key, remove):
            return
        if self._pr_grade_conflict(pr, remove):
            return
        agent = cfg.agent(key)
        requests = pr.fix_requests
        findings = (open_findings(pr.reviews, pr.closures) if lb.changes in pr.labels else [])
        round_no = last_round(pr.reviews)
        issue, _ = self._issue_context(pr.issue)
        try:
            visual = self._pr_visual(pr, issue)
        except VisualError as exc:
            return self._escalate(pr.number, TEXTS.texts(cfg.language)('visual_invalid',
                                                                       problem=exc),
                                  remove=remove, cls='configuration')
        name = f'pr-{pr.number}'
        path = self.ws.existing_branch(name, pr.head_ref)
        if self.ws.head(path) != pr.head_sha:
            self.log('  head moved since the snapshot; retrying next tick')
            return
        # #1075: the groups of conditional instructions of the issue and those the PR added.
        selection = self._pr_conditional(pr, issue, path, 'fix', remove)
        if selection is None:
            return
        conditional = conditional_fragments(selection)
        decision, _, resolution = self._resolution_for(pr.issue, issue, pr, pr.head_sha)
        start, merged = self._align_fix(pr, agent, path, remove=remove)
        if start is None:
            return
        ci_summary = self._ci_summary(pr)[0]
        # The turn has no network: the logs the requests cite, read for it (#880).
        logs = self._cited_logs(requests)

        def prompt(attempt):
            return _template('fix', **prompt_values(cfg, conditional), repo=cfg.repo,
                             pr_number=pr.number,
                             pr_title=pr.title, issue_number=pr.issue,
                             issue_title=issue['title'], issue_body=issue.get('body') or '',
                             findings=_format_findings(findings,
                                                       owner_assessments(pr.reviews)),
                             test_cmd=cfg.test_cmd, ci_summary=ci_summary,
                             requests=format_fix_requests(requests, pr.answered_requests,
                                                          logs=logs),
                             acceptance_criteria=format_criteria(
                                 acceptance_criteria(issue.get('body'))),
                             acceptance_map=format_map(latest_map(pr.meta, pr.fixes)),
                             host_step=format_step(latest_host_step(pr.meta, pr.fixes)),
                             operator_step=format_operator_step(
                                 latest_operator_step(pr.meta, pr.fixes)),
                             docs=docs_diff_section(self._mapped_docs(path)),
                             base_branch=cfg.base_branch, language=cfg.language,
                             conclave=resolution,
                             **self._fix_operator_values(issue, pr, requests,
                                                         pr.answered_requests))
        where = self._fix_where(pr.number, round_no)
        grade_record = self._pr_grade_record(pr, issue_comments=issue['thread'])
        turn = self._write_turn(self._fixer(agent, grade_record), prompt, 'fix', path,
                                f'pr-{pr.number}-fix-request',
                                where=where, base_check=True, instructions=True,
                                **({'visual': visual} if visual else {}),
                                grade=agent_record(grade_record, agent))
        self._publish_fix(pr, agent, name, path, turn, since=start, round_no=round_no,
                          remove=remove, extra={'requests': requests, 'from': pr.head_sha},
                          merged=merged, conclave=decision, where=where, grade=grade_record)

    def _sync_rounds_note(self, pr, conflicts, fix):
        """What the comment of a sync of ``pr`` says of the next review (#289): with
        ``conflicts`` an agent resolved, the content of the PR changed and the review counts
        against ``max_review_rounds``, with the rounds left; without, the review of an approved
        head does not count (#235), and any other review counts as it would have anyway. With
        ``conflicts`` on an approved head (#458), or on a head already synced with conflicts
        after its approval, the review starts also with no round left and counts only if it
        does not approve: the comment says both outcomes, and the round a request for changes
        would be.
        ``fix``: a fix waits for the sync, and its review is the next one."""
        # The rounds the supervisor granted (#405) raise the limit of this PR only.
        t = TEXTS.texts(self.cfg.language)
        limit = self.cfg.max_review_rounds + pr.granted_rounds
        what = '`max_review_rounds`' + (t('granted_more', granted=pr.granted_rounds)
                                         if pr.granted_rounds else '')
        latest = current_round(pr.reviews)
        approved = (bool(latest) and latest[0]['source'] == 'agent'
                    and not pending_reviewers(latest) and round_verdict(latest) == 'approve'
                    and all(r['head_sha'] == pr.head_sha for r in latest))
        reason = pr.resync.get('reason') if pr.resync else None
        resynced = reason in (RESYNC_AFTER_APPROVAL, RESYNC_CONFLICTS)
        after_approval = not fix and not pr.rereview and (approved or resynced)
        number = counted_rounds(pr.reviews, **waiver(self.cfg, pr.fixes, pr.closures)) + 1
        if after_approval and not conflicts and reason != RESYNC_CONFLICTS:
            return t('sync_free')
        counts = {'counted': number - 1, 'number': number, 'limit': limit, 'what': what,
                  'left': limit - number}
        if after_approval:
            then = t('then_over' if number > limit else 'then_last' if number == limit
                     else 'then_left', **counts)
            return t('sync_conflicts_approved', then=then)
        which = t('which_fix' if fix else 'which_next')
        why = t('why_fix' if fix else 'why_conflicts' if conflicts else 'why_plain')
        where = t('where_over' if number > limit else 'where_last' if number == limit
                  else 'where_left', which=which, **counts)
        return t('sync_counts', which=which, why=why, where=where)

    def _do_sync(self, pr, fix_remove=None):
        """Merge the base branch into a conflicting PR. The implementer resolves the conflicts
        in the PR worktree, the dispatcher concludes the merge, pushes it and sends the PR back
        to review. No review record is written, so no round is spent.

        ``fix_remove``: the sync was started by a fix whose branch conflicts with the base
        (#250). Escalations remove these labels, and on success the labels stay as they are, so
        that the fix runs on the synced head on a later tick."""
        cfg, lb = self.cfg, self.cfg.labels
        t = TEXTS.texts(cfg.language)
        remove = [lb.review, lb.ready_to_merge] if fix_remove is None else fix_remove
        base = f'origin/{cfg.base_branch}'
        pending = self._take_pending_push(pr.number, pr.head_sha)
        if pending is not None:
            # A retry of a push that failed for a transient error of the remote (#645): the
            # merge already concluded, pushed again without a new turn.
            return self._resume_push(pending, pr.head_sha)
        key = self._pr_implementer(pr)
        if key not in cfg.agents:
            return self._escalate(
                pr.number, t('sync_unconfigured', branch=cfg.base_branch, agent=key),
                remove=remove, cls='configuration')
        if self._changed_implementer_refused(pr, key, remove):
            return
        if self._pr_grade_conflict(pr, remove):
            return
        agent = cfg.agent(key)
        issue, _ = self._issue_context(pr.issue)
        name = f'pr-{pr.number}'
        path = self.ws.existing_branch(name, pr.head_ref)
        if self.ws.head(path) != pr.head_sha:
            self.log('  head moved since the snapshot; retrying next tick')
            return
        # #1075: the groups of conditional instructions of the issue and those the PR added,
        # on the diff of the PR before the merge.
        selection = self._pr_conditional(pr, issue, path, 'sync', remove)
        if selection is None:
            return
        conditional = conditional_fragments(selection)
        # Git wants a committer even to start the merge: the implementer's, as for the commit.
        files = self.ws.start_merge(path, author=self._git_auth(agent.key, IMPLEMENT))
        if files is None:
            self.log(f'  the branch already contains {base}; waiting for GitHub to recompute')
            self.ws.remove(name)
            return
        target = self.ws.merge_head(path)
        listed = _format_conflicts((f, self.ws.base_commits(path, f)) for f in files)
        message = f'Merge {base} into {pr.head_ref}'
        tested = None
        grade_record = None
        if files:
            message += '\n\nConflicts resolved in:\n' + '\n'.join(f'- {f}' for f in files)

            # A failed sync is non-critical (#182) unless a file in conflict is sensitive: a
            # path of the review policy's sensitive level or of ``operator_only_paths``.
            sensitive = [f for f in files if self.cfg.review_policy.covers(f)
                         or self.cfg.merge.operator_only(f)]

            def fail(reason, detail='', cls=None):
                cls = cls or ('sync_sensitive' if sensitive else SYNC_FAILED)
                supervised, why = self._supervised(pr.number, cls, 'sync', pr)
                self._escalate(pr.number, t('sync_failed', branch=cfg.base_branch,
                                            reason=reason, listed=listed),
                               detail, remove=remove, cls=cls, supervised=supervised, why=why,
                               retry=None if supervised else self._retry_payload('sync', pr))
            reserved = [f for f in files if self.ws.cli_config_conflict(path, f)]
            if reserved:
                # Outside the sparse checkout (advisory GHSA-3xpr-v9h8-27jh): no file on disk
                # for the agent, and the dispatcher never stages one. A conflict of a file with
                # a directory (``.agents~HEAD``) too.
                return fail(t('sync_cli_config', files=', '.join(f'`{f}`' for f in reserved)),
                            cls='sync_sensitive')
            # The turn finds the instruction files of the base (#759): one in conflict is the
            # operator's to resolve.
            instructed = [f for f in files if instruction_file(f)]
            if instructed:
                return fail(t('sync_instructions',
                              files=', '.join(f'`{f}`' for f in instructed)),
                            cls='sync_sensitive')
            prompt = _template('sync', **prompt_values(cfg, conditional), repo=cfg.repo,
                               pr_number=pr.number,
                               issue_number=pr.issue,
                               issue_title=issue['title'], issue_body=issue.get('body') or '',
                               base_branch=cfg.base_branch, conflicts=listed,
                               test_cmd=cfg.test_cmd, language=cfg.language)
            grade_record = self._pr_grade_record(pr, issue_comments=issue['thread'])
            try:
                # The instruction files of the base, not those of the PR (#759).
                result, failure, used, tested, _ = self._write_turn(
                    agent, prompt, 'sync', path, f'pr-{pr.number}-sync',
                    where=(pr.number, 'sync'), instructions=True, grade=grade_record)
            except AgentError as exc:
                # An agent that could not start, even after its retry (#218), is a failure of
                # the tool, not a conflict to resolve: ``tool_failure`` prevails.
                return fail(t('sync_step_failed', failure=_failure_text(exc),
                              hint=self._log_hint(exc)), exc.tail,
                            cls=('configuration' if _cli_state_refused(exc)  # #517
                                 else TOOL_FAILURE if _start_failure(exc) else None))
            if result['status'] == 'blocked':
                return self._blocked(pr.number, used, result['blocked_reason'].strip()
                                     + t('sync_blocked', branch=cfg.base_branch)
                                     + listed, remove=remove, on_pr=True, step='sync',
                                     head=pr.head_sha)
            if failure:
                return fail(failure[0], failure[1],
                            cls=('instruction_files' if isinstance(failure, InstructionsChanged)
                                 else None))
            # The dispatcher started the merge and concludes it: an agent that committed, reset
            # or aborted it leaves a result that is not the reviewed branch plus the base.
            if self.ws.head(path) != pr.head_sha or self.ws.merge_head(path) != target:
                return fail(t('sync_merge_moved'))
            left = self.ws.conflict_markers(path, files)
            if left:
                return fail(t('sync_markers', files=', '.join(f'`{f}`' for f in left)))
            message = self._commit_message(agent, message, pr.issue)
        else:
            message += f'\n\nRefs #{pr.issue}\n'
        auth = self._git_auth(agent.key, IMPLEMENT)
        head = self.ws.commit_all(path, message, author=auth)
        self._bind_tested(tested, path, head)
        # The branch never differs from the base under protected_paths, and neither may the merge:
        # from the commit merged (``target``), the one the push checks again (advisory
        # GHSA-3xpr-v9h8-27jh), not ``origin/<base>``, which a fetch may move.
        protected = self._protected_changes(path, since=target, until=head)
        if protected:
            return self._escalate_protected(
                pr.number, protected, remove=remove,
                operator_step=latest_operator_step(pr.meta, pr.fixes))

        # The record of the sync is prepared before the push, and kept with the merge when the
        # push fails twice for a transient error of the remote: a retry pushes it again and
        # records it, without a new turn, after a restart too (#645).
        # A file the base removed and the resolution keeps is pointed out (#662).
        restored = self.ws.restored_files(path, pr.head_sha, head) if files else []
        record = self._sync_record(pr, agent, target, head, files, listed,
                                   (result, used) if files else (None, None), fix_remove,
                                   restored=restored, grade=grade_record)
        return self._push_step(PendingPush('sync', pr.number, {'head': pr.head_sha}, name,
                                           str(path), head, pr.head_ref, agent.key,
                                           {'record': record, 'checked': [target],
                                            'remove': list(remove)}), auth=auth)

    def _sync_record(self, pr, agent, target, head, files, listed, turn, fix_remove,
                     restored=(), grade=None):
        """The record of the sync of ``pr``: the merge of ``target`` into its branch, new head
        ``head``, with the conflicts in ``files`` (``listed``) that the agent's ``turn``
        (``(result, used)``) resolved, and the files the base removed that the resolution keeps
        (``restored``, #662), pointed out as the generated files of #627. What
        ``_publish_sync_record`` publishes after the push,
        all JSON (#645): ``body``, the comment, the agent's with ``files``, otherwise the
        dispatcher's with its ledger ``event``; the ``labels`` to change (None when a fix waits
        for the sync) and the reason to ``supersede`` the receipts of a ready PR, or None."""
        cfg, lb = self.cfg, self.cfg.labels
        t = TEXTS.texts(cfg.language)
        base = f'origin/{cfg.base_branch}'
        result, used = turn
        then = t('sync_review' if fix_remove is None else 'sync_fix')
        text = (f'\n## {t("sync_title", branch=cfg.base_branch)}\n\n'
                + t('sync_text', base=base, target=target[:12], head=head[:12], then=then,
                    note=self._sync_rounds_note(pr, bool(files), fix_remove is not None))
                + '\n\n')
        record = {'event': None, 'labels': None, 'supersede': None,
                  'log': f'  merged {base} into {pr.head_ref}: {head[:12]}'}
        if files:
            text += (t('sync_resolved') + f'\n\n{listed}\n\n{result["summary"].strip()}')
            kept = [{'path': name, 'reasons': ['restored']} for name in restored]
            if kept:
                text += '\n\n' + render_generated(kept, cfg.language)
            # Who resolved the conflicts wrote code on the PR: the marker keeps its profile,
            # so a later change of configuration cannot make it a reviewer of its own code.
            # ``from``: the head it synced, which a fix waiting for it recognizes (#250).
            # ``grade``: the PR work grade decided for the sync (ADR 0010, §5.2, §5.5, #1103).
            payload = {'head_sha': head, 'from': pr.head_sha,
                       'profile': self._profile(agent.key, 'write', used),
                       **skipped_models(used), **generated_record(kept)}
            if grade is not None:
                payload['grade'] = grade
            record['body'] = publishable(self.runner.header(used) + text, 'sync', payload)
        else:
            # A sync without an agent is an event, not a turn (#133).
            record['event'] = {'base': target, 'head': head, 'previous_head': pr.head_sha}
            record['body'] = publishable(dispatcher_header() + text + t('sync_clean'))
        if fix_remove is None:
            # A ready PR whose merge is the operator's (#248) loses the dispatcher's label too.
            record['labels'] = {'add': [lb.review],
                                'remove': [lb.ready_to_merge, lb.changes, *self._released(pr)]}
            if lb.ready_to_merge in pr.labels:
                # The new head voids the receipt of the promotion (#135).
                record['supersede'] = self._merge_texts()('supersede_sync', head=head[:12])
        return record

    def _publish_sync_record(self, number, name, agent_key, record):
        """Publish the ``record`` (``_sync_record``) of the sync of PR ``number`` just pushed
        from worktree ``name``; then back to review (``_do_sync``)."""
        if record['event'] is None:
            self._as(agent_key, PR_COMMENT).comment(number, record['body'])
        else:
            self._ledger_event(number, 'sync', **record['event'])
            self.gh.comment(number, record['body'])
        if record['labels'] is not None:
            self.gh.edit_labels(number, add=record['labels']['add'],
                                remove=record['labels']['remove'])
            if record['supersede'] is not None:
                self._supersede_receipts(number, record['supersede'])
        self.ws.remove(name)
        self.log(record['log'])
