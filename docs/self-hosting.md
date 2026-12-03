# How devloop develops itself

This page explains how devloop builds, reviews, and deploys changes to its own repository without losing control of its rules. The project owner sets direction and holds reserved decisions, while devloop runs from a pinned read-only copy to implement, review, and merge changes to its own code.

## Who does what

Responsibility is split between the project owner, devloop's loop, and optional roles ([ADR 0002](adr/0002-ruoli-e-responsabilita.md)):

| Role | Responsibility | Reference |
|---|---|---|
| **Project owner (operator)** | Opens or approves issues (`agent:ready`), decides ADRs (`docs/adr/`), trust-policy changes, limit extensions, and reserved merges | [The loop](devloop/guide.md#the-loop), [Merge modes](devloop/guide.md#merge-modes) |
| **devloop** | Implements in fresh worktrees, runs independent reviewers from other providers, runs fixes and CI, and merges ready PRs when the merge mode allows | [Independence](devloop/reference.md#author-and-reviewer-independence), [Merge directives](devloop/protocol.md#merge-directives-and-record) |
| **Supervisor** *(optional)* | Watches the loop, handles non-critical escalations in `auto` mode, holds merges (`agent:merge-hold`), and labels authorized issues | [Supervisor](devloop/roles/supervisor.md), [Escalations](devloop/guide.md#escalations-to-the-supervisor), [Supervisor labels](devloop/guide.md#labels-from-the-supervisor) |
| **Coordinator** *(optional)* | Proposes and prioritizes work, authorizes issues, and triggers reserved merges within its daily cap (excluding CLI configuration) | [Coordinator](devloop/roles/coordinator.md), [The coordinator](devloop/guide.md#the-coordinator), [Reserved merge](devloop/guide.md#the-reserved-merge-of-the-coordinator) |
| **Host agent** *(on demand)* | Runs host steps from `ops/host/migrate.md` or `ops/host/` scripts on `main` when requested by the operator | [Host agent](devloop/roles/host.md), [Role setups](devloop/guide.md#role-setups-of-a-project) |

Only issues labelled `agent:ready` by `trusted_users` (or by the supervisor's app on authorized issues of trusted users or devloop apps) start work. Automatic merges use the [merger app](devloop/reference.md#the-merger-app) under `[merge] mode` (`off`, `strict`, or `auto`) and `[merge.levels]` ([Merge modes](devloop/guide.md#merge-modes)).

## The pinned controller

devloop never runs from the checkout or worktrees it modifies. It runs from a read-only copy of one commit on `origin`, extracted to `$STATE_DIR/pinned-<sha12>` and linked by an atomic `$STATE_DIR/current` symlink ([Run from a pinned installation](devloop/guide.md#run-from-a-pinned-installation)):

- **Pinning.** `python3 -m devloop pin <ref>` (or `devloop pin <ref>`) fetches `origin`, checks reachability and first-parent history on `origin/<base_branch>`, extracts `devloop/`, `core/` (when present), and any files in `review_policy.sensitive_path_lists`, and marks the copy read-only ([Pin](devloop/guide.md#pin), [Installation source](devloop/guide.md#installation-source)).
- **Checks and smoke test.** Before moving `current`, `pin` imports the copy in isolation, validates config with the project file and overlay, and runs a smoke test (`tick --dry-run` and one `watch` round). Failures leave `current` unchanged; smoke-test rejections stay in `$STATE_DIR/rejected-<sha12>` ([Pin](devloop/guide.md#pin)).
- **Isolated launch.** `scripts/devloop-pinned` runs `python3 -P -m devloop` with `PYTHONPATH` limited to `$STATE_DIR/current` and passes the host's project file and overlay, never importing the checkout's `devloop/`. Turns and local tests do not inherit that `PYTHONPATH` ([Launcher](devloop/guide.md#launcher)).
- **Stable running copy.** Merging a PR to `main` leaves the active process unchanged. Earlier copies stay on disk (up to `[gc] keep_pins`) for rollback via `devloop pin <sha>` ([Rollback](devloop/guide.md#rollback)).

## Pinning after a merge

With `[pin] auto = true` in the overlay (default `false`), devloop keeps its pinned copy aligned with `origin/main` when the installation source is this repository ([Pin after a merge](devloop/guide.md#pin-after-a-merge)):

- **Trigger.** Any merge to `origin/main` (by devloop or outside it, such as an operator merge on `operator_only_paths`) requests a pin when its diff touches `devloop/`, `core/`, or a file in `review_policy.sensitive_path_lists`.
- **Next-tick restart.** Before planning, the next tick pins `origin/main`, validates the copy, moves `current`, and restarts under the dispatcher lock so later work runs the merged devloop. In [continuous mode](devloop/guide.md#continuous-mode), restart waits for active actions, holding new implementations and draining after `[pin] restart_max_wait_minutes`.
- **Refused commit.** On a check or smoke-test failure, `current` stays on the previous copy, the request is dropped, `[run].alert_issue` is alerted (when set), and the loop continues.
- **Manual pinning (`auto = false`).** Without `[pin] auto` (e.g., during a security procedure or after rollback), merges leave the running copy unchanged until the operator pins and restarts by hand ([Pin after a merge](devloop/guide.md#pin-after-a-merge), [Rollback](devloop/guide.md#rollback)).

## Rules a PR cannot change for itself

Evaluation runs from the pinned copy and host config, so a PR cannot weaken its own checks:

- **Pinned rules and base instructions.** `devloop/config.toml`, `devloop/schemas/`, `devloop/prompts/`, and review policy come from the pinned copy and `$STATE_DIR`, never the PR branch ([Review level and policy receipt](devloop/reference.md#review-level-and-policy-receipt)). During review, advisory, conclave, fix, and sync turns, devloop restores instruction files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `AGENTS.override.md`) to the base commit so PR edits are diff data, never live instructions ([Agent user](devloop/reference.md#agent-user)).
- **Level 2 for sensitive paths.** A PR touching `[review_policy] sensitive_paths` (in devloop's project file: `devloop/`, `AGENTS.md`, `CLAUDE.md`, `.github/`, `scripts/agent-token.py`, `scripts/supervisor-token.py`), `sensitive_path_lists`, or a trusted `reviews:2` label requires two independent reviewers; the level never drops ([Review level and policy receipt](devloop/reference.md#review-level-and-policy-receipt), [Level 2](devloop/reference.md#level-2-two-independent-reviewers)).
- **Trust-policy changes.** Reviewers check a closed list of trust-policy areas (trusted users, reserved/protected paths, merge modes, review levels and quorum, roles, conclave, `[pin] auto`, apps, agent permissions, delegation caps, identity/marker checks, escalation classes, and trust-policy prompts). Changes need an explicit operator decision (approved ADR on `main`, operator-authored issue body, or `/devloop approve`); core guardrails — quorum and reviewer choice, `operator_only_paths` and `protected_paths` checks, hold/escalation/merge labels, `trusted_users`, and the trust-policy rule itself — always stay with the operator ([Changes to the trust policy](devloop/guide.md#changes-to-the-trust-policy), [ADR 0005](adr/0005-deleghe-e-ruoli-degli-agent.md)).
- **`protected_paths` (never pushed).** devloop refuses to commit or push under `protected_paths` (`.github/` in devloop's project file, blocking unreviewed CI workflows) and CLI config paths (`.claude`, `.mcp.json`, `.agents`, etc., always blocked). Needed operator actions are declared in `operator_step`, and merge waits for `/devloop operator-step done` ([Operator steps](devloop/guide.md#operator-steps), [Agent user](devloop/reference.md#agent-user)).
- **`operator_only_paths` (operator merge only).** A PR touching `[merge] operator_only_paths` (default `docs/adr/`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `AGENTS.override.md`; instruction files and CLI configs are always operator-only) gets merge mode `off` and moves to `agent:needs-operator` when ready ([Merge modes](devloop/guide.md#merge-modes), [Operator merges](devloop/guide.md#ready-prs-whose-merge-is-the-operators), [ADR 0002](adr/0002-ruoli-e-responsabilita.md)).

## Host configuration, host steps, and maintenance

Project configuration lives in `$STATE_DIR` on the host, readable only by the dispatcher user, never read from the repository or a PR branch ([Project file](devloop/reference.md#project-file), [ADR 0006](adr/0006-devloop-su-altri-repository.md)):

- **Project file and overlay.** `$STATE_DIR/project.toml` holds repository facts (`test_cmd`, `[tests]`, `[prompts]`, `[docs.map]`) and additive restrictions (`protected_paths`, `sensitive_paths`, `operator_only_paths`). `$STATE_DIR/config.local.toml` holds trust keys (`repo`, `trusted_users`, `[apps]`, merge mode, roles, `[pin] auto`, agent permissions, limits). Precedence is installation (`devloop/config.toml`) < project file < overlay, with restrictions only adding ([Project file](devloop/reference.md#project-file), [Overlay](devloop/guide.md#local-config-as-an-overlay)). Examples live at `ops/host/devloop/project.toml` and `ops/host/devloop/overlay.toml`; devloop never reads them from the repository.
- **Host steps (`host_step`).** When pinned code needs a host change (a required key/table, `$STATE_DIR` file, or root/service change), the PR declares `host_step` naming a section of `ops/host/migrate.md` or a script in `ops/host/` in the PR, never free commands. devloop merges the PR, but with `[pin] auto = true` holds auto-pin for that merge commit and all later ones, alerts `[run].alert_issue`, and adds `agent:needs-operator` to the closed issue until the operator finishes the step and pins by hand ([Step on the host](devloop/guide.md#step-on-the-host), [Ogni cambio con un passo sull'host](../ops/host/migrate.md#ogni-cambio-con-un-passo-sullhost)).
- **Maintenance mode.** Steps that stop the service or touch shared host files run inside maintenance mode (`devloop --project <project> maintenance start "<sections>"` and `maintenance end`), opened and closed only by the operator or host agent for an operator-requested `ops/host/migrate.md` section. During maintenance, `devloop run` starts no ticks, non-root `devloop pin` is refused, roles wait without restarting or reporting the service down, and only the root `devloop pin` passes before `maintenance end` restarts and verifies the service ([The maintenance of the host](devloop/guide.md#the-maintenance-of-the-host), [ADR 0002](adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-27-la-manutenzione-dellhost-706)).

## Limits

This model constrains self-modification, but does not eliminate every risk:

- **Agent reviews do not replace operator judgment.** Independent reviewers can miss logic bugs, regressions, or design flaws that pass tests outside trust-policy checks. With automatic merge (`strict`/`auto`) and `[pin] auto = true`, such defects can be merged and pinned without human review ([Limits](devloop/guide.md#limits), [Merge modes](devloop/guide.md#merge-modes)).
- **The smoke test is not full runtime verification.** `devloop pin` checks imports, config, `tick --dry-run`, and one `watch` round. Defects appearing only during live turns, merges, or edge-case GitHub responses can still be pinned and require rollback ([Pin](devloop/guide.md#pin), [Rollback](devloop/guide.md#rollback)).
- **Prompt injection and untrusted input.** Issue text, diffs, and repository files are model input. Labelling an untrusted issue with `agent:ready` exposes agents to it; devloop stops on later untrusted edits and ignores untrusted comments, but never replaces verifying what is labelled ([Limits](devloop/guide.md#limits), [AGENTS.md](../AGENTS.md#contenuti-di-autori-non-fidati)).
- **Host isolation boundaries.** With `[agent_user] name` (and optionally systemd turn units via `[agent_user] turn_helper`), turns and tests run as a separate user blocked from `$DEVLOOP_KEY_DIR`, `$STATE_DIR`, and the overlay, with sealed CLI directories. All CLIs still share that user (logins are not isolated from each other), tests run repository code in the worktree, and without `[agent_user] name` turns run as the dispatcher user ([Agent user](devloop/reference.md#agent-user), [Turn units](devloop/reference.md#turn-units), [ADR 0011](adr/0011-turni-in-unita-systemd-temporanee.md)).
- **Single host and trust root.** Security rests on the Linux host, root access, GitHub App keys, and `trusted_users`; compromising any bypasses repository guardrails. Running one repository on two hosts is unsupported ([Limits](devloop/guide.md#limits), [GitHub identities](devloop/reference.md#github-identities)).
- **Delegated roles expand autonomy.** Enabling the supervisor or coordinator delegates specific actions (non-critical escalations, issue authorization, or reserved merge within its cap) within [ADR 0002](adr/0002-ruoli-e-responsabilita.md).

For the architectural decisions behind the repository and self-hosting, see [ADR 0001](adr/0001-prodotto-unico-fasi-su-tracker.md), [ADR 0006](adr/0006-devloop-su-altri-repository.md), and [ADR 0007](adr/0007-da-ssdlc-a-devloop.md).
