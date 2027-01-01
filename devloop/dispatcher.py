"""The dispatcher: reads GitHub state, plans the next steps, runs them.

State lives on GitHub only (labels plus hidden markers in comments), so a tick can crash at any
point and the next one resumes.

Identities: with GitHub Apps configured (``apps``), the dispatcher acts with its own app and each
agent with its own, and every record is bound to the identity that may write it: a PR to its
implementer's app, a review to its reviewer's app, a CI verdict to the dispatcher's app. Without
an app an actor uses the ambient ``gh`` login, and its records must come from ``trusted_users``.

Issue  agent:ready ─► agent:working ─► PR opened
PR     agent:review ─► (CI fail | request_changes) ─► agent:changes ─► agent:review ─► …
                   └─► approve ─► agent:ready-to-merge ─► merged (a human, or devloop, #172)
       any step can escalate to agent:needs-operator.

Readiness is bound to the approved commit: a PR is promoted only if its head is still the
reviewed commit and CI passed. A ready PR whose head moves, or whose CI is running again, goes
back to review (to agent:changes when CI fails on it).

A PR in review or ready that conflicts with the base branch is neither reviewed nor promoted: a
``sync`` merges the base into it, with the implementer resolving the conflicts, and sends it
back to review. A sync is not a review round.

Review level (``policy``): every agent review, CI round and promotion records a receipt of the
running dispatcher's review policy for the head, with the reviewers the level requires: one at
level 1, at level 2 the first pair of the pool that is independent (#111). A round is one
evaluation of a head: a CI failure, or one review by each required reviewer, run one per action
and applied together once all are in, so that a single fix receives every open finding. A PR
whose pool has not enough independent reviewers goes to agent:needs-operator. A round is promoted
only if every required reviewer approved the head with the receipt recomputed just before,
otherwise a new review is needed.

Base advancing (#160): a receipt that differs only in the commit of base still holds, both to
join an open round and to promote, if no commit of the base branch in between touched a file of
the PR's diff (``_base_check``). An open round abandoned only because the base touched the PR
is replaced by a new one and does not count against ``max_review_rounds`` (``counted_rounds``).

Resync after approval (#235): when the latest round approved a head and the PR's head differs
from it only by merges of the base branch that git concludes without conflicts
(``Workspace.clean_resync``), the review of the new head records ``resync`` and does not count
either. A sync whose conflicts an agent resolved changes the PR's content: its review records ``resync``
with the reason ``resync_conflicts`` (#458), runs also beyond ``max_review_rounds`` and counts
only if it does not approve. Nor does the new review of an approved head whose approval a dispatcher ``stale`` policy record
revoked because the base touched the PR (#252, ``base_revocation``): it records ``resync`` with
the reason ``base_changed``.

Level 0 (#107) needs no review: when a trusted user's label allows it and the whole diff is in
the operator's allowlist, the head goes to ready-to-merge once every expected check run
succeeded on it, no finding is open and no trusted user's request for changes stands.

Findings (#110): every blocking finding has an owner, ``round/reviewer/ID``. Only its owner
closes it in a later review; the dispatcher closes CI findings when CI passes on the current
head, and a trusted user can close any finding with ``/devloop finding <key> resolved|withdrawn
<reason>``. Both closures are dispatcher ``finding`` records. An approval is not promoted while
another owner's finding is open.

Readiness check (#114, with ``preflight`` configured): before ``implement`` a read-only agent,
other than the implementer, checks on a checkout of the base branch that the issue can be
implemented in one run. Its outcome is a ``preflight`` record on the issue, bound to the hash of
the title, the body and the trusted comments, and reused while that hash holds. A failed check
holds also only until someone who may admit the issue adds agent:ready again, and, when a gap
depends on the base branch, only for the commit it ran on (#270). An issue that is
not ready goes to agent:needs-operator; the check removes that label only if it added it itself.

Conclave (#141, with ``conclave`` configured): an issue or PR in agent:needs-operator whose latest
escalation is a block (an implementer or fixer that stopped as ``blocked``, a review round whose
verdict is ``needs_operator``) gets one conclave of three distinct agents: the one that stopped
proposes one resolution, the other two vote on exactly that text, bound by its hash. Each call is
a ``conclave`` action with a slot of its own; the outcome (``UNANIMOUS``, ``BLOCKED``,
``RESERVED``) is a dispatcher ``conclave`` record bound to the block, the content and the head.
The labels stay: the escalation is still the operator's (``dispatch_conclave``).

Advisory review (#369, with ``review_policy.advisory_reviewer``): a devloop PR in
agent:needs-operator gets, once per head, one ``advisory`` action: a read-only turn of that agent,
published as a native ``COMMENT`` review with its identity, and the dispatcher's summary with the
opinion, also added to the current receipt of the same head. No round, no finding, no label, no
promotion; a failure is never escalated, and a publication left halfway resumes on a later tick
without a new turn (``dispatch_advisory``).

Start order (#146): ready issues start by priority (``priority:high``, ``normal``, ``low``; a
``priority_labels`` label counts as high), then by the oldest current ``agent:ready``, then by
number. A priority label counts only if a trusted user added it.

Dependencies (#277): a ready issue with a native "blocked by" dependency on an open issue is
neither checked nor implemented, and takes no slot; it becomes eligible by itself once the last
block closes. A supervisor's ``/devloop retry`` of a blocked issue's step waits the same way,
unspent. A block counts only if the login that added it (the latest timeline event) may
admit the issue (``_admitters``); any other is ignored and logged. With the same priority, an
issue that blocks other ready issues starts first. The issues of the queue on a dependency cycle
do not start, and the dispatcher reports the cycle once on each of them (``cycle`` record),
without labels: once the cycle is gone, they start as usual. A trusted block closed for a reason
other than completed (#671, ``dropped_block``) does not release the issue: it waits, and the
``prerequisite_dropped`` action escalates it to the operator (a critical class), as it does with
a retry or an extension that would run the issue's step, which does not run. A ready issue
blocked by an open issue of the repository that nobody is doing is only shown, as an orphan
prerequisite (``_orphan_prerequisites``), by ``devloop status`` and ``devloop watch``.

Missing prerequisites (#672): a failed readiness check whose gaps all name a prerequisite with
the number of its issue, or an implementer that stops naming one, adds no escalation: the
dispatcher writes a ``prerequisite`` record and adds the issues as "blocked by"
(``_add_prerequisites``), within ``MAX_ACTIVE_PREREQUISITES`` and ``MAX_ADDED_PREREQUISITES``.
Such a block counts only with that record. An implementation stopped so keeps
``agent:working`` and waits for its blocks (``_prerequisite_wait``, ``Snapshot.base_waits``).
A prerequisite named only in words is a ``prerequisite`` escalation, non-critical.

Supervisor labels (#178): with ``roles.supervisor`` and its GitHub App (the agent's app, or
with ``[roles.supervisor]`` as a table the role app ``[apps.supervisor]``, #408),
``agent:ready`` and the priority labels count also when the supervisor's app added them, but
only on issues opened by a trusted user or by one of devloop's apps (``label_admitters``). On anyone else's issue only a
trusted user's label counts. The issue text stays trusted only while no one outside
``trusted_users`` edits it after the label. The coordinator's labels (#528, #595) and its
app among devloop's left with the coordinator role (ADR 0013, step 5, #963): its identity is
anyone else's, and an issue it opened is an untrusted author's.

Authorization (#943, ADR 0013, point 1): the supervisor's ``agent:ready`` on an issue it opened
is its own authorization, which admits the issue only with a readiness check and with its reason
in a comment written after the latest change of the text (``_ready_admitters``); otherwise it is
ignored and logged. A readiness check that declares the trust policy or the powers of a role
touched sends such an issue to agent:needs-operator (``_supervisor_gate``), unless a trusted
user queued it or, with ``trust_policy`` ``covered``, the operator approved it with a
``/devloop approve`` that counts (#644). The coordinator's ``/devloop authorize`` (#607), its
record and ``agent:needs-coordinator`` left with the coordinator role (ADR 0013, step 5, #962).

Parallel actions (#176, ``max_parallel_actions`` above 1): the actions of a tick on different
issues and PRs run at once, up to that many (``schedule``). Actions on the same number, or on a
PR and its issue, run one after the other in plan order; a global action (``GLOBAL_ACTIONS``)
or a merge runs alone. Each log line carries the number of its action (``TickLog``), a failed action does
not stop the others, and a review action at level 2 runs together every reviewer its round
still waits for.

Continuous mode (#227, ``devloop run`` with ``max_parallel_actions`` above 1, ``Workers``): no
barrier at the end of a tick. A tick plans and starts actions in the free slots, without waiting
for them; the loop runs the next tick as soon as one ends, or as news on GitHub arrive while a
slot is free. The issues and PRs of the running actions are left out of the plan (``plan``'s
``busy``), so no two actions on the same number overlap, and a global action starts only when
nothing runs, alone (``admit``). A merge runs in a lane of its own (#264, ``MERGE_LANE``): one
at a time, alongside the actions on other numbers. ``devloop tick`` keeps the barrier.

Merge (#172, ``[merge]``): with ``mode = "off"`` (the default) a person merges. With ``strict``
the dispatcher merges a ready PR, with the local ``gh`` login and ``--match-head-commit``, once
every merge directive holds again just before the merge: the conditions of the promotion, CI
``pass``, ``MERGEABLE`` and ``CLEAN``, neither ``agent:needs-operator`` nor ``agent:merge-hold``.
``auto`` adds ``/devloop hold <reason>`` and ``/devloop release`` from the supervisor's identity
or a trusted user. A level override or an operator-only path can only make the mode stricter.

Operator merge (#248): a ready PR that devloop does not merge (mode ``off``, a level ``off``, an
operator-only path) gets ``agent:needs-operator`` and an ``operator_merge`` notice, one comment
per head, edited when the head is promoted again, that says why (``_do_operator_merge``). That
label, and only while the notice of the current promotion is the latest of the dispatcher's
and the dispatcher added it after the notice, does not stop devloop
(``_operator_merge_owned``): the PR is synced, its CI checked, and when its readiness decays the
dispatcher removes the label with ``agent:ready-to-merge``. When the reasons, recomputed on the
current configuration, are none (#673), it removes the label alone and edits its notice
(``_do_operator_release``): the merge passes to devloop. Any other ``agent:needs-operator``,
or the name it had before #248 (``config.LEGACY_NEEDS_OPERATOR``), hands the PR or the issue
to the operator as before.

Merged issues (#228): after a merge the dispatcher closes the PR's issue itself, with a
``closed`` record, and removes ``agent:ready``: the keywords "Closes #N" have no effect when the
merger's app merges. An issue already closed is left alone. A ready issue that a merged devloop
PR resolved is never checked nor implemented again: it becomes a ``merged_issue`` escalation,
non-critical (``_do_merged_issue``).

Escalation classes (#182, ``supervision``): every escalation records its class. In ``auto`` a
non-critical one (``tool_failure``, ``preflight_default``, ``sync_failed``, ``push_failed``)
goes to agent:needs-supervisor, unless something makes it critical (``_supervised``), and the
supervisor's identity or a trusted user decides it with ``/devloop retry``, ``/devloop
accept-defaults``, ``/devloop decide <text>`` or ``/devloop escalate <reason>``
(``_do_supervise``). Critical and unknown classes always go to agent:needs-operator. On an item
in agent:needs-operator a trusted user may use ``/devloop retry`` on an escalation that records
its step, and ``accept-defaults`` or ``decide`` on a ``preflight_default`` check (#321,
``_operator_command``); a command that does not apply is answered with the way to resume.

Requested fixes (#195): ``/devloop fix`` from a trusted user or the supervisor's identity, on a
PR in agent:review or agent:changes, runs a fix of the current head with the rest of the comment
as a requirement, without a review and without a round (``_do_requested_fix``). One such fix per
head: a later command on the same head counts only after a new commit (``_fix_requests``).

CI of a new head (#263, ``[ci]``): with ``local_tests`` other than ``full``, a PR in agent:review
whose head has no CI is treated for ``grace_minutes`` after its push as if its CI were pending
(``_ci_wait``): the push the dispatcher recorded, else the commit date. Then the full suite runs
locally, as before, unless a CI is expected (#788, ``_ci_expected``): the base branch requires
checks, a workflow runs on ``pull_request`` towards it, an earlier head of the PR had CI, or
that evidence cannot be read. Then, with any ``local_tests``, ``none`` counts as ``pending``:
neither promotion nor merge, and after ``required_timeout_minutes`` the PR is escalated
(``ci_missing``). Otherwise ``none`` counts as a CI absent, for the promotion as for the merge.
A head that conflicts with the
base is never waited for nor escalated (#392): GitHub runs no ``pull_request`` workflow on it, so
the sync, or the fix that aligns the branch with the base, starts at once.

Review during the CI (#271): a review starts with the CI of the head pending, or within that
window, without the full suite locally; its record says CI ``pending``. The approval is promoted
only once the CI of the same head passes, replayed without a new review (``_approval_current``);
a CI that fails joins that same round as a ``ci`` finding (#359, ``ci_joins_round``), voids the
approval and makes the round's verdict ``request_changes``, without a round of its own. An
approval that saw no CI, on a head still without CI past the window, gets the full suite
locally before its promotion (``_do_apply_review``). A request for changes made before the CI
was known waits for that CI in agent:changes (``changes_before_ci``): a failure joins that same
round as a ``ci`` finding (#352, ``ci_joins_round``), without a round of its own, so that one
fix answers both.

Final part of the CI (#882, ``[ci] final_workflow``): when a head meets every condition of its
promotion (the quorum's approval with the CI of the round passed, or those of level 0), the
promotion runs that workflow with ``workflow_dispatch`` on the PR's branch instead
(``_final_ci_passed``), once per repository, PR, workflow and head: the intent is recorded in the
journal before the dispatch is sent, and never sent again (``_dispatch_final``). The snapshot
folds the run into the checks of the head (``_fold_final_ci``): running, the approval waits as
for a CI pending; failed, it is a ``ci`` finding as any CI failure; passed, the promotion goes
on. Without a run ``required_timeout_minutes`` after the intent, the PR escalates
``ci_missing``. A ready PR whose head has no run of it goes back to review, and a merge checks
it again. Without the key nothing changes.
"""

import functools
import hashlib
import json
import os
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, is_dataclass, replace
from datetime import datetime
from pathlib import Path

from . import agentlabels
from .agentchoice import (in_effect, mismatch_lines, pr_changes, pr_implementer,
                          pr_implementers, replaced_profiles)
from .agents import (TAIL_LINES, AgentError, AgentRunner, ModelsUnavailable, ModelUnavailable,
                     NoOutput,
                     PermissionDenied, TurnCancelled, background_unfinished, denied_retry_note,
                     turn_effort)
from .apps import CONTROL_PLANE, DISPATCHER, ISSUE_COMMENT, PR_COMMENT, SUPERVISOR, app_login
from .authorization import changed_since, text_hash
from .budget import BUDGET, OUTSIDE, BudgetRefused, extension_text
from .budget import of_issue as budget_of_issue
from .budget import reserve as budget_reserve
from .budget import status_lines as budget_status_lines
from .choice import REVIEWERS, issue_choice_line, pr_choice_line
from .reviewerchoice import MARKER_FIELD as REVIEWER_CHOICE_FIELD
from .reviewerchoice import effect_set as reviewer_effect_set
from .reviewerchoice import status_lines as reviewer_status_lines
from .reviewerchoice import valid_set as valid_reviewer_set
from .config import (ACTION_KEYS, INSTALL_ROOT, LEGACY_NEEDS_OPERATOR, ConfigError, key_role,
                     quota_group_of)
from .quota import EXHAUSTED as QUOTA_EXHAUSTED
from .quota import FAILURES as QUOTA_FAILURES
from .quota import parse_iso as quota_parse_iso
from .quota import PARSER_FIX as QUOTA_PARSER_FIX
from .quota import RESOLUTION as QUOTA_RESOLUTION
from .quota import readers as quota_readers
from .quota import STALE as QUOTA_STALE
from .unavailability import QUOTA
from .context import (_cli_state_refused, _content_refused, _describe_bases, _failure_text,
                      label_styles,
                      _open_findings_reason, _worktree_config_refused, _worktree_refusal,
                      _render_issue_comments, both_labels_warning, delegated_decisions,
                      format_delegated_decisions, issue_decisions,
                      label_transition, refused_approvals, transition_labels)
from .dispatch_actions import ActionsMixin, Models, PendingPushes, ready_approval, rerun_of
from .dispatch_advisory import AdvisoryFailures, AdvisoryMixin, AdvisoryResults
from .dispatch_base import (BaseInstructions, BaseMixin, InstructionsChanged, MainAlerts,
                            _of_check)
from .agentdefault import Store as AgentDefaults
from .dispatch_choice import ChoiceMixin, ChoiceResume, ChoiceStart
from .dispatch_conclave import ConclaveMixin
from .dispatch_default import DefaultMixin
from .dispatch_integrity import IntegrityMixin
from .dispatch_merge import MergeMixin
from .dispatch_preflight import PreflightMixin
from .dispatch_supervision import TEXTS as SUPERVISION_TEXTS
from .dispatch_supervision import SupervisionMixin, UntrustedChange
from .waits import Episodes, WaitsMixin
from .generated import changed_by_tests, generated_files
from .github import (GitHubError, GitHubNotFound, GitHubDuplicate, GitHubUncertain, author_login,
                     dropped_block)
from .grade import GRADE_LABEL_COLORS
from .i18n import ENGLISH, Catalog
from .journal import TEXTS as JOURNAL_TEXTS
from .journal import (CLOSED, MERGED, RECONCILE_COMMAND, JournalError, TurnBlocked, blocked_text,
                      reconcile_command)
from .diskspace import MIB as DISK_MIB
from .diskspace import Reservations as DiskReservations
from .diskspace import mib, used_bytes
from .housekeeping import WORKTREE
from .ledger import (LedgerError, attempt_branch, comment_ref, entries, fix_register,
                     open_turns, parse_branch)
from .localtests import (Slot, Waited, environment_print, free_jobs, module_command,
                         parallel_runner, reusable, runner_command, select_modules)
from .notify import PART, Notice, tell
from .markdown import (COMMAND_MALFORMED, UNKNOWN_VERSION, carries_record, devloop_version,
                       dispatcher_header,
                       publishable, read_marker,
                       render_cycle, render_escalation, render_operator_merge,
                       render_prerequisite,
                       render_operator_release, resume_text)
from .mergereserve import format_lines as merge_reserve_lines
from .redact import without_host_details

_UNSET = object()
from .activity import iso, restart_line
from .operatorstep import CONFIRM_COMMAND as OPERATOR_STEP_DONE
from .operatorstep import origin as operator_step_origin
from .operatorstep import quoted as quoted_operator_step
from .operatorstep import render_protected
from .outbox import SENT as PUBLISHED, describe as outbox_describe
from .pin import (HAND_PIN, PREFIX, CheckFailed, PinError, PinHeld, Repinned, ScanFailed,
                  SmokeError, held_prs, public_reason)
from .planning import (BASE_CHANGED, MERGE_LANE, MERGING, PREREQUISITES_CLOSED,
                       RESYNC_AFTER_APPROVAL,
                       RESYNC_CONFLICTS, PullRequest, Snapshot,
                       admit, changes_before_ci, ci_unknown, counted_rounds,
                       implementer_decision, issue_priority,
                       label_names, numbers_of, operator_blocked, operator_held,
                       pending_reviewers, plan, pr_counts, queue_lines, round_reasons,
                       runs_issue_step, schedule, start_order, waived_rounds, waiver,
                       zero_labels_hold)
from .policy import (BINDING, MAX_LISTED_PATHS, agent_profile, differences, model_name,
                     profile_of, receipt_of)
from .ports import Backend, Tracker, summarize_checks
from .schema import without_blank_declarations
from .review import (CI, FINDING_COMMAND, INTEGRITY, OPERATOR, UNPROVEN, current_round,
                     finding_commands,
                     finding_key, flow_verdict, only_ci, open_findings, owner_of, round_verdict,
                     trust_policy_parts)
from .supervision import (ACCEPT_DEFAULTS, BUDGET_GRANTABLE, CI_RESUME, DECIDE,
                          PREPARE_FAILED, PREREQUISITE_DROPPED, PUSH_FAILED, RETRY,
                          ROUND_GRANTABLE, TOOL_FAILURE, UNCERTAIN_TURN, command_line,
                          operator_rounds_text, supervisor_command)
from .testcost import FULL, PREPARE, RETRY, SELECTION
from .testcost import cpus as allowed_cpus
from .testcost import load_per_cpu
from .testcost import merge as merge_measures
from .testcost import exceeded as cost_exceeded
from .testcost import run_record as cost_run
from .tickreads import TickReads
from .turnunit import TurnNotClosed
from .visual import ATTACH, IMAGE_INPUT, clear, materialize, prompt_section
from .visual import Snapshots as VisualSnapshots
from .conditional import Selections as ConditionalSelections
from .conditional import Unsaved as ConditionalUnsaved
from .conditional import active_groups as active_conditional
from .conditional import describe as describe_conditional
from .conditional import documents as group_documents
from .conditional import extend as extend_conditional
from .conditional import freeze as freeze_conditional
from .conditional import instructions as conditional_fragments
from .conditional import verifiable_rules
from .visualci import REVIEW as VISUAL_REVIEW
from .visualci import materialize as materialize_comparison
from .visualci import prompt_section as comparison_section
from .workspace import (CANCEL_POLL_SECONDS, CLI_CONFIG, PrepareFailed, TransientPushError,
                        WorkspaceError)

# The colours of the labels of the review level, of level 0 and of the priorities; their
# descriptions, in the project's ``language`` (#635), are ``label_*`` of ``TEXTS``.
LEVEL_LABEL_COLOR = '5319e7'
# How many prerequisites outside the queue a snapshot reads at most to follow the dependencies
# of the ready issues (#277): beyond them, cycles are not looked for.
MAX_DEPENDENCY_READS = 50
# The "blocked by" the dispatcher adds to one issue for its missing prerequisites (#672, the
# operator's decision on the issue): at most so many open together, and at most so many added in
# all, those added again included. Beyond either the escalation of before stays. Constants of
# the code.
MAX_ACTIVE_PREREQUISITES = 3
MAX_ADDED_PREREQUISITES = 5
# The worktree of an implementation, the only one whose regenerable directories the recovery of
# disk space may remove (#1255).
ISSUE_WORKTREE = re.compile(r'issue-(\d+)')
# The dropped publications one alert lists at most (#397): the others are in the local log.
MAX_DROPS_LISTED = 30
PRIORITY_LABEL_COLORS = {'priority:high': 'b60205', 'priority:normal': 'c2e0c6',
                         'priority:low': 'c5def5'}
ZERO_LABEL_COLOR = 'c5def5'
# The texts the dispatcher composes itself, in the project's ``language`` (#635): the warnings
# on ``[run].alert_issue``, the escalations and records of this module, the descriptions of the
# labels. English for a language without translation; markers, commands and labels are the same
# in every language. ``field_*``: the fields of a policy receipt whose differences void an
# approval.
TEXTS = Catalog(
    en={
        'label_level': 'devloop: the PR requires a review of level 2',
        'label_zero': 'devloop: level 0, no review if the diff is in the allowlist',
        'label_priority_high': 'devloop: high priority, starts before the other ready issues',
        'label_priority_normal': 'devloop: normal priority (implicit)',
        'label_priority_low': 'devloop: low priority, starts after the other ready issues',
        'label_grade_small': ('devloop: small work grade (overrides preflight and diff, subject '
                              'to §5.3 exceptions)'),
        'label_grade_normal': 'devloop: normal work grade (overrides preflight and diff)',
        'label_grade_large': 'devloop: large work grade (overrides preflight and diff)',
        'field_pr': 'PR',
        'field_base': 'base commit',
        'field_head': 'head',
        'field_policy': 'policy version',
        'field_level': 'level',
        'field_reviewers': 'required reviewers',
        'field_profiles': 'identity, model, effort or arguments of the reviewers',
        'kept_binary': 'binary',
        'kept_more': '- … and {more} more files',
        'kept_text': ('\n\nThe timed-out turn left uncommitted changes: {files} files, +{added} '
                      '−{removed} lines. devloop did not commit them: it saved them as evidence '
                      'in `{file}` in `{logs}`. A retry of the same step reapplies them to the '
                      'new worktree before starting the agent; if they do not apply, it passes '
                      'them to the agent in the prompt.\n\n'),
        'push_kept': ('\n\nThe push of the branch failed twice for a transient error of GitHub '
                      '(a 5xx answer or a connection lost). The commits of the turn are kept '
                      '(`{commit}`): `/devloop retry` pushes them again, without a new turn, and '
                      'completes the step; on a PR whose branch got the push anyway, the retry '
                      'only completes it.'),
        'publication_kept': ('\n\nThe turn and its tests are done, and its commit is kept '
                             '(`{commit}`) with what the step publishes: `/devloop retry` '
                             'resumes the publication without a new turn, after the checks of '
                             'the veto and of the protected paths of now; a branch or a PR '
                             'that GitHub got already is not published twice.'),
        'rounds_more': ' plus {granted} granted',
        'rounds_counted': 'Rounds counted against the limit ({count} of {limit}, '
                          '`max_review_rounds`{more}):',
        'rounds_none': '- none',
        'rounds_free': 'Not counted:',
        'rounds_delegation': ('The conditions of the delegation of the rounds are verified: the '
                              'supervisor may grant another round to this PR with `/devloop '
                              'grant-round <reason>`, where the reason reports or cites the '
                              'analysis of the causes.'),
        'untrusted_no_label': 'no label `{label}` added by a trusted user',
        'untrusted_text': 'the text was changed by `{who}` after the label `{label}`',
        'untrusted_title': 'the title was changed by `{who}` after the label `{label}`',
        'review_no_reviewer': 'the review of round {round} does not record the reviewer',
        'review_other_owners': ('the review of round {round} of `{owner}` attributes findings to '
                                'others: {keys}'),
        'supervisor_cap_title': 'Authorization of the supervisor refused',
        'supervisor_cap': ('The `{label}` of `{by}` does not put this issue, which the '
                           'supervisor opened, in the queue: the authorizations of the supervisor '
                           'of {day} (UTC) already reached their daily cap, {cap} '
                           '(`[delegations] max_authorizations_per_day` in force, ADR 0013). The '
                           'label is removed and the issue does not start. The count starts again '
                           'the next UTC day: then the supervisor may add `{label}` again; a '
                           'trusted user may add it at any time.'),
        'pin_check_title': 'Failed auto-pin',
        'pin_check_text': ('The copy of `{ref}` at commit `{sha}` did not pass the check before '
                           'the smoke test. `current` stays on the previous copy, the pin '
                           'request is cancelled and the loop goes on with the running copy.\n\n'
                           'Reason: `{reason}`\n\n'
                           'The pin starts again with a new commit of `{ref}` that touches the '
                           'installation, or by hand (`devloop pin`) after fixing the cause. '
                           '`devloop status` shows the reason until a pin succeeds.'),
        'pin_smoke_title': 'Auto-pin refused by the smoke test',
        'pin_smoke_text': ('The copy of `{ref}` at commit `{sha}` did not pass the smoke test at '
                           'step `{step}`. `current` stays on the previous copy, the pin request '
                           'is cancelled and the loop goes on.\n\n'
                           'The detail is in the local log; the refused copy stays in '
                           '`rejected-{sha}` in the state directory, for the analysis.'),
        'unexpected_error': 'unexpected error of the dispatcher ({error})',
        'log_hint': ' Local log: `{name}` in `{logs}`.',
        'tail_hint': (' The last lines of the output (at most {lines}, without secrets or '
                      'absolute paths) are at the bottom of the comment.'),
        'step_failed': 'The step `{step}` failed: {failure}{hint}',
        'advisory_held': ('\n\nThe advisory review of head `{head}` stays suspended until the '
                          'story covers the turn. A new head does not stay suspended in silence: '
                          'its advisory review is tried again and, if refused, reported with '
                          'another escalation.'),
        'cli_state': ('\n\nThe directories of the CLIs of the agent user, or the root of its '
                      'home, hold an entry devloop does not admit (#517, #792). With the loop '
                      'stopped, the operator removes it as the agent user and looks for the turn '
                      'or the tests that wrote it, or adds it to the list with a PR, as in '
                      '`ops/host/migrate.md`, sections "Directory delle CLI con lo sticky bit '
                      '(#517)" and "La home sigillata e cron e at dell\'utente degli agent '
                      '(#792)".'),
        'content_refused': ('\n\nThe provider refused the content of the turn (#777): not an '
                            'unavailability of the model, which devloop does not remember as '
                            'such. The refusal is not deterministic, but on the same change it '
                            'may repeat: whoever handles the escalation decides whether to '
                            'retry.'),
        'worktree_config': ('\n\nThe working directory of the turn holds configuration of the '
                            'agent CLIs that devloop could not move out of it (advisory '
                            'GHSA-3xpr-v9h8-27jh). With the loop stopped, the operator removes '
                            'it from the worktree and looks for the turn or the commit that '
                            'wrote it; the earlier entries are in the logs, under `cli-config/`.'),
        'drop_line': '\n- `{pub}`: {what}, by `{actor}`: {reason}',
        'drops_more': '\n- … and {more} more, listed in the local log',
        'drops_title': 'Dropped publications',
        'drops_text': ('The outbox of the publications dropped these writes: they were not '
                       'published on GitHub and will not be.{listed}\n\n'
                       'The body of each stays in the journal of the turns (`turn-journal.jsonl` '
                       'in the state directory), with its id: it must be published by hand, if '
                       'still needed.'),
        'journal_title': 'Journal of the turns near its limit',
        'journal_text': ('The journal of the turns (`turn-journal.jsonl` in the state directory) '
                         'is {size} bytes, {percent}% of the limit of {limit} bytes '
                         '(`journal_max_mib`). Beyond the limit the journal does not load and '
                         'accepts no event: no turn starts until the operator raises the limit. '
                         'devloop removes nothing from it and does not compact it. This warning '
                         'is published once per threshold.'),
        'test_cost_title': 'Cost of the local tests beyond its thresholds',
        'test_cost_text': ('A local test command of the dispatcher (`{category}`{where}) went '
                           'beyond thresholds of `[test_cost]`:{lines}\n\n'
                           'Measures of the run: duration {duration} s; sampled peak of the '
                           'memory of its processes {peak} of the RAM (coverage `{coverage}`); '
                           'load per CPU before {load_before}, highest {load_max}, after '
                           '{load_after}; memory available before {mem_before}, after '
                           '{mem_after}.\n\n'
                           'An alert to the supervisor, not a stop: the queue goes on. Each kind '
                           'is alerted once in {window} hours.'),
        'test_cost_where': ', #{number}',
        'test_cost_duration': ('\n- `duration`: {percent}% of its time limit '
                               '(`test_timeout_seconds`)'),
        'test_cost_growth': ('\n- `growth`: {percent}% longer than the median of the comparable '
                             'runs'),
        'test_cost_memory': '\n- `memory`: sampled peak at {percent}% of the RAM',
        'test_cost_signal_shell': ('\n- `signal`: `{signal}` terminated the shell of the '
                                   'command, established'),
        'test_cost_signal_process': ('\n- `signal`: `{signal}` terminated a process of the '
                                     'tests, established (its exit status, seen before its '
                                     'parent collected it)'),
        'test_cost_signal_hint': ('\n- `signal`: `{signal}`, a hint of the shell (exit status '
                                  '128 + N), not established'),
        'test_cost_oom': ('\n- `oom`: the OOM killer of the kernel killed {count} processes on '
                          'the host during the run, of the tests or not: the count of the kernel '
                          'does not say whose'),
        'test_cost_oom_unit': ('\n- `oom`: the OOM killer of the kernel stopped the unit of the '
                               'command (`Result=oom-kill`): which limit made it act, the one '
                               'of the turn (`TURN_MEMORY_MAX`) or the one shared by the turns '
                               'of the host (`TURNS_MEMORY_MAX`), is not established'),
        'test_cost_oom_unit_turn': ('\n- `oom`: the OOM killer of the kernel stopped the unit of '
                                    'the command (`Result=oom-kill`), over the memory limit of '
                                    'the turn'),
        'test_cost_oom_unit_turns': ('\n- `oom`: the OOM killer of the kernel stopped the unit '
                                     'of the command (`Result=oom-kill`), over the memory limit '
                                     'shared by the turns of the host (`TURNS_MEMORY_MAX`), not '
                                     'over the one of the turn: the kernel stops the turn with '
                                     'the largest process, which may not be the one that went '
                                     'over it'),
        'test_cost_oom_unit_host': ('\n- `oom`: the OOM killer of the kernel stopped the unit '
                                    'of the command (`Result=oom-kill`) because the memory of '
                                    'the whole host ran out (a global OOM), not over the memory '
                                    'limit of the turn nor over the one shared by the turns of '
                                    'the host (`TURNS_MEMORY_MAX`): the kernel stops the process '
                                    'it chooses on the whole host, which may not be the one '
                                    'that used up the memory'),
        'test_cost_timeout': '\n- `timeout`: the command reached its time limit and was killed',
        'test_cost_load': ('\n- `load`: load per CPU up to {load} during the run: contention '
                           'with something else, not necessarily a problem of the suite'),
        'quota_title': 'Quota of the agents near its limit, exhausted or not read',
        'quota_text': ('devloop found these quota groups of the agents beyond a threshold of '
                       '`[quota]`, without quota, or without a recent reading:{lines}\n\n'
                       'An alert to the supervisor, not a stop: the queue goes on with the work '
                       'that can still run, and a group without quota is skipped by its turns '
                       'as before. Each kind is alerted once per group in {window} hours.'),
        'quota_week': ('\n- `quota_week`, threshold exceeded: group `{group}`, weekly window '
                       '{window}, beyond {threshold}% (`week_percent`); read at {read_at}'),
        'quota_short': ('\n- `quota_short`, threshold exceeded: group `{group}`, five-hour '
                        'window {window}, beyond {threshold}% (`short_percent`); read at '
                        '{read_at}'),
        'quota_exhausted': ('\n- `quota_exhausted`, quota exhausted: group `{group}` remembered '
                            'without quota since {since}, until {until}{reading}'),
        'quota_stale': ('\n- `quota_stale`, reading too old: group `{group}`, its latest '
                        'reading is older than {hours} hours (`max_age_hours`){missed}{reading}'
                        '{failed}'),
        'quota_missed': '; latest turn of the group without one at {missed_at}',
        'quota_stale_none': ('\n- `quota_stale`, reading too old: group `{group}`, no reading '
                             'since the first turn that expected one, at {since}, more than '
                             '{hours} hours ago (`max_age_hours`); latest turn without one at '
                             '{missed_at}{failed}'),
        'quota_failed': ('; latest failed reading of the reader at {at}, `{reason}` ({cause}), '
                         'attempts since the latest valid reading: {attempts}; {follow}'),
        'quota_failed_absent': ('no result: the CLI absent, agy quitting first or the time '
                                'limit exceeded'),
        'quota_failed_format': 'a format of the screen not recognised',
        'quota_failed_input': 'an input of agy not empty or not recognised',
        'quota_failed_state_dir': 'the `state_dir` not writable',
        'quota_failed_parser': ('the follow-up is a fix of the parser (`devloop.agy_usage`), '
                                'for the supervisor'),
        'quota_failed_operator': ('the follow-up is the operator\'s: the login, the session or '
                                  'the timer of the reader'),
        'quota_reading': '; latest reading at {read_at}: {windows}',
        'quota_used': '{percent}% used',
        'quota_status': 'status `{status}`',
        'quota_resets': 'resets at {resets}',
        'quota_notice': ('Quota of the agents: {line}. Agents of the project in the group: '
                         '{agents}. An alert, not a stop: the queue goes on with the work that '
                         'can still run.'),
        'quota_notice_restored': ('Quota of the agents: `{kind}` of group `{group}`, told since '
                                  '{since}, is over, ascertained by a reading of the group '
                                  'taken after it{reading}. Agents of the project in the group: '
                                  '{agents}.'),
        'quota_no_agents': 'none in the configuration now',
        'quota_stopped': ('the turns of the models of quota group `{group}` ({agents}): they '
                          'go to a model of another group, or wait for the reset'),
        'quota_running': 'nothing yet: the turns of quota group `{group}` still run',
        'quota_action': ('change the models of the agents of quota group `{group}` in the '
                         'projects (their models and fallbacks), or wait for its reset'),
        'quota_actor': 'the operator, or the assistant of the control plane',
        'quota_action_stale': ('the current quota of quota group `{group}` is unknown: it needs '
                               'a new valid reading, from an ordinary turn of the group or from '
                               'a reader already configured for it; the reset of a window gives '
                               'none'),
        'quota_action_stale_missed': ('the current quota of quota group `{group}` is unknown, '
                                      'and its recent turns gave no reading: check the telemetry '
                                      'of the quota already provided for (the turns of the group '
                                      'and their records); a new valid reading ends it'),
        'quota_action_parser': ('fix the parser of the screen of agy (`devloop.agy_usage`): the '
                                'reader of quota group `{group}` does not recognise its format'),
        'quota_actor_parser': 'the supervisor',
        'quota_action_reader': ('check the login, the session and the timer of the reader of '
                                'the quota of agy, for quota group `{group}`'),
        'quota_actor_operator': 'the operator',
        'not_measured': 'not measured',
        'attempt_unreadable': 'the journal of the turns is not readable: {error}',
        'attempt_bound': 'ties it to the attempt `{attempt}`',
        'attempt_unbound': ('has the active attempt `{attempt}` of issue #{issue} without a '
                            'recorded PR, which may be this one'),
        'attempt_no_mark': ('the marker of the PR has no attempt, but the journal of the turns '
                            '{which}: the field `attempt` was removed, or its absence cannot be '
                            'told from a removal'),
        'attempt_unconfirmed': ('the attempt `{attempt}` of the marker of the PR is not '
                                'confirmed by the journal of the turns, which is its authority'),
        'attempt_other_pr': ('the attempt `{attempt}` of the marker is the one of PR #{pr}, not '
                             'of this one'),
        'attempt_concluded': ('the attempt `{attempt}` of this PR is already concluded '
                              '(`{outcome}`): a PR reopened after the conclusion of its attempt '
                              'does not resume the work'),
        'attempt_escalation': ('The attempt recorded in the marker of this PR does not hold: '
                               '{problem}. devloop does not go on with the work on this PR: the '
                               'operator decides.'),
        'tests_failed': 'The local tests fail even after the attempts of correction.',
        'merge_unmerged': ('After the resolution of the conflicts the index still has unmerged '
                           'files: {files}.'),
        'instructions_changed': ('The turn changed instruction files of the agent CLIs: '
                                 '{files}. In a fix or a sync they are only data of the diff, '
                                 'and only the operator changes them: devloop set them back as '
                                 'the turn found them and published nothing of this turn. The '
                                 'operator changes them by hand on the branch, if needed.'),
        'blocked_title': 'Work blocked',
        'protected': ('The change touches protected paths (`protected_paths`), which devloop '
                      'does not publish: a workflow or a local action on a branch of this '
                      'repository would be run by the CI before any review, and the '
                      'configuration of the agent CLIs (`.claude`, `.agents`, `.mcp.json`, ...) '
                      'by the turns that load it. The commit stays in the local worktree; the '
                      'change must be applied by hand.'),
        'stale_no_receipt': 'the approval has no policy receipt',
        'stale_changed': 'changed: {fields}',
        'stale_missing': 'the approval of {keys} is missing',
        'stale_bases': ('\n\nCommits of `{branch}` between the base of the approval and the '
                        'current one:\n\n'),
        'stale_round_free': ('The new review of the same commit opens a new round, which does '
                             'not count against the limit of the rounds; the open findings stay '
                             'unchanged.'),
        'stale_round': 'The new review opens a new round; the open findings stay unchanged.',
        'stale_title_promotion': 'Approval not valid for the promotion',
        'stale_title_merge': 'Approval not valid for the merge',
        'stale_text_promotion': ('The policy receipt computed again before the promotion does not '
                                 'match the one of the approval ({what}). The PR stays in review: '
                                 'a new review is needed, of the same commit too. '),
        'stale_text_merge': ('The policy receipt computed again before the merge does not match '
                             'the one of the approval ({what}). The PR stays in review: a new '
                             'review is needed, of the same commit too. '),
        'reviewer_decision': ('A reviewer asks for a decision of the operator: the reason is in '
                              'its review.'),
        # How to resume after a ``needs_operator`` verdict (#899): the verdict is bound to the
        # head, and devloop applies it again while the head stays the same.
        'reviewer_decision_resume': (
            'The verdict is bound to the head `{head}`: back in `agent:review` with the same '
            'head, devloop applies it again, without a new review. To resume:\n\n'
            '- when the decision needs a change of the code, a trusted user asks for it with a '
            'comment whose first line is `/devloop fix`, followed by the request, and the fix '
            'gives the PR a new head to review;\n'
            '- when it needs none, a trusted user writes a comment whose first line is '
            '`/devloop rereview`, and the decision in the lines below: the next review is of '
            'the same head.\n\n'
            'Then remove `agent:needs-operator` and set `agent:review`.'),
        'reviewer_decision_again': (
            'The PR came back to `agent:review` on the head `{head}`, where the latest review '
            'round recorded `needs_operator`, and no trusted user asked for a new review after '
            'that verdict: devloop applied it again, without a new review. The comment with '
            '`/devloop rereview` as its first line is missing.'),
        'round_limit_open': ('Reached the limit of {limit} review rounds with blocking findings '
                             'still open.'),
        'merge_off': '- `[merge] mode = "off"`: devloop does not merge the PRs.',
        'reserved_more': ' and {more} more',
        'reserved_paths': ('- the PR touches paths reserved to the operator '
                           '(`[merge] operator_only_paths`): {shown}{more}.'),
        'level_off': '- `[merge.levels]` sets `off` for the review level {level} of this PR.',
        'conclave_unblocked': ('- the work of this PR started again after the decision of the '
                               'conclave recorded in comment {comment}: after each unblock '
                               'devloop does not merge it alone. The operator merges it.'),
        'operator_step_pending': ('- the PR declares actions of the operator (`operator_step`, '
                                  '{source}) not confirmed yet: devloop does not merge it until '
                                  'a trusted user confirms that they are done, or no longer '
                                  'needed, with a comment whose first line is `{command}`. The '
                                  'declaration in force:\n\n{step}'),
        'operator_step_from_pr': 'in the description of the PR',
        'operator_step_from_fix': 'in the fix of round {round}, commit `{head}`',
        'interrupted': ('Implementation interrupted: the issue was being worked on but there is '
                        'no open devloop PR.'),
        'ci_green': 'CI green on commit {head}',
        'closed_resolved': 'resolved',
        'closed_withdrawn': 'withdrawn',
        'closed_by_ci': 'the CI',
        'closed_by_integrity': 'the integrity check',
        'closed_by_operator': 'the operator `{author}`',
        'closed_line': '- `{finding}`: {status} by {who}: {reason}',
        'findings_title': 'Findings closed',
        'findings_text': 'From now on these findings are closed: no later review reopens them.',
        'unattributable': ('The owner of some findings cannot be rebuilt from the markers of this '
                           'PR, so devloop does not know who may close them and does not go on: '
                           'the review and the decision on the merge are a person\'s.\n\n'),
        'lost_meta': ('The description of the PR no longer ends with the devloop marker of issue '
                      '#{issue}, so implementer and reviewers are not known. Restore the line of '
                      'the marker (it is in the history of the edits of the description) as the '
                      'last line.'),
        'prerequisite_dropped': (
            'A prerequisite that blocks the issue ("blocked by") was closed without being '
            'completed: {listed}. devloop does not start its work, nor a retry of it, since what '
            'it needs was not done. To decide: remove the block, if the issue no longer needs '
            'it, then remove `{needs_operator}` and add `{ready}` again; rethink the issue; or '
            'close it. A command that was waiting is spent, and this escalation records no step '
            'that `/devloop retry` can run again. Reopening the prerequisite makes the issue wait '
            'for it again.'),
        'ci_missing': ('On head `{head}` there is no CI {minutes} minutes after the push, but '
                       'one is expected: {why}. Without it there is neither promotion nor '
                       'merge, and local tests do not replace it. Check that the CI started on '
                       'the head, or run it again.'),
        'ci_missing_final': ('On head `{head}` the final part of the CI, the workflow '
                             '`{workflow}` that devloop ran with `workflow_dispatch`, has no run '
                             '{minutes} minutes after the dispatch. Without it there is neither '
                             'promotion nor merge, and devloop does not send the dispatch again '
                             'for this head. Check that the workflow is on the branch of the PR '
                             'and runs on `workflow_dispatch`, and that the dispatcher\'s app '
                             'has `actions: write`; then run the workflow on the branch, or push '
                             'a new head.'),
        'round_limit_both': 'of the supervisor or of the operator',
        'round_limit_operator': 'of the operator',
        'round_limit': ('Reached the limit of {limit} review rounds: a new round (review or '
                        'failed CI) does not start without a decision {who}. A failed CI on the '
                        'head of a review round that approved or requested changes enters that '
                        'round and does not open a new one.'),
        'ci_unchanged': ('CI failed on the same head, no new commit: a new run of the failed '
                         'jobs is needed, or a `/devloop fix` that changes the code. The fix '
                         'on `{head}` made no commit and the only open blocking findings are '
                         'those of the CI: a review of the same head would read the same failed '
                         'CI and spend a round with nothing changed, so it does not start and '
                         'no round counts (#1088). After the new run of the failed jobs, or '
                         'with a `/devloop fix <request>` written on the PR, which runs before '
                         'the review, give the PR back `agent:review`.'),
        'trust_intro': ('- the PR touches the trust policy: the review and the merge of the '
                        'operator are needed. Parts touched declared by the reviewers:'),
        'trust_no_parts': 'the reviewer did not name them.',
    },
    it={
        'label_level': 'devloop: la PR richiede una review di livello 2',
        'label_zero': 'devloop: livello 0, nessuna review se il diff è nell\'allowlist',
        'label_priority_high': 'devloop: priorità alta, parte prima delle altre issue pronte',
        'label_priority_normal': 'devloop: priorità normale (implicita)',
        'label_priority_low': 'devloop: priorità bassa, parte dopo le altre issue pronte',
        'label_grade_small': ('devloop: grado piccolo (prevale su preflight e diff, salve le '
                              'eccezioni §5.3)'),
        'label_grade_normal': 'devloop: grado normale (prevale su preflight e diff)',
        'label_grade_large': 'devloop: grado grande (prevale su preflight e diff)',
        'field_pr': 'PR',
        'field_base': 'commit di base',
        'field_head': 'head',
        'field_policy': 'versione della policy',
        'field_level': 'livello',
        'field_reviewers': 'reviewer richiesti',
        'field_profiles': 'identità, modello, effort o argomenti dei reviewer',
        'kept_binary': 'binario',
        'kept_more': '- … e altri {more} file',
        'kept_text': ('\n\nIl turno in timeout ha lasciato modifiche non committate: {files} file, '
                      '+{added} −{removed} righe. devloop non le ha committate: le ha salvate come '
                      'evidenza in `{file}` in `{logs}`. Un retry dello stesso passo le riapplica '
                      'al worktree nuovo prima di avviare l\'agent; se non si applicano, le passa '
                      'all\'agent nel prompt.\n\n'),
        'push_kept': ('\n\nIl push del branch è fallito due volte per un errore temporaneo di '
                      'GitHub (una risposta 5xx o una connessione persa). I commit del turno '
                      'sono conservati (`{commit}`): `/devloop retry` li ripete con un nuovo '
                      'push, senza un nuovo turno, e completa il passo; su una PR il cui branch '
                      'ha ricevuto comunque il push, il retry si limita a completarlo.'),
        'publication_kept': ('\n\nIl turno e i suoi test sono conclusi, e il suo commit è '
                             'conservato (`{commit}`) con ciò che il passo pubblica: '
                             '`/devloop retry` riprende la pubblicazione senza un nuovo turno, '
                             'dopo i controlli attuali del veto e dei percorsi protetti; un '
                             'branch o una PR già arrivati su GitHub non si pubblicano due '
                             'volte.'),
        'rounds_more': ' più {granted} concessi',
        'rounds_counted': 'Round contati sul limite ({count} di {limit}, '
                          '`max_review_rounds`{more}):',
        'rounds_none': '- nessuno',
        'rounds_free': 'Non contano:',
        'rounds_delegation': ('Le condizioni della delega dei round sono verificate: il '
                              'supervisore può concedere un altro round a questa PR con '
                              '`/devloop grant-round <motivo>`, dove il motivo riporta o cita '
                              'l\'analisi delle cause.'),
        'untrusted_no_label': 'nessuna label `{label}` messa da un utente fidato',
        'untrusted_text': 'il testo è stato modificato da `{who}` dopo la label `{label}`',
        'untrusted_title': 'il titolo è stato modificato da `{who}` dopo la label `{label}`',
        'review_no_reviewer': 'la review del round {round} non registra il reviewer',
        'review_other_owners': ('la review del round {round} di `{owner}` attribuisce finding ad '
                                'altri: {keys}'),
        'supervisor_cap_title': 'Autorizzazione del supervisore rifiutata',
        'supervisor_cap': ('La `{label}` di `{by}` non mette in coda questa issue, aperta dal '
                           'supervisore: le autorizzazioni del supervisore del {day} (UTC) hanno '
                           'già raggiunto il tetto giornaliero, {cap} (`[delegations] '
                           'max_authorizations_per_day` in vigore, ADR 0013). La label è tolta e '
                           'l\'issue non parte. Il conteggio riparte il giorno UTC dopo: allora il '
                           'supervisore può rimettere `{label}`; un utente fidato può metterla in '
                           'ogni momento.'),
        'pin_check_title': 'Pin automatico non riuscito',
        'pin_check_text': ('La copia di `{ref}` al commit `{sha}` non ha superato il controllo '
                           'prima dello smoke test. `current` resta sulla copia precedente, la '
                           'richiesta di pin è annullata e il ciclo continua con la copia in '
                           'esecuzione.\n\n'
                           'Motivo: `{reason}`\n\n'
                           'Il pin riparte con un nuovo commit di `{ref}` che tocca '
                           'l\'installazione, oppure a mano (`devloop pin`) dopo aver corretto la '
                           'causa. `devloop status` mostra il motivo finché un pin non riesce.'),
        'pin_smoke_title': 'Pin automatico rifiutato dallo smoke test',
        'pin_smoke_text': ('La copia di `{ref}` al commit `{sha}` non ha superato lo smoke test '
                           'al passo `{step}`. `current` resta sulla copia precedente, la '
                           'richiesta di pin è annullata e il ciclo continua.\n\n'
                           'Il dettaglio è nel log locale; la copia rifiutata resta in '
                           '`rejected-{sha}` nella directory di stato, per l\'analisi.'),
        'unexpected_error': 'errore inatteso del dispatcher ({error})',
        'log_hint': ' Log locale: `{name}` in `{logs}`.',
        'tail_hint': (' Le ultime righe dell\'output (al massimo {lines}, senza segreti né '
                      'percorsi assoluti) sono in fondo al commento.'),
        'step_failed': 'Il passo `{step}` è fallito: {failure}{hint}',
        'advisory_held': ('\n\nLa review consultiva della head `{head}` resta sospesa finché la '
                          'storia non copre il turno. Una nuova head non resta sospesa in '
                          'silenzio: la sua review consultiva viene ritentata e, se rifiutata, '
                          'segnalata con un\'altra escalation.'),
        'cli_state': ('\n\nLe directory delle CLI dell\'utente degli agent, o la radice della '
                      'sua home, contengono una voce che devloop non ammette (#517, #792). A loop '
                      'fermo, l\'operatore la rimuove come utente degli agent e cerca il turno o i '
                      'test che l\'hanno scritta, oppure la aggiunge alla lista con una PR, come '
                      'in `ops/host/migrate.md`, sezioni "Directory delle CLI con lo sticky bit '
                      '(#517)" e "La home sigillata e cron e at dell\'utente degli agent (#792)".'),
        'content_refused': ('\n\nIl fornitore ha rifiutato il contenuto del turno (#777): non è '
                            'un\'indisponibilità del modello, e devloop non la ricorda come tale. '
                            'Il rifiuto non è deterministico, ma sulla stessa modifica può '
                            'ripetersi: chi gestisce l\'escalation decide se ritentare.'),
        'worktree_config': ('\n\nLa directory di lavoro del turno contiene configurazione delle '
                            'CLI degli agent che devloop non è riuscito a spostare (advisory '
                            'GHSA-3xpr-v9h8-27jh). A loop fermo, l\'operatore la rimuove dal '
                            'worktree e cerca il turno o il commit che l\'ha scritta; quelle '
                            'trovate prima sono nei log, sotto `cli-config/`.'),
        'drop_line': '\n- `{pub}`: {what}, di `{actor}`: {reason}',
        'drops_more': '\n- … e altre {more}, elencate nel log locale',
        'drops_title': 'Pubblicazioni abbandonate',
        'drops_text': ('L\'outbox delle pubblicazioni ha abbandonato queste scritture: non sono '
                       'state pubblicate su GitHub e non lo saranno.{listed}\n\n'
                       'Il corpo di ognuna resta nel journal dei turni (`turn-journal.jsonl` '
                       'nella directory di stato), con il suo id: va pubblicato a mano, se serve '
                       'ancora.'),
        'journal_title': 'Journal dei turni vicino al limite',
        'journal_text': ('Il journal dei turni (`turn-journal.jsonl` nella directory di stato) è '
                         'di {size} byte, il {percent}% del limite di {limit} byte '
                         '(`journal_max_mib`). Oltre il limite il journal non si carica e non '
                         'accetta eventi: nessun turno parte finché l\'operatore non alza il '
                         'limite. devloop non ne rimuove nulla e non lo compatta. Questo avviso '
                         'si pubblica una volta per soglia.'),
        'test_cost_title': 'Costo dei test locali oltre le soglie',
        'test_cost_text': ('Un comando di test locale del dispatcher (`{category}`{where}) ha '
                           'superato soglie di `[test_cost]`:{lines}\n\n'
                           'Misure dell\'esecuzione: durata {duration} s; picco campionato della '
                           'memoria dei suoi processi {peak} della RAM (copertura `{coverage}`); '
                           'load per CPU prima {load_before}, massimo {load_max}, dopo '
                           '{load_after}; memoria disponibile prima {mem_before}, dopo '
                           '{mem_after}.\n\n'
                           'Un avviso al supervisore, non un blocco: la coda prosegue. Ogni tipo '
                           'si segnala una volta in {window} ore.'),
        'test_cost_where': ', #{number}',
        'test_cost_duration': ('\n- `duration`: il {percent}% del suo limite di tempo '
                               '(`test_timeout_seconds`)'),
        'test_cost_growth': ('\n- `growth`: il {percent}% più lunga della mediana delle '
                             'esecuzioni confrontabili'),
        'test_cost_memory': '\n- `memory`: picco campionato al {percent}% della RAM',
        'test_cost_signal_shell': ('\n- `signal`: `{signal}` ha terminato la shell del '
                                   'comando, accertato'),
        'test_cost_signal_process': ('\n- `signal`: `{signal}` ha terminato un processo dei '
                                     'test, accertato (il suo stato di uscita, visto prima che '
                                     'il processo padre lo raccogliesse)'),
        'test_cost_signal_hint': ('\n- `signal`: `{signal}`, indizio della shell (uscita '
                                  '128 + N), non accertato'),
        'test_cost_oom': ('\n- `oom`: l\'OOM killer del kernel ha terminato {count} processi '
                          'sull\'host durante l\'esecuzione, dei test o no: il conteggio del '
                          'kernel non dice di chi'),
        'test_cost_oom_unit': ('\n- `oom`: l\'OOM killer del kernel ha fermato l\'unità del '
                               'comando (`Result=oom-kill`): quale limite l\'ha fatto agire, '
                               'quello del turno (`TURN_MEMORY_MAX`) o quello comune ai turni '
                               'dell\'host (`TURNS_MEMORY_MAX`), non è accertato'),
        'test_cost_oom_unit_turn': ('\n- `oom`: l\'OOM killer del kernel ha fermato l\'unità del '
                                    'comando (`Result=oom-kill`), oltre il limite di memoria '
                                    'del turno'),
        'test_cost_oom_unit_turns': ('\n- `oom`: l\'OOM killer del kernel ha fermato l\'unità '
                                     'del comando (`Result=oom-kill`), oltre il limite di '
                                     'memoria comune ai turni dell\'host (`TURNS_MEMORY_MAX`), '
                                     'non quello del turno: il kernel ferma il turno con il '
                                     'processo più grande, che può non essere quello che l\'ha '
                                     'superato'),
        'test_cost_oom_unit_host': ('\n- `oom`: l\'OOM killer del kernel ha fermato l\'unità del '
                                    'comando (`Result=oom-kill`) perché è finita la memoria '
                                    'dell\'host intero (un OOM globale), non oltre il limite di '
                                    'memoria del turno né oltre quello comune ai turni '
                                    'dell\'host (`TURNS_MEMORY_MAX`): il kernel ferma il '
                                    'processo che sceglie sull\'host intero, che può non essere '
                                    'quello che ha esaurito la memoria'),
        'test_cost_timeout': ('\n- `timeout`: il comando ha raggiunto il suo limite di tempo ed '
                              'è stato terminato'),
        'test_cost_load': ('\n- `load`: load per CPU fino a {load} durante l\'esecuzione: '
                           'contesa con altro, non necessariamente un problema della suite'),
        'quota_title': 'Quota degli agent vicina al limite, esaurita o non rilevata',
        'quota_text': ('devloop ha trovato questi gruppi di quota degli agent oltre una soglia '
                       'di `[quota]`, senza quota, o senza una lettura recente:{lines}\n\n'
                       'Un avviso al supervisore, non un arresto: la coda continua con i lavori '
                       'ancora eseguibili, e i turni saltano come prima un gruppo senza quota. '
                       'Ogni tipo si segnala una volta per gruppo in {window} ore.'),
        'quota_week': ('\n- `quota_week`, soglia superata: gruppo `{group}`, finestra '
                       'settimanale {window}, oltre il {threshold}% (`week_percent`); letta alle '
                       '{read_at}'),
        'quota_short': ('\n- `quota_short`, soglia superata: gruppo `{group}`, finestra di '
                        'cinque ore {window}, oltre il {threshold}% (`short_percent`); letta '
                        'alle {read_at}'),
        'quota_exhausted': ('\n- `quota_exhausted`, quota esaurita: gruppo `{group}` ricordato '
                            'senza quota dalle {since} fino alle {until}{reading}'),
        'quota_stale': ('\n- `quota_stale`, lettura troppo vecchia: gruppo `{group}`, la sua '
                        'ultima lettura ha più di {hours} ore (`max_age_hours`){missed}{reading}'
                        '{failed}'),
        'quota_missed': '; ultimo turno del gruppo senza lettura alle {missed_at}',
        'quota_stale_none': ('\n- `quota_stale`, lettura troppo vecchia: gruppo `{group}`, '
                             'nessuna lettura dal primo turno che ne attendeva una, alle '
                             '{since}, più di {hours} ore fa (`max_age_hours`); ultimo turno '
                             'senza lettura alle {missed_at}{failed}'),
        'quota_failed': ('; ultima lettura fallita del lettore alle {at}, `{reason}` ({cause}), '
                         'tentativi dall\'ultima lettura valida: {attempts}; {follow}'),
        'quota_failed_absent': ('risultato assente: CLI assente, agy uscita prima o tempo '
                                'massimo superato'),
        'quota_failed_format': 'formato della schermata non riconosciuto',
        'quota_failed_input': 'input di agy non vuoto o non riconosciuto',
        'quota_failed_state_dir': '`state_dir` non scrivibile',
        'quota_failed_parser': ('il seguito è un fix del parser (`devloop.agy_usage`), per il '
                                'supervisore'),
        'quota_failed_operator': ('il seguito è dell\'operatore: login, sessione o timer del '
                                  'lettore'),
        'quota_reading': '; ultima lettura alle {read_at}: {windows}',
        'quota_used': 'usata al {percent}%',
        'quota_status': 'stato `{status}`',
        'quota_resets': 'ricarica alle {resets}',
        'quota_notice': ('Quota degli agent: {line}. Agent del progetto nel gruppo: {agents}. '
                         'Un avviso, non un arresto: la coda prosegue con il lavoro ancora '
                         'eseguibile.'),
        'quota_notice_restored': ('Quota degli agent: `{kind}` del gruppo `{group}`, segnalato '
                                  'dalle {since}, è finito, accertato da una lettura del gruppo '
                                  'presa dopo{reading}. Agent del progetto nel gruppo: '
                                  '{agents}.'),
        'quota_no_agents': 'nessuno nella configurazione di ora',
        'quota_stopped': ('i turni dei modelli del gruppo di quota `{group}` ({agents}): passano '
                          'a un modello di un altro gruppo, o attendono la ricarica'),
        'quota_running': 'niente per ora: i turni del gruppo di quota `{group}` proseguono',
        'quota_action': ('cambiare i modelli degli agent del gruppo di quota `{group}` nei '
                         'progetti (i loro modelli e le riserve), o attendere la ricarica'),
        'quota_actor': 'l\'operatore, o l\'assistente del piano di controllo',
        'quota_action_stale': ('la quota corrente del gruppo di quota `{group}` è sconosciuta: '
                               'serve una nuova lettura valida, da un turno ordinario del gruppo '
                               'o da un lettore già configurato per il gruppo; la ricarica di '
                               'una finestra non ne dà una'),
        'quota_action_stale_missed': ('la quota corrente del gruppo di quota `{group}` è '
                                      'sconosciuta, e i suoi turni recenti non riportano '
                                      'letture: verificare la telemetria della quota già '
                                      'prevista (i turni del gruppo e i loro record); una nuova '
                                      'lettura valida chiude l\'episodio'),
        'quota_action_parser': ('correggere il parser della schermata di agy '
                                '(`devloop.agy_usage`): il lettore del gruppo di quota `{group}` '
                                'non ne riconosce il formato'),
        'quota_actor_parser': 'il supervisore',
        'quota_action_reader': ('verificare login, sessione e timer del lettore della quota di '
                                'agy, per il gruppo di quota `{group}`'),
        'quota_actor_operator': 'l\'operatore',
        'not_measured': 'non misurato',
        'attempt_unreadable': 'il journal dei turni non è leggibile: {error}',
        'attempt_bound': 'le associa il tentativo `{attempt}`',
        'attempt_unbound': ('ha il tentativo attivo `{attempt}` dell\'issue #{issue} senza PR '
                            'registrata, che potrebbe essere questa'),
        'attempt_no_mark': ('il marker della PR non ha il tentativo, ma il journal dei turni '
                            '{which}: il campo `attempt` è stato rimosso, o la sua assenza non si '
                            'distingue da una rimozione'),
        'attempt_unconfirmed': ('il tentativo `{attempt}` del marker della PR non è confermato '
                                'dal journal dei turni, che ne è l\'autorità'),
        'attempt_other_pr': ('il tentativo `{attempt}` del marker è quello della PR #{pr}, non di '
                             'questa'),
        'attempt_concluded': ('il tentativo `{attempt}` di questa PR è già concluso '
                              '(`{outcome}`): una PR riaperta dopo la conclusione del suo '
                              'tentativo non riprende il lavoro'),
        'attempt_escalation': ('Il tentativo registrato nel marker di questa PR non vale: '
                               '{problem}. devloop non prosegue il lavoro su questa PR: decide '
                               'l\'operatore.'),
        'tests_failed': 'I test locali falliscono anche dopo i tentativi di correzione.',
        'merge_unmerged': ('Dopo la risoluzione dei conflitti restano nell\'indice file non '
                           'risolti: {files}.'),
        'instructions_changed': ('Il turno ha modificato file di istruzioni delle CLI degli '
                                 'agent: {files}. In un fix o in una sync sono solo dati del '
                                 'diff, e li modifica solo l\'operatore: devloop li ha rimessi '
                                 'come il turno li aveva trovati e non ha pubblicato niente di '
                                 'questo turno. L\'operatore li corregge a mano sul branch, se '
                                 'serve.'),
        'blocked_title': 'Lavoro bloccato',
        'protected': ('La modifica tocca percorsi protetti (`protected_paths`), che devloop non '
                      'pubblica: un workflow o una action locale su un branch di questo '
                      'repository verrebbe eseguito dalla CI prima di qualsiasi review, e la '
                      'configurazione delle CLI degli agent (`.claude`, `.agents`, `.mcp.json`, '
                      '...) dai turni che la caricano. Il commit resta nel worktree locale; la '
                      'modifica va applicata a mano.'),
        'stale_no_receipt': 'l\'approvazione non ha una ricevuta di policy',
        'stale_changed': 'cambiati: {fields}',
        'stale_missing': 'manca l\'approvazione di {keys}',
        'stale_bases': ('\n\nCommit di `{branch}` fra la base dell\'approvazione e quella '
                        'corrente:\n\n'),
        'stale_round_free': ('La nuova review dello stesso commit apre un nuovo round, che non '
                             'conta per il limite dei round; i finding aperti restano '
                             'invariati.'),
        'stale_round': 'La nuova review apre un nuovo round; i finding aperti restano invariati.',
        'stale_title_promotion': 'Approvazione non valida per la promozione',
        'stale_title_merge': 'Approvazione non valida per il merge',
        'stale_text_promotion': ('La ricevuta di policy ricalcolata prima della promozione non '
                                 'coincide con quella dell\'approvazione ({what}). La PR resta in '
                                 'review: serve una nuova review, anche dello stesso commit. '),
        'stale_text_merge': ('La ricevuta di policy ricalcolata prima del merge non coincide con '
                             'quella dell\'approvazione ({what}). La PR resta in review: serve '
                             'una nuova review, anche dello stesso commit. '),
        'reviewer_decision': ('Un reviewer chiede una decisione dell\'operatore: il motivo è '
                              'nella sua review.'),
        'reviewer_decision_resume': (
            'Il verdetto è legato all\'head `{head}`: in `agent:review` con lo stesso head, '
            'devloop lo riapplica, senza una nuova review. Per riprendere:\n\n'
            '- se la decisione richiede una modifica del codice, un utente fidato la chiede con '
            'un commento la cui prima riga è `/devloop fix`, seguita dalla richiesta, e il fix '
            'dà alla PR un nuovo head da rivedere;\n'
            '- se non ne richiede, un utente fidato scrive un commento la cui prima riga è '
            '`/devloop rereview`, con la decisione nelle righe successive: la prossima review è '
            'dello stesso head.\n\n'
            'Poi togliere `agent:needs-operator` e mettere `agent:review`.'),
        'reviewer_decision_again': (
            'La PR è tornata in `agent:review` sull\'head `{head}`, dove l\'ultimo round di '
            'review ha registrato `needs_operator`, e nessun utente fidato ha chiesto una nuova '
            'review dopo quel verdetto: devloop lo ha riapplicato, senza una nuova review. Manca '
            'il commento con `/devloop rereview` come prima riga.'),
        'round_limit_open': ('Raggiunto il limite di {limit} round di review con finding '
                             'bloccanti ancora aperti.'),
        'merge_off': '- `[merge] mode = "off"`: devloop non mergia le PR.',
        'reserved_more': ' e altri {more}',
        'reserved_paths': ('- la PR tocca percorsi riservati all\'operatore '
                           '(`[merge] operator_only_paths`): {shown}{more}.'),
        'level_off': ('- `[merge.levels]` imposta `off` per il livello di review {level} di '
                      'questa PR.'),
        'conclave_unblocked': ('- il lavoro di questa PR è ripartito dopo la decisione del '
                               'conclave registrata nel commento {comment}: dopo ogni sblocco '
                               'devloop non la mergia da solo. La mergia l\'operatore.'),
        'operator_step_pending': ('- la PR dichiara azioni dell\'operatore (`operator_step`, '
                                  '{source}) non ancora confermate: devloop non la mergia '
                                  'finché un utente fidato non conferma che sono fatte, o '
                                  'superate, con un commento la cui prima riga è `{command}`. '
                                  'La dichiarazione in vigore:\n\n{step}'),
        'operator_step_from_pr': 'nella descrizione della PR',
        'operator_step_from_fix': 'nel fix del round {round}, commit `{head}`',
        'interrupted': ('Implementazione interrotta:la issue era in lavorazione ma non esiste '
                        'una PR devloop aperta.'),
        'ci_green': 'CI verde sul commit {head}',
        'closed_resolved': 'risolto',
        'closed_withdrawn': 'ritirato',
        'closed_by_ci': 'la CI',
        'closed_by_integrity': 'il controllo d\'integrità',
        'closed_by_operator': 'l\'operatore `{author}`',
        'closed_line': '- `{finding}`: {status} da {who}: {reason}',
        'findings_title': 'Finding chiusi',
        'findings_text': 'Da ora questi finding sono chiusi: nessuna review successiva li riapre.',
        'unattributable': ('Non è possibile ricostruire il proprietario di alcuni finding dai '
                           'marker di questa PR, quindi devloop non sa chi può chiuderli e non '
                           'prosegue: la review e la decisione sul merge spettano a una '
                           'persona.\n\n'),
        'lost_meta': ('La descrizione della PR non termina più con il marker devloop della issue '
                      '#{issue}, quindi implementer e reviewer non sono noti. Ripristinare la riga '
                      'del marker (si trova nella cronologia delle modifiche della descrizione) '
                      'come ultima riga.'),
        'prerequisite_dropped': (
            'Un prerequisito che blocca l\'issue ("blocked by") è stato chiuso senza essere '
            'completato: {listed}. devloop non ne avvia il lavoro, né un suo retry, perché ciò '
            'di cui ha bisogno non è stato fatto. Da decidere: togliere il blocco, se l\'issue '
            'non ne ha più bisogno, poi togliere `{needs_operator}` e aggiungere di nuovo '
            '`{ready}`; ripensare l\'issue; oppure chiuderla. Un comando che attendeva è '
            'consumato, e questa escalation non registra un passo che `/devloop retry` possa '
            'ripetere. Riaprire il prerequisito fa di nuovo attendere l\'issue.'),
        'ci_missing': ('Sul head `{head}` non risulta alcuna CI {minutes} minuti dopo il push, ma '
                       'ne è attesa una: {why}. Senza di essa non ci sono né promozione né '
                       'merge, e i test locali non la sostituiscono. Verificare che la CI sia '
                       'partita sul head, o rilanciarla.'),
        'ci_missing_final': ('Sul head `{head}` la parte finale della CI, il workflow '
                             '`{workflow}` che devloop ha avviato con `workflow_dispatch`, non '
                             'ha alcuna run {minutes} minuti dopo l\'avvio. Senza di essa non ci '
                             'sono né promozione né merge, e devloop non ripete l\'avvio per '
                             'questo head. Verificare che il workflow sia sul branch della PR e '
                             'giri su `workflow_dispatch`, e che l\'app del dispatcher abbia '
                             '`actions: write`; poi avviare il workflow sul branch, o pubblicare '
                             'un nuovo head.'),
        'round_limit_both': 'del supervisore o dell\'operatore',
        'round_limit_operator': 'dell\'operatore',
        'round_limit': ('Raggiunto il limite di {limit} round di review: un nuovo round (review o '
                        'CI fallita) non parte senza una decisione {who}. Una CI fallita sul head '
                        'di un round di review che ha approvato o chiesto modifiche entra in quel '
                        'round e non ne apre uno nuovo.'),
        'ci_unchanged': ('CI fallita sullo stesso head, nessun commit nuovo: serve una nuova '
                         'esecuzione dei job falliti oppure un `/devloop fix` che cambi il '
                         'codice. La correzione su `{head}` non ha fatto commit e i soli finding '
                         'bloccanti aperti sono quelli della CI: una review dello stesso head '
                         'leggerebbe la stessa CI fallita e spenderebbe un round senza che nulla '
                         'cambi, quindi non parte e nessun round si conta (#1088). Dopo la nuova '
                         'esecuzione dei job falliti, o con un `/devloop fix <richiesta>` scritto '
                         'sulla PR, che gira prima della review, rimettere la PR in '
                         '`agent:review`.'),
        'trust_intro':('- la PR tocca la policy di fiducia: servono la review e il merge '
                        'dell\'operatore. Parti toccate dichiarate dai reviewer:'),
        'trust_no_parts': 'il reviewer non le ha indicate.',
    })
# Appended to the prompt of a turn that runs on a fallback model after another model of the
# same turn was unavailable (#121): its session may have changed the working directory.
FALLBACK_NOTE = {
    'write': ('\n\n## Previous attempt on another model\n\nAn earlier attempt at this turn, on '
              'another model, stopped because that model was unavailable. The worktree may '
              'contain its partial work, and a merge in progress stays in progress: check '
              '`git status` and `git diff` first, keep what is correct and finish the task.\n'),
    'review': ('\n\n## Previous attempt on another model\n\nAn earlier attempt at this review, on '
               'another model, stopped because that model was unavailable. The working directory '
               'may contain files that attempt left: they are not part of the pull request, '
               'which is what `git diff` against the base shows.\n'),
    # The readiness check (#148): a review-mode turn on a checkout of the base branch, no PR.
    'preflight': ('\n\n## Previous attempt on another model\n\nAn earlier attempt at this '
                  'readiness check, on another model, stopped because that model was '
                  'unavailable. The checkout may contain files that attempt left: they are not '
                  'part of the base branch, which is what `git status` and `git diff` show '
                  'against it.\n'),
    # The conclave (#141): a review-mode turn on a checkout of the block's commit.
    'conclave': ('\n\n## Previous attempt on another model\n\nAn earlier attempt at this '
                 'conclave call, on another model, stopped because that model was unavailable. '
                 'The checkout may contain files that attempt left: they are not part of the '
                 'commit of reference, which is what `git status` and `git diff` show against '
                 'it.\n'),
}
# The writing steps whose uncommitted work a timeout keeps for the retry of the step (#374). A
# sync is not one: its worktree holds a merge in progress, which a new worktree starts again.
KEEPS_WORK = ('implement', 'fix')
# At most this many characters of a kept patch that does not apply go to the prompt, and this
# many of its files to the escalation (#374).
MAX_KEPT_PROMPT = 100_000
MAX_KEPT_LISTED = 30


def kept_work_file(label):
    """The file of ``<state_dir>/logs`` that keeps the uncommitted work of a timed-out writing
    turn of step ``label`` (``issue-7-implement``, ``pr-9-fix-r2``) until its retry (#374)."""
    return f'timeout-{label}.diff'


def _kept_line(t, name, added, removed):
    return f'- `{name}`: ' + (t('kept_binary') if added is None else f'+{added} −{removed}')


def kept_work_text(kept, state_dir, language=ENGLISH):
    """The paragraph an escalation gets for the uncommitted work a timed-out turn left (#374),
    in ``language`` (#635): the evidence file, its files and lines, and what a retry does with
    it."""
    t = TEXTS.texts(language)
    stats = kept['stats']
    added = sum(a for _, a, _ in stats if a is not None)
    removed = sum(r for _, _, r in stats if r is not None)
    listed = [_kept_line(t, *entry) for entry in stats[:MAX_KEPT_LISTED]]
    if len(stats) > MAX_KEPT_LISTED:
        listed.append(t('kept_more', more=len(stats) - MAX_KEPT_LISTED))
    return (t('kept_text', files=len(stats), added=added, removed=removed, file=kept['file'],
              logs=f'{state_dir}/logs') + '\n'.join(listed))


def kept_work_note(timeout, stats, applied, error, patch):
    """The note appended to the prompt of the retry of a step whose previous turn timed out
    leaving uncommitted work (#374): reapplied to the new worktree, or, when ``git apply``
    refused it, the patch itself, cut to ``MAX_KEPT_PROMPT`` characters. ``patch``: its bytes,
    decoded here for the prompt only (bytes that are not UTF-8 shown as replacement
    characters); a string is taken as it is."""
    if isinstance(patch, bytes):
        patch = patch.decode('utf-8', 'replace')
    files = '\n'.join(f'- `{name}`' for name, _, _ in stats) or '- (none listed)'
    note = ('\n\n## The previous turn timed out\n\nThe previous turn of this same step was '
            f'stopped after {timeout} seconds (`agent_timeout_seconds`) before it finished, and '
            'left uncommitted changes. devloop saved them; this worktree is a new one. ')
    if applied:
        note += ('They have been reapplied to it, uncommitted, before this turn started. '
                 f'Files:\n\n{files}\n\nExamine them first (`git status`, `git diff`): keep what '
                 'is correct, fix what is not, then finish the task.\n')
    else:
        text = patch if len(patch) <= MAX_KEPT_PROMPT else (
            patch[:MAX_KEPT_PROMPT] + f'\n[… cut: the patch has {len(patch)} characters]')
        fence = '`' * max(3, 1 + max((len(run) for run in re.findall('`+', text)), default=0))
        note += ('They could not be reapplied to it (`git apply`: '
                 f'{error or "refused"}), so this worktree does not contain them. Files:\n\n'
                 f'{files}\n\nThis is their diff, against the commit the previous turn started '
                 'from: examine it first, redo what is still correct, then finish the task.\n\n'
                 f'{fence}diff\n{text.rstrip()}\n{fence}\n')
    return note + ('\nTo end within the time limit, run the targeted tests of what you change '
                   'first, and any long suite only after them.\n')


def quota_window(view, t):
    """A window of a reading of the quota (``quota._window_view``), with the texts ``t``: its
    name, then the use, the status and the reset it has."""
    parts = [t('quota_used', percent=f'{view["used_percent"]:g}')
             if 'used_percent' in view else '',
             t('quota_status', status=view['status']) if 'status' in view else '',
             t('quota_resets', resets=view['resets_at']) if 'resets_at' in view else '']
    return f'`{view["window"]}`: ' + ', '.join(p for p in parts if p)


def quota_reading(detail, t):
    """The latest reading of ``detail`` (``read_at`` and ``windows``), '' without one."""
    if 'read_at' not in detail:
        return ''
    return t('quota_reading', read_at=detail['read_at'],
             windows='; '.join(quota_window(v, t) for v in detail.get('windows', ())))


def quota_failed(detail, t):
    """The latest failed reading of the reader of agy in a ``quota_stale`` ``detail``
    (``failed``, #1239): its time, its category, the attempts since the latest valid reading
    and who follows it up, the supervisor for a format not recognised (``quota.PARSER_FIX``),
    the operator otherwise; '' without one."""
    failed = detail.get('failed')
    reason = failed.get('reason') if isinstance(failed, dict) else None
    if reason not in QUOTA_FAILURES:
        return ''
    return t('quota_failed', at=failed.get('at'), reason=reason, attempts=failed.get('attempts'),
             cause=t(f'quota_failed_{reason}'),
             follow=t('quota_failed_parser' if reason in QUOTA_PARSER_FIX
                      else 'quota_failed_operator'))


def quota_missed(detail):
    """Whether the recent turns of the group of a ``quota_stale`` ``detail`` gave no reading
    (#1248): no reading at all, or a turn without one (``missed_at``) later than the latest
    reading; otherwise the group was only idle since that reading."""
    if 'read_at' not in detail:
        return True
    missed, read = quota_parse_iso(detail.get('missed_at')), quota_parse_iso(detail['read_at'])
    return missed is not None and (read is None or missed > read)


def quota_line(detail, t):
    """The line of a cause of the quota (a detail of ``quota.findings``, #1093), with the texts
    ``t``: the alert on ``[run].alert_issue`` and the notice in the mailbox (#1097) share it."""
    kind = detail.get('kind')
    if kind == QUOTA_EXHAUSTED:
        return t('quota_exhausted', group=detail['group'], since=detail.get('since'),
                 until=detail.get('until'), reading=quota_reading(detail, t))
    if kind == QUOTA_STALE:
        failed = quota_failed(detail, t)
        if 'read_at' in detail:
            missed = (t('quota_missed', missed_at=detail['missed_at'])
                      if 'missed_at' in detail else '')
            return t('quota_stale', group=detail['group'], hours=f'{detail["hours"]:g}',
                     missed=missed, reading=quota_reading(detail, t), failed=failed)
        return t('quota_stale_none', group=detail['group'], hours=f'{detail["hours"]:g}',
                 since=detail.get('since'), missed_at=detail['missed_at'], failed=failed)
    return t(kind, group=detail['group'], threshold=f'{detail["threshold"]:g}',
             window=quota_window(detail, t), read_at=detail['read_at'])


def _timestamp(value):
    """Seconds since the epoch of an ISO 8601 date with its zone, as GitHub writes them, or
    None when ``value`` is not one."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment.timestamp() if moment.tzinfo is not None else None


def with_native_reviews(comments, reviews):
    """``comments`` with, among them, each native review of ``reviews`` (``pr_reviews``) that
    carries a ``review`` record (#325), as a comment would be: ``{id: None, review_id, native:
    True, author, body, created_at}``. A review goes before the first comment written at the
    same time or later, so that the records written after it follow it; a pending review, not
    published, is left out. Every other native review stays out of the conversation, as before.
    ``comments`` without a time (``created_at``) never move a review."""
    native = []
    for review in reviews:
        at = _timestamp(review.get('submitted_at'))
        body = review.get('body') or ''
        if (at is None or review.get('state') == 'PENDING'
                or read_marker(body, 'review') is None):
            continue
        native.append((at, {'id': None, 'review_id': review.get('id'), 'native': True,
                            'author': {'login': review.get('login')}, 'body': body,
                            'created_at': review['submitted_at']}))
    if not native:
        return list(comments)
    native.sort(key=lambda item: item[0])
    merged = []
    for comment in comments:
        at = _timestamp(comment.get('created_at'))
        while native and at is not None and native[0][0] <= at:
            merged.append(native.pop(0)[1])
        merged.append(comment)
    return merged + [review for _, review in native]


def rerun_waiting(record, details):
    """Whether the checks ``details`` of a head still fail with exactly the checks its re-run
    ``record`` replaces (#200): a re-run job is a new check run, with a new link."""
    failed = {c.get('link') for c in details if c.get('bucket') == 'fail'}
    return bool(failed) and failed <= set(record['checks'])


class Workers:
    """The actions running in continuous mode (#227): up to ``slots`` at once, each in a thread
    of its own. ``ended()`` tells whether an action ended since the latest ``clear()``. Safe
    across threads."""

    def __init__(self, slots):
        self.slots = slots
        self._pool = ThreadPoolExecutor(max_workers=slots, thread_name_prefix='devloop-action')
        self._lock = threading.Lock()
        self._released = threading.Condition(self._lock)
        self._running = {}  # key: (action, numbers it touches)
        self._excluded = set()  # the numbers ``excluding`` holds
        self._ended = threading.Event()

    def running(self):
        """``(action, numbers)`` of the actions running now, in the order they started."""
        with self._lock:
            return list(self._running.values())

    def free(self):
        return self.slots - len(self.running())

    def full(self):
        return self.free() <= 0

    def ended(self):
        return self._ended.is_set()

    def clear(self):
        self._ended.clear()

    def start(self, action, numbers, job):
        """Run ``job()`` in a free slot; ``action`` and ``numbers`` count as running from now
        until it returns."""
        key = object()
        numbers = frozenset(numbers)
        with self._released:
            # An action on a number ``excluding`` holds starts once it is released (#1255).
            while numbers & self._excluded:
                self._released.wait()
            self._running[key] = (action, numbers)

        def run():
            try:
                job()
            finally:
                # Under the lock: whoever sees the action gone from running() sees ended() too.
                with self._lock:
                    del self._running[key]
                    self._ended.set()
        self._pool.submit(run)

    @contextmanager
    def excluding(self, numbers):
        """A block where no action on ``numbers`` runs (#1255): it yields False when one runs
        now, or another block holds one of them; True otherwise, and until its end an action
        admitted on one of them waits to start (``start``)."""
        numbers = frozenset(numbers)
        with self._lock:
            clear = not (numbers & self._excluded or any(
                numbers & touched for _, touched in self._running.values()))
            if clear:
                self._excluded |= numbers
        try:
            yield clear
        finally:
            if clear:
                with self._released:
                    self._excluded -= numbers
                    self._released.notify_all()

    def close(self):
        """Wait for the running actions and release the threads."""
        self._pool.shutdown(wait=True)


class TickLog:
    """The tick log, safe across threads: each message reaches ``sink`` whole, one at a time.
    While a thread runs inside ``prefixed(prefix)``, each line of its messages is written on its
    own, starting with ``prefix``, so that the lines of parallel actions never mix (#176).
    Outside it a message reaches ``sink`` unchanged."""

    def __init__(self, sink):
        self.sink = sink
        self._lock = threading.Lock()
        self._local = threading.local()

    @property
    def prefix(self):
        return getattr(self._local, 'prefix', '')

    @contextmanager
    def prefixed(self, prefix):
        previous = self.prefix
        self._local.prefix = prefix
        try:
            yield
        finally:
            self._local.prefix = previous

    def __call__(self, message):
        prefix = self.prefix
        with self._lock:
            if not prefix:
                self.sink(message)
                return
            for line in str(message).split('\n'):
                self.sink(f'{prefix} {line}')


def label_admitters(author, trusted_users, supervisor=None, devloop_logins=()):
    """The logins whose ``agent:ready`` and priority labels count on an issue opened by
    ``author`` (#178): the trusted users, and ``supervisor`` (the login of the supervisor's
    app, None without one) only when the author is a trusted user or one of
    ``devloop_logins``, the logins of devloop's apps."""
    admitters = set(trusted_users)
    if supervisor and author and (author in admitters or author in devloop_logins):
        admitters.add(supervisor)
    return admitters


def issue_ref(key):
    """``#N`` for an issue of the repository, ``owner/name#N`` for one of another (#277):
    ``key`` is ``(repo, number)``, ``repo`` empty for the repository's own issues."""
    repo, number = key
    return f'{repo}#{number}' if repo else f'#{number}'


def dependency_cycles(edges):
    """The issues on a dependency cycle (#277), as ``{issue: members}``: ``edges`` maps each
    issue to the open issues that block it, ``members`` are the issues of its cycle (those it
    reaches and that reach it), sorted. An issue that blocks itself is a cycle of one."""
    def reach(start):
        seen, todo = set(), list(edges.get(start, ()))
        while todo:
            node = todo.pop()
            if node not in seen:
                seen.add(node)
                todo.extend(edges.get(node, ()))
        return seen

    reached = {node: reach(node) for node in edges}
    return {node: sorted(m for m in reached[node] if node in reached.get(m, ()))
            for node in edges if node in reached[node]}


def pr_counts_line(snapshot, cfg):
    """The counters, as the tick log and ``status`` show them: the two limits, and the PRs in
    full hold, counted apart (#1166)."""
    working, parked_prs, held = pr_counts(snapshot, cfg)
    return (f'open PRs: {working}/{cfg.max_open_prs} in progress (max_open_prs), '
            f'{parked_prs}/{cfg.max_parked_prs} parked (max_parked_prs), '
            f'{held} in full hold ({cfg.labels.merge_hold})')


def pr_rounds(pr, cfg, reviews=None):
    """The review rounds of ``pr`` as ``status`` shows them (#289), in its text and in its JSON
    (#956): ``counted`` against ``limit`` (``max_review_rounds`` plus the ``granted`` rounds,
    #405), and those ``not_counted``, after a ``/devloop fix`` (#536). ``reviews`` as for
    ``pr_status_line``."""
    reviews = pr.reviews if reviews is None else reviews
    waive = waiver(cfg, pr.fixes, pr.closures)  # with the rounds after a /devloop fix (#536)
    granted = pr.granted_rounds
    return {'counted': counted_rounds(reviews, **waive),
            'limit': cfg.max_review_rounds + granted, 'granted': granted,
            'not_counted': len(waived_rounds(reviews, **waive))}


def pr_status_line(pr, cfg, reviews=None):
    """A PR as ``status`` shows it (#289): its labels, the rounds counted against
    ``max_review_rounds`` (``rounds=3/3``, with the rounds that did not count, if any), CI and
    the merge state. ``reviews`` are the PR's review records when the snapshot did not read
    them (``Dispatcher.status_reviews``); by default ``pr.reviews``."""
    labels = ', '.join(sorted(l for l in pr.labels if l.startswith('agent:')))
    figures = pr_rounds(pr, cfg, reviews)
    granted, waived = figures['granted'], figures['not_counted']
    rounds = (f'rounds={figures["counted"]}/{figures["limit"]}'
              + (f' (+{granted} granted)' if granted else '')
              + (f' (+{waived} not counted)' if waived else ''))
    conflict = ' CONFLICT with ' + cfg.base_branch if pr.merge_state == 'conflict' else ''
    return (f'PR #{pr.number} (issue #{pr.issue}) [{labels}] {rounds} ci={pr.checks} '
            f'merge={pr.merge_state}{conflict}')


def round_limit_reason(lead, reviews, fixes, syncs, limit, granted=0, grantable=False,
                       trusted=(), cap=0, closures=(), language=ENGLISH):
    """The reason of a ``round_limit`` escalation (#289): ``lead``, then the rounds of
    ``reviews`` that count against ``limit`` (``max_review_rounds`` plus the ``granted`` rounds,
    #405), each with its reason, and those that do not, so that the operator sees where the
    limit comes from: with the ``trusted`` users, the ``cap`` and the finding ``closures`` of
    ``waiver``, also the reviews after a ``/devloop fix`` of a trusted user on an approved
    head, with who asked it (#536). ``grantable``: a ``round_grantable`` escalation, whose next
    round the supervisor may grant. ``language``: the project's, of the text (#635)."""
    t = TEXTS.texts(language)
    rounds = round_reasons(reviews, fixes, syncs, trusted, cap, closures, language)
    counted = [(n, why) for n, why, counts in rounds if counts]
    more = t('rounds_more', granted=granted) if granted else ''
    text = (lead.rstrip() + '\n\n'
            + t('rounds_counted', count=len(counted), limit=limit, more=more) + '\n\n'
            + ('\n'.join(f'- round {n}: {why}' for n, why in counted) or t('rounds_none')))
    free = [(n, why) for n, why, counts in rounds if not counts]
    if free:
        text += ('\n\n' + t('rounds_free') + '\n\n'
                 + '\n'.join(f'- round {n}: {why}' for n, why in free))
    if grantable:
        return text + '\n\n' + t('rounds_delegation')
    return text + '\n\n' + operator_rounds_text(language)


def control_command(body):
    """Whether a comment is a devloop command: its first line starts with ``/devloop``."""
    lines = (body or '').strip().splitlines()
    return bool(lines) and lines[0].split()[:1] == ['/devloop']


def preflight_hash(title, body, comments, trusted_users, automatic, accepted=None,
                   decisions=(), delegated=()):
    """The hash that binds a readiness check to the issue text: title, body and the comments of
    trusted users, without devloop's own records (``automatic(comment)``) and without
    ``/devloop`` commands (a supervisor command after the attribution header too, #182). Any
    other trusted comment counts, header or not, and so does a dispatcher record of defaults
    the supervisor accepted (``accepted(comment)``, #182), as a trusted comment would.

    ``decisions``: the comments that record a decision of the operator (``issue_decisions``,
    #472), each by its author, its time and its text: a ``/devloop approve`` (#483) is a command,
    so its text is not among the others. Their validity depends on the history of the text,
    not only on the text: a change of the title or body, undone later, leaves the text as it was
    but drops them, and with them the hash, so the check that relied on them runs again. Without
    such comments the hash is the one of before #472.

    ``delegated``: the comments of the delegated decisions of the assistant
    (``delegated_decisions``, #1063), the same way and apart from ``decisions``: a new one runs
    the check again, which reads it; without them the hash is the one of before #1063."""
    accepted = accepted or (lambda comment: False)
    kept = [[(c.get('author') or {}).get('login'), c.get('body') or ''] for c in comments
            if accepted(c) or ((c.get('author') or {}).get('login') in trusted_users
                               and not automatic(c) and not control_command(c.get('body'))
                               and supervisor_command(c.get('body')) is None)]
    request = [title or '', body or '', kept]
    if decisions:
        request.append([[c['author']['login'], c['created_at'], c.get('body') or '']
                        for c in decisions])
    if delegated:
        # Tagged, so that it never reads as the decisions of the operator.
        request.append(['delegated', [[c['author']['login'], c['created_at'],
                                       c.get('body') or ''] for c in delegated]])
    data = json.dumps(request, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def base_revocation(record, head):
    """Whether the policy record ``record`` revoked the approval of ``head`` because the base
    branch advanced (#252): a ``stale`` event on that head whose base checks (``bases``, #160)
    show a base that touched the PR, conflicted with it, or could not be verified. A revocation
    for anything else (level, reviewers, policy, a missing approval) writes no such check, or
    only ``disjoint`` ones."""
    if not isinstance(record, dict) or record.get('event') != 'stale':
        return False
    receipt, bases = record.get('receipt'), record.get('bases')
    return (isinstance(receipt, dict) and receipt.get('head') == head
            and isinstance(bases, list) and bool(bases)
            and all(isinstance(c, dict) for c in bases)
            and any(c.get('outcome') != 'disjoint' for c in bases))


def untrusted_change(history, ready_label, trusted_users, admitters=None, language=ENGLISH):
    """Why the issue's title or body can no longer be trusted, in ``language`` (#635), or
    None.

    Trust comes from one of ``admitters`` (``label_admitters``, the trusted users by default)
    adding ``ready_label`` in its latest ``labeled`` event (``ready_approval``); a later change
    to the title or the body by anyone outside ``trusted_users`` voids it until the label is
    added again. GitHub timestamps have one-second granularity, so an untrusted change in the
    same second as the label cannot be proven to precede it and voids trust too.
    """
    t = TEXTS.texts(language)
    admitters = trusted_users if admitters is None else admitters
    approved = ready_approval(history['labeled'], ready_label, admitters)
    if not approved:
        return t('untrusted_no_label', label=ready_label)
    since = approved[1]
    edited = history['last_edited_at']
    if edited and edited >= since and history['editor'] not in trusted_users:
        return t('untrusted_text', who=history['editor'], label=ready_label)
    for who, at in history['renamed']:
        if at >= since and who not in trusted_users:
            return t('untrusted_title', who=who, label=ready_label)
    return None


class Dispatcher(SupervisionMixin, PreflightMixin, MergeMixin, ActionsMixin, ConclaveMixin,
                 AdvisoryMixin, ChoiceMixin, DefaultMixin, BaseMixin, IntegrityMixin,
                 WaitsMixin):
    """``gh`` acts as the dispatcher: it implements the ports of ``ports.Backend`` (tracker,
    code review and CI), and the dispatcher uses nothing else of it. ``identities``
    (``apps.Identities``) gives each agent its own GitHub identity; without it every actor uses
    ``gh``. ``activity`` (``activity.Activity``) records the running action for ``devloop
    status``. ``ledger`` (``ledger.Ledger``) records evidence and telemetry of each step (#133)."""

    @property
    def cfg(self):
        """The configuration: ``devloop run`` gives a new one before each tick (#278, #980). In
        the threads of an action of the continuous mode, the current one with the operating
        limits the action started with (``config.ACTION_KEYS``): the action keeps them to its
        end, while the delegations and the other keys of #278 are those of the tick."""
        cfg = self.__dict__['_cfg']
        held = self.__dict__.get('_held')
        values = getattr(held, 'values', None)
        if not values or not is_dataclass(cfg):
            return cfg
        if getattr(held, 'base', None) is not cfg:  # a new current one: merged again
            changed = {k: v for k, v in values.items() if getattr(cfg, k, v) != v}
            held.merged = replace(cfg, **changed) if changed else cfg
            held.base = cfg
        return held.merged

    @cfg.setter
    def cfg(self, value):
        self.__dict__['_cfg'] = value

    # How long a step that prepares a worktree waits for disk space before it looks again
    # (#1255, ``_disk_room``).
    disk_retry_seconds = 60

    def __init__(self, cfg, gh: Backend, ws, runner, log=print, identities=None, activity=None,
                 ledger=None, merger=None, pinner=None, memory=None, clock=time.time,
                 advisory_results=None, advisory_failures=None, housekeeping=None,
                 main_alerts=None, pending_pushes=None, notifier=None, test_cost=None,
                 choice_start=None, agent_defaults=None, queue_notices=None,
                 operator_waits=None, visual_snapshots=None, conditional_selections=None,
                 quota_state=None, quota_alerts=None, choice_resume=None,
                 disk_reservations=None):
        # The operating limits an action of the continuous mode started with, in its threads
        # (#980).
        self._held = threading.local()
        self.cfg = cfg
        # The reservations of disk space of the steps that prepare a worktree (#1255,
        # ``diskspace.Reservations``): in ``state_dir`` from ``devloop``, in memory without it.
        self.disk_reservations = (disk_reservations if disk_reservations is not None
                                  else DiskReservations())
        # The runtime defaults of the implementer and of the reviewers of the project (ADR
        # 0012, P12-5, ``agentdefault.Store``): in ``state_dir`` from ``devloop``, in memory
        # without it; the error of its latest read, logged once, and the commands of
        # ``[report] issue`` this process answered (``DefaultMixin``).
        self.agent_defaults = agent_defaults if agent_defaults is not None else AgentDefaults()
        self._defaults_error = ''
        self._default_done = set()
        # The history of the cost of the local tests and its alerts (#761,
        # ``testcost.History``), in ``state_dir`` from ``devloop``; None: no measure is kept nor
        # compared (``_test_cost``). Its pending alerts are published by one thread at a time
        # (``_flush_test_cost``).
        self.test_cost = test_cost
        self._test_cost_lock = threading.Lock()
        # The one local verification at a time of the commands whose processes devloop does
        # not govern (#1200, ``localtests.Slot``), shared by the threads of parallel actions.
        self.capacity = Slot()
        # The notices to the operator outside GitHub (#593, ``notify.Notifier``), or None: the
        # ping of each alert on ``[run].alert_issue`` (``_ping_alert``).
        self.notifier = notifier
        # The notices of the queue (#1051, ``queuenotice.QueueNotices``), or None: the stopped
        # queue at each tick (``_queue_notices``), the cap of the authorizations of the
        # supervisor at its refusals (``_supervisor_authorization``).
        self.queue_notices = queue_notices
        # The episodes of the operator's waits told by the notifier (#1052, ``waits.Episodes``):
        # in ``state_dir`` from ``devloop``, in memory without it.
        self.operator_waits = (operator_waits if operator_waits is not None
                               else Episodes(log=log))
        # The commit of the base branch whose red CI was last alerted (#459, ``MainAlerts``):
        # in ``state_dir`` from ``devloop``, in memory without it; and the one this process
        # last logged.
        self.main_alerts = main_alerts if main_alerts is not None else MainAlerts()
        self._main_logged = None
        # The cleanup of state_dir (#380, ``housekeeping.Housekeeping``), or None: run at a
        # tick with nothing running (``_housekeeping``).
        self.housekeeping = housekeeping
        # Wall-clock seconds, and since when each head waits for its CI (#263): the time of
        # the dispatcher's own push, else its commit date, read once.
        self.clock = clock
        self._ci_since = {}
        # Since when the ci finding of a head waits for the log of a failed job (#1055), by
        # (PR, head, run), as the list of the ``ci_log_wait`` data the journal would hold
        # (``pick_ci_log_wait``), when the journal cannot record it (``_ci_log_started``).
        self._ci_log_since = {}
        # Why the CI of a head is expected, by head, once read in full, and whether each
        # earlier commit of a PR had CI (#788, ``_ci_expected``).
        self._ci_evidence = {}
        self._earlier_ci = {}
        # Whether a read of the required checks met the 403 of the plan (#884): no required
        # check, without retry until the dispatcher restarts, and the log says it once.
        self._required_plan = False
        # The choices of the implementer of the issues (ADR 0012, P12-2, ``_agent_choices``):
        # when the previous tick read them (None before the first), the number of ``impl:``
        # label events of each issue after its latest answer, the issues to read again, the
        # ignored commands already logged and the commands answered, by the ids of their
        # comments.
        self._choice_since = None
        self._choice_counts = {}
        self._choice_watch = ()
        self._choice_ignored = set()
        self._choice_done = set()
        # The choices of the reviewers of the PRs (ADR 0012, P12-3, ``_reviewer_choices``): the
        # PRs with a command found by ``_agent_choices``, the ``rev:`` labels of each PR the
        # latest read left, and the PRs to read again; the PRs updated since the previous tick,
        # found by ``_agent_choices``, and the number of ``rev:`` label events of each PR after
        # its latest answer.
        self._choice_prs = set()
        self._rev_seen = {}
        self._rev_watch = ()
        self._rev_updated = set()
        self._rev_counts = {}
        # The time of the migration of the impl: labels of before (``ChoiceStart``): in
        # ``state_dir`` from ``devloop``, in memory without it.
        self.choice_start = choice_start if choice_start is not None else ChoiceStart()
        # The read of the updates of the choices not completed yet (#1219, ``ChoiceResume``), so
        # that the first tick after a restart resumes it: in ``state_dir`` from ``devloop``, in
        # memory without it; whether this process has one kept, to remove once it completes.
        self.choice_resume = choice_resume if choice_resume is not None else ChoiceResume()
        self._choice_resuming = False
        # The pushes of a step's branch that failed twice for a transient error of the remote
        # (#645, ``PendingPushes``), by issue or PR, for a retry that pushes the commits of the
        # turn again without a new turn: in ``state_dir`` from ``devloop``, so that a restart
        # does not lose them; in memory without it.
        self.pending_pushes = (pending_pushes if pending_pushes is not None
                               else PendingPushes())
        # The visual reference of each implementation without a PR yet (#1061,
        # ``visual.Snapshots``), for its retries: in ``state_dir`` from ``devloop``, so that a
        # restart does not lose it; in memory without it.
        self.visual_snapshots = (visual_snapshots if visual_snapshots is not None
                                 else VisualSnapshots())
        # The conditional instructions frozen for each issue (#1074,
        # ``conditional.Selections``): in ``state_dir`` from ``devloop``, so that a restart does
        # not lose them; in memory without it.
        self.conditional_selections = (conditional_selections
                                       if conditional_selections is not None
                                       else ConditionalSelections())
        # The pin after a merge (#174, ``pin.AutoPin``), used only with ``[pin] auto = true``.
        self.pinner = pinner
        self.gh = gh
        # Merges run with the merger's app when there is one (#201, ``Identities.merger``),
        # otherwise with the local ``gh`` login devloop runs with (#172): no other app, the
        # dispatcher's included, gets ``contents=write``.
        self.merger = merger if merger is not None else gh
        self.ws = ws
        self.runner = runner
        # Shared by the threads of parallel actions (#176): one line at a time.
        self.log = log if isinstance(log, TickLog) else TickLog(log)
        self.identities = identities
        self.activity = activity
        self.ledger = ledger  # bound to the dispatcher's signature (``ledger`` below)
        # The issue of each devloop PR seen (#362, ``_work_issue``): its branch, checked against
        # the dispatcher's marker (``_devloop_pr``).
        self._issue_of = {}
        # The ``attempt`` of the marker of each devloop PR seen (#384, ``_turn_attempt``), None
        # for a PR whose marker has none.
        self._pr_attempts = {}
        # The models found unavailable (``unavailability.Memory``, #151), or None: every turn
        # starts from the configured model.
        self.memory = memory
        # Latest quota readings per quota group (``quota.Store``, ADR 0010, section 4.4,
        # #1091), or None: updated when a turn's CLI reports quota windows.
        self.quota_state = quota_state
        # The alerts of the quota and the groups expected to have a reading (``quota.Alerts``,
        # ADR 0010, section 4.5, #1093), or None: no alert of the quota. Its pending alerts are
        # published by one thread at a time (``_flush_quota``).
        self.quota_alerts = quota_alerts
        self._quota_lock = threading.Lock()
        # The ``delivery`` of the notices of the quota sent but not yet recorded delivered
        # (#1097, ``_notify_quota``): this dispatcher records them again without a new send.
        self._quota_sent = set()
        # The advisory turns run and not yet published (#369, ``AdvisoryResults``): in
        # ``state_dir`` from ``devloop``, in memory without it.
        self.advisory_results = (advisory_results if advisory_results is not None
                                 else AdvisoryResults())
        # The failed advisory actions of each head (#381, ``AdvisoryFailures``): in
        # ``state_dir`` from ``devloop``, in memory without it.
        self.advisory_failures = (advisory_failures if advisory_failures is not None
                                  else AdvisoryFailures())
        # Continuous mode (#227): set by ``devloop run`` with parallel actions, a tick starts
        # its actions in these ``Workers`` and does not wait for them.
        self.workers = None
        # The roles at rest (#684, ``rest.RestHold``), set by ``devloop`` with ``[run]
        # rest_dir``: while a role is at rest no readiness check nor implementation starts.
        self.rest = None
        # Continuous mode (#301): ``(sha12, since)`` of the new pinned copy whose restart waits
        # for the running actions, or None.
        self._restart = None
        # Whether a tick of this process already checked the rename of agent:needs-operator
        # (#248, ``_transition_labels``).
        self.labels_checked = False
        # Whether this process already warned of the size of the journal (#397,
        # ``_watch_journal``), and the dropped publications it already logged
        # (``_signal_dropped``).
        self._journal_warned = False
        self._drops_logged = set()

    @property
    def ledger(self):
        return self._ledger

    @ledger.setter
    def ledger(self, ledger):
        """The ledger edits only the round registers the dispatcher signed (#325), and writes
        in the project's ``language`` (#631)."""
        if ledger is not None:
            ledger.signed = self._signed
            ledger.language = self.cfg.language
        self._ledger = ledger

    # Identities ------------------------------------------------------------
    # An agent key acts with the app it declares (``Config.app_of``, ADR 0005, P5-3, #407): an
    # implementer with the role app ``implementer``, a reviewer with its agent's app. The key of
    # a historical record no longer configured, such as ``claude``, is looked up as an app.
    def _as(self, actor, permissions) -> Backend:
        """The GitHub client ``actor`` acts with, holding only ``permissions``."""
        return (self.identities.github(self.cfg.app_of(actor), permissions) if self.identities
                else self.gh)

    @contextmanager
    def _tick_reads(self):
        """The reads of a tick that plan (#1162, ``tickreads.TickReads``): within the block
        the dispatcher's client, and the ledger's when it is the same, reuse the lists and
        threads already read, until a write drops them. At its end the client is the one of
        before again, so the actions, and their reads again before a merge or a start, read
        GitHub themselves."""
        client = self.gh
        reads = TickReads(client)
        ledger = (self.ledger if self.ledger is not None
                  and getattr(self.ledger, 'gh', None) is client else None)
        self.gh = reads
        if ledger is not None:
            ledger.gh = reads
        try:
            yield reads
        finally:
            if self.gh is reads:
                self.gh = client
            if ledger is not None and ledger.gh is reads:
                ledger.gh = client
            reads.close()

    def _git_auth(self, actor, permissions):
        return (self.identities.git_auth(self.cfg.app_of(actor), permissions) if self.identities
                else None)

    def _app_login(self, actor):
        return self.identities.login(self.cfg.app_of(actor)) if self.identities else None

    def _wrote_as_agent(self, login, key):
        """Whether ``login`` may write the record of the configured agent ``key`` as an agent
        of its own (a review, a readiness check, a conclave's): never for a key that signs with
        a role app (#407), whose app is shared by every implementer and signs only their
        work."""
        return (key in self.cfg.agents and not self.cfg.signs_for_role(key)
                and self._wrote(login, key))

    def _wrote(self, login, actor):
        """Whether ``login`` may write records for ``actor``: the actor's app if it has one,
        otherwise a trusted user."""
        expected = self._app_login(actor)
        return login == expected if expected else login in self.cfg.trusted_users

    # Snapshot ------------------------------------------------------------
    def _markers(self, pr, comments, kind):
        """Records of ``kind`` from the identities allowed to write them, at most one per
        comment: fixes from an implementer of the PR (its marker's, or one a change of the
        implementer chose, ADR 0012, P12-6), CI verdicts and policy records from the
        dispatcher, reviews from the configured agent named in the record, never the
        implementer nor the merger."""
        return [record for _, record in self._marker_entries(pr, comments, kind)]

    def _marker_entries(self, pr, comments, kind, problems=None):
        """``(position in comments, record)`` for each record ``_markers`` accepts.

        ``comments`` may hold native reviews (``_pr_thread``): one counts only as the
        ``review`` record of an agent with an app of its own, written with that app (#325).
        A review counts only if each finding key it carries is ``round/owner/ID`` of the review
        itself. ``problems`` collects reviews that an identity allowed to write records wrote
        but whose findings have no reconstructible owner: a review without a reviewer, or with
        keys of another round or owner."""
        implementer = pr.meta.get('implementer')
        # A fix or a sync is written by an implementer of the PR: that of its marker, or one a
        # change of the implementer chose (ADR 0012, P12-6), as the dispatcher's records of
        # ``comments`` say.
        implementers = (pr_implementers(pr.meta, self._pr_implementer_records(comments))
                        if kind in ('fix', 'sync') else ())
        found = []
        for position, comment in enumerate(comments):
            record = read_marker(comment.get('body', ''), kind)
            if record is None:
                continue
            login = (comment.get('author') or {}).get('login')
            if kind in ('fix', 'sync'):
                actor = next((key for key in implementers if self._wrote(login, key)),
                             implementer)
            elif kind in ('policy', 'finding', 'rerun'):
                actor = DISPATCHER
            elif record['source'] in ('ci', INTEGRITY):
                # A CI round, or a round of the integrity check of the diff (#820).
                actor = DISPATCHER
            elif not isinstance(record.get('reviewer'), str) or not record['reviewer']:
                if problems is not None and self._writes_records(login):
                    problems.append(TEXTS.texts(self.cfg.language)(
                        'review_no_reviewer', round=record['round']))
                continue
            elif (record['reviewer'] in (implementer, CI, INTEGRITY)
                  or record['reviewer'] not in self.cfg.agents
                  or self.cfg.signs_for_role(record['reviewer'])):
                # Only a configured agent reviews: never the implementer, nor one of devloop's
                # own apps, such as the merger, whose app only merges (#201), nor an agent that
                # signs with the implementer's role app (#407).
                continue
            else:
                actor = record['reviewer']
            if not (actor and self._wrote(login, actor)):
                continue
            if comment.get('native') and not (kind == 'review' and record['source'] == 'agent'
                                              and self._app_login(actor)):
                # A native review is a record only for an agent with an app of its own, written
                # with that app (#325); the other agents keep the review comment.
                continue
            if kind == 'review':
                owner = owner_of(record)
                wrong = [f['key'] for f in record['blocking_findings']
                         if 'key' in f and f['key'] != finding_key(record['round'], owner, f['id'])]
                if wrong:
                    if problems is not None:
                        problems.append(TEXTS.texts(self.cfg.language)(
                            'review_other_owners', round=record['round'], owner=owner,
                            keys=', '.join(f'`{k}`' for k in wrong)))
                    continue
            found.append((position, record))
        return found

    def _pr_thread(self, number):
        """The conversation of PR ``number`` as the review records need it (#325): its comments
        and, among them in the order of their times, the native reviews that carry a ``review``
        record (``with_native_reviews``). Who may have written each record is checked by
        ``_marker_entries``, as for a comment."""
        return with_native_reviews(self.gh.pr_comments(number), self.gh.pr_reviews(number))

    def _writes_records(self, login):
        """Whether ``login`` may write some devloop record: an agent's, or the dispatcher's."""
        return any(self._wrote(login, actor) for actor in (*self.cfg.agents, DISPATCHER))

    def _finding_commands(self, pr, comments, state):
        """Closures asked with ``FINDING_COMMAND`` lines and not recorded yet, one per open
        finding, from comments trusted users wrote in person. A command from anyone else,
        malformed, or naming a finding that never existed is ignored and logged; one naming a
        finding already closed has nothing left to do. The coordinator's identity is anyone
        else since #965: its closure (#606) was removed with the role (ADR 0013, point 1).

        The supervisor's identity may withdraw an integrity finding (#820) with the same
        command: only ``withdrawn``, only of an integrity finding, and only with a citation
        devloop finds in its source (``_supervisor_withdrawal``); anything else of it on an
        open finding is ignored and logged. Its command on a finding already closed is skipped
        in silence, as anyone's (#909)."""
        open_keys = {f['key'] for f in state.open}
        integrity = {f['key'] for f in state.open if f['owner'] == INTEGRITY}
        supervisor = self._supervisor_login()
        read = []

        def sources():
            if not read:
                try:
                    read.append(self._citation_sources(pr.issue))
                except (UntrustedChange, GitHubError) as exc:
                    # No source that can be read: nothing is cited, the finding stays open.
                    self.log(f'  PR #{pr.number}: the sources of the citations cannot be '
                             f'read: {exc}')
                    read.append((None, []))
            return read[0]
        pending = {}
        for comment in comments:
            body = comment.get('body') or ''
            login = (comment.get('author') or {}).get('login')
            trusted = login in self.cfg.trusted_users
            by_supervisor = not trusted and bool(supervisor) and login == supervisor
            if by_supervisor:
                # The supervisor writes its commands as the first line after the attribution
                # header, as those of its escalations (``supervision.command_line``).
                if not command_line(body).startswith(FINDING_COMMAND):
                    continue
            elif body.lstrip().startswith('> [!NOTE]'):
                continue  # text devloop or its agents published: never a command
            for line, parsed in finding_commands(body):
                why = ('the author is not a trusted user' if not (trusted or by_supervisor)
                       else 'malformed, expected `/devloop finding <round/reviewer/ID> '
                            'resolved|withdrawn <reason>`' if parsed is None
                       else 'no such finding' if parsed[0] not in state.known else None)
                if why is None and parsed[0] not in open_keys:
                    # Already closed, by this command or another: nothing left to do, for the
                    # supervisor too (#909).
                    continue
                if why is None and by_supervisor and (parsed[0] not in integrity
                                                      or parsed[1] != 'withdrawn'):
                    why = 'the supervisor only withdraws an open integrity finding'
                if why:
                    self.log(f'  PR #{pr.number}: ignored `{line[:120]}` by {login}: {why}')
                    continue
                key, status, reason = parsed
                if key in pending:
                    continue
                if by_supervisor:
                    closure = self._supervisor_withdrawal(pr, key, reason, login, sources)
                    if closure is None:
                        self.log(f'  PR #{pr.number}: ignored `{line[:120]}` by {login}: no '
                                 'citation found literally in the issue, in a /devloop approve '
                                 'of the operator or in an ADR on the base branch')
                        continue
                    pending[key] = closure
                    continue
                pending[key] = {'key': key, 'status': status, 'by': OPERATOR,
                                'author': login, 'reason': reason, 'head_sha': pr.head_sha}
        return list(pending.values())

    def _supervisor_login(self):
        """The login of the supervisor's identity, None without one. With
        ``[roles.supervisor]`` as a table (ADR 0005, P5-4, #408), the role app of
        ``[apps.supervisor]``, known by its slug: devloop reads no key of it. With the key of an
        agent, that agent's app, if it has one."""
        cfg = self.cfg
        if cfg.supervisor_actor is not None:
            return app_login(cfg.apps[SUPERVISOR].slug)
        return self._app_login(cfg.supervisor) if cfg.supervisor else None

    def _control_plane_login(self):
        """The login of the app of the control plane whose unblocks count (#953, ADR 0013,
        point 3): the app of ``[apps.control-plane]``, known by its slug, only with
        ``[delegations] control_plane`` on; None otherwise, and its commands are an untrusted
        author's. A user of ``trusted_users`` is never it."""
        return self._plane_login(self.cfg.delegations.control_plane)

    def _decision_login(self):
        """The login of the app of the control plane whose delegated decisions count (#1063,
        ADR 0013, precision of point 2): the app of ``[apps.control-plane]``, known by its slug,
        only with ``[delegations] control_plane_decisions`` on, whatever ``control_plane``
        says; None otherwise, and its ``/devloop decide`` is an untrusted author's. A user of
        ``trusted_users`` is never it."""
        return self._plane_login(self.cfg.delegations.control_plane_decisions)

    def _plane_login(self, delegated):
        """The login of the app of ``[apps.control-plane]`` when the delegation ``delegated``
        is on and the app is no user of ``trusted_users``, else None."""
        cfg = self.cfg
        app = cfg.apps.get(CONTROL_PLANE)
        if app is None or not delegated:
            return None
        login = app_login(app.slug)
        return None if login in cfg.trusted_users else login

    def _delegated_decisions(self, comments, history, taken=False):
        """``delegated_decisions`` of an issue (#1063): the ``/devloop decide`` of the app of
        the control plane (``_decision_login``), none when they do not count."""
        return delegated_decisions(comments, history, self._decision_login(),
                                   self.cfg.labels.working, taken=taken)

    def _delegated_section(self, decisions, prompt):
        """``format_delegated_decisions`` of ``decisions`` for ``prompt`` (#1063): '' when the
        delegated decisions do not count in the project."""
        return format_delegated_decisions(decisions, prompt,
                                          enabled=self._decision_login() is not None)

    def _devloop_logins(self):
        """The logins of devloop's apps whose issues count as devloop's (#178, #182): the
        agents', the dispatcher's and the supervisor's identity. The coordinator's (#595) left
        with the coordinator role (ADR 0013, step 5, #963)."""
        return ({self._app_login(actor) for actor in (*self.cfg.agents, DISPATCHER)}
                | {self._supervisor_login()}) - {None}

    def _may_hold(self, login):
        """Whether ``login`` may hold or release a merge (#172), or ask for a fix (#195): a
        trusted user, or the supervisor's identity (``_supervisor_login``)."""
        supervisor = self._supervisor_login()
        return login in self.cfg.trusted_users or bool(supervisor and login == supervisor)

    def _admitters(self, author):
        """The logins whose labels count on an issue opened by ``author`` (#178,
        ``label_admitters``): the supervisor's identity counts only when it has one, and only
        on issues of trusted users or of devloop's apps. The coordinator's identity, whose
        ``agent:ready`` and priority labels counted there too (#528, #595), left with the
        coordinator role (ADR 0013, step 5, #963)."""
        supervisor = self._supervisor_login()
        return (label_admitters(author, self.cfg.trusted_users, supervisor,
                                self._devloop_logins())
                if supervisor else set(self.cfg.trusted_users))

    # Authorization by the supervisor (#943) -----------------------------------
    def _needs_authorization(self, login, author=None):
        """Whether an ``agent:ready`` added by ``login`` on an issue opened by ``author`` admits
        it only with a valid authorization: the supervisor's identity on an issue the
        supervisor opened (#943, ``_supervisor_authorizes``: its reason in a comment). A trusted
        user's never needs one. The coordinator's ``/devloop authorize`` (#607) left with the
        coordinator role (ADR 0013, step 5, #962)."""
        supervisor = self._supervisor_login()
        if not supervisor or login != supervisor or login in self.cfg.trusted_users:
            return False
        return self._supervisor_authorizes(author)

    def _supervisor_authorizes(self, author):
        """Whether the supervisor authorizes, itself, the issues opened by ``author`` (#943, ADR
        0013, point 1): the issues its identity opened. Its ``agent:ready`` there is an
        authorization: it admits the issue only with a readiness check, which says whether it
        touches the trust policy or the powers of a role (``_supervisor_gate``), and with its
        reason in a comment (``_supervisor_reason``), and it starts it only within the daily cap
        (``_supervisor_authorization``)."""
        supervisor = self._supervisor_login()
        return (bool(supervisor) and author == supervisor
                and supervisor not in self.cfg.trusted_users)

    def _supervisor_reason(self, history, comments):
        """The comment of ``comments`` with the supervisor's reason for queuing its own issue
        (#943), or None: the latest comment of the supervisor's identity with some text after
        the attribution header, that is neither a record of devloop nor a ``/devloop`` command,
        written after the latest change of the title or of the body (``changed_since``): a
        change of the text voids it, and a new reason is needed."""
        supervisor = self._supervisor_login()
        for c in reversed(list(comments)):
            if (c.get('author') or {}).get('login') != supervisor:
                continue
            body = c.get('body') or ''
            line = command_line(body)
            if not line or line.startswith('/devloop') or carries_record(body):
                continue
            if not changed_since(history, c.get('created_at')):
                return c
        return None

    def _unauthorized_text(self, login, author):
        """Why the ``agent:ready`` of ``login`` on an issue opened by ``author`` is ignored for
        lack of an authorization (``_needs_authorization``), for the log."""
        if not self.cfg.preflight:
            return ('an issue the supervisor opened is admitted by its own label only with a '
                    'readiness check (preflight)')
        return ('no reason of the supervisor, in a comment written after the latest change of '
                'the title or of the body, holds for its current text')

    def _authorization(self, history, comments):
        """The authorization that holds for the issue's current title and body, or None: on an
        issue the supervisor opened, its reason (``_supervisor_reason``, #943), only with a
        readiness check."""
        if not self._supervisor_authorizes(history['author']) or not self.cfg.preflight:
            return None
        return self._supervisor_reason(history, comments)

    def _ready_admitters(self, history, comments):
        """The logins whose ``agent:ready`` admits the issue of ``history`` now: those of
        ``_admitters``, without the supervisor's identity when its label
        needs an authorization (``_needs_authorization``: its own reason, #943) and none holds
        for the current text."""
        admitters = self._admitters(history['author'])
        supervisor = self._supervisor_login()
        if (supervisor in admitters and self._needs_authorization(supervisor, history['author'])
                and self._authorization(history, comments) is None):
            admitters.discard(supervisor)
        return admitters

    def _unauthorized_ready(self, number):
        """Why the latest ``agent:ready`` of issue ``number``, read now, does not admit it for
        lack of an authorization (``_needs_authorization``: the supervisor's reason on its own
        issue, #943), or ''. The latest ``labeled`` event decides even when devloop removed the
        label since, at the takeover: an implementation that waited for the base branch (#459)
        starts again only while one holds too."""
        if not self._supervisor_login():
            return ''
        history = self.gh.issue_history(number)
        approved = ready_approval(history['labeled'], self.cfg.labels.ready,
                                  self._admitters(history['author']))
        if approved is None or not self._needs_authorization(approved[0], history['author']):
            return ''
        if self._authorization(history, self.gh.issue_comments(number)) is not None:
            return ''
        return (f'{self.cfg.labels.ready} by {approved[0]}: '
                + self._unauthorized_text(approved[0], history['author']))

    def _stop_unauthorized(self, number, why):
        """Stop the start of issue ``number`` that no authorization admits (``why``, from
        ``_unauthorized_ready``, #943). A ready issue only does not start: the snapshot no
        longer admits it. One that holds ``agent:working``, an implementation that waited for
        the base branch (#459), only leaves ``agent:working``: the supervisor queues it again,
        with a new reason."""
        lb = self.cfg.labels
        if lb.working not in label_names(self.gh.issue(number).get('labels') or []):
            self.log(f'  {why}; it does not start')
            return
        self.gh.edit_labels(number, remove=[lb.working])
        self.log(f'  issue #{number}: {why}; it does not start again: {lb.working} removed')

    def _supervisor_authorization(self, number):
        """Count, at the start of issue ``number``, the authorization of the supervisor that
        admits it (#943, ADR 0013, point 1): its ``agent:ready``, the latest, on an issue it
        opened (``_supervisor_authorizes``). Returns True when
        the issue may start: no such authorization is involved, or the journal recorded it
        within the daily cap (``DelegationPolicy.authorizations_cap``, the rule of the caps of
        ADR 0013), once per issue and text, so a start again does not count twice.

        The eleventh of a UTC day, with the default cap, is refused with its reason: a comment
        of the dispatcher on the issue, and its label removed (``agent:ready``, or
        ``agent:working`` on a restart after the wait for the base branch); the next UTC day the
        count starts again. Without a journal, or one that cannot be written, the cap cannot be
        verified and the issue does not start (it fails closed), with the label kept for the
        next tick."""
        lb = self.cfg.labels
        supervisor = self._supervisor_login()
        if not supervisor:
            return True
        history = self.gh.issue_history(number)
        if not self._supervisor_authorizes(history['author']):
            return True
        approved = ready_approval(history['labeled'], lb.ready,
                                  self._admitters(history['author']))
        if approved is None or approved[0] != supervisor:
            return True
        cap = self.cfg.delegations.authorizations_cap(self.clock())
        journal = getattr(self.ledger, 'journal', None)
        try:
            counted = (None if journal is None else
                       journal.authorization(number, text_hash(history['title'],
                                                               history['body']),
                                             supervisor, cap))
        except JournalError as exc:
            self.log(f'  the authorization of the supervisor cannot be recorded: {exc}')
            journal = None
        if journal is None:
            self.log(f'  issue #{number}: the daily cap of the authorizations of the supervisor '
                     'cannot be verified without the journal of the turns; it does not start')
            return False
        if counted is not None:
            daily, new = counted
            if new:
                self.log(f'  issue #{number}: authorized by the supervisor ({daily} of {cap} '
                         'today, UTC)')
            return True
        day = iso(self.clock())[:10]
        t = TEXTS.texts(self.cfg.language)
        self.log(f'  issue #{number}: refused {lb.ready} by {supervisor}: the authorizations of '
                 f'the supervisor of {day} reached their daily cap ({cap}); label removed')
        self.gh.comment(number, dispatcher_header() + f'\n## {t("supervisor_cap_title")}\n\n'
                        + t('supervisor_cap', label=lb.ready, by=supervisor, day=day, cap=cap))
        # A restart after the wait for the base branch (#459, #672) holds agent:working, not
        # agent:ready: it leaves it too, or the restart would be planned, and refused, again
        # at every tick until the next UTC day.
        self.gh.edit_labels(number, remove=[lb.ready, lb.working])
        # The notice of the cap to the operator (#1051): one per UTC day, however many refusals.
        self._queue_notice('cap_refused', number, cap, self.cfg)
        return False

    def _queue_notice(self, method, *args):
        """``method`` of ``queue_notices`` (#1051), when there is one: a notice never stops the
        dispatcher, and its error is a line in the log."""
        if self.queue_notices is None:
            return
        try:
            getattr(self.queue_notices, method)(*args)
        except Exception as exc:  # a notice never stops the tick
            self.log(f'  queue notices: {method} failed ({type(exc).__name__}: {exc})')

    def _queue_notices(self, snap, active, cfg=None):
        """At each tick (#1051): the stopped queue, with the ``snap`` of the plan and whether an
        action runs or starts (``active``), and the end of the cap of the authorizations of the
        supervisor, with those of today in the journal (None without it); and the blocked backlog
        (#1127), with the issues escalated to the operator or to the supervisor and whether the
        operator paused devloop or the host is in maintenance; and the saturation of the queue
        (#1156), with the same pause or maintenance and, with ``[delegations] capacity`` on, the
        grants of the day in the journal and those in force (``_capacity``), which prevail over
        the overlay (#1180). ``cfg``: the configuration of the plan, with
        the temporary capacity limits of the supervisor (#412); ``self.cfg`` without it."""
        if self.queue_notices is None:
            return
        cfg = cfg or self.cfg
        self._queue_notice('queue', snap, cfg, active)
        rest = self.rest
        intentional = rest is not None and (rest.paused() is not None
                                             or rest.maintenance() is not None)
        self._queue_notice('blocked', snap, cfg, active, self._escalated_issues, intentional)
        journal = getattr(self.ledger, 'journal', None)
        # The grants of the day, for the temporary raise the saturation names (#1180).
        try:
            grants = (len(journal.grants()) if journal is not None and cfg.delegations.capacity
                      else None)
        except JournalError:
            grants = None
        # The grants in force (``_capacity``), which prevail over the overlay (#1180).
        self._queue_notice('saturated', snap, cfg, intentional, grants,
                           getattr(self, '_capacity_seen', {}))
        try:
            count = len(journal.authorizations()) if journal is not None else None
        except JournalError:
            count = None
        self._queue_notice('cap_check', count,
                           self.cfg.delegations.authorizations_cap(self.clock()), self.cfg)

    def _escalated_issues(self):
        """The open issues escalated to the operator or to the supervisor (#1127), with their
        labels of escalation: ``{number: labels}``."""
        lb = self.cfg.labels
        found = {}
        for label in sorted(lb.operator() | {lb.needs_supervisor}):
            for raw in self.gh.issues_with_label(label):
                found.setdefault(raw['number'], set()).add(label)
        return found

    def _do_unauthorized(self, number):
        """The restart of issue ``number``, whose implementation waited for the base branch
        (#459), that no authorization admits (``planning.base_restart``, #943):
        ``_stop_unauthorized``, unless one holds again now."""
        why = self._unauthorized_ready(number)
        if not why:
            self.log('  an authorization holds now; next tick')
            return
        self._stop_unauthorized(number, why)

    def _issue_decisions(self, comments, history, taken=False):
        """``issue_decisions`` of an issue (#472): neither the supervisor's identity nor any
        other app decides for the operator."""
        return issue_decisions(comments, history, self.cfg.trusted_users, self._devloop_logins(),
                               self.cfg.labels.working, taken=taken)

    def _refused_approvals(self, comments):
        """``refused_approvals`` of an issue (#483), with the apps of devloop and the
        supervisor's identity, its reasons in the project's language (#632)."""
        return refused_approvals(comments, self.cfg.trusted_users, self._devloop_logins(),
                                 language=self.cfg.language)

    def _untrusted_change(self, history):
        """``untrusted_change`` of an issue, with the admitters of its author's
        ``agent:ready``."""
        return untrusted_change(history, self.cfg.labels.ready, self.cfg.trusted_users,
                                self._admitters(history['author']),
                                self.cfg.language)

    # Supervision (#182) --------------------------------------------------------
    def _accepted(self, comment):
        """Whether ``comment`` is the dispatcher's record of defaults the supervisor accepted,
        or of its decision on the gaps of a readiness check (#258): it counts as a trusted
        comment of the issue. The supervisor's own comment never does."""
        record = read_marker(comment.get('body', ''), 'supervision')
        return (record is not None
                and (record['command'], record['outcome']) in ((ACCEPT_DEFAULTS, 'accepted'),
                                                              (DECIDE, 'decided'))
                and self._signed((comment.get('author') or {}).get('login')))

    def _request_hash(self, history, comments):
        """The hash of an issue's request (``preflight_hash``): what binds a readiness check,
        and the key of an issue step's retries. With the comments that may record a decision of
        the operator as the readiness check reads them (#472): a check whose decision no longer
        holds is not reused."""
        return preflight_hash(history['title'], history['body'], comments,
                              self.cfg.trusted_users, self._automatic, self._accepted,
                              decisions=self._issue_decisions(comments, history),
                              delegated=[c for c, _ in
                                         self._delegated_decisions(comments, history)])

    def _devloop_author(self, login):
        """Whether an issue opened by ``login`` may have its escalations decided by the
        supervisor: a trusted user or one of devloop's apps."""
        return bool(login) and (login in self.cfg.trusted_users or login in self._devloop_logins())

    def _dispatcher_records(self, comments, kind, event=None):
        """``(position, record)`` of the records of ``kind`` the dispatcher signed."""
        found = []
        for position, comment in enumerate(comments):
            record = read_marker(comment.get('body', ''), kind)
            if (record is not None and (event is None or record.get('event') == event)
                    and self._signed((comment.get('author') or {}).get('login'))):
                found.append((position, record))
        return found

    def _operator_labelers(self, number):
        """Logins of every ``labeled`` event of ``agent:needs-operator`` on issue or PR
        ``number``, oldest first, under both its names (#248): the events written before the
        rename keep the old name, and come before those of the new one."""
        lb = self.cfg.labels
        return (self.gh.labelers(number, LEGACY_NEEDS_OPERATOR)
                + self.gh.labelers(number, lb.needs_operator))

    def _operator_merge_owned(self, pr, current, notices, policy, promoted):
        """Whether ``agent:needs-operator`` on the ready ``pr`` is the dispatcher's own label of
        an operator merge (#248). ``current``: ``(position, record)`` of the latest
        ``operator_merge`` notice of the current promotion, which names the head made ready
        (the PR's head may have moved since); it counts from its own position or from the
        latest promotion (``promoted``, a position), whichever is later, since a head promoted
        again edits its notice instead of writing a new one. From there no other notice of the
        dispatcher (``notices``) and no escalation recorded in a policy record (``policy``) may
        follow, the label has no ``labeled`` event but those the notice counted and one more,
        and the dispatcher wrote that one. The label under its name before #248 is never the
        dispatcher's. Anything else, or anything uncertain, leaves the PR to the operator."""
        lb = self.cfg.labels
        if (lb.needs_operator not in pr.labels or LEGACY_NEEDS_OPERATOR in pr.labels
                or lb.ready_to_merge not in pr.labels or current is None):
            return False
        record = current[1]
        position = max(current[0], promoted)
        if any(later > position for later, _ in notices):
            return False
        # The escalations of the review level and of level 0 are policy records (#182).
        if any(later > position and entry.get('class') for later, entry in policy):
            return False
        labelers = self._operator_labelers(pr.number)
        return (len(labelers) == record['labeled'] + 1
                and self._wrote(labelers[-1], DISPATCHER))

    def _released(self, pr):
        """The dispatcher's own label of an operator merge on ``pr`` (#248), which goes with
        ``agent:ready-to-merge`` when the readiness decays without an escalation; none
        otherwise."""
        return [self.cfg.labels.needs_operator] if pr.operator_owned else []

    def _resync(self, pr):
        """``PullRequest.resync`` (#235): when the latest round is a complete agent round that
        approved an earlier head, and the PR's head differs from it only by merges of the base
        branch that git concludes without conflicts, ``{reason, round, from}``; otherwise None.
        When some of those merges are syncs whose conflicts the implementer resolved, as their
        ``sync`` markers record (#458), the reason is ``RESYNC_CONFLICTS``: the review runs
        also beyond the limit and counts only if it does not approve. A merge someone else
        resolved, a fix or any other commit gives None.

        When that round approved the PR's head itself (#252), the reason is ``BASE_CHANGED`` if
        the latest policy record after it, which only the dispatcher writes, revoked the
        approval of this head because the base branch touched the PR (``base_revocation``)."""
        latest = current_round(pr.reviews)
        if (not latest or latest[0]['source'] != 'agent' or pending_reviewers(latest)
                or round_verdict(latest) != 'approve'):
            return None
        approved = latest[0]['head_sha']
        if any(r['head_sha'] != approved for r in latest):
            return None
        if approved == pr.head_sha:
            if not base_revocation(pr.revoked, approved):
                return None
            return {'reason': BASE_CHANGED, 'round': latest[0]['round'], 'from': approved}
        try:
            merges = self.ws.resync_merges(pr.head_ref, pr.head_sha, approved)
        except WorkspaceError as exc:
            self.log(f'  resync of #{pr.number} not verifiable: {exc}')
            return None
        if merges is None:
            return None
        if not merges:
            return {'reason': RESYNC_AFTER_APPROVAL, 'round': latest[0]['round'],
                    'from': approved}
        # Merges whose conflicts someone resolved (#458): each must be the head of a sync the
        # implementer recorded, or the content may have changed in other ways.
        synced = {s.get('head_sha') for s in pr.syncs}
        if not all(commit in synced for commit in merges):
            return None
        return {'reason': RESYNC_CONFLICTS, 'round': latest[0]['round'], 'from': approved}

    def _merge_mode(self, pr):
        """The merge mode of ``pr`` now (#172): ``[merge]`` with the override of its review
        level, ``off`` when its diff touches an operator-only path. None when it cannot be
        computed."""
        try:
            receipt, paths = self._receipt_and_paths(pr)
        except (GitHubError, WorkspaceError) as exc:
            self.log(f'  merge mode of #{pr.number} not computable: {exc}')
            return None
        if receipt['head'] != pr.head_sha:
            return None
        return self.cfg.merge.mode_for(receipt['level'], paths)

    def _supervised_merge(self, pr):
        """``(supervised, mode)`` of ``pr`` now: whether its non-critical escalations go to the
        supervisor (``MergePolicy.supervised_for``, #917) and its merge mode. ``(None, None)``
        when they cannot be computed."""
        try:
            receipt, paths = self._receipt_and_paths(pr)
        except (GitHubError, WorkspaceError) as exc:
            self.log(f'  merge mode of #{pr.number} not computable: {exc}')
            return None, None
        if receipt['head'] != pr.head_sha:
            return None, None
        merge = self.cfg.merge
        return (merge.supervised_for(receipt['level'], paths),
                merge.mode_for(receipt['level'], paths))

    def _merged_prs(self, number):
        """The merged devloop PRs of issue ``number`` (#228), newest first, as ``{number,
        merge_commit}``: those from its branch that ``_devloop_pr`` recognises, whether or not
        their body still ends with the marker. Who merged them does not matter. With
        ``attempt_identity`` (#384) also those of the branch of each later attempt of the issue
        that the journal holds (``attempt_branch``)."""
        found = []
        for branch in self._issue_branches(number):
            for raw in self.gh.merged_prs(branch):
                pr = self._devloop_pr(dict(raw, headRefOid=raw.get('headRefOid') or ''))
                if pr is not None and pr.issue == number:
                    found.append({'number': pr.number,
                                  'merge_commit': (raw.get('mergeCommit') or {}).get('oid')})
        return sorted(found, key=lambda p: -p['number'])

    def _issue_branches(self, number):
        """The devloop branches of issue ``number``: that of today and, with
        ``attempt_identity`` (#384), that of each later attempt the journal holds."""
        prefix = self.cfg.branch_prefix
        branches = [attempt_branch(prefix, number, 1)]
        if self.cfg.attempt_identity and self.ledger is not None:
            branches += [attempt_branch(prefix, number, n) for n in sorted(
                {a['n'] for a in self.ledger.journal.attempts().values()
                 if a['repo'] == self.cfg.repo and a['issue'] == number and a['n'] > 1})]
        return branches

    def key_problems(self):
        """Why devloop may not start with the agent keys it has (ADR 0005, P5-3, #407), one line
        per problem, or none: an open devloop PR whose marker names as its implementer or its
        reviewer a key that is not configured, or one that names another role
        (``config.key_role``). Its fixes and syncs run with the agent its marker names, so the
        keys renamed by role change only with an empty queue (D10). Only the PRs that may be
        devloop's count (``_devloop_pr``: of this repository, by a trusted user or one of
        devloop's apps, on a devloop branch): nobody else's PR can stop devloop."""
        cfg, problems = self.cfg, []
        agents = self.identities.agent_logins() if self.identities else set()
        for raw in self.gh.open_prs():
            author = (raw.get('author') or {}).get('login')
            if raw.get('isCrossRepository') or (author not in cfg.trusted_users
                                                and author not in agents):
                continue
            if parse_branch(cfg.branch_prefix, raw.get('headRefName') or '') is None:
                continue
            meta = read_marker(raw.get('body') or '', 'pr')
            if meta is None:
                continue
            for field, role in (('implementer', 'implementer'), ('reviewer', 'reviewer')):
                if field not in meta:
                    continue
                key = meta[field]
                if not isinstance(key, str) or key not in cfg.agents:
                    problems.append(f'PR #{raw["number"]}: its marker names the {field} {key!r}, '
                                    'which is not configured')
                elif key_role(key) not in (None, role):
                    problems.append(f'PR #{raw["number"]}: its marker names the {field} {key!r}, '
                                    f'a {key_role(key)} key')
        return problems

    def _devloop_pr(self, raw):
        """A devloop PR is recognised by its branch, ``<branch_prefix><issue>``, so that it stays
        in the flow (and its branch is never overwritten) even if its marker is lost. ``meta`` is
        empty when the body no longer ends with a marker for that issue, or when the PR was not
        opened by the implementer the marker names."""
        author = (raw.get('author') or {}).get('login')
        agents = self.identities.agent_logins() if self.identities else set()
        if raw.get('isCrossRepository') or (author not in self.cfg.trusted_users
                                            and author not in agents):
            return None
        ref = raw['headRefName']
        parsed = parse_branch(self.cfg.branch_prefix, ref)
        if parsed is None:
            return None
        issue, n = parsed
        meta = read_marker(raw.get('body', ''), 'pr')
        if meta is not None and (meta['issue'] != issue
                                 or not self._wrote(author, meta['implementer'])):
            meta = None
        if meta is not None and ('attempt' in meta or n is not None) and (
                meta.get('attempt') or {}).get('n') != (n or 1):
            # One branch per attempt (#384, ``attempt_branch``): the branch of today holds the
            # first, that of a later attempt only the PR of that attempt. A marker of another
            # number, or without the attempt on a later attempt's branch, does not hold.
            meta = None
        return PullRequest(number=raw['number'], issue=issue,
                           head_ref=ref, head_sha=raw['headRefOid'],
                           title=raw['title'], body=raw.get('body', ''),
                           labels=label_names(raw['labels']), meta=meta or {},
                           merge_state=self.gh.merge_state(raw),
                           mergeable=raw.get('mergeable'), merge_status=raw.get('mergeStateStatus'),
                           author=author or '')

    def choice_lines(self, snap, reviews):
        """The lines of ``status`` with the implementer and the reviewers in effect of each
        ready issue, in start order, and of each open PR of ``snap`` (ADR 0012, P12-1), with
        the source and the scope of the choice, the runtime default of the project where no
        choice of their own holds (P12-5; ``default_status_lines`` gives its own lines).
        ``reviews``: the review records of each PR, by
        number (``status_reviews``). For an issue, the implementer is the one its takeover would
        choose now (``implementer_decision``, with the dispatcher's ``agent-choice`` record in
        effect and the area labels of its trusted admitters, read from its history), or why it
        would go to the operator; then a line for each ``impl:`` label without that record and
        for a record without its label (ADR 0012, P12-2), which the next tick settles. The
        reviewers chosen for the issue or the PR (ADR 0012, P12-3): the set in effect with its
        source and scope, the set pending with what it lacks, and the ``rev:`` labels that do
        not show the records (``reviewerchoice.status_lines``). Last, a line for each of these
        issues and PRs whose choice in effect names an agent no longer admitted (ADR 0012, P12-4,
        ``agentlabels.choice_lines``); ``unconfigured_choice_lines`` adds the other open
        issues."""
        runtime, issues, prs = self.agent_choices(snap, reviews)
        lines, unconfigured = [], []
        for c in issues:
            unconfigured += c['named']
            lines.append(issue_choice_line(self.cfg, c['number'], c['key'], c['problem'],
                                           c['source'], c['chosen'], runtime))
            lines += mismatch_lines(c['number'], c['records'], c['labels'])
            lines += reviewer_status_lines(c['number'], 'issue', c['reviewers'], c['labels'])
        for c in prs:
            pr = c['pr']
            unconfigured += c['named']
            lines.append(pr_choice_line(self.cfg, pr, c['reviews'], runtime))
            if pr.meta:
                lines += reviewer_status_lines(pr.number, 'pr', c['reviewers'], pr.labels,
                                               c['base'])
        return lines + unconfigured

    def agent_choices(self, snap, reviews):
        """``(runtime, issues, prs)``: what ``choice_lines`` shows, as data, for both ``devloop
        status`` and ``devloop status --json`` (#1002). ``runtime``: the runtime default of the
        reviewers in force (``runtime_set``), or None. ``issues``: for each ready issue, in start
        order, ``number``, ``key``, ``problem`` and ``source`` of its implementer
        (``implementer_decision``), its ``agent-choice`` ``records`` of the implementer and of the
        reviewers (``reviewers``), its set of reviewers in effect (``chosen``), its ``labels``,
        the lines of its choices that name an agent no longer admitted (``named``) and the keys
        those choices name (``implementer_choice``, ``reviewer_keys``). ``prs``: for each open PR
        of ``snap``, the ``pr`` (with ``reviewer_choice`` and ``implementer_records`` when it has
        a marker), its ``reviews``, the records of its reviewers (``reviewers``), the set of its
        marker (``base``), ``named``, ``implementer_choice`` and ``reviewer_keys``."""
        # The runtime defaults of the project (ADR 0012, P12-5), where no choice of its own holds.
        implementer, runtime = self._runtime_implementer(), self._runtime_reviewers()
        issues, prs = [], []
        for issue in sorted(snap.ready_issues, key=start_order):
            history = self.gh.issue_history(issue['number'])
            records, reviewers, chosen, named = self._issue_choices(issue['number'])
            key, _, problem, source = implementer_decision(
                self.cfg, issue.get('labels') or [], history['labeled'],
                self._admitters(history['author']), in_effect(records), implementer)
            issues.append({'number': issue['number'], 'key': key, 'problem': problem,
                           'source': source, 'records': records, 'reviewers': reviewers,
                           'chosen': chosen, 'labels': label_names(issue.get('labels') or []),
                           'named': named,
                           'implementer_choice': (in_effect(records) or {}).get('key'),
                           'reviewer_keys': list(chosen['keys']) if chosen else []})
        for pr in snap.prs:
            comments = self.gh.pr_comments(pr.number) if pr.meta else []
            reviewers = self._choice_records(comments, REVIEWERS)
            base = valid_reviewer_set(pr.meta.get(REVIEWER_CHOICE_FIELD))
            named, changed, keys = [], None, []
            if pr.meta:
                pr.reviewer_choice = reviewer_effect_set(reviewers, base)
                # The changes of its implementer (ADR 0012, P12-6).
                pr.implementer_records = self._pr_implementer_records(comments)
                # The implementer a change chose (P12-6), not the marker's without one.
                changed = (pr_implementer(pr.meta, pr.implementer_records)
                           if pr_changes(pr.implementer_records) else None)
                keys = list((pr.reviewer_choice or {}).get('keys') or ())
                named = agentlabels.choice_lines(self.cfg, f'PR #{pr.number}', changed,
                                                 reviewers=keys, pr=True)
            prs.append({'pr': pr, 'reviews': reviews.get(pr.number, pr.reviews),
                        'reviewers': reviewers, 'base': base, 'named': named,
                        'implementer_choice': changed, 'reviewer_keys': keys})
        return runtime, issues, prs

    def _issue_choices(self, number):
        """``(records, reviewers, chosen, named)`` of issue ``number``: its ``agent-choice``
        records of the implementer and of the reviewers, its set of reviewers in effect, and the
        lines of ``status`` of its choices that name an agent no longer admitted (ADR 0012,
        P12-4)."""
        comments = self.gh.issue_comments(number)
        records = self._choice_records(comments)
        reviewers = self._choice_records(comments, REVIEWERS)
        chosen = reviewer_effect_set(reviewers)
        named = agentlabels.choice_lines(self.cfg, f'issue #{number}',
                                         (in_effect(records) or {}).get('key'),
                                         chosen['keys'] if chosen else ())
        return records, reviewers, chosen, named

    def unconfigured_choice_lines(self, skip=()):
        """The lines of ``status`` of the open issues, other than those of ``skip`` (the ready
        ones, which ``choice_lines`` covers), whose choice in effect names an agent no longer
        admitted (ADR 0012, P12-4). Every open issue is read (``open_issue_numbers``), not only
        those with the label of such an agent: the labels project the set pending, and a choice
        still in effect may name an agent whose label the issue no longer has."""
        return [line for item in self.unconfigured_choices(skip) for line in item['named']]

    def unconfigured_choices(self, skip=()):
        """The open issues of ``unconfigured_choice_lines`` as data (#1002): for each, its
        ``number``, its lines (``named``) and the keys its choices in effect name
        (``implementer_choice``, ``reviewer_keys``)."""
        found, seen = [], set(skip)
        for number in self.gh.open_issue_numbers():
            if isinstance(number, int) and not isinstance(number, bool) and number not in seen:
                seen.add(number)
                records, _, chosen, named = self._issue_choices(number)
                if named:
                    found.append({'number': number, 'named': named,
                                  'implementer_choice': (in_effect(records) or {}).get('key'),
                                  'reviewer_keys': list(chosen['keys']) if chosen else []})
        return found

    def status_reviews(self, pr):
        """The review records of ``pr`` for ``status`` (#289). The snapshot reads the thread
        only of the PRs devloop works on; a PR escalated to agent:needs-operator (as after
        ``round_limit``) or agent:needs-supervisor keeps its rounds in the thread, read here
        without changing what the snapshot plans on, with its fixes (``pr.fixes``)."""
        lb = self.cfg.labels
        if not pr.meta or pr.labels & {lb.review, lb.changes, lb.ready_to_merge}:
            return pr.reviews
        comments = self._pr_thread(pr.number)
        pr.granted_rounds = self._granted_rounds(comments)  # its limit, for the line (#405)
        pr.operator_rounds = self._granted_rounds(comments, operator=True)
        # Its fixes, with the reviews before each request, and finding closures, for the
        # rounds after a /devloop fix that do not count (#536).
        entries = self._marker_entries(pr, comments, 'review')
        pr.implementer_records = self._pr_implementer_records(comments)
        pr.fixes = self._fixes(pr, comments, entries)
        pr.closures = self._closures(pr, comments)
        return [record for _, record in entries]

    def snapshot(self):
        lb = self.cfg.labels
        prs = []
        # The base branch, fetched at most once per snapshot, for the failed checks that depend
        # on it (#270) and the steps that wait for it to advance (#459).
        base_head = functools.cache(lambda: self.ws.base_head())
        # The CI of the base commit of a wait that holds, read at most once per commit: once
        # green, the step escalates host_tests instead of waiting further (#497).
        base_ci = functools.cache(self._base_ci_green)
        relabeled = {}
        for raw in self.gh.open_prs():
            pr = self._devloop_pr(raw)
            if pr is None:
                continue
            if pr.meta and pr.labels & {lb.review, lb.changes, lb.ready_to_merge}:
                thread = self._pr_thread(pr.number)
                self._read_thread(pr, thread)
                # A fix whose failed tests fail on the base too waits for it to advance (#459).
                wait = self._base_wait(thread, 'fix', pr.head_sha)
                if wait is not None and self._base_holds(wait, base_head):
                    pr.base_broken = dict(wait, ci=base_ci(wait['base']))
                    self.log(f'  PR #{pr.number}: the fix waits for {self.cfg.base_branch} to '
                             f'move past {wait["base"][:12]}, where its failed tests fail too'
                             + (', but its CI passed: host_tests' if pr.base_broken['ci']
                                else ''))
                # A veto to apply, or a review block restarted by a conclave (#142).
                self._conclave_pr_state(pr, thread)
                if not (operator_blocked(pr.labels, lb) or lb.needs_supervisor in pr.labels):
                    # A command whose escalation to the operator lost its labels by hand
                    # before this tick (#915): the PR's action, from the thread read here.
                    view = self._relabeled_command(pr.number, thread)
                    if view is not None:
                        relabeled[pr.number] = view
            # In agent:changes CI matters to close an open CI finding, and after a review that
            # asked for changes before the CI of the head was known: the fix waits for it, so
            # that a failure joins the same fix (#271, ``plan``).
            ci_open = lb.changes in pr.labels and any(
                f['owner'] == CI for f in open_findings(pr.reviews, pr.closures))
            blind = lb.changes in pr.labels and changes_before_ci(pr)
            if pr.labels & {lb.review, lb.ready_to_merge} or ci_open or blind:
                if self.ledger is not None:
                    pr.check_details = self.gh.check_details(pr.head_sha)
                    pr.checks, pr.failed_checks, pr.failed_runs = summarize_checks(
                        pr.check_details)
                else:
                    pr.checks, pr.failed_checks, pr.failed_runs = self.gh.checks(pr.head_sha)
                if self.cfg.ci.final_workflow and pr.meta:
                    # Wherever the checks are read, with or without a dispatch recorded (#882):
                    # a failed final run is a ci finding in agent:review, and with a ci finding
                    # open in agent:changes it must not let the round CI alone close it.
                    self._fold_final_ci(pr)
                record = rerun_of(pr.reruns, pr.head_sha)
                if pr.checks == 'fail' and record is not None:
                    details = (pr.check_details if pr.check_details is not None
                               else self.gh.check_details(pr.head_sha))
                    pr.rerun_waiting = rerun_waiting(record, details)
                if (pr.merge_state == 'conflict' and pr.checks == 'none'
                        and (pr.meta and lb.review in pr.labels
                             or blind and self.cfg.local_tests != 'full')):
                    # GitHub runs no pull_request workflow on a head that conflicts with the
                    # base (#392): its CI never comes. Not waited for, nor escalated as
                    # ci_missing: the sync, or the fix that aligns the branch with the base,
                    # gives the PR a new head with its own CI.
                    self.log(f'  PR #{pr.number}: no CI expected on {pr.head_sha[:12]}: it '
                             f'conflicts with {self.cfg.base_branch}, and GitHub runs no '
                             'pull_request workflow on it')
                elif (pr.meta and lb.review in pr.labels and pr.checks == 'none'
                      and not pr.ci_missing):
                    # With any local_tests: local tests do not replace a CI expected (#788).
                    pr.ci_wait, pr.ci_missing = self._ci_wait(pr)
                elif pr.meta and lb.ready_to_merge in pr.labels and pr.checks == 'none':
                    # A ready head without CI (#788): merged as a CI absent when none is
                    # expected, else back to review, as with a CI pending.
                    pr.ci_expected = self._ci_expected(pr.number, pr.head_sha)
                    if pr.ci_expected:
                        self.log(f'  PR #{pr.number}: no CI on {pr.head_sha[:12]}, but one is '
                                 'expected: ' + self._ci_why(pr.ci_expected, ENGLISH))
                elif blind and pr.checks == 'none' and self.cfg.local_tests != 'full':
                    # While #263 waits for the CI of a just pushed head, so does the fix. Past
                    # that wait the fix starts: checks still missing are not escalated, and the
                    # new head of the fix gets its own CI.
                    pr.ci_wait = self._ci_wait(pr)[0]
            if (lb.ready_to_merge in pr.labels and pr.zero_head is not None
                    and zero_labels_hold(pr, self.cfg.review_policy)):
                pr.zero_problem = self._zero_problem(pr)
            if pr.meta and pr.labels & {lb.review, lb.ready_to_merge} and pr.zero_head is None:
                pr.acceptance = self._acceptance_problems(pr)
            if pr.meta and lb.review in pr.labels:
                pr.resync = self._resync(pr)
            # Also for a ready PR that may not be merged now: its mode tells whether it waits
            # for a person, outside max_open_prs (#199). ``plan`` merges only with merge_ready.
            if (self.cfg.merge.enabled() and pr.meta and lb.ready_to_merge in pr.labels
                    and not operator_held(pr, lb)):
                pr.merge_mode = self._merge_mode(pr)
                if pr.merge_mode in MERGING:
                    reservations = self._merge_reservations(pr, thread=thread)
                    if reservations is None:
                        pr.merge_mode = None
                    elif (reservations or trust_policy_parts(pr.reviews)
                          or pr.operator_step_pending
                          or self._human_merge(pr) is not None):
                        # Work of this PR restarted after a conclave (#142), a reviewer said it
                        # touches the trust policy (#434), it declares actions of the operator
                        # not confirmed yet (#762), or an authorized source explicitly reserves
                        # its merge to the operator (#1112): the merge is human.
                        pr.merge_mode = 'off'
            if pr.meta:
                pr.attempt_problem = self._attempt_problem(pr.number, pr.issue,
                                                           pr.meta.get('attempt'))
            prs.append(pr)
        self._issue_of.update((pr.number, pr.issue) for pr in prs)
        self._pr_attempts.update((pr.number, pr.meta.get('attempt')) for pr in prs)
        ready = []
        pr_issues = {pr.issue for pr in prs}
        skip = set(self.cfg.blocked_labels) | {lb.working, lb.needs_supervisor}
        for raw in self.gh.issues_with_label(lb.ready):
            labels = label_names(raw['labels'])
            events = self.gh.labeled_events(raw['number'])
            # The latest agent:ready: its author admits the issue and its time is the issue's
            # seniority in the queue (#146).
            admitted = ([e for e in events if e['label'] == lb.ready] or [{}])[-1]
            # Whose labels count depends on who opened the issue (#178).
            author = author_login(raw.get('author'))
            admitters = self._admitters(author)
            if (admitted.get('by') in admitters
                    and self._needs_authorization(admitted.get('by'), author)):
                # The supervisor's agent:ready on an issue it opened admits it only with its
                # reason for the current text (#943).
                admitters = self._ready_admitters(self.gh.issue_history(raw['number']),
                                                  self.gh.issue_comments(raw['number']))
                if admitted.get('by') not in admitters:
                    self.log(f'  issue #{raw["number"]}: ignored {lb.ready} by '
                             f'{admitted.get("by")}: '
                             + self._unauthorized_text(admitted.get('by'), author))
            issue = {'number': raw['number'], 'title': raw['title'], 'labels': labels,
                     'labeler': admitted.get('by'), 'ready_at': admitted.get('at'),
                     'admitted': admitted.get('by') in admitters,
                     'priority': issue_priority(labels, events, admitters,
                                                self.cfg.priority_labels)}
            if issue['admitted'] and not issue['labels'] & skip and issue['number'] not in pr_issues:
                # A merged PR that resolved it (#228): ``plan`` never starts it again.
                issue['merged'] = [p['number'] for p in self._merged_prs(issue['number'])]
            ready.append(issue)
        # Native dependencies (#277) of the issues that may start, then the readiness check of
        # those without an open block (#114), that may start or are blocked by the check.
        candidates = [i for i in ready if 'merged' in i and not i['merged']]
        views = self._dependency_view([i['number'] for i in candidates]) if candidates else {}
        for issue in candidates:
            issue.update(views[issue['number']])
            if issue['cycle']:
                issue['cycle_reported'] = self._cycle_reported(issue['number'], issue['cycle'])
                self.log(f'  issue #{issue["number"]}: dependency cycle '
                         + ', '.join(issue['cycle']) + ': it does not start')
            if self.cfg.preflight and not issue['blocked_by']:
                issue['preflight'] = self._preflight_view(issue['number'], issue['labels'],
                                                          base_head)
        if self.cfg.preflight:
            # An issue that waits for the supervisor runs no check, but a request of a person
            # for one is answered all the same (#468): its view says whether one is pending.
            waiting = (set(self.cfg.blocked_labels) | {lb.working}) - {lb.needs_supervisor}
            for issue in ready:
                if (lb.needs_supervisor in issue['labels'] and issue['admitted']
                        and not issue['labels'] & waiting and issue['number'] not in pr_issues):
                    issue['preflight'] = self._preflight_view(issue['number'], issue['labels'],
                                                              base_head)
        working_raw = self.gh.issues_with_label(lb.working)
        working = [raw['number'] for raw in working_raw]
        self._orphan_prerequisites(candidates, {i['number'] for i in ready}, set(working),
                                   pr_issues)
        # An implementation whose failed tests fail on the base too (#459): whether it still
        # waits for the base branch to advance, the issue's labels, which may hold its restart,
        # and, with ``preflight``, the view of its readiness check once it may start again.
        # An implementation stopped for prerequisites added as "blocked by" (#672) waits the
        # same way, until its blocks are closed; with one closed without being completed (#671)
        # it escalates ``prerequisite_dropped`` instead (``dropped``).
        waits = {}
        for raw in working_raw:
            number = raw['number']
            if number in pr_issues:
                continue
            comments = self.gh.issue_comments(number)
            wait = self._base_wait(comments, 'implement')
            labels = label_names(raw.get('labels') or [])
            if wait is None:
                if self._prerequisite_wait(comments) is None:
                    continue
                view = self._dependency_view([number])[number]
                holds = bool(view['blocked_by'])
                waits[number] = {'holds': holds, 'labels': labels, 'preflight': None, 'ci': '',
                                 'reason': PREREQUISITES_CLOSED,
                                 'dropped': [ref for ref, _ in view['dropped']],
                                 'blocked_by': list(view['blocked_by'])}
                unauthorized = '' if holds else self._unauthorized_ready(number)
                if unauthorized:
                    waits[number]['unauthorized'] = unauthorized
                elif not holds and self.cfg.preflight:
                    waits[number]['preflight'] = self._preflight_view(number, labels, base_head)
                self.log(f'  issue #{number}: the implementation '
                         + ('waits for its prerequisites ' + ', '.join(view['blocked_by'])
                            if holds else 'may start again: its prerequisites are closed'))
                continue
            holds = self._base_holds(wait, base_head)
            ci = base_ci(wait['base']) if holds else ''
            waits[number] = {'holds': holds, 'labels': labels, 'preflight': None, 'ci': ci,
                             'base': wait['base']}
            # It starts again only while an authorization holds (#943): a text changed during
            # the wait voids it, with no check run first.
            unauthorized = '' if holds else self._unauthorized_ready(number)
            if unauthorized:
                waits[number]['unauthorized'] = unauthorized
            elif not holds and self.cfg.preflight:
                waits[number]['preflight'] = self._preflight_view(number, labels, base_head)
            self.log(f'  issue #{number}: the implementation '
                     + (f'waits for {self.cfg.base_branch} to move past {wait["base"][:12]}'
                        + (', but its CI passed: host_tests' if ci else '')
                        if holds else f'may start again: {self.cfg.base_branch} moved '
                        f'past {wait["base"][:12]}'))
        malformed = []
        supervised = self._supervised_items(prs, ready, relabeled, malformed)
        return Snapshot(prs=prs, ready_issues=ready, working_issues=working, base_waits=waits,
                        supervised=supervised, malformed_issues=malformed,
                        conclaves=self._conclave_items(prs),
                        advisories=self._advisory_items(prs))

    def _fold_final_ci(self, pr):
        """The final part of the CI on the head of ``pr`` (#882, ``_final_ci``) into its
        checks: ``pr.final_ci``, and a run pending (or dispatched and not started yet) makes
        the checks ``pending``, a failed one ``fail``, with the workflow among the failed
        checks and its run among the failed runs, so that it becomes a ``ci`` finding as any
        failure. Without a run ``required_timeout_minutes`` after its dispatch, a PR in
        agent:review escalates ``ci_missing``. The runs are read as the promotion reads them,
        with or without a dispatch recorded: a run on the head started by hand counts too, so
        that the snapshot and the promotion agree on its state."""
        workflow = self.cfg.ci.final_workflow
        state, run = self._final_ci(pr.number, pr.head_sha)
        pr.final_ci = state
        if state == 'pending' and pr.checks in ('pass', 'none'):
            self.log(f'  PR #{pr.number}: final CI {workflow} pending on {pr.head_sha[:12]}')
            pr.checks = 'pending'
        elif state == 'fail':
            self.log(f'  PR #{pr.number}: final CI {workflow} failed on {pr.head_sha[:12]} '
                     f'(run {run["id"]})')
            if workflow not in pr.failed_checks:
                pr.failed_checks = [*pr.failed_checks, workflow]
            if str(run['id']) not in pr.failed_runs:
                pr.failed_runs = sorted({*pr.failed_runs, str(run['id'])})
            pr.checks = 'fail'
        elif state == 'missing' and self.cfg.labels.review in pr.labels:
            self.log(f'  PR #{pr.number}: no run of the final CI {workflow} on '
                     f'{pr.head_sha[:12]} [ci] required_timeout_minutes = '
                     f'{self.cfg.ci.required_timeout_minutes} after its dispatch')
            pr.ci_missing = [workflow]

    def _pushed(self, commit):
        """Record the push time of ``commit`` for the CI waiting window (#263)."""
        self._ci_since[commit] = self.clock()

    def _ci_wait(self, pr):
        """``(why, missing)`` for a PR in agent:review whose head has no CI (#263). With
        ``local_tests`` other than ``full``, within ``[ci] grace_minutes`` of the head's push
        the review waits, as if its CI were pending (``why`` says it, and the log too). After
        that, or at once with ``full``, when a CI is expected (#788, ``_ci_expected``, which
        sets ``pr.ci_expected``: the checks the base branch requires, a workflow on
        ``pull_request``, an earlier head with CI, or evidence that cannot be read) it waits
        for it up to ``required_timeout_minutes``, as if pending, and then ``missing`` lists
        the evidence: the PR is escalated, even within a grace window longer than that
        timeout. Otherwise ``('', [])``: ``none`` counts as a CI absent, and with
        ``local_tests`` other than ``full`` the full suite runs locally before the review, as
        before.

        The push counts from when this dispatcher pushed the head, else from the head's commit
        date, read once; a date in the future, or one that cannot be read, counts from now, so
        that the wait stays bounded."""
        ci, sha = self.cfg.ci, pr.head_sha
        now = self.clock()
        since = self._ci_since.get(sha)
        if since is None:
            try:
                committed = _timestamp(self.gh.commit_date(sha))
            except GitHubError as exc:
                self.log(f'  PR #{pr.number}: commit date of {sha[:12]} not read: {exc}')
                committed = None
            since = now if committed is None else min(committed, now)
            self._ci_since[sha] = since
        age = now - since
        # The window defers the full suite run locally in place of the CI: with ``full`` there
        # is none to defer.
        grace = self.cfg.local_tests != 'full' and age < ci.grace_minutes * 60
        timed_out = age >= ci.required_timeout_minutes * 60

        def in_grace():
            why = (f'waiting for CI on {sha[:12]}: pushed {int(age)} s ago, within '
                   f'[ci] grace_minutes = {ci.grace_minutes}')
            self.log(f'  PR #{pr.number}: {why}')
            return why, []

        # A grace longer than the timeout of an expected CI does not delay its escalation: past
        # the timeout the evidence is read even within the grace.
        if grace and not timed_out:
            return in_grace()
        evidence = pr.ci_expected = self._ci_expected(pr.number, sha)
        if not evidence:
            return in_grace() if grace else ('', [])
        kind, items = evidence
        expected = (f'{self.cfg.base_branch} requires {", ".join(items)}' if kind == 'required'
                    else self._ci_why(evidence, ENGLISH))
        if not timed_out:
            why = (f'waiting for CI on {sha[:12]}: {expected}, not reported {int(age)} s after '
                   f'the push ([ci] required_timeout_minutes = {ci.required_timeout_minutes})')
            self.log(f'  PR #{pr.number}: {why}')
            return why, []
        self.log(f'  PR #{pr.number}: no CI on {sha[:12]} {int(age)} s after the push, but '
                 f'{expected}')
        return '', list(items)

    def _supervised_items(self, prs, ready=(), relabeled=None, malformed=None):
        """The issues and PRs in ``agent:needs-supervisor``, not in ``agent:needs-operator``,
        with a supervisor command to apply (#182), and those in ``agent:needs-operator`` with a
        command of a trusted user (#321); either may be a command only to answer
        (``_supervisor_view``). An extension of the budget envelope recorded in the journal and
        not yet traced (``_pending_extension``, #411) is the command of its item.

        The commands almost in their form on the threads read here are kept too (#899): on a
        PR of ``prs``, in its ``malformed_commands``; on an issue (#968), appended to the list
        ``malformed``, when given, as ``{number, found}`` (``_malformed_commands``).

        So is, with ``relabeled`` true, a command whose escalation to the operator lost its
        labels by hand before the tick (#915, ``_relabeled_command``): of the PRs, as the
        snapshot read it from their threads (``relabeled``, ``{number: command}``), and of the
        ``ready`` issues of the snapshot that may start a step, read here."""
        lb = self.cfg.labels
        items = [(pr.number, True, self.gh.pr_comments, operator_blocked(pr.labels, lb))
                 for pr in prs if lb.needs_supervisor in pr.labels
                 or operator_blocked(pr.labels, lb)]
        heads = {pr.number: pr.head_sha for pr in prs}
        seen = set()
        for label in (lb.needs_supervisor, *sorted(lb.operator())):
            for raw in self.gh.issues_with_label(label):
                if raw['number'] not in seen:
                    seen.add(raw['number'])
                    items.append((raw['number'], False, self.gh.issue_comments,
                                  operator_blocked(label_names(raw['labels']), lb)))
        found = []
        held = {pr.number: pr for pr in prs}
        for number, is_pr, read, operator in items:
            comments = read(number)
            if is_pr and number in held:
                # The snapshot does not read the thread of a PR waiting for the operator or the
                # supervisor: a command written there almost in its form is answered all the
                # same (#899), from the comments read here, and nothing else of it is applied.
                held[number].malformed_commands = self._malformed_commands(comments)
                # The CI cause it still waits on (#1156), for the saturation of the queue: from
                # the comments read here, without other reads.
                held[number].ci_block = self._ci_block(heads[number], comments, operator)
            elif not is_pr and malformed is not None:
                # So is one written on an issue waiting for the supervisor or the operator
                # (#968), such as a ``/devloop decide:``, with the commands of an issue.
                found_here = self._malformed_commands(comments, issue=True)
                if found_here:
                    malformed.append({'number': number, 'found': found_here})
            # An extension of the budget envelope whose records a stopped or failed run did not
            # write (#411) is the command to complete, whatever command is the latest now and
            # wherever the item is; ``trace_only`` when its step does not resume from it.
            pending = self._pending_extension(number, comments, is_pr, operator)
            view = (dict(pending['command'], step=pending['escalation'].get('step'),
                         anchor={'kind': 'notice', 'record': pending['escalation']},
                         trace_only=not pending['resume'])
                    if pending else self._supervisor_view(number, comments, operator))
            resumed = (self._ci_resumable(heads[number], comments, operator)
                       if view is None and is_pr and number in heads else None)
            if resumed is not None:
                # Without a command, a ci_infrastructure escalation whose CI runs again (#879):
                # the PR resumes by itself (``_ci_resume``), and waits no longer on the cause
                # of its escalation (#1156).
                view = {'command': CI_RESUME, 'reason': '', 'by': 'devloop', 'comment': None,
                        'step': 'review', 'anchor': {'kind': 'notice', 'record': {}}}
                held[number].ci_block, held[number].ci_resumed = '', resumed[1]
            if view is not None:
                found.append(dict(view, number=number, pr=is_pr))
        # A command whose escalation to the operator lost its labels by hand (#915).
        relabeled = [(number, True, view) for number, view in (relabeled or {}).items()]
        skip = set(self.cfg.blocked_labels) | lb.operator() | {lb.working, lb.needs_supervisor}
        busy = seen | {pr.issue for pr in prs}
        for issue in ready:
            number = issue['number']
            if issue['admitted'] and not issue['labels'] & skip and number not in busy:
                view = self._relabeled_command(number, self.gh.issue_comments(number))
                if view is not None:
                    relabeled.append((number, False, view))
        for number, is_pr, view in relabeled:
            found.append(dict(view, number=number, pr=is_pr))
        # A retry of an issue's step, or an extension of the budget envelope that runs it
        # (#411), waits while the issue is blocked (#277), as a ready issue does:
        # ``blocked_by`` holds its open blocks. With a block closed without being completed
        # (#671, ``dropped``) it does not run: the issue escalates ``prerequisite_dropped``.
        retries = [item for item in found if runs_issue_step(item)]
        views = self._dependency_view([item['number'] for item in retries]) if retries else {}
        for item in retries:
            item['blocked_by'] = views[item['number']]['blocked_by']
            item['dropped'] = views[item['number']]['dropped']
            if item['dropped']:
                what = 'the retry' if item['command'] == RETRY else 'the extension'
                self.log(f'  issue #{item["number"]}: {what} does not run, prerequisite closed '
                         'without being completed: '
                         + ', '.join(ref for ref, _ in item['dropped']))
            elif item['blocked_by']:
                what = 'the retry' if item['command'] == RETRY else 'the extension'
                self.log(f'  issue #{item["number"]}: {what} waits, blocked by '
                         + ', '.join(item['blocked_by']))
        return found

    # Dependencies (#277) -------------------------------------------------------
    def _dependency_edges(self, numbers):
        """The trusted "blocked by" dependencies that are open, from the issues ``numbers`` of
        the repository: ``{(repo, number): {(repo, number), ...}}``, ``repo`` empty for the
        repository's own issues (``issue_ref``).

        A block counts only while its issue is open and only if the latest event that added it
        comes from a login that may admit the blocked issue (``_admitters``: a trusted user, or
        the supervisor's app on an issue of a trusted user or of devloop), or from the
        dispatcher when a ``prerequisite`` record it signed on the blocked issue names that block
        (#672, ``_add_prerequisites``): any other is ignored and logged. The open blocks of the repository are explored in turn, ``agent:ready`` or
        not, up to ``MAX_DEPENDENCY_READS`` issues beyond ``numbers``; an issue of another
        repository blocks as its state says, without reading its own blocks.

        Returns ``(edges, dropped, linked, complete)``: ``dropped`` (#671) maps each issue read to its
        trusted blocks closed for a reason other than COMPLETED (``dropped_block``), of this
        repository or another, as ``{(repo, number): reason}``. They are no edges: a dropped
        prerequisite is no cycle, nor is it explored. ``linked`` (#671) is the set of the open
        trusted blocks with an open PR that GitHub links to them as closing them, on any branch,
        opened by a trusted user or by one of devloop's agents (as ``_devloop_pr`` trusts it).
        ``complete`` (#672) is False when the reading stopped at ``MAX_DEPENDENCY_READS`` with
        issues still to explore: ``edges`` may then miss a cycle."""
        # The repository under its name or a former one (``repo_aliases``, #540).
        home = {name.lower() for name in (self.cfg.repo, *self.cfg.repo_aliases)}
        pr_authors = set(self.cfg.trusted_users) | (
            self.identities.agent_logins() if self.identities else set())

        def key(item):
            repo = item.get('repo') or ''
            return ('' if repo.lower() in home else repo, item['number'])

        todo = [('', number) for number in dict.fromkeys(numbers)]
        seen, edges, dropped, linked = set(todo), {}, {}, set()
        budget = len(todo) + MAX_DEPENDENCY_READS
        complete = True
        while todo:
            node = todo.pop(0)
            if budget <= 0:
                self.log(f'  dependencies: more than {MAX_DEPENDENCY_READS} prerequisites to '
                         f'read, {issue_ref(node)} and the others are not explored')
                complete = False
                break
            budget -= 1
            read = self.gh.issue_dependencies(node[1])
            admitters = self._admitters(read.get('author'))
            added_by = {key(event): event.get('by') for event in read.get('added') or []}
            blockers, gone = set(), {}
            # The dispatcher's records of the issue (#672): read once per issue, and only for a
            # block of the dispatcher.
            records = functools.cache(
                lambda number=node[1]: self._recorded_prerequisites(number))
            for item in read.get('blocked_by') or []:
                reason = item.get('state_reason')
                open_ = item.get('state') == 'OPEN'
                if not open_ and not dropped_block(item.get('state'), reason):
                    continue  # a block closed as completed blocks nothing
                blocker = key(item)
                by = added_by.get(blocker)
                if not self._block_counts(by, admitters, blocker, records):
                    self.log(f'  issue {issue_ref(node)}: ignored the block by '
                             f'{issue_ref(blocker)}, added by {by or "an unknown author"}: '
                             'neither a trusted user nor the supervisor')
                    continue
                if not open_:
                    gone[blocker] = reason.upper()
                    continue
                blockers.add(blocker)
                if any(isinstance(pr, dict) and pr.get('author') in pr_authors
                       for pr in item.get('prs') or ()):
                    linked.add(blocker)
                if not blocker[0] and blocker not in seen:
                    seen.add(blocker)
                    todo.append(blocker)
            edges[node] = blockers
            dropped[node] = gone
        return edges, dropped, linked, complete

    def _dependency_view(self, numbers):
        """What planning needs about the dependencies of the ready issues ``numbers``, read now
        from GitHub (#277): for each, ``{blocked_by, blocks, cycle, dropped, prerequisites,
        linked}`` as ``Snapshot`` describes them. A dropped block (#671) is in ``blocked_by``
        too: everything that waits for a block waits for it."""
        edges, dropped, linked, _ = self._dependency_edges(numbers)
        cycles = dependency_cycles(edges)
        ready = set(numbers)
        views = {}
        for number in numbers:
            gone = dropped.get(('', number), {})
            blockers = sorted(set(edges.get(('', number), ())) | set(gone))
            views[number] = {
                'blocked_by': [issue_ref(b) for b in blockers],
                'dropped': [[issue_ref(b), gone[b]] for b in sorted(gone)],
                'prerequisites': sorted(b[1] for b in edges.get(('', number), ()) if not b[0]),
                'linked': sorted(b[1] for b in edges.get(('', number), ())
                                 if not b[0] and b in linked),
                'blocks': sorted(n for n in ready
                                 if ('', number) in edges.get(('', n), ()) and n != number),
                'cycle': [issue_ref(m) for m in cycles.get(('', number), ())]}
        return views

    def _block_counts(self, by, admitters, blocker, recorded):
        """Whether a "blocked by" of ``blocker`` (``(repo, number)``, ``repo`` empty for the
        repository's own issues) whose latest addition is by ``by`` counts (#277, #672): ``by``
        is among ``admitters`` (``_admitters`` of the blocked issue), or it is the dispatcher
        and ``blocker`` is an issue of the repository that a ``prerequisite`` record it signed on
        the blocked issue names. ``recorded``: a callable that returns the numbers those records
        name, called only for a block of the dispatcher. The one rule of ``_dependency_edges``
        and of ``_add_prerequisites`` (#719)."""
        if by in admitters:
            return True
        return not blocker[0] and self._signed(by) and blocker[1] in recorded()

    # Prerequisites as native blocks (#672) ------------------------------------
    def _recorded_prerequisites(self, number, comments=None):
        """The numbers of the issues that the ``prerequisite`` records the dispatcher signed on
        issue ``number`` name (#672): the blocks of the dispatcher that count there."""
        comments = self.gh.issue_comments(number) if comments is None else comments
        return {n for _, record in self._dispatcher_records(comments, 'prerequisite')
                for n in record['added']}

    def _add_prerequisites(self, number, wanted, step):
        """Add the issues ``wanted``, by number, as native "blocked by" of issue ``number``, for
        the missing prerequisites that ``step`` (``preflight`` or ``implement``) named (#672,
        the operator's decisions on the issue). Returns ``(added, why)``: the numbers added, or
        ``[]`` and why none is, in the project's language, when a condition fails: then the
        escalation of before stays.

        Each must be an open issue of the repository, still there under its number (not one
        transferred elsewhere, which GitHub still answers for), not a PR nor the issue itself,
        not already among its "blocked by" that count (``_block_counts``, #719): one there that
        does not count is replaced by the dispatcher's, and the record names it in ``replaced``;
        the blocks must close no dependency cycle
        (``dependency_cycles`` on the trusted blocks read now, with the new ones), read in
        full: beyond ``MAX_DEPENDENCY_READS`` a cycle cannot be ruled out; and the
        dispatcher's blocks of the issue stay within ``MAX_ACTIVE_PREREQUISITES`` open together
        and ``MAX_ADDED_PREREQUISITES`` added in all, those added again included, as its
        ``prerequisite`` records count them. The record is written first, then the blocks: a
        block counts only with a record that names it (``_dependency_edges``), and a record whose
        blocks were lost still counts against the caps. When GitHub refuses to add a block the
        issue already has, one that does not count, with a 422 that says it is already there
        (``GitHubDuplicate``), the dispatcher removes it and adds it again, so that the latest
        event that adds it is its own (#719); any other failure, a 422 for another cause
        included, propagates, and nothing is removed."""
        t = self._texts()
        wanted = sorted({n for n in wanted if isinstance(n, int) and not isinstance(n, bool)})
        if not wanted or wanted[0] < 1:
            return [], t('prereq_none')
        if number in wanted:
            return [], t('prereq_self', n=number)
        home = {name.lower() for name in (self.cfg.repo, *self.cfg.repo_aliases)}

        def own(item):
            return not item.get('repo') or item['repo'].lower() in home

        read = self.gh.issue_dependencies(number)
        comments = self.gh.issue_comments(number)
        records = [record for _, record in self._dispatcher_records(comments, 'prerequisite')]
        recorded = {n for record in records for n in record['added']}
        latest = {event.get('number'): event.get('by')
                  for event in read.get('added') or [] if own(event)}
        admitters = self._admitters(read.get('author'))
        # Only a block that counts stops the dispatcher's (#719): one of a login whose blocks
        # are ignored is replaced by the dispatcher's.
        present = {item.get('number') for item in read.get('blocked_by') or [] if own(item)}
        for n in wanted:
            if n in present and self._block_counts(latest.get(n), admitters, ('', n),
                                                   lambda: recorded):
                return [], t('prereq_present', n=n)
        replaced = [n for n in wanted if n in present]
        ids = {}
        for n in wanted:
            try:
                target = self.gh.issue_target(n)
            except GitHubNotFound:
                return [], t('prereq_missing', n=n)
            if (target.get('number') != n
                    or (target.get('repo') or '').lower() not in home):
                return [], t('prereq_moved', n=n)
            if target.get('pull_request'):
                return [], t('prereq_pr', n=n)
            if target.get('state') != 'OPEN' or not isinstance(target.get('id'), int):
                return [], t('prereq_closed', n=n)
            ids[n] = target['id']
        total = sum(len(record['added']) for record in records)
        active = sum(1 for item in read.get('blocked_by') or []
                     if own(item) and item.get('state') == 'OPEN'
                     and item.get('number') in recorded
                     and self._signed(latest.get(item.get('number'))))
        if active + len(wanted) > MAX_ACTIVE_PREREQUISITES:
            return [], t('prereq_active', max=MAX_ACTIVE_PREREQUISITES, active=active)
        if total + len(wanted) > MAX_ADDED_PREREQUISITES:
            return [], t('prereq_total', max=MAX_ADDED_PREREQUISITES, total=total)
        edges, _, _, complete = self._dependency_edges([number, *wanted])
        if not complete:
            return [], t('prereq_unexplored', max=MAX_DEPENDENCY_READS)
        edges[('', number)] = set(edges.get(('', number), ())) | {('', n) for n in wanted}
        cycle = dependency_cycles(edges).get(('', number))
        if cycle:
            return [], t('prereq_cycle', cycle=', '.join(issue_ref(m) for m in cycle))
        record = {'step': step, 'added': wanted}
        if replaced:
            record['replaced'] = replaced
        self.gh.comment(number, render_prerequisite(record, self.cfg.language))
        for n in wanted:
            try:
                self.gh.add_blocked_by(number, ids[n])
            except GitHubDuplicate:
                if n not in replaced:
                    raise
                # GitHub refuses a block the issue already has, with a 422 that says so (#719):
                # the one that does not count goes, then the dispatcher adds it again, as the
                # latest to add it. Any other failure (a 422 for another cause, 403, 5xx, a
                # timeout) proves no duplicate: it propagates and nothing is removed.
                self.gh.remove_blocked_by(number, ids[n])
                self.gh.add_blocked_by(number, ids[n])
        self.log(f'  issue #{number}: blocked by ' + ', '.join(f'#{n}' for n in wanted)
                 + f', the prerequisites the {step} named'
                 + (', in place of the blocks that do not count of '
                    + ', '.join(f'#{n}' for n in replaced) if replaced else ''))
        return wanted, ''

    def _prerequisite_wait(self, comments):
        """The ``prerequisite`` record of an implementation in ``agent:working`` that waits for
        its prerequisites (#672) in ``comments``, or None: the latest the dispatcher signed,
        with no ``basebroken`` record of the dispatcher after it, nor a notice other than one
        of the readiness check that restarts the implementation (``_of_check``), as for a wait
        for the base (``_base_wait``): its escalation keeps ``agent:working`` and the wait, and
        its retry or its decided gaps resume it. Its step is ``implement``, or ``preflight``
        for the check that restarts an implementation waiting for its base (#459). The issue
        keeps ``agent:working`` and starts again once its blocks are closed, as after a wait
        for the base branch (``Snapshot.base_waits``)."""
        records = self._dispatcher_records(comments, 'prerequisite')
        if not records:
            return None
        position = records[-1][0]
        if any(p > position for p, _ in self._dispatcher_records(comments, 'basebroken')):
            return None
        notices = self._dispatcher_records(comments, 'notice')
        for index, (p, notice) in enumerate(notices):
            if p > position and not _of_check(notice, [n for _, n in notices[:index]]):
                return None
        return records[-1][1]

    def _orphan_prerequisites(self, issues, ready, working, pr_issues):
        """Set ``orphans`` on each of the ready ``issues`` with their dependency view (#671): the
        numbers of its open blocks of the repository (``prerequisites``) that nobody is doing,
        with neither ``agent:ready`` (``ready``) nor ``agent:working`` (``working``), nor an
        open PR: a devloop one (``pr_issues``) or, on any branch, one of a trusted author that
        GitHub links to it (``linked``, ``_dependency_edges``). Only shown: no label, no
        comment."""
        for issue in issues:
            orphans = []
            for number in issue.get('prerequisites') or ():
                if (number in ready or number in working or number in pr_issues
                        or number in (issue.get('linked') or ())):
                    continue
                orphans.append(number)
            issue['orphans'] = orphans
            if orphans:
                self.log(f'  issue #{issue["number"]}: orphan prerequisite '
                         + ', '.join(f'#{n}' for n in orphans)
                         + ': open, not queued, not in progress, no open PR')

    def _cycle_reported(self, number, cycle):
        """Whether the dispatcher already reported ``cycle`` on issue ``number``: a ``cycle``
        record it signed, with the same issues."""
        return any(record['cycle'] == cycle for _, record in
                   self._dispatcher_records(self.gh.issue_comments(number), 'cycle'))

    def _do_dependency_cycle(self, number):
        """Report on a ready issue the dependency cycle it is on (#277), once per cycle. The
        cycle is read again first: one removed since, or already reported, is not."""
        cycle = self._dependency_view([number])[number]['cycle']
        if not cycle:
            self.log('  no longer on a dependency cycle')
            return
        if self._cycle_reported(number, cycle):
            self.log('  cycle already reported')
            return
        self.gh.comment(number, render_cycle({'cycle': cycle}, self.cfg.language))
        self.log('  dependency cycle reported: ' + ', '.join(cycle))

    def _do_prerequisite_dropped(self, number):
        """Escalate an issue whose trusted block was closed for a reason other than COMPLETED
        (#671), ready or with a retry or an extension that would run its step
        (``_supervised_items``): class ``prerequisite_dropped``, critical, so to the operator in
        every merge mode, without ``agent:ready`` nor ``agent:needs-supervisor``. The command
        does not run, and the new escalation spends it (``_supervisor_view``); it records no step,
        so a later ``/devloop retry`` is refused: the issue resumes once ``agent:needs-operator``
        is removed and ``agent:ready`` added again. The comment names
        each dropped prerequisite with its reason. The dependencies are read again first: a block
        removed or reopened since escalates nothing."""
        lb = self.cfg.labels
        dropped = self._dependency_view([number])[number]['dropped']
        if not dropped:
            self.log('  no dropped prerequisite any more')
            return
        listed = ', '.join(f'{ref} ({reason.lower().replace("_", " ")})'
                           for ref, reason in dropped)
        reason = TEXTS.texts(self.cfg.language)('prerequisite_dropped', ready=lb.ready,
                                                needs_operator=lb.needs_operator, listed=listed)
        # An implementation that waits for its prerequisites (#672, ``_prerequisite_wait``)
        # loses agent:working too: the escalation ends the wait.
        self._escalate(number, reason, remove=[lb.ready, lb.needs_supervisor, lb.working],
                       cls=PREREQUISITE_DROPPED)
        self.log('  prerequisite closed without being completed: ' + listed)

    # Tick ----------------------------------------------------------------
    def tick(self, dry_run=False):
        if self.workers is not None and not dry_run:
            return self._tick_continuous()
        self._auto_pin(dry_run)
        if not dry_run:
            self._housekeeping()
            self._watch_journal()
            self._resume_publications()
            self._signal_dropped()
            self._flush_test_cost()
            self._watch_quota()
            self._watch_main()
        # The reads that plan, each read once while no write of the tick changes it (#1162).
        with self._tick_reads():
            self._transition_labels(dry_run)
            if not dry_run:
                # The runtime defaults of the project (ADR 0012, P12-5): their lapse and the
                # commands on [report] issue, before the choices of the issues.
                self._agent_defaults()
                # The choices of the implementer not answered yet (ADR 0012, P12-2).
                self._agent_choices()
            snap = self.snapshot()
            if not dry_run:
                # The choices of the reviewers of the PRs not answered yet (ADR 0012, P12-3).
                self._reviewer_choices(snap)
                # The reminders of the operator's waits past their thresholds (#1052).
                self._remind_operator(snap)
        self._flag_incomplete(snap, dry_run)
        self._reconcile_turns(snap, dry_run)
        self._settle_attempts(snap, dry_run)
        # The supervisor's temporary capacity limits in force (#412), for this plan only.
        cfg = self._capacity(dry_run)
        actions = plan(snap, cfg)
        if not dry_run and self.rest is not None:
            actions = self.rest.apply(actions, snap)
        prs = {pr.number: pr for pr in snap.prs}
        if not dry_run:
            self._queue_notices(snap, bool(actions), cfg)
        self.log(f'{"[dry-run] " if dry_run else ""}{pr_counts_line(snap, cfg)}')
        if dry_run:
            for line in queue_lines(snap):
                self.log(f'[dry-run] {line}')
        if not dry_run and self.cfg.max_parallel_actions > 1:
            self._run_parallel(actions, prs)
            return actions
        for action in actions:
            self.log(f'{"[dry-run] " if dry_run else ""}{action.kind} #{action.number}'
                     + (f': {action.reason}' if action.reason else ''))
            if dry_run:
                continue
            try:
                self._run_action(action, prs)
            except Exception as exc:  # the tick fails as before, with its traceback kept
                self.log(f'  unexpected error: {type(exc).__name__}: {exc}'
                         + self._keep_traceback(action, exc))
                raise
        return actions

    def _tick_continuous(self):
        """A tick of the continuous mode (#227): plan around the actions still running and
        start in ``self.workers`` those that fit the free slots (``admit``), without waiting for
        them. Returns the actions started.

        The pin after a merge runs at once, also while actions run (#301): a new copy only
        moves ``current``, and the restart from it waits for the first tick at which nothing
        runs, while this one plans and starts actions with the code it loaded, as without
        ``[pin] auto``. While the restart is pending no new implementation starts (#342), the
        long action, so that the running ones end soon; the short ones still start. After
        ``[pin] restart_max_wait_minutes`` of a pending restart nothing starts until the running
        actions end and the restart happens. A merge that requests a pin while this tick reads
        GitHub (#264) is pinned by the next tick."""
        workers = self.workers
        # An action that ends from here on wakes the loop again: its result is not in this plan.
        workers.clear()
        running = workers.running()
        self._auto_pin(False, defer=bool(running))
        if not running:
            self._restart_if_pending()
            self._housekeeping()
        elif self._restart is not None:
            if self._restart_wait_over(running):
                return []
            self.log(restart_line(self._restart[0], iso(self._restart[1]), len(running)))
        self._watch_journal()
        self._resume_publications()
        self._signal_dropped()
        self._flush_test_cost()
        self._watch_quota()
        self._watch_main()
        # The reads that plan, each read once while no write changes it (#1162): the actions
        # running in other threads read GitHub themselves.
        with self._tick_reads():
            self._transition_labels(False)
            # The runtime defaults of the project (ADR 0012, P12-5): an action running keeps
            # the implementer and the reviewers it chose.
            self._agent_defaults()
            # The choices of the implementer not answered yet (ADR 0012, P12-2), but on the
            # issues a running action holds: the takeover answers its own.
            self._agent_choices(set().union(*(numbers for _, numbers in running)))
            snap = self.snapshot()
            # The reminders of the operator's waits past their thresholds (#1052).
            self._remind_operator(snap)
            prs = {pr.number: pr for pr in snap.prs}
            issue_of = {number: pr.issue for number, pr in prs.items()}
            busy = set()
            for action, numbers in running:
                busy |= numbers | numbers_of(action.number, issue_of)
            # A PR an implementation opened while it still runs belongs to it too.
            busy |= {number for number, issue in issue_of.items() if issue in busy}
            # The choices of the reviewers of the PRs not answered yet (ADR 0012, P12-3), but
            # on the PRs a running action holds: read again at the next tick.
            self._reviewer_choices(snap, busy)
        self._flag_incomplete(snap, False, busy)
        self._reconcile_turns(snap, False)
        self._settle_attempts(snap, False)
        # A conclave that restarts an implementation (#142, ``Action.opens``) may open a PR too.
        reserved = sum(1 for action, _ in running
                       if action.kind in ('implement', 'preflight')
                       or action.kind == 'supervise' and action.number not in prs
                       or action.kind == 'conclave' and action.opens)
        merging = any(action.kind in MERGE_LANE for action, _ in running)
        # #342: no new implementation, the long action, while the restart waits; the plan
        # leaves its slots to the other actions.
        pending = bool(running) and self._restart is not None
        # The supervisor's temporary capacity limits in force (#412), for this plan only.
        cfg = self._capacity()
        actions = plan(snap, cfg, busy, reserved, merging, implement=not pending)
        # #684: no readiness check nor implementation while a role is at rest; the queue of the
        # snapshot tells the roles at rest that there is work.
        if self.rest is not None:
            actions = self.rest.apply(actions, snap)
        # The limit may pass while the snapshot reads GitHub: checked again before any start.
        if pending and self._restart_wait_over(running):
            return []
        started = admit(actions, issue_of, running, workers.free())
        self._queue_notices(snap, bool(running) or bool(started), cfg)
        self.log(f'{pr_counts_line(snap, cfg)}; running: '
                 + (', '.join(f'{a.kind} #{a.number}' for a, _ in running) or 'none'))
        for action in started:
            workers.start(action, numbers_of(action.number, issue_of),
                          self._held_job(action, prs))
        return started

    def _held_job(self, action, prs):
        """The job of ``action`` in its worker thread (#980): it runs with the operating limits
        and the limits of the turns of now, also after ``devloop run`` reads new ones for the
        next ticks."""
        holding = self._holding_now()

        def job():
            with holding():
                self._run_started(action, prs)
        return job

    def _holding_now(self):
        """A block that gives a thread the limits this thread has now (#980): the operating
        limits of the configuration (``config.ACTION_KEYS``) and those of the turns of the
        runner. For the worker of an action, and for the threads an action starts (the parallel
        reviews of ``_together``), which hold those of their action."""
        cfg = self.cfg
        values = {key: getattr(cfg, key) for key in ACTION_KEYS if hasattr(cfg, key)}
        runner = self.runner if isinstance(self.runner, AgentRunner) else None
        limits = runner.limits() if runner is not None else None

        @contextmanager
        def holding():
            held = self._held
            previous = tuple(getattr(held, name, None) for name in ('values', 'base', 'merged'))
            held.values, held.base, held.merged = values, None, None
            try:
                with runner.holding(limits) if runner is not None else nullcontext():
                    yield
            finally:
                held.values, held.base, held.merged = previous
        return holding

    def _restart_wait_over(self, running):
        """Whether the pending restart waited ``[pin] restart_max_wait_minutes`` or more for the
        ``running`` actions (#301); if so, log that no action starts until the restart."""
        sha, since = self._restart
        limit = self.cfg.pin.restart_max_wait_minutes
        if self.clock() - since < limit * 60:
            return False
        self.log(restart_line(sha, iso(since), len(running),
                              f'over [pin] restart_max_wait_minutes ({limit}), no action starts '
                              'until the restart'))
        return True

    def _set_restart(self, copy):
        """Record that a restart from the new pinned ``copy`` waits for the running actions
        (#301); None when none waits. The first moment of the wait stays while later pins
        replace the copy, so that a merge after another does not reset the limit."""
        if copy is None:
            self._restart = None
        else:
            sha = Path(copy).name.removeprefix(PREFIX)
            since = self._restart[1] if self._restart is not None else self.clock()
            self._restart = (sha, since)
        if self.activity:
            self.activity.restart(*(self._restart or (None, None)))

    def _restart_if_pending(self):
        """With nothing running and a restart pending (#301), start again from the copy
        ``current`` points at now (``Repinned``): the one of the pin, unless the operator
        pinned another by hand meanwhile. None runs when that is the running copy."""
        if self._restart is None:
            return
        copy = self.pinner.current()
        self._set_restart(None)
        if copy is None or Path(copy).resolve() == INSTALL_ROOT.resolve():
            self.log('no restart: current no longer points at a new copy')
            return
        self.log(f'nothing runs: restart from {Path(copy).name}')
        raise Repinned(copy)

    def _housekeeping(self):
        """The cleanup of ``state_dir`` (#380), at a tick with nothing running, before planning:
        a failure is logged and never fails the tick."""
        if self.housekeeping is None:
            return
        try:
            self.housekeeping.tick(self.cfg)
        except Exception as exc:  # the cleanup never stops the tick
            self.log(f'gc: the cleanup failed: {type(exc).__name__}: {exc}')

    def _run_started(self, action, prs):
        """Run an action of the continuous mode in its worker thread, as a lane of one, and log
        its outcome."""
        outcomes = {}
        self._run_lane([(0, action)], prs, outcomes)
        self.log(f'outcome of {action.kind} #{action.number}: ' + outcomes.get(0, 'not run'))

    def _transition_labels(self, dry_run):
        """At the first tick of the process (#248), as ``devloop setup`` does: rename
        ``agent:needs-operator`` from its old name when only that exists, so that the label the
        dispatcher adds exists and the issues and PRs that had the old one keep it; with both
        names, touch neither and say so. A dry run only logs what it would do. A failed read
        or rename is logged and tried again at the next tick: until then the old label blocks
        as the new one."""
        if self.labels_checked:
            return
        lb = self.cfg.labels
        try:
            if dry_run:
                transition = label_transition(self.gh, lb)
                if transition == 'rename':
                    self.log(f'[dry-run] labels: would rename {LEGACY_NEEDS_OPERATOR} to '
                             f'{lb.needs_operator}')
                elif transition == 'both':
                    self.log(f'[dry-run] labels: {both_labels_warning(lb)}')
                return
            note = transition_labels(self.gh, lb, self.cfg.language)[1]
        except GitHubError as exc:
            self.log(f'labels: the rename of {LEGACY_NEEDS_OPERATOR} could not be checked, '
                     f'next tick: {exc}')
            return
        if note:
            self.log(f'labels: {note}')
        self.labels_checked = True

    def _auto_pin(self, dry_run, defer=False):
        """With ``[pin] auto = true`` and a pin requested by a merge (#174), pin
        ``origin/<base_branch>`` before planning. A pin that fails before it resolves the
        commit (the fetch, the lock of the pins) stops the tick with ``PinError`` and leaves the
        pointer and the request as they were; a new copy raises ``Repinned``, so that the
        process starts again from it. With ``defer`` (actions run, #301) a new copy only records
        the restart, which waits for them (``_set_restart``).

        A copy refused by the smoke test (``SmokeError``, #260), or one that fails the checks
        before it (``CheckFailed``, #453: a missing file, the import, the configuration), is not
        a failed tick: the request is dropped, ``current`` stays, planning goes on from the
        running copy, and an alert goes to ``[run].alert_issue`` once per refused commit, with
        the ``pin`` record the daily summary reads. The commit is tried again only when
        ``origin/<base_branch>`` advances to another commit, or by a pin by hand: a request that
        resolves the commit that failed last is dropped without trying it (``again``), and its
        alert is not published twice.

        A merge devloop did not make (#430), such as one of the operator, requests the pin
        too: before reading the request, a tick that is not a dry run asks the pinner whether
        ``origin/<base_branch>`` advanced with changes to ``[pin] paths`` (``observe``). A
        failure there is logged, and the next tick tries again.

        While a merged PR's step on the host holds the auto-pin (#462, ``AutoPin.held``) a
        request is only logged: it stays until the operator pins by hand, after the step. The
        hold is read again once the pin resolved the commit (``PinHeld``): a merge that ran
        meanwhile wrote its hold before merging. A hold whose merge had an unknown outcome is
        settled first (``_settle_host_steps``).

        A merge devloop did not make (#473), such as one of the operator, holds the auto-pin as
        well: after ``observe``, and again once the pin resolved its commit, the pinner reads
        the PRs merged by the new commits of ``origin/<base_branch>`` (``scan``, with
        ``_merged_host_steps``) and holds those that declare a step. Then the alarm of each hold
        that has not gone out yet is tried again (``_alert_held_steps``). The PRs of the
        resolved commit that cannot be read leave the pin to the next tick (``ScanFailed``)."""
        if self.pinner is None or not self.cfg.pin.auto:
            return
        ref = f'origin/{self.cfg.base_branch}'
        if not dry_run:
            try:
                self.pinner.observe(self.cfg.base_branch, self.cfg.pin.touches)
            except (PinError, OSError) as exc:
                self.log(f'auto-pin: the advance of {ref} not checked, next tick: {exc}')
            self._settle_host_steps()
            try:
                self.pinner.scan(self.cfg.base_branch, self._merged_host_steps)
            except (PinError, OSError) as exc:
                self.log(f'auto-pin: the merges of {ref} not checked for a step on the host, '
                         f'next tick: {exc}')
            self._alert_held_steps()
        request = self.pinner.pending()
        if not request:
            return
        steps = self.pinner.held()
        if steps:
            self._log_held_pin(ref, steps, dry_run)
            return
        if request.get('pr'):
            why = f'the merge of #{request["pr"]}'
        elif isinstance(request.get('head'), str) and request['head']:
            why = f'the advance of {ref} to {request["head"][:12]}'
        else:
            why = 'a merge'
        if dry_run:
            self.log(f'[dry-run] auto-pin of {ref} pending after {why}')
            return
        self.log(f'auto-pin of {ref} after {why}')
        try:
            copy = self.pinner.pin(ref, lookup=self._merged_host_steps)
        except PinHeld as exc:
            # A merge with a step on the host ran while the pin resolved the commit (#462), or
            # the commit holds one devloop did not make (#473): its alarm goes out now.
            self._alert_held_steps()
            self._log_held_pin(ref, exc.steps, dry_run)
            return
        except ScanFailed as exc:
            self.log(f'auto-pin of {ref} waits for the next tick, the pinned copy is unchanged: '
                     f'{exc}')
            return
        except SmokeError as exc:
            self.pinner.cancel()
            self.log(f'auto-pin of {ref} refused, the pinned copy is unchanged and the request '
                     f'is dropped: {exc}')
            self._alert_refused_pin(ref, exc)
            return
        except CheckFailed as exc:
            self.pinner.cancel()
            self.log(f'auto-pin of {ref} failed the checks, the pinned copy is unchanged and the '
                     f'request is dropped: {exc}')
            self._alert_refused_pin(ref, exc)
            return
        except (PinError, ConfigError, OSError) as exc:
            raise PinError(f'auto-pin of {ref} failed, the pinned copy is unchanged: {exc}') \
                from exc
        if Path(copy).resolve() == INSTALL_ROOT.resolve():
            if self._restart is not None:
                self._set_restart(None)  # the new pin is the running copy: nothing to restart
        elif defer:
            self._set_restart(copy)
            self.log(f'restart from {Path(copy).name} deferred: the running actions go on with '
                     'the code loaded, and the restart happens when none runs')
        else:
            if self._restart is not None:
                self._set_restart(None)  # this restart is the one that waited
            raise Repinned(copy)

    def _log_held_pin(self, ref, steps, dry_run):
        """A merged PR declared a step on the host (#462): only a pin by hand, after it,
        releases the auto-pin. The request stays, and that pin clears it."""
        self.log(f'{"[dry-run] " if dry_run else ""}auto-pin of {ref} held: the step on the '
                 'host of ' + held_prs(steps) + ' waits for the operator, who pins by hand '
                 f'after it ({HAND_PIN})')

    def _alert_refused_pin(self, ref, exc):
        """The alert of a copy refused by the smoke test of an auto-pin (#260, ``SmokeError``)
        or by the checks before it (#453, ``CheckFailed``), on ``[run].alert_issue``, once per
        commit. For the smoke test: its commit and failed step, never the error's text (it stays
        in the local log). For the checks: its commit and the reason (``public_reason``: first
        line, absolute paths reduced to their last name). Both carry a ``pin`` record (#453):
        the commit, ``ref``, the time and that reason, which the daily summary lists. One
        attempt; a failure is logged."""
        issue = self.cfg.run.alert_issue
        if not issue:
            self.log('  no [run].alert_issue is configured: no alert for the refused pin')
            return
        if self.pinner.alerted(exc.sha):
            self.log(f'  the refusal of {exc.sha[:12]} was already reported on #{issue}')
            return
        t = TEXTS.texts(self.cfg.language)
        if isinstance(exc, CheckFailed):
            reason = public_reason(exc.reason).replace('`', "'")
            text = (dispatcher_header() + f'\n## {t("pin_check_title")}\n\n'
                    + t('pin_check_text', ref=ref, sha=exc.sha[:12], reason=reason))
        else:
            reason = f'smoke test: {exc.step}'
            text = (dispatcher_header() + f'\n## {t("pin_smoke_title")}\n\n'
                    + t('pin_smoke_text', ref=ref, sha=exc.sha[:12], step=exc.step))
        # The record of the daily summary (#453): the commit not pinned, when and why, as above.
        body = publishable(text, 'pin', {'sha': exc.sha, 'ref': ref, 'reason': reason,
                                         'at': iso(self.clock())})
        try:
            self.gh.comment(issue, body)
        except Exception as exc_:  # one attempt only: its class, never its output
            self.log(f'  the alert of the refused pin on #{issue} could not be published '
                     f'({type(exc_).__name__})')
            return
        self.pinner.mark_alerted(exc.sha)
        self.log(f'  alert of the refused pin published on #{issue}')
        self._ping_alert(issue)

    def _run_action(self, action, prs):
        """Run one action; a failure of an agent, ``gh``, git or trust, a turn unit not
        proven closed (ADR 0011, a critical ``failure``) or conditional instructions that cannot
        be written in ``state_dir`` (#1074), escalates its issue or PR and is returned. Any
        other exception propagates."""
        handler = getattr(self, f'_do_{action.kind}')
        # Recorded for `devloop status` while it runs, removed afterwards even on error.
        running = (self.activity.action(action.kind, action.number) if self.activity
                   else nullcontext())
        with running:
            try:
                handler(prs.get(action.number) or action.number)
            except (AgentError, GitHubError, WorkspaceError, UntrustedChange,
                    TurnNotClosed, ConditionalUnsaved) as exc:
                self.log(f'  failed: {exc}')
                self._escalate_failure(action, prs.get(action.number), exc)
                return exc
        return None

    def _run_parallel(self, actions, prs):
        """Run the actions of a tick as ``schedule`` arranges them, up to
        ``max_parallel_actions`` at once (#176). A failed action does not stop the others: each
        lane goes on with its next action, and the tick reports the outcome of every one."""
        outcomes = {}
        issue_of = {number: pr.issue for number, pr in prs.items()}
        with ThreadPoolExecutor(max_workers=self.cfg.max_parallel_actions,
                                thread_name_prefix='devloop-action') as pool:
            for phase in schedule(actions, issue_of):
                wait([pool.submit(self._run_lane, lane, prs, outcomes) for lane in phase])
        for position, action in enumerate(actions):
            self.log(f'outcome of {action.kind} #{action.number}: '
                     + outcomes.get(position, 'not run'))

    def _run_lane(self, lane, prs, outcomes):
        """Run the actions of one lane in order, in a worker thread. An unexpected exception
        of an action escalates its issue or PR, as a failure would, instead of stopping the
        tick."""
        for position, action in lane:
            with self.log.prefixed(f'#{action.number}'):
                self.log(f'{action.kind} #{action.number}'
                         + (f': {action.reason}' if action.reason else ''))
                try:
                    failed = self._run_action(action, prs)
                except Exception as exc:  # reported and escalated, never lost
                    outcomes[position] = f'unexpected error: {type(exc).__name__}: {exc}'
                    self.log(f'  unexpected error: {type(exc).__name__}: {exc}'
                             + self._keep_traceback(action, exc))
                    try:
                        self._escalate_failure(action, prs.get(action.number), RuntimeError(
                            TEXTS.texts(self.cfg.language)(
                                'unexpected_error', error=f'{type(exc).__name__}: {exc}')))
                    except Exception as again:
                        self.log(f'  could not escalate: {again}')
                    continue
                first = (str(failed).strip().splitlines() or [type(failed).__name__])[0]
                outcomes[position] = f'failed: {first}' if failed else 'done'

    def _keep_traceback(self, action, exc):
        """Write the traceback of ``exc``, an unexpected error of ``action``, in the local logs
        (``<state_dir>/logs``, #381), never on GitHub; return what the run log line adds: the
        file, or why it could not be written."""
        name = f'{time.strftime("%Y%m%dT%H%M%S")}-{action.kind}-{action.number}-traceback.txt'
        text = ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        try:
            path = self.ws.save_evidence(name, text)
        except Exception as again:  # the error itself is still reported
            return f' (traceback not written: {type(again).__name__})'
        return f' (traceback in {path})'

    # Helpers -------------------------------------------------------------
    def _escalate(self, number, reason, detail='', remove=(), cls='failure', supervised=None,
                  why='', retry=None, extra=None):
        """Escalate issue or PR ``number`` with an escalation of class ``cls`` (#182). With
        ``supervised`` (``_supervised``) it goes to ``agent:needs-supervisor`` and an issue
        keeps ``agent:ready``; otherwise to ``agent:needs-operator``, with ``why`` a non-critical
        class in ``auto`` stays with the operator, and with ``retry`` (``_retry_payload``) the
        step a trusted user may run again with ``/devloop retry`` (#321)."""
        lb = self.cfg.labels
        language = self.cfg.language
        if supervised:
            self.gh.comment(number, render_escalation(reason, detail, cls, supervised,
                                                      language=language))
            self.gh.edit_labels(number, add=[lb.needs_supervisor],
                                remove=[label for label in remove if label != lb.ready])
        else:
            if why:
                reason = (reason.rstrip() + '\n\n'
                          + SUPERVISION_TEXTS.texts(language)('why_operator', why=why))
            self.gh.comment(number, self._for_operator(render_escalation(
                reason, detail, cls, retry=retry, extra=extra, language=language)))
            self.gh.edit_labels(number, add=[lb.needs_operator], remove=remove)
        if lb.ready_to_merge in remove:
            # An escalation that takes the readiness away voids the receipt of the promotion
            # (#135), whatever its path: round limit, failure, open findings, lost marker.
            label = lb.needs_supervisor if supervised else lb.needs_operator
            self._supersede_receipts(number, self._merge_texts()(
                'supersede_escalation', cls=cls, label=label))

    def _log_hint(self, exc):
        t = TEXTS.texts(self.cfg.language)
        log = getattr(exc, 'log', None)
        hint = (t('log_hint', name=Path(log).name, logs=f'{self.cfg.state_dir}/logs') if log
                else '')
        if getattr(exc, 'tail', ''):
            hint += t('tail_hint', lines=TAIL_LINES)
        return hint

    def _escalate_failure(self, action, pr, exc):
        """Escalate a failed action. Its class (#182): ``tool_failure`` when the agent or its
        model produced no result (``AgentError``: a crash, a timeout, a stall, an unavailable
        model, a denied permission), ``untrusted`` for an issue text no longer trusted,
        ``push_failed`` for the push of a step's branch that failed twice for a transient error
        of the remote (``TransientPushError``, #645), ``prepare_failed``, critical, for the step
        that prepares a worktree (``PrepareFailed``, #696), ``failure`` for anything else
        (``gh``, git, the dispatcher itself).

        A conclave (#141) is never escalated, whatever failed and however it ran
        (``_run_action``, or ``_run_lane`` for an unexpected error): it runs on an item already
        with the operator, and another escalation would end its block, leaving a call started
        without a result unsettled. It resumes from its record on a later tick. Except a call
        refused by the block on uncertain turns (``TurnBlocked``, #362): it escalates as
        ``uncertain_turn``, and the conclave of that block ends there, the item staying with the
        operator. The call was refused before being recorded as started (``_conclave_call``).

        Nor is an advisory review (#369): the PR is already the operator's, and the advisory
        review changes no label. A head without its summary gets it on a later tick. Except,
        again, a turn refused by ``TurnBlocked``: it escalates as ``uncertain_turn``, and while
        the turns it names still block the work the PR gets no other advisory action
        (``_advisory_held``).

        Nor is the publication of an implementation that a limit of the GitHub API stopped, its
        commit kept (``exc.resumes``, #1262): it resumes after the wait, without a new turn.
        When it resumes, in the check of an issue in ``agent:working`` without a PR
        (``stale``), any other error of its publication escalates as one of ``implement``, with
        the key of the implementation (``exc.key``), so that a retry pushes its commit again.

        The escalation of a ``TurnBlocked`` records the ids of the turns it names (``turns``).
        A turn the budget envelope does not cover (``BudgetRefused``, #365, a ``TurnBlocked``
        with no turns) escalates the same way, with class ``budget``, its ``category`` and, on
        a PR, its ``head`` (#396); or, when the supervisor may extend the envelope of its story
        (``_budget_grant``, #411), to the supervisor as ``budget_grantable``, with the story
        and the extension in its record."""
        if action.kind == 'conclave' and not isinstance(exc, TurnBlocked):
            self.log('  conclave: no escalation, it resumes from its record')
            return
        if action.kind == 'advisory' and not isinstance(exc, TurnBlocked):
            self.log('  advisory review: no escalation, the PR is already the operator\'s')
            return
        if getattr(exc, 'resumes', False):
            # The publication of an implementation stopped by a limit of the GitHub API, kept
            # (#1262): it resumes after the wait (``_resume_limited``), without a new turn.
            self.log(f'  no escalation: the publication of {exc.kept_push[:12]} resumes after '
                     'the wait of the limit of the GitHub API, without a new turn')
            return
        key = getattr(exc, 'key', None)
        if action.kind == 'stale' and isinstance(key, dict) and key.get('step') == 'implement':
            # The publication of an implementation resumed after a limit of the GitHub API
            # (``_resume_limited``, #1262): its error is of the implementation, whose step and
            # key its escalation records, for a retry of the commit kept.
            action = replace(action, kind='implement')
        lb, t = self.cfg.labels, TEXTS.texts(self.cfg.language)
        reason = t('step_failed', step=action.kind, failure=_failure_text(exc),
                   hint=self._log_hint(exc))
        if getattr(exc, 'kept_work', None):  # what a timed-out writing turn left (#374)
            reason += kept_work_text(exc.kept_work, self.cfg.state_dir, self.cfg.language)
        if action.kind == 'advisory' and isinstance(exc, BudgetRefused) and pr is not None:
            reason += t('advisory_held', head=pr.head_sha[:12])
        if _worktree_config_refused(exc):  # advisory GHSA-3xpr-v9h8-27jh
            reason += t('worktree_config')
        elif _cli_state_refused(exc):
            reason += t('cli_state')
        if _content_refused(exc):  # the provider's message is in the failure (#777)
            reason += t('content_refused')
        if getattr(exc, 'kept_push', None):  # the commits a retry pushes again (#645, #1160)
            reason += t('push_kept' if isinstance(exc, TransientPushError) else 'publication_kept',
                        commit=exc.kept_push[:12])
        cls = ('configuration' if _cli_state_refused(exc)  # the CLIs' entries (#517)
               else PREPARE_FAILED if isinstance(exc, PrepareFailed)  # critical (#696)
               else PUSH_FAILED if isinstance(exc, TransientPushError)
               else TOOL_FAILURE if isinstance(exc, AgentError)
               else 'untrusted' if isinstance(exc, UntrustedChange)
               else BUDGET if isinstance(exc, BudgetRefused)
               else UNCERTAIN_TURN if isinstance(exc, TurnBlocked) else 'failure')
        number = pr.number if pr is not None else action.number
        remove = ([lb.review, lb.changes, lb.ready_to_merge] if pr is not None
                  else [lb.working, lb.ready])
        try:
            reviewer, key = getattr(exc, 'reviewer', None), getattr(exc, 'key', None)
            supervised, why = self._supervised(number, cls, action.kind, pr, reviewer, key=key)
            if isinstance(exc, BudgetRefused):
                # The one extension of the envelope, when the supervisor may grant it (#411).
                supervised, why = self._budget_grant(number, action.kind, pr, reviewer, key,
                                                     exc)
                if supervised:
                    cls = BUDGET_GRANTABLE
                    language = self.cfg.language
                    reason += '\n\n' + SUPERVISION_TEXTS.texts(language)(
                        'budget_grantable',
                        extension=extension_text(supervised['extension'], language))
            # To the operator the step stays recorded too, for a trusted user's retry (#321).
            retry = None if supervised else self._retry_payload(action.kind, pr, reviewer, key)
            if retry and retry['step'] == 'preflight':
                # A readiness check runs again only on an issue with agent:ready: one the
                # operator may retry keeps it, as a failed check does.
                remove = [label for label in remove if label != lb.ready]
            if pr is None and (supervised or retry or {}).get('step') == 'preflight':
                # The check that restarts an implementation waiting for its base keeps
                # agent:working (#459): its escalation leaves the wait (``_base_wait``), and a
                # retry resumes it.
                remove = [label for label in remove if label != lb.working]
            # A budget refusal on a PR records its head (#396): an advisory review waits only
            # on the refusal of the head it would review (``_advisory_held``).
            extra = ({'category': exc.category,
                      **({'head': pr.head_sha} if pr is not None else {})}
                     if isinstance(exc, BudgetRefused)
                     else {'turns': [t['turn'] for t in exc.turns]}
                     if isinstance(exc, TurnBlocked) else None)
            self._escalate(number, reason, getattr(exc, 'tail', ''), remove=remove, cls=cls,
                           supervised=supervised, why=why, retry=retry, extra=extra)
        except GitHubError as gh_exc:
            self.log(f'  could not escalate: {gh_exc}')

    def _issue_context(self, number):
        """The issue as model input. Title and body come from the same read as their edit
        history, and are refused if someone outside ``trusted_users`` changed them after the
        ready label."""
        history = self.gh.issue_history(number)
        reason = self._untrusted_change(history)
        if reason:
            raise UntrustedChange(f'issue #{number}: {reason}')
        # Defaults the supervisor accepted count as trusted comments (#182): read with REST, as
        # every other record of the dispatcher, so that its app's login is the one it signs with.
        listed = self.gh.issue_comments(number)
        accepted = [c for c in listed if self._accepted(c)]
        # ``request``: the hash of the request as read here (#182), part of the key of an
        # implement turn's retries. ``thread``: the comments as read here, where the conclave
        # records and the vetoes of the issue are (#142). ``decisions``: the comments that may
        # record a decision of the operator for the reviewers (#472), written before the takeover.
        # ``delegated``: the delegated decisions of the assistant (#1063) as ``(comment, text)``,
        # as the readiness check reads them, for the implementer, which runs at the takeover;
        # ``delegated_review``: those written before the takeover, for the reviewers.
        issue = dict(self.gh.issue(number), title=history['title'], body=history['body'],
                     labeled=history['labeled'], admitters=self._admitters(history['author']),
                     accepted=accepted, request=self._request_hash(history, listed),
                     thread=listed, decisions=self._issue_decisions(listed, history, taken=True),
                     delegated=self._delegated_decisions(listed, history),
                     delegated_review=self._delegated_decisions(listed, history, taken=True))
        return issue, _render_issue_comments(issue.get('comments') or [], self.cfg.trusted_users,
                                             [read_marker(c['body'], 'supervision')
                                              for c in accepted])

    def _conditional_instructions(self, number, request, title, body, labels, step):
        """The fragments of the groups of ``[[prompts.conditional]]`` active on issue
        ``number`` (#1074), for its turn of ``step`` (``preflight`` or ``implement``): those of
        the selection frozen for ``request``, or, without one, of the selection made now on
        the authorized ``title`` and ``body`` (the paths they name, #1078; never the comments)
        and the label names ``labels()``, and frozen. Without the table the selection
        frozen is empty, without reading the labels, so that a table added later reaches only a
        new request. The log of the turn names the active groups and the condition of each; a
        selection frozen without groups logs nothing. ``ConditionalUnsaved`` when the selection
        cannot be written in ``state_dir``: no turn starts with it."""
        selection = self.conditional_selections.get(number, request)
        if selection is None:
            groups = self.cfg.prompts.conditional
            selection = freeze_conditional(groups, body,
                                           label_names(labels()) if groups else (), step,
                                           title=title)
            if not self.conditional_selections.put(number, request, selection):
                self.log('  the conditional instructions cannot be written in state_dir: no turn')
                raise ConditionalUnsaved(
                    f'the conditional instructions of issue #{number} could not be written in '
                    f'`<state_dir>/{ConditionalSelections.FILE}`: no turn started, since a '
                    'restart would lose them. Check that the state directory of devloop is '
                    'writable and has free space, then run the step again')
        self._log_conditional(selection)
        return conditional_fragments(selection)

    def _log_conditional(self, selection):
        """The line of the log of a turn with the groups of ``selection``: the frozen ones and
        those added on the PR, with their conditions; nothing for a selection without groups."""
        if selection['groups']:
            self.log(f'  conditional instructions (frozen at the {selection["step"]}): '
                     f'{describe_conditional(selection)}')

    def _pr_conditional_selection(self, pr, issue, path, step):
        """The selection of the groups of ``[[prompts.conditional]]`` on PR ``pr`` of ``issue``
        (``_issue_context``) for its turn of ``step`` (``review``, ``fix`` or ``sync``, #1075),
        whose worktree is ``path``: its fragments (``conditional.instructions``) and, for the
        review, its active groups (``conditional.active_groups``, #1076). The selection of the
        PR, or, at its first turn, the one frozen for the request of the issue, or, without one,
        the one made now
        as ``_conditional_instructions`` makes it; to it are added, among its frozen
        definitions, the groups that the diff of the PR (its paths, with those it deletes) or
        the labels of the issue and of the PR activate (``conditional.extend``). No group
        goes, and the selection is kept in ``state_dir`` when it is new or grows. A selection
        without groups, as without the table, is neither kept nor logged, and the diff is not
        read: nothing could ever be added to it. ``ConditionalUnsaved`` when the selection
        cannot be written in ``state_dir``: no turn starts with it."""
        store = self.conditional_selections
        selection = store.get_pr(pr.number)
        changed = selection is None
        if selection is None:
            selection = store.get(pr.issue, issue.get('request'))
        if selection is None:
            groups = self.cfg.prompts.conditional
            selection = freeze_conditional(
                groups, issue.get('body'),
                label_names(issue.get('labels') or []) if groups else (), step,
                title=issue.get('title'))
        if not selection['groups']:
            return selection
        labels = label_names(issue.get('labels') or []) | label_names(pr.labels or ())
        grown = extend_conditional(selection, self.ws.changed_files(path), labels)
        changed, selection = changed or grown is not selection, grown
        if changed and not store.put_pr(pr.number, selection):
            self.log('  the conditional instructions cannot be written in state_dir: no turn')
            raise ConditionalUnsaved(
                f'the conditional instructions of PR #{pr.number} could not be written in '
                f'`<state_dir>/{ConditionalSelections.FILE}`: no turn started, since a '
                'restart would lose them. Check that the state directory of devloop is '
                'writable and has free space, then run the step again')
        self._log_conditional(selection)
        return selection

    def _group_rules(self, selection):
        """The verifiable rules of the groups active in ``selection`` (#1076), ``{name: {path:
        [rule, ...]}}``, as ``conditional.verifiable_rules`` reads them in the documents each
        group names (``conditional.documents``) on the base branch, never in the PR: a document
        the base does not have gives none."""
        return {group['name']: {path: verifiable_rules(self.ws.base_text(path))
                                for path in group_documents(group)}
                for group in active_conditional(selection)}

    # Ledger (#133) -----------------------------------------------------------
    def _resume_publications(self):
        """With ``publication_outbox`` (#385), settle the writes left pending in the outbox
        (``outbox.Outbox.resume``), before the tick reads GitHub: a restart resumes what was
        left half published, without duplicates. What cannot be settled is logged and waits;
        a new write on the same issue or PR settles it first, or is not sent."""
        outbox = getattr(self.identities, 'outbox', None)
        if outbox is None:
            return
        try:
            lines = outbox.resume()
        except GitHubError as exc:
            lines = [f'  outbox of the publications not readable: {exc}']
        for line in lines:
            self.log(line)

    def _signal_dropped(self):
        """With ``publication_outbox`` (#385), tell the operator of each write the outbox
        dropped (#397): never published, and never to be. Each is logged once per process; with
        ``[run].alert_issue`` the dispatcher also publishes one alert for those not reported
        yet, and the journal records them reported (``publication_signalled``): each is
        reported once. A failed alert is tried again at the next tick.

        The alert names in its publication the drops it reports (``OutboxClient.alert``): while
        it is pending, its outcome uncertain, they are not reported again, also after a
        restart; once the outbox finds it published, they are recorded reported
        (``Outbox.record_alerted``) without a second alert. Dropped itself, it reports nothing:
        its drops are reported again, with it."""
        outbox = getattr(self.identities, 'outbox', None)
        if outbox is None:
            return
        try:
            outbox.record_alerted()
        except GitHubError as exc:
            self.log(f'  the alert of the dropped publications is not recorded in the journal: '
                     f'{exc}')
        try:
            dropped = outbox.unsignalled()
        except GitHubError as exc:
            self.log(f'  dropped publications not readable: {exc}')
            return
        issue = self.cfg.run.alert_issue
        for entry in dropped:
            if entry['pub'] in self._drops_logged:
                continue
            self._drops_logged.add(entry['pub'])
            self.log(f'  WARNING: publication {entry["pub"]} ({outbox_describe(entry)}) dropped, '
                     f'never published: {entry.get("reason")}'
                     + ('' if issue else '; no [run].alert_issue is configured: only this log '
                                         'reports it'))
        if not issue or not dropped:
            return
        t = TEXTS.texts(self.cfg.language)
        listed = ''.join(t('drop_line', pub=e['pub'], what=outbox_describe(e), actor=e['actor'],
                           reason=e.get('reason')) for e in dropped[:MAX_DROPS_LISTED])
        more = len(dropped) - MAX_DROPS_LISTED
        if more > 0:
            listed += t('drops_more', more=more)
        body = publishable(dispatcher_header() + f'\n## {t("drops_title")}\n\n'
                           + t('drops_text', listed=listed))
        covers = [e['pub'] for e in dropped]
        try:
            self._alert(issue, body, covers)
        except Exception as exc:  # one attempt per tick: its class, never its output
            self._alert_failed('the alert of the dropped publications', issue, exc, covers)
            return
        try:
            outbox.signalled([e['pub'] for e in dropped])
        except GitHubError as exc:
            self.log(f'  the alert of the dropped publications is not recorded in the journal: '
                     f'{exc}')
        self.log(f'  alert of {len(dropped)} dropped publications published on #{issue}')

    def _watch_journal(self):
        """The size of the journal of the turns (#397): from ``WARN_RATIO`` of its limit
        (``journal_max_mib``), where nothing is refused yet, the operator is warned before the
        limit stops the turns. With ``[run].alert_issue``, one alert per threshold, recorded in
        the journal (``size_warning``); without it, a warning in the log at each start of
        devloop while the size stays beyond. The turns go on as usual; only beyond the limit
        is the journal refused (``journal.TurnJournal``)."""
        journal = getattr(self.ledger, 'journal', None)
        if journal is None or journal.read_only or self._journal_warned:
            return
        threshold = journal.warn_bytes()
        try:
            size = journal.size()
        except JournalError as exc:
            self.log(f'  {exc}')
            return
        if threshold is None or size < threshold:
            return
        issue = self.cfg.run.alert_issue
        percent = size * 100 // journal.max_bytes
        self.log(f'WARNING: the journal of the turns is {size} bytes, {percent}% of its limit of '
                 f'{journal.max_bytes} bytes (journal_max_mib): beyond it no turn starts'
                 + ('' if issue else '; no [run].alert_issue is configured: this warning is '
                                     'only in the log, at each start'))
        if not issue:
            self._journal_warned = True
            return
        key = f'journal_size:{threshold}'
        outbox = getattr(self.identities, 'outbox', None)
        try:
            if journal.size_warned(threshold):
                self._journal_warned = True
                return
            # With the outbox, an alert of this threshold names it in its publication: once
            # published it is recorded, never sent twice; while its outcome is uncertain it is
            # only reconciled, and a new one follows only if it turns out dropped.
            state = outbox.alerts().get(key) if outbox is not None else None
            if state == PUBLISHED:
                self._journal_warned = True
                journal.size_warning(size, threshold)
                self.log(f'  alert of the size of the journal found published on #{issue}: '
                         'recorded in the journal')
                return
            if state is not None:
                self.log(f'  the alert of the size of the journal on #{issue} has an uncertain '
                         'outcome: the outbox reconciles it, and no other alert is published '
                         'meanwhile')
                return
        except JournalError as exc:
            self.log(f'  the alert of the size of the journal cannot be checked: {exc}')
            self._journal_warned = True
            return
        t = TEXTS.texts(self.cfg.language)
        body = publishable(dispatcher_header() + f'\n## {t("journal_title")}\n\n'
                           + t('journal_text', size=size, percent=percent,
                               limit=journal.max_bytes))
        try:
            self._alert(issue, body, [key])
        except Exception as exc:  # one attempt per tick: its class, never its output
            self._alert_failed('the alert of the size of the journal', issue, exc, [key])
            return
        self._journal_warned = True
        try:
            journal.size_warning(size, threshold)
        except JournalError as exc:
            self.log(f'  the alert of the size of the journal is not recorded in it: {exc}')
        self.log(f'  alert of the size of the journal published on #{issue}')

    def _alert(self, issue, body, covers):
        """Publish an alert on ``issue`` (#397). With the outbox, its publication names what it
        reports, ``covers`` (``OutboxClient.alert``): an uncertain outcome is never followed by
        a second alert about the same drops or threshold. Without it, a comment as before."""
        published = self._publish_alert(issue, body, covers)
        self._ping_alert(issue)
        return published

    def _publish_alert(self, issue, body, covers):
        """The comment of an alert on ``issue``, without the ping (``_alert``): with the outbox
        it names ``covers`` in its publication."""
        alert = getattr(self.gh, 'alert', None)
        if getattr(self.identities, 'outbox', None) is None or not callable(alert):
            return self.gh.comment(issue, body)
        return alert(issue, body, covers=covers)

    def _alert_failed(self, what, issue, exc, covers):
        """Log an alert that raised ``exc``: tried again at the next tick when it certainly was
        not published; only reconciled by the outbox when its outcome is uncertain (its
        publication still pending covers ``covers``)."""
        if self._alert_uncertain(exc, covers):
            self.log(f'  {what} on #{issue} has an uncertain outcome ({type(exc).__name__}): '
                     'the outbox reconciles it, and no other alert is published meanwhile')
        else:
            self.log(f'  {what} on #{issue} could not be published ({type(exc).__name__}): '
                     'tried again at the next tick')

    def _alert_uncertain(self, exc, covers):
        """Whether an alert that raised ``exc`` has an uncertain outcome: its publication,
        which covers ``covers``, is still pending in the outbox, to reconcile. False: it
        certainly was not published."""
        outbox = getattr(self.identities, 'outbox', None)
        try:
            return outbox is not None and any(k in outbox.alerts() for k in covers)
        except GitHubError:
            return isinstance(exc, GitHubUncertain)

    def _signed(self, login):
        """Whether ``login`` signs as the dispatcher, as its other records do."""
        return self._wrote(login, DISPATCHER)

    def _open_turn(self, where, candidate, mode, label, role=None, grade=None):
        """The ledger record of a turn about to start, or None without a ledger. A failed write
        raises ``GitHubError``: the turn does not start. ``where``: ``(number, kind)``, with the
        round of a review turn (#325) or the ``FixRegister`` of a fix turn (#355) after them.
        ``role``: ``FINDINGS_ONLY`` for the turn of a findings-only review (#416), recorded.

        With ``block_uncertain_turns`` (#362) a turn of a work, the issue and its PRs, with
        turns that block it (``_check_turns``) is refused before its intent (``TurnBlocked``):
        the step escalates to the operator.

        With the budget on (#365, ``[budget] enabled``) the turn is booked in the envelope of
        its story in its intent, every fallback model and retry with a booking of its own, and
        a turn the envelope does not cover is refused before its intent (``BudgetRefused``):
        the step escalates (class ``budget``). A readiness check is outside the envelope."""
        if self.ledger is None or where is None:
            return None
        number, kind, *place = where
        fix = fix_register(where)
        issue = self._work_issue(number)
        self._check_turns(number)
        budget = self.cfg.budget
        reserve = None
        if budget.enabled and kind not in OUTSIDE:
            def reserve(journal):
                booking = budget_reserve(budget, journal, repo=self.cfg.repo, issue=issue,
                                         kind=kind, agent=candidate, language=self.cfg.language)
                self.log(f'  turn {kind} of {candidate.key} on #{number} booked in story '
                         f'{booking["story"]}')
                return booking
        try:
            return self.ledger.open_turn(
                number, kind=kind, agent=candidate.key, identity=self._app_login(candidate.key),
                # The model by its name and its effort apart, as the profiles (#763): for agy the
                # level its id ends with, None, "not reported", for an id without one.
                mode=mode, model=model_name(candidate.kind, candidate.model),
                effort=turn_effort(candidate) or None,
                fallback_for=model_name(candidate.kind, candidate.fallback_for), label=label,
                round_no=place[0] if place and fix is None else None, register=fix,
                issue=issue, repo=self.cfg.repo, attempt=self._turn_attempt(number, issue, kind),
                reserve=reserve, measure=budget.enabled, **({'role': role} if role else {}),
                **({'grade': grade} if grade is not None else {}))
        except BudgetRefused as exc:
            self.log(f'  turn refused on #{number}: not covered by the budget envelope '
                     f'({exc.category})')
            raise

    def _check_budget(self, number, kind, agent):
        """With the budget on (#365), raise ``BudgetRefused`` when the envelope of the story of
        the work of ``number`` would not cover a turn of ``kind`` of ``agent`` (``AgentConfig``)
        now: the check of the booking, read only, for a step that records something before its
        turn (a conclave call recorded as started) or that must not plan a turn already refused
        and escalated (the advisory review). The booking itself stays in ``_open_turn``, under
        the journal's lock: a check never makes an extension no turn used lapse (#466), only
        the refusal of a booking does. Without a ledger, or with the budget off, nothing."""
        budget = self.cfg.budget
        if self.ledger is None or not budget.enabled or kind in OUTSIDE:
            return
        try:
            budget_reserve(budget, self.ledger.journal, repo=self.cfg.repo,
                           issue=self._work_issue(number), kind=kind, agent=agent,
                           check_only=True, language=self.cfg.language)
        except BudgetRefused as exc:
            self.log(f'  turn {kind} refused on #{number}: not covered by the budget envelope '
                     f'({exc.category})')
            raise

    def budget_status(self, issues):
        """``devloop status`` (#393): the lines of the state of the budget of the stories of
        ``issues``, from the journal, with the reason the turns of an issue of no story are
        refused (``budget.no_story``, #396). Without a ledger, or with the budget off, none."""
        if self.ledger is None:
            return []
        try:
            return budget_status_lines(self.cfg.budget, self.ledger.journal, self.cfg.repo,
                                       issues)
        except JournalError as exc:
            return [f'budget: the journal cannot be read: {exc}']

    def _budget_view(self, issue):
        """With the budget on (#393), the state of the budget of the story of issue ``issue``
        for the PR receipt (``budget.view``), ``{'story': None}`` when the issue belongs to no
        story; None with the budget off or without a ledger."""
        if self.ledger is None or not self.cfg.budget.enabled:
            return None
        return (budget_of_issue(self.cfg.budget, self.ledger.journal, self.cfg.repo, issue)
                or {'story': None})

    # Attempts (#384)---------------------------------------------------------
    def _turn_attempt(self, number, issue, kind):
        """With ``attempt_identity`` (#384), the id of the attempt a turn of ``kind`` on
        ``number`` belongs to, of the work of issue ``issue``; None without one, as before.

        A turn on a PR belongs to the attempt of its marker, which the journal must confirm
        (``_attempt_problem``): an attempt it does not hold, of another issue or PR, or already
        concluded (a PR reopened after its outcome) raises ``JournalError``, and the step
        escalates. A PR opened before, without the attempt in its marker, has none, unless the
        journal ties it to one: then the field was removed, and the turn is refused as well. A
        turn on the issue (implementation, retries, fallbacks) belongs to its active attempt,
        opened by ``_take_attempt``. A readiness check belongs to none: it comes before the
        takeover."""
        if not self.cfg.attempt_identity or kind == 'preflight':
            return None
        journal = self.ledger.journal
        if number == issue:
            active = journal.active_attempt_of(self.cfg.repo, issue)
            return active['attempt'] if active is not None else None
        mark = self._pr_attempts.get(number)
        self._check_attempt(number, issue, mark)
        if mark is None:
            return None
        # Its PR not recorded yet (a write that failed after the PR was opened): recorded now.
        journal.bind_pr(mark['attempt'], number)
        return mark['attempt']

    def _check_attempt(self, number, issue, mark):
        """Raise ``JournalError`` when the attempt ``mark`` of PR ``number`` does not hold
        (#384, ``_attempt_problem``): before a turn, or a step that records something, on it."""
        problem = self._attempt_problem(number, issue, mark)
        if problem:
            self.log(f'  PR #{number}: {problem}')
            raise JournalError(problem)

    def _attempt_problem(self, number, issue, mark):
        """Why the attempt ``mark`` of the marker of PR ``number``, of issue ``issue``, does not
        hold (#384), in the project's language (#635); ``''`` when it holds and without ``attempt_identity``. The
        journal is the authority (ADR 0004, D7): the attempt must be one it holds, of the same
        story, phase, number, key and issue, active, and of this PR or of none yet.

        A PR whose marker has no attempt (opened before) is handled as today, unless the journal
        ties it to an attempt: the attempt that has it as its PR, or an active attempt of its
        issue without a recorded PR, whose PR this may be. Then the field was removed from the
        marker, or its absence cannot be told from that, and the PR does not hold either."""
        if not self.cfg.attempt_identity or self.ledger is None:
            return ''
        t = TEXTS.texts(self.cfg.language)
        try:
            attempts = self.ledger.journal.attempts()
        except JournalError as exc:
            return t('attempt_unreadable', error=exc)
        if mark is None:
            mine = [a for a in attempts.values() if a['repo'] == self.cfg.repo]
            bound = next((a for a in mine if a['pr'] == number), None)
            unbound = next((a for a in mine if a['issue'] == issue and a['pr'] is None
                            and a['outcome'] is None), None)
            if bound is None and unbound is None:
                return ''
            which = (t('attempt_bound', attempt=bound['attempt']) if bound is not None else
                     t('attempt_unbound', attempt=unbound['attempt'], issue=issue))
            return t('attempt_no_mark', which=which)
        current = attempts.get(mark['attempt'])
        if (current is None or current['repo'] != self.cfg.repo or current['issue'] != issue
                or any(current[k] != mark[k]
                       for k in ('story', 'phase', 'revision', 'n', 'design', 'task'))):
            return t('attempt_unconfirmed', attempt=mark['attempt'])
        if current['pr'] is not None and current['pr'] != number:
            return t('attempt_other_pr', attempt=mark['attempt'], pr=current['pr'])
        if current['outcome'] is not None:
            return t('attempt_concluded', attempt=mark['attempt'], outcome=current['outcome'])
        return ''

    def _conclude_attempt(self, attempt):
        """Record the outcome of ``attempt`` when its PR is merged (``merged``) or closed without
        merge (``closed``), as GitHub has it now (#384); whether it is concluded."""
        raw = self.gh.find_pr(attempt['pr'])
        state = (raw or {}).get('state')
        outcome = {'MERGED': MERGED, 'CLOSED': CLOSED}.get(state)
        if outcome is None:
            return False
        self.ledger.journal.conclude(attempt['attempt'], outcome, f'PR #{attempt["pr"]} {state}')
        self.log(f'  attempt {attempt["attempt"]} of #{attempt["issue"]} concluded: {outcome} '
                 f'(PR #{attempt["pr"]})')
        return True

    def _settle_attempts(self, snap, dry_run):
        """With ``attempt_identity`` (#384), record the outcome of each active attempt whose PR
        is no longer open: merged, or closed without merge. An attempt without a PR yet stays
        active, for the retries of its implementation."""
        if not self.cfg.attempt_identity or self.ledger is None or dry_run:
            return
        open_prs = {pr.number for pr in snap.prs}
        try:
            attempts = self.ledger.journal.attempts().values()
        except GitHubError as exc:
            self.log(f'  attempts not checked: {exc}')
            return
        for attempt in attempts:
            if (attempt['outcome'] is not None or attempt['pr'] is None
                    or attempt['pr'] in open_prs or attempt['repo'] != self.cfg.repo):
                continue
            try:
                self._conclude_attempt(attempt)
            except GitHubError as exc:
                self.log(f'  attempt {attempt["attempt"]} not checked: {exc}')

    def _take_attempt(self, number):
        """With ``attempt_identity`` (#384), the attempt of the implementation of issue
        ``number``, before its first turn: its active attempt when it has no PR yet (a retry
        after a failure before the PR), otherwise a new one, once the PR of the previous one is
        merged or closed and its outcome recorded. While that PR is open, ``AttemptActive``: a
        second active attempt in the same phase is refused, and the step escalates. None when
        the identity is off and for an issue that is not the root of a story (a child has no
        attempt of its own until step 3).

        An active attempt without a recorded PR is not proof that no PR exists: the write that
        records it may have failed after the PR was opened. Its PR is looked for first on its
        branch (``_attempt_pr``), recorded, and concluded if no longer open; when it cannot be
        told, ``JournalError``, and the step escalates instead of resuming."""
        if not self.cfg.attempt_identity or self.ledger is None:
            return None
        journal = self.ledger.journal
        found = journal.story_of(self.cfg.repo, number)
        if found is None or found[1] != 'root':
            return None
        story = found[0]['story']
        active = journal.active_attempt(story)
        if active is not None and active['pr'] is None:
            published = self._attempt_pr(active)
            if published is not None:
                self.log(f'  PR #{published} of attempt {active["attempt"]} recorded now')
                active = journal.bind_pr(active['attempt'], published)
        if active is not None and active['pr'] is not None and self._conclude_attempt(active):
            active = None
        if active is not None and active['pr'] is None:
            self.log(f'  attempt {active["attempt"]} (n. {active["n"]}) of #{number} resumed')
            return active
        attempt = journal.open_attempt(story, number)
        self.log(f'  attempt {attempt["attempt"]} (n. {attempt["n"]}) of #{number} opened')
        return attempt

    def _attempt_branch(self, attempt):
        """The branch of ``attempt`` (#384, ``attempt_branch``)."""
        return attempt_branch(self.cfg.branch_prefix, attempt['issue'], attempt['n'])

    def _attempt_pr(self, attempt):
        """The PR already published for ``attempt``, active and without a recorded PR (#384),
        in any state, or None when there is none: the devloop PR of its branch whose marker
        names it. A devloop PR of that branch opened since the attempt (its ``at``) whose
        marker does not name it may be its PR with the field removed: ``JournalError``, since
        resuming could publish a second PR of the same attempt. So does more than one PR."""
        named, unsure = [], []
        for raw in self.gh.branch_prs(self._attempt_branch(attempt)):
            pr = self._devloop_pr(dict(raw, headRefOid=raw.get('headRefOid') or ''))
            if pr is None or pr.issue != attempt['issue']:
                continue
            if (pr.meta.get('attempt') or {}).get('attempt') == attempt['attempt']:
                named.append(pr.number)
            elif (raw.get('createdAt') or '') >= (attempt.get('at') or ''):
                unsure.append(pr.number)
        if len(named) > 1 or unsure:
            prs = ', '.join(f'#{n}' for n in sorted(named + unsure))
            raise JournalError(
                f'attempt {attempt["attempt"]} has no PR recorded, and its branch has PRs that '
                f'may be its own ({prs}): it is not resumed until the operator decides')
        return named[0] if named else None

    def _do_attempt(self, pr):
        """A PR whose attempt does not hold (#384, ``_attempt_problem``): to the operator."""
        lb = self.cfg.labels
        self._escalate(pr.number, TEXTS.texts(self.cfg.language)(
                           'attempt_escalation', problem=pr.attempt_problem),
                       remove=[lb.review, lb.changes, lb.ready_to_merge], cls='attempt')

    def _work_issue(self, number):
        """The issue of the work of ``number`` (#362): the issue of a devloop PR, else
        ``number`` itself."""
        return self._issue_of.get(number, number)

    def _check_turns(self, number):
        """With ``block_uncertain_turns`` (#362), raise ``TurnBlocked`` when the work of
        ``number`` has turns that block it (``TurnJournal.blocking``): uncertain turns not
        reconciled, turns that ended without a durable outcome or that a tick could not make
        uncertain, and legacy turns of the issue or of its PRs, open or closed: those not linked
        to their work yet are linked first (``_link_legacy``), and one whose work cannot be read
        blocks every turn. Turns still running in this process, in parallel actions, never
        block. Without a ledger or the block, nothing."""
        if self.ledger is None or not self.cfg.block_uncertain_turns:
            return
        issue = self._work_issue(number)
        if self.ledger.journal.unlinked():
            self._link_legacy()
        held = self.ledger.journal.blocking(self.cfg.repo, issue, number, dict(self._issue_of))
        if held:
            self.log(f'  turn refused on #{number}: turns of issue #{issue} without a reconciled '
                     'outcome: ' + ', '.join(t['turn'] for t in held))
            raise TurnBlocked(blocked_text(issue, held, self.cfg.language), held)

    def _link_legacy(self):
        """Link each legacy turn imported from ``ledger-open-turns.json`` (#362) to the issue of
        its work, durably (``TurnJournal.link``): through the dispatcher's map of the open PRs
        and, with ``block_uncertain_turns``, by reading the others on GitHub in any state. A
        devloop PR, recognised by its branch and author as in the snapshot (``_devloop_pr``),
        belongs to the work of its issue; an issue, or a PR devloop does not recognise, only to
        its own number. A number that cannot be read stays unlinked, and blocks every new turn
        until a later read links it."""
        journal = self.ledger.journal
        found = {}
        for number in journal.unlinked():
            if number in self._issue_of:
                found[number] = self._issue_of[number]
                continue
            if not self.cfg.block_uncertain_turns:
                continue
            try:
                raw = self.gh.find_pr(number)
                pr = self._devloop_pr(dict(raw, headRefOid=raw.get('headRefOid') or '')) \
                    if raw is not None else None
            except GitHubError as exc:
                self.log(f'  legacy turn on #{number} not linked to its work: {exc}')
                continue
            found[number] = pr.issue if pr is not None else number
        if found:
            for turn in journal.link(found, self.cfg.repo):
                self.log(f'  legacy turn {turn} linked to the work of its issue')

    def _record_quota(self, candidate=None):
        """The quota reading the last turn of ``candidate`` reported, persisted in
        ``self.quota_state`` for its quota group (ADR 0010, section 4.4, #1091, #1092), or None
        when the CLI reported none: then, for an agent with a reader (``quota.readers``), its
        group is expected to have one (``quota.Alerts.expect``, #1093), as a group with a
        reading already is (``quota.findings``), and an ``absent`` or ``unattributable`` status
        is logged without host details. A write error is logged and never fails the turn."""
        reading = getattr(self.runner, 'last_quota', None)
        if not isinstance(reading, dict) or not reading.get('windows'):
            group = quota_group_of(candidate) if candidate is not None else ''
            status = getattr(self.runner, 'last_quota_status', None)
            if group and status in ('absent', 'unattributable'):
                self.log(f'  quota for group {group} not recorded ({status})')
            if (self.quota_alerts is not None and group
                    and getattr(candidate, 'kind', None) in quota_readers(self.cfg.quota)):
                try:
                    self.quota_alerts.expect(group)
                except OSError as exc:
                    self.log(f'  the turn of quota group {group} without a reading is not '
                             f'recorded: {type(exc).__name__}')
            return None
        group = quota_group_of(candidate) if candidate is not None else reading.get('group', '')
        record = dict(reading)
        if group:
            record['group'] = group
        else:
            record.pop('group', None)
        if self.quota_state is not None and group:
            try:
                self.quota_state.record(group, record)
            except OSError as exc:
                self.log(f'  quota state for group {group} not recorded: {exc}')
        return record

    def _close_turn(self, entry, outcome, error=None, candidate=None):
        """Close a turn's record with what the CLI attested and the last command its output
        exposes (#215); for an agy turn stopped on a denied permission, the permission and the
        command agy reports (#479); and any quota reading reported by the CLI (ADR 0010,
        section 4.4, #1091), also persisted in ``self.quota_state``. A failed write leaves the
        turn open, and the next tick marks it incomplete; an edit refused by a limit of the
        GitHub API during an implementation is kept instead (``Ledger.keeping``, #1262), for
        the publication of its commit. If its outcome cannot be written in the journal (#362),
        with ``block_uncertain_turns`` no other turn of its work starts (``_check_turns``): the
        next one of this step, a retry or a fallback, is refused and the step escalates."""
        quota = self._record_quota(candidate)
        if entry is None:
            return
        denied = error if isinstance(error, PermissionDenied) else None
        try:
            kept = self.ledger.close_turn(
                entry, outcome, getattr(self.runner, 'last_report', None), error,
                getattr(self.runner, 'last_command', None), denied.command if denied else None,
                (denied.permission or 'non riportato') if denied else None, quota=quota)
        except GitHubError as exc:
            self.log(f'  turn record on #{entry.number} not closed: {exc}')
            return
        if kept is not None:
            self.log(f'  turn record on #{entry.number} not closed, refused by a limit of the '
                     'GitHub API: kept, for the publication of the outcomes of the turn')

    def _local_tests(self, path):
        """``(command, record)`` of the local tests after a writing turn in ``path`` (#169):
        the command, None when nothing is to run, and the mode and modules, informative
        metadata for the log and the implement and fix markers. With ``changed`` the modules are
        computed again on every call, from the worktree as it is now."""
        mode = self.cfg.local_tests
        if mode == 'full':
            return self.cfg.test_cmd, {'mode': mode}
        if mode == 'none':
            return None, {'mode': mode, 'modules': []}
        modules = select_modules(self.ws.worktree_changes(path), self.ws.test_modules(path),
                                 self.cfg.tests)
        parallel = parallel_runner(path, self.cfg.tests)
        return ((module_command(modules, parallel) if modules else None),
                {'mode': mode, 'modules': modules})

    def _run_tests(self, where, path, attempt, command, retried=None):
        """Run ``command``, recording it in the ledger with the tree tested; returns
        ``(passed, tail, entry)``. The test of a fix is a section of its register (#355).
        ``command`` may be a list of commands (#598): each runs with its own
        ``test_timeout_seconds``, stopping at the first that fails, whose tail is returned; the
        ledger records them joined by ``&&``. ``retried``: the failed tests that ``command`` runs
        again alone (#598), recorded."""
        commands = command if isinstance(command, list) else [command]
        if self.ledger is not None and where is not None and retried is None:
            reused = self._reuse_tests(where, path, attempt, ' && '.join(commands))
            if reused is not None:
                return True, '', self._verification_kept(reused)
        self._prepare(path, where, attempt)
        category = (RETRY if retried is not None
                    else FULL if commands == [self.cfg.test_cmd] else SELECTION)
        if self.ledger is None or where is None:
            passed, tail, _, _, _ = self._run_each(path, commands, category, where)
            return passed, tail, None
        before = self.ws.tree(path)
        passed, tail, measures, duration, warned = self._run_each(path, commands, category,
                                                                  where)
        after = self.ws.tree(path)
        # The files the test changed (#627): a tracked bytecode rewritten, a cache created.
        # The commit that follows holds them, and is not the tree tested.
        changed = self.ws.tree_changes(path, before, after) if before != after else []
        if changed:
            self.log('  the tests changed ' + ', '.join(changed[:10])
                     + (f' and {len(changed) - 10} more' if len(changed) > 10 else ''))
        suites = None if passed else self._failed_suites(path)
        entry = self.ledger.verification(where[0], kind=where[1], attempt=attempt,
                                         command=' && '.join(commands), passed=passed,
                                         duration_ms=duration, tree_before=before,
                                         tree_after=after, register=fix_register(where),
                                         retried=retried, changed_by_tests=changed,
                                         measures=measures, environment=self._test_print(),
                                         devloop=devloop_version(), cost_warnings=warned,
                                         failed_suites=suites)
        return passed, tail, self._verification_kept(entry)

    def _verification_kept(self, entry):
        """``entry``, a verification, logged when a limit of the GitHub API refused its record
        and the ledger kept it (``Ledger.keeping``, #1262)."""
        if getattr(entry, 'kept', None) is not None:
            self.log(f'  verification record on #{entry.number} refused by a limit of the GitHub '
                     'API: kept, for the publication of the outcomes of the turn')
        return entry

    def _failed_suites(self, path):
        """The failed Jest suites of the latest run in ``path`` (#1201,
        ``Workspace.failed_suites``) for its ``verification``, None when the workspace gives
        none: each without the details of the host (``redact.without_host_details``, a path
        outside the worktree included), once."""
        read = getattr(self.ws, 'failed_suites', None)
        found = read(path) if callable(read) else None
        if not found:
            return None
        redactor = getattr(self.identities, 'redactor', None)
        suites = (without_host_details(str(s), redactor) for s in found.get('suites') or [])
        return dict(found, suites=list(dict.fromkeys(suites)))

    def _test_print(self):
        """The fingerprint of what decides the outcome of a local run besides the tree (#863,
        ``localtests.environment_print``): the mode of ``local_tests``, ``test_cmd``,
        ``[tests]``, ``[prepare]``, ``test_timeout_seconds``, the whole environment the
        commands get (``Workspace.test_env``, the dispatcher's own without one), the agent user
        that runs them, whether in turn units, and the private temporary directories."""
        cfg, ws = self.cfg, self.ws
        user = getattr(ws, 'agent_user', None)
        env = getattr(ws, 'test_env', None)
        # ``[prepare] regenerable`` (#1255) names what the recovery of disk space may remove,
        # nothing the tests see: the runs before it stay reusable.
        prepare = {k: v for k, v in asdict(cfg.prepare).items() if k != 'regenerable'}
        return environment_print({
            'local_tests': cfg.local_tests, 'test_cmd': cfg.test_cmd,
            'tests': asdict(cfg.tests), 'prepare': prepare,
            'test_timeout_seconds': cfg.test_timeout_seconds,
            'env': dict(os.environ if env is None else env),
            'agent_user': getattr(user, 'name', None) if user is not None else None,
            'units': getattr(user, 'units', None) is not None,
            'private_tmp': bool(getattr(ws, 'private_tmp', False))})

    def _reuse_tests(self, where, path, attempt, command):
        """The ``verification`` that reuses an earlier run instead of running ``command`` in
        ``path`` (#863), or None when the tests must run. With ``reuse_local_tests`` on, the
        records of the issue or PR ``where`` names, and only those, are read: the latest run
        there with the tree ``path`` has now before, that command, the fingerprint of the
        environment (``_test_print``) and the version of devloop running now, when it is a clean
        ``pass`` (``localtests.reusable``), is reused. The reuse is recorded all the same, in
        the register of a fix when ``where`` names one, with ``reused`` pointing to that run and
        the same tree before and after, so that the commit after it is bound as after a run.
        A read that fails runs the tests."""
        if not self.cfg.reuse_local_tests:
            return None
        version = devloop_version()
        if version == UNKNOWN_VERSION:
            return None
        environment = self._test_print()
        try:
            tree = self.ws.tree(path)
            found = entries(self.gh.issue_comments(where[0]), self._signed)
        except (GitHubError, WorkspaceError) as exc:
            self.log(f'  earlier verifications on #{where[0]} not read, the tests run: {exc}')
            return None
        match = reusable(found, tree, command, environment, version)
        if match is None:
            return None
        comment_id, original = match
        reference = {'comment': comment_id, 'section': original.get('section'),
                     'kind': original.get('kind'), 'attempt': original.get('attempt'),
                     'at': original.get('at')}
        where_text = (f'section {reference["section"]} of comment {comment_id}'
                      if reference['section'] else f'comment {comment_id}')
        self.log(f'  local tests not run again: the same tree {tree[:12]} passed with the same '
                 f'command, environment and devloop {version} ({where_text}), reused')
        return self.ledger.verification(where[0], kind=where[1], attempt=attempt,
                                        command=command, passed=True, duration_ms=0,
                                        tree_before=tree, tree_after=tree,
                                        register=fix_register(where), environment=environment,
                                        devloop=version, reused=reference)

    def _prepare(self, path, where=None, attempt=1):
        """Run the step that prepares the worktree ``path`` (``[prepare] cmd``, #696) when it is
        due: never run in it since the worktree was created, or one of ``[prepare] inputs`` (or
        the command) changed since (``Workspace.prepare_stamp``). Nothing without a command.
        It runs as the tests run, with ``test_timeout_seconds`` and the project's cache
        (``Workspace.run_prepare``); with a ledger and ``where`` it is a ``verification`` of
        kind ``prepare`` of ``attempt``, in the register of the fix ``where`` names, if any. A
        failure or a timeout raises ``PrepareFailed``, with the end of its
        output: a critical escalation to the operator (``prepare_failed``). With ``[disk]
        guard`` the command waits for its disk space first (``_disk_room``, #1255): that wait,
        ``disk_wait_ms``, joins its measures apart from its duration (#1257), and the record
        keeps the kinds of the thresholds the run exceeded (``cost_warnings``), so that a wait
        for capacity, a slow run and a failure stay apart in the record and in the history.
        The step takes no share of the CPU (``_take_capacity``): a contention for the CPU shows
        in its ``load_before`` and ``load_max`` and in the thresholds of ``[test_cost]``."""
        prepare = self.cfg.prepare
        if not prepare.command:
            return
        stamp = self.ws.prepare_stamp(path, prepare.command, prepare.inputs)
        last = self.ws.prepared(path)
        if last == stamp:
            return
        name = Path(path).name
        self.log(f'  prepare {name}: ' + ('[prepare] inputs changed, running [prepare] cmd again'
                                          if last else 'running [prepare] cmd'))
        record = self.ledger is not None and where is not None
        before = self.ws.tree(path) if record else None
        # With [disk] guard (#1255) the step runs only with its disk space reserved; its time
        # starts after the wait.
        with self._disk_room(path) as waited:
            started = time.monotonic()
            passed, tail = self.ws.run_prepare(path, prepare.command,
                                               self.cfg.test_timeout_seconds,
                                               self.ws.prepare_cache(self.cfg.repo))
            duration = int((time.monotonic() - started) * 1000)
        measures = self._measures(path)
        if isinstance(measures, dict):
            measures = dict(measures, disk_wait_ms=int(waited * 1000))
        warned = self._test_cost(where, PREPARE, prepare.command, passed, duration, measures)
        if record:
            after = self.ws.tree(path)
            changed = self.ws.tree_changes(path, before, after) if before != after else []
            if changed:
                self.log('  the prepare step changed ' + ', '.join(changed[:10])
                         + (f' and {len(changed) - 10} more' if len(changed) > 10 else ''))
            # A section of the register of a fix; a record of its own otherwise, that of the
            # copy of a reviewer too: the register of a round holds only turns and events.
            self.ledger.verification(where[0], kind='prepare', attempt=attempt,
                                     command=prepare.command, passed=passed,
                                     duration_ms=duration, tree_before=before, tree_after=after,
                                     register=fix_register(where), changed_by_tests=changed,
                                     measures=measures, cost_warnings=sorted(warned))
        if not passed:
            self.log(f'  prepare {name}: failed')
            raise PrepareFailed(f'the step that prepares the worktree {name} ([prepare] cmd) '
                                'failed', tail)
        self.ws.mark_prepared(path, stamp)

    # Disk space of the preparations (#1255) -------------------------------------------
    @contextmanager
    def _disk_room(self, path):
        """The block of a run of ``[prepare] cmd`` in ``path`` with ``[disk] guard`` on: it
        starts once ``reserve_mib`` MiB are reserved on its filesystem with ``min_free_mib``
        MiB still free besides the reservations of the other preparations
        (``diskspace.Reservations``), and releases them at its end, whatever the outcome.
        When they are not, the regenerable directories of the worktrees blocked by a
        prerequisite are recovered first (``_reclaim``); when the space is still short the
        step waits, ``disk_retry_seconds`` at a time, in this same action: no pass, no fail,
        no attempt spent, no issue nor PR closed. The cancellation of the turns of this thread
        (``_cancel_event``) ends the wait with ``TurnCancelled``. A state of the reservations
        that cannot be read or written is a ``WorkspaceError``: the step does not run without
        its guard. Off, the block is empty. It yields the seconds of the wait, 0 without one
        (#1257)."""
        policy = self.cfg.disk
        if not policy.guard:
            yield 0
            return
        need, floor = policy.reserve_mib * DISK_MIB, policy.min_free_mib * DISK_MIB
        name = Path(path).name
        cancel = self._cancel_event()
        started, waits = time.monotonic(), 0
        while True:
            try:
                key, short = self.disk_reservations.reserve(path, need, floor)
            except OSError as exc:
                raise WorkspaceError(f'the disk space of the step that prepares {name} cannot '
                                     f'be reserved: {exc}') from exc
            if key is not None:
                break
            if self._reclaim(path, short.missing):
                continue
            waits += 1
            self.log(f'  prepare {name} waits for disk space: {short.text()}; no pass, no '
                     f'fail, no attempt spent; examined again in {self.disk_retry_seconds} s '
                     f'(wait {waits})')
            if cancel is not None:
                if cancel.wait(self.disk_retry_seconds):
                    raise TurnCancelled('the step that prepares the worktree was cancelled '
                                        'while it waited for disk space: no pass, no fail')
            else:
                time.sleep(self.disk_retry_seconds)
        waited = time.monotonic() - started
        if waits:
            self.log(f'  prepare {name} starts after {int(waited)} s of wait for disk space')
        try:
            yield waited
        finally:
            try:
                self.disk_reservations.release(key)
            except OSError as exc:
                self.log(f'  the disk reservation of {name} not released: {exc}; it ends with '
                         'this process')

    @contextmanager
    def _admission_excluded(self, number):
        """A block where no action on ``number`` runs nor starts (#1255): the exclusion of the
        admission of the continuous mode (``Workers.excluding``); with one action at a time,
        only the one running, this one. It yields False when that cannot be had: an action runs
        there, or parallel actions without that registry (``_run_parallel``)."""
        if self.workers is not None:
            with self.workers.excluding({number}) as clear:
                yield clear
        else:
            yield self.cfg.max_parallel_actions <= 1

    def _reclaimable(self, number, open_turns):
        """Whether the worktree ``issue-<number>`` may lose its regenerable directories
        (#1255): no turn of the issue open in the ledger (``open_turns``), and the issue open
        and blocked by a prerequisite, read fresh from GitHub (``_dependency_view``). Raises
        ``GitHubError`` when they cannot be read."""
        if number in open_turns:
            return False
        state = ((self.gh.issue(number) or {}).get('state') or '').upper()
        return state == 'OPEN' and bool(self._dependency_view([number])[number]['blocked_by'])

    def _open_turns(self):
        """The issues and PRs with a turn still open in the ledger, or None when they cannot be
        read (#1255)."""
        if self.ledger is None:
            return set()
        try:
            return set(self.ledger.pending())
        except LedgerError as exc:
            self.log(f'  disk space: the open turns of the ledger cannot be read: {exc}')
            return None

    def _reclaim_plan(self, current):
        """The plan of the recovery of disk space (#1255), read only: nothing is removed nor
        changed. ``[(number, name, path, [(directory, bytes)])]``, for each worktree
        ``issue-<n>`` but ``current`` and that of its action, whose issue is open and blocked
        by a prerequisite with no action running and no turn open in the ledger there
        (``_reclaimable``), with its ``[prepare] regenerable`` directories that may go
        (``Workspace.regenerable_dirs``) and what they hold (``diskspace.used_bytes``). A
        candidate whose state or whose directories cannot be read is left out; with parallel actions and no registry of them, or a ledger that
        cannot be read, the plan is empty."""
        regenerable = self.cfg.prepare.regenerable
        if not regenerable:
            return []
        if self.workers is not None:
            running = set().union(*(numbers for _, numbers in self.workers.running()))
        elif self.cfg.max_parallel_actions <= 1:
            running = set()
        else:
            self.log('  disk space: nothing recovered, the running actions cannot be told')
            return []
        own = WORKTREE.fullmatch(Path(current).name)
        if own is not None:
            running.add(int(own[2]))
        open_turns = self._open_turns()
        if open_turns is None:
            return []
        plan = []
        for name in self.ws.names():
            match = ISSUE_WORKTREE.fullmatch(name)
            path = self.ws.path(name)
            if match is None or Path(path) == Path(current) or int(match[1]) in running:
                continue
            number = int(match[1])
            try:
                if not self._reclaimable(number, open_turns):
                    continue
                dirs = [(rel, used_bytes(Path(path) / rel))
                        for rel in self.ws.regenerable_dirs(path, regenerable)]
            except (GitHubError, WorkspaceError, OSError) as exc:
                self.log(f'  disk space: {name} stays, its state cannot be read: {exc}')
                continue
            if dirs:
                plan.append((number, name, path, dirs))
        return plan

    def _reclaim(self, current, missing):
        """Recover at least ``missing`` bytes for the step that prepares ``current``, when it
        can (#1255); returns the bytes recovered. The plan (``_reclaim_plan``) is logged before
        any removal; then each of its worktrees, in turn, until enough is recovered, inside the
        exclusion of the admission (``_admission_excluded``), is checked again (the ledger, the
        issue, its directories) and loses only those of its directories that are still in the
        plan. Its step is then due again (``Workspace.remove_regenerable``), even after a
        removal that failed half way: the next turn there installs from its lock files again."""
        plan = self._reclaim_plan(current)
        if not plan:
            return 0
        self.log(f'  disk space: plan to recover {mib(missing)} MiB missing from '
                 + '; '.join(f'{name} {rel} ({mib(size)} MiB)'
                             for _, name, _, dirs in plan for rel, size in dirs))
        regenerable, freed = self.cfg.prepare.regenerable, 0
        for number, name, path, dirs in plan:
            if freed >= missing:
                break
            with self._admission_excluded(number) as clear:
                open_turns = self._open_turns() if clear else None
                try:
                    if open_turns is None or not self._reclaimable(number, open_turns):
                        self.log(f'  disk space: {name} stays, no longer in the plan')
                        continue
                    now = set(self.ws.regenerable_dirs(path, regenerable))
                except (GitHubError, WorkspaceError) as exc:
                    self.log(f'  disk space: {name} stays, its state cannot be read: {exc}')
                    continue
                for rel, size in dirs:
                    if rel not in now:
                        continue
                    try:
                        self.ws.remove_regenerable(path, rel)
                    except (OSError, WorkspaceError) as exc:
                        self.log(f'  disk space: {name} {rel} not removed: {exc}; its step '
                                 'that prepares runs again')
                        break
                    freed += size
                    self.log(f'  disk space: removed {name} {rel} ({mib(size)} MiB), issue '
                             f'#{number} blocked by a prerequisite; prepared again at its next '
                             'turn')
        return freed

    def _run_each(self, path, commands, category, where=None):
        """``(passed, tail, measures, duration_ms, warnings)`` of ``commands`` run one after the
        other in ``path``, each with its own ``test_timeout_seconds``, stopping at the first that
        fails. The cost of each command, as one run of ``category`` (``testcost.CATEGORIES``),
        goes to the history and is compared with the thresholds on its own (#761,
        ``_test_cost``); ``measures`` and ``duration_ms`` are those of all of them, for the
        ``verification`` record, and ``warnings`` the sorted kinds of the thresholds any of them
        exceeded, alerted or not (#863: such a run is never reused). Each command first takes
        its share of the CPU (#1200, ``_take_capacity``): its wait (``wait_ms``,
        ``wait_expired``) and its workers (``jobs``) join its measures, apart from its duration,
        and the ledger and the history keep the command as given, never its ``-j``."""
        parts, duration, warnings = [], 0, set()
        for command in commands:
            run, jobs, waited = self._take_capacity(path, command)
            try:
                # The time limit of the command, and its duration, start with its process,
                # after the wait for the CPU (#1200).
                started = time.monotonic()
                passed, tail = self.ws.run_tests(path, run, self.cfg.test_timeout_seconds)
                took = int((time.monotonic() - started) * 1000)
            finally:
                if waited is not None:
                    self.capacity.release()
            measured = self._measures(path)
            if isinstance(measured, dict):
                measured = dict(measured, wait_ms=int((waited.seconds if waited else 0) * 1000),
                                wait_expired=waited.expired if waited else 0, jobs=jobs)
            parts.append(measured)
            duration += took
            warnings.update(self._test_cost(where, category, command, passed, took, measured))
            if not passed:
                break
        return passed, tail, merge_measures(parts), duration, sorted(warnings)

    def _take_capacity(self, path, command):
        """``(run, jobs, waited)`` before ``command`` runs in ``path`` (#1200). The parallel
        runner of a worktree that has it (``parallel_runner``, ``runner_command``) runs as
        ``run`` with ``jobs`` workers, the CPUs this process may run on less the load measured
        now (``free_jobs``), and waits for nothing: ``waited`` None. Any other command runs as
        it is, ``jobs`` None, once it holds the ``Slot``, which the caller releases: ``waited``
        (``localtests.Waited``).

        The wait is a loop of waits, each of at most ``test_timeout_seconds``, the limit the
        action holds, from its own start (``Slot.wait``). At the end of one the verification
        stays pending, neither passed nor failed, with no record nor attempt spent, the reason,
        capacity, in the log, and this same action examines it again: the same request, in its
        place in the queue, for the same tree and attempt, waits once more. The cancellation of
        the turns of this thread (#521, ``AgentRunner.cancellable``), looked at during each wait,
        before the slot is given and again before the command starts, ends it: the request
        leaves the queue, or the slot just given passes on, the next one goes on, and
        ``TurnCancelled`` propagates, no command started, no verification recorded. Any other error leaves the queue in the same
        way. No other deadline of devloop bounds the wait: the time limit of the command starts
        with its process."""
        if parallel_runner(path, self.cfg.tests):
            count = allowed_cpus()
            load = load_per_cpu()
            jobs = free_jobs(count, load)
            run = runner_command(command, jobs)
            if run is not None:
                if count and jobs < count:
                    self.log(f'  local tests with {jobs} of {count} workers: load per CPU '
                             f'{load:.2f} at the start')
                return run, jobs, None
        limit = self.cfg.test_timeout_seconds
        cancel = self._cancel_event()
        if self.capacity.busy():
            self.log('  local tests waiting for the CPU: another local verification of this '
                     'dispatcher holds it')
        ticket = self.capacity.request()
        started, expired = time.monotonic(), 0
        cancelled = TurnCancelled('local tests cancelled while they waited for the CPU: no '
                                  'pass, no fail, no verification recorded')
        try:
            while not self.capacity.wait(ticket, limit, cancel, CANCEL_POLL_SECONDS):
                if cancel is not None and cancel.is_set():
                    raise cancelled
                expired += 1
                self.log(f'  local tests still pending after {int(time.monotonic() - started)} '
                         f's, reason capacity: no pass, no fail, no attempt spent; examined '
                         f'again in this action, in their place, wait {expired + 1} of at most '
                         f'{limit} s')
            if cancel is not None and cancel.is_set():
                # Cancelled once the slot was given, before the command starts: it passes on.
                self.capacity.release()
                raise cancelled
        except BaseException:
            self.capacity.leave(ticket)
            raise
        waited = Waited(time.monotonic() - started, expired)
        if waited.seconds >= 1:
            self.log(f'  local tests start after {int(waited.seconds)} s of wait for the CPU')
        return command, None, waited

    def _cancel_event(self):
        """The event that cancels the turns of this thread (#521, ``AgentRunner.cancel_event``),
        or None: also the wait of its local tests for the CPU (#1200)."""
        hook = getattr(self.runner, 'cancel_event', None)
        return hook() if hook is not None else None

    def _measures(self, path):
        """The measures of the latest command in ``path`` (#761, ``Workspace.measures``), None
        when the workspace gives none."""
        read = getattr(self.ws, 'measures', None)
        return read(path) if callable(read) else None

    def _test_cost(self, where, category, command, passed, duration_ms, measures):
        """Record a run of one local command in the history of the project (#761,
        ``testcost.History``); each threshold of ``[test_cost]`` it exceeds whose kind was
        neither alerted in the window nor pending becomes a pending alert to the supervisor,
        published at once (``_flush_test_cost``). Never raises, never stops the step: a history
        that cannot be written is only logged. Nothing is recorded without a history.

        Returns the kinds of the thresholds the run exceeds against the history (none of its
        earlier runs without one), whether or not their alert is due (#863): a run with any
        is never reused."""
        run = cost_run(category, command, passed, duration_ms, measures)
        found = cost_exceeded(run, self.test_cost.runs() if self.test_cost is not None else [],
                              self.cfg.test_cost, self.cfg.test_timeout_seconds)
        if self.test_cost is None:
            return list(found)
        issue = self.cfg.run.alert_issue
        try:
            due = self.test_cost.add(run, self.cfg.test_cost, self.cfg.test_timeout_seconds,
                                     where[0] if where else None)
        except OSError as exc:
            self.log(f'  the cost of the local tests is not recorded in the state_dir: '
                     f'{type(exc).__name__}')
            return list(found)
        if due:
            self.log(f'  WARNING: the cost of the local tests ({category}) is beyond '
                     f'[test_cost]: {", ".join(due)}'
                     + ('' if issue else '; no [run].alert_issue is configured: the alert is '
                                         'kept only in the state_dir (test-cost.json) and in '
                                         'this log'))
        self._flush_test_cost()
        return list(found)

    def _flush_test_cost(self):
        """Publish the pending alerts of the cost of the local tests (#761,
        ``testcost.History.pending``), each recorded alerted (``settle``) once published:
        after each run, and at each tick for those whose publication failed. Each keeps its
        key, named in its publication with the outbox (``_publish_alert``): one found
        published is only recorded; one whose outcome is uncertain is left to the outbox,
        which reconciles it, and published again only if it turns out never published; one
        that certainly failed is published again. Without ``[run].alert_issue`` there is
        nowhere to publish: the log and the history are all, and each is recorded alerted at
        once. Never raises."""
        self._flush_alerts(self.test_cost, self._test_cost_lock, 'the cost of the local tests',
                           self._test_cost_body)

    def _flush_alerts(self, store, lock, what, body):
        """Publish the pending alerts of ``store`` (``testcost.History`` for #761,
        ``quota.Alerts`` for #1093: ``pending`` and ``settle``), about ``what``, with the text
        ``body(entry)``, holding ``lock``: the rule of ``_flush_test_cost``. Never raises."""
        if store is None:
            return
        with lock:
            issue = self.cfg.run.alert_issue
            outbox = getattr(self.identities, 'outbox', None)
            try:
                pending = store.pending()
                states = outbox.alerts() if pending and outbox is not None and issue else {}
            except GitHubError as exc:
                self.log(f'  the alerts of {what} are not checked: {exc}')
                return
            for entry in pending:
                state = states.get(entry['key'])
                if issue and state is not None and state != PUBLISHED:
                    continue  # uncertain: the outbox reconciles it
                if issue and state is None:
                    try:
                        self._publish_alert(issue, body(entry), [entry['key']])
                    except Exception as exc:  # its class, never its output
                        if self._alert_uncertain(exc, [entry['key']]):
                            self.log(f'  the alert of {what} on #{issue} has an uncertain '
                                     f'outcome ({type(exc).__name__}): the outbox reconciles '
                                     'it, and no other alert is published meanwhile')
                        else:
                            self.log(f'  the alert of {what} on #{issue} could not be '
                                     f'published ({type(exc).__name__}): tried again at the '
                                     'next tick')
                        continue
                    self.log(f'  alert of {what} published on #{issue}')
                elif issue:
                    self.log(f'  alert of {what} found published on #{issue}: recorded in the '
                             'state_dir')
                try:
                    store.settle(entry['key'])
                except OSError as exc:
                    self.log(f'  the alert of {what} is not recorded in the state_dir: '
                             f'{type(exc).__name__}')
                    return

    def _watch_quota(self):
        """The alerts of the quota (ADR 0010, section 4.5, #1093), at each tick: the latest
        readings of the groups (``self.quota_state``) and the groups remembered without quota
        (``self.memory``) against ``[quota]`` (``quota.Alerts.check``); each cause whose kind
        and group was neither alerted in ``window_hours`` nor pending becomes a pending alert to
        the supervisor, published at once (``_flush_quota``), and its episode is told to the
        control plane in the mailbox (``_notify_quota``, #1097). Never raises, never stops the
        queue: a group without quota is skipped by its turns as before, and the work that can
        still run goes on. Nothing without ``self.quota_alerts``."""
        if self.quota_alerts is None:
            return
        issue = self.cfg.run.alert_issue
        try:
            readings = self.quota_state.groups() if self.quota_state is not None else {}
            failures = self.quota_state.failures() if self.quota_state is not None else {}
            exhausted = self.memory.group_entries() if self.memory is not None else []
            due = self.quota_alerts.check(readings, exhausted, self.cfg.quota, failures)
        except OSError as exc:
            self.log(f'  the alerts of the quota are not recorded in the state_dir: '
                     f'{type(exc).__name__}')
            return
        if due:
            self.log('  WARNING: the quota of the agents: ' + ', '.join(due)
                     + ('' if issue else '; no [run].alert_issue is configured: the alert is '
                                         'kept only in the state_dir (quota-alerts.json) and in '
                                         'this log'))
        self._flush_quota()
        self._notify_quota()

    def _flush_quota(self):
        """Publish the pending alerts of the quota (``quota.Alerts.pending``), as
        ``_flush_test_cost`` does those of the cost of the tests. Never raises."""
        self._flush_alerts(self.quota_alerts, self._quota_lock, 'the quota', self._quota_body)

    def _quota_body(self, entry):
        """The alert of the pending ``entry`` (``quota.Alerts.pending``): to the supervisor, on
        ``[run].alert_issue``, without the ping of the operator nor mentions. Each cause with
        its group, its window, the latest reading and the reset, where available."""
        t = TEXTS.texts(self.cfg.language)
        lines = ''.join(quota_line(detail, t) for detail in entry['due'].values())
        return publishable(dispatcher_header() + f'\n## {t("quota_title")}\n\n' + t(
            'quota_text', lines=lines, window=f'{self.cfg.quota.window_hours:g}'))

    def _notify_quota(self):
        """Tell the episodes of the quota to the control plane in the mailbox (#1097,
        ``quota.Alerts.notices``), at each tick after the alerts: from the dispatcher, so also
        with the supervisor stopped, and without ``[run].alert_issue``. An event stays due in the
        state_dir until it is recorded delivered (``quota.Alerts.delivered``) **after** it went:
        sent, without a channel, or as a line of the log with another backend (``notify.tell``).
        A failed send, or one that the interval of its key holds back, stays due and is tried
        again at the next tick; so does one that a stop interrupts before the record, never
        lost. The mailbox gives no receipt, so the delivery is at least once: every copy of an
        event carries the same ``delivery`` line (``<key>@<event>.<seq>``, distinct at each
        re-arm), and the control plane keeps one. A send whose record fails is remembered by
        this dispatcher (``_quota_sent``), which records it again without sending it again.
        Before the send the event is marked (``quota.Alerts.sending``), so that an episode whose
        activation may have gone ends with its resolution, also when the attempts after it fail
        or are held back; when the mark cannot be written the event is not sent, and tried
        again. Never raises."""
        if self.quota_alerts is None:
            return
        t = TEXTS.texts(self.cfg.language)
        with self._quota_lock:
            try:
                events = [(event, *self._quota_notice(event, t))
                          for event in self.quota_alerts.notices()]
                self._quota_sent &= {notice.delivery for _, notice, _ in events}
                for event, notice, text in events:
                    what = f'  quota notice {notice.delivery}'
                    if notice.delivery not in self._quota_sent:
                        if not self._send_quota(event, notice, text, what):
                            continue
                        self._quota_sent.add(notice.delivery)
                    try:
                        self.quota_alerts.delivered(event)
                    except OSError as exc:
                        self.log(f'{what}: sent, not recorded in the state_dir '
                                 f'({type(exc).__name__}): recorded at the next tick, without '
                                 'another send')
                        continue
                    self._quota_sent.discard(notice.delivery)
            except Exception as exc:  # only a notice: its class, never its output
                self.log(f'  the notices of the quota not told ({type(exc).__name__}): tried '
                         'again at the next tick')

    def _send_quota(self, event, notice, text, what):
        """Send the notice of ``event`` (``_notify_quota``), marked before it goes: whether it
        went (``notify.tell``). Not sent when the mark cannot be written; a send failed or held
        back puts the mark back as it was before it (``quota.Alerts.unsent``), and stays due: the
        mark of an earlier send that may have gone stays, so that the episode still ends with its
        resolution (#1097, R4-1). When the mark cannot be put back either, the log says so: the
        event stays due all the same, and its next send clears or confirms the mark."""
        try:
            earlier = self.quota_alerts.sending(event)
        except OSError as exc:
            self.log(f'{what}: not marked in the state_dir ({type(exc).__name__}): not sent, '
                     'tried again at the next tick')
            return False
        if self.notifier is None:
            self.log(f'{what}: only in the log, no notifier')
            return True
        if tell(self.notifier, text, notice, self.log, what):
            return True
        try:
            self.quota_alerts.unsent(event, earlier)
        except OSError as exc:
            # The event stays due all the same; the mark stays until the next send of it
            # clears or confirms it, and an episode that ends before then is resolved.
            self.log(f'{what}: not delivered, its mark not cleared in the state_dir '
                     f'({type(exc).__name__}): tried again at the next tick; if the episode '
                     'ends first, its resolution is told although its activation may not '
                     'have gone')
            return False
        self.log(f'{what}: not delivered, tried again at the next tick')
        return False

    def _quota_notice(self, event, t):
        """``(notice, text)`` of an event of ``quota.Alerts.notices`` (#1097): the condition is
        the kind, the episode the group and the time the episode began, ``correlation`` the
        same key for the same group in every project (``quota/<group>``); the text names the
        cause with its window, use, status, reading time and reset where available
        (``quota_line``), and the agents of this project in the group. Nothing of the account:
        the reading keeps percentages, statuses and times only (``quota.normalize_entry``). A
        ``quota_stale`` with a failed reading of the reader of agy (#1239) gives its follow-up
        as the action: a fix of the parser, by the supervisor, for a format not recognised; the
        login, the session or the timer, by the operator, otherwise. Any other ``quota_stale``
        (#1248) says the current quota unknown and asks for a new valid reading, from an
        ordinary turn or a reader of the group; when its recent turns gave none
        (``quota_missed``), the check of the telemetry of the quota."""
        detail, since = event['detail'], event['since']
        kind, _, group = event['item'].partition(':')
        part = (group if PART.fullmatch(group) and len(group) <= 28
                else 'g' + hashlib.sha256(group.encode('utf-8')).hexdigest()[:12])
        agents = ', '.join(f'`{key}`' for key in sorted(self.cfg.agents)
                           if any(quota_group_of(c) == group
                                  for c in self.cfg.agents[key].chain())) or t('quota_no_agents')
        if kind == QUOTA_EXHAUSTED:
            stopped = t('quota_stopped', group=group, agents=agents)
            itself, at = True, detail.get('until') or ''
        else:
            stopped = t('quota_running', group=group)
            at = detail.get('resets_at') or ''  # a threshold: its window resets
            itself = True if at else None
        if event['event'] == QUOTA_RESOLUTION:
            text = t('quota_notice_restored', kind=kind, group=group,
                     since=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(since)),
                     reading=quota_reading(event['restored'], t), agents=agents)
        else:
            text = t('quota_notice', line=quota_line(detail, t).lstrip('\n- '), agents=agents)
        action, actor = t('quota_action', group=group), t('quota_actor')
        if kind == QUOTA_STALE and quota_failed(detail, t):
            # A failed reading of the reader of agy (#1239): its follow-up, by its category.
            parser = detail['failed']['reason'] in QUOTA_PARSER_FIX
            action = t('quota_action_parser' if parser else 'quota_action_reader', group=group)
            actor = t('quota_actor_parser' if parser else 'quota_actor_operator')
        elif kind == QUOTA_STALE:
            # The current quota is unknown: a new valid reading, not a reset, ends it (#1248).
            action = t('quota_action_stale_missed' if quota_missed(detail)
                       else 'quota_action_stale', group=group)
        notice = Notice(condition=kind, episode=f'{part}.{int(since)}', event=event['event'],
                        urgent=False, stopped=stopped, since=since,
                        action=action, actor=actor,
                        unblocks_itself=itself, unblocks_at=at, correlation=f'quota/{part}')
        return replace(
            notice, delivery=f'{notice.key()}@{notice.event}.{event["seq"]}'), text

    def _test_cost_body(self, entry):
        """The alert of the pending ``entry`` (``testcost.History.pending``): to the
        supervisor, on ``[run].alert_issue``, without the ping of the operator nor mentions."""
        run, due, number = entry['run'], entry['due'], entry.get('number')
        t = TEXTS.texts(self.cfg.language)
        lines = ''
        for kind, detail in due.items():
            key = (f'test_cost_{kind}_{detail["source"]}' if 'source' in detail
                   else f'test_cost_{kind}')
            if 'limit' in detail:  # the limit of an OOM kill of the unit (#1174)
                key += f'_{detail["limit"]}'
            elif detail.get('host'):  # a global OOM of the host (#1233)
                key += '_host'
            lines += t(key, **detail)

        def shown(value, unit=''):
            return t('not_measured') if value is None else f'{value}{unit}'
        return publishable(dispatcher_header() + f'\n## {t("test_cost_title")}\n\n' + t(
            'test_cost_text', category=run.get('category'),
            where=t('test_cost_where', number=number) if number else '', lines=lines,
            duration=round(run['duration_ms'] / 1000, 1),
            peak=shown(run.get('peak_memory_pct'), '%'),
            coverage=run.get('coverage') or 'none',
            load_before=shown(run.get('load_before')), load_max=shown(run.get('load_max')),
            load_after=shown(run.get('load_after')),
            mem_before=shown(run.get('mem_available_before_pct'), '%'),
            mem_after=shown(run.get('mem_available_after_pct'), '%'),
            window=f'{self.cfg.test_cost.window_hours:g}'))

    def _verify(self, where, path, attempt):
        """Run the local tests (``_local_tests``); returns ``(passed, tail, entry, record)``.
        Without tests to run it passes with no ledger record: the CI decides."""
        command, record = self._local_tests(path)
        if command is None:
            self.log(f'  local tests ({record["mode"]}): none to run, the CI decides')
            return True, '', None, record
        if record['mode'] != 'full':
            self.log(f'  local tests ({record["mode"]}): {", ".join(record["modules"])}')
        return (*self._run_tests(where, path, attempt, command), record)

    def _bind_tested(self, tested, path, commit):
        """Bind the passing test to ``commit`` when the committed tree is the one tested."""
        if tested is None:
            return
        try:
            if not self.ledger.bind_commit(tested, commit, self.ws.commit_tree(path, commit)):
                changed = changed_by_tests(tested)
                self.log(f'  the tree of {commit[:12]} is not the one tested: commit not bound'
                         + (f' (the tests changed {len(changed)} files)' if changed else ''))
        except GitHubError as exc:
            self.log(f'  verification record on #{tested.number} not updated: {exc}')

    def _generated(self, path, since, commit, tested):
        """The files of ``commit`` in ``path`` after commit ``since`` to point out
        (#627, ``generated_files``): those that look generated, the binary ones, and those the
        passing test ``tested`` changed. They stay in the commit; the log names how many."""
        files = generated_files(self.ws.changed_files(path, since=since, until=commit),
                                changed_by_tests(tested),
                                self.ws.binary_files(path, since, until=commit))
        if files:
            self.log(f'  {len(files)} generated files or files changed by the tests in the '
                     'commit, pointed out')
        return files

    def _ledger_event(self, number, event, register=None, **fields):
        """An event of its own, or with ``register`` a section of that fix register (#355)."""
        if self.ledger is not None:
            self.ledger.event(number, event, register=register, **fields)

    def _fix_where(self, number, round_no):
        """The ``where`` of the turns and tests of a fix of PR ``number`` answering round
        ``round_no``: with a ledger they share one register (#355), its ``FixRegister`` last."""
        if self.ledger is None:
            return (number, 'fix')
        return (number, 'fix', self.ledger.fix_register(number, round_no))

    def _read_ci(self, head):
        """``(state, checks)`` of ``head``'s CI: with a ledger, from the same read that gives
        every check to record (``check_details``); without one, ``checks`` is None."""
        if self.ledger is None:
            return self.gh.checks(head)[0], None
        details = self.gh.check_details(head)
        return summarize_checks(details)[0], details

    def _record_ci(self, pr, head, state, details, round_no, jobs=None, voided_approval=False):
        """Record the CI of ``head`` as a ``ci_round`` event (#133), failed or passed: each
        check with its outcome, its duration in seconds (#300; None while it runs, and for a
        commit status) and, for a GitHub Actions run, its id (a commit status has none).
        ``jobs``, the summary the prompts got (``_ci_jobs``), adds ``tests``: for each job, the
        final lines of ``scripts/run-tests.py`` read from its log, or ``log: unavailable``
        when the log could not be read. Without ``jobs`` (a promotion after a review that saw
        the CI pending, a level-0 promotion) they are read now from ``details``, so that the
        event has them whatever path records it. The same checks read again for the same head
        and round are not recorded twice. The event of a review round is a section of that
        round's register (#325). ``voided_approval``: the failure joined a round that had
        approved the head, and voided that approval (#359); the event says so."""
        if self.ledger is None or details is None:
            return
        checks = [{'name': c['name'], 'outcome': c.get('conclusion') or c['bucket'],
                   'run_id': c.get('run_id'), 'duration_s': c.get('duration_s')}
                  for c in details]
        key = (head, state, round_no, checks)
        if key in pr.ci_recorded:
            return
        # A level-0 promotion has no review round.
        extra = {'round': round_no} if round_no is not None else {}
        if jobs is None:
            jobs = self._ci_jobs(details)
        tests = [dict({'name': j['name']}, **(j['tests'] if j.get('tests') else {'log': j['log']}))
                 for j in jobs or () if j.get('tests') or j.get('log')]
        if tests:
            extra['tests'] = tests
        if voided_approval:
            extra['voided_approval'] = True
        self.ledger.event(pr.number, 'ci_round', round_no=round_no, head=head, state=state,
                          **extra, checks=checks)
        pr.ci_recorded.append(key)

    def _flag_incomplete(self, snap, dry_run, busy=()):
        """Report the turns a previous tick opened and never closed, and mark them incomplete:
        no turn runs while a tick starts, since one dispatcher runs at a time, except on the
        numbers in ``busy``, those of the actions still running in continuous mode (#227):
        their turns are left alone, and checked once they end.

        It looks first where the ledger's trace (``Ledger.pending``) says a turn was opened and
        not closed, whatever labels the issue or PR has now: an issue whose PR is open or that
        was escalated, a PR in ``agent:needs-operator``. Then, in case that trace was lost, open
        devloop PRs that devloop still works on (``operator_held``), issues in
        ``agent:working`` and issues waiting for a readiness check. A number leaves the trace
        once checked.

        In the journal (#362), before reading GitHub, every turn left without an outcome on a
        traced number becomes ``uncertain``, logged with its id: it is never run again
        automatically, and with ``block_uncertain_turns`` it blocks the work until a trusted
        user reconciles it (``_reconcile_turns``). The number stays traced until its records
        on GitHub are checked. The legacy turns are linked to the issue of their work
        (``_link_legacy``).

        A turn whose close a limit of the GitHub API refused, kept with the publication of its
        commit (``_kept_closes``, #1262), is not marked: the publication closes it when it
        resumes, and its number stays traced until then, so that a publication dropped without
        writing it leaves it to a later tick."""
        if self.ledger is None:
            return
        lb = self.cfg.labels
        try:
            traced = self.ledger.pending()
        except GitHubError as exc:
            self.log(f'  trace of the open turns not readable: {exc}')
            traced = []
        journal = self.ledger.journal
        if not dry_run:
            try:
                self._link_legacy()
            except GitHubError as exc:
                self.log(f'  legacy turns not linked to their issue: {exc}')
        for number in traced:
            if number in busy:
                continue
            try:
                left = [t for t in journal.turns().values()
                        if t['number'] == number and t['outcome'] is None]
                for turn in left:
                    self.log(f'uncertain turn {turn["turn"]} on #{number}: {turn["kind"]} by '
                             f'{turn["agent"]}, started {turn["at"]}, no outcome recorded')
                if left and not dry_run:
                    journal.uncertain(number)
            except GitHubError as exc:
                self.log(f'  turns of #{number} not marked uncertain: {exc}')
        numbers = list(traced)
        numbers += [pr.number for pr in snap.prs if not operator_held(pr, lb)]
        numbers += list(snap.working_issues)
        numbers += [i['number'] for i in snap.ready_issues if 'preflight' in i]
        for number in dict.fromkeys(numbers):
            if number in busy:
                continue
            kept = self._kept_closes(number)
            try:
                for comment_id, record in open_turns(self.gh.issue_comments(number),
                                                     self._signed):
                    if comment_id in kept:
                        self.log(f'turn on #{number} left open by a limit of the GitHub API: '
                                 'its close is kept with the publication of its commit')
                        continue
                    self.log(f'incomplete turn on #{number}: {record["kind"]} by '
                             f'{record["agent"]}, started {record["started_at"]}, never closed')
                    if not dry_run:
                        self.ledger.flag_incomplete(number, comment_id, record)
                if number in traced and not dry_run and not kept:
                    self.ledger.settle(number)
            except GitHubError as exc:
                self.log(f'  turn records of #{number} not checked: {exc}')

    def _kept_closes(self, number):
        """The comments of the turn records of issue ``number`` whose close is kept with the
        push of its commit (#1262, ``Ledger.keeping``), still to write."""
        pending = self.pending_pushes.get(number)
        if pending is None or pending.pr:
            return set()
        return {write.get('comment') for write in pending.data.get('records') or ()
                if isinstance(write, dict) and write.get('comment') is not None}

    def _reconcile_turns(self, snap, dry_run):
        """Apply the ``/devloop reconcile`` commands of trusted users (#362) to the uncertain
        turns not reconciled yet, whether or not ``block_uncertain_turns`` is on. They are read
        on the issue or PR of each such turn, on the issue of its work and on that issue's open
        PRs. A command of anyone else is ignored and logged; one that does not apply is
        refused and answered once."""
        if self.ledger is None:
            return
        journal = self.ledger.journal
        try:
            waiting = journal.waiting()
        except GitHubError as exc:
            self.log(f'  journal of the turns not readable: {exc}')
            return
        numbers = []
        for turn in waiting:
            issue = turn['issue'] if turn.get('issue') is not None else self._work_issue(
                turn['number'])
            numbers += [turn['number'], issue] + [pr.number for pr in snap.prs
                                                  if pr.issue == issue]
        for number in dict.fromkeys(numbers):
            try:
                comments = self.gh.issue_comments(number)
                # A command the dispatcher already answered as malformed (#899, a
                # ``command-malformed`` record, written while no turn waited) is not answered
                # again here.
                answered = {i for _, record in self._dispatcher_records(comments,
                                                                        COMMAND_MALFORMED)
                            for i in record['comments']}
                for comment in comments:
                    if comment_ref(comment) not in answered:
                        self._reconcile_comment(number, comment, dry_run)
            except GitHubError as exc:
                self.log(f'  reconciliations on #{number} not checked: {exc}')

    def _reconcile_comment(self, number, comment, dry_run):
        """Apply the ``/devloop reconcile`` command of ``comment`` on ``number``, if any."""
        body = comment.get('body') or ''
        if comment.get('native') or carries_record(body):
            return
        command = reconcile_command(body)
        ident = comment_ref(comment)
        if command is None or not isinstance(ident, int) or isinstance(ident, bool):
            return
        journal = self.ledger.journal
        if journal.handled(ident):
            return
        login = (comment.get('author') or {}).get('login')
        if login not in self.cfg.trusted_users:
            self.log(f'  #{number}: ignored `{RECONCILE_COMMAND}` by {login}: the author is not '
                     'a trusted user')
            return
        turn, outcome, note = command
        # The answer and its reasons in the project's language (#633).
        language = self.cfg.language
        t = JOURNAL_TEXTS.texts(language)
        try:
            if turn is None:
                raise ValueError(t('reconcile_first_line'))
            if outcome is None:
                raise ValueError(t('reconcile_outcome'))
            if dry_run:
                self.log(f'[dry-run] #{number}: {login} reconciles {turn} as {outcome}')
                return
            applied = journal.reconcile(turn, outcome, by=login, comment=ident, note=note,
                                        language=language)
        except ValueError as exc:
            self.log(f'  #{number}: `{RECONCILE_COMMAND}` of comment {ident} by {login} refused: '
                     f'{exc}')
            if not dry_run:
                journal.refuse(ident, login, turn, str(exc))
                self.gh.comment(number, publishable(
                    dispatcher_header() + f'\n## {t("reconcile_title")}\n\n'
                    + t('reconcile_refused', command=RECONCILE_COMMAND, comment=ident, by=login,
                        why=exc)))
            return
        self.log(f'  #{number}: {turn} reconciled as {outcome} by {login} (comment {ident})'
                 if applied else f'  #{number}: {turn} already reconciled as {outcome}')

    def _permission_denied(self, candidate, exc, retry):
        """Log an agy turn stopped on a denied permission (``PermissionDenied``, #180) with the
        permission and its target, preceded by the command when agy reports it (#479), with how
        it reads against the prefixes of the turn's ``--settings`` (``exc.command_class``, read
        by the runner on the whole command line, before it is put on one line and cut, #836),
        or by ``command not reported by agy`` for a denied command agy does not name. Returns
        None when ``retry``, the turn being run once more; otherwise the error to escalate,
        which names the permission denied again, the model and what was denied: the command,
        or ``command not reported by agy`` (#319)."""
        target = exc.target or 'target not reported by agy'
        if exc.command:
            kind = f', {exc.command_class}' if exc.command_class else ''
            target = f'command `{exc.command}`{kind}; {target}'
        elif exc.permission == 'command':
            target = f'command not reported by agy; {target}'
        if retry:
            self.log(f'  {candidate.key}: model {candidate.model} denied the '
                     f'"{exc.permission}" permission ({target}); retrying once')
            return None
        self.log(f'  {candidate.key}: model {candidate.model} denied the '
                 f'"{exc.permission}" permission again ({target})')
        return PermissionDenied(f'{exc}; permission `{exc.permission}` denied again after one '
                                f'retry; model `{candidate.model}`; {exc.denied()}', exc.log,
                                exc.permission, exc.target, exc.command)

    def _remember_denied(self, agent, candidate, exc):
        """Record ``candidate``, denied a permission twice, as unreliable for the headless turns
        of ``agent`` for ``denied_cooldown_hours`` (#319), in the memory of unavailable models.
        Returns the text the log line adds; an agent without fallback models records nothing."""
        if self.memory is None or not agent.fallback_models:
            return ''
        until = self.memory.now() + agent.denied_cooldown_hours * 3600
        reason = f'permission `{exc.permission}` denied twice ({exc.denied()})'
        try:
            entry = self.memory.record(candidate.key, candidate.model, reason, until)
        except OSError as error:
            return f'; not remembered: {error}'
        return f'; skipped until {entry["until"]}'

    # Memory of unavailable models and quota groups (#151, #1090) -----------
    def _remembered(self, models, candidate):
        """``(record, group)`` that makes ``candidate`` skipped until it expires, or None.
        A remembered quota group (``group`` non-empty, ADR 0010, section 3.3) holds for every
        agent, even without ``fallback_models``, and also within the same action via
        ``models.exhausted_groups``. A per-model record (``group == ''``) holds only for an
        agent with ``fallback_models``. Every remembered model is skipped, the last of the
        chain too: a chain remembered whole runs no CLI."""
        group = quota_group_of(candidate)
        if group:
            if self.memory is not None:
                entry = self.memory.active_group(group)
                if entry is not None:
                    return entry, group
            if group in models.exhausted_groups:
                return models.exhausted_groups[group], group
        if self.memory is None or not models.agent.fallback_models:
            return None
        entry = self.memory.active(candidate.key, candidate.model)
        return (entry, '') if entry is not None else None

    def _remember(self, agent, candidate, exc, models=None):
        """Record ``candidate`` unavailable for ``agent``, until the reset the error announces
        (``exc.resets_at``) or ``fallback_memory_seconds`` from now. Quota exhaustion
        (``exc.kind == QUOTA``) records the model's quota group for every agent, even without
        ``fallback_models``, and marks it in ``models.exhausted_groups`` so same-group fallbacks
        are skipped in the same action too (ADR 0010, section 3.3). Single-model unavailability
        (or a model without a known or declared quota group) records only ``(key, model)`` for
        agents with ``fallback_models``. Returns the text the log line adds."""
        if getattr(exc, 'kind', None) == QUOTA:
            group = quota_group_of(candidate)
            if group:
                if self.memory is None:
                    if models is not None:
                        models.exhausted_groups[group] = {'reason': exc.reason, 'until': ''}
                    return ''
                until = exc.resets_at
                if until is None:
                    until = self.memory.now() + agent.fallback_memory_seconds
                try:
                    entry = self.memory.record_group(group, exc.reason, until)
                except OSError as error:
                    if models is not None:
                        models.exhausted_groups[group] = {'reason': exc.reason, 'until': ''}
                    return f'; quota group {group} not remembered: {error}'
                if models is not None:
                    models.exhausted_groups[group] = entry
                return f'; quota group {group} skipped until {entry["until"]}'
        if self.memory is None or not agent.fallback_models:
            return ''
        until = exc.resets_at
        if until is None:
            until = self.memory.now() + agent.fallback_memory_seconds
        try:
            entry = self.memory.record(candidate.key, candidate.model, exc.reason, until)
        except OSError as error:
            return f'; not remembered: {error}'
        return f'; skipped until {entry["until"]}'

    def _forget(self, agent, candidate):
        """Forget ``candidate`` and any expired record of its quota group once it answered.
        An unexpired quota-group record is preserved: a concurrent turn may have exhausted the
        shared quota while this turn was already running."""
        if self.memory is None:
            return
        if agent.fallback_models:
            try:
                self.memory.forget(candidate.key, candidate.model)
            except OSError as error:
                self.log(f'  {candidate.key}: model {candidate.model} not forgotten: {error}')
        group = quota_group_of(candidate)
        if group:
            try:
                self.memory.forget_group(group, only_expired=True)
            except OSError as error:
                self.log(f'  {candidate.key}: quota group {group} not forgotten: {error}')

    def _turn(self, models, mode, prompt, schema, path, label, allowed=None, where=None,
              note=None, role=None, attempt=1, instructions=None, visual=None, grade=None):
        """Run one agent turn on the first of ``models`` (``Models``) that is available, and
        return its output and the agent configuration it ran with.

        With ``visual``, ``(Reference, step)`` (#1061), each invocation gets the reference
        images of the views of the issue (``_visual_images``).

        A model whose turn fails as unavailable (``ModelUnavailable``) leaves ``models``, so the
        action never tries it again, and the next one runs with the same prompt and worktree,
        plus a note about the partial work: ``FALLBACK_NOTE[note]``, ``note`` being ``mode`` by
        default (``preflight`` for the readiness check, #148). Every
        other failure ends the turn as before, listing
        the models tried or left out if any (``ModelsUnavailable`` with ``last_failed``). A model
        that ``allowed`` refuses leaves ``models`` without running. When none is left, an agent
        without fallback models fails as before #121; one with them fails listing the models
        tried and why (``ModelsUnavailable``).

        An agy turn stopped on a permission headless mode cannot ask (``PermissionDenied``) is a
        failure of the tool (#180): the same model runs the same turn once more, in the same
        directory, with ``-retry`` in its label, and a prompt that says what was denied and which
        commands it may run (#319). After a second denial on the same model the next model of
        the chain runs, as after an unavailable one, and the denied model is remembered for
        ``denied_cooldown_hours`` (#319); on the last model it fails as any other error, naming
        the permission, the model and what was denied.

        An agy turn that ended with no result and no error (``NoOutput``, #222) leaves
        ``models`` as an unavailable model does, without being remembered: the next model runs.
        On the last model of the chain the same model runs once more, with ``-retry`` in its
        label; a second empty run fails as any other error.

        ``where``, ``(number, kind)``, is the issue or PR whose ledger records each CLI
        invocation as a turn (#133): written before the CLI starts, closed when it ends; with
        ``role`` (``FINDINGS_ONLY``, #416) the record says the turn is a findings-only review. An
        exception that is not an ``AgentError`` closes it too, ``failure``, and propagates
        (#381): a turn is never left ``open`` by an error of the dispatcher. A turn stopped
        because its result is no longer needed (``TurnCancelled``, #521) is closed
        ``cancelled`` and propagates at once: no other model of the chain runs.

        With a memory (#151), an agent with fallback models records each model found
        unavailable, and skips a remembered one until its record expires, without running it:
        it leaves ``models`` and is listed in ``models.skipped`` and on the configuration
        returned (``skipped``). When every model of the chain is remembered, no CLI runs and
        the turn fails listing each one with its reason and time (``ModelsUnavailable``). A
        model that answers is forgotten.

        Before each invocation of a CLI, the first and every retry or fallback model after an
        invocation without a result, the worktree ``path`` is prepared when it is due
        (``_prepare``, #696, recorded as of ``attempt``): with ``[prepare] cmd``, a worktree
        gets its dependencies before its first turn, whatever the step, and an invocation that
        changed one of ``[prepare] inputs`` has them repaired before the next one.

        With ``instructions`` (``BaseInstructions``, #759: a review, an advisory review, a
        conclave, a fix or a sync) each invocation finds the instruction files of the agent CLIs
        as they are in the base commit of the branch, and they are set back as the turn found
        them right after it, whatever its outcome (``_base_instructions``)."""
        failed = None
        refused = None

        @contextmanager
        def keep_refusal():
            # A later model failure can replace the turn error but the copy is still evidence
            # if any attempt could not move its configuration (GHSA-3xpr-v9h8-27jh).
            nonlocal refused
            try:
                yield
            except BaseException as exc:
                found = _worktree_refusal(exc)
                if found is not None:
                    refused = found
                elif refused is not None:
                    exc.worktree_refused = refused
                raise

        retried = {}  # the models already denied a permission in this call: their denial
        emptied = set()  # the last models of the chain already rerun after no output (#222)
        while models.left:
            candidate = models.left.pop(0)
            remembered = self._remembered(models, candidate)
            if remembered is not None:
                record, group = remembered
                until = record.get('until') or ''
                if until:
                    models.skipped.append((candidate.model, record['reason'], until))
                if group:
                    when = f'unavailable until {until}' if until else 'exhausted'
                    models.tried.append((candidate.model, f'skipped: quota group `{group}` {when} '
                                                          f'({record["reason"]})'))
                    self.log(f'  {candidate.key}: model {candidate.model} skipped: quota group '
                             f'{group} {when} ({record["reason"]})')
                else:
                    models.tried.append((candidate.model, f'skipped: unavailable until {until} '
                                                          f'({record["reason"]})'))
                    self.log(f'  {candidate.key}: model {candidate.model} skipped: unavailable '
                             f'until {until} ({record["reason"]})')
                continue
            if allowed is not None and not allowed(candidate):
                models.tried.append((candidate.model, 'not independent of the authors of the PR '
                                                      'or of the other reviewers of the round'))
                self.log(f'  {candidate.key}: model {candidate.model} skipped: not independent')
                continue
            text = prompt + FALLBACK_NOTE[note or mode] if failed else prompt
            if candidate.model in retried:  # what was denied, and what is allowed (#319)
                text += denied_retry_note(candidate, mode, retried[candidate.model])
            suffix = f'-{candidate.model}' if candidate.fallback_for else ''
            # Its own log: the first attempt's stays as it was.
            suffix += '-retry' * ((candidate.model in retried) + (candidate.model in emptied))
            # Before every invocation (#696): a previous one, without a result, may have
            # changed one of ``[prepare] inputs``.
            with keep_refusal():
                self._prepare(path, where, attempt)
                entry = self._open_turn(where, candidate, mode, label + suffix, role, grade=grade)
            try:
                with keep_refusal(), self._base_instructions(path, instructions), \
                        self._visual_images(path, visual, candidate) as (section, images):
                    output = self.runner.run(candidate, mode, text + section, schema, path,
                                             label + suffix,
                                             **({'images': images} if images else {}))
            except TurnCancelled as exc:
                # No longer needed (#521): no other model runs, and the turn is not a failure.
                self._close_turn(entry, 'cancelled', exc, candidate=candidate)
                raise
            except ModelUnavailable as exc:
                self._close_turn(entry, 'unavailable', exc, candidate=candidate)
                models.tried.append((candidate.model, f'{exc} ({exc.reason})'))
                self.log(f'  {candidate.key}: model {candidate.model} unavailable: {exc.reason}'
                         + self._remember(models.agent, candidate, exc, models))
                failed = exc
                continue
            except NoOutput as exc:
                self._close_turn(entry, 'failure', exc, candidate=candidate)
                if models.left:
                    # Not usable for this turn, maybe only for a moment: the next model runs,
                    # and nothing is remembered (#222).
                    models.tried.append((candidate.model, str(exc)))
                    self.log(f'  {candidate.key}: model {candidate.model} returned no output; '
                             f'trying {models.left[0].model}')
                    failed = exc
                    continue
                if candidate.model not in emptied:  # the last model of the chain: once more
                    emptied.add(candidate.model)
                    models.left.insert(0, candidate)
                    self.log(f'  {candidate.key}: model {candidate.model} returned no output; '
                             f'trying {candidate.model} again')
                    continue
                self.log(f'  {candidate.key}: model {candidate.model} returned no output again')
                error = AgentError(f'{exc}; no output again after one retry', exc.log)
                if not models.tried:
                    raise error from exc
                models.tried.append((candidate.model, str(error)))
                raise ModelsUnavailable(models.agent.key, models.tried, exc.log,
                                        last_failed=True) from exc
            except PermissionDenied as exc:
                self._close_turn(entry, 'failure', exc, candidate=candidate)
                error = self._permission_denied(candidate, exc,
                                                retry=candidate.model not in retried)
                if error is None:
                    retried[candidate.model] = exc
                    models.left.insert(0, candidate)
                    continue
                if models.left:
                    # Denied twice: the model ignores the commands it may run. The next model
                    # runs, as after an unavailable one, and this one is remembered (#319).
                    models.tried.append((candidate.model, str(error)))
                    self.log(f'  {candidate.key}: model {candidate.model} denied twice; trying '
                             f'{models.left[0].model}'
                             + self._remember_denied(models.agent, candidate, exc))
                    failed = error
                    continue
                if not models.tried:
                    raise error from exc
                models.tried.append((candidate.model, str(error)))
                raise ModelsUnavailable(models.agent.key, models.tried, exc.log,
                                        last_failed=True) from exc
            except AgentError as exc:
                self._close_turn(entry, 'failure', exc, candidate=candidate)
                if not models.tried:
                    raise
                # Any other failure ends the turn as before, but after models were tried or left
                # out the escalation lists them all, this one included.
                models.tried.append((candidate.model, str(exc)))
                error = ModelsUnavailable(models.agent.key, models.tried, exc.log,
                                          last_failed=True)
                error.tail, error.timed_out = exc.tail, exc.timed_out
                raise error from exc
            except Exception as exc:  # not the agent's failure: the turn is closed all the same
                self._close_turn(entry, 'failure', f'{type(exc).__name__}: {exc}',
                                 candidate=candidate)
                raise
            self._close_turn(entry, 'success', candidate=candidate)
            models.left.insert(0, candidate)  # available: later attempts of the action use it
            self._forget(models.agent, candidate)
            if candidate.fallback_for:
                self.log(f'  {candidate.key} ran on fallback model {candidate.model} '
                         f'({candidate.model_label}) instead of {candidate.fallback_for}')
            if models.skipped:
                candidate = replace(candidate, skipped=tuple(models.skipped))
            # A declaration returned as ``""`` declares nothing (#893).
            return without_blank_declarations(schema, output), candidate
        if failed is not None and not models.agent.fallback_models:
            raise failed  # an agent without fallback models: as before #121
        error = ModelsUnavailable(models.agent.key, models.tried, getattr(failed, 'log', None))
        if refused is not None:
            error.worktree_refused = refused
        raise error

    @contextmanager
    def _visual_images(self, path, visual, candidate):
        """Around one invocation of ``candidate`` in the worktree ``path`` with ``visual``,
        ``(Reference, step)`` (#1061): ``(section, images)``, the section of its prompt and the
        images to attach. The images are written in ``visual.TURN_DIR`` of the worktree before
        it and removed after it, whatever its outcome, before anything is tested or committed;
        not after a turn whose unit is not proven closed (``TurnNotClosed``): the worktree stays
        as it is. A CLI that takes no images (``visual.IMAGE_INPUT``) gets neither, with a line
        in the log, and runs as without the reference. ``('', ())`` without ``visual``. For a
        review (``visualci.REVIEW``, #1062) ``visual`` is ``(Comparison, step)``: each reference
        is written beside the screenshot of the head, and attached before it."""
        if visual is None:
            yield '', ()
            return
        reference, step = visual
        how = IMAGE_INPUT.get(candidate.kind)
        if how is None:
            what = 'comparison' if step == VISUAL_REVIEW else 'reference'
            self.log(f'  {candidate.key}: the visual {what} is skipped: the CLI '
                     f'{candidate.kind} takes no images; the turn runs without it')
            yield '', ()
            return
        # A reviewer (#1062) gets each reference with the screenshot of the head beside it.
        if step == VISUAL_REVIEW:
            pairs = materialize_comparison(reference, path)
            section = comparison_section(how, reference, pairs)
            paths = [p for pair in pairs for p in pair]
        else:
            paths = materialize(reference, path)
            section = prompt_section(how, reference, paths, step)
        unclosed = False
        try:
            yield (section,
                   tuple(str(Path(path) / p) for p in paths) if how == ATTACH else ())
        except TurnNotClosed:
            unclosed = True
            raise
        finally:
            if not unclosed:
                clear(path)

    @contextmanager
    def _base_instructions(self, path, instructions):
        """Around one invocation of a CLI in ``path`` with ``instructions``
        (``BaseInstructions``, #759): the instruction files of the agent CLIs, at any depth, as
        they are in the base commit of the branch before it, so that a PR does not instruct the
        turns that judge, fix or sync it; after it, whatever its outcome, the ones it changed
        are added to ``instructions.changed`` and all of them are set back as the first
        invocation found them in the index (``instructions.saved``), before anything is tested,
        committed or pushed. Nothing without ``instructions``. Nothing after a turn whose unit is
        not proven closed (``TurnNotClosed``, ADR 0011, 1.3): its processes may still write, and
        the worktree stays as it is, neither its commits recomposed nor its files set back."""
        if instructions is None:
            yield
            return
        if instructions.saved is None:
            instructions.saved = self.ws.saved_instructions(path)
        state = self.ws.base_instructions(path, instructions.head, instructions.saved)
        unclosed = False
        try:
            yield
        except TurnNotClosed:
            unclosed = True
            raise
        finally:
            for name in () if unclosed else self.ws.head_instructions(path, state):
                if name not in instructions.changed:
                    instructions.changed.append(name)

    def _mapped_docs(self, path):
        """``{document: [paths]}`` of ``[docs] map`` for the diff of the worktree ``path``
        (#203): the same diff as the local tests (``worktree_changes``, #169), read now. A
        document missing from that worktree is left out (``_missing_docs``, #210)."""
        if not self.cfg.docs.entries:
            return {}
        found = self.cfg.docs.documents(self.ws.worktree_changes(path))
        missing = self._missing_docs(path, found)
        return {d: paths for d, paths in found.items() if d not in missing}

    def _mapped_entries(self, path):
        """The entries of ``[docs] map`` for the first implement prompt, without the documents
        missing from the worktree ``path`` (#210), and without the keys left with none."""
        entries = self.cfg.docs.entries
        missing = self._missing_docs(path, [d for _, documents in entries for d in documents])
        kept = ((key, tuple(d for d in documents if d not in missing))
                for key, documents in entries)
        return tuple((key, documents) for key, documents in kept if documents)

    def _missing_docs(self, path, documents):
        """The ``documents`` of ``[docs] map`` that are not a regular file of the worktree
        ``path``, one log line each (#210): the configuration only checks the map's shape, so a
        prompt omits them instead of failing."""
        missing = set(self.ws.missing_files(path, sorted(set(documents)))) if documents else set()
        for document in sorted(missing):
            self.log(f'  docs.map: {document} is not a file of the worktree; omitted from the '
                     'prompt')
        return missing

    def _write_turn(self, agent, prompt, schema, path, label, where=None, base_check=False,
                    instructions=False, visual=None, grade=None):
        """Run a writing agent, then the local tests (``_verify``); retry with the failures.
        With ``base_check`` (an implementation or a fix, #459) a failure whose failed tests all
        fail on the base commit of the branch too is not retried: the reason to escalate is then
        a ``BaseBroken`` (``dispatch_base``), and the step waits for the base branch to advance;
        a ``HostTests`` when they pass in the CI of that commit (#497), escalated to the operator.
        Neither holds when the failed tests pass once run again alone on the branch (#598,
        ``_retry_alone``): then the turn succeeds, with the record of that retry as the passing
        test.
        ``prompt`` is the text, or a function of the attempt (0 first) that renders it, so that
        each attempt gets what its worktree holds then (#203).
        Returns the output, ``None`` on success or a reason to escalate, the agent configuration
        of the last turn (``_turn``), the ledger record of the passing test, to bind to the
        commit that follows (None without a ledger or without a passing test), and the mode and
        modules of the local tests of the last attempt (None when no test was due: a blocked
        turn, or an implementation without changes). A model found
        unavailable is not tried again in later attempts.

        An implementation or a fix (``KEEPS_WORK``) whose turn times out with uncommitted work
        saves it as evidence (``_keep_timed_out``), never committed, for the escalation and the
        retry of the same step (#374): that retry, before its first turn, applies it to its new
        worktree, or passes it in the prompt (``_resume_kept``).

        With ``instructions`` (a fix or a sync, #759) every invocation finds the instruction
        files of the agent CLIs of the base commit of the branch, and after it they are set back
        as the step found them, in the head it started from or in the merge in progress
        (``_base_instructions``), before the local tests and any commit; the commits an agent
        made that touch them are taken back, their changes left for the commit of the
        dispatcher. A turn that changed one of them, wrote a new one or removed one, did what a
        fix or a sync may not do: its reason to escalate is then an ``InstructionsChanged``,
        after a blocked agent, and nothing of the turn is pushed.

        With ``visual``, ``(Reference, step)`` (an implementation or a fix, #1061), every
        invocation gets the reference images of the views of the issue (``_visual_images``)."""
        models = Models(agent)
        failures = ''
        keep = schema in KEEPS_WORK
        start = self.ws.head(path) if keep or instructions else None
        # The base of the head the step started from, not of a commit an agent may have made
        # in between.
        own = BaseInstructions(start) if instructions else None
        resumed = self._resume_kept(path, label) if keep else ''
        for attempt in range(1 + self.cfg.implement_test_retries):
            text = (prompt(attempt) if callable(prompt) else prompt) + resumed + failures
            # The worktree is prepared before each invocation of the attempt (#696, ``_turn``):
            # before the first, and again when an earlier one changed ``[prepare] inputs``.
            try:
                result, used = self._turn(models, 'write', text, schema, path,
                                          f'{label}-{attempt + 1}', where=where,
                                          attempt=attempt + 1, instructions=own,
                                          **({'visual': visual} if visual else {}),
                                          grade=grade)
            except AgentError as exc:
                if keep and exc.timed_out:
                    self._keep_timed_out(exc, path, start, label)
                raise
            if result['status'] == 'blocked':
                if background_unfinished(result.get('blocked_reason')):
                    # The turn ended before its own background work (#219): a failure of the
                    # tool, retryable, not a block of the change.
                    raise AgentError(f'{used.key} stopped while background work was still '
                                     f'running: {result["blocked_reason"].strip()}')
                return result, None, used, None, None
            if own is not None and own.changed:
                listed = ', '.join(f'`{name}`' for name in own.changed[:MAX_KEPT_LISTED])
                self.log(f'  the turn changed instruction files of the agent CLIs, set back as in '
                         f'the head: {", ".join(own.changed)}')
                return (result, InstructionsChanged((TEXTS.texts(self.cfg.language)(
                    'instructions_changed', files=listed), '')), used, None, None)
            if schema == 'implement' and not self.ws.has_changes(path):
                return result, ('Implementazione senza modifiche ai file.', ''), used, None, None
            # A merge in progress (a sync): the agent's resolution enters the index before the
            # local tests (#662), so that a file it deleted and the tests create again stays
            # out of the commit when ``.gitignore`` excludes it.
            left = self.ws.stage_merge(path)
            if left:
                return (result, (TEXTS.texts(self.cfg.language)(
                    'merge_unmerged', files=', '.join(f'`{f}`' for f in left)), ''),
                        used, None, None)
            passed, tail, tested, local = self._verify(where, path, attempt + 1)
            if passed:
                return result, None, used, tested, local
            broken = (self._base_broken(path, tail, where, attempt + 1) if base_check
                      else None)
            if broken is not None:
                # Before the failure of the host or of the base, its tests once again alone
                # (#598): when they pass they are unstable under load, and the step goes on as
                # after passing tests. A base_broken retried here is a host_tests that its wait
                # may escalate later, when the CI of the base turns green (``_do_host_tests``).
                passed, tested = self._retry_alone(where, path, attempt + 1, broken)
                if passed:
                    return result, None, used, tested, local
            if broken is not None:
                return result, broken, used, None, local
            failures += ('\n\n## Test failures after your previous attempt\n\nThe test command '
                         f'failed. Fix the cause, then finish again.\n\n```text\n{tail}\n```\n')
        return (result, (TEXTS.texts(self.cfg.language)('tests_failed'), tail),
                used, None, local)

    def _keep_timed_out(self, exc, path, start, label):
        """Save what the timed-out turn ``exc`` of step ``label`` left uncommitted in ``path``
        beyond commit ``start`` (#374), as ``kept_work_file(label)`` in the logs, and record it
        on ``exc`` (``kept_work``: file and stats) for the escalation. Nothing is committed. A
        failure to save is logged and leaves the escalation as it was."""
        file = kept_work_file(label)
        try:
            kept = self.ws.keep_work(path, start, file)
        except (WorkspaceError, OSError, UnicodeError) as error:
            self.log(f'  uncommitted work of the timed-out turn not saved: {error}')
            return
        if kept is None:
            return
        exc.kept_work = {'file': file, 'stats': kept[1]}
        self.log(f'  uncommitted work of the timed-out turn saved as {file}, not committed')

    def _resume_kept(self, path, label):
        """The prompt note of the retry of step ``label`` (#374), '' when its previous turn left
        no saved work. The saved patch is taken once (``take_work``), as bytes, and applied as
        it is to the new worktree ``path``; when it does not apply, the note carries it as
        text."""
        try:
            patch = self.ws.take_work(kept_work_file(label))
        except (OSError, UnicodeError) as error:
            self.log(f'  work saved by the timed-out turn not read: {error}')
            return ''
        if not patch:
            return ''
        try:
            applied, error = self.ws.apply_work(path, patch)
        except WorkspaceError as exc:
            applied, error = False, str(exc)
        try:
            stats = self.ws.patch_stats(path, patch)
        except WorkspaceError:
            stats = []
        self.log(f'  work saved by the timed-out turn {"reapplied" if applied else "not applied"}'
                 f' ({len(stats)} files)' + ('' if applied else f': {error}'))
        return kept_work_note(self.cfg.agent_timeout_seconds, stats, applied, error, patch)

    def _commit_message(self, agent, message, issue):
        message = message.strip() + f'\n\nRefs #{issue}\n'
        if agent.commit_trailer:
            message += f'\n{agent.commit_trailer}\n'
        return message

    def _blocked(self, number, agent, reason, remove, on_pr, step=None, head=None,
                 conclave=None, operator_step=''):
        """An agent that stopped as ``blocked`` in ``step``, which started from commit
        ``head``: its notice, written with its identity, then ``agent:needs-operator``. The
        marker records the agent, the step, the commit and the reason, the block a conclave
        (#141) works on, and in ``conclave`` the comment of the conclave decision whose
        resolution the step had (#142): such a block convenes no other conclave. After the
        reason, the notice shows the actions of the operator the agent declared
        (``operator_step``, #762), if any."""
        author = self._as(agent.key, PR_COMMENT if on_pr else ISSUE_COMMENT)
        payload = {'event': 'blocked', 'class': 'blocked', 'critical': True, 'to': 'operator',
                   'agent': agent.key, 'reason': reason.strip()}
        if step:
            payload.update(step=step, head=head)
        if conclave is not None:
            payload['conclave'] = conclave
        language = self.cfg.language
        declared = render_protected((operator_step or '').strip(), language)
        # A block asks the operator to decide: the notice mentions them (#593).
        author.comment(number, self._for_operator(publishable(
            self.runner.header(agent) + f'\n## {TEXTS.texts(language)("blocked_title")}\n\n'
            + reason.strip() + '\n\n' + (declared + '\n\n' if declared else '')
            + resume_text(language), 'notice', payload)))
        self.gh.edit_labels(number, add=[self.cfg.labels.needs_operator], remove=remove)

    def _protected_changes(self, path, since=None, until='HEAD'):
        """Changed files under ``protected_paths``, which devloop never pushes, and those of the
        configuration of the agent CLIs (``CLI_CONFIG``: the first component of the path, of any
        type, a link too), whatever ``protected_paths`` says (advisory GHSA-3xpr-v9h8-27jh):
        in the difference of the trees of ``since`` and of the commit ``until`` that a push
        sends (``Workspace.changed_files``)."""
        return [f for f in self.ws.changed_files(path, since, until)
                if f.split('/', 1)[0] in CLI_CONFIG
                or any(f.startswith(prefix) for prefix in self.cfg.protected_paths)]

    def _escalate_protected(self, number, files, remove, operator_step=''):
        """The change is not published for ``protected_paths``: to the operator, with the paths
        it touches and the actions of the operator the implementer declared (``operator_step``,
        #762), if any."""
        listed = '\n'.join(f'- `{f}`' for f in files[:20])
        language = self.cfg.language
        declared = render_protected((operator_step or '').strip(), language)
        self._escalate(number, TEXTS.texts(language)('protected') + '\n\n' + listed
                       + ('\n\n' + declared if declared else ''),
                       remove=remove, cls='protected_paths')

    # Review policy -----------------------------------------------------------
    def _profile(self, key, mode, used=None, grade=None):
        """The identity and tuple agent ``key`` acts with now in ``mode`` (``write`` or
        ``review``), as markers record them. ``used``: the configuration a turn actually ran
        with, on a fallback model (#121), instead of the configured one. ``grade``: the work
        grade it acts at (ADR 0010, Q10-6), when ``used`` is not given: the profile of that grade
        of its scale (``_graded``)."""
        return agent_profile(used or self._graded(key, grade), self._app_login(key), mode)

    def _graded(self, key, grade):
        """The configuration agent ``key`` works with at the work grade ``grade`` (ADR 0010,
        sections 5.1, 5.2, D-F, Q10-6): the model, effort and fallbacks of that grade of its
        scale, the configured ones at ``normal``, without a grade (None) and without a scale."""
        return self.cfg.agent(key).at_grade(grade)

    def _authors(self, pr):
        """The profiles of who wrote code on the PR, or may write it next, or None when a
        record does not say who wrote the code: the implementer, every fixer and every
        agent that resolved conflicts in a sync, as their markers record them, every
        implementer a change of the implementer replaced (ADR 0012, P12-6), as the record of
        the change keeps it, and the agent configured now under the key of the implementer in
        effect, which runs fixes and syncs, with each of its models (#121), at every grade of its
        scale (ADR 0010, D-A, Q10-6): the grade of the next fix is known only then."""
        authors = [profile_of(pr.meta), *map(profile_of, pr.fixes + pr.syncs),
                   *replaced_profiles(pr.implementer_records)]
        if None in authors:
            return None
        implementer = pr_implementer(pr.meta, pr.implementer_records)
        if implementer in self.cfg.agents:
            authors += [self._profile(implementer, 'write', used)
                        for used in self.cfg.agent(implementer).every_model()]
        return authors

    def _approvals_match(self, pr, records, current, paths, step='promotion'):
        """The base checks the approvals ``records`` rely on (``[]`` when none was needed) when
        every reviewer ``current`` requires approved with a receipt that matches it, an earlier
        base admitted only if the base branch left the PR's files alone since (#160).
        Otherwise None, after recording why (``stale``) and sending the PR back to review for
        a new review of the same head. ``step``: the promotion, or the merge (#172)."""
        lb = self.cfg.labels
        changed = [k for k in BINDING
                   if any(k in differences(receipt_of(r), current) for r in records)]
        # An approval given on an earlier base holds only if no commit of the base branch since
        # then reached the PR's files (#160).
        bases = self._base_checks(records, current, paths) if changed == ['base'] else []
        if bases and all(c['outcome'] == 'disjoint' for c in bases):
            changed = []
        # A needs_operator for the trust policy without findings of its own approves the head
        # (#434): the merge that follows is the operator's (``trust_policy_parts``).
        approved = {owner_of(r) for r in records if flow_verdict(r) == 'approve'}
        missing = [key for key in current['reviewers'] if key not in approved]
        branch, language = self.cfg.base_branch, self.cfg.language
        t = TEXTS.texts(language)
        if changed or missing:
            what = (t('stale_no_receipt') if any(receipt_of(r) is None for r in records)
                    else t('stale_changed', fields=', '.join(t(f'field_{k}') for k in changed))
                    if changed
                    else t('stale_missing', keys=', '.join(f'`{k}`' for k in missing)))
            detail = (t('stale_bases', branch=branch)
                      + _describe_bases(bases, branch, language)) if bases else ''
            payload = {'event': 'stale', 'receipt': current, 'bases': bases or []}
            # The new review of this same head does not count against the limit when only
            # the base revoked the approval (#252); any other revocation opens a round as usual.
            rounds = t('stale_round_free'
                       if records and base_revocation(payload, records[0]['head_sha'])
                       else 'stale_round')
            step = 'merge' if step == 'merge' else 'promotion'
            self._policy_comment(
                pr, t(f'stale_title_{step}'), t(f'stale_text_{step}', what=what) + rounds
                + detail, current, 'stale', bases)
            self.gh.edit_labels(pr.number, add=[lb.review],
                                remove=[lb.changes, lb.ready_to_merge, *self._released(pr)])
            # A receipt of an earlier promotion no longer holds (#135).
            self._supersede_receipts(pr.number, self._merge_texts()('supersede_stale'))
            return None
        return bases

    def _ci_closes(self, pr, head, findings):
        """Whether the CI of ``head`` may still close ``findings`` (#334): all of them are CI
        findings and that CI, read now, is still running, has not appeared yet within the wait
        of a just pushed head (#263), or has passed since the snapshot, while the review ran:
        the next tick records its closures. A CI already concluded without passing closes
        nothing, and neither does any other owner's finding."""
        if not findings or any(f['owner'] != CI for f in findings):
            return False
        state = self._read_ci(head)[0]
        return state in ('pending', 'pass') or (state == 'none' and bool(pr.ci_wait))

    def _apply_round(self, pr, records, announce, reviews, tested=False):
        """Apply a complete round, ``records`` (one per reviewer). ``reviews``: every review of
        the PR up to the round included. Every finding still open counts here, whoever owns
        it: an approval does not close another owner's finding. Only CI findings, with the CI
        of the approved head still running or passed since the snapshot, wait for that CI
        instead (#334). ``tested``: the
        full suite passed locally on the head after a review that did not know its CI
        (#271)."""
        lb = self.cfg.labels
        transient = [lb.review, lb.changes, lb.ready_to_merge]
        verdict = round_verdict(records)
        if verdict != 'approve' and lb.ready_to_merge in pr.labels:
            # A CI round on a ready PR (#248) voids the receipt of its promotion (#135).
            self._supersede_receipts(pr.number, self._merge_texts()(
                'supersede_round', round=records[0]['round'], head=records[0]['head_sha'][:12]))
        if verdict == 'approve':
            left = open_findings(reviews, pr.closures)
            if left and self._ci_closes(pr, records[0]['head_sha'], left):
                # Only CI findings, and the CI of the approved head still running or passed
                # during the review (#334): the approval stays recorded and waits in review.
                # Passed, the CI closes them and the approval is applied without a new review;
                # failed, a new CI round opens.
                self.log(f'  not promoted: CI findings wait for the CI of '
                         f'{records[0]["head_sha"][:12]}')
            elif left:
                # Owners outside the round (CI, an earlier reviewer): no agent closes them.
                self._escalate(pr.number, _open_findings_reason(left, self.cfg.language),
                               remove=transient, cls='open_findings')
            elif self._approval_current(pr, records[0],
                                        blind=not tested and ci_unknown(records)):
                self._promote(pr, records, reviews)
        elif verdict == 'needs_operator':
            # The reviewer's record asks for the decision; this one classifies it (#182) and
            # says how to resume (#899). A verdict applied again, on a PR back in agent:review
            # on the same head without a request for a new review, says so too: without it the
            # PR would go back to the operator in silence.
            t = TEXTS.texts(self.cfg.language)
            head = records[0]['head_sha'][:12]
            reason = (t('reviewer_decision') if announce
                      else t('reviewer_decision_again', head=head))
            self.gh.comment(pr.number, self._for_operator(render_escalation(
                reason + '\n\n' + t('reviewer_decision_resume', head=head),
                cls='reviewer_decision', language=self.cfg.language)))
            self.gh.edit_labels(pr.number, add=[lb.needs_operator], remove=transient)
        elif verdict == UNPROVEN:
            # #481: a reviewer's request for changes had no evidence. Nothing to fix, and no
            # explicit approval for the quorum: the PR stays in review, and the next tick plans
            # a new review of the head, or the round limit.
            self.log(f'  not promoted: round {records[0]["round"]} has no explicit approval of '
                     'every reviewer (unproven)')
            self.gh.edit_labels(pr.number, add=[lb.review],
                                remove=[lb.changes, lb.ready_to_merge, *self._released(pr)])
        elif (counted_rounds(reviews, **waiver(self.cfg, pr.fixes, pr.closures))
              >= self.cfg.max_review_rounds + pr.granted_rounds):
            limit = self.cfg.max_review_rounds + pr.granted_rounds
            # The next round may be the supervisor's to grant (#405); else the operator's.
            route, why = self._round_grant(pr, reviews) if announce else (None, '')
            reason = round_limit_reason(
                TEXTS.texts(self.cfg.language)('round_limit_open', limit=limit), reviews,
                pr.fixes, pr.syncs, limit, pr.granted_rounds, grantable=route is not None,
                trusted=self.cfg.trusted_users, cap=self.cfg.max_requested_fix_rounds,
                closures=pr.closures, language=self.cfg.language)
            if route is not None:
                self._escalate(pr.number, reason, remove=transient, cls=ROUND_GRANTABLE,
                               supervised=route)
                return
            if announce:
                if why:
                    reason += '\n\n' + SUPERVISION_TEXTS.texts(self.cfg.language)('why_round',
                                                                                  why=why)
                # The head and the label to resume, for a trusted user's grant-round (#553).
                self.gh.comment(pr.number, self._for_operator(render_escalation(
                    reason, cls='round_limit',
                    extra={'head': pr.head_sha, 'resume': self._round_resume(pr)},
                    language=self.cfg.language)))
            self.gh.edit_labels(pr.number, add=[lb.needs_operator], remove=transient)
        else:
            # A CI failure on a ready PR (#248): the dispatcher's own operator label goes too.
            self.gh.edit_labels(pr.number, add=[lb.changes],
                                remove=[lb.review, lb.ready_to_merge, *self._released(pr)])

    # Actions -------------------------------------------------------------
    def _do_operator_merge(self, pr):
        """Tell that the merge of a ready PR is the operator's (#248), with one comment per
        head: an ``operator_merge`` notice that says why, then ``agent:needs-operator``. A head
        promoted again, after its readiness decayed (its CI ran again, for example), edits the
        notice it already has, with the current promotion and count of ``labeled`` events,
        instead of writing a second one. The PR is read again first: a head, a state or labels
        changed since the snapshot leave it to the next tick, and so does a merge mode that now
        lets devloop merge it. Notice first: a label that cannot be added fails the step, which
        escalates the PR."""
        lb = self.cfg.labels
        fresh = self.gh.pr_state(pr.number)
        labels = label_names(fresh.get('labels') or [])
        if fresh.get('state') != 'OPEN' or (fresh.get('headRefOid') or '') != pr.head_sha:
            self.log('  head or state changed since the snapshot; next tick')
            return
        if lb.ready_to_merge not in labels or operator_blocked(labels, lb):
            self.log('  labels changed: ' + ', '.join(sorted(labels)))
            return
        reservations = self._merge_reservations(pr)
        reasons = self._operator_merge_reasons(pr, reservations=reservations)
        if not reasons:
            return
        labeled = len(self._operator_labelers(pr.number))
        body = self._for_operator(render_operator_merge(pr.head_sha, labeled, pr.promotions,
                                                        reasons, lb.needs_operator,
                                                        self.cfg.language))
        if pr.operator_notice is None:
            self.gh.comment(pr.number, body)
        else:
            self.gh.edit_comment(pr.operator_notice, body)
            self.log(f'  promoted again: updated the notice of {pr.head_sha[:12]}')
        if reservations:
            self._record_merge_reserved(pr, pr.head_sha, pr.promotions, reservations,
                                        step='operator_merge')
        self.gh.edit_labels(pr.number, add=[lb.needs_operator])
        self.log(f'  the merge of {pr.head_sha[:12]} is the operator\'s')

    def _do_operator_release(self, pr):
        """Remove the dispatcher's own ``agent:needs-operator`` of an operator merge (#673) from
        a ready PR when, recomputed on the current configuration (``_operator_merge_reasons``),
        no reason is left: the merge passes to devloop, the normal one of a later tick, whose
        directives are checked again (``_do_merge``). The PR and its thread are read again
        first: a head or a state changed since the snapshot leave it to the next tick, and a
        label that is no longer the dispatcher's (an escalation, an agent, a person) or a reason
        that is left keep the label. The notice that label belongs to is edited, not written
        again: it says that the merge passed to devloop, and why, and its record carries
        ``released``. Notice first: a label that cannot be removed fails the step, which
        escalates the PR."""
        lb = self.cfg.labels
        fresh = self.gh.pr_state(pr.number)
        if fresh.get('state') != 'OPEN' or (fresh.get('headRefOid') or '') != pr.head_sha:
            self.log('  head or state changed since the snapshot; next tick')
            return
        comments = self._pr_thread(pr.number)
        pr = self._fresh_pr(pr, label_names(fresh.get('labels') or []), fresh, comments)
        if lb.ready_to_merge not in pr.labels or not pr.operator_owned:
            self.log(f'  {lb.needs_operator} is no longer the dispatcher\'s own of an operator '
                     'merge: it stays')
            return
        if self._operator_merge_reasons(
                pr, reservations=self._merge_reservations(pr, thread=comments)):
            self.log(f'  the merge of {pr.head_sha[:12]} stays the operator\'s')
            return
        mode = self._merge_mode(pr)
        notice = next((c for c in comments if c.get('id') == pr.operator_current), None)
        record = read_marker((notice or {}).get('body') or '', 'notice')
        if mode not in MERGING or record is None:
            self.log('  merge mode or notice not verifiable; next tick')
            return
        self.gh.edit_comment(notice['id'], render_operator_release(
            notice['body'], record, mode, lb.needs_operator, self.cfg.language))
        self.gh.edit_labels(pr.number, remove=[lb.needs_operator])
        self.log(f'  merge mode {mode}: no reason is left to leave the merge of '
                 f'{pr.head_sha[:12]} to the operator; {lb.needs_operator} removed, the merge '
                 'passes to devloop')

    def _operator_merge_reasons(self, pr, reservations=_UNSET):
        """Why devloop does not merge the ready ``pr`` (#248), as Markdown lines: ``[merge]``
        off, a level ``off`` in ``[merge.levels]``, the operator-only paths its diff touches,
        the trust policy its reviewers say it touches (#434), with the parts they name, the
        actions of the operator it declares and no one confirmed yet (#762), or an explicit
        operator merge reservation from an authorized source (#1112).
        ``''`` (logged) when the head moved or devloop may merge it."""
        merge, t = self.cfg.merge, TEXTS.texts(self.cfg.language)
        trust = _trust_policy_lines(t, trust_policy_parts(pr.reviews))
        if reservations is _UNSET:
            reservations = self._merge_reservations(pr)
        trust.extend(merge_reserve_lines(reservations, self.cfg.language))
        if pr.operator_step_pending:
            # The declaration in force, and where it comes from (#875): that of the latest fix
            # that carries one, not the description's.
            fix = operator_step_origin(pr.meta, pr.fixes)
            source = (t('operator_step_from_pr') if fix is None else
                      t('operator_step_from_fix', round=fix.get('round'),
                        head=str(fix.get('head_sha') or '')[:12]))
            step = '\n'.join('  ' + line for line in
                             quoted_operator_step(pr.operator_step_pending).splitlines())
            trust.append(t('operator_step_pending', command=OPERATOR_STEP_DONE, source=source,
                           step=step))
        if not merge.enabled():
            return '\n'.join([*trust, t('merge_off')])
        receipt, paths = self._current_receipt(pr)
        if receipt is None:
            return ''
        lines = list(trust)
        reserved = sorted(p for p in paths if merge.operator_only(p))
        if reserved:
            shown = ', '.join(f'`{p}`' for p in reserved[:MAX_LISTED_PATHS])
            more = (t('reserved_more', more=len(reserved) - MAX_LISTED_PATHS)
                    if len(reserved) > MAX_LISTED_PATHS else '')
            lines.append(t('reserved_paths', shown=shown, more=more))
        level = receipt['level']
        if any(lvl == level and mode == 'off' for lvl, mode in merge.levels):
            lines.append(t('level_off', level=level))
        unblocked = self._human_merge(pr)
        if unblocked is not None:
            lines.append(t('conclave_unblocked', comment=unblocked))
        if not lines:
            self.log(f'  merge mode {merge.mode_for(level, paths)}: devloop may merge this PR')
        return '\n'.join(lines)

    def _do_stale(self, number):
        """An issue in ``agent:working`` without an open devloop PR: an interrupted
        implementation, to the operator; unless the publication of its turn, stopped by a limit
        of the GitHub API, resumes (``_resume_limited``, #1262)."""
        lb = self.cfg.labels
        if self._resume_limited(number):
            return
        self._escalate(number, TEXTS.texts(self.cfg.language)('interrupted'),
                       remove=[lb.working], cls='interrupted')

    def _do_settle(self, number):
        self.gh.edit_labels(number, remove=[self.cfg.labels.working])

    def _do_reconcile(self, pr):
        self.gh.edit_labels(pr.number, add=[self.cfg.labels.review],
                            remove=[self.cfg.labels.changes])

    def _do_findings(self, pr):
        """Record the closures of open findings: those trusted users asked for, and the CI
        findings once CI passes on the PR's current head."""
        t = TEXTS.texts(self.cfg.language)
        closed = list(pr.commands)
        ci = [f for f in open_findings(pr.reviews, pr.closures) if f['owner'] == CI]
        if ci and pr.checks == 'pass':
            if self.gh.pr_head(pr.number) != pr.head_sha:
                self.log('  head moved since the snapshot; CI findings stay open')
            else:
                closed += [{'key': f['key'], 'status': 'resolved', 'by': CI,
                            'author': self._app_login(DISPATCHER) or 'devloop dispatcher',
                            'reason': t('ci_green', head=pr.head_sha[:12]),
                            'head_sha': pr.head_sha} for f in ci]
        if not closed:
            return
        # The supervisor's withdrawals of integrity findings (#820) carry their verified
        # citation; ``_publish_closures`` renders them as the reviewers'.
        self._publish_closures(pr, closed)
        pr.commands = []

    def _findings_texts(self):
        """The texts of the dispatcher's ``finding`` records, in the project's language."""
        return TEXTS.texts(self.cfg.language)

    def _do_unattributable(self, pr):
        lb = self.cfg.labels
        self._escalate(pr.number, TEXTS.texts(self.cfg.language)('unattributable')
                       + '\n'.join(f'- {p}' for p in pr.finding_problems),
                       remove=[lb.review, lb.changes, lb.ready_to_merge], cls='unattributable')

    def _do_lost_meta(self, pr):
        lb = self.cfg.labels
        self._escalate(pr.number, TEXTS.texts(self.cfg.language)('lost_meta', issue=pr.issue),
                       remove=[lb.review, lb.changes, lb.ready_to_merge], cls='lost_meta')

    def _do_ci_missing(self, pr):
        """A head without CI, past ``[ci] required_timeout_minutes``, whose CI is expected
        (#263, #788): to the operator, unless the head moved or some CI appeared. The class is
        critical: the supervisor only sees it in the log."""
        lb = self.cfg.labels
        if self.gh.pr_head(pr.number) != pr.head_sha:
            self.log('  head moved since the snapshot; retrying next tick')
            return
        if pr.final_ci == 'missing':
            # The final part of the CI dispatched on the head, without a run since (#882).
            if self._final_ci(pr.number, pr.head_sha)[0] != 'missing':
                self.log(f'  a run of the final CI appeared on {pr.head_sha[:12]}; retrying '
                         'next tick')
                return
            self._escalate(pr.number, TEXTS.texts(self.cfg.language)(
                               'ci_missing_final', head=pr.head_sha[:12],
                               workflow=self.cfg.ci.final_workflow,
                               minutes=self.cfg.ci.required_timeout_minutes),
                           remove=[lb.review], cls='ci_missing')
            return
        if self.gh.checks(pr.head_sha)[0] != 'none':
            self.log(f'  CI appeared on {pr.head_sha[:12]}; retrying next tick')
            return
        evidence = pr.ci_expected or ('required', pr.ci_missing)
        self._escalate(pr.number, TEXTS.texts(self.cfg.language)(
                           'ci_missing', head=pr.head_sha[:12],
                           minutes=self.cfg.ci.required_timeout_minutes,
                           why=self._ci_why(evidence)),
                       remove=[lb.review], cls='ci_missing')

    def _do_round_limit(self, pr):
        """Escalate ``pr`` at its round limit: ``max_review_rounds`` plus the rounds the
        supervisor granted. To the supervisor as ``round_grantable`` when it may grant the next
        round (#405, ``_round_grant``), otherwise to the operator as ``round_limit``, with why
        the delegation does not apply when it is on. A head whose CI failed for the
        infrastructure (#879), or once its steps ran for the artifact quota (#1146), needs no
        round: it escalates ``ci_infrastructure`` instead."""
        lb = self.cfg.labels
        if pr.checks == 'fail':
            if self.gh.pr_head(pr.number) != pr.head_sha:
                self.log('  head moved since the snapshot; retrying next tick')
                return
            details = self.gh.check_details(pr.head_sha)
            infrastructure = (self._ci_infrastructure(details)
                              or self._ci_artifact_quota(details, self._ci_jobs(details)))
            if infrastructure is not None:
                return self._escalate_ci_infrastructure(pr, infrastructure, details)
        limit = self.cfg.max_review_rounds + pr.granted_rounds
        route, why = self._round_grant(pr, pr.reviews)
        t = TEXTS.texts(self.cfg.language)
        who = t('round_limit_both' if route else 'round_limit_operator')
        self._escalate(pr.number, round_limit_reason(
            t('round_limit', limit=limit, who=who), pr.reviews, pr.fixes,
            pr.syncs, limit, pr.granted_rounds, grantable=route is not None,
            trusted=self.cfg.trusted_users, cap=self.cfg.max_requested_fix_rounds,
            closures=pr.closures, language=self.cfg.language),
            remove=[lb.review, lb.changes, lb.ready_to_merge],
            cls=ROUND_GRANTABLE if route else 'round_limit', supervised=route, why=why,
            # The head and the label to resume, for a trusted user's grant-round (#553).
            extra=None if route else {'head': pr.head_sha, 'resume': self._round_resume(pr)})

    def _ci_unchanged(self, pr, head):
        """Escalate ``pr`` after a fix that made no commit on ``head`` (``_publish_fix``) when
        its open blocking findings are only of the CI (``only_ci``) and the CI of ``head``, read
        now, still fails (#1088): a review of the same head would read the same failed CI and
        spend a round with nothing changed. No review starts and no round counts: the
        ``round_limit`` escalation comes back, to the operator, with why, the head and
        ``agent:review`` to resume from, as ``_do_round_limit``'s. Whether it escalated; a CI
        that cannot be read escalates nothing, and the PR goes to review as before. The CI of
        ``head`` is read as the snapshot reads it (``_fold_final_ci``): its checks and, with
        ``[ci] final_workflow``, the run of its final part (``_final_ci``, #882), whose
        failure makes the CI failed even with the checks passed."""
        if not only_ci(open_findings(pr.reviews, pr.closures)):
            return False
        try:
            state = self.gh.checks(head)[0]
        except GitHubError as exc:
            self.log(f'  the CI of {head[:12]} cannot be read: {exc}')
            return False
        if state != 'fail' and self.cfg.ci.final_workflow:
            state = self._final_ci(pr.number, head)[0]
        if state != 'fail':
            return False
        lb = self.cfg.labels
        limit = self.cfg.max_review_rounds + pr.granted_rounds
        t = TEXTS.texts(self.cfg.language)
        self.log(f'  fix without a commit and only ci findings open, CI of {head[:12]} still '
                 'failed: no review of the same head, no round')
        self._escalate(pr.number, round_limit_reason(
            t('ci_unchanged', head=head[:12]), pr.reviews, pr.fixes, pr.syncs, limit,
            pr.granted_rounds, trusted=self.cfg.trusted_users,
            cap=self.cfg.max_requested_fix_rounds, closures=pr.closures,
            language=self.cfg.language),
            remove=[lb.review, lb.changes, lb.ready_to_merge], cls='round_limit',
            extra={'head': head, 'resume': lb.review})
        return True

    def _do_apply_review(self, pr):
        """Apply the round already recorded. An approval given while the CI was not known
        (#271), on a head that got no CI past the window of #263 and with ``local_tests`` other
        than ``full``, gets the full suite locally first, as a review would have before it."""
        records = current_round(pr.reviews)
        tested = False
        if (round_verdict(records) == 'approve' and pr.checks == 'none'
                and self.cfg.local_tests != 'full' and ci_unknown(records)):
            name = f'pr-{pr.number}'
            path = self.ws.existing_branch(name, pr.head_ref)
            if self.ws.head(path) != pr.head_sha:
                self.log('  head moved since the snapshot; retrying next tick')
                return
            if not self._full_suite_without_ci(pr, path, name, approved=True):
                return
            self.ws.remove(name)
            tested = True
        self._apply_round(pr, records, announce=False, reviews=pr.reviews, tested=tested)


MAX_TRUST_REASON = 2000


def _trust_policy_lines(t, parts):
    """The reason of an operator merge for the trust policy (#434), as Markdown lines in the
    language of ``t`` (#635), from ``trust_policy_parts``: empty without parts."""
    if not parts:
        return []
    lines = [t('trust_intro')]
    for reviewer, round_no, reason in parts:
        text = reason or t('trust_no_parts')
        if len(text) > MAX_TRUST_REASON:
            # The whole text is in the reviewer's review; the notice stays within GitHub's limit.
            text = text[:MAX_TRUST_REASON].rstrip() + ' […]'
        lines.append(f'  - `{reviewer}`, round {round_no}: '
                     + text.replace('\n', '\n    '))
    return lines


def ensure_labels(gh: Tracker, labels, review_policy=None, language=ENGLISH, cfg=None):
    """Create or update devloop's labels, their descriptions in ``language`` (#635), and return
    what the transition of #248 did, for the log ('' when nothing): see
    ``transition_labels``. With ``cfg``, also the labels of the agents admitted to each role,
    and the description of those of the agents no longer admitted, which keep their name (ADR
    0012, P12-4, ``agentlabels``): the note then names the latter too."""
    t = TEXTS.texts(language)
    transition, note = transition_labels(gh, labels, language)
    for attr, (color, description) in label_styles(language).items():
        if attr == 'needs_operator' and transition == 'both':
            continue
        gh.ensure_label(getattr(labels, attr), color, description)
    if review_policy is not None:
        gh.ensure_label(review_policy.label, LEVEL_LABEL_COLOR, t('label_level'))
        if review_policy.zero_enabled():
            gh.ensure_label(review_policy.zero_label, ZERO_LABEL_COLOR, t('label_zero'))
    for name, color in PRIORITY_LABEL_COLORS.items():
        gh.ensure_label(name, color, t('label_' + name.replace(':', '_')))
    for name, color in GRADE_LABEL_COLORS.items():
        gh.ensure_label(name, color, t('label_' + name.replace(':', '_')))
    if cfg is not None:
        stale = agentlabels.ensure(gh, cfg, language)
        if stale:
            kept = (f'the labels of agents not configured {", ".join(stale)} stay, with their '
                    'description updated')
            note = f'{note}; {kept}' if note else kept
    return note
