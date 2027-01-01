# devloop: reference

Configuration, review levels and policy, GitHub identities and the agents of devloop. The
operator's [guide](guide.md) describes the loop and the commands, the [protocol](protocol.md)
markers and records; the [index](../devloop.md) lists the three pages.

## Configuration

Starting `devloop run` or `devloop tick` requires Git 2.38 or newer for
`git merge-tree --write-tree`, which checks merges. Since Git 2.35,
`git sparse-checkout set --no-cone` can set up the patterns and enable
`extensions.worktreeConfig` for per-worktree sparse settings in one command.

[`devloop/config.toml`](../../devloop/config.toml) sets the defaults of the installation: limits,
the `implementer` and the `reviewers` pool (none of them a key that implements, none listed twice;
`reviewer = "<agent>"`, the form before #111, is a pool of one, and setting both is an error),
the implementers of the area labels (`[roles.implementers]`, #407)
and, for each agent, the app it signs with (`app`,
[the keys by role](#the-implementer-app-and-the-keys-by-role)), the
model, reasoning effort and extra CLI arguments for writing and reviewing turns. agy gets no `--effort`, which it refuses for some models: its reasoning level is in the model
id, as `agy models` lists it (#763). An agy agent, and each of its fallback models, takes one of
two equivalent forms: the id, `model = "gemini-4-neon-high"`, with `effort` optional, or the
model's name with the level apart, `model = "gemini-4-neon"` with `effort = "high"`, from which
devloop composes the same id. The level is one of `minimal`, `low`, `medium`, `high`, `xhigh`
and `max`; an `effort` other than the level the id ends with, or one that is not a level, stops
devloop at startup. The CLI always gets the whole id with `--model`. devloop splits it into the
name and the level, and the profiles, the policy version, the turn records and the checks that
compare `(kind, model, effort)` see `(agy, gemini-4-neon, high)`: the same model at two levels,
`gemini-4-neon-high` and `gemini-4-neon-medium`, is two tuples for a reviewer independent of the
author, for two reviewers that count as two and for the conclave, and one model for the
[findings-only reviewer](#findings-only-reviewer), which needs a model of another name. An id
that ends with no level, without `effort` (`gemini-pro-orchestrator`), keeps its name at agy's
own level, which devloop does not know: the effort is empty, the header says the level is
unknown and the turn record does not report it, and those checks count it as the same level as
any other of the same model. The profiles of the markers recorded before, with agy's whole id
and the effort then configured, are read the same way: `(agy, gemini-4-neon-high, high)` is the
model `gemini-4-neon` at `high`, so a PR written then on Neon is never reviewed by agy on Neon
now. The other CLIs get `effort` as configured. Pass
another file with `--config`. `preflight` (absent by default) names the agent of the
[readiness check](guide.md#readiness-check-before-implementation); it must be a configured agent other
than every key that implements, a reviewer key (`codex-reviewer`) or a key without a role, never
an implementer key (#499), and the implementer chosen for an issue must not be the same agent
(same `kind`, model, or provider; see
[Author and reviewer independence](#author-and-reviewer-independence)), or the issue goes to the
operator (#407). `conclave` (absent by default) lists the three agents of the
[conclave on a block](guide.md#conclave-on-a-block) (#141): exactly three configured agents,
different from each other and with different `(kind, model, effort)`, reviewer keys or keys
without a role, never an implementer key (#499); anything else stops devloop
at startup. Their fallback models are checked when each call runs: one whose tuple coincides with
another member's is not used. `conclave_substitute_timeout_seconds` (an integer of at least 1,
default 7200, in the local overlay) is how long a conclave waits, from the first unavailability
of a voter, for the substitute vote of the operator in person (#945; the coordinator's was
removed with #965) ([Substitute vote of the operator](guide.md#conclave-on-a-block), #605). The
prompts of
`implement`, `fix` and `review`
(`devloop/prompts/`) end with `$conclave`: the verified resolution of the latest `UNANIMOUS`
decision on the issue or its PR, or nothing ([After a unanimous
decision](guide.md#after-a-unanimous-decision)). Among the limits, `agent_stall_seconds` (an integer of at least 1, default 900)
and `agent_stall_action` (`"warn"`, the default, or `"abort"`) control the
[stall check](guide.md#stalled-agents); other values stop devloop at startup. `max_parallel_actions`
(default 1) sets how many actions of a tick run at once ([Parallel actions](#parallel-actions)).
`max_open_prs` (default 2) and `max_parked_prs` (default 3), integers of at least 1, cap the
open PRs in progress and those waiting for a person ([Open PR limits](guide.md#open-pr-limits));
the PRs in full hold (`agent:merge-hold`) count against neither (#1166).
`ci_rerun_unrelated` (a boolean, default `true`) re-runs once a CI failure in test modules not
pertinent to the PR ([CI failures not pertinent to the PR](#ci-failures-not-pertinent-to-the-pr));
another value stops devloop at startup. It needs the selection and the format of the CI logs of
the project's [`[tests]`](#local-tests): without either it is off, whatever its value.
`reuse_local_tests` (a boolean, default `true`) reuses a local verification already green on the
same tree instead of running it again ([Reused verifications](#reused-verifications), #863);
`false` runs the local tests every time, another value stops devloop at startup. `block_uncertain_turns` (a boolean, default `false`)
turns on the block on uncertain turns of the [turn journal](protocol.md#turn-journal) (#362): a
turn left without outcome refuses every new turn of its work, with an escalation, until a trusted
user reconciles it with `/devloop reconcile`. Off, the journal records the turns all the same;
another value stops devloop at startup. `story_identity` (a boolean, default `false`) turns on the
[story identity](protocol.md#story-identity) (#363): at the takeover of an issue the journal
records its story and the `request` record carries the dispatcher's `story` marker. Off, devloop
records no story; another value stops devloop at startup. `attempt_identity` (a boolean, default
`false`) turns on the [attempt identity](protocol.md#attempt-identity) (#384): one active attempt
per phase, in the journal, in the PR marker and in the turn records, with one branch per attempt
(`<branch_prefix><issue>` for the first, `<branch_prefix><issue>-attempt-<k>` after). It needs
`story_identity = true`; without it, or with another value, devloop stops at startup. Off,
devloop records no attempt. `publication_outbox` (a boolean, default
`false`) turns on the [publication outbox](protocol.md#publication-outbox) (#385): every comment,
comment edit, native review and pull request of the dispatcher's and the agents' clients is saved
in the turn journal before it is sent, an uncertain outcome is reconciled on the exact comment of
the same author before any new POST and sent again only on an absence that is conclusive, and
each tick resumes what a restart left half published. Off, devloop publishes as
before (#397): no `gh` gets the dispatcher lock, and a review or pull request whose outcome is
unknown is a failed write; another value stops devloop at startup. It applies at the next start.
`journal_max_mib` (an integer of at least 1, default 64) is the
[limit of the turn journal](protocol.md#turn-journal) (#397): beyond it the journal is not loaded
and no event is written, so no turn starts, and nothing is ever removed from it; from 80% of it
devloop warns the operator, once per threshold on `[run].alert_issue`, or in the log at each
start without it. Another value stops devloop at startup; it applies at the next start.
`[budget]` (`enabled`, default `false`) sets the [budget envelope](#budget-envelope) of each
story (#365); on, it needs `story_identity = true` and every value of the envelope, and a missing
or invalid value, an unknown key or a token cap stops devloop at startup. Today `enabled = true`
stops devloop at startup in any case, until a story at its limit can be extended
([prerequisites of activation](#prerequisites-of-activation), #396).
`[merge]` (`mode`, `levels`, `operator_only_paths`, `supervisor_escalations`) and
`roles.supervisor` set the [merge modes](guide.md#merge-modes); an unknown mode, level or key
stops devloop at startup. `supervisor_escalations` (true or false, default false, #917) sends
the non-critical escalations to the supervisor in `"off"` and `"strict"` too, as in `"auto"`,
with the same commands, delegations and caps, while who merges does not change and hold,
release and the delegated merge stay `"auto"`'s
([Merge modes](guide.md#merge-modes)); it is the overlay's alone, and a value that is not a
boolean, or `true` without `roles.supervisor`, stops devloop at startup.
`roles.supervisor` is the key of a configured agent, which signs with that agent's app, or the
table of the supervisor actor (`name`, `kind`, `provider`, `model`), which signs with the role app
`[apps.supervisor]` ([The supervisor app](#the-supervisor-app), #408); a table with another key,
a missing or empty value, a `kind` that is not an agent kind, a `name` other than
`<kind>-supervisor` or equal to a key of `[agents]`, or no `[apps.supervisor]` stops devloop at
startup.
The coordinator role is retired (ADR 0013, step 5, #938): a local overlay or a project file
that still has `[roles.coordinator]` or `[apps.coordinator]` stops devloop at startup, and the
pin too, with `… was removed (ADR 0013, step 5, #938)` and the section of
[`ops/host/migrate.md`](../../ops/host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938)
that removes them: a clear error, never a role believed active. The rest of the coordinator
described here ([The coordinator app](#the-coordinator-app) and the references to it) leaves
with the issues that follow #938.
The keys of `[agents]` may name agent and role in full, `<kind>-implementer` or
`<kind>-reviewer`, with the `app` each signs with, and `[roles.implementers]` maps area labels
to implementers ([The implementer app and the keys by role](#the-implementer-app-and-the-keys-by-role),
#407); a key with a role used in another one, a key with a role whose kind is not the agent's,
an app that the rules of that section refuse, or a value of `[roles.implementers]` that is not an
implementer stops devloop at startup.
`[pin]` (`auto`, default `false`; `restart_max_wait_minutes`, default 30) sets the
[pin after a merge](guide.md#pin-after-a-merge), by devloop or by anyone else (#430), and how long, in the continuous mode, the restart
from the new copy may wait for the running actions while new ones, except implementations, still
start; the merge of a PR that declares a [step on the host](guide.md#step-on-the-host) (#462),
by devloop or by anyone else (#473), holds the auto-pin until a pin by hand of a commit that
contains it; an `auto` that is
not a boolean, a `restart_max_wait_minutes` that is not a whole number of at least 0, or an
unknown key, stops devloop at startup. `source` (unset by default, a key of the host's overlay)
names the clone of the [installation's source](guide.md#installation-source) (ADR 0006, R1),
where `devloop pin` takes the code from: absolute, with `~`, or relative to the managed
repository's main checkout. Unset, the source is the managed repository, as for devloop's own. A value
that is not a non-empty string stops devloop at startup, and one that is not the top of a git
checkout stops every command that needs it (the pin and the dispatcher's commands); with a
source other than the managed repository the pin after a merge is off. `state_dir` (default
`.devloop`, #563) is relative to the managed repository's main checkout, or absolute: a directory
of the host. When the [launcher](guide.md#launcher) is given `--state-dir`, the configuration's
`state_dir` must be that directory, or devloop stops. Both apply at the next start. The default
was `.ssdlc/devloop` before #563, inside `.ssdlc/`, the state directory of the old SSDLC engine,
which devloop neither reads nor writes: a clone that still has `.ssdlc/devloop` and no
`.devloop` stops the launcher, which names the section of
[ops/host/migrate.md](../../ops/host/migrate.md#percorsi-devloop-e-istanza-devloopdevloop-563)
that moves it, with no fallback.
`repo_lock_dir` (unset by default, a key of the host's overlay) is the host's directory of the
[repository locks](guide.md#several-projects-on-one-host) (ADR 0006, R8), common to every devloop
user of the host: `tick` and `run` hold `<repo_lock_dir>/<owner>--<name>.lock` of `repo` (owner
and name in lower case) besides `state_dir/dispatcher.lock`, and stop when another dispatcher
holds it, whatever its `state_dir`. A value that is not an absolute path (or one starting with
`~`), or a `repo` that is not `owner/name` with it, stops devloop at startup; a directory that
does not exist stops `tick` and `run`, and devloop does not create it. Unset, only the lock of
`state_dir`, as before. It applies at the next start. `[run]` (`alert_issue`, unset by
default) names the issue of the alert of the [continuous loop](guide.md#continuous-loop) and of
the other alerts of the dispatcher, such as a [red CI on `main`](guide.md#red-ci-on-main) (#459),
read at each tick only when it is set; a value that
is not an issue number (an integer of at least 1), or an unknown key, stops devloop at startup.
`[run] rest_dir` and `rest_wake_timeout` set [the roles at rest](#the-roles-at-rest) (#684).
`[report]` (`issue`, unset by default; `interval`, default 15) sets the
[daily summary](guide.md#daily-summary): the dedicated issue it is published on and the minutes
between two automatic publications of `devloop run`; an `issue` that is not an issue number, an
`interval` that is not a whole number of at least 1, or an unknown key, stops devloop at startup.
`[direction]` (`issue`, unset by default, a key of the overlay only, #604) names the issue of the
operator's [direction of the project](guide.md#project-direction), which `devloop direction` and
`devloop status` read and no prompt holds; an `issue` that is not an issue number, or an unknown
key, stops devloop at startup, as for `[report]`. Unset, there is no direction.
`[mailbox]` (`operator_reader`, unset by default, a key of the overlay only, #955, ADR 0013 point 8)
names the system user that, besides the operator as root, reads and archives the messages of
`to-operator/` of the mailbox between the roles: with `ops/host/mailbox.sh` it may `list`, `show`
and `done` that box, and nothing else; any other user stays refused. devloop only checks it: a value
that is not the name of a system user other than root, or an unknown key, stops devloop at
startup. `setup-supervisor.sh` publishes the name in the mailbox and gives that user its ACLs
([ops/host/migrate.md](../../ops/host/migrate.md#lutente-lettore-di-to-operator-955)). Unset,
`to-operator/` stays root's alone.
`[notify]` and `operator_mentions` (keys of the overlay only, #593) set the
[notices to the operator](#notify). `[gc]` sets the [cleanup of the state directory](guide.md#cleanup-of-the-state-directory)
(#380): `pins` (default `true`) with `keep_pins` (default 5, the pinned copies kept besides
`current`), `worktrees` (default `true`), `logs` (default `false`) with `log_days` (default 14),
and `interval_minutes` (default 60, the minimum time between two cleanups of the ticks; 0: at
every tick with nothing running); a `pins`, `worktrees` or `logs` that is not a boolean, a
`keep_pins` or `interval_minutes` that is not a whole number of at least 0, a `log_days` that is
not a whole number of at least 1, or an unknown key, stops devloop at startup.
`[disk]` (a key of the overlay, off by default, #1255) sets the guard of the
[disk space of the preparations](#disk-space-of-the-preparations).
`[agent_user]` sets the [agent user](#agent-user) (#415): `name` (default `""`, off), the system
user the agent CLIs and the test command run as, and `check` (default `true`), the startup check
that it cannot read `key_dir` nor `state_dir`, nor change the instructions, the configuration
and the binaries of its CLIs (#438), and that it can write what its CLIs create on their first
use (#494), and `cli_denied` (default `[]`, #517), entries of the list of the code of what the
directories of its CLIs may hold (`CLI_ALLOWED` in `devloop/agentuser.py`, written as there,
such as `".codex/memories_1.sqlite*"`) that they may not hold on this host: the configuration
only shortens the list, so an entry that is not in it stops devloop at startup, and a new one
goes through a pull request; and `turn_helper` (default `""`, off, #742), the absolute path of
the root helper of the host that runs every turn and the test command in a transient systemd
unit ([turn units](#turn-units)), which needs `name`. Every claude turn, with or without an agent user, gets
`--settings` with the auto memory off (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`,
`autoMemoryEnabled: false`), and `--setting-sources user`: the settings of the project
(`.claude/settings.json`, `.claude/settings.local.json`), whose hooks would run commands, are
never loaded, and neither is the project's `CLAUDE.md`. The prompt gives no copy of it: it names
the instructions to read only when `[prompts] instructions` lists them, and the agent reads them
from its checkout. A `--settings`, `--setting-sources`, `--mcp-config`, `--plugin-dir`,
`--plugin-url` or `--add-dir` in the `write_args` or `review_args` of a claude agent stops
devloop at startup, as an `--add-dir` in those of agy, which looks for the configuration of a
workspace folder in it and in its parents (advisory GHSA-3xpr-v9h8-27jh). A `name` that is not
a system user name, a `check` that is not a boolean, a `cli_denied` that is not a list of
entries of the list of the code, or an unknown key, stops devloop at startup, and so does a
`name` the system does not know. `[claude_token]`, the long-lived token of the claude turns of #507, was
removed (#517): a configuration file that names that table (`config.toml`, the project file or
the overlay) stops devloop at startup with a message that says to remove it, delete the token
file from `key_dir` and revoke the token.
`[docs] map` sets the
[documentation map](#documentation-map). Operator overrides go into the
[local overlay](guide.md#local-config-as-an-overlay), not into this file. A running
`devloop run` takes a new `max_open_prs`, `max_parked_prs`, `max_review_rounds` or
`[delegations]` from the next tick, and so the operating limits (#980): `agent_timeout_seconds`,
`test_timeout_seconds`, `agent_command_timeout_seconds`, `agent_stall_seconds`,
`agent_stall_action`, `conclave_substitute_timeout_seconds`, `max_requested_fix_rounds`,
`max_actions_per_tick`, `implement_test_retries`, `[ci] grace_minutes` and
`required_timeout_minutes`, `[pin] restart_max_wait_minutes`, the keys of `[gc]`, `[report]
interval`, `[notify] interval`, `queue_stopped_minutes` and
`authorization_cap_notices_per_day` and `journal_max_mib`, for the actions that start from that tick:
an action running keeps the limits it started with. Any other key needs a restart
([Changes while the loop runs](guide.md#changes-while-the-loop-runs)).
`max_requested_fix_rounds` (#536, default 2) is how many review rounds of a PR that answer a
`/devloop fix` of a trusted user on a head the quorum approved do not count against
`max_review_rounds` ([Rounds](protocol.md#rounds)): a whole number from 0 to the cap of the code,
`MAX_REQUESTED_FIX_ROUNDS` in `devloop/config.py`, which the configuration and the overlay may
only lower; 0 makes every such round count, as before #536.
`[delegations]` (#405, ADR 0005) sets the delegations of the operator to the supervisor, each
with its revocation key and off by default: `rounds` (true or false, default false) lets the
supervisor [grant a review round](guide.md#granting-a-review-round) to a PR at the round limit;
`max_rounds_per_pr` (default 2) and `max_grants_per_day` (default 3) may only lower the caps of
the code, `MAX_GRANTED_ROUNDS` and `MAX_DAILY_GRANTS` in `devloop/supervision.py`. With the
delegation on or off, `max_review_rounds` stays the default of every PR: a trusted user grants
one more round to a single PR at its round limit with `/devloop grant-round <reason>` on its
`round_limit` escalation (#553, [Granting a review round on an escalation to the operator](guide.md#granting-a-review-round-on-an-escalation-to-the-operator)),
outside these caps and with no key of its own (the coordinator's grant there is removed, #964);
`retry_own_prs` (true or false, default false, #406) has no effect since #527, and is still
accepted so that an overlay that sets it keeps loading: the supervisor decides the escalations
of process on the PRs of its own agent too, whatever its value
([Escalations to the supervisor](guide.md#escalations-to-the-supervisor)); `budget` (true or
false, default false, #411) lets the supervisor
[extend the budget envelope](guide.md#extending-the-budget-envelope) of a story once, in turns
and time, by `BUDGET_TOLERANCE_PERCENT` (25) of its values, within `max_grants_per_day`;
`capacity` (true or
false, default false, #412) lets the supervisor set a
[temporary capacity limit](guide.md#temporary-capacity-limits) of `max_open_prs` or
`max_parked_prs` with `/devloop capacity` on `[report] issue`, which it requires (off, with
`[report] issue` set, the command there is refused as not applicable and spent);
`capacity_max_open_prs` (default 6), `capacity_max_parked_prs` (default 6) and
`capacity_max_hours` (default 24) may only lower the caps of the code, `MAX_CAPACITY` and
`MAX_CAPACITY_HOURS` in `devloop/supervision.py`. `max_parallel_actions` is not delegated: it
applies only at a restart. The coordinator's limits and extensions beyond these keys (#595,
#611) are removed with the perimeter of its commands (#964,
[who decides](guide.md#limits-and-resources-who-decides)). `merge` (true or false, default false, #486) lets the supervisor
[merge a PR whose merge is the operator's](guide.md#delegated-merge) with `/devloop merge <sha>
<reason>`, when every condition of the delegation holds; it needs
`review_policy.advisory_reviewer`. A PR that creates a file under `docs/adr/`, a new ADR, is
never a delegated merge, whatever links its blocks carry: approving an ADR stays the operator's
(#886, ADR 0013, point 1b). `max_merges_per_day` (default 10) is the cap of the code,
`MAX_DELEGATED_MERGES` in `devloop/supervision.py`: a cap of its own for every merge of the
supervisor, outside `max_grants_per_day`, under the rule of the caps of ADR 0013 (#941,
[guide](guide.md#delegated-merge)). A value from 0 to 10 lowers it, with no expiry; a value
from 11 to 30 (3 times the default) raises it and needs `max_merges_per_day_until`, its expiry,
a TOML date and time with its offset or a day (`2026-12-12`, the last one, in UTC), or the same
as a string (`2026-12-12T18:00Z`), at most 7 days after the configuration is loaded. At the
expiry the cap is 10 again, with no restart; an expiry already past still loads. A raise is the
operator's, in the local overlay only: `max_merges_per_day_until` in the installation's
`config.toml` is refused, and the project file has no `[delegations]`. `/devloop merge-budget
<N> <until> <reason>` of a trusted user on `[report] issue` adds `N` until its expiry, at most 7
days after the command, and never takes the cap in force beyond 30.
`max_authorizations_per_day` (default 10, `MAX_SUPERVISOR_AUTHORIZATIONS` in
`devloop/supervision.py`, #943, ADR 0013, point 1) is the daily cap of the authorizations of the
supervisor: the issues it opened that its own `agent:ready`, with its reason in a comment,
starts in a UTC day
([guide](guide.md#authorization-by-the-supervisor)). It has no switch, and follows the same
rule of the caps: from 0 to 10 lowers it, from 11 to 30 raises it with
`max_authorizations_per_day_until`, its expiry, at most 7 days ahead, in the local overlay only.
`control_plane` (true or false, default false, #953, #954, #976, ADR 0013, point 3) admits the
`/devloop retry <reason>`, `/devloop resume <reason>`, `/devloop fix <request>` and `/devloop
recheck <reason>` of the [app of the control plane](#the-control-plane-app) on an escalation to
the operator of a technical class, and its `/devloop grant-round <reason>` on a `round_limit`
one of a technical cause that devloop verifies; it needs `[apps.control-plane]`.
`max_unblocks_per_pr` (default 3, `MAX_UNBLOCKS_PER_PR`) and `max_unblocks_per_day` (default 10,
`MAX_UNBLOCKS_PER_DAY`, in `devloop/supervision.py`) are the caps common to every unblock of the
app, per issue or PR and per project per UTC day, under the same rule of the caps: from 0 to the
default lowers them, up to 3 times the default raises them with `max_unblocks_per_pr_until` or
`max_unblocks_per_day_until`, its expiry, at most 7 days ahead, in the local overlay only.
`control_plane_decisions` (true or false, default false, #1063, ADR 0013, precision of point 2)
admits the [delegated decisions of the assistant](#the-control-plane-app), the `/devloop decide
<text>` of the app of the control plane on an issue, in the prompts of the readiness check, of the
implementer, of its fixes and of the reviewers; a switch of its own, apart from `control_plane`, it needs
`[apps.control-plane]`.
`merge_trust_paths` (a list of paths, files or directories ending in `/`,
default empty) may only add to the trust rule of the code, `TRUST_RULE_PATHS` in
`devloop/supervision.py`, whose paths a delegated merge touches only for a PR faithful to a
decision of the operator (#944, ADR 0013, point 1b), and never in the files of the delegations
(`DELEGATION_PATHS` and `devloop/supervision.py`). A value that is not a
whole number from 0 (from 1 for the `capacity_` keys) to its cap, a `rounds`, `retry_own_prs`,
`budget`, `capacity`, `merge`, `control_plane` or `control_plane_decisions` that is not a
boolean, a `merge_trust_paths` that is not a list of paths, `capacity` on without `[report]
issue`, `merge` on without `review_policy.advisory_reviewer`, `control_plane` or
`control_plane_decisions` on without `[apps.control-plane]`, a raise of
`max_merges_per_day`, `max_authorizations_per_day`, `max_unblocks_per_pr` or
`max_unblocks_per_day` that breaks the rule of the caps, or an unknown key, stops devloop at startup; at a reload of the running loop the previous
configuration stays.
`[review_policy]` sets the
[review level](#review-level-and-policy-receipt): `default_level` (1 or 2, default 1), the level
`label` (default `reviews:2`), `sensitive_paths` and `sensitive_path_lists`; changing any of them,
or the reviewers of the pool (their order, app, kind, model, effort, `review_args`,
`fallback_models` or, when they have one, their [grade scale](#model-and-effort-by-grade)),
changes the policy version, so pending approvals need a new review.
`advisory_reviewer` (empty by default: off) names the agent of the
[advisory review](guide.md#advisory-review-for-the-operator) of a PR in
`agent:needs-operator` (#369); it may be the implementer, and an agent that is not configured,
or a value that is not a string, stops devloop at startup. It counts for no quorum, so it is
not part of the policy version: turning it on or off voids no approval. The local overlay
turns it on. `findings_reviewer` (empty by default: off) names the
[findings-only reviewer](#findings-only-reviewer) of level 2 (#416), outside the pool and out of
the policy version too. `second_reviewer` (`parallel` by default, `sequential` or
`parallel_cancel`) decides [when the second reviewer starts](#when-the-second-reviewer-starts)
(#521); any other value stops devloop at startup, and a value other than `parallel` enters the
policy version. The [project file](#project-file) (ADR 0006, R2) sits between the installation's
file and the overlay.

Each PR records its implementer and the first reviewer of the pool when it is opened, so
changing the roles does not affect the level-1 reviewer of open PRs. If the recorded reviewer is
no longer configured, the first of the pool takes over, but never the agent that implemented the
PR: without an independent reviewer, or if the PR's implementer is no longer configured, the PR
goes to `agent:needs-operator`. The level-2 pair always comes from the current pool.

Agents run headless: `claude -p`, `codex exec`, `agy --input-format stream-json`, each with
its prompt on standard input and with the schema in
[`devloop/schemas/`](../../devloop/schemas/). Implementers edit only their worktree; the
dispatcher process does every commit, push and GitHub write, with the identity of the actor
it acts for.

A reviewer does not run in the PR worktree but in a disposable copy of it: a detached worktree
at the same commit, `pr-<n>-review`, which shares the repository's refs (so
`git diff origin/main...HEAD` works) and is removed after the review. The tests the reviewer runs
can therefore write files and temporary directories. With [`[prepare] cmd`](#preparing-the-worktree)
the copy gets the project's dependencies before the review turn, from the dispatcher, with the
network of the local tests: codex reviews without network, and needs them there. After the
review the dispatcher checks that the PR worktree is still at the reviewed commit with no change
and no new file, not even an ignored one, except the ignored files under `[prepare] outputs`;
otherwise the verdict is discarded and the PR goes to `agent:needs-operator`.

| Reviewer | Sandbox |
|---|---|
| codex | `workspace-write` sandbox: writes only in the copy and in the temporary directory, no extra `writable_roots`, network disabled |
| claude | no edit tools; Bash limited to `git diff`, `git log`, `git show` and `python3 -m unittest tests.*` (`review_args`) |
| agy | `plan` mode; commands limited to `review_commands` (see [agy permissions](#agy-permissions)) |

Only codex has an OS-level sandbox. claude and agy are limited by their tools and modes, not by
the system: the tests they run can still reach the network and write outside the copy, as any
code running as the same user: the [agent user](#agent-user), when there is one, which cannot
read the keys nor `state_dir`. For them, the copy and the final check catch writes to the
reviewed tree, not access to the rest of the system. With the network disabled, codex cannot run tests
that open TCP sockets, even on loopback.

### Notify

The [notices to the operator](guide.md#notices-to-the-operator) (#593), two keys of the overlay
only (the project file cannot have them):

| Key | Default | Meaning |
|---|---|---|
| `[notify] backend` | unset: no channel | the channel of `devloop notify`: `"telegram"`, or `"mailbox"`, `to-operator/` of the mailbox between the roles (#1050) |
| `[notify] chat_id` | required with `telegram` | the number of the chat of the operator with the bot (negative for a group), or the `@name` of a channel |
| `[notify] token_file` | required with `telegram` | the absolute path of the file of the bot's token, in the key_dir of devloop's user: a regular file, not a link, of that user, mode 600 (`check-host.sh` checks it); never the token itself |
| `[notify] mailbox` | required with `mailbox` | the absolute path of `host/mailbox.sh` in the root copy of `ops/` of the supervisor, `$SUPERVISOR_OPS_DIR/host/mailbox.sh` (`check-host.sh` checks it) |
| `[notify] interval` | `900` | the seconds within which the same notice, by key, is not sent again; a whole number of at least 1 |
| `[notify] queue_stopped_minutes` | `120` | the minutes of a stopped queue (ready issues that nothing blocks, no turn nor PR in progress) before its notice in the mailbox (only with the backend `mailbox`; with `telegram`, a line in the log) (#1051, [guide](guide.md#the-notices-of-the-queue)), and of a blocked backlog (no turn in progress nor ready issue that may start, admitted work blocked) before its notice, at most once per UTC day for the same block (#1127), and of a saturation of the queue (admitted work impeded by a common block of capacity or of CI) before its urgent notice and its line in the stream of the events, at most once per UTC day for the same cause (#1156); a whole number of at least 1, also without a channel |
| `[notify] authorization_cap_notices_per_day` | `1` | the notices (activation and reopening) of the cap of the authorizations of the supervisor per UTC day and project, in the mailbox (only with the backend `mailbox`; with `telegram`, a line in the log) (#1051); the resolution is outside the limit; a whole number of at least 1, also without a channel |
| `[notify] escalation_hours` | `12` | the hours beyond which an issue or a PR in `agent:needs-operator` is told to the operator in the mailbox (only with the backend `mailbox`; with `telegram`, a line in the log), as the condition `operator-escalation` ([guide](guide.md#the-waits-of-the-operator), #1052); a whole number of at least 1, also without a channel |
| `[notify] host_step_hours` | `24` | the hours beyond which a step on the host that holds the auto-pin, its merge confirmed, is told to the operator in the mailbox (only with the backend `mailbox`), as the condition `host-step-pending` (#1052); a whole number of at least 1, also without a channel |
| `operator_mentions` | `[]` | the GitHub logins, without `@`, that the dispatcher mentions in the comments that ask the operator for a decision, independent of `trusted_users` |

A value that is not valid, an unknown key, a backend other than `telegram` and `mailbox`, or a
key of the other backend stops devloop at startup. `devloop notify` itself reads `[notify]` from the overlay alone (with `repo` and
`language`, else the `language` of the project file beside it), so that a configuration that
does not load, the most common cause of a refused start, still has its channel; there a
`[notify]` not valid is a line in the log and no channel.

```text
devloop notify [--key KEY] "<message>"     # exit 0: sent, within the interval, or no channel; 1: failed
devloop notify --test                      # whatever the interval; exit 1 also without a channel
devloop notify --service-failed PROJECT    # the notice of the OnFailure= unit of the service (#1175: the key of the stop)
devloop notify --sentinel-failed PROJECT   # that of the sentinel of the roles at rest (#684)
devloop notify --require-channel ...       # exit 1 also without a channel (#1050: the watchdog's notice)
devloop notify --condition C [--issue N | --pr N] "<message>"  # under the key of devloop's episode (#1120); exit 3: no key shared, nothing sent
```

A key has letters, digits and `_ . : @ / -`, at most 100 characters; without `--key` it is the
hash of the message. The state is `notify-state.json` (mode 600) in the state_dir beside the
overlay, under `notify.lock`: written before each attempt, a failed one too, with the keys of
the last interval only. A state that cannot be read or written lets the notice go, with a line
in the log: a notice lost is worse than one repeated. The text starts with `devloop <repo>:`
and is cut at 3500 characters. The Telegram backend sends one `sendMessage` with a timeout of 15
seconds and never reads the messages of the bot; an error is logged by its HTTP status or its
class, never with its text, which may hold the URL and so the token. The keys devloop uses:
`run-stopped:-:<episode>` and `service-failed:-:<episode|->` (#1175, *the episode of a stop*
below), `run-refused`, `alert-issue:<N>`,
`sentinel-failed:<project>`, `rest-hold`, `rest-unreadable`, `test`, the notices of the queue
(#1051, `queuenotice`, in the mailbox only, with their envelope) `queue-stopped:-:<episode>`,
`authorization-cap:-:<episode>`, `queue-blocked:-:<episode>` (#1127; the same while its blocked
work changes and the stop lasts, #1209), the episode being the time it began,
and `queue-saturated:-:<cause>.<since>` (#1156, the only urgent one, the cause `max-parked-prs`,
`max-open-prs`, `ci-artifact-quota`, `ci-infrastructure`, `ci-unverified` or `ci-queued`), their state in
`queue-notices.json` of the state_dir, and in the mailbox only (#1052)
`operator-escalation:<issue-N|pr-N>:<since>` and `host-step-pending:pr-<N>:<at>`, whose
episodes are in `operator-waits.json` of the state_dir, and in the mailbox only (#1097) the
notices of the quota `<kind>:-:<group>.<since>`, the kind `quota_week`, `quota_short`,
`quota_exhausted` or `quota_stale` ([alerts of the quota](#alerts-of-the-quota)), whose
episodes are in `quota-alerts.json`; the roles use
`<role>:<topic>`; the host `roles-stopped:<project>:<since>` (the watchdog of the roles) and
`maintenance-expired:<project>:<start>`.

**The key shared with the supervisor** (#1120, `sharednotice`). The control plane groups the
envelopes by host, project and key, so a message of the supervisor about a block that devloop
also tells takes devloop's key: `devloop notify --condition C "<message>"`, with `C` one of
`operator-escalation` (with `--issue N` or `--pr N`), `host-step-pending` (with `--pr N`),
`queue-stopped`, `authorization-cap`, `queue-blocked` and `queue-saturated` (with neither; for
the last, of the class urgent, the episode that began first when more causes saturate the queue
at once, #1156). devloop reads the open
episode of that condition, and of that issue or PR, from its own state, the authoritative source,
and never writes it: `operator-waits.json` for the first two (the episode the dispatcher records
at the first tick that sees the label or the hold, a reopening when it marked it so),
`queue-notices.json` for the others (the open episode, with its event; a state written before
#1120 counts as an activation, and an episode of the cap or of the blocked backlog that does not
say whether its notice went counts as held back). A wait of the operator told this way, maybe
before the threshold of the reminder, is recorded in `operator-waits-told.json` of the state_dir,
which the dispatcher reads at each tick: the end of that episode sends its resolution, and the
next one on the same issue or PR is a reopening; the reminder keeps its threshold. The read of
the episode, the send and the record hold `operator-waits-told.lock` of the state_dir, which the
tick of these reminders holds too, from its read of the record to its save: an end of the block
seen meanwhile waits for the record, and is never dropped as untold. The message
goes with the `Notice` of the dispatcher for that episode and event, so with its key and its
metadata, and with the deduplication of every notice (the same key and event once per
interval); the time of the send is never the episode. An episode whose own notice a daily limit
of devloop held back (the cap of the authorizations, the same blocked backlog the same UTC day)
sends nothing, with exit code 0 and a line in the log.
Without an open episode, with a backend other than `mailbox` or without `[notify]`, nothing is
sent and the exit code is **3**: the supervisor uses its free path, `mailbox.sh send --to
operator`, as before. `--condition` takes a message and neither `--key` nor `--require-channel`.

**The episode of a stop** (#1175, `stopnotice`). The loop stopped by three failed ticks and the
`OnFailure=` unit of its service tell the same stop, both urgent, under keys with the form of the
identity, so that the reader of the mailbox keeps their class. The episode is the execution of
`devloop run`: `<seconds>-<token>`, the seconds of the epoch of its start and a random token
(two executions that begin in the same second have distinct episodes), recorded in
`run-episode.json` of the state_dir when the loop starts or a start is refused, never the time
of a send; a start refused because another dispatcher holds the lock of the state_dir leaves
the record of that execution as it is. A restart is a new execution, so a new stop has a new
key. The loop tells its stop under
`run-stopped:-:<episode>` and records it, with whether its notice went. `devloop notify
--service-failed` reads that record: after a stop told, it sends under the same key, with the
condition `service-failed`, so within the interval nothing more (one notice) and after it the
reader adds it to the same item; after a stop not told (a failed send) or an execution that did
not stop so (a crash, a refused start), under `service-failed:-:<episode>`, its own item; without
a record that can be read, under `service-failed:-:-`, once per interval. `--key` still replaces
the key. A record that cannot be written is a line in the log, and the notices go all the same.

**The mailbox backend** (#1050, [guide](guide.md#the-mailbox-channel)). devloop's user runs
`sudo -n -- /usr/bin/bash <copy>/host/mailbox.sh send --to operator` of the copy of
`[notify] mailbox`, the exact command of its rule in `ops/host/sudoers-supervisor` (as root;
the script reads the `params.env` of the copy), with the notice on stdin, in `/`, with a
timeout of 60 seconds; before, it
checks that the copy, its `host/`, the script, `lib.sh` and `params.env` are root's, not links and
not writable by the group or the others, and runs nothing otherwise. A refusal of the script (a
text with a key or a token, a box it cannot write) is a failed send, with the last line of its
error in the log. The script admits devloop's user (`DEVLOOP_USER` of its parameters, as
`SUDO_USER` of root) for `send --to operator` from stdin alone, and nothing without sudo:
devloop's user has no ACL on `to-operator/`, and the published message is root's, 640 of the
group of the mailbox. The message is the line of the
script (`Da: devloop (devloop notify), progetto …`), an empty line, then the **envelope**,
version 1: one line `<name>: <value>` per metadatum, an empty line, the text (cut at 3500
characters, without the prefix `devloop <repo>:` of Telegram):

```text
devloop-notice: 1
event: activation | resolution | reopening
class: urgent | ordinary
project: <repo>
condition: <condition>
subject: issue #<N> | PR #<N> | not available
episode: <episode> | not available
notice: <key of the notice>
stopped: <what is stopped> | not available
since: <UTC time> | not available
unblock-action: <the action that unblocks it> | not available
unblock-by: <who can take it> | not available
self-unblock: yes[, <when>] | no | not available
delivery: <key>             (only when the notice has one)
correlation: <key>          (only when the notice has one)

<text>
```

The identity of a notice is the project, the condition, the issue or PR and the episode: with
its metadata (`notify.Notice` in the code) its key is `<condition>:<issue-N|pr-N|->:<episode|->`,
and the age of the condition is never in it. Activation, resolution and reopening are distinct
events: an event other than the activation is deduplicated under `<key>@<event>`, so each comes
once per interval. A free message (a key, or none) keeps its text: the condition is the first
part of its key (`message` without a key), the subject is known only for `alert-issue:<N>`, the
class is `urgent` for `run-stopped`, `run-refused`, `service-failed`, `sentinel-failed`,
`roles-stopped`, `maintenance-expired` and `rest-unreadable`, `ordinary` otherwise, and the
metadata it does not have are `not available`. The line `correlation`, the last one, is only in
a notice that has one: a key the same in every project for the same cause outside them, today
`quota/<group>` of the [notices of the quota](#alerts-of-the-quota) (#1097), never part of the
identity. The line `delivery`, before it, is only in a notice that has one: a key the same in
every copy of one event and distinct at each re-arm of it, today `<key>@<event>.<n>` of the
notices of the quota, so that a copy told again after a stop between its send and its record is
recognized and kept once; never part of the identity either. No name of a line ends with a word of a secret
(key, token, …), which the script would refuse. Telegram keeps the text alone, as before.

`devloop run` writes the backend in the file `notify` of the stream of the events (`mailbox`,
`telegram` or `none`), for the watchdog of the roles, which does not read the overlay: with
`mailbox` the watchdog leaves its notice to `devloop notify`, and the devloop command of the host
(`watchdog alarm`) sends it with `--require-channel`; when that does not deliver, or the overlay
has no `[notify]` any more, it runs `role-watchdog.sh` of the copy `WATCHDOG_OPS_DIR` as the
watchdog, with `DEVLOOP_WATCHDOG_MODE=fallback`, which writes the notice in `to-operator/` once
(the file `operator-box` of the state of the watchdog). At the switch of the overlay to `mailbox`,
before `devloop run` writes it in the stream (#1171), the watchdog still writes its notice itself
and marks it in `operator-box` as written by the check (`<since> controllo`; the fallback writes
`<since> ripiego`): `watchdog alarm`, which reads the overlay, then does not run `devloop notify`
within the `interval` of `[notify]` from that `<since>`, so the notice is in `to-operator/` once;
after it, `devloop notify` repeats it with the same key, as always.

`devloop status` shows the channel and `operator_mentions` (`notify: …`, `operator mentions:
…`).

### The stream of the events

`devloop run` is the one reader of GitHub of a project on the host (#683): a thread of the loop
reads it every 60 seconds, during a long action too, as [`devloop
watch`](guide.md#waking-the-supervising-agent) does, and writes what it finds to the stream of
the events, the directory `events/` of the `state_dir`. The wake-ups of the roles
(`ops/host/role-wait.sh`) read it instead of running `devloop watch`; `devloop watch` stays on
GitHub, with its options and its state file. The producer knows no reader, and the readers
cannot write it. No key configures it. Besides the reads, the ticks of the same loop append the
opening and the end of each [saturation of the queue](guide.md#the-notices-of-the-queue)
(#1156), with the key of its urgent notice: `queue-saturated:-:<cause>.<since> (activation)
urgent since …; next: …` and `… (resolution): …`; one writer at a time, so the numbers stay in
order, and these lines do not wake the loop itself. One that cannot be written stays in
`queue-notices.json`, with those after it, and is written again at the next ticks, in its order.

| File | Content |
|---|---|
| `events.log` | the current segment, in append only: one line per event, `<n> <YYYY-MM-DDTHH:MM:SSZ> <line>`, with a number that grows by one at each event and goes on across the segments and the restarts, the UTC time it was written and the line of `devloop watch` (labels, `operator reply`, `watch error:`, the routine of #682, …), on one line |
| `events.log.1` | the previous segment: before a line would take `events.log` past **10 MiB**, `events.log` becomes `events.log.1`, which replaces the one before it. At most two segments, about 20 MiB, are kept |
| `alive` | the sign of life: the time (seconds since the epoch) of the latest complete read of GitHub that succeeded, with or without events, replaced atomically |
| `id` | the identity of the stream, written when it is created: a reader whose cursor names another one knows the stream was replaced |
| `alert_issue` | the issue of the alerts of the loop (`[run].alert_issue`), written at the start of `devloop run`, an empty line without one. The sentinel of the roles at rest (#684) read it to tell the diary of the coordinator from the comments that wake the supervisor; since #991 it serves the supervisor only, and no script of `ops/` reads it |
| `hold` | the work with a role at rest (#684, [the roles at rest](#the-roles-at-rest)), only while there is some |
| `queue` | the queue of the latest tick, `<since> <queue>` (#685, [the roles at rest](#the-roles-at-rest)): the watchdog of the roles tells it during the pause of the operator |

Each line is one `write` of an append-only descriptor, written before the state of the
loop's watcher (`run-watch-state.json`) is saved: an interruption in between repeats an event at
the next read, never loses it. A reader takes only the lines that end with a newline; a line left
half-written by a crash is removed at the next start, and one left by a write that failed (a full
disk) is cut back at once, or before the next write, so the next line never joins it. The files are created 640, the directory
750, of devloop's user. `setup-supervisor.sh` gives the user of the
role a read-only ACL on the directory (`r-x`, and the default `r--` that each new segment
inherits) and on its files, per project: a role user shared by several projects (#643) gets it
on the stream of each project it serves, from the setup of that project. `check-host.sh` checks
that only devloop writes the stream and that the roles of the project read it.

The wake-up of the supervisor, the only role it serves (#991), keeps its cursor, the number of
the last event it read, in its own state, `~/.local/state/devloop-supervisor-wait/<project>/` of
the user of the supervisor (`_default` without `PROJECT`): one per project. Without a cursor it
makes a base at the end of the stream (`flusso: base …`, which wakes nobody). When the stream was
replaced, or the events after the cursor are no longer kept, a `flusso:` line says so and it goes
on from the first event still kept: no event is lost in silence. The warning of the stopped
stream (`eventi fermi:`) was the retired coordinator's wake-up, and left with it (#991)
([ops/README.md](../../ops/README.md#10-coordinatore-facoltativo)).
A stream that cannot be written is a line of `run.log` (`events: …`); the loop goes on, but the
read is not confirmed: the state of the watcher is not saved and the sign of life not renewed, so
the same events are written at the first read after the stream recovers. A restart of the loop goes on from `run-watch-state.json`:
what changed while the loop was stopped is written as events, not swallowed by a new baseline.
The wake-ups read the two segments together and check them (the inodes of their names, the
numbers without gaps): a rotation during the read makes it try again, and a cursor never moves
past an event still kept that it did not give.

### The roles at rest

A role with nothing to do at the end of its turn rests (#684; [ADR 0002, precision of
2026-11-26](../adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-26-il-riposo-dei-ruoli-684)):
`ops/host/role-wait.sh --rest` declares its state `<rest_dir>/<role>` and holds a lock, and the
sentinel of the roles wakes it ([ops/README.md](../../ops/README.md#10-coordinatore-facoltativo),
"Il riposo dei ruoli"). Two keys of `[run]` of the host's overlay (the project file cannot have
them) tell `devloop run` about it:

| Key | Default | Meaning |
|---|---|---|
| `[run] rest_dir` | unset: the loop never looks at the rest | the absolute path of the directory of the rest of the roles, `$COORDINATION_DIR/rest` of the host, which devloop's user reaches with a traversal ACL |
| `[run] rest_wake_timeout` | `300` | the seconds after the first time work is held after which the operator is told, a whole number of at least 1 |

With `rest_dir`, while a role (`supervisor` or `coordinator`) has its state there, a tick of
`devloop run` or `devloop tick` starts no readiness check and no implementation: the plan keeps
every other action, and the held ones start at the first tick after the rest ends. While a role
rests and there is work, the loop writes it to `events/hold` of the `state_dir`, `<since> <roles>
<work>` (640, so the read-only ACL of the stream of the events applies): `held: …`, the actions
it holds, and `queue: …`, the queue of the tick (the ready issues, those blocked by a
prerequisite included, the issues being worked on and the open PRs, at most ten named), since a
role does not rest with any of them. The sentinel wakes the roles at rest on it, and the watchdog
of the roles reads it; a tick without work, or without a role at rest, removes it. While work is
held, each wait of the loop looks at the rest every second and ends as soon as no role rests.
After `rest_wake_timeout` seconds from the first time work was found the loop tells the operator
once, with the key `rest-hold` of `devloop notify`, and goes on holding: no new work starts while
a role rests. A rest that cannot be verified (`rest_dir` missing, or a directory devloop cannot
read) is not taken for no rest: the work stays held, `unknown` stands for the roles in
`events/hold`, and the operator is told once, with the key `rest-unreadable`, until the directory
can be read again. A dry run and `devloop status` show the plan without the hold. A value that
is not an absolute path, or a timeout that is not a whole number of at least 1, stops devloop at
startup.

Only the rest of a role turned on counts (#751): the supervisor with `[roles.supervisor]` as a
table, the coordinator with `[roles.coordinator]`. The state of rest that a role turned off left
in `rest_dir` holds no work, and devloop does not remove it. At its start `devloop run` writes the
roles turned on to `events/roles` of the `state_dir`, `supervisor=on|off coordinator=on|off`
(640, like the other files of the stream), for the watchdog and the sentinel of the roles, which
do not read the overlay ([guide](guide.md#role-setups-of-a-project)); a failed write is logged,
and the loop goes on.

With `rest_dir`, each tick also writes the queue of its snapshot to `events/queue`, `<since>
<queue>` (the same items as `queue:` of `events/hold`, the time alone with an empty queue), with
the time it was first that queue, whether or not a role rests: during the pause of the operator
the watchdog of the roles tells it as the work that waits. The pause of the operator (#685,
[guide](guide.md#the-pause-of-the-operator)) is the file `pause` of `rest_dir`, `<start> pausa`,
which only the devloop command of the host writes, as root (`pause`), and removes (`resume`):
only a regular file of root counts, not a link nor the file of a role. While it is there `devloop
run` exits at once, without a tick, as with the `STOP` file, and a loop that sees it begin stops
after the tick in progress.

### Project file

The project file (ADR 0006, R2) holds what belongs to the managed repository: its facts and the
restrictions it adds. It is `<state_dir>/project.toml`, on the host, beside the
[local overlay](guide.md#local-config-as-an-overlay) and with the same permissions (readable only
by the dispatcher's user). The operator writes it; devloop never reads it from the managed
repository, a PR branch, the worktree of a turn or the pinned copy. The
[launcher](guide.md#launcher) passes it with `--project-config` when it exists, and devloop
refuses, at startup, a `--project-config` that is not `<state_dir>/project.toml`, that the
managed repository tracks, or that is a symbolic link or has other hard links; a `state_dir`
reached through a link is refused when the file it leads to is tracked by the git checkout that
holds it (a worktree, another clone). The file is read without following a link, at the start
and at each reload, and each reload checks it again before reading it. Without the file the
configuration is the installation's with the overlay, and the policy version has no hash of a
project file.

**devloop's own project file** (ADR 0006, R3). The installation's `devloop/config.toml` holds no
fact nor restriction of a project: this repository's, as they were in it before R3, are in its
project file, of which [`ops/host/devloop/project.toml`](../../ops/host/devloop/project.toml) is
the example the operator copies to the host. The code has no default of this repository for them
either: no `sensitive_paths` and no `sensitive_path_lists` by default, and `[pin]` watches
`devloop/`, `core/` and the lists of the configuration. This repository's overlay gains
`write_commands` and `review_commands` of agy ([`ops/host/devloop/overlay.toml`](../../ops/host/devloop/overlay.toml)):
the commands agy had by default from the `test_cmd` of `config.toml`, which the overlay alone
admits now. Since R6 the overlay holds `repo`, `trusted_users` and `[apps]` too, which
`config.toml` no longer has ([GitHub identities](#github-identities)): the installation holds
no value of this repository's project. Without a project file, or a `test_cmd` in the overlay, devloop stops at
startup: `test_cmd` is required; so it does without `repo` or `trusted_users` in the overlay.
Since R5 the rules of this repository's test selection and the format of its CI logs are its project
file's `[tests]` too ([Local tests](#local-tests)).
`ops/host/devloop/check-equivalence.py` compares two installations on a
host (the one of before R3 with its overlay, the one of R3 with the project file and the
overlay; with `--before-project`, an installation of R3 or later with its project file, as for
R5): the values of the configuration key by key, the rendered prompts and the test modules
`local_tests` selects. An installation of before R5 had its selection and its format in the
code: its `tests` are those built-in values, and its own code selects the modules
([ops/host/migrate.md](../../ops/host/migrate.md#test-di-ssdlc-nel-file-di-progetto)). The hash of the project file is left out, since it is in the policy
version by construction: the version is compared without it. It exits with 0 when the two are
equivalent, 1 when they differ, 2 when a side does not load; it writes nothing, not even byte
code, so the operator runs it as root
([ops/host/migrate.md](../../ops/host/migrate.md#migrazione-di-r3-su-un-host-attivo)).

**Precedence:** installation (`devloop/config.toml` of the pinned copy) < project file <
overlay. The schema is closed, and a key outside it stops devloop at startup with a message that
names it (a key of the overlay is told so: `set it in the local overlay`):

| Kind | Keys | How it composes |
|---|---|---|
| Facts | `test_cmd`, `local_tests`, [`[tests]`](#local-tests), [`[prepare]`](#preparing-the-worktree), [`[test_cost]`](#cost-of-the-local-tests), [`[quota]`](#alerts-of-the-quota), [`[playwright]`](#browsers-of-playwright), `language`, `priority_labels`, `[docs.map]`, `[prompts]` ([data in the prompts](#project-data-in-the-prompts)) | replace the installation's value (`[docs.map]`, `[tests]`, `[prepare]`, `[test_cost]`, `[quota]`, `[playwright]` and `[prompts]` merge key by key); the overlay replaces them in turn |
| Restrictions | `protected_paths`, `blocked_labels`, `[review_policy] sensitive_paths` and `sensitive_path_lists`, `[review_policy.zero] checks`, `[merge] operator_only_paths`, [`[integrity]`](#integrity-check-of-the-diff) `test_paths`, `rules` and `thresholds` | only add: the entries of the installation and of the overlay (or the code's default) stay, those of the project file that are not there follow. An empty list removes nothing. `[review_policy.zero] checks` only add to the checks of the installation and the overlay: the project file never turns level 0 on, and a check with none below stops devloop |

Every other key, the trust keys (`repo`, `trusted_users`, `[apps]`, `[merge] mode` and
`supervisor_escalations`, roles, review
levels, the level-0 allowlist, the agents and their permissions, `[budget]`, `preflight`,
`conclave`, `[delegations]`), the limits and `state_dir`, is the overlay's alone. The
`test_cmd` and the `[tests]` of the project file are the dispatcher's, never a permission of the
agents: the default commands of agy (`write_commands` and `review_commands`, see
[agy permissions](#agy-permissions)) still derive from the `test_cmd` of the overlay, or of the
installation without one there; the overlay alone admits the project's test command. The lists of
`sensitive_path_lists` the project file adds are read from the pinned copy, as those of the
installation: `devloop pin` extracts them, and checks the copy with the project file of the
`state_dir`. A copy whose code cannot read the project file is refused while there is one.

The SHA-256 of the file is part of the [policy version](#review-level-and-policy-receipt), and
so of every receipt: any change of the file, a comment too, voids the approvals of the open PRs,
as a change of the configuration does. `devloop run` reads it again before each tick, with the
other files ([Changes while the loop runs](guide.md#changes-while-the-loop-runs)): a new key of
it applies at the next start, but for the keys read at each tick, a file that does not load leaves the previous configuration in
use. A file created while the loop runs is read at the next start.

A copy that reads `[prompts]` or `[tests]` from the project file still starts when neither the
project file nor the overlay sets them, with its prompts or its test selection degraded: at the
start of `tick` and `run`, and at each reload, devloop says so in the log and, once for each set
of missing tables, on `[run].alert_issue` (#462, [Step on the host](guide.md#step-on-the-host)).
For `[tests]` the warning names the local tests in use: with `local_tests = "full"` or `"none"`
nothing changes for them, with `"changed"` the fallback to `"full"`, and what the CI logs lose
(#1172); at a reload that removes `[tests]`, it also names the test modes still in use until
the restart that applies those effects.

**Facts of the repository.** The managed repository holds no file of devloop's configuration.
Its facts are the files the agents already read in their worktree (`AGENTS.md`, the README,
`pyproject.toml`, `package.json`, …), untrusted input: the dispatcher never reads them to decide
or to run anything. What the dispatcher uses (the test command and the selection of the tests,
`[docs.map]`, the restrictions) comes only from the host; a command derived from the repository
runs only inside an agent's turn. The commands the dispatcher runs, such as `test_cmd`, still
run the repository's code in its worktree, as before.

**Trace of the configuration.** At each start of `tick` and `run`, and at each reload of `run`
that finds the files changed, the dispatcher records in its [journal](protocol.md#turn-journal)
a `config` event: the SHA-256 of the overlay and of the project file, that of the effective
configuration, and the trust keys whose value changed since the previous one, with the value
before and after. The trust keys are `repo`, `base_branch`, `state_dir`, `source`, `test_cmd`,
`trusted_users`, `preflight`, `conclave`, `[roles]`, `[agents]`, `[apps]`, `[merge]`,
`[review_policy]`, `max_review_rounds`, `max_requested_fix_rounds`, `protected_paths`,
`blocked_labels`, `[budget]`, `[delegations]`, `[agent_user]`, `[pin]`, `[prepare]` and `[integrity]`. The start records the files the dispatcher was
built from, as they were read, never a second read of them. Its log says the same. A start whose
record cannot be written stops devloop.

### Project data in the prompts

The prompts of `devloop/prompts/` are templates of the installation (ADR 0006, R4). The text that
belongs to one project is data of its [project file](#project-file) (or of the overlay), in the
`[prompts]` table; the rules around it (permissions, verdicts, what an agent does not do, the
decisions reserved to the operator) stay in the templates. Each key is optional:

| Key | What the prompts do with it |
|---|---|
| `instructions` | What the agents read before an implement, preflight, review, advisory review or conclave turn: a list of Markdown fragments, joined as an English list (`` ['`AGENTS.md`', 'the README section "Developing devloop"'] `` gives ``Read `AGENTS.md` and the README section "Developing devloop" ``). devloop does not check that a section it names exists: the text goes in the prompt as it is |
| `[[prompts.conditional]]` | Groups of fragments that the turns of preflight, implement, review, fix and sync read only when the issue, or its PR, meets their condition ([conditional instructions](#conditional-instructions)) |
| `fix_instructions` | The same, before a fix or a sync |
| `module_test_cmd` | The command that runs one test module, written with a placeholder name for the module (this repository's: `python3 -m unittest discover -s tests -p 'test_name.py'`): implement, fix and sync ask to run the pertinent modules one at a time with it, and never the full suite (`test_cmd`) |
| `module_test_helpers` | The directory of the helpers the test modules import, which that command still lets them import (needs `module_test_cmd`) |
| `[prompts.adr]` `dir`, `decided`, `open_value`, `open_choice` | The preflight's rule on the ADRs: a decision recorded under the heading `decided` of an ADR in `dir` on the base branch is the operator's and not a gap, while a point the ADR leaves open (`open_value`, `open_choice`: the words that mark a value and a choice still open) settles nothing. The four keys go together, and `dir` must be in `[merge] operator_only_paths`: the rule holds only because the operator alone merges that directory. The reviewers get the same decisions (#942): the sections under the heading `decided` of each ADR in `dir` that the issue cites by its path, read on the base branch and never in the PR, under "Decisions of the operator in the ADRs the issue cites" ([guide](guide.md#changes-to-the-trust-policy)) |

A key that is missing drops, whole, the sentence that names it: no instruction to read, no
command for one module (the agent is still told not to run the full suite), no rule on the ADRs
(the preflight is then stricter: a decision in an ADR does not settle a gap, and the review
prompt has no section with the decisions of the ADRs). Every value is one
line of text, not empty and without spaces around it; a value that is not, an unknown key, an
incomplete `[prompts.adr]` or a `dir` outside `operator_only_paths` stops devloop at startup.
`prompts.adr.dir` is also refused under the reserved CLI configuration paths.
A value is put in the prompt as it is, never read as a template. The installation's
`devloop/config.toml` has no `[prompts]`.

#### Conditional instructions

`[[prompts.conditional]]` (#1074, a fact of the project file or of the overlay, which replaces the
whole list) declares groups of instructions that a turn gets only when the issue needs them, so
that the rules of one part of the project (a web interface, an API) do not reach every turn.
Without the table the prompts are those of before, byte for byte. Each group has:

| Key | Meaning |
|---|---|
| `name` | The name of the group, unique, shown in the log |
| `instructions` | The fragments to read, not empty, each as a value of `[prompts] instructions` |
| `visual` | `true`: the group is active when the issue has the section "Viste visive" ([guide](guide.md#visual-references-of-an-issue)), well formed or not, with `[visual_references]` on or off; `false` by default |
| `labels` | The group is active when the issue has one of these labels |
| `paths` | Globs of repository paths (#1078): the group is active when the title or the body of the issue names a path one of them matches |

One condition that holds is enough. A group needs at least one (`visual = true`, a label or a
glob). A key that is not among these five, a glob that is not valid (below), a second group with
the same name, a group without a condition or a value of another type stops devloop at startup,
as any other value of `[prompts]` that is not valid. An example for a project with a web
interface:

```toml
[[prompts.conditional]]
name = "web"
instructions = ['`web/STYLE.md`', 'the section "Interfaccia web" of `AGENTS.md`']
visual = true
labels = ["area:web"]
paths = ["web/**", "**/*.css"]
```

**The globs of `paths`** are relative POSIX paths, their segments separated by `/`, matched
with case: `*` matches any run of characters and `?` one character, both within a segment (never
a `/`); `[...]` is a class of characters, `[!...]` its complement; `**` as a whole segment
crosses zero or more directories, so `web/**` matches `web` itself and every path under it, and
`**/*.css` every `.css` file. devloop refuses at startup an empty glob, an absolute one (`/web`),
one with a backslash, an empty segment (`web//a`, or a final `/`: write `web/**`), a segment `.`
or `..`, `**` within a segment (`web**`, `**.css`) and a class whose `[` is not closed.

**The paths an issue names** are read in its title and its body as authorized (the text of the
request, as the turns get it), never in its comments, and only where they are explicit: the
content of inline code (`` `web/app.ts` ``) and the target of a local Markdown link, an image or
a reference definition (`[the style](web/STYLE.md)`). A path counts whether it exists or not, so
that an issue may name the files it creates. devloop removes a leading `./` and a reference of
line (`web/app.ts:12`, `:12-30`, `:12:5`, `#L12-L30`; the anchor of a link). It does not read a
path in a code block, fenced or indented (as CommonMark reads it: an indented line after a
blank line, a heading, a thematic break or a fence, not one that continues a paragraph), or in
plain text, an external URL (`https://…`,
`mailto:…`), an anchor of the page, an absolute path (`/…`), a path outside the repository
(`..`), one with a space, `~`, `:` or a backslash, and, in inline code, a bare name with neither
`/` nor `.` (`` `Makefile` ``, which a link or `` `./Makefile` `` still names). A path ending in `/` is a directory: it activates a glob that
matches it or a path under it, so `` `web/` `` and `` `web/src/` `` activate `web/**`, and
`` `apps/` `` activates `apps/web/**`; a path without the final `/` is matched as it is
(`` `web` `` still matches `web/**`, never `web/*.css`).

An issue with the section "Viste visive", the label `area:web` or a path such as `` `web/` `` in
its body gets, in the turns of preflight and implement, ``Read `AGENTS.md`, the README section "Developing devloop", `web/STYLE.md` and the
section "Interfaccia web" of `AGENTS.md` ``: the fragments of the active groups follow those of
`instructions`, in the order of the table, without repeating one already listed. An issue that
meets no condition gets the sentence of `instructions` alone: a group that is not active leaves
no trace in the prompt, neither an empty sentence nor the names of its documents. The turns on
the PR get them too (below, #1075): the review after `instructions`, the fix and the sync after
`fix_instructions` (``Read `AGENTS.md` and `web/STYLE.md` before changing anything.``, or the
sentence of the fragments alone when `fix_instructions` is missing). The advisory review and the
conclave do not get them.

**The freeze.** The definitions of the groups and the groups active are chosen at the first
preflight of the request of the issue (its text and its trusted comments, the hash that binds the
readiness check), or at its first implement when the preflight is off, and kept in
`<state_dir>/conditional-instructions.json`: the implement after the preflight and every retry
of the same request get the same groups, after a restart too, whatever the labels or the table
say then. A request whose first turn ran without the table freezes an empty selection, without
reading the labels: a table added later reaches only a new request. A new request (a new text, a
new trusted comment) takes a new selection. When the file cannot be written no turn starts: a
restart would lose the selection, and a later turn of the same request could get other groups.
The step escalates to the operator, with a line in the log, and a retry runs it again once the
state directory is writable.

**On the PR.** The turns of review, fix (the ordinary one and the one asked with `/devloop fix`)
and sync of the PR of the issue (#1075) get the groups frozen for its request, with their
definitions, and add to them, cumulatively, the groups among those definitions that the PR
activates: by its diff, when a glob of `paths` matches a path the PR adds, changes or deletes
with respect to the base branch (as `git diff --name-only` lists it), or by a label of
`labels` that the issue or the PR has when the turn starts. No group goes during the life of the
PR: one that a fix leaves without the paths that activated it stays, and so does one whose label
goes. The selection of the PR is kept in `<state_dir>/conditional-instructions.json` too, under
`pr-<number>` and apart from that of the issue, at its first turn and whenever a group is added,
so that it survives a restart; from then on the PR keeps it, whatever the request of the issue
or the table say. When the issue has no selection for its request (a PR opened before #1075, or
a request changed since the implementation), the first turn on the PR freezes one on the issue
as the implement would, and the log names that turn (`frozen at the review`). A selection without groups (a request frozen without the table) is
neither kept nor logged, and the diff is not read for it: the prompts of the turns on the PR
are those of before, byte for byte. When the file cannot be written no turn starts: the PR
escalates to the operator, as for the issue, and a retry runs the step again. The visual
condition (`visual`) counts only on the issue, at the freeze: the PR does not change it.

**The log.** Each turn of preflight, implement, review, fix and sync whose selection has groups
writes in the log of the dispatcher the groups active and the condition of each, as
`conditional instructions (frozen at the preflight): web (visual, label area:web, path web/)`,
or `none active`: one `path` for each path named that activates the group. On the PR the groups
added follow those frozen, as `conditional instructions (frozen at the implement): none active;
added on the PR: web (label area:web, path web/app.ts)`, with one `path` for each path of the
diff that activates the group when it is added. A selection frozen without the table writes
nothing.

**The review of a group** (#1076). The review prompt has, after the items of "What to check",
an item for each group active on the PR, frozen or added, in the order of the table: item 13 for
the first, 14 for the second, and so on. The item names the group and its fragments, and asks
the reviewer to check the diff against its rules and to start the title of each finding of the
item with `Group <name>:` (`Group web: button without a label`). Without groups active there is
no such item, and the review prompt is the one of before, byte for byte. A blocking finding of
the item is blocking only when both these hold (the operator's decision on
[#1076](https://github.com/brushtyler/devloop/issues/1076#issuecomment-7701916858)):

- the rule is marked verifiable in a document of the group, with the convention below;
- the finding cites the file and the line that violate the rule (`file` and `line`, greater
  than 0) and the rule, in its `evidence`, as `Citation: <document> "<text of the rule>"`, the
  form of the citations of the integrity check: the path of the document, ending in `.md`, and
  at least 10 characters of the text of the rule, copied literally.

Like any other blocking finding it states the evidence of the defect in the diff
([protocol](protocol.md#structured-review)): the rule cited does not replace it. Any other
violation of the rules of a group is a non-blocking finding: devloop records as non-blocking a
blocking finding of the item without the file or the line, without the citation, or whose text
it does not find in a verifiable rule of the cited document as the base branch has it (never as
the PR has it), and the note of the review says so. The same holds for a finding of the item
with `security: true`, unlike a finding without evidence (#481): the decision makes a violation
of the rules of a group blocking only on both conditions, and the item asks the reviewer to
report a defect of security under the other items. A finding whose title does not start with
`Group <name>:` of an active group follows the ordinary rules; when the names of two active
groups start the same way (`web` and `web:a11y`), the title belongs to the longest name it
starts with.

##### Verifiable rules

The documents of a group are the repository files its fragments name, in inline code or as the
target of a local link (`` `web/STYLE.md` ``, and `AGENTS.md` for `` the section "UI" of
`AGENTS.md` ``), as for the paths an issue names; a directory names none. In a document, a rule
is verifiable when a line of its own right below its text says how it is verified, `Verifica:
<how>` or `Verification: <how>`, with something after the colon:

```markdown
- Every button has a label that a screen reader reads.
  Verifica: test
```

The rule is the text of the lines right above the mark, back to a blank line, a heading or the
line that opens the list item they are in, without the list marker and with the whitespace
collapsed; a citation quotes it, whole or in part. A mark with nothing above it, one in a code
block, fenced or indented, and a rule without the mark below make no verifiable rule; a code
block between a rule and its mark ends the rule, as a blank line does. In a list item a fence
counts from the column of the content of the item, as in CommonMark, so an example fenced in a
nested item is a code block even four columns or more from the margin, and so is one whose
fence opens on the line of the marker of the item (`` - ```markdown ``). The whole document
counts, also when a fragment names only one of its sections.

In a template a sentence of the project is an optional span, `{{?name:text}}`: `text` when the
value `name` is not empty, nothing when it is; a span alone on its line takes the line with it.
A span whose value the dispatcher did not give is an error, never a sentence dropped in silence.

**This repository's values** are in its project file ([`ops/host/devloop/project.toml`](../../ops/host/devloop/project.toml)):
with them the prompts are the same, byte for byte, as before R4, which
`tests/test_devloop_prompt_data.py` proves against the templates of before R4
(`tests/fixtures/ssdlc-pre-r4/prompts/`), with the changes of the templates made since then
listed one by one, each with its issue (`SINCE_R4` in `tests/helpers/devloop_project.py`, such as
`host_step`, #462, with the review criterion made precise by #473 and its reference to a section
of `ops/host/migrate.md` or a script of `ops/host/`, #531, the trust policy, #472, the
evidence of a blocking finding and its dispute, #481, or the README section the instructions
name, "Developing devloop" since #797). The text of the trust policy in the review
and advisory review prompts is the installation's and does not change; the readiness check gets
the same text, read from the review prompt of the installation (#472). On a host, the project
file gains the
`[prompts]` table before the pin of R4
([ops/host/migrate.md](../../ops/host/migrate.md#dati-di-ssdlc-nei-prompt)).

### Language of the texts

`language` (a fact of the [project file](#project-file), `English` by default) is the language
the prompts ask the agents to write in, as free text. The texts the dispatcher composes itself
follow it too (#628), in the languages devloop has a translation for: Italian and English. The
value is read without case, as a name (`English`, `Italian`, `italiano`) or a tag (`en`, `it`,
`it-IT`); any other language gets the English texts. The shared catalogue is `devloop/i18n.py`.

Today these texts follow it:

- the [ledger records](protocol.md#evidence-and-telemetry) (#631): titles, notes and names of
  their fields, and `not reported` for a value nobody attested;
- the review, the fix and the readiness check (#632): the review comment or native review
  (verdict, sections, notes on the base and on the trust policy, the notice of a text cut
  short), the comment of a fix, the comment of a readiness check with its notes, and the
  dispatcher's answers to a refused `/devloop approve` and to a `/devloop recheck` that runs no
  check, with the reason it gives;
- the gaps of a readiness check that devloop writes itself (#632), when it makes the record: the
  question on a change to the trust policy that no decision covers, before the agent's reason,
  and the gap of an issue the supervisor opened (#943) that touches the trust policy without a
  trusted user's `agent:ready` nor, with `covered`, the operator's `/devloop approve` (#644)
  (that of an issue the coordinator opened left with the role, #963), and that of a section of acceptance criteria with no criterion
  devloop recognises, with its default (#878); the gaps the agent lists stay in its
  own words, written in the project's language as its prompt asks;
- the texts devloop writes in a new review record (#632), when it makes it: the note on what it
  corrected (a blocking finding without evidence, a corrected verdict, the findings it added
  from the acceptance map), the defaults of what the reviewer left out, the findings of the
  acceptance map, and the review of a CI failure with its notes;
- the [advisory review](guide.md#advisory-review-for-the-operator) and the dispatcher's summary
  of it (#632), whose titles the advisory prompt names in the same language;
- the comment of a [conclave](guide.md#conclave-on-a-block) (#632), and the reasons devloop
  writes in a new conclave record: a contribution missing (an agent failed or timed out, an
  output beyond the limits, a call started without a result, no proposal to vote on), a
  context changed, a substitute vote refused (the supervisor's always, #945) or not given by
  its deadline.
  The checks of a record read back (`consistent`) are only logged, in Italian;
- the frame of every [escalation](guide.md#escalations-to-the-supervisor) (#633): its title
  ("The operator is needed", "Serve un intervento dell'operatore" in Italian; "Escalation to
  the supervisor", "Escalation al supervisore"), the class with its description, the commands of
  the supervisor and how the operator resumes it, retry included;
- the escalations and the answers to the commands that `devloop/dispatch_supervision.py`
  composes (#633): the trace of each command on an escalation to the supervisor or to the
  operator, of a `/devloop capacity` and of a `/devloop merge-budget` on the issue of the
  summary, with their titles ("Decision of the supervisor", "Decisione del supervisore"), why a
  command does not apply and how to resume, the grants of a round or of the budget, the
  supervisor's closure of findings refused, the defaults accepted or decided, the answer to a
  command written almost in its form, on a PR or on an issue ([Commands almost in their
  form](guide.md#commands-almost-in-their-form), #899, #968), and the escalations to
  the operator they write; the note on why a non-critical escalation stays with the operator, and
  the readiness check's escalation of its defaults to the supervisor; since #672 also the
  `prerequisite` escalations and why a missing prerequisite is not added as "blocked by"
  ([Missing prerequisites](guide.md#missing-prerequisites)), whose `prerequisite` record the
  dispatcher writes in the project's language too;
- the reasons these texts take from `devloop/supervision.py`, `devloop/budget.py` and
  `devloop/journal.py` (#633): the descriptions of the classes, how a trusted user grants one
  more round, why a command of the coordinator is not delegated, the refusal of a turn by the
  budget envelope with the state of the story's budget, the extension of the envelope and why
  it is not granted, the turns that block a work (`uncertain_turn`), and the dispatcher's
  answer to a refused `/devloop reconcile` with its reason ("Reconciliation not applied",
  "Riconciliazione non applicata"). `devloop status` still shows the budget in Italian;
- promotions, merges and receipts (#634), the texts of `devloop/dispatch_merge.py`,
  `devloop/policy.py` and `devloop/receipt.py`: the promotion ("Ready for merge", "Pronta per
  il merge"), the [PR receipt](protocol.md#pr-receipt) ("Receipt of PR #N", "Ricevuta della PR
  #N") with every section, `not reported` for a value nobody attested and the state of the
  story's budget, the warning of a receipt superseded with the reasons devloop gives, the
  description of the policy receipt and of its level, the base checks of an approval given on
  an earlier base, the escalation of a level without enough reviewers and of a receipt that
  contradicts the markers, level 0 refused or suspended, a readiness revoked or suspended, the
  hold and the release, the merge and its section ("Merged by devloop", "Mergiata da devloop",
  and those of the delegated merge), a merge held by the
  labels, the alarm of a step on the host, the issue a merge closed and the escalation of an
  issue a merged PR already resolved, and the refusals and the traces of a `/devloop merge` of
  the supervisor, with their reasons: the problems of the changes under `docs/adr/`;
- the other warnings and summaries (#635): the escalations `devloop/dispatcher.py`,
  `devloop/dispatch_actions.py` and `devloop/dispatch_base.py` compose (a failed step with the
  work a timeout kept, the round limit with the reasons of each round, the tests that keep
  failing, a protected path, a lost marker, findings no one can attribute or close, a missing
  CI, an attempt that does not hold, an interrupted implementation, the implementer that cannot
  be chosen, a failed sync, a veto of the conclave), the approval found stale before a promotion
  or a merge, the tests red on the base or only on the host, the red CI of the base branch, the
  closed findings, the CI run again, the sync with how it counts against the rounds, the
  operator's merge with its reasons, a dependency cycle, an agent blocked; the sections of a pull request and of a fix that devloop adds (the coverage
  map of the acceptance criteria, the step on the host, the generated files); the alerts on
  `[run].alert_issue` (an auto-pin not done, the publications dropped, the journal near its
  limit, the missing tables of the project file, the agents without their own user, a stopped
  `devloop run`); the [daily summary](guide.md#daily-summary) of `devloop report` and of
  `[report] issue`, archives and index of the past days included; and the descriptions of
  devloop's labels, which `devloop setup` writes again.

Only the text devloop composes changes, in the language of the moment it composes it. The
values of the records stay as written, in every language: the opinions `ok`, `dubbi`,
`contrario` and the votes `APPROVA`, `BLOCCA` of the agents' schemas, the texts of the agents
(the reasons of a conclave vote, the gaps of a readiness check the agent lists) and the texts of
a record already published, such as the note of an earlier review, the reason of an earlier
recheck or of a conclave already recorded, are shown as recorded. The content of a receipt, its
digest and its `receipt` record do not depend on the language. Only these texts stay as they
are: the messages of the errors and of the local log, in English (the permission agy denied
names the command or reads `command not reported by agy`), `devloop status`, whose budget is in
Italian, and the placeholders of the [redaction](#host-details-in-the-published-texts) (`<chiave
dell'app implementer>`), which the scripts of the host write too.

What devloop reads never changes with the language: the `devloop:<kind>:v1` markers and their
fields, the `/devloop …` commands and the labels. A text that devloop recognises by its title or
a phrase is recognised in every language it has, so that a change of `language` leaves the
texts already published recognised: [`devloop watch`](guide.md#waking-the-supervising-agent) leaves out a
ledger record whose title is `## devloop ledger` or `## Registro devloop`, and the advisory
review of a head (#369) rewrites the receipt of its promotion found under the title `## Receipt
of PR #N` or `## Ricevuta della PR #N` (#634), in the language of the moment, and the
publication of the daily summary finds the index of the past days in the body of `[report]
issue` under `## Previous days` or `## Giorni precedenti` (#635), then writes the body again in
the language of the moment. The other texts are read only through their markers, never by title
or phrase: those published before a change of `language` keep counting as before.

### No background work in a turn

A headless turn ends when the agent gives its final answer, without waiting for anything it
left running (#219). An implementer that split its work among sub-agents in the background
once answered before they ended, and stopped with nothing written. So:

- **No sub-agents.** Every claude turn, write and review, runs with
  `--disallowedTools Agent Task Workflow`, added by devloop before `write_args` or
  `review_args`, whatever they say: the tools that start sub-agents can run them in the
  background, so they are denied altogether. The agent still reads and analyses on its own,
  one step after the other.
- **Told in the prompt.** The implement and fix prompts ask to complete all the work within
  the turn, in the foreground, without sub-agents or other background activity, and to give
  the final answer only when the work is finished.
- **A block for unfinished background work is a `tool_failure`.** A write turn that stops with
  `blocked` and a reason that, in the same sentence, cites background or parallel work
  (sub-agents, an audit in parallel) and says it was still running or ended after the answer
  is not published as `Lavoro bloccato`: it fails as an agent error, escalated as a
  `tool_failure` that `/devloop retry` can run again. A "before" counts only with a verb of
  completion ("prima che l'audit parallelo si concludesse"), and a reason that asks for a
  decision of the operator stays a `blocked`, whatever else it says.

### Parallel actions

`max_parallel_actions` (an integer of at least 1, default 1) sets how many actions of one tick
may run at once (#176). With 1 a tick runs its actions one at a time, in plan order, as before.
This repository sets 3: implement, fix, sync and review of different issues and PRs each take
10–25 minutes, and each has its own worktree.

- **What runs together.** Actions on different issues and PRs, up to `max_parallel_actions`
  at once. Two actions on the same number, or on a PR and its issue, run one after the other in
  plan order. A global action (a write to `main` or to the whole repository, such as a merge or
  a pin) runs alone: after every action planned before it has ended, and before any action
  planned after it starts. This is the rule of `devloop tick`; in `devloop run` a merge is not
  global, see [The merge lane](guide.md#the-merge-lane). `max_actions_per_tick` stays the limit on the total, and every agent
  turn and test run keeps its usual timeout. With an [agent user](#agent-user), the turns of
  agy still run one at a time (#517): its memories are cleared before each turn. Those of
  codex run together: its memories are off in its configuration.
- **Level-2 reviewers.** A review action runs together every reviewer its round still waits
  for (see [Level 2](#level-2-two-independent-reviewers)), so a round no longer takes two
  ticks.
- **Failures.** A failed action does not stop the others, nor the next action on the same
  number. A failure of an agent, `gh`, git or the issue's trust escalates as before; an
  unexpected exception escalates its issue or PR too, with `errore inatteso del dispatcher` and
  the exception, instead of stopping the tick. At the end the tick logs one
  `outcome of <action> #<N>: done|failed: …|unexpected error: …` line per action.
- **Traceback.** The traceback of an unexpected exception of an action (#381) is written in the
  local logs, `<state_dir>/logs/<time>-<action>-<N>-traceback.txt`, never on GitHub, and the
  `unexpected error: …` line of the tick log ends with `(traceback in <file>)`, or with
  `(traceback not written: …)` when the file could not be written. With
  `max_parallel_actions = 1` the tick still stops on such an exception, after the same line.
- **Tick log.** Each line of an action starts with `#<N>`, its issue or PR, and is written
  whole: the lines of parallel actions never mix.
- **Shared state.** Worktrees, agent logs, markers and GitHub writes are already per number.
  git commands that update state every worktree shares (`fetch`, `worktree`) run one at a
  time, GitHub App tokens are minted under a lock, the ledger's trace of open turns is updated
  under a lock, and the telemetry of a turn (`last_report`) belongs to the thread that ran it.
  Each run of `test_cmd` gets a temporary directory of its own (`TMPDIR`), removed afterwards,
  so parallel test runs do not share one.
- **The dispatcher's temporary files** (#787). The copy of the index from which the dispatcher
  computes the tree of a commit, and the index of a three-way merge of saved work, are in a
  directory of their own in `<state_dir>/dispatcher-tmp` (created with mode `700`, with a
  `.gitignore` of `*` that keeps its files out of `git add -A`), removed afterwards, never in the
  system's `/tmp`. On a host whose `/tmp` is a tmpfs the agents' caches
  can fill it; the commit of a turn that succeeded does not depend on its space.

### Local tests

After every writing turn (implement, fix, sync with conflicts) the dispatcher runs tests in the
worktree before committing (#169). `local_tests` says which:

| `local_tests` | Local tests |
|---|---|
| `"full"` (default) | `test_cmd`, the whole suite, as before #169 |
| `"changed"` (this repository) | Only the test modules pertinent to the diff, chosen by the project's selection (`[tests] selection`), each with `python3 -m unittest discover -s tests -p '<module>'`, one after the other, stopping at the first that fails. More than one module run together in parallel with `python3 scripts/run-tests.py <module> …` (#1182), when the project declares `[tests] ci_log_format = "run-tests"` and the worktree has a `scripts/run-tests.py` with the line `ACCEPTS_MODULES = True`, its declaration that it accepts module names (a runner without it, such as the one before #1182, keeps the serial command): the same tests, each failed module under a `FAILED MODULE` line at the end of the output. Without a selection, `"full"` |
| `"none"` | None |

Any other value stops devloop at startup. With `"changed"` the diff is the whole one from the
merge base with `origin/main` to the current content of the worktree: the branch's commits, the
index, unstaged changes and new files git does not ignore, computed again after every attempt.

**`[tests]`** (ADR 0006, R5) declares how the dispatcher reads the project's tests. It is a fact
of the project: it belongs in the [project file](#project-file), the overlay may replace its
keys, and the installation sets none. Every key is optional:

| Key | Value | Without it |
|---|---|---|
| `selection` | The installation's strategy, by name. The only one is `"python-unittest-modules"` | `local_tests = "changed"` is `"full"`: the project loses no test, only time. `ci_rerun_unrelated` is off |
| `source_prefixes` | Parameter of the selection: name prefixes, letters, digits and `_` (this repository: none since ADR 0007, R1) | No such rule |
| `[tests.dir_modules]` | Parameter of the selection: `"<directory>/" = "test_<prefix>"`, a relative directory and the prefix of test module names. A directory has one prefix; several directories may share one (this repository: `"devloop/" = "test_devloop"`, and `"ops/"` and `"docs/devloop/roles/"` = `"test_ops"`, #615) | No such rule |
| `ci_log_format` | The format of the CI logs, by name. The only one is `"run-tests"`, what `scripts/run-tests.py` prints | `ci_rerun_unrelated` is off, and the [summary of the CI](#summary-of-the-ci-in-the-prompts) has no suite lines: no whole job log is read (the failed step of a failed job still is, #873) |

An unknown key or name, a parameter without `selection`, a prefix or a directory of another
form stop devloop at startup. `[tests]` never becomes a permission of the agents: the commands
they may run are the installation's and the overlay's (ADR 0006, D2). With
`"python-unittest-modules"` the pertinent modules, among the `tests/test_*.py` files of the
worktree, are:

- every changed or added `tests/test_*.py`;
- for every other changed `<module>.py` (or `<package>/<module>.py`), the modules
  `test_<module>*.py`; for `<prefix><name>.py`, with `<prefix>` one of `source_prefixes`, also
  `test_<name>*.py` (with the prefix `lib_`, `pkg/lib_impact.py` selects `test_lib_impact*.py`
  and `test_impact*.py`);
- for any file under a directory of `[tests.dir_modules]`, the modules whose name starts with its
  prefix (with this repository's, any file under `devloop/` selects `tests/test_devloop*.py`, and any file
  under `ops/` or `docs/devloop/roles/` selects `tests/test_ops*.py`, which check them too).

When no module is pertinent, for example when only documentation changed, and with `"none"`,
no test runs locally and the PR goes on to the CI. `implement_test_retries` applies to the tests
that ran: a failure goes back to the implementer with the output, and after the last attempt the
issue or PR goes to `agent:needs-operator`, as with `"full"`.

**The output of a failed local command** (#1122), the tests or the step that
[prepares the worktree](#preparing-the-worktree), in the prompt of the next attempt and in the
escalation: each line cut to its first 1000 characters, followed by `… [<n> characters cut]`,
then at most 60 lines and 12000 characters in all, without colour codes, chosen as the lines of
a [failed CI step](#the-ci-finding): the lines that tell which tests failed and why first, then
the last ones (`localtests.command_output_tail`). A message of an `AssertionError` that holds a
whole file stays, cut, with the name of its test. The identities of the failed tests are read
from the whole output, as before.

**The failed Jest suites** (#1201). The output of a failed local run of Jest can name more
failed suites than its 60 lines hold. The dispatcher reads them from the whole output
(`localtests.failed_suites`): the path of every `FAIL <path>` line, spaces included, without
colour codes and the details of the reporter (`(5.2 s)`, `(55 MB heap size)` of
`--logHeapUsage`, or both), each once in the order of its first line (Jest's summary of the
failing tests names a suite again). The project name that Jest prints before the path is left
out: in colour by its reverse video; without colour the path is the longest end of the line
that is a file of the worktree, else the end from the first word with a `/`, else the last
word. A path that starts with the worktree that ran it, or with `./`, becomes
relative to the repository, so that those of the base copy and of the branch compare; a path
printed relative to another directory stays as Jest prints it. The `verification` of the tree
tested keeps them in `failed_suites`, with the limits of the
[generated files](#generated-files-in-the-commits) (30 at most, 12000 characters with the
marker), the others counted in `failed_suites_omitted`. Before the record, each path loses the
details of the host (`redact.without_host_details`, so another absolute path becomes
`<host path>`), and the published record redacts them again, readable text and marker alike.
`failed_suites_reported` keeps the failed suites of Jest's final `Test Suites:` line, and
`failed_suites_completeness` says how complete the list is: `complete` only when nothing is left
out and the suites are as many as that count, `unverifiable` without the line (Jest stopped
before its end), `incomplete` otherwise. A run with no `FAIL` line nor a count of failed suites,
such as one of unittest, and a run stopped at `test_timeout_seconds`, whose output is not read,
record none. The tail above is unchanged.

**The loop of verification in the prompts** (#822). For an issue that describes a bug, the
implement prompt asks for a test that reproduces it and fails on the base before the correction,
then passes after it, named in the description of the PR (`pr_body`), which the reviewer reads;
or, when no automated test can reproduce it, the reason and the verification used instead. When a fix starts from failing tests or CI (a finding,
a request or the failures of the previous attempt), the fix prompt asks first for a command that
reproduces the failure seen, deterministic, fast and runnable in the turn, then for 3 to 5
falsifiable hypotheses checked one at a time with it, the cause found in the commit message or
the summary, and a regression test where a suitable boundary exists. Both ask to mark the debug
output added while diagnosing with `TEMP-DEBUG` and to remove it before finishing. They are
rules of the prompts only: devloop does not check them, the reviewer judges the result.

**Failures of the base.** With `selection = "python-unittest-modules"`, before a failure of an
implementation or of a fix goes back to the implementer, the dispatcher runs the modules of the
failed tests, read from the whole output, on the base commit of the branch (#459). When every
failed test fails there too the step waits for the base branch to advance, without further
attempts nor escalation ([Tests red on the base too](guide.md#tests-red-on-the-base-too)), unless
the CI of that base commit passed, every check with a success: then the failure is the host's,
and the step escalates `host_tests` to the operator (#497), also when that CI turns green during
the wait. Each module runs with `test_timeout_seconds`. Before that wait or that escalation,
the failed tests run once again alone on the branch, 5 seconds later (`FLAKY_RETRY_PAUSE`,
#598), one module at a time, each with its own `test_timeout_seconds`: when they pass they are
unstable under load, the step goes on without another attempt, and the `verification` record of
the retry names them.

**The CI stays the gate.** A defect the local modules miss becomes a CI round. The review may
start while the CI runs, but an approval leads to `agent:ready-to-merge` only once the CI of the
same head passes (#271). When the full suite did not run locally (`"changed"` or `"none"`) and
the head has no CI at all past the [window of a new head](#ci-of-a-new-head), and none is
expected, the first
reviewer's action of the round runs `test_cmd` locally, in a disposable copy of the PR worktree,
before the review, and a failure sends the PR to `agent:needs-operator` without a review. An
approval given within that window, while no CI was known, gets the same full suite before its
promotion if the window ends without CI: a failure sends the PR to `agent:needs-operator`
without promoting it. With `"full"` an absent CI is enough, as before; a pending CI is not, and
neither is a CI expected and not reported (#788): local tests never replace it.

The mode and the modules run (`local_tests`: `{mode, modules}`, only `{mode}` with `"full"`) go to the tick log and, as
information only, to the markers of implement and fix: they are not part of the policy receipt
and no approval depends on them.

#### The CPU of the host

The local verifications of the parallel actions of a dispatcher share the CPUs of the host with
each other and with the other projects (#1200). Every local test command the dispatcher runs
(the local tests after a writing turn, the full suite before a review, the retry alone of failed
tests, the modules run on the base commit; not `[prepare] cmd`) first takes its share:

- **The parallel runner** (`python3 scripts/run-tests.py` alone, as `test_cmd` or with module
  names, in a worktree whose runner has `ACCEPTS_MODULES = True` and a project with
  `ci_log_format = "run-tests"`) runs with `-j N`: the CPUs the dispatcher may run on (its
  affinity) less the one-minute load measured right before the start, rounded down, never more
  than those CPUs nor less than 1. It waits for nothing. The ledger, the history and the
  [reuse](#reused-verifications) keep the command as given, without `-j`. Without `-j` the runner
  itself uses the CPUs its own process may run on.
- **Any other command**, whose processes devloop does not govern (Jest, a serial `unittest`, a
  runner with options or with a shell operator), runs only when it holds the one slot of the
  dispatcher: one at a time, in the order of the requests, whatever the load. The release of the
  slot, at the end of its command or at an error, gives it to the first request waiting.

The load is only a measure, never a condition of the start: under a persistent load the runner
starts with 1 worker, and the slot passes on at each release. The time limit of the command,
`test_timeout_seconds`, and its duration start with its process, after the wait. The wait is a
loop of waits in the action itself, each with `test_timeout_seconds`, the limit the action
holds, as its own limit from its own start, which no wake-up moves: at its end the
verification stays **pending**, reason capacity, in a line of the log (`local tests still
pending after N s, reason capacity`): no pass, no fail, no `verification` record nor run of the
history, no attempt of `implement_test_retries` spent, and the same action examines it again:
the same request, in its place in the queue, for the same tree and attempt, waits once more.
The cancellation of the turns of the action's thread (#521) ends the wait during any of them,
also when a release has just made the slot free for it, before the slot is given or the command
starts: the request leaves the queue, or the slot passes on, no command starts, no verification
is recorded, and the cancellation propagates as that of a turn. A wait that ends with another error leaves the queue in the same way, and the
next request goes on. No other deadline of devloop bounds the wait; a pending verification is
not resumed across ticks or restarts: the whole wait belongs to its action. The wait, the
waits that reached their limit and the workers join the [measures](#cost-of-the-local-tests) of
the command. The slot is of one dispatcher, a project: no state is shared between the projects of
a host.

`[prepare] cmd` takes no share of the CPU (#1257): two preparations of distinct projects may run
at the same time, and their contention for the CPU shows only in their measures, the load per CPU
before, at most and after, and in the thresholds of `[test_cost]` they exceed (`load`, `growth`),
which the `verification` record of the step keeps as `cost_warnings`. Its wait for
[disk space](#disk-space-of-the-preparations) is `disk_wait_ms`, apart from its duration, and a
failure is its outcome: a wait for capacity, a slow run and a failure stay apart.

Whether deferring one of them during the contention shortens the delay was measured offline
(`tests/test_devloop_prepare_contention.py`): two dispatchers run the same two steps, bound by the
CPU, the same work `W` each, on one CPU they share with `b` other processes, once at the same time
and once with the second deferred by `[disk] guard` with room for one step. At the same time both
end at `W(2+b)`, no wait recorded; deferred the first ends at `W(1+b)`, the second waits as long
as the first runs (`disk_wait_ms`) and ends at `2W(1+b)`. With `W` of 50 ticks:

| `b` | At the same time: ends, sum | Deferred: ends, sum | Thresholds at the same time / deferred |
|---|---|---|---|
| 0 | 100 and 101, 201 | 51 and 101-105, 152-156 (about -24%) | `growth`, `load` / none |
| 2 | 197-201 and 200-201, about 400 | 149-150 and 300-304, about 452 (about +13%) | `load` / `load` |

The last end never comes sooner deferred, and later by `bW`; the overall delay, the sum of the
ends, is shorter deferred only while `b < 1`, by up to a quarter with the two steps alone on the
CPU. On a host already loaded by other work, as that of #1257, whose load per CPU was 2.83 and
3.72 before the two steps, deferring one of them lengthens both the overall delay and the last
end: devloop defers no `[prepare] cmd` for the CPU. On a loaded CPU the contention of the two
steps may not even exceed `growth` against a history of the same load: there `load` is the
sign. Limits: the CPU of the experiment is a model of fair shares (`SharedCPU`), with a work of
the same size for both; the same test runs the two steps as real commands pinned to one CPU and
checks only what does not depend on the other load of the host (the waits apart), and a run of
those on a development host, with two more processes on the CPU, gave the same ratios. A step
bound by the disk or by the network, or two steps of very different sizes, are not measured.

#### Reused verifications

A verification already green is not run again (#863). Before running the local tests of a step
(after a writing turn, and the full suite before a review or before the promotion of a head
without CI), the dispatcher computes the tree it would test and reads the `verification` records
of the same issue or PR, and only those. When the latest run there with that tree before the
test, the same command, the same fingerprint of the environment and the same version of devloop
is a `pass`, it runs nothing: it records a `verification` of the step all the same, with outcome
`pass`, duration 0, the tree before and after, and `reused`, the reference to that run (its
comment, its section in a register, its step, attempt and time), and the log says so. That
record binds the commit that follows as a run does, and the [receipt](protocol.md#pr-receipt)
lists it among the reused verifications, with the run it reuses.

- **The fingerprint of the environment** (`environment`) is the SHA-256 of what decides the
  outcome besides the tree: the mode of `local_tests`, `test_cmd`, `[tests]`, `[prepare]`,
  `test_timeout_seconds`, the whole environment the test command gets, the
  [agent user](#agent-user) that runs it, whether in [turn units](#turn-units), and the private
  temporary directories of the [parallel actions](#parallel-actions). Only the digest is
  recorded. A change of any of them, a restart that changes a variable of the environment
  included, runs the tests again.
- **The command** is compared by its digest (`command_print`, the SHA-256 of the command as it
  runs), never by the `command` of the record: that is published with the names of the
  parameters in place of the paths of the host ([Host details](#host-details-in-the-published-texts)),
  and would no longer equal the command run.
- **The version of devloop** (`devloop`) is the commit of the pinned copy, or of the checkout:
  a new pin runs them again. With a version that cannot be read nothing is reused.
- **Never reused:** a `fail`; a run whose tree after is not the one before, or that changed files
  (`changed_by_tests`); the retry alone of failed tests; a run with a warning of cost, any kind of
  [`[test_cost]`](#cost-of-the-local-tests) exceeded (`cost_warnings`, recorded on the run whether
  alerted or not), a time limit, a signal or an OOM kill; a run recorded before #863, which has no
  fingerprint nor version. A later `fail` on the same tree, with the same command, runs them
  again: only the latest comparable run counts. A reuse is never reused itself: the next one
  points to the original run.
- **Not across work:** never from another issue or PR, nor another project; the issue of an
  implementation and its PR are different numbers. The results of the CI of GitHub are never
  reused.

A read of the records that fails runs the tests. `reuse_local_tests = false` (local overlay)
turns the reuse off: the local tests run every time, as before #863.

### Preparing the worktree

A worktree is born clean: whatever git ignores, such as the `node_modules/` of an npm project,
is not there, and the agents have no network in their turns to install it (#696). `[prepare]`
names the step that prepares it. It is a fact of the project, like `[tests]`: it belongs in the
[project file](#project-file), the overlay may replace its keys, and the installation sets none.
Every key is optional:

| Key | Value | Without it |
|---|---|---|
| `cmd` | The shell command that prepares a worktree, for example `npm ci --ignore-scripts --cache "$DEVLOOP_PREPARE_CACHE"` | Nothing runs, and nothing changes from before #696 |
| `inputs` | Relative paths of files, such as the lock files (`package-lock.json`), whose content runs the step again | The step runs once per worktree |
| `outputs` | Relative paths the step produces and git ignores: a directory ends in `/` and covers what is under it, a `*` matches within one segment (`packages/*/node_modules/`) | The check of the PR worktree after a review is the one of before #696 |
| `regenerable` | The directories of `outputs` that `cmd` rebuilds from the `inputs` alone, such as `node_modules/` (#1255): the only ones the [recovery of disk space](#disk-space-of-the-preparations) may remove | Nothing is ever removed from a worktree to make room |

`inputs`, `outputs` or `regenerable` without `cmd`, an unknown key, a path that is absolute, holds
`.` or `..`, or has characters other than letters, digits and `.@+=,-` (and the `*` of an output),
and an entry of `regenerable` that is not a directory ending in `/` covered by `outputs`, stop
devloop at startup. `[prepare]` is a trust key, recorded in the journal at every change, and never a
permission of the agents: the commands they may run are the installation's and the overlay's.

**When it runs.** The dispatcher runs `cmd` in a worktree before its first agent turn, whatever
the step (implementation, fix, sync, review, readiness check, conclave, advisory review), and
before the first test it runs there (the full suite before a review, the tests of the base
commit of a branch). Before every later turn and test it runs again when one of `inputs`, or
`cmd`, changed since: an attempt that changed `package-lock.json` has its dependencies repaired
before its tests and before the next attempt. A worktree created again is prepared again. A
reviewer's disposable copy is a worktree of its own, and is prepared before the review turn.

**How it runs.** As `test_cmd` runs: the same user (the [agent user](#agent-user), when there is
one) and the same environment, without keys nor GitHub token, with the same network as the
local tests, and `test_timeout_seconds` as its time limit. Before the command the dispatcher
creates, as that user, the project's cache, `$HOME/.cache/devloop-prepare/<owner>_<repo>-<digest>`
(`<digest>`: of `repo`, so that no two projects share it) in the HOME of that user, outside the worktrees and the `state_dir`, and gives it to the command as
`DEVLOOP_PREPARE_CACHE`: the command passes it to its package manager (`npm ci --cache
"$DEVLOOP_PREPARE_CACHE"`). The cache can be emptied at any time: the next step downloads again.
An installation may run the repository's scripts (the `postinstall` of a package, of the
repository too, which an agent may have written): prefer the options that do not, such as
`npm ci --ignore-scripts`, when the project allows it.

**Its record.** Every run is a `verification` record of kind `prepare`
([Evidence and telemetry](protocol.md#evidence-and-telemetry)), like a local test: command, outcome, duration and the
tree before and after, in the register of a fix, a record of its own otherwise. A run that fails
or reaches its time limit stops the step: it escalates `prepare_failed`, a critical class, to the
operator ([Escalations to the supervisor](guide.md#escalations-to-the-supervisor)), with the end
of its output, cleaned as the output of the tests is, and the operator resumes it as after any
other escalation ([Commands on escalations to the operator](guide.md#commands-on-escalations-to-the-operator)).
The copy of the base commit of a branch (#459) is no exception: its step is recorded with the
step whose tests it compares, and a failure there escalates `prepare_failed` as well. When
several reviewers of a round fail, a failed step of any of them is the escalation, with its
output, whatever failed for the others; so it is in a round its first reviewer closed without
approving ([When the second reviewer starts](#when-the-second-reviewer-starts)), where the
other failures do not escalate.

**The check after a review.** The PR worktree must come out of a review still at the reviewed
commit, with no change and no new file. With `outputs`, a new file that git ignores and
that lies under one of them is admitted; anything else still discards the verdict: a tracked file
changed, under `outputs` too, a new file git does not ignore, an ignored file elsewhere. The
diff and the commit never hold what git ignores, so admitting it hides no change of the reviewed
tree.

### Disk space of the preparations

Every worktree keeps what its step installed, and the worktrees of open work stay until it ends:
those of issues blocked by a prerequisite too, for days, while new preparations need room on the
same filesystem (#1255). `[disk]`, a table of the [local overlay](guide.md#local-config-as-an-overlay)
(a fact of the host, not of the project), guards that room. It is off by default:

| Key | Value |
|---|---|
| `guard` | `true` turns the guard on (default `false`: nothing changes) |
| `min_free_mib` | The MiB that must stay free on the filesystem of the worktrees, besides the reservations; needed with `guard` |
| `reserve_mib` | The MiB one run of `[prepare] cmd` reserves, the size of one installation; needed with `guard` |
| `registry_dir` | An absolute directory, the registry of the reservations shared by the projects of the host whose worktrees are on the same filesystem (default `""`: the `state_dir`, the reservations of this project only) |

A `guard` that is not a boolean, a value that is not a whole number of at least 1, a missing value
with `guard = true`, a `registry_dir` that is not an absolute path or holds `..`, or an unknown key
stops devloop at startup. The real values are the operator's,
with the step on the host of
[ops/host/migrate.md](../../ops/host/migrate.md#lo-spazio-su-disco-delle-preparazioni-1255).

**The reservation.** With the guard on, every run of `cmd` first reserves `reserve_mib` MiB on the
filesystem of its worktree. The reservation is granted only while the free space less the
reservations of the other preparations running there, those of the parallel actions, leaves
`reserve_mib` and `min_free_mib`; the check and the record are one step under the exclusive
`flock` of `disk-reservations.lock` in the directory of the registry, so that two actions never
count the same free space. Each dispatcher records its own reservations there, in
`disk-reservations-<owner>.json` (`owner` named after its `state_dir`), a file only it writes and
the others read (mode `0644`), and counts those of every other file of the registry on the same
filesystem. The lock is opened read-only, never through a symlink, and, as the repository lock,
without `O_CREAT` when it exists: in the shared registry, a sticky directory writable by a group,
Linux with `fs.protected_regular=2` refuses `O_CREAT` on the lock another project's user created.
Only a missing one is created, with `O_EXCL` and mode `0644`. The registry is the `state_dir`, so the reservations of one project, unless
`registry_dir` names a directory shared by the projects whose worktrees share the filesystem:
with the same `registry_dir` in their overlays, no two of them count the same free space either.
Without it another project on the same filesystem counts only through the space it uses. It is
released when the step ends, passed, failed or timed out; the reservation of a process that is
gone counts no longer. A file of the registry that is there and cannot be read, or is not a valid
state (its JSON, its version, each reservation), is never read as no reservation: the step fails
as on any other failure of the dispatcher, without running unguarded, and the file stays as it
is.

**The recovery.** When the reservation is refused and `[prepare] regenerable` names directories,
the dispatcher looks for room in the worktrees `issue-<n>` of the other issues, and logs its plan
(`disk space: plan to recover …`), read only, before removing anything. A worktree is in the plan
only when its issue is open and blocked by a prerequisite (its trusted "blocked by",
[Dependencies](guide.md#dependencies-between-issues)), read fresh from GitHub, with no action
running on it and no turn of it open in the ledger; and of it, only the directories of
`regenerable` that are real directories (no link, at every segment), where git tracks no file
and ignores everything (`git status --ignored` shows only `!!`). Everything else stays: the
tracked files, a file git would add, the evidence, the other `outputs`, the project's cache of the
step (`DEVLOOP_PREPARE_CACHE`), and every worktree whose state, or the size of whose directories,
cannot be read (a size is never guessed smaller than what a directory holds); with a ledger that
cannot be read, or parallel actions without the registry of the [continuous mode](guide.md#continuous-mode)
(`devloop tick` with `max_parallel_actions` above 1), nothing is recovered. Each worktree of the
plan, in turn and only until enough is recovered, is checked again inside the exclusion of the
admission: no action runs there, none starts there until the removal ends (an action admitted
meanwhile waits to start), its turns are still closed in the ledger and its issue still open and
blocked. Its step is then due again, even after a removal that failed half way: its next turn
installs the directories again from its lock files, as in a new worktree (`prepare issue-<n>:
running [prepare] cmd`). Each removal is a line of the log (`disk space: removed issue-<n>
node_modules/ (… MiB)`).

**The wait.** When the space is still short, the step waits in the same action, and looks again
every minute, the recovery included: `prepare issue-<n> waits for disk space: … no pass, no fail,
no attempt spent`. No verification is recorded, no issue nor PR is closed or escalated: the end
of another preparation, a recovery or the operator freeing space lets it go on. The cancellation
of the turns of its thread ([when the second reviewer starts](#when-the-second-reviewer-starts))
ends the wait, the step not run. Once the step runs, its wait joins its
[measures](#cost-of-the-local-tests) as `disk_wait_ms`, apart from its duration (#1257): a
preparation that waited for the space of another project is not read as a slow one.

### Browsers of Playwright

`[prepare]` installs the dependencies of the lockfile, Playwright's among them, but not its
browsers: Playwright downloads them apart (`playwright install`), and a turn has no network to do
it (#1065). `[playwright] browsers` names the browsers the [agent user](#agent-user) needs, among
`chromium`, `firefox` and `webkit`, each at most once, for example `browsers = ["chromium"]`. It
is a fact of the project: it belongs in the [project file](#project-file), the overlay may replace
it, and it is off by default (an empty list). Another name, a repeated one or another key of
`[playwright]` stops devloop at startup. devloop does not install them and does not read them in
a turn:

- **the step on the host**, `ops/host/playwright-browsers.sh`, run as root with the procedure of
  [ops/host/migrate.md](../../ops/host/migrate.md#i-browser-di-playwright-dellutente-degli-agent-1065),
  installs them as the agent user, with the network of the host, in its cache of Playwright
  (`~/.cache/ms-playwright` of its HOME, where a turn finds them), at the version of
  `playwright-core` of the `package-lock.json` of the main branch: the one of
  `refs/remotes/origin/<base_branch>` of devloop's clone, which devloop updates at each fetch,
  read without network. It records that version and the directories of the browsers (their
  revisions) in `~/.cache/devloop-playwright.json` of the agent user;
- **`ops/host/check-host.sh`** checks them with the same reading of the lockfile. With the option
  on, it is an error when that `package-lock.json` is missing, is not of npm's formats 1 to 3
  (`lockfileVersion`), has no `playwright-core` or more than one version of it (never `latest`),
  and when the browsers are absent, of another version than the lockfile's, or with a revision
  missing or incomplete in the cache. When the lockfile changes version, check-host says so and the
  step runs again.

The agents keep no network: only the step on the host downloads.

### Cost of the local tests

The dispatcher measures every local command it runs (#761): the local tests after a writing
turn, the full suite before a review, the retry alone of failed tests, the modules run on the
base commit of a branch, and `[prepare] cmd`. The commands an agent runs in its own turn are not
measured. The measure, the comparison and the alert are the dispatcher's; the judgment is the
supervisor's ([runbook](roles/supervisor.md#tasks)).

**The measures.** With the standard library and unprivileged reads of `/proc` and of pidfds only:

| Measure | What it is |
|---|---|
| Duration | Of the run, as before |
| Sampled memory peak | The sum of the RSS of the processes of the command's tree, sampled every 250 ms, as a percentage of the RAM. A sampled peak: a short process, or a peak between two samples, may be missed, and memory shared between processes may count twice. Its coverage says how much was seen: `complete`, `partial` (a process of the tree could not be read), `none` (no sample, such as a command shorter than 250 ms) |
| Load | The one-minute load average divided by the CPUs available, before (right before the start, after any wait for the CPU), after and the highest sampled during the run |
| Wait for the CPU | How long the command waited for the slot of the dispatcher before its start, apart from its duration, and how many of its waits reached their limit (#1200, [the CPU of the host](#the-cpu-of-the-host)); 0 for the parallel runner; not reported for `[prepare] cmd`, which takes no share of the CPU |
| Wait for disk space | Of `[prepare] cmd` only (`disk_wait_ms`, #1257): how long it waited for its [disk space](#disk-space-of-the-preparations) before its start, apart from its duration; 0 without `[disk] guard`; not reported for a test command |
| Workers | The `-j` given to the parallel runner, none for another command: in the history only, not in the `verification` record |
| Memory available | `MemAvailable` as a percentage of the RAM, before and after |
| Timeout | The command reached `test_timeout_seconds` and its process group was killed |
| Signal | Established, of the shell: the shell of the command was terminated by a signal. Established, of another process of the tests: a process of the command's tree, such as a worker of the runner, was terminated by a signal, even when the runner collects it at once and then ends with a plain failure. At each sample the dispatcher opens a pidfd of each process of the tree it finds (at most 256 at a time) and, once the process is gone, reads its exit status through it, which the kernel keeps for whoever holds the pidfd, of the [agent user](#agent-user) too (`PIDFD_INFO_EXIT`, from Linux 6.15). With an older kernel it reads the exit status the kernel shows while the process waits, a zombie, for its parent to collect it: only for a process of the same user as devloop, since the kernel shows another user's as 0. Either way, a process shorter than a sample may not be seen, and after a timeout only the processes seen terminated before it count: the ones still running are killed by the dispatcher itself, and give only the timeout. A hint only: the shell exited with `128 + N`, as it does when one of its commands was terminated by signal `N` |
| OOM kills | How many processes the OOM killer of the kernel killed on the whole host during the run (`oom_kill` of `/proc/vmstat`, from Linux 4.13): of the tests or not, the count does not say whose. devloop never attributes a `SIGKILL` to the OOM killer: only this count tells of one, and, with the [turn units](#turn-units), the result of the unit of the command. With the units, whether the OOM killer stopped the unit of the command (its `Result=oom-kill`, #847), and which limit made it act, the one of the turn, the one the turns of the host share, none because the memory of the whole host ran out (#1233), or not established (`oom_limit`, #1174, [turn units](#turn-units)), which the alert `oom` says: this is in the history, not in the `verification` record, where the count of the host stays as context |

A value that could not be read is "not reported", never 0, and never stops the step. The
measures are relative, percentages and ratios, never paths nor absolute sizes of the host
([Host details in the published texts](#host-details-in-the-published-texts)): they go in the
`verification` record of the run ([protocol](protocol.md#evidence-and-telemetry)) and in the
history; the modules run on the base commit, which have no record of their own, only in the
history.

**The history.** Each command run is a run of its own, appended to `test-cost.json` of the
`state_dir`, with its category (`prepare`, `full`, `selection` for the selected modules, `retry`,
`base`), a digest of its command, its outcome, its duration and its measures: when a step runs
several commands one after the other, each is compared on its own, and its `verification`
record holds them together. The file keeps the latest 200 runs of the
project; one that cannot be read counts as empty, one that cannot be written is a line of the
log. A duration is compared only with the runs of the same category and the same command: the
median of the latest 20 successful runs among them, without a timeout, from 5 of them on.

**The thresholds.** `[test_cost]` is a fact of the project: it belongs in the
[project file](#project-file), the overlay may replace its keys, and the installation sets none.
Every key is optional, a number above 0; any other value or key stops devloop at startup:

| Key | Default | Alert when |
|---|---|---|
| `duration_percent` | `80` | A command lasts more than this percentage of `test_timeout_seconds`, its own time limit |
| `growth_percent` | `50` | A passing run lasts more than the median of the comparable runs by more than this percentage |
| `memory_percent` | `75` | The sampled memory peak goes beyond this percentage of the RAM |
| `load_per_cpu` | `1.0` | The highest load per CPU during the run goes beyond this: contention with something else on the host, not necessarily a problem of the suite |
| `window_hours` | `24` | How long an alert of a kind silences the next ones of the same kind |

An established signal or a hint of one (`signal`), an OOM kill (`oom`) and a timeout
(`timeout`) are alerted with no threshold. A `SIGKILL` that terminated another process of the
tests, not the shell, is the exception (#869): the tests send it to their own processes to try
time limits and stops, and the kernel does not say who sent it, so it is alerted as `signal`
only with a sign of memory pressure during the run: an OOM kill (of the unit of the command or
on the host), a sampled peak beyond `memory_percent`, or the memory available, before or after,
below the share of the RAM `memory_percent` leaves (25% by default). Without one it stays in
the measures of the run, and alerts nothing; a `SIGKILL` of the OOM killer or of the memory limit
of the unit comes with one, and is alerted. A `SIGTERM` of another process of the tests is
treated in the same way, with one more condition (#911): the tests send it too, through the
`timeout` of coreutils that stops a `gh` at its own time limit (`test_devloop_outbox`), so it is
alerted only with a sign of memory pressure or when the command failed; with a command that
passed and no sign it stays in the measures, and alerts nothing. A `SIGPIPE` of another process
of the tests follows the same rule as the `SIGTERM` (#934): it is what a pipeline of the tests
gets when its reader closes before the writer ends (`... | head`, `... | grep -q`); the `SIGPIPE`
of the shell of the command and its hint are alerted as before. A `SIGHUP` of another process of
the tests follows the same rule too (#1252): the tests send it, with the `SIGTERM`, to the process
groups of their fakes, as the end of a role's session does (`test_ops_wait`, the fake of agy);
the `SIGHUP` of the shell of the command and its hint are alerted as before. Every other signal
is alerted as before, and when the same run saw another process of the tests terminated by one,
that signal is recorded and alerted in place of the `SIGHUP`, the `SIGTERM`, the `SIGPIPE` or the
`SIGKILL`, and a `SIGHUP`, a `SIGTERM` or a `SIGPIPE` in place of a `SIGKILL`. With the [turn units](#turn-units) the `oom` alert is
only for an OOM kill that stopped the unit of the command (#847): one elsewhere on the host,
during the run, stays in the count of the host and alerts nothing. Without the units it is any
OOM kill on the host during the run, as the count gives it, whose it does not say.

**The alert.** Each kind (`duration`, `growth`, `memory`, `signal`, `oom`, `timeout`, `load`) is
alerted once per project in `window_hours`. An alert due is first kept pending in
`test-cost.json`, with a key of its own, and a kind pending is not due again; once published it
is recorded with the time of its run, and the window starts from there, also across a restart. A
publication that certainly failed stays pending and is published again, with the same key,
after the next run and at each tick, until it is; with the
[outbox](protocol.md#publication-outbox), one whose outcome is uncertain is left to the outbox,
which reconciles it: recorded if it turns out published, published again if it turns out never
published. The alert is a comment of the dispatcher on
`[run].alert_issue`, "Cost of the local tests beyond its thresholds" ("Costo dei test locali
oltre le soglie" in Italian), with the kinds, the category, the number of the issue or PR and the
measures of the run; it wakes the supervisor as the other alerts of the dispatcher do. It is for
the supervisor: no ping of `[notify]`, no mention of the operator, and the queue goes on. Without
`[run].alert_issue` the alert is only in `test-cost.json` and in a `WARNING` line of the log,
which the supervisor reads at its periodic check: nothing wakes it at once. The load of the host
given by several projects is outside: devloop sees only its own commands.

### Generated files in the commits

The dispatcher commits everything the writing turn leaves in the worktree, the products of the
tests included: a project that tracks its bytecode, or does not ignore it in `.gitignore`, sees
the `__pycache__/` of the tests in the commit (#627). devloop does not leave such files out,
since a tracked file may be wanted.

Python bytecode is not written: the local tests and the agents' turns (implement, fix, sync,
review) run with `PYTHONDONTWRITEBYTECODE=1` in their environment, whatever the operator's value
(#660), so the tests leave a tracked `__pycache__/` as it is, and the PRs neither rewrite it nor
conflict on it. Also with an [agent user](#agent-user): the variable reaches it with the rest of
the environment (`sudo -E`, `SETENV` of `ops/host/sudoers-agent`, unchanged). A project that is
not Python ignores it. What the tests still change, devloop points out:

- **In the ledger.** A local test that changed files of the worktree (a tracked file it
  rewrote, a file it created that git does not ignore) records them in `changed_by_tests` of its
  [`verification`](protocol.md#evidence-and-telemetry), and the tick log names them. Its tree
  after the test is not the one before, so the commit that follows is not bound to it (`the tree
  of … is not the one tested: commit not bound`, with how many files the tests changed).
- **In the PR and in the fix record.** Among the files of the commit of an implementation or a
  fix, those that look generated (under a `__pycache__/` directory, or ending in `.pyc` or
  `.pyo`), those git sees as binary (added or changed, not deleted: also a binary that the
  agent's own tests regenerated during its turn, which the local test of the dispatcher no
  longer changes) and those its passing local test changed go to a section `Generated files in
  the commit` (`File generati nel commit` in Italian) of the PR body or of the fix comment, and to `generated_files` of the `pr` or `fix`
  marker (`{path, reasons}`, `reasons` among `generated`, `binary` and `tests`). Information
  only: no receipt nor approval depends on it, and the commit is pushed as it is. A sync is not
  checked for them: its commit is the merge of the base.
- **In the sync comment.** A sync whose conflicts the implementer resolved points out, in the
  same section and in `generated_files` of its `sync` marker (reason `restored`), the files the
  base branch removed after the synced head and the new head still has (#662): for instance a
  file the base took out of the index and put in `.gitignore`, kept by the resolution. Before the
  local tests of a sync the dispatcher records the resolution in the index, so a file the agent
  deleted and the tests create again stays out of the commit when `.gitignore` excludes it
  ([conflicts with `main`](protocol.md#conflicts-with-main)).
- **Within the limit of a GitHub text.** The section, the marker and `changed_by_tests` keep the
  same files: at most 30, and at most 12000 characters of the body spent on them. A path counts
  as it is published: its readable line and its form in the marker, where JSON escapes every
  character outside ASCII and Base64 adds a third, so a path of emoji costs far more than its
  length. The others are counted, in the text (`… e altri N`) and in the record
  (`generated_omitted`, `changed_by_tests_omitted`), so that a commit or a test full of caches
  does not take the body beyond the limit.

Whether such a file belongs in the change is for the review; a project that does not want its
bytecode tracked removes it and ignores it in `.gitignore`.

### CI of a new head

In continuous mode a review can be planned a few seconds after a push, before GitHub registers
the CI of the new head: with `local_tests` other than `"full"` the dispatcher would then run the
whole suite locally ([Local tests](#local-tests)) while the CI is about to start (#263). So a PR
in `agent:review` whose head has no CI at all is treated as if its CI were pending (#271): the
review starts, its prompt says the CI is `pending`, and no full suite runs locally. An approval
waits for the CI of that head, as with a CI pending: it is applied, without a new review, once
the CI passes. A request for changes waits for it too, in `agent:changes`, so that a CI failure
joins the same fix (see [Approval and CI](protocol.md#approval-and-ci)).

- **Grace window.** The wait lasts `[ci] grace_minutes` (default 5) from the push of the head:
  the push the running dispatcher made (implement, fix, sync), else the commit date of the head
  as GitHub reports it, read once. A date in the future, or one that cannot be read, counts from
  the first time the dispatcher looks at the head, so the wait stays bounded.
- **No CI after the window, none expected.** `none` counts as a CI absent, for the promotion as
  for the merge (#788): the [full suite runs locally](#local-tests) before the review, as
  before (for an approval already given within the window, before its promotion), and a PR
  promoted so is merged by devloop, with `[merge]` on, as one with its CI passed.
- **CI expected.** One rule for promotion and merge (#788, the operator's decision in
  [#788](https://github.com/brushtyler/devloop/issues/788#issuecomment-7447079236)): the CI of
  a head without any check or status is expected when, in this order,
  - the rulesets or the classic branch protection of `base_branch` require checks (#263). Their
    read has three outcomes (#884, the operator's decision in
    [#884](https://github.com/brushtyler/devloop/issues/884#issuecomment-7461117165)):
    - read: the checks they require, or none;
    - refused with the 403 of the plan ("Upgrade to GitHub Pro or make this repository public
      to enable this feature", a private repository on the free plan, where they cannot
      exist): no required check, an answer and not an error to retry, and the PR goes on with
      the evidence below. The answer is kept without retry: the dispatcher does not read them
      again until it restarts, and the tick log says it once, not at each tick;
    - any other failure (the network, a timeout, a 5xx, a 401, a rate limit, a 403 of the
      permissions of the token): an evidence that cannot be read, as in the last case below,
      with the reason in the tick log; the next tick reads them again;
  - a workflow of `base_branch` (`.github/workflows/*.yml` and `*.yaml`, as last fetched) runs
    on `pull_request` towards it: its `branches` match `base_branch` (`*` does not match `/`,
    `**` does, a `!` pattern excludes, the last match wins), its `branches-ignore` do not (a
    `!` pattern takes the branch back, the last match wins), and its `types`, when given,
    include `opened`, `synchronize` or `reopened`. `paths` and `paths-ignore` are not
    evaluated: such a workflow counts as applicable. A pattern with `?`, `+` or `[` counts as
    matching in `branches` and as not matching in `branches-ignore`, where a `!` one counts as
    matching;
  - an earlier commit of the same PR, among its latest 20, had checks or statuses;
  - the workflows, one of them (its `on` key, read as text in the forms GitHub documents), or
    the commits of the PR cannot be read: in doubt the CI is expected. An `on` key with any
    other YAML construct (an anchor, an alias, a merge key, a tag, a block scalar, an escape in
    a quoted scalar, a nested collection) counts as one that cannot be read.

  With a CI expected, `none` counts as `pending`, with any `local_tests`, `full` included: no
  full suite runs locally in its place, the review still starts, and there is neither promotion
  nor merge. A PR already in `agent:ready-to-merge` goes back to `agent:review`, its approval
  kept, as with a CI running again, and is promoted again, without a new review, once the CI
  passes. Up to `[ci] required_timeout_minutes` (default 30) from the push the PR waits; after
  that it goes to `agent:needs-operator` with an escalation of class `ci_missing`, which says
  why the CI is expected: it is not among the
  [classes](guide.md#escalations-to-the-supervisor), so it is critical and always goes to the
  operator, while the supervisor sees it in the tick log. The timeout prevails over a longer
  grace window: with `grace_minutes = 60` and `required_timeout_minutes = 30` the PR is
  escalated 30 minutes after the push. The evidence found for a head is kept for it, and the
  CI of each earlier commit once read; an earlier commit read without CI is read again at each
  promotion and merge, since GitHub may register its CI late.
- **Head in conflict.** GitHub runs no `pull_request` workflow on a PR that conflicts with
  `base_branch`, so the CI of such a head never comes (#392). It is neither waited for nor
  escalated as `ci_missing`: in `agent:review` the PR is synced as usual, and in `agent:changes`
  the fix starts at once, aligns the branch with the base, and the CI runs on its new head. The
  fix still gets the open findings of the review; its prompt says that there is no CI summary of
  the head because of the conflict. The tick log says `PR #388: no CI expected on 9ac03f72ed71:
  it conflicts with main, and GitHub runs no pull_request workflow on it`.

The tick log says why the head waits for its CI, for example `PR #257: waiting for CI on
9ef3336dfbe6: pushed 12 s ago, within [ci] grace_minutes = 5`, and an approval not promoted yet
says `not promoted: no CI on 9ef3336dfbe6 yet, and the approval did not see it` (or `not
promoted: CI is pending`). With a CI expected it says, for example, ``PR #108: waiting for CI
on 9ef3336dfbe6: the workflows `.github/workflows/test.yml` run on `pull_request` towards
`main`, not reported 360 s after the push ([ci] required_timeout_minutes = 30)``; a ready PR
sent back to review, `PR #108: no CI on 9ef3336dfbe6, but one is expected: …`; a merge that
finds it so just before its call, `not merged: CI is none on 9ef3336dfbe6, but one is
expected: …`. With
`local_tests = "full"` there is no window: a head without CI and without a CI expected is
reviewed and promoted as before, the gate of [Local tests](#local-tests). `grace_minutes` is a whole number of at least
0 (0 turns the window off) and `required_timeout_minutes` one of at least 1; another value, or an
unknown key of `[ci]`, stops devloop at startup.

### Final part of the CI

A complete CI on every head devloop pushes (opening, each fix, each sync) costs runner minutes on
heads that the next fix replaces (#882). A project can split it in two: a **round** part, quick,
that runs on every head as before, and a **final** part, complete, that devloop runs only on the
head about to be promoted. The operator's decision is in
[#882](https://github.com/brushtyler/devloop/issues/882#issuecomment-7461116903), for level 0 in
[this comment](https://github.com/brushtyler/devloop/issues/882#issuecomment-7462307425).

- **Configuration.** `[ci] final_workflow` (local overlay) is the file name of the workflow of
  the final part, such as `"final.yml"`, without a directory, and without inputs: the workflow
  must run on `workflow_dispatch`. Empty (the default), there is no final part and nothing
  changes. Another value stops devloop at startup.
- **When it starts.** When a head meets every condition of its promotion as before (the
  quorum's approval with the round CI passed, the receipt, the acceptance map; at level 0 the
  round CI, the expected checks and the other checks of level 0), the promotion does not happen
  yet: the dispatcher runs the workflow with `workflow_dispatch` on the PR's branch, with the
  dispatcher's app and `actions: write`, the permission it already has to re-run failed jobs.
  Quorum and conditions of the promotion do not change.
- **Once per head.** Before sending the dispatch, the dispatcher writes its intent in the
  journal of the turns (`final_ci`: repository, PR, workflow, head and time). With the intent
  recorded the dispatch is never sent again for that repository, PR, workflow and head, after a
  restart too. A dispatch refused, or whose outcome is unknown (a timeout), is not repeated
  either: the runs of the workflow started by `workflow_dispatch` on the head tell whether it
  took effect. An intent that cannot be written sends nothing; without the journal nothing is
  dispatched, and the PR is not promoted.
- **The promotion waits for it.** The run counts as part of the CI of the head: while it is
  queued or running, or dispatched and not started yet, the checks of the head count as
  `pending` and the approval waits, as with a CI pending; once it passes, the approval is
  applied without a new review. A failed run (`cancelled` and `timed_out` included) counts as a
  CI failure: a `ci` finding, which joins the round that approved the head (one head, one
  round), as any CI failure. The most recent run on the head counts, also one started by hand
  or before the approval: the dispatcher reads the runs of the workflow on the head wherever it
  reads its CI, and a failed one is a `ci` finding there too, and keeps an open `ci` finding
  open in `agent:changes`.
- **Run missing.** Without any run `[ci] required_timeout_minutes` after the intent, the PR
  goes to `agent:needs-operator` with the escalation `ci_missing`, which names the workflow. A
  workflow GitHub does not know (HTTP 404: a wrong name, or a file that is not on the default
  branch) counts as without runs: the dispatch is tried once, and the PR escalates the same way.
- **Ready PRs and merges.** A PR in `agent:ready-to-merge` whose head has no run of the final
  part, for example because the key was set after its promotion, goes back to `agent:review`,
  its approval kept, and the promotion dispatches it; one whose run is running again goes back
  too, as with a CI pending. Devloop's merge and a merge delegated with `/devloop merge` check
  again that the run passed on the head just before the merge.

**Limit.** `workflow_dispatch` runs the workflow on the head of the PR's branch, not on the merge
commit of the branch with the base that a `pull_request` workflow tests (#250): a final part
that passes says nothing about the head merged with a base that advanced since. A branch that
moved between the approval and the dispatch gets the run on its new head, whose own promotion
dispatches it again.

The tick log says `not promoted: final CI final.yml dispatched on agent/issue-7 at
9ef3336dfbe6; the promotion waits for it`, then `PR #108: final CI final.yml pending on
9ef3336dfbe6`, or `PR #108: final CI final.yml failed on 9ef3336dfbe6 (run 123)`.

### CI failures not pertinent to the PR

A CI failure normally becomes a round (`ci_failed`). A failure that does not depend on the PR,
such as a flaky test already on `main`, would spend one for nothing. So at the **first** CI
failure of a head the dispatcher first reads, in the log of each failed job on its own
(`CI.failed_log` of the job, whole; the job is the one in the check's link), the test
modules that failed: `scripts/run-tests.py` prints `FAILED MODULE <name>` for each of them and a
final `FAILED (modules=N, worker problems=M)` (#200). Every failed job must say it: a run where
the suite fails only in modules not pertinent to the PR and another job fails without naming any
(such as a benchmark) is not determinable.

- **None pertinent.** If no failed module is pertinent to the PR's diff, by the same
  correspondence between sources and tests as `local_tests = "changed"`
  ([Local tests](#local-tests)), the dispatcher re-runs the failed jobs once
  (`POST /repos/<repo>/actions/runs/<id>/rerun-failed-jobs`) and opens no round. A dispatcher
  comment with a `rerun` marker records the head, the runs, the modules and the links of the
  failed checks; the ledger, when on, records a `ci_rerun` event.
- **Pertinent, or not determinable.** A failed module pertinent to the diff, a failed check that
  is not a GitHub Actions job (a commit status), a failed job whose log lacks the
  `FAILED MODULE` lines or the final summary, a count that does not match, a worker problem: the
  failure is a round at once, as before, and nothing is re-run. A log that `gh` cannot read is
  not determinable either: the tick log then says why, with the error of `gh` (cut), as `CI rerun:
  the log of the failed job <name> (run <id>) cannot be read: <error>; CI round` (#545); the same
  goes for the lines of the failed step the CI round quotes (`the failed log of run <id> cannot
  be read (job <name>): <error>`), whose finding then gives the reason too, without the details
  of the host ([the CI finding](#the-ci-finding)).
- **While the re-run starts.** As long as GitHub still shows the very failed checks the re-run
  replaces (same links: a re-run job is a new check run), the dispatcher waits: no round, no
  review, no merge. A ready PR stays in `agent:ready-to-merge` meanwhile, and goes back to
  `agent:review` as for any CI running again on the approved commit.
- **Second failure.** One re-run per head: if the re-run fails too, the failure is a normal
  `ci_failed`, which counts as a round, and its comment cites the re-run (runs and modules). On a
  head whose review round asked for changes (#352) or approved (#359) the failure joins that
  round instead, without a round of its own ([one head, one round](protocol.md#approval-and-ci)).
  A new head starts again from its first failure.

Every `gh` of the dispatcher runs with a temporary directory of its own,
`<state_dir>/gh-tmp` (`TMPDIR`, created with mode `700`; #545): `gh` keeps there its cache
(`gh-cli-cache`, where `gh run view --log-failed` kept the logs it downloaded before #1159), which in the system's `/tmp` may belong
to another user, such as `root`, and not be writable by devloop's user.

The rerun needs **`actions: write`** on the dispatcher's app. Its token is minted with only that
permission. Without it (GitHub answers 403, or refuses to mint the token; also when the
dispatcher has no app and uses a `gh` login without the permission), or on any other GitHub error,
the dispatcher writes one line to the tick log (`CI rerun refused, …`) and the failure is a round,
as before. `ci_rerun_unrelated = false` turns the re-run off; the default is `true`. The re-run
also needs the project's `[tests]` with a `selection` and `ci_log_format = "run-tests"`
([Local tests](#local-tests)): without either nothing tells the failed modules or their
pertinence, and every CI failure is a round. A marker of
the `rerun` kind counts only when the dispatcher's identity wrote it.

Only a `ci_failed` is re-run this way: a CI failure on a PR that has no round left goes to
`agent:needs-operator` (`round_limit`), as before, unless it joins the review round of its head,
which takes no round of the limit.

Before the re-run, a failure whose every failed job never started, had no runner or ran no step
(#879) is no round at all, at the round limit too: it is a `ci_infrastructure` escalation, which
re-runs nothing and resumes by itself when the CI of the same head runs again ([CI failures of
the infrastructure](guide.md#ci-failures-of-the-infrastructure)). To tell it the dispatcher reads
each failed job (`GET /repos/<repo>/actions/jobs/<id>`) and its annotations
(`GET /repos/<repo>/check-runs/<id>/annotations`), with the `actions: read` and `checks: read`
its app already has; a job it cannot read leaves the failure to the rules above. A job whose
steps ran counts too when its only failed step is the upload of an artifact that GitHub refused
for the artifact storage quota (#1146): the dispatcher reads it in the failed step of [the CI
finding](#the-ci-finding), in its whole log and not only in the lines the finding shows, after
the re-run check, and no re-run is made when the
log of a failed job holds that refusal (`Failed to CreateArtifact: Artifact storage quota has
been hit`), since it would meet the same quota.

A fix that makes no commit, when the only open blocking findings of the PR are `ci` findings and
the CI of the head, read again once the fix is recorded, still fails (its checks, or with
`[ci] final_workflow` the run of its final part, `_final_ci`, as the snapshot folds it into the
checks), does not send the PR back to
a review of the same head (#1088): that review would read the same failed CI and spend a round
with nothing changed, a round granted with `/devloop grant-round` included. The fix record is
published, no review starts and no round counts: the PR goes to `agent:needs-operator` with a
`round_limit` escalation that says so («CI failed on the same head, no new commit: a new run of
the failed jobs is needed, or a `/devloop fix` that changes the code»), with the head and
`agent:review` to resume from, and the tick log says `fix without a commit and only ci findings
open, CI of <head> still failed: no review of the same head, no round`. A fix with a new commit,
or a merge of the base, goes to review as before, and so does one with other findings open or a
CI no longer failed (a new run passed or is running). The re-run of the failed jobs before the
round is not automatic here: it stays the operator's, from GitHub, as the re-run above stays
bound to its own conditions ([Granting a review round on an escalation to the
operator](guide.md#granting-a-review-round-on-an-escalation-to-the-operator)).

### The CI finding

A CI failure that becomes a round, or joins one, is a `ci` finding of the dispatcher, whose
detail says why the CI failed (#873). For each failed GitHub Actions job of the head (the job is
the one in the check's link) the dispatcher reads the log of its failed step (`CI.failed_log`:
since #1159 the job and its REST log with `gh api`, of which it keeps the failed steps, each line
after its job and step as `gh run view --job <id> --log-failed` printed it), whatever the
project's `ci_log_format`. When that read fails or returns no lines for a job that
`job_details` reports as completed and failed, the dispatcher reads again
the single-job REST log endpoint (`GET /repos/<repo>/actions/jobs/<id>/logs`, #1109), extracts
the failed step(s) from the job's step metadata (by `started_at`/`completed_at` window with
same-second boundary trimming—treating a window whose lines fall only in seconds shared with a
non-failing neighbour step without a matching step-name delimiter or error marker as empty—or by `##[group]`
header matching the step name when timestamps are absent) and applies the same line/character limits, failure-lines-first selection and host
redaction before putting lines into the finding. It quotes under the name of the
job its last lines, without the job, step and timestamp `gh` or the REST endpoint puts before each one and without
the colour codes:

- **Limit per job:** the last 40 lines, and 3000 characters in all; the oldest go first.
- **The failures first (#930).** When the last lines leave out lines that tell which tests
  failed and why, those come first, in the order of the log, within two thirds of each limit:
  Jest's `FAIL <file>` lines and its `● <suite> › <test>` blocks (not `● Console`), each with at
  most 6 lines that are not blank after its first and are indented more than it, and the lines
  of the other runners with `FAILED`, `Error:`, `AssertionError` or `Traceback`, or that start
  with unittest's `FAIL: ` or `ERROR: `. The first lines of the blocks come before their other lines, and a block that
  comes again with the same lines under the same `FAIL <file>` (Jest's summary of the failing
  tests) is shown once: tests with the same name in other files are other failures. Then a `…`
  line when lines are left out, and the last lines of the log within what is left, where a
  failure line among them counts once. A log without such lines before its last ones gives its
  last lines, as before.
- **The workspace of the runner (#1199).** The runner may be another host than the
  dispatcher's, whose paths no map knows: before the limits, and after the colour codes are
  removed, since a code just before a path would hide it, the absolute path of its workspace
  (`<work>/<name>/<name>`, under a directory `work`, as `/home/runner/work/<name>/<name>` of
  the hosted runners, `_work`, as under the directory of a self-hosted runner, or `/__w`, as
  `/__w/<name>/<name>` of a job in a container; on Windows `<drive>:\a`, as
  `D:\a\<name>\<name>` of the hosted runners, or a `_work` or `work` under the drive, with `\`,
  `\\` or `/` as the separator) becomes `$GITHUB_WORKSPACE`, in the lines of the failed steps
  and in the tail of a run without jobs, so in the text of the finding and in its marker alike.
  The paths relative to the repository after it stay, with their separator
  (`File "$GITHUB_WORKSPACE/tests/test_x.py", line 7`, `$GITHUB_WORKSPACE\tests\test_x.py`), and
  so do the verdict, the keys of the findings and the names of the jobs.
- **Limit of the finding:** the comment holds the finding twice, in its text and in its marker,
  where a character that is not ASCII takes up to twelve characters before Base64. So the lines
  of all the failed jobs share a budget measured as the marker serializes them: 20000
  characters, or less when the rest of the record (the receipt, the names of the failed checks
  in the title and in the summary, the earlier findings) leaves less room in the marker within
  the size GitHub accepts. The names of all the jobs (cut at 100 characters) come first, then
  the rest goes in equal shares to the lines of all the jobs, a job that needs less leaving the
  rest to the others. Every failed job is shown, with fewer lines when there are many, down to
  the last character of its last line, never an empty block; only when not even the name and
  that character (as the marker serializes it) of every job fit, with hundreds of jobs or a
  budget cut by the rest of the record, are the last ones just named, in at most 1000
  characters and a quarter of the budget. The comment stays within the size GitHub accepts.
- **Log not available (#1055, #1109).** The log of a failed job may not be readable yet, or have
  no lines for its failed step (the run archive that `gh run view --job --log-failed` read before
  #1159 came only once the whole run was complete): for a completed failed job the dispatcher
  reads the single-job REST log endpoint again (#1109).
  When neither source yields lines for the failed step of every failed job, the finding never
  goes out without them: the
  `ci_failed` action ends without a finding, a round or a label changed, and the next tick reads
  the logs again, without holding the dispatcher. The wait lasts `[ci]
  required_timeout_minutes` (default 30) from the first read without the log of a failed job of
  that head and attempt of its run, recorded in the journal of the turns (`ci_log_wait`) so
  that a restart does not start it again, nor another job of the same attempt that fails later
  without its log. The attempt is the `run_attempt` of the failed job (`job_details`): a re-run
  from GitHub, of all the failed jobs or of only some of them, is a new attempt, with a wait of
  its own. An attempt that cannot be read counts as the wait already recorded for that job,
  else the latest one of the run, else a provisional wait of the job, which becomes that of
  its attempt, with the time of that first read, once the attempt is read. The tick log
  says `the log of the failed step of <jobs> is not available yet: the ci finding waits for it`.
  After the wait the PR is escalated as `ci_infrastructure`, a technical failure of the CI
  ([CI failures without the log](guide.md#ci-failures-without-the-log-of-the-failed-step)).
  Its comment names each job and why: no lines, or the error of `gh` (cut), with the names of
  the parameters in place of the paths the [redaction](#host-details-in-the-published-texts)
  knows, then `<host path>` in place of any other absolute path and `<key file>` in place of
  the name of a key file; the tick log keeps the whole error.
- **No job to read.** When no failed check is a GitHub Actions job (a commit status), the
  finding quotes, as before #873, the last 80 lines of the failed log of at most two runs, or
  why each cannot be read.

The same lines go to the [summary of the CI](#summary-of-the-ci-in-the-prompts) in the review and
fix prompts.

### Summary of the CI in the prompts

The agents have no network and cannot run the whole suite in their turn: they cannot measure the
suite after their change (its duration, the number of tests). So the review and fix prompts get
a **CI of the head** section that the dispatcher reads with its own identity (#300):

- **Each check** of the head, with its outcome and its duration (from `started_at` to
  `completed_at` of the check run; `still running` for one in progress, `duration not known`
  for a commit status).
- **The suite.** For each completed GitHub Actions job, the dispatcher reads the whole job log
  (`CI.job_log`: its REST log, `GET /repos/<repo>/actions/jobs/<id>/logs`, since #1159; the job
  is the one in the check's link) and, when the job
  runs `scripts/run-tests.py`, shows its final lines `Ran N tests in S (… modules, … split by
  class, … jobs)` and `Slowest: …`. A job without the first of these lines (unittest's own
  `Ran N tests in S` has no parentheses) shows only its outcome and duration. The dispatcher
  reads the logs only when the project declares `[tests] ci_log_format = "run-tests"`
  ([Local tests](#local-tests)); without it every job shows only its outcome and duration.
- **The failed step.** For each failed GitHub Actions job, whatever the format, the last lines of
  its failed step, after the lines that tell which tests failed and why (#930), as the
  [CI finding](#the-ci-finding) quotes them, or why its log could not be read (#873): the
  reviewer judges from them whether the failure concerns the PR.
- **Log not readable.** A log `gh` cannot read (expired, deleted, an error from GitHub) shows
  `the job log could not be read: its test summary is not available`, and the action goes on;
  checks that cannot be read at all leave the section saying the summary is not available. The
  review and the fix never wait for, nor fail on, the summary.

The fix prompt shows the CI of the head the reviewer saw, the PR's head before the fix. A head
without checks that conflicts with the base has no CI to show (#392): the section says so. The
same values go to the `ci_round` event of the [ledger](protocol.md#evidence-and-telemetry).

### Evidence of a blocking finding

Each blocking finding of a review carries `evidence` (#481), a string required by the schema
of the blocking findings in [`devloop/schemas/review.json`](../../devloop/schemas/review.json)
(the non-blocking ones do not have it): the scenario that shows the defect (a test that fails,
a command with its output, a concrete input and the behaviour observed) or, for a defect that
cannot be run, the precise reference to the code and to the rule it violates (issue, ADR,
document) with the quotation. The prompts use it this way:

- **Review prompt** (`devloop/prompts/review.md`). It asks for the evidence of every blocking
  finding, checked by the reviewer, and says what devloop does without it. In a later round, a
  finding disputed because its evidence does not hold is withdrawn (`withdrawn`) or kept
  `unresolved` with new evidence in its `note`. The previous rounds list each review's
  assessments of the earlier findings, with that new evidence.
- **Fix prompt** (`devloop/prompts/fix.md`). Each open finding shows its `Evidence:` and, after
  a later round, the latest assessment of its owner (`Latest assessment by its owner`), with the
  new evidence that answers a dispute; the assessments of other reviewers are left out. The
  implementer verifies them first (runs its scenario again, or reads again the code and the rule
  it cites) and disputes (`disputed`) one whose evidence does not hold, with the outcome of the
  verification in the `note` of its response, instead of fixing it to converge sooner.
- **Advisory review prompt** (`devloop/prompts/advisory.md`). The field `unfounded` of
  [`devloop/schemas/advisory.json`](../../devloop/schemas/advisory.json) lists the findings of
  the quorum whose evidence does not hold and the fixes that were not needed, in the section
  "Findings without evidence or fixed without need" of the advisory review, named in the
  project's [language](#language-of-the-texts) as the review names it. The previous
  rounds it reads list, under "Blocking findings without evidence", the findings devloop
  demoted, each as `round/reviewer/ID` with its detail.

A blocking finding with an empty `evidence` is recorded as non-blocking, with
`without_evidence: true`, and does not send the PR to the fix; one with `security: true` stays
blocking (see [Structured review](protocol.md#structured-review)). A request for changes left
with nothing else to fix becomes the neutral verdict `unproven`: it is no approval, neither for
the quorum nor for clearing a `trust_policy` (#461), so the PR is not promoted and gets a new
review of the same head, within the round limit. The field is in the output
schema the CLIs enforce: a review whose blocking finding lacks it fails validation like any
other incomplete answer.

**How the reviewer judges** (#821). The review prompt asks the reviewer to verify a finding
against the callers, the guards and the tests that reach the changed code before reporting it;
to report a defect already on the base as such, non-blocking unless the PR makes it worse, and
to block on what the PR introduces or leaves undone of the issue; to accept that a review may
have no finding; to lead with a structural problem, proposing the move. It reads the tests
before the code: for each behaviour the issue asks for it names the test that would fail and the
condition that, inverted, makes it fail, and tries it (inverts, runs the module, restores) when
the permissions of its turn allow it; a behaviour no test would make fail is a finding. The
description of the PR, the coverage map, `host_step` and `operator_step` are titled in the
prompt as the author's claims, to verify on the diff. From the second round on it verifies the
previous round's blocking findings first, then what changed since the head that round reviewed,
while the trust policy is still assessed on the whole diff. The advisory review prompt keeps the
rules that apply to it, its PR description titled the same way: since it cannot edit files, it
names the test and the inverted condition with the reasoning, without the experiment. They are
rules of the prompts only: the schema of the findings and the verdicts do not change.

**The risk of the merge** (#825). The implement prompt asks to end the description of the PR
(`pr_body`) with the section `## Merge risk`, its title and items in the project's language
(`## Rischio del merge` in Italian), with three items of one sentence each: the reversibility
(whether a revert undoes the change, and if not why), the blast radius if it is wrong, and how
to notice it (the symptom and where). The review prompt (item 10 of "What to check") asks to
check it against the diff: a section missing, or one that does not match the diff, such as a
reversibility declared but false, is a finding. The dispatcher does not rewrite the description
after a fix: the output of a fix has the field `merge_risk`, empty unless the fix changes the
risk or answers a finding on the section, and then the three items updated. devloop publishes
them in the comment of the fix (under "Merge risk, updated by this fix"), records them in its
marker (`merge_risk`, redacted as the other texts of the record) and gives them to the
reviewers of the next rounds among the previous rounds of the review prompt, where the latest
replaces the section of the description; an output without the field (written before it
existed) keeps the section in force. The verdicts, the merge and the classes of escalation do
not change.

**The reuse** (#1068, decision of the operator on
[#1068](https://github.com/brushtyler/devloop/issues/1068#issuecomment-7684136370)). The
implement and fix prompts ask, before writing new code, to search the repository for components,
helper functions, services and styles that already do the same thing and reuse them, extending
them when needed; to follow the library and the conventions the project declares in its rules
(its instruction files, such as `AGENTS.md`, or a document they cite); and to extract a pattern
that appears for the third time, or that the specification names as a common element, into a
shared element, moving the nearby occurrences to it, within the scope of the issue. The
description of the PR has a line `**Reuse:**` (`**Riuso:**` in Italian), and so does the
`summary` of each fix: what was reused, what extracted, what duplicated and why. The review
prompt has an item 11 of "What to check", the duplication: a change that reimplements something
the project already has, which would serve as it is or with a small extension, is a blocking
finding, which names the existing element and the move; a pattern repeated for the third time
and not extracted is a non-blocking finding, blocking only when the rules of the project ask for
the extraction; the line `Reuse` of the description is checked against the diff. The readiness
check cites in `references` the library, the components or the conventions the project declares
for the area the issue touches ([guide](guide.md#readiness-check-before-implementation)): devloop gives them to the
implementer in the section "References from the readiness check" of its prompt, after the
acceptance criteria, and nothing when there are none or the check is off. The references are
informative: never a gap, never part of `ready`. The schemas of the findings, the verdicts and
the merge do not change.

**An empty declaration written as quotes** (#893, decision of the operator on
[#893](https://github.com/brushtyler/devloop/issues/893#issuecomment-7461117649)). A value of
`host_step`, `operator_step` or `merge_risk` that a turn returns, or that a record already
carries, is absent when, without spaces and line ends, it is empty or made only of quotes (`"`,
`'`, `` ` ``, `“`, `”`, `‘`, `’`): `""`, `''`, `“ ”` declare nothing, as the empty string. No
other word does: `-`, `none`, `nessuno` or `n/a` remain a declaration. The dispatcher makes such
a value the empty string as soon as the turn returns (`schema.without_blank_declarations`), and
reads it as absent in the records written before (`hoststep.latest`, `operatorstep.declared`,
the comment of a fix, the previous rounds of the review prompt). So it neither holds the
auto-pin nor waits for `/devloop operator-step done`, and a `merge_risk` so written does not
replace the section "Merge risk" of the description, which stays in force. The other rules of
the two declarations do not change: an empty one in a fix still replaces the one before.

**The turns without network** (#880). The implement and fix prompts say that the turn has no
network (`gh`, `curl` and any access to GitHub are refused) and where it finds the data of
GitHub it needs: in the prompt, read by the dispatcher. A fix that needs a log it does not have
stops as `blocked` and asks for a `/devloop fix` that cites its run or job. Of a
`/devloop fix`, the dispatcher reads the links of GitHub Actions runs
(`https://github.com/<owner>/<repo>/actions/runs/<run>`) and jobs (`…/job/<job>`) of
the project's `repo` that the requests cite, and adds to the prompt, after the requests, the
section "Logs cited in the requests": for each run or job, the error lines of its failed jobs
(`CI.failed_log`, the last 80 lines, the limit of the `ci` finding), in a fenced
block that cannot carry a marker, or that its log could not be read. It reads at most 5 per fix
(`MAX_CITED_LOGS`) and names the rest; a link of another repository is never read, and is named
as ignored, in the prompt and in the run.log. The output of a fix has the field `title`, empty
unless the fix changes the title of the PR: devloop applies it on one line, within the 256
characters of GitHub, with the client and the permissions of the comment of the fix
(`pull_requests: write`), before that comment, which notes it ("Title of the pull request
changed by this fix"); one equal to the current title changes nothing, and one GitHub refuses
is logged and noted as not applied, without stopping the fix. When the outcome of the PATCH is
unknown (a timeout, a connection lost after sending, a 5xx answer: GitHub may have applied it and
lost the answer), the adapter reads the title back: the new one counts as applied, another one
gets the PATCH once more; when the outcome stays unknown, the comment says that GitHub did not
confirm it, not that the title stayed, and the marker does not record it. An output without the
field (written before it existed) keeps the title.

### Integrity check of the diff

An agent can make the tests and the CI pass by loosening the checks instead of fixing the code.
The integrity check (#820, [`devloop/integrity.py`](../../devloop/integrity.py)) finds those
changes in the diff of the PR against its base, from their merge base as GitHub shows it, with
regular expressions and counts: no agent turn, no token. The rules read only the lines the diff
adds or removes, never whole files, so a file that already had a suppression is not flagged
again.

**When.** The dispatcher runs it before the reviewers of every new round, and before the
promotion of a PR at [level 0](#level-0-no-review). On that head:

- an open integrity finding the head no longer has is closed `resolved` by `integrity`, in a
  `finding` record of the dispatcher;
- a hit that no integrity finding covers yet (open, withdrawn, or closed by the operator) is a
  new blocking finding. The new findings are a round of their own, a review record of the
  dispatcher with source and owner `integrity`, which sends the PR to the fix as a CI failure
  does, and counts against `max_review_rounds` as a CI round. No reviewer runs on that head:
  the review starts on the head of the fix. At level 0 the findings stay open and the PR goes
  to the operator.

Each finding carries its file, its line (of the head for an added line, of the base for a
removed one, 0 for a whole file), its `rule` and a `fingerprint` (rule, file and text of the
line, whitespace collapsed, the net count of a rule that counts, and the rank of the hit among
those with the same text in the file), so that the same hit on a later head is the same finding,
wherever its line moved. A finding thus covers only the hit it names: one more line with the same
text, or a larger or smaller net count, is a new hit and a new finding, and the old one, no
longer on the head, is closed `resolved`. A finding of a rule that counts lines
(`assertions_removed`, and `test_removed` for Java) also records `removed`, the identities of
the lines of the base it removes (#986), each `<digest>:<rank>@<base>`: the short digest of
the line (SHA-256, 8 hex characters, whitespace collapsed), its rank among the lines of the file
at the merge base of the PR with the same digest, from 0, and the short digest of that file as
it is (SHA-256, 12 hex characters). Two lines of the base with the same text, two identical
assertions or two `@Test`, are thus two lines. Once the
finding is withdrawn, or closed by the operator, it covers those lines, not its fingerprint:
before anything else the hit of its rule and file on a later head loses the lines the closed
findings cover, and is no hit when none is left, whatever its net count; with lines left, it is
a hit of those only, at the first of them, its net count their number. A withdrawal covers its
lines on the same base only: when the base branch merged into the PR changes the file at the
merge base, a rank may name another line with the same text, even with as many of them, so
every line removed has an identity no closed finding covers, and is a new hit. Without the file at the merge base, or when it does not hold the line where the
diff says, the hit records no lines. A record too long for a GitHub comment drops the
identities before it is written, longest list first, and those findings, like one with no lines,
cover by their fingerprint only, as those written before #986
([When a withdrawn finding comes back](guide.md#when-a-withdrawn-finding-comes-back)). The
reviewer sees it among the open findings, the fix
receives it as the others, and the fix of a round of the check does not wait for the CI of its
head.

**The rules.** For Python (`.py`), JavaScript and TypeScript (`.js`, `.jsx`, `.mjs`, `.cjs`,
`.ts`, `.tsx`, `.mts`, `.cts`) and Java (`.java`). A test file is one under a directory `test/`,
`tests/`, `__tests__/`, `spec/` or `src/test/`, a `test_*.py` or `*_test.py`, a
`*.test.*` or `*.spec.*` script, a `*Test.java` or `*Tests.java`, or one that matches a glob of
`[integrity] test_paths`.

| Rule | What counts |
|---|---|
| `test_file_deleted` | a test file deleted |
| `test_removed` | in a test file, a Python `def test…` or a JS/TS `it(…)`/`test(…)` removed that no definition the diff adds with the same name or title makes up for (a test moved or rewritten in place is not removed). Each added definition makes up for one removed only, in its own hunk first, then in its file, then in any file: two `test_ok` removed, in two classes, and one added are one test removed. Only then, in the same hunk, a definition removed and one added with another name, both left over, make up for each other one to one, as a test renamed in place (#857): no hit, its assertions still count for `assertions_removed`, and the review records of the round name it (`renamed_tests`, the integrity round's or else the reviewers'; at level 0, the promotion's `policy` record and comment); removed in one hunk and added with another name in another is still a test removed. A Java `@Test` removed more than added in the file |
| `skip_added` | in a test file, an added `@unittest.skip…`, `unittest.skip…(`, `pytest.mark.skip…`, `pytest.skip(`, `.skipTest(`, `.skip(`, `xit(`, `xdescribe(`, `xtest(`, `@Disabled`, `@Ignore` |
| `assertions_removed` | in a test file, more removed than added lines with an assertion (`assert…`, `self.assert…`, `expect(`): one finding per file, with the net count |
| `suppression_added` | in a source file, an added `# noqa`, `# type: ignore`, `# pragma: no cover`, `eslint-disable`, `@ts-ignore`, `@ts-expect-error`, `istanbul ignore`, `NOSONAR`, `@SuppressWarnings` |
| `empty_handler` | an added `except …:` whose body is only `pass` or `...`, a `catch` with an empty block |
| `stub_added` | an added `raise NotImplementedError` or `TODO` in a source file |
| `threshold_lowered` | for a threshold of `[integrity] thresholds`, a value removed and replaced by a lower one, or removed and not replaced |
| `custom:<name>` | a rule of `[integrity] rules` |

**`[integrity]`**, in the [project file](#project-file) (or the installation, or the overlay):
what the project adds. Each key is a restriction: the entries of the project file add to those of
the installation and of the overlay, and nothing turns a built-in rule off. A key that does not
parse stops devloop at startup. `[integrity]` is a trust key of the journal.

```toml
[integrity]
test_paths = ["checks/*.py"]           # more test files, fnmatch globs

[[integrity.rules]]
name = "no-sleep"                      # the rule custom:no-sleep: lowercase, digits, "_", "-"
pattern = 'time\.sleep\('             # a Python regular expression
paths = ["src/*"]                      # optional: every file without it
lines = "added"                        # optional: "added" (default) or "removed"

[[integrity.thresholds]]
path = "pyproject.toml"                # the glob of the files that hold the threshold
pattern = 'fail_under\s*=\s*([0-9.]+)' # its first group captures the number to guard
```

**Who closes an integrity finding.** Never another reviewer's assessment alone:

- the dispatcher, `resolved`, when a later head no longer has the hit;
- a reviewer, `withdrawn`, in its assessment of the finding, when its `note` holds a citation
  `Citation: <source> "<text>"` and devloop finds `<text>`, at least 10 characters, literally
  (whitespace collapsed) in `<source>`: `issue`, the title and body of the issue as devloop took
  it on (a text changed since the request snapshot of the ledger cites nothing); `approve`, a
  [`/devloop approve`](guide.md#changes-to-the-trust-policy) of the operator on the issue; the
  path of an ADR under the ADR directory (`[prompts.adr] dir`, by default
  `docs/adr/`) on the base branch. Without one the finding stays open, and the dispatcher says
  so on the PR; a round that approves with it open goes to the operator as `open_findings`;
- the supervisor's identity, with `/devloop finding <key> withdrawn <reason>` as the first line
  after the attribution header of a comment, the reason holding such a citation: only
  `withdrawn`, only for an integrity finding; anything else of it on an open finding is
  ignored and logged, while its command on a finding already closed is skipped in silence, as
  anyone's (#909);
- the operator, with `/devloop finding <key> resolved|withdrawn <reason>`, with no citation.

The closure of a reviewer or of the supervisor is a `finding` record by `integrity`, with the
author and the verified `citation` ([Findings and who closes them](protocol.md#findings-and-who-closes-them)).
How to close an intended one: [Intended integrity findings](guide.md#intended-integrity-findings).
`devloop status` lists, under each PR, its open integrity findings: key, rule, file and line.

### Documentation map

`[docs] map` (#203) maps code paths to the documents that describe them, so that the documents
follow the code. It is the documentation phase of devloop:

```toml
[docs.map]
"devloop/" = ["docs/devloop/guide.md"]
"devloop/ports.py" = ["docs/architecture.md"]
"scripts/run-tests.py" = ["docs/development.md"]
```

A key is a directory prefix ending in `/` (it covers every file under it) or a file, matched
exactly; both are relative to the root. A value is a non-empty list of documents. devloop stops at
startup on an absolute path, an empty key, list or document, a `.`, `..` or empty segment, a
backslash or a pattern character (`*`, `?`, `[`, `]`: `dispatch_*.py` is written as one key
per file), and a directory given as a document (a value ending in `/`). Loading the configuration
checks its shape only, not whether the documents exist (#210): they belong to the repository
devloop works on, not to the installation, and a [pin](guide.md#pin) does not extract them into the copy.
The [local overlay](guide.md#local-config-as-an-overlay) may add or replace keys.

The prompts list the documents mapped to the files of the diff, the same diff the
[local tests](#local-tests) use: from the merge base with `origin/main` to the current content of
the worktree, read again for each prompt. A mapped document that is not a regular file of that
worktree (absent, a directory or a symlink) is omitted from the list, with a line in the log
(`docs.map: <document> is not a file of the worktree; omitted from the prompt`); a key of the
whole map left without documents is omitted too. It is not an error.

| Prompt | Documents |
|---|---|
| First implement attempt | The whole map, since the diff is still empty: the implementer applies it to its own diff before finishing |
| Later implement attempts (after failed local tests), fix | The documents mapped to the current diff, each with the files it comes from; the implementer updates those whose described behaviour changes |
| Review | The documents mapped to the PR's diff. A documented behaviour that the change alters without updating its mapped document is a **blocking** finding; a mapped document that stays correct without changes is noted in `checks_performed` |

A file that no key covers asks for nothing, and a diff without mapped files adds no section to
the fix and review prompts. The map adds no turn and changes no budget or round. It grows with
later issues.

### Visual references

`[visual_references]` (#1061), of the [local overlay](guide.md#local-config-as-an-overlay) only
and off by default, gives the implementer and the fixer the reference images of the views of a
project with a visual specification (mockups, design images):

```toml
[visual_references]
directory = "design/reference"           # the directory of the images
index = "design/reference/index.json"    # the JSON index of the views
```

Both keys are paths relative to the root of the repository, without a leading `/`, a
backslash, or an empty, `.` or `..` component, and go together: without the table the reference
is off, and a table without one of them, or with another key, stops devloop at startup. devloop
turns it on for no project by itself. Two more keys, optional and together, give the reviewers
the screenshots of the head (#1062,
[visual comparison of the reviewers](#visual-comparison-of-the-reviewers)): `ci_workflow`, the
file name of a workflow (`name.yml` or `name.yaml`, without a directory, as
`[ci] final_workflow`), and `ci_artifact`, the name of the artifact it uploads (letters, digits,
`.`, `_` and `-`, at most 100). One without the other, or a value of another form, stops devloop
at startup.

**The index** is a JSON object with the list `views`; each view has a unique `id` (a word
without spaces nor backticks), its `route`, its `image`, relative to `directory`, and its
`viewport`, with `width` and `height` positive integers; other keys are ignored:

```json
{"views": [{"id": "home", "route": "/", "image": "home.png",
            "viewport": {"width": 1280, "height": 720}}]}
```

The image is a `.png`, `.jpg`, `.jpeg`, `.gif` or `.webp` file. devloop checks the whole index,
not only the views an issue names, and refuses it with a clear error (an escalation of class
`configuration`, before any turn) when it is missing or not JSON, when a view lacks a field or
has one of another form, when an id is repeated, when an image is missing, has `..` or is
absolute (outside `directory`), or when any component of the path of the directory, of the
index or of an image is a symbolic link.

**The views of an issue** are those it lists in its section "Viste visive"
([guide](guide.md#visual-references-of-an-issue)). Without the section, or with the table off,
devloop neither reads nor checks the index, and the turns are as before. A section that is
repeated, empty, or holds anything but a bullet list of ids, or an id the index does not have,
stops the issue before its implementer starts, with the same escalation.

**The revision.** The index and the images are read in the commit the branch of the first turn
of the implementation starts from (the base before that turn), never in the worktree. Until the
PR is opened devloop keeps that commit, with the two paths and the ids of the issue, in
`<state_dir>/visual-references.json`, bound to the text of the issue and its comments; then the
PR marker records it ([protocol](protocol.md#pr-marker)). When that file cannot be written no
turn starts: the implementation escalates to the operator (class `failure`, with the step for a
`/devloop retry`), since a restart would lose the reference and a retry would read another one. The test retries of the
implementation, its retries before the PR (after a timeout or another failure, with
`/devloop retry` or `agent:ready` again, after a restart too, whatever the base of the new
branch) and every fix of the PR (after a round or asked with `/devloop fix`) read the same index
and images, whatever a sync or a later change of the overlay does; an issue whose text changed
in between takes them again from the base of its new branch. A reference changed in a PR holds for the PRs opened after
its merge, never for that PR. A PR opened before #1061, without the record, gets no reference:
its fix runs as before, with a line in the log when the table is on and its issue has the
section; devloop rebuilds no base from `main`.

**The turns.** For each invocation of the CLI of an implement or fix turn devloop writes the
images of the views in `.devloop-visual/` of the worktree (`01-home.png`, …, in the order of the
issue) and removes the directory after it, whatever its outcome, before the local tests and the
commit; a worktree that already has that path stops the turn. The prompt gets a section "Visual
references" with each view, its route, its viewport and the path of its image, and asks to
follow the structure of the references and to list, with their reasons, the structural
differences that remain: the implementer in the description of the PR (`pr_body`), the fixer in
its `summary`. How the agent looks at the images depends on its CLI:

| CLI | Images |
|---|---|
| claude | It reads the files with its tool for files: they are in its working directory |
| codex | Attached to the prompt, one `--image=<path>` each |
| agy | None: the turn runs without the reference and its prompt has no section; the log of the dispatcher says so (`the visual reference is skipped`). The turn does not fail |

devloop compares no pixels.

### Visual comparison of the reviewers

With `ci_workflow` and `ci_artifact` in `[visual_references]` (#1062), the reviewers of a PR whose
marker records a visual reference compare, view by view, the reference image with the
screenshot of the head that the CI of the project took. The project takes the screenshots, in
its own CI: devloop only defines the contract below, never starts the application, and gives
the agents no network access they did not have. devloop turns it on for no project by itself:

```toml
[visual_references]
directory = "design/reference"
index = "design/reference/index.json"
ci_workflow = "screenshots.yml"      # the workflow that takes the screenshots
ci_artifact = "screenshots"          # the artifact it uploads
```

**The run.** At every review devloop reads the runs of `ci_workflow` on the exact head of the PR
(`head_sha`), whatever their event, and takes the latest one completed with success; a re-run
counts at the time it started last. A run of another commit is never taken: after a fix or a
sync the head changes, and the next review acquires the screenshots of the new head again.

**The artifact** is the newest one named `ci_artifact` of that run and of that head, not
expired, at most 50 MiB: a zip archive with `manifest.json` at its root, and the images. The
manifest lists the screenshots; each has `sha`, the commit photographed, `view`, the id of the
view in the index of the references, `viewport`, with `width` and `height` positive integers,
and `path`, the image inside the archive (`.png`, `.jpg`, `.jpeg`, `.gif` or `.webp`):

```json
{"screenshots": [
  {"sha": "<the 40 hex of the head>", "view": "home",
   "viewport": {"width": 1280, "height": 720}, "path": "home.png"}
]}
```

`sha` must be the head of the PR: a `pull_request` run checks out the merge GitHub synthesises
with the base by default, whose screenshots devloop refuses. The job checks out the head, and
writes its commit in the manifest:

```yaml
name: Screenshots
on: pull_request
permissions:
  contents: read
jobs:
  screenshots:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.event.pull_request.head.sha }}  # the head, not the merge
      # The project builds and starts its application, and takes one screenshot per view
      # of its index, at its viewport, into shots/ (for example with Playwright).
      - run: ./scripts/screenshots.sh shots
      - name: The manifest
        run: |
          sha=$(git rev-parse HEAD)
          jq -n --arg sha "$sha" '{screenshots: [
            {sha: $sha, view: "home", viewport: {width: 1280, height: 720}, path: "home.png"}
          ]}' > shots/manifest.json
      - uses: actions/upload-artifact@v4
        with:
          name: screenshots
          path: shots/
```

**The extraction** is in memory, never with the names of the archive: an archive with an
absolute path, a `..` component, a backslash or a symbolic link among its entries is refused
whole, and so is one larger than 200 MiB once extracted (25 MiB a file) or whose data cannot be
decompressed. The manifest is
checked whole: a missing field, a view twice, an image missing or of another format, a `sha`
other than the head make the whole artifact unusable. The images reach the disk only in
`.devloop-visual/` of the copy of the reviewer, under names devloop gives them
(`01-home-reference.png`, `01-home-head.png`, …), for that turn only.

**The review.** For each view the issue declares, with a screenshot of the same viewport as its
reference, the reviewer gets the reference image, read from the base recorded in the marker as
the fixes read it, and the screenshot of the head, and its prompt a section "Visual comparison".
A **structural visual difference** (a block, a filter, a button, a table or a part of the layout
missing or different in the head) is a blocking finding, as any other, and follows the same
cycle in the next rounds; a difference of real content (texts, numbers, data, pictures) is not
one. The judgement is the reviewer's: devloop compares no pixels. How the reviewer looks at the
images depends on its CLI, as for the implementer: claude reads the files; codex gets them
attached, the reference of each view before its screenshot; agy gets none, its prompt has no
section, and the log says so (`the visual comparison is skipped`): the review does not fail.

**What cannot be compared** never fails the review nor holds the PR, and adds no requirement to
the promotion or the merge. Without a successful run of the head (the CI still running included),
without the artifact, with an archive or a manifest refused, with screenshots of another commit,
or with references that cannot be read (a PR without the record whose issue declares views, or
a recorded base git cannot read, included), the reviewer compares nothing; a view without a
screenshot, with another viewport, or whose reference or screenshot is not a whole image of its
format, is left out alone. devloop checks the structure of each image before any CLI gets it
(the signature, and for PNG its chunks, their CRC, a header a decoder reads, and the zlib data
of its pixels, which must hold exactly the scanlines the header declares, each with a known
filter; for JPEG, GIF and WebP their header and end), since a CLI that cannot decode an attached
image fails the turn; it is not a full decoder. So a review turn of a CLI that gets the images
attached (codex) that fails by itself, neither stopped after the timeout nor with every model
unavailable, runs once more without them, as a review without the comparison: the log says
`it runs again without them`, and the note says that the CLI failed with the images attached;
a second failure is the review's, as without the comparison. The prompt says what was skipped,
the log of the dispatcher says why
(`the visual comparison is skipped`), and devloop adds to the review a non-blocking note,
`Visual comparison skipped` ([protocol](protocol.md#structured-review)). Without `ci_workflow`, or for an
issue that declares no view, nothing changes.

### Budget envelope

`[budget]` (#365, ADR 0004, section 3.3 and P2-5a) books each turn of an agent, before its CLI
starts, in the envelope of its [story](protocol.md#story-identity), with the calculations of the
`core` package (`core/budget.py`), and refuses a turn the envelope does not cover. It is **off by
default** (`enabled = false`, ADR 0004, D8): then devloop books nothing, the
[turn journal](protocol.md#turn-journal) has the same events as before, and the other keys of the
table, when present, are only checked for shape. Its values are the operator's decision (D2):
devloop proposes none, and the distributed `config.toml` shows the table without values.
**It cannot be turned on yet**: see the
[prerequisites of activation](#prerequisites-of-activation) below.

```toml
story_identity = true
[budget]
enabled = true
turns = <turns>                 # turns of the story, in total
wall_seconds = <seconds>        # from the first booking of the story
metered_usd = <dollars>         # measured spend
cli_estimate_usd = <dollars>    # estimates (claude's total_cost_usd)
[budget.role_turns]             # per role: the kind of the turn
implement = <turns>
fix = <turns>
review = <turns>
sync = <turns>
[budget.phase_turns]
implementation = <turns>
[budget.usage.codex]
model = "unmetered_quota"
reason = "<why>"
[budget.usage.agy]
model = "unmetered_quota"
reason = "<why>"
[budget.usage.claude]           # or reserve_per_invocation, with both dollar kinds
model = "unmetered_quota"
reason = "<why>"
```

With `enabled = true` every value is required, with no default, and devloop stops at startup
when one is missing or invalid:

| Key | Value |
|---|---|
| `turns`, `wall_seconds` | Whole numbers of at least 1: the turns of the story in total, and the seconds from its first booking with the budget on (not from its takeover) after which no turn starts |
| `metered_usd`, `cli_estimate_usd` | Dollar caps above 0, kept apart as in the engine: measured spend and estimates. A cap is exhausted at equality, so 0 would refuse every turn. No CLI of devloop reports a measured spend; claude reports an estimate |
| `role_turns` | A whole number of at least 0 for each role: `implement`, `fix`, `review`, `sync`, and `conclave` and `advisory` when the [conclave](guide.md#conclave-on-a-block) or the [advisory review](guide.md#advisory-review-for-the-operator) is configured. The role of a turn is its kind |
| `phase_turns` | A whole number of at least 0 for each kind of phase: `implementation`, the only one of the current flow |
| `usage.<agent>` | The rule for unknown usage of each agent, required for every one, with a `reason`. codex and agy, whose CLI reports no cost, accept only `model = "unmetered_quota"` (no reserve in USD: only the turn caps bound it, D2). claude reports its estimate only when a turn completes, so it needs one too (#396): `unmetered_quota`, or `"reserve_per_invocation"` with `metered_usd` and `cli_estimate_usd` above 0 (a reserve booked before each turn). Its estimate, when reported, is charged with either |

Also on: a story is the unit of the envelope, so `enabled = true` needs `story_identity = true`.
A token cap (any key with `token` in its name, in the table, in `role_turns` or in a rule) stops
devloop at startup, on or off, with `token caps are not supported yet`: the envelope holds turns,
time and attested dollars only, and the semantics of token caps are decided apart. An unknown
key, or a rule for an agent that is not configured, stops it too. The key needs a restart.

**The booking.** Before each turn, retries and fallback models included, the dispatcher checks
the envelope of the story of the turn's issue (the root, or a child the dispatcher associated
with it) and writes the booking in the turn's intent in the journal (`budget`), in the same step
and under the same lock: two parallel turns of a story never both take its last place. The rule
of an agent covers every model of its chain: a fallback runs on the same CLI. A turn is refused,
before its intent, its ledger record and its CLI, when:

- the story has used its turns in total, of the turn's role or of its phase, or its time
  (`LIMIT_REACHED`);
- a dollar cap is exhausted, or the reserve of the turn would pass it (`LIMIT_REACHED`);
- a turn of the story returned without a dollar figure and its agent has no rule: unknown is not
  counted as zero (`LIMIT_REACHED`). With every agent's rule required, claude's included, this
  applies only to a booking made without one;
- a turn of the story has no confirmed outcome: one without outcome that does not run in this
  process, or `uncertain` and not reconciled (`OUTCOME_UNCERTAIN`). A turn running in a parallel
  action of the same story counts, and does not refuse;
- the turn's role has no cap in the frozen envelope of the story, because it was configured
  after its first booking (`ROLE_NOT_IN_ENVELOPE`, see below);
- its issue belongs to no story, for example one taken over before `story_identity` was on
  (`SCOPE_REQUIRED`, see below).

**The envelope of a story is frozen** at its first booking: every booking records the limits of
its story (`envelope`: the turn caps, the dollar caps, `wall_seconds`, the start and the
deadline), and the later turns are checked against them, across restarts. The time of the story
starts at that first booking (`started_at`), not at its takeover: a story in progress since long
before the budget was on is not frozen with a deadline already past. A changed `[budget]` applies
to new stories only: it neither extends nor shrinks one already booked, and the refusal says so
when the configuration differs. Extending a story is an operator's decision, case by case, not
available yet. The rule of an agent for unknown usage is read from the configuration at each
booking, which records it.

**A role configured after the freeze** (the advisory review or the conclave, set up once a story
already has its envelope) has no cap in that envelope. devloop keeps the frozen envelope and adds
no default cap, which would be a value of the budget (D2): the turn is refused with a category of
its own, `ROLE_NOT_IN_ENVELOPE`, whose message names the role and the cap the current
configuration would give it to new stories. New stories get the role with its cap.

**Issues taken over before `story_identity`** belong to no story, and are excluded from the
budget with no migration: with the budget on their turns are refused (`SCOPE_REQUIRED`) with a
message that says so, and `devloop status` shows the same message, a `budget #<n>:` line for each
such issue being worked or with an open devloop PR.

The step then escalates to the operator (class `budget`, critical, with the `category` of the
refusal and, on a PR, its `head`), with the limit and the [state of the budget](#state-of-the-budget)
of the story at the refusal. A conclave call or an advisory review refused this way escalates as
for the block on uncertain turns: the check runs before the conclave records the call as started,
and before the checkout of the advisory review. An advisory review waits only on the escalations
of the current head: one whose refusal a `budget` escalation of the PR already names, with the
same category and the same head, is not planned again, and escalates no more, until the story
covers the turn again. Its escalation says that the review of that head is held; a new head is
tried again and, if refused, escalated again, never held in silence.

**The one extension** (#411, ADR 0005, P5-7). With `[delegations] budget = true` and merge mode
`"auto"` (or `[merge] supervisor_escalations`, #917), a turn of `implement`, `review`, `fix` or `sync` refused at a limit (`LIMIT_REACHED`)
goes instead to the supervisor as `budget_grantable` when the story was never extended and the
extension would cover the turn now; the supervisor extends the envelope with
`/devloop grant-budget <reason>`
([Extending the budget envelope](guide.md#extending-the-budget-envelope)). The extension adds to
every turn cap (`turns`, each of `role_turns` and of `phase_turns`) and to `wall_seconds`
`BUDGET_TOLERANCE_PERCENT` (25, a constant of the code, D3) of the value frozen at the first
booking, rounded down, and never touches `metered_usd`, `cli_estimate_usd` or tokens. It is a
`grant` event of the delegation `budget` in the journal, with the `story` and the `extension`
(`percent`, `turns`, `role_turns`, `phase_turns`, `wall_seconds`) and the text of the command
(`reason`), for completing its trace after a stop: once per story, ever, and the authority on it. The bookings keep recording the frozen limits; the envelope of a booking,
of `devloop status` and of the receipt is the frozen one with that extension. An extension that
would add nothing to the exhausted limit (3 turns × 25% = 0), or that a dollar cap, an uncertain
outcome or a role outside the envelope would make useless, is not offered and is not spent.
The grant books the extension, and the first turn of the story booked after it spends it (#466):
if that turn is refused all the same (a PR's turn that waited past even the extended deadline),
the extension lapses with a `grant_lapsed` event in the journal, does not spend the story's one
extension, and the refusal goes through the delegation again; the lapsed grant still counts
against the daily cap.

**Consumption** is cumulative: every turn booked for a story counts, whatever its issue, attempt,
model, outcome or process, and nothing refunds a booking. A failed turn, one not dispatched and
an uncertain one stay counted; a reconciled turn counts with its reconciled outcome. The outcome
of a turn records the dollars its CLI reported (`usage`), which can only raise a charge: with a
reserve, the charge is the larger of the reserve and the observation (ADR 0004, D7).

**Outside the envelope:** the [readiness check](guide.md#readiness-check-before-implementation)
comes before the takeover. It is neither booked nor charged to the story, as before; its outcome
records its `usage` like the others. How to charge it is decided before the budget is turned on.

#### State of the budget

With the budget on (#393), the state of the budget of a story, read from the journal, shows per
dimension what is **consumed**, **reserved** and **available** against its cap: the turns in
total, per role and per kind of phase, the dollars of each kind and the time.

- **Turns**: consumed are those with a confirmed outcome (returned, failed, not dispatched, or
  reconciled), reserved those booked without one (running, uncertain, or left without outcome);
  both are charged, so available is the cap minus both.
- **Dollars**: consumed is the sum of what the CLIs reported; reserved the part of the reserves
  (`reserve_per_invocation`) no reported cost covers. A value no turn reports is shown as
  `non attestato`, never as 0: consumed is `non attestato` when no turn reports one, and `almeno`
  the known sum when some do, with the number of turns that report none; available is
  `non attestato` while one of those turns has no reserve either. A turn not dispatched spent
  nothing. With agy and codex (`unmetered_quota`) and with claude's `metered_usd`, which no CLI
  reports, the dollars are `non attestato`: the turn caps are what bounds them.
- **Time**: the seconds elapsed since the story's start and those left before its deadline.

It appears in three places, and nowhere with the budget off:

- `devloop status`: one line per story of the issues in progress and of the open PRs, each story
  once, as `budget <story> (radice #<root>, al <time>): turni 2 di 10 (consumati 1, prenotati 1,
  disponibili 8); …`; an issue that belongs to no story gets `budget #<n>: ` followed by the
  reason its turns are refused (`SCOPE_REQUIRED`, #396). `status` reads the journal without the
  lock: a turn running in the dispatcher counts as reserved;
- the [PR receipt](protocol.md#pr-receipt), in its section "Budget of the story" ("Budget
  della storia" in Italian, #634), as a table;
- the escalation of a turn the envelope refuses, as the state at the refusal, in the project's
  [language](#language-of-the-texts) (#633): in English `not attested` and `at least` stand for
  `non attestato` and `almeno`.

#### Prerequisites of activation

From the advisory review of #395 (#396). With `enabled = false`, the default, none of them has an
effect. For each point devloop applies the most conservative choice, which adds no value of the
budget (D2 stays with the operator) and can be revised before the activation:

1. **Every agent has a rule for unknown usage, claude included.** A claude turn that ends without
   its `total_cost_usd` (a model not available, a timeout, a crash, no output) would otherwise
   leave the story uncovered, refusing every later turn, the fallback model of the same step
   included. With the budget on, a configuration without `[budget.usage.claude]` stops devloop at
   startup. Nothing is invented: the operator declares `unmetered_quota` or a reserve.
2. **No activation without an extension.** The envelope of a story is frozen, and a story at its
   limit has no way out but `enabled = false` for every story: a new takeover keeps the same story
   and deadline. The extension exists since #411 (`grant-budget`, ADR 0005, P5-7), once per
   story and as a delegation off by default ([The one extension](#budget-envelope)); the gate
   (`BUDGET_EXTENSION` in `devloop/config.py`) stays closed until the operator lifts it, and
   until then `enabled = true` stops devloop at startup with a message that says so. This is the
   gate of every activation.
3. **The time starts at the first booking**, recorded in the envelope (`started_at`), not at the
   takeover. Issues taken over before `story_identity` are excluded with no migration
   (`SCOPE_REQUIRED`), and `devloop status` says so.
4. **A role added after the freeze** keeps the frozen envelope and escalates as
   `ROLE_NOT_IN_ENVELOPE`, not as a generic `LIMIT_REACHED`; no default cap.
5. **The advisory review waits only on the current head**: a `budget` escalation of an earlier
   head holds nothing, and each new head refused is escalated to the operator.

Still open before the activation: the values of the envelope and the reserves (D2), how to charge
the readiness check, and the period of recording only (D8).

### agy permissions

In headless mode (`agy --input-format stream-json`, as `agy -p`) agy cannot ask for a permission: a denied tool ends the session with
exit 0, no output and `jetski: no output produced …` on stderr (#122). devloop therefore gives
each agy turn its minimal permissions, and treats a stop without output as a failure.

- **Per turn, not in the profile.** Every turn gets `--settings '{"permissions": {"allow": [...]}}'`,
  which agy applies to that session only. The operator's `~/.gemini/antigravity-cli/settings.json`,
  the authentication and `HOME` are not touched.
- **Commands.** The rules are `command(<prefix>)`, which agy matches by token prefix:
  `command(python3 -m unittest)` allows `python3 -m unittest …` and not `python3 -c …`. The
  prefixes come from `review_commands` (review and readiness check turns) and `write_commands`
  (implement, fix and sync turns) of the agy agent. Both default to the tokens of `test_cmd`,
  `python3 -m unittest`, `git status`, `git diff`, `git log` and `git show`; write turns get no
  `git add` nor `git commit`, because the dispatcher commits. The `test_cmd` of these defaults is
  that of the overlay or of the installation, never that of the
  [project file](#project-file) (ADR 0006, D2). The installation has none since R3: this
  repository's overlay lists both explicitly, with `python3 scripts/run-tests.py` first, as agy had them.
- **Never.** devloop refuses at startup a prefix that is a bare interpreter, shell or `git`
  (`python3`, `bash`, `sh`, …), also when given by path (`/usr/bin/python3`, `/bin/sh`,
  `venv/bin/python`), one with wildcards, quotes or shell syntax (`*`, `;`, `&&`, `|`,
  `$`, …), and `--dangerously-skip-permissions`, `--settings` or `--add-dir` in `write_args` or
  `review_args`.
  A `test_cmd` that cannot be a prefix, such as `make test && lint`, needs explicit lists.
  The two lists are accepted only for agy agents.
- **Bound to approvals.** The commands are part of the agent's profile that markers and
  receipts record (`commands`, agy only), and the `review_commands` of the pool's reviewers
  enter the policy version: changing them voids the approvals given with the old ones, also for
  a recorded reviewer no longer in the pool.
- **The wrapper of the shell tool.** agy writes, each time it starts its shell tool,
  `~/.gemini/antigravity-cli/bin/agentapi`, a wrapper that runs `~/.local/bin/agy agentapi`.
  With an [agent user](guide.md#agent-user) that directory is the agent user's (#494), so a turn
  could leave there something else for the turns after it: before each agy turn devloop reads
  it as the agent user, and refuses the turn before it starts (`<agent>: turn refused before it
  started, the shell tool of agy has changed: …`, a `tool_failure`, also in a sync) when it
  holds any entry but `agentapi`, or an `agentapi` that is not a regular file with exactly
  `#!/bin/sh` and `exec "<home>/.local/bin/agy" agentapi "$@"` (`agentuser.agy_wrapper`; the
  final newline may be missing), or cannot be read. The message names the extra entries, or
  the size and a SHA-256 prefix of the changed wrapper, never its content. Without an agent
  user there is no check.
- **The prompt comes from standard input** (#1124). agy reads the prompt of the turn from
  standard input, as claude and codex do, not as an argument: `agy --input-format stream-json
  --output-format stream-json …`, without `-p`, gets one line of JSON, `{"event": "user",
  "message": {"content": "<prompt>"}}` (`agents.agy_input`, ASCII, so no character of the prompt
  splits the line), the format the documentation of Antigravity CLI gives for [prompts streamed
  from stdin](https://antigravity.google/docs/cli/headless/#stream-prompts-from-stdin). The kind
  of the line is in `event`, not in `type`: agy 1.5.13 ends with code 1 and an `ERROR` result,
  the field `event` missing, on a line with `type` instead, the one #1124 first sent (#1135). devloop
  closes standard input after that line, and agy ends after the `result` of that one turn,
  which devloop reads as before (`agy_envelope`). A prompt longer than `MAX_ARG_STRLEN` (32
  pages, 128 KiB with pages of 4 KiB), which Linux refuses as a single argument, starts and
  arrives whole. Before, agy got it as an argument (`agy -p <prompt>`), and #1122 refused such a
  turn before it started; that check stays for a command that would get its prompt as an
  argument (`<agent> not started: its prompt is <n> bytes, and agy takes it as one argument,
  which the kernel accepts up to <limit> bytes (MAX_ARG_STRLEN)…`, `agents.PromptTooLarge`, a
  `tool_failure` as any agent that [could not start](protocol.md#failed-agent-turns)), but no
  CLI devloop runs gets one now. The output of the tests in the prompt of a fix keeps its own
  limits (see [Local tests](#local-tests)). The authenticated check of this input on the real
  CLI is a step on the host ([ops/host/migrate.md](../../ops/host/migrate.md#il-prompt-di-agy-da-stdin-1124)).
- **Files.** Reads and edits stay inside the turn's working directory, which agy enforces
  without rules; `read_file(...)` rules are not used, since they did not restrict reads in the
  tests on agy 1.5.9.
- **Told in the prompt.** The prompt of every agy turn, write and review, ends with a
  `## Shell commands` block (#155) generated from the same list as `--settings`: the exact
  prefixes allowed in that mode, the instruction to read and search files only with agy's own
  file tools, with paths relative to the working directory and without `grep`, `ls`, `cat`,
  `find`, `sed` or other shell commands, and the warning that a command outside the list ends
  the turn with no result. After the prefixes, the block (#858) asks to run one command at a
  time, without pipes (`|`), `&&`, `||`, `;` or redirections, which headless agy denies even
  after an allowed prefix; to limit the output with the command's own options (`git diff
  --stat`, `git log -n 20`, `git show <rev>:<file>`) instead of `| head` or `| sed -n`; and to
  search several alternatives with `git grep` with one `-e` each (`git grep -n -e A -e B`),
  never `A\|B`. The same block (#180) asks to run commands so that their output stays
  short and complete (one test module at a time, with `-q`; a truncated output is rerun on a
  narrower scope) and never to read logs or files outside the working directory, the logs of
  agy's own background tasks included. In the turns of review mode (review, preflight, advisory
  and conclave turns; not implement, fix or sync), the block ends with a read-only line (#918):
  `This turn is read-only: do not create or write any file, inside or outside the working
  directory; put your notes in your answer.` The review turns of 2026-12-06 stopped 15 times on
  a denied `write_file` permission whose target agy did not report ([#913](https://github.com/brushtyler/devloop/issues/913)),
  and the block did not say that such a turn writes no file. The line only tells: it grants
  nothing, the `--settings` and `--mode plan` of those turns stay as above, with no write rule
  and no other prefix. The prompt file in the turn's log includes the block. The other
  agents' prompts do not get it.
- **Output format.** devloop runs agy with `--output-format stream-json` (#920): one JSON event
  per line, `init`, then a `step_update` for each step (for a tool, `tool_name`, its
  `tool_info.parameters`, such as `Path` for `write_file` or `CommandLine` for `run_command`,
  and its `state`, `ERROR` with agy's `user denied permission …` message for a denied
  command), then a final `result` event. devloop reads the `result` of the last `result` event
  as it read the envelope of `--output-format json`, which holds the same fields
  (`structured_output`, `status`, `response`, `duration_seconds`, `num_turns`, `usage`,
  `denied_actions`, `error`): the verdict, the errors, the [telemetry](protocol.md#evidence-and-telemetry)
  and everything below read the same values. A stream with no `result` event reads as an empty
  stdout, and an output without events, such as an envelope of `--output-format json`, is read
  as before. The turn's log keeps every event. The `step_update` events are read only for the
  target of a denied permission (below).
- **No output is an error.** An agy turn that exits with no output, or with
  `jetski: no output produced`, fails with `<agent> stopped without output: <message>`, which
  goes to the turn's log and to the `agent:needs-operator` comment. When agy's JSON lists
  `denied_actions`, the message ends with `; denied_actions: [...]` (#155), so the escalation
  says which action was denied. It is never an empty result; with exit 0 it never counts as an
  unavailable model either, so it does not start the fallback by itself: only a permission
  denied twice on the same model moves the turn to the next model of the chain, and escalates
  when the chain has none left (see below). The message counts as the CLI's
  diagnostic on stderr, or on stdout only as a line of its own: a structured answer that quotes
  it is still a valid answer.
- **An empty run moves to the next model.** A turn that exits 0 with an empty stdout and
  `run ended with no output` on stderr (agy's `warning: run ended with no output and no recorded
  error`), or with a JSON envelope that has no `structured_output`, no error and no
  `denied_actions`, is an empty run (#222): the model was not usable for that turn. It fails
  with `agy returned no output: <warning>` or `agy returned no structured_output`, and the next
  model of the [fallback chain](#fallback-models) runs the turn, as for an unavailable model;
  the tick log says `agy: model <model> returned no output; trying <next model>`. On the last
  model of the chain, or on an agent without fallback models, the same model runs the turn once
  more, with `-retry` in its log name; a second empty run escalates (`tool_failure`) with
  `; no output again after one retry`. An empty run may be transient, so it is never recorded
  in the [memory of unavailable models](#memory-of-unavailable-models). A stop with
  `jetski: no output produced`, `denied_actions` or nothing at all on stderr is not an empty
  run and keeps the path described above.
- **A denied permission is retried once.** When that diagnostic names the permission (`a tool
  required the "read_file" permission …`) and the turn exited 0, the failure is the tool's,
  not the change's (#180): the same model runs the same turn once more, in the same directory
  and tick, with `-retry` in its log name. devloop's log reports the permission and its
  target: the step of agy's [stream](#agy-permissions) that holds the denied action (#920),
  as `{"tool_name":…,"parameters":{…}}`, the parameters shortest first and the whole cut to
  500 characters; that step is the last `step_update` of a tool in state `ERROR` with agy's
  `denied permission` message, or else the last of the denied tool (`write_file`;
  `run_command` for `command`) that never ended `DONE`. Without such a step, the target is the
  last action agy's JSON lists in `denied_actions`, or `target not reported by agy` when there
  is none. It is preceded by ``command `<command line>`, <class>;`` when agy's JSON reports the command
  line of that action (#479), or the denied step does (#920), or by `command not reported by agy;` for a denied `command`
  permission whose line agy does not report (#836). `<class>` reads the command against the
  prefixes of the turn's `--settings`, word by word as `devloop status` does, on the whole
  line agy reports, before devloop puts it on one line and cuts it for the log (#836); the
  line is first split into its commands, and the prefix is read on the first one, so an
  operator with no space before it (`git diff;`) or a newline does not change the class:
  `outside the allowed prefixes` (the model ran a command the `## Shell commands` block forbids),
  `starts with an allowed prefix` (the list, or agy, denied a command it should admit), with
  `, chained with other commands` when the line joins more than one command (`&&`, `;`, `|`).
  The same command line, cleaned as below, is in the turn's
  [ledger record](protocol.md#evidence-and-telemetry) (`denied_command`). The retry's prompt (#319) adds, before the `## Shell commands` block, a
  `## Denied in the previous attempt` block: what was denied (the command line of the last
  denied action, when agy's JSON reports it, cleaned as the [failure comment](protocol.md#failed-agent-turns)
  cleans commands; for a `command` permission without it, `command not reported by agy` with
  the action agy reports; for another permission, its target), not to run it again, and the
  command prefixes the turn may run, from the same list as `--settings`, followed by the same
  rules on running one command at a time (#858). agy 1.5 reports no
  command line in `denied_actions` (`{"action":"command","display_name":"Bash"}`): devloop
  takes it then from the `CommandLine` of the denied step (#920). For a denied `write_file`
  agy reports no target in its envelope (#913): the review stops of 2026-12-06 had an envelope
  with no `denied_actions` and only the placeholder `write_file(<target>)` in the hint on
  stderr. Since #920 the target, with its `Path`, comes from the `step_update` of the
  `write_file`; a stream without one still logs `target not reported by agy`. The turn's log
  keeps agy's stdout, every event included, and stderr whole. The target goes to the log
  line, the retry's prompt and the escalation as it is; what devloop publishes passes through
  the [cleaning of the host details](#host-details-in-the-published-texts) as before.
- **A model denied twice leaves the turn to the next one.** A second denial on the same model,
  when the [fallback chain](#fallback-models) has another model after it, moves the turn to that
  model, as for an unavailable model (#319): the tick log says
  `agy: model <model> denied twice; trying <next model>`, and the denied model is remembered in
  the [memory of unavailable models](#memory-of-unavailable-models) for
  `denied_cooldown_hours` of the agent (default 6, at least 1), with the reason
  ``permission `<name>` denied twice (<what>)``. On the last model, or on an agent without
  fallback models, the second denial escalates as before (`tool_failure`), and the comment
  says ``permission `<name>` denied again after one retry; model `<model>`; <what>``, `<what>`
  being the command or `command not reported by agy` as in the retry: whoever decides knows
  whether to run the review again or replace the reviewer. That last model is not remembered.
  Any other failure (an unavailable
  model, a non-zero exit, a stop that names no permission, invalid output, a timeout) is not
  retried: it escalates or starts the fallback as before, except an empty run (see above). After a fallback, the next model gets
  its own single retry. The [readiness check](guide.md#readiness-check-before-implementation) runs
  on the same chain (#148) and gets the same single retry, with the same retry prompt, in the
  same checkout, with its own log and turn record (`issue-<n>-preflight-retry`); its second
  denial moves to the next model, and on the last one escalates naming the model and what was
  denied.

```toml
[agents.agy-reviewer]
denied_cooldown_hours = 6  # how long a model denied twice is skipped
```

```toml
[agents.agy-reviewer]
review_commands = ["python3 scripts/run-tests.py", "python3 -m unittest", "git diff", "git log"]
```

### Test commands of the agents

The commands an agent may run are the installation's and the overlay's (ADR 0006, D2), and their
defaults are Python's: devloop derives none from the `test_cmd` of the
[project file](#project-file). A project with other tests admits them in the overlay, agent by
agent: the recipe, with an npm example, is in the quick start,
[A project that is not Python](quickstart.md#a-project-that-is-not-python).

`devloop status` checks them (#697). For each configured agent, in the turns of its roles
(`write` for the keys that may implement: `roles.implementer`, `[roles.implementers]`, every
`<kind>-implementer`; `review` for the reviewers of the pool, every `<kind>-reviewer`,
`preflight`, `conclave`, the advisory and the findings-only reviewer), it checks `test_cmd` and
`[prompts] module_test_cmd`, as the prompts give it, against what the agent admits, and prints
one line for each agent that does not admit one of them (`devloop status --json` gives the
outcome of each check, admitted or not, in [`commands`](#devloop-status---json), #1012):

```text
agent commands: claude-reviewer: test_cmd `npm test` and prompts.module_test_cmd `npx vitest run src/name.test.ts` not admitted in its review turns (agents.claude-reviewer.review_args (--allowedTools))
```

- **claude**: the rules of `--allowedTools` and `--disallowedTools` in `write_args` (write turns)
  or `review_args` (review turns), each argument one rule. `Bash` and `Bash(*)` admit every
  command; `Bash(<command> *)` and `Bash(<command>:*)` the command alone or followed by any
  argument; any other `Bash(<pattern>)` the commands it matches whole, `*` standing for any
  text. A rule of `--disallowedTools` that matches wins. Each command of a chain must be admitted
  on its own: devloop splits at `&&`, `||`, `;`, `|`, `|&`, `&` and at newlines, outside quotes
  and escapes, not at the `&` of a redirection such as `2>&1`. `--permission-mode bypassPermissions` and
  `--dangerously-skip-permissions` admit everything.
- **agy**: the prefixes of `write_commands` or `review_commands`, word by word
  ([agy permissions](#agy-permissions)).
- **codex**: no line. devloop gives it no list of commands: it runs any command in its sandbox,
  without network in review turns.

Only a warning: what the agents may run stays what their configuration says, the outcome of
`status` does not change and the loop goes on. With this repository's configuration (its
project file and overlay) the claude agents get one: `claude-implementer` does not admit
`python3 scripts/run-tests.py`, which its prompt tells it not to run, and `claude-reviewer`
admits `python3 -m unittest tests.*`, not the `discover` form of `module_test_cmd`. Changing
their permissions is the operator's choice.

### Fallback models

An agent may list `fallback_models`, in order, for when its model is unavailable (#121). agy runs
on `gemini-4-neon-high` and falls back to `gemini-4-hydrogen-high`:

```toml
[agents.agy-reviewer]
model = "gemini-4-neon-high"
model_label = "Gemini 4 Neon"
fallback_models = [
    { model = "gemini-4-hydrogen-high", model_label = "Gemini 4 Hydrogen", provider = "google" },
]
```

- **Schema.** Each entry has `model`, `model_label` and optionally `effort`, which otherwise is
  the agent's, `provider`, never the agent's
  ([Reviewers by provider](#reviewers-by-provider-and-the-third-reviewer), #409), and `quota_group`,
  also never the agent's (ADR 0010, section 3.1, #1090). For agy an
  entry takes the agent's two forms, the id or the name with its own `effort`
  (`{ model = "gemini-4-hydrogen", effort = "high", … }` is the entry above), never the agent's
  `effort`: an id that ends with no level, without `effort`, runs at agy's own level (#763). A
  fallback reasons at `high`, `xhigh` or `max`: any other level, in `effort` or at the end of an
  agy id (`-minimal`, `-low`, `-medium`), stops devloop at startup, as does a model listed twice
  or equal to the agent's own. The list is optional: an agent without it still participates in
  quota-group memory (below).
- **Quota groups** (ADR 0010, section 3.1, #1090). Every configured model (primary and fallbacks)
  belongs to a quota group: declared with optional `quota_group` (read lowercase, non-empty; also
  allowed in the local overlay), else derived from `kind` and the model name prefix (`claude` for
  every `claude` model, `codex` for every `codex` model, `agy-gemini` for agy `gemini-*`,
  `agy-claude-gpt` for agy `claude-*` and `gpt-*`). The group is shared across every agent key of
  the same `kind` (for example `claude-implementer` and `claude-reviewer`); a key using another
  account declares a different `quota_group`. A model that neither declares `quota_group` nor
  matches the table is a group of its own, logged at startup (`quota_group: <agent>: model <model>
  has no declared or default quota_group`). At the start of `tick` and `run`, if every fallback of
  an agent shares the quota group of its primary model (as `agy-reviewer` with Neon and Hydrogen
  both in `agy-gemini`), devloop warns in the log and once on `[run].alert_issue`
  (`quota-groups-alerted.json` in `state_dir`, cleared once fixed): a warning only, since those
  fallbacks still cover a retired model.
- **When.** Only when the turn failed because the model is unavailable: the CLI exited with a
  non-zero code, or its JSON envelope is explicitly an error (claude `is_error`, agy `status`
  other than `SUCCESS`), and its error messages match one of `unavailable_patterns`
  (regular expressions, case-insensitive; default `RESOURCE_EXHAUSTED`, `quota`, `429`,
  `model .* not available`, agy's errors for a model it does not know, retired or never
  there, `invalid model selection` and `not recognized as a known model`, #763, and `404`, #1090)
  or `Resets in <duration>`, or the exit code is in `unavailable_exit_codes` (default none).
  `quota_patterns` (same syntax, optional in `[agents.<key>]` and the overlay; default
  `RESOURCE_EXHAUSTED`, `quota`, `429`) plus `Resets in <duration>` — and, for claude, an
  exhausted window (`status` `rejected` or `exhausted`) in the turn's last `rate_limit_event`
  (#1091, ADR 0010, section 3.2) — distinguish **quota
  exhaustion** from **single-model unavailability** (ADR 0010, section 3.2): an unavailability
  matched by none of them (a retired or unknown model, `404`, a listed exit code without a quota
  pattern) counts as single-model unavailability, so same-group fallbacks remain valid; quota
  exhaustion skips every model of the same quota group without invoking the CLI, moving directly
  to the first fallback of another group or failing immediately with `ModelsUnavailable`.
  The error messages are only what the CLI writes as its errors, never the output of the
  commands the agent ran nor the model's answer, which hold the project's text (#777): for codex
  the `message` of its `error` events and the `error.message` of its `turn.failed` events, for
  claude and agy the explicit error of the JSON envelope, and stderr for every CLI. A `429` in
  a file the agent read, which codex reports in the `aggregated_output` of a command, never
  counts.
  A failed turn whose error messages match one of `refusal_patterns` (same syntax; default
  `content was flagged`, the message of codex's safety filter, "This content was flagged for
  possible cybersecurity risk") is a refusal of the provider, checked before any pattern of
  unavailability (#777): never an unavailable model, neither tried on the next model nor
  remembered. It escalates as the `tool_failure` it is, whose comment names it ("the provider
  refused the content of the turn") with the provider's message, without secrets or absolute
  paths; the refusal is not deterministic, so a `/devloop retry` may pass, and whether to retry
  stays a choice of whoever handles the escalation.
  A pattern matches only as a delimited word or code, never next to a letter or a digit: `429`
  matches `HTTP 429` and `(code 429)`, not the `…1c42429607c6` of an identifier (#443); a
  pattern that does not compile so, such as one opening with the global flag `(?i)`, stops
  devloop at startup. An
  output whose explicit error codes (`(code 400)`, agy's `"error_code":400`) are all `400`, a
  request the model rejected such as `INVALID_ARGUMENT (code 400)`, never counts, whatever else
  it matches and even with an exit code in `unavailable_exit_codes`. The reason recorded and
  logged names the pattern and quotes at most 200 characters of the line around the match,
  starting at most 80 before it, `…` where cut, even when the match itself is longer. A
  structured result, valid or not against the schema, and output that cannot be parsed (stdout
  that is not JSON or not a JSON object, a codex final message that is not JSON) take
  precedence even with a non-zero exit: only a missing or empty output, an envelope without
  `structured_output` or an explicit error envelope leave room for a match. A result, a parse
  error, a timeout and a stall never count, whatever the text, and follow the usual path to
  `agent:needs-operator`. An agy [empty run](#agy-permissions) (exit 0, no result, no error) also
  moves to the next model, without being remembered, and so does an agy permission
  [denied twice](#agy-permissions) on the same model (#319), which remembers that model for
  `denied_cooldown_hours`; on the last model of the chain either escalates.
- **Once.** Each model is tried at most once per action, but for the single retry of an agy
  denied permission or of an empty run on the last model: a rate limit the CLI reports as
  terminal counts as persistent, and a model found unavailable is not tried again by the later
  attempts of the same action (`implement_test_retries`). When the last model fails too, the
  issue or PR goes to `agent:needs-operator` with a comment listing the models tried and why. A
  second agy denial moves to the next model as an unavailable model does (#319), and on the last
  model escalates the same way. Any other failure after a fallback ends the action without
  trying further models, and its comment lists the models tried too, the failed one included.
- **Worktree.** The fallback is a new session with the same prompt and worktree. Partial changes
  of the previous attempt, and the merge in progress of a sync, stay as they are, without any
  rollback; the prompt tells the agent that the worktree may contain them. The
  [readiness check](guide.md#readiness-check-before-implementation) uses the chain of its checker
  too (#148), in the same checkout of the base branch, with a note of its own: files the previous
  attempt left there are not part of the base branch.
- **Traceability.** The model actually used goes into the attribution header of the text
  published for the turn (the outcome of a readiness check included), into the profile of the
  `pr`, `review`, `fix` or `sync` marker, into
  the tick log (`<agent> ran on fallback model <model>`) and, while the turn runs, into
  `devloop status`. The policy receipt keeps binding the configured reviewers.
- **Independence.** At level 2 a reviewer's fallback model runs only if it is still independent
  of who wrote the code (including the implementer's own fallback models) and distinct from the
  other reviewers of the round, as their records show them; otherwise it is skipped and listed
  as such. When the reviewers of a round run together ([parallel actions](#parallel-actions)),
  each reserves the profile it runs with before any turn starts, and a fallback replaces the
  reservation atomically: a fallback must also be distinct from the profiles the other running
  reviewers reserved, otherwise it is skipped and the next model is tried. When no model is
  left, that reviewer fails and the round waits for it, without voiding the other verdict.

#### Memory of unavailable models

A model or quota group found unavailable stays unavailable for a while: a quota announces when it
resets, sometimes days later. So that each turn does not try it again first, devloop remembers it
(#151, #1090, ADR 0010, section 3.3):

- **What.** `<state_dir>/model-unavailability.json` of the main checkout stores both per-model
  records `(agent key, model)` and quota-group records (`groups`), in schema version 2 under the
  same exclusive lock (`model-unavailability.lock`). Files written by the previous version
  (without `version` or `groups`) are read as per-model records with no groups. Each record keeps
  the time (`since`), the reason and the time it is expected back (`until`).
  - **Quota exhaustion** records the model's quota group for **every agent**, even without
    `fallback_models` (for example `claude-implementer` exhausting `claude` blocks
    `claude-reviewer` too, unless it declares another `quota_group`). A model with neither a
    declared nor a default quota group is remembered as a per-model record (when the agent has
    `fallback_models`).
  - **Single-model unavailability** (retired or unknown model, `404`, or an agy permission denied
    twice) records only `(agent key, model)` for agents with `fallback_models`: other models of
    the same quota group remain usable.
  Records survive a restart of the dispatcher.
- **Until when.** If the text of the error contains `Resets in <duration>`, the duration being
  whole hours, minutes and seconds, in this order, each optional and at least one present
  (`152h4m35s`, `4m`, `30s`), the model or group is skipped until the time the error was detected
  plus that duration. For a claude turn that failed with an exhausted quota window in its last
  `rate_limit_event` and no `Resets in` in the error text, the latest future `resetsAt` among the
  exhausted windows sets the time (#1091). Any other format counts as no indication: it is skipped for
  `fallback_memory_seconds` of the agent (default 3600, at least 1). An agy empty run (#222)
  is never recorded: it may be transient. An agy model denied a permission twice in one turn,
  when the turn moves on to the next model (#319, [agy permissions](#agy-permissions)), is
  recorded for `denied_cooldown_hours` (default 6).
- **During.** A turn skips a remembered model or quota group without running the CLI and starts
  from the first model of the chain that is not remembered, configured model or fallback alike.
  The tick log says so (`<agent>: model <model> skipped: quota group <group> unavailable until
  <time> (<reason>)` or `<agent>: model <model> skipped: unavailable until <time> (<reason>)`),
  the `pr`, `review`, `fix` or `sync` marker of the turn lists it in `skipped_models` with the
  reason and the time (informative only: no receipt, independence check or approval reads it),
  the comment of a failure lists it among the models tried, and `devloop status` (and
  `devloop status --json`, in `unavailable_models` and `unavailable_quota_groups`) shows each
  remembered model and quota group with its time and reason. When every model of the chain is
  remembered, the turn runs no CLI: it fails as when no model is available, and the comment
  lists each model with its reason and the time it is expected back.
- **After.** Once that time has passed, the model is tried again. A new failure records it
  again, with a new time; a turn that succeeds on it forgets the model and any expired record of
  its quota group (an unexpired quota-group record written concurrently by another turn is kept
  until its reset).
- **Reset.** `devloop fallback reset <agent>` forgets every model remembered for that agent and
  every quota group of its chain; `devloop fallback reset --group <name>` forgets one quota group
  by name without removing per-model records.
- **Keys by role** (#407). At the start of `tick` and `run`, the per-model records of a key
  before the migration (`claude`, `codex`, `agy`) that is no longer configured move to the keys
  that name that agent with a role (`claude-implementer`, `claude-reviewer`), each with all of
  them; of two records of the same model the later time stays. Quota-group records are already
  keyed by group and stay as they are. The log says so once
  ([The implementer app and the keys by role](#the-implementer-app-and-the-keys-by-role)).
- **Without fallback models** per-model records are not stored or read, while quota-group memory
  applies to every agent: an agent without `fallback_models` records its exhausted quota group
  and is skipped while that group is remembered unavailable.

```toml
[agents.agy-reviewer]
fallback_memory_seconds = 3600  # when the error does not say when the model is back
```

#### Claude Code quota readings

devloop invokes claude turns with `--output-format stream-json --verbose` (#1091, ADR 0010,
sections 4.1 and 4.4, Q10-2), collecting quota data from the turns it already runs without any
dedicated turn:

- **Result and telemetry.** `agents.claude_envelope` extracts the last `result` event of the
  NDJSON stream, which carries the same fields as `--output-format json` (`structured_output`,
  `is_error`, `total_cost_usd`, `duration_ms`, `num_turns`, `usage`, `modelUsage`). A stream
  with events and no `result` reads as empty stdout; single-JSON `--output-format json` output
  without stream events is still read as before. `agents.error_messages` keeps reading only the
  explicit error of the `result` envelope and stderr, never `assistant` or `user` tool-output
  events (#777).
- **Quota windows.** From the last `rate_limit_event` of the turn, `agents.claude_quota` reads
  the `five_hour` and `seven_day` windows of `unifiedWindows` (top-level or under
  `rate_limit_info`), keeping only the available valid fields: `status`, `used_percent`
  (`utilization` converted to `0..100`) and `resets_at` (`resetsAt` in UTC ISO 8601), plus the
  reading timestamp (`read_at`, UTC) and the model's quota group. Missing fields stay absent,
  and a missing or malformed `rate_limit_event` never fails a turn.
- **Persistence.** When a turn produces a quota reading, the dispatcher records `quota` in the
  turn's [ledger record](protocol.md#evidence-and-telemetry) and updates the latest reading for
  the model's quota group in `<state_dir>/quota-state.json` (`devloop/quota.py`, schema version
  1, locked with `quota-state.lock` and written atomically via `os.replace`). A turn without a
  reading leaves `quota` absent from its record and leaves `quota-state.json` unchanged; an
  older `read_at` never overwrites a newer reading of the same group.
- **Host check.** Verifying the parser against the `stream-json` output of a real ordinary
  claude turn (without running any dedicated turn) is a post-merge host step documented in
  [ops/host/migrate.md](../../ops/host/migrate.md#lettura-della-quota-di-claude-code-dai-turni-1091).

#### agy quota readings

agy reports no quota in its turns: only a screen of its interactive session shows it (ADR 0010,
sections 2 and 4.3), `/status` from agy 1.6.6 and `/usage` before (#1224). `python3
ops/host/agy-usage.py --state-dir DIR --command /status` reads it offline (#1142, Q10-8,
decision D-C, option (c)): `--command` is required and takes only `/status` or `/usage`, the
command the reader types, chosen by who runs it (it never tries one command after the other);
any other value exits with 2 and types nothing. It opens agy in a virtual terminal (a
pseudo-terminal of 50 x 160, with a minimal screen emulator), waits for the screen to settle,
checks that the whole input area is empty, types the command, checks again, right before Enter,
that the whole input area shows the command alone, sends Enter and reads the screen once agy
stops drawing (`--settle`, 2 seconds), within `--timeout` (60 seconds), with the pure parser
`devloop.agy_usage.parse` (#1144), which reads both layouts below. The input row is the only line that starts with a prompt marker (`>`, `❯` or `›`),
after at most the left border of a box (`│`, `┃` or `║`) and spaces; the text after the marker
is kept whole, frame characters such as `|` included, except the right border of the box, when
the row has the left one too. The input area is that row and its continuation rows, between
limits the reader verifies: with a left border on the input row, the box, whose right border is
the last character of the input row, every row of the area with both borders in the same
columns, closed above and below by its corners in those columns with only horizontal lines
(`─`, `━`, `═`) between them; without one, the whole rows between the nearest rows made only of
horizontal lines, above and below. Only a space is a blank cell. Right before Enter the area
must have the same limits as before typing, its input row must be the same as before with
the command written on blank cells after the marker and nothing else changed, and its other rows
must stay blank: a draft on another row of the area, or one that shows up, moves or makes the
area grow with what is typed, stops the reading. It types nothing else, so it sends no prompt to the
model and spends no quota, and it stops agy whatever the outcome: `SIGTERM` to its process group, then, after 2
seconds, `SIGKILL` to the processes still in the group, even once agy itself has quit. It reads and writes no credentials, never touches agy's `settings.json`
and installs nothing.

- **The expected screen of `/usage`**, from the fields of the ADR (the comparison with the real screen
  is the trial on the host, under **Host check** below, #1106): a title line per group, `Gemini` (group
  `agy-gemini`) and `Claude and GPT` (also `Claude & GPT`, `Claude e GPT`; group
  `agy-claude-gpt`), the whole line once the box frame is stripped; under it, one line per
  limit, its label (`Weekly`, `7-day`: `seven_day`; `5-hour`: `five_hour`), the percentage
  left (`72% remaining` or `left`) and the time to the reset (`Resets in 3d 4h`, `2 hours, 15
  minutes`), in this order on the same line. Other lines, such as the models of a group, the
  account or the percentage of the context, are ignored and never recorded.
- **The block layout of `/status`** (agy 1.6.6, #1224), under `Models & Quota`: the title line
  of the group (`GEMINI MODELS`, `CLAUDE AND GPT MODELS`, read as the titles above), then, per
  window, three lines: its label alone, saying that the percentage is the one left (`Weekly
  Limit Remaining`, `Five Hour Limit Remaining`); the bar with the percentage last, apart from
  the bar and with no sign (`██████░░░░ 63.50%`); the reset, `Refreshes in 2d 1h 4m`, or `Quota
  available`, accepted only with 100% left. A line other than the expected one inside a block,
  a block not finished, or a bar or a reset line outside a block once a group has started,
  refuses the screen. Outside a block such a line is known by its shape, not by a valid value:
  a percentage last, even with a sign or above 100, or `Refreshes in`, `Resets in` or `Quota
  available`.
- **The reading** is in the format of the [Claude Code readings](#claude-code-quota-readings)
  (`quota.normalize_entry`): the time of the reading (`read_at`) and, per window,
  `used_percent` (100 minus the percentage left) and `resets_at` (the reading time plus the
  time to the reset, UTC), with no `status`, which the screen does not give. A window with
  `Quota available` has `used_percent` 0 and no `resets_at`: the screen gives no reset, and
  none is invented. Nothing else of the screen, the account included, is recorded. It is recorded for
  the two groups with `quota.Store.record`, under the lock of `quota-state.lock` and written
  atomically; an older reading never overwrites a newer one.
- **The refusal.** A screen that is not recognised whole records nothing, and counts as a
  reading absent, never as a value (ADR 0010, D-C): a group or a window missing, a group or a
  window twice, a line that names a limit or a percentage left or used and is not a limit line
  (as `28% used`, or the percentage on another line), a percentage above 100 or below 0 (a
  minus sign before it, as `-5% remaining`, is never read as a separator), a reset that is not
  a duration, a block of `/status` with a field missing, twice or out of place, `Quota
  available` with less than 100% left. So do the CLI absent, the time limit exceeded (a screen
  that never settles), agy quitting first, an input row not recognised (none, or more than one:
  with two rows like a prompt, neither is chosen by its position, and nothing is typed), an input area whose
  limits are not recognised (no box or horizontal lines around it, a box without a right border
  or with a title in its edge: then nothing is typed), an input area not empty before typing (a
  draft, even of frame characters as `|||` or on another row of the area: then nothing is
  typed), or not showing the command alone once typed, as a draft after the cursor or on another
  row that the typing shows, moves or adds (then Enter is never sent). The script
  exits with 1 and the reason on stderr, without the text of the screen; with 0 once the two
  groups are recorded; with 2 for a wrong argument.
- **The outcome of a failed reading** (#1239). On an exit with 1 the script records, for the
  two groups, with `quota.Store.fail` under the same lock and with the same atomic replace,
  the outcome in `failures` of `quota-state.json`: the time of the attempt (`at`), the category
  of the reason (`reason`: `absent` for a result absent, the CLI absent, agy quitting first or
  the time limit exceeded; `format` for a screen not recognised; `input` for an input area not
  empty or not recognised; `state_dir` for a `state_dir` not writable), a short message of one
  line without the text of the screen (`message`, at most 200 characters) and the attempts since
  the latest valid reading of the group (`attempts`). The latest valid reading stays as it is
  and goes on counting for the thresholds within `max_age_hours`; the failed one counts as a
  reading absent, never as a value (ADR 0010, D-C). The next valid reading of the group clears
  its outcome, and the count starts again. When the `state_dir` cannot be locked or written,
  nothing is recorded: the category, the time and the message go only to stderr, without
  paths, and the attempt is not counted (the count holds only the attempts recorded). stderr
  is `agy-usage: <category> alle <time>: <reason>: nessuna lettura registrata; esito
  registrato nello stato` (or `esito non registrato: lo state_dir non si scrive (<error>)`).
- **Use by devloop.** Only with `[quota] agy_reader = true` ([below](#alerts-of-the-quota)),
  off by default: the turns of agy then expect a reading of their group, and a reading counts
  for the thresholds and for the shift of the grade only within `max_age_hours`, as any other;
  past it, `quota_stale`. Off, devloop behaves as before (D-C, option (a)): agy has no reading,
  a reading of its groups in `quota-state.json` neither alerts nor shifts the grade of an agent
  with a scale (`quota.counts`), and its quota acts only through the memory of the quota
  groups. The onboarding of the interactive session, the timer
  and the check of `check-host.sh` are the step on the host of #1106: until then agy stays
  without a reading.
- **Host check.** The trial of the reader on the host, with the comparison of the real screen
  with the expected one, is the procedure of
  [ops/host/migrate.md](../../ops/host/migrate.md#il-collaudo-del-lettore-della-quota-di-agy-1106-1198)
  (#1198): the reading in a temporary `state_dir`, never devloop's `quota-state.json`, and agy
  started as the agent user with a temporary `HOME`, so that what it writes there during
  the command (a newer agy writes a `media_cas` cache in the directory of its CLI) never reaches
  the operational home, whose admission check before each turn stays as it is, with no
  exception for it; the structure of the input area noted before the reading (with two rows
  like a prompt the reader stops, and neither is assumed harmless); then the outcomes with the
  exit codes, the restore and, last, the switch of `agy_reader`, which stays the operator's.

#### Codex quota readings

devloop collects Codex quota readings from the turns it already runs, without any dedicated turn
(#1092, ADR 0010, sections 4.2 and 4.4, Q10-3):

- **Sources (stdout first, then session JSONL read-only).** `agents.codex_quota_detail` first
  checks `codex exec --json` stdout for recognised `rate_limits` events (`event_msg` with
  `token_count` or `rate_limits`, top-level `token_count` or `rate_limits`, or `rate_limits` on
  `turn.completed`, ignoring command outputs and model items). If stdout exposes no valid
  reading, devloop locates in read-only mode (without following symlinks) the single session
  JSONL under `$AGENT_HOME/.codex/sessions/` (or `$CODEX_HOME/sessions/` when forwarded to the
  turn; under `TurnUnits`, the helper sets `HOME=$AGENT_HOME` and does not forward `CODEX_HOME`,
  so devloop reads `$AGENT_HOME/.codex/sessions/`) attributable to that turn
  (`follow.find_codex_session`), reusing the existing read ACLs of `setup-agent-user.sh`.
- **Attribution.** When stdout emits `thread.started` with `thread_id`, attribution requires a
  unique regular session file whose `session_meta` matches both `id == thread_id` and
  `cwd == workdir` (never falling back to the newest file). Without `thread_id`, attribution
  requires a unique newly created session file for `workdir` in the turn's time window. Foreign,
  missing, ambiguous or symlinked sessions are refused.
- **Fields and windows.** From the last matching `rate_limits` snapshot (`limit_id` absent, null,
  empty or `"codex"`), devloop reads `primary` and `secondary`, keeping only the available valid
  fields: `used_percent` (`0..100`), `window_minutes`, `resets_at` (UTC ISO 8601) and optional
  `status`, plus `read_at` (UTC) and the model's quota group. Well-known durations map to the
  shared window names (`10080` → `seven_day`, `300` → `five_hour`), while other or absent
  durations keep their slot name (`primary`, `secondary`). Account and billing fields (`credits`,
  `plan_type`, paths) are dropped. Missing, malformed or unattributable data never fails a turn,
  leaves `quota` absent from the turn record and `quota-state.json` unchanged, records the missed
  reading in `quota-alerts.json` (`codex` is in `quota.READERS`), and logs `absent` or
  `unattributable` without host paths.
- **Exhausted reset.** When a Codex turn fails with a CLI quota error (`quota_patterns`) and no
  `Resets in` in the error text, a window reporting `used_percent >= 100` (or an exhausted
  `status`) with a future `resets_at` sets the unavailability reset time for its quota group.
- **Host check.** Comparing `stdout` and the attributed JSONL of an existing ordinary Codex turn
  after the merge (without running any dedicated turn) is a post-merge host step documented in
  [ops/host/migrate.md](../../ops/host/migrate.md#lettura-della-quota-di-codex-dai-turni-1092).

#### Alerts of the quota

At each tick the dispatcher compares the latest reading of each quota group
(`quota-state.json`, above) and the quota groups the [memory](#fallback-models) remembers
without quota with the thresholds of `[quota]` (#1093, ADR 0010, section 4.5, Q10-4), and
alerts the supervisor before a group runs out:

| Kind | What it says | When |
|---|---|---|
| `quota_week` | threshold exceeded | the use of the weekly window (`seven_day`) of a group goes beyond `week_percent` |
| `quota_short` | threshold exceeded | the use of the five-hour window (`five_hour`) goes beyond `short_percent` |
| `quota_exhausted` | quota exhausted | the memory remembers the group without quota, until its reset |
| `quota_stale` | reading too old | a group that should have a reading has none newer than `max_age_hours` |

- **The thresholds** count only on a valid reading: not older than `max_age_hours`, of a window
  whose reset (`resets_at`) has not passed yet. A reading without `used_percent` for a window
  gives no threshold of that window.
- **The groups expected to have a reading** are only those of the turns of an agent with a
  reader (`quota.readers`): claude and codex, whose CLIs give one (`quota.READERS`); agy only
  with `agy_reader` on, whose reader is [offline](#agy-quota-readings) (#1142). A group with a
  reading in `quota-state.json` is one, since only such a reader gives it; with `agy_reader`
  off, the readings and the waits of the groups of agy (`agy-gemini`, `agy-claude-gpt`) count
  for nothing, as before #1142, while a group of agy remembered without quota is alerted as
  before. Each turn of such an agent that ends without a reading records,
  for its group, the time of the first such turn and of the latest, in `quota-alerts.json`.
  Both files survive a restart. The reading is too old when its latest `read_at` is older than
  `max_age_hours`, whether or not a turn of the group ran since, as in an idle night: the
  thresholds of the group are then blind. With no reading at all, it is when the first turn
  that expected one is older than `max_age_hours`. The alert names the latest turn without a
  reading, when there is one, and, for a group of agy, the latest
  [failed reading of its reader](#agy-quota-readings) after its latest valid one (#1239): the
  category, the time and the attempts since the latest valid reading, never the message, and
  who follows it up: for `format`, a fix of the parser (`devloop.agy_usage`), by the
  supervisor; for the other categories, the operator (the login, the session, the timer of the
  reader). A failed attempt opens no alert of its own and no other kind: it updates the detail
  of the episode of `quota_stale`, which the next re-arm and the notice in the mailbox carry,
  with that follow-up as the action of the notice (`unblock-action`, `unblock-by`); the next
  valid reading ends the same episode. Any other `quota_stale` (#1248) has as the action of
  the notice the current quota of the group unknown and a new valid reading, from an ordinary
  turn of the group or from a reader already configured for it, never the reset of a window:
  when no turn of the group ran after its latest reading, the group was only idle; when one
  ran without a reading after it, or there is no reading at all, the action is the check of the
  telemetry of the quota already provided for (the turns of the group and their records, as
  the [supervisor](roles/supervisor.md) follows it). The turns of the group run all the same.
- **The alert** names each cause with its kind, the group, the window, the latest reading
  (its time, the use, the status and the reset of each window) and, for `quota_exhausted`, the
  time the memory remembers it until, where available. Each kind is alerted once per group in
  `window_hours`; after it, the same cause, while it lasts, is alerted again. An alert due is
  first kept pending in `<state_dir>/quota-alerts.json` (version 1, under the lock of
  `quota-alerts.lock` and written atomically), and a pending kind and group is not due again;
  once published it is recorded with the time of its check, and the window starts from there,
  also across a restart. Publication, retries and the outbox follow the rule of the
  [cost of the local tests](#cost-of-the-local-tests): a comment of the dispatcher on
  `[run].alert_issue`, "Quota of the agents near its limit, exhausted or not read" ("Quota
  degli agent vicina al limite, esaurita o non rilevata" in Italian), for the supervisor, with
  no ping of `[notify]` and no mention of the operator; without `[run].alert_issue` it is only
  in `quota-alerts.json` and in a `WARNING` line of the log.
- **The mailbox** (#1097, [guide](guide.md#the-notices-of-the-quota)). With `[notify] backend =
  "mailbox"` the same causes go to the control plane too, from the dispatcher, with or without
  `[run].alert_issue` and the supervisor: each kind and group the alert makes due opens an
  episode in `quota-alerts.json` (`episodes`, the resolutions still to tell in `resolutions`,
  those told in `resolved` for 30 days), its activation told then and at each re-arm of the
  window, and its resolution once a reading of the group taken after the episode began, not
  older than `max_age_hours`, shows the cause over (`quota.restored`; for `quota_exhausted`,
  each window the episode saw exhausted, kept in its `windows`, with an explicit status of
  available quota). The key is
  `<kind>:-:<group>.<since>`, the group as it is when it is a part of a key of at most 28
  characters, else `g` and 12 hexadecimal digits of its SHA-256; the envelope ends with
  `correlation: quota/<group>`, the same in every project. An event stays due until it is
  recorded delivered after it went (`quota.Alerts.delivered`): sent, without a channel, or as
  a line of the log with another backend; one that failed, that the interval held back, or
  that a stop interrupted before its record is tried again at the next tick, never lost. The
  mailbox gives no receipt, so the delivery is at least once: each copy of an event carries the
  same line `delivery: <key>@<event>.<n>`, `n` the number of the re-arm of the episode (0 for
  its first event and for its resolution), and the control plane keeps one. A send whose record
  fails is recorded again by the same dispatcher without another send; only a stop before the
  record sends a copy. Before the send an activation or a reopening is marked
  (`quota.Alerts.sending`, `tried` of the episode, put back by `quota.Alerts.unsent` as it was
  before the send when the send fails or the interval of its key holds it back: the mark of an
  earlier send that may have gone, as after a stop before its record and a restart within the
  interval, stays), so that an episode whose notice may have gone ends with its resolution; when
  the mark cannot be written the event is not sent, and tried again. When the mark cannot be
  cleared after a failed send, a line of the log says so: the event stays due all the same, its
  next send clears or confirms the mark, and an episode that ends first is told with its
  resolution.
- **The queue goes on.** An alert stops nothing: the work that can still run runs, and a group
  without quota is skipped by its turns as before ([fallback models](#fallback-models)). A file
  that cannot be read counts as empty; one that cannot be written is a line of the log.

`[quota]` is a fact of the project, as `[test_cost]`: it belongs in the
[project file](#project-file), the overlay may replace its keys, and the installation sets none.
Every key is optional: a number above 0, the three percentages at most 100, and `agy_reader`
true or false; any other value or key stops devloop at startup:

| Key | Default | Meaning |
|---|---|---|
| `week_percent` | `80` | The use of the weekly window beyond which `quota_week` is alerted |
| `short_percent` | `90` | The use of the five-hour window beyond which `quota_short` is alerted |
| `window_hours` | `24` | How long an alert of a kind and a group silences the next ones of the same kind and group |
| `max_age_hours` | `2` | How old a reading may be before `quota_stale`, and before it counts for no threshold nor for the shift of the grade |
| `shift_percent` | `30` | The share of the weekly window left below which a `normal` work is done at `small` by the agents of the group with a scale ([The quota left shifts the grade](#the-quota-left-shifts-the-grade)) |
| `agy_reader` | `false` | The groups of agy have a reader, the [offline one](#agy-quota-readings): the operator turns it on only after its step on the host (#1106) |

```toml
[quota]
week_percent = 75
max_age_hours = 4
```

## Review level and policy receipt

The number of reviews a PR needs is its **review level**. The dispatcher computes it from its own
review policy, never from the PR (#106, first step of #66). The effective level of a head is the
highest of:

- `default_level` of the configuration (1);
- 2, if a user in `trusted_users` added the `reviews:2` label (`label`) **to the PR**. Every
  `labeled` event in the PR's history counts, so the level stays raised if the label is removed
  later, even before the next tick, or added again by someone untrusted. The label added by
  anyone else, or to the issue, is ignored;
- 2, if the PR's full diff against the base (from their merge base, as GitHub shows it) touches
  a sensitive path. Deletions count, both the old and the new path of a rename count, and a
  symlink counts also for its target (a target outside the repository always counts);
- the highest level already recorded on the PR by an earlier receipt. A fix that widens the
  diff to the core raises the level, and a later head that narrows it again does not lower it.

Nothing lowers a level, and nothing takes it below 1, except the operator's `reviews:0` label
(see [Level 0](#level-0-no-review)). The level is computed again on every new head, before each
review, CI round and promotion.

Sensitive paths are configurable under `[review_policy]`: `sensitive_paths` (an entry is a
directory or a file at the root) plus the files listed in the `files` object of each JSON file in
`sensitive_path_lists`. Neither has a default since ADR 0006, R3: they are restrictions of the
managed repository, which its [project file](#project-file) adds and the overlay may extend.
This repository's project file lists `devloop/`, `AGENTS.md`, `CLAUDE.md`, `.github/` and the scripts
below, and no list: the paths of the SSDLC engine and the list of its replay gate's baseline left
with the engine (ADR 0007, R1). The policy comes from the running dispatcher and its
configuration: the lists are read at startup from the root of the running installation (the
pinned checkout, see [Run from a pinned installation](guide.md#run-from-a-pinned-installation)), never
from a PR branch, so a PR that changes `devloop/config.toml`, the prompts or the lists cannot
apply weaker rules to itself. A list that cannot be read stops devloop at startup. Whatever the
level, a reviewer gives `needs_operator` to a change that touches the trust policy and needs the
operator for it: since #447 a faithful implementation of a decision of the operator recorded in
an ADR on `main` gets the technical verdict, unless it changes the rule itself (#399, see
[Changes to the trust policy](guide.md#changes-to-the-trust-policy)), with `operator_reason`
`trust_policy`: the fix goes on as for `request_changes`, and the merge is the operator's (#434)
unless the same reviewer then approves the latest round as the operator decided on 2026-11-19
(#461, see [Changes to the trust policy](guide.md#changes-to-the-trust-policy)). Since #472 the
rule itself is only the "Trust policy" section of the two prompts and the conditions that decide
when a change needs the operator: a change to `NON_CRITICAL`, to a `/devloop` command or to a
condition of the merge that a decision names explicitly is a faithful implementation, merged
like any other of its level. Since #483 a decision of the operator on the issue is only a
`/devloop approve` command, followed by the text of the decision, that a trusted user wrote in
person, not the supervisor's identity nor an app, after the latest change of the issue's text
and before the takeover (its latest edit too); an approval without the command decides nothing,
and the history of the issue is read in full, or no command counts. devloop lists those commands
under "Decisions of the operator on the issue" in the prompts of the readiness check, of the
reviewers, of the fix (#786) and of the advisory review, and answers once the ones it refuses: in the comment of the
next readiness check or, when none is due, in a dispatcher comment (`approve_refused`). Since
#883 the prompt of the readiness check also says, under "Who queued the issue", who added the
latest `agent:ready` and with which role: a trusted user's label is the operator's decision to
queue the issue, and nothing more; the supervisor's and the coordinator's are not
([Labels from the supervisor](guide.md#labels-from-the-supervisor)). Since
#848 the review prompt also lists, apart under "Decisions on the gaps of the readiness check",
the dispatcher's records of `/devloop decide` and `/devloop accept-defaults`: decisions delegated
on those gaps, not of the operator, which a finding asks to undo only as non-blocking unless they
contradict an ADR, the trust policy or an acceptance criterion
([Escalations to the supervisor](guide.md#escalations-to-the-supervisor)). Since
#1063, with `[delegations] control_plane_decisions`, the prompts of the readiness check, of the
implementer, of the fix and of the reviewers also list, apart under "Delegated decisions of the assistant",
the `/devloop decide` of the app of the control plane, with their perimeter: never decisions of
the operator ([The control plane app](#the-control-plane-app)). Since
#506 every comment of a trusted user in a prompt (the decisions, the issue comments of the
readiness check and of the implementer, the comments of the operator to the reviewers and to
the fix, the requests of `/devloop fix`) comes with a `Permalink:` line, the `html_url` GitHub gives it: the
prompts of the readiness check, of the implementer and of the fixer say to cite that link when
an ADR records the decision, so no second comment has to repeat it; the prompts of review and
advisory review are unchanged and show it only with the text of the comment. The
quorum and the choice of the reviewers, the checks of `operator_only_paths` and
`protected_paths`, the names of the labels of hold, of escalation and of merge, `trusted_users`
and the "Trust policy" section stay with the operator even when a decision prescribes their
change (#483). The readiness check declares `trust_policy` and blocks, with the question to the
operator, an issue whose change no decision covers ([Readiness check before
implementation](guide.md#readiness-check-before-implementation)).

The criterion for a sensitive path: **the code that decides permissions, fencing and
authorizations goes to level 2**, besides devloop itself and the agents' instructions. So
this repository's project file adds the scripts of the app tokens (`scripts/agent-token.py`,
`scripts/supervisor-token.py`); until ADR 0007, R1 it added the security modules of the SSDLC
engine too (#171), which left `main` with it. A PR that changes only other files stays at
level 1. An entry is only a path: a listed file that does not exist yet is no error, and a PR
that adds it gets level 2.

**Level 1** works as before: one reviewer, the PR's recorded reviewer or else the first of the
pool, never the same agent (`same_agent`) as an author of the PR. Since ADR 0012, P12-6 (D9 (b)),
the authors compared at level 1 are those of level 2, with or without `provider_quorum`: the
implementer of the PR marker (its profile, and the models of the agent configured under its key),
every fixer and every agent that resolved conflicts in a sync, as their records keep them, every
implementer that a [change of the implementer of the PR](#the-implementer-of-an-open-pr)
replaced, as the record of the change keeps it, and the models of the agent configured under the
key of the implementer in effect, which runs the next fix or sync. Before, level 1 compared only
the profile of the marker and the agent configured now under the implementer's key: a fixer of
another agent, after a change of that configuration, could review the code it had corrected. A
record of a fix, of a sync or of a change without a profile leaves the independence
unverifiable at level 1 too, with the escalation of level 2 (`select_unverifiable`). The
selection and every model the review turn runs, fallbacks included, compare the same authors.
**Level 2** needs two independent reviewers (#111, below).
With a set of reviewers chosen for the PR, or carried from its issue (ADR 0012, P12-3,
[The command `/devloop agent reviewers`](#the-command-devloop-agent-reviewers)), the reviewers
of a new round are chosen among that set, in the order of the pool, in place of the recorded
reviewer and of the pool. The receipt of the round records the set it chose from (`choice`:
`{keys, source, scope, number}`), outside the binding fields (`BINDING`): the version of the
policy stays that of the pool (D7 (b)), so a choice voids no approval, of that PR or of any
other, and the receipt of each round already binds the reviewers that worked and their
profiles. While the round reviews the head, its promotion and the merge recompute the receipt
with the set it recorded, not with a choice made since; a new round uses the set in effect. A set
that is no longer enough for the round (the level rose, a fix added an author) leaves the PR
without reviewers, with the escalation below. The description of the receipt shows the set
(`Reviewers chosen for this PR only, among whom the round chose: …`).
When the pool has not enough of them, the PR is neither reviewed nor promoted: it goes to
`agent:needs-operator` with a dispatcher comment that gives the level, its reason (the label and
who added it, or the sensitive paths) and why the pool falls short. Since the level does not go
down, putting the PR back into `agent:review` escalates it again until the configuration
changes: until then a person reviews the PR and decides on the merge.

### Work grade

Alongside the review level, devloop computes and records the **work grade** (`small`, `normal`
or `large`) of every issue at takeover and of every PR head (ADR 0010, sections 5.2, 5.3, 5.5,
Q10-5, #1103; `devloop/grade.py`):

- **Issue grade** (for the implementer): taken from an admitted `grade:*` label if present, else
  from the readiness check's `grade` (`devloop/schemas/preflight.json`), else `normal`
  (`default`). Exceptions available on the issue (`default_level >= 2`, preflight `security: true`,
  preflight `trust_policy != "none"`) enforce minimum `normal`, overriding labels too.
- **PR grade** (for reviewers, fixers and sync turns): taken from an admitted `grade:*` label on
  the PR if present, else from the full diff against the base (`Workspace.review_diff` and
  `Workspace.diff_numstat`, without rename detection):
  - `small`: `<= 40` changed lines (`SMALL_MAX_LINES`) in `<= 3` files (`SMALL_MAX_FILES`), no
    binary file, review level 1 and none of the section 5.3 exceptions;
  - `large`: `> 400` changed lines (`LARGE_MIN_LINES`) or `> 15` files (`LARGE_MIN_FILES`);
  - `normal`: everything else (including binary files or unavailable line counts with `<= 15`
    files).
- **Section 5.3 exceptions** (minimum `normal`, prevailing over diff and `grade:*` labels):
  review level 2; any finding with `security: true` in any round of the PR or preflight
  `security: true`; `MergePolicy.operator_only` paths (including CLI instruction files, CLI
  configuration and symlinks); `supervision.TRUST_RULE_PATHS` (with `merge_trust_paths`),
  `DELEGATION_PATHS` / `SUPERVISION_PATH` (symlinks included), preflight `trust_policy != "none"`,
  or any reviewer declaring `trust_policy` touched in any round.
- **Monotonic persistence on PRs:** `grade.recorded_grade` reads the highest grade recorded in
  the PR's policy receipts and authenticated `fix`/`sync` markers
  (`pr.reviews + pr.policy + pr.fixes + pr.syncs`), independently of the optional ledger, so a
  PR's grade can rise between heads (during review, fix or conflict sync) and never goes down
  when the diff shrinks or across restarts.
- **Labels and conflicts (D-G):** `devloop setup` (`ensure_labels`) creates `grade:small`,
  `grade:normal` and `grade:large`. A label counts only while present and when its latest
  `labeled` event comes from an admitted login (`label_admitters`: `trusted_users`, plus the
  supervisor on issues and PRs of trusted users or devloop apps; the retired coordinator is
  ignored). Two or more admitted `grade:*` labels on the same issue or PR escalate as
  `configuration`.

The grade, its source (`label`, `preflight`, `diff`, `default`, and `quota` for an agent the
quota shifts, [below](#the-quota-left-shifts-the-grade)) and its reasons are recorded in the
policy receipt's `reasons` (non-binding), in authenticated `fix` and `sync` markers, in ledger
`request` and `turn` records, and in the PR marker
([Work grade records](protocol.md#receipts)). The model and effort of each grade are those of
the agent's scale ([Model and effort by grade](#model-and-effort-by-grade), Q10-6).

#### The quota left shifts the grade

Only for the agents with a `small` grade in their scale (ADR 0010, section 5.4, D-D, D-H,
Q10-7, #1105; `quota.low_week`, `grade.agent_grade`): when the weekly window (`seven_day`) of the
quota group of the agent's configured model has less than `shift_percent` (default `30`) left,
with its reset more than 24 hours away, a `normal` work is done at `small` by that agent.

- **The reading** is the latest of the group in `quota-state.json`
  ([Claude Code](#claude-code-quota-readings), [Codex](#codex-quota-readings)), valid only when
  not older than
  `max_age_hours` and with the use and the reset of the weekly window. A reading absent, too old
  or partial shifts nothing: the agent works at the grade of the work. Today only claude and
  codex give a reading; agy, with no reading, is never shifted (ADR 0010, D-C).
- **What never shifts:** a `large` work, a `small` one (already there), a work with one of the
  section 5.3 exceptions (they keep everyone at least at `normal`, whatever the quota), an agent
  without a `small` table, and an agent of another group. A `grade:normal` label makes the work
  `normal`, which the quota may shift; `grade:large` does not.
- **The record.** The grade of the work does not change: the decision records, among its
  reasons, one `{kind: "quota", group, window, used_percent, left_percent, resets_at, read_at,
  threshold}` per group shifted. Each agent of such a group with a scale works at `small`, and
  its turn (and, for the implementer, the `request` and the PR marker) records the grade `small`
  with the source `quota`, the reasons of the work and the quota reason of its group.
- **Decided once per PR.** The quota is read only at the first decision of the grade of a PR,
  before any of its records (normally its first round); every later head keeps the groups that
  decision recorded (`grade.recorded_quota`, from the receipts and the `fix`/`sync` markers),
  so a new reading neither shifts nor restores a reviewer, and the approvals stay valid. The
  grade still rises with the diff: at `large`, or with an exception, the shift no longer applies,
  and the change of profile voids the approvals as any rise. A PR whose first records predate
  this step is never shifted. The issue of the implementer is decided at its takeover.

### Model and effort by grade

An agent may declare a **scale**: the model and effort it works with at the work grades `small`
and `large` (ADR 0010, sections 5.1, 5.2, D-A, D-F, Q10-6, #1104; `AgentConfig.at_grade`). It is
off by default, for every agent: without a scale, and at `normal`, the agent works with its
configured profile (`model`, `effort`, `fallback_models`), as before. A table abilitates its
grade, in `devloop/config.toml` or in the local overlay:

```toml
[agents.agy-reviewer.grades.small]
model = "gemini-4-hydrogen"
model_label = "Gemini 4 Hydrogen"
effort = "high"
provider = "google"
# fallback_models = [...]   optional; without, the agent's, less the grade's model
```

- **Schema.** `model` and `model_label`, required; `effort`, for claude and codex the agent's when
  omitted; and optionally `provider`, `quota_group` and `fallback_models`, with the schema of the
  [fallback models](#fallback-models). For agy the model and the effort take the agent's two
  forms (#763), and the level must be known. `normal` is the agent's own profile, never a table.
- **Omitted values.** A grade inherits from the agent only `effort` (claude and codex) and
  `fallback_models` (the agent's, less the grade's model, each with its own `provider` and
  `quota_group`). An omitted `provider` and `quota_group` are never the agent's, as for a
  fallback model: the provider is the one the prefix of the grade's model names
  (`claude-`, `gpt-`, `gemini-`), unknown otherwise (and so, for the rules of the fallbacks,
  another provider than the configured model's), and the quota group the default one of the
  CLI and of the grade's model (the quota groups of [Fallback models](#fallback-models)), a group
  of its own otherwise. So a grade of agy with a Claude model, without `provider`, is of
  `anthropic` and in `agy-claude-gpt`, even when the agent declares `google` or another group;
  a key on another account declares its `quota_group` in each grade too. The rules of the
  reviewers and the memory of the unavailable groups read these values, at the grade.
- **Checks at startup.** Every model of the scale reasons at `high`, `xhigh` or `max`, as the
  fallbacks: `small` changes the model, never lowers the effort below `high`; `large` may raise
  it, also keeping the agent's own model (claude and codex: the same `model` with a higher
  `effort`; agy: the same name at a higher level). With `review_policy.provider_quorum` or
  `fallback_provider_ban` every model of the scale declares its `provider`; with
  `fallback_provider_ban` a model of a reviewer's scale counts as one of its fallbacks, and a
  model of an implementer's scale as its model. An unknown grade, a `normal` table, an unknown
  key, a `small` model equal to the agent's own, a `large` model equal to the agent's own without
  a higher effort, a model listed twice in a grade's chain or an effort below `high` stops
  devloop. The scale enters the policy version with the model, effort and provider of each grade
  and of each of its fallbacks.
- **Independence at startup (D-A).** When a reviewer of the pool, the findings-only reviewer or
  an agent that may implement has a scale, no model a reviewer may review with, at any grade,
  has the name of a model an agent that may implement may write with, at any grade: such a pair,
  as `claude-implementer` with Sonnet at `small` and `claude-reviewer` with Sonnet, stops devloop
  (`… is a model of 'claude-reviewer', which reviews, and of 'claude-implementer', which may
  implement`). A grade's model counts as a model of the scale also when it is one of the agent's
  fallbacks, since at that grade it is the one that runs; it keeps its place only when it is the
  agent's own model (`large` raising the effort) or, as a grade's fallback, one of the agent's
  fallbacks. Pairs of configured models without a scale are checked per PR, as before.
- **Who works at which grade (D-F (b)).** The implementer at the grade of the issue, the fixers
  (fixes of a round and fixes a trusted user asks for) and the reviewers at the grade of the PR,
  as [Work grade](#work-grade) computes them: its section 5.3 exceptions keep `small`, and so the
  lighter model, away from every PR at review level 2, with security implications, on
  operator-only paths or on the trust policy. On a `normal` work, an agent of a quota group with
  little weekly quota left works at `small` ([The quota left shifts the
  grade](#the-quota-left-shifts-the-grade), Q10-7). Conflict syncs and the other turns keep the
  configured profile. The model of a grade runs with its own chain of fallbacks.
- **Independence and quorum at runtime (D-A).** The selection of the reviewers and every model a
  review turn runs are checked (`choice.check`) with the profiles of the grade of the PR; the
  authors of a PR include every model of the implementer in effect at every grade of its scale;
  a grade model of a provider other than the reviewer's configured model is a fallback for the
  rules of the fallbacks ([No fallback on the authors' provider](#no-fallback-on-the-authors-provider)).
- **Traceability and approvals.** The profile of the grade is the one recorded in the turn, in the
  PR marker, in the `fix` and review records and in the receipt's `profiles`: a rise of the grade
  that changes a reviewer's model or effort voids its approvals. The scale of a reviewer of the
  pool enters the policy version only when it has one: turning it on voids the approvals of the
  open PRs, so it is turned on when no PR is close to the merge.

### Explicit operator merge reservations

Even in merge mode `"auto"` or `"strict"`, devloop enforces explicit operator merge reservations
originating from already-authorized sources (`devloop/mergereserve.py`, #1112), keeping technical
approval of the diff (`verdict: "approve"`) separate from automatic merge authorization:

- **Authorized sources checked:** ADRs under `[prompts.adr] dir` (or `docs/adr/`) on
  `origin/<base_branch>` cited by the issue or its operator decisions (scoped to the issue's
  step ID or `#<issue>` in plan tables and step-specific lines, ignoring negated clauses and
  code spans); authorized operator `/devloop approve` comments on the issue; the authorized
  issue title/body; the latest valid readiness check record with `merge_reserved: true`; and
  any quorum review record with `merge_reserved: true` (persisting across later rounds and base
  realignments).
- **Enforcement and re-checks:** `snapshot` forces `pr.merge_mode = "off"` (or `None` fail-closed
  if a source cannot be read or the issue history is incomplete), routing the PR to
  `operator_merge` and blocking `operator_release`. Promotion receipts embed `merge_reservations`
  in their content, SHA-256 digest and marker (recomputed on every promotion and after resyncs),
  `_do_merge` and `_delegated_merge` re-verify the sources right before merging, and the
  dispatcher records a `merge_reserved` ledger event with the sources and reasons.
- **A hold is not a reservation (#1185):** a merge held until a condition is met (a test on
  the head, an attestation, another PR on `main`) follows `/devloop hold-merge` or
  `/devloop hold` and `/devloop release` on the exact head ([Holding a merge](guide.md#holding-a-merge)),
  with every directive of the merge checked again on that head. The prompts ask the reviewers
  and the readiness check not to record it as `merge_reserved`, and to record a reservation
  when a text is ambiguous. A `/devloop release` never lifts a reservation: when one holds, or
  the sources cannot be read, the release notice says so and lists it, read as the merge reads
  it (a reservation kept only by the current receipt of the head included), and the lines of the
  operator merge notice say that a release does not lift it. A reservation already recorded
  stays until the operator decides.
- **Prompts and redaction:** `devloop/prompts/preflight.md` and `devloop/prompts/review.md`
  instruct agents to populate `merge_reserved` and `merge_reserved_reason` instead of relying
  on free prose; `devloop/redact.py` redacts `merge_reserved_reason` in `review` and `preflight`
  markers and `reservations.*.reason` in `ledger` markers, while the dispatcher redacts
  `merge_reservations.*.reason` before computing the promotion receipt's digest and
  `redact.BOUND_FIELDS['receipt']` refuses to publish a `receipt` marker whose digest-bound
  reasons still contain host details.

### Author and reviewer independence

devloop supports three agent CLIs (`AGENT_KINDS` in `devloop/config.py`): **Claude Code**
(`claude`), **OpenAI Codex** (`codex`), and **Antigravity** (`agy`). OpenRouter is not a supported
devloop backend and cannot be used as an agent.

By design ([ADR 0005](../adr/0005-deleghe-e-ruoli-degli-agent.md), D6 and D8), a reviewer is never
the same agent in effect as an author of the PR: devloop requires **at least two agents from
different providers** and does not work with a single agent.

- **How `same_agent` compares two agents** (`devloop/config.py`). Two agents count as the same
  agent in effect when any of these match:
  - the same CLI `kind` (`claude`, `codex`, or `agy`);
  - the same model name (for `agy`, the name without the trailing reasoning level, so
    `gemini-4-neon-high` and `gemini-4-neon-medium` have the same model name);
  - the same `provider`, when both are known (declared via `provider`, or inferred from the model
    prefix: `claude-` → `anthropic`, `gpt-` → `openai`, `gemini-` → `google`).

  Role keys do not separate one agent into two: `claude-implementer` and `claude-reviewer` are the
  same agent (`kind` `claude`, provider `anthropic`). Another CLI running a model of the same
  provider is also the same agent: `agy` with a `claude-*` model shares the `anthropic` provider
  with `claude`. A model with another prefix and no declared `provider` is compared only by `kind`
  and model name. The same check applies to every fallback model a reviewer actually runs (and
  `fallback_provider_ban` blocks fallbacks on an author's provider regardless of quorum). With
  `review_policy.provider_quorum = true` (off by default, see
  [Reviewers by provider and the third reviewer](#reviewers-by-provider-and-the-third-reviewer)),
  the provider quorum rule replaces `same_agent`: every reviewer must still differ from every
  author in GitHub identity and `(kind, model, effort)`, and at least one reviewer (the only one at
  level 1) must be of another provider.
- **Minimum agents by role and review level:**
  - **Level 1 (default):** at least **two agents from different providers** — one implementer and
    one reviewer (for example `claude-implementer` with `codex-reviewer`, or `claude-implementer`
    with `agy-reviewer`).
  - **`preflight` (optional readiness check):** a reviewer key (or a key without a role, never an
    `-implementer` key) that is not the same agent (`same_agent`) as the implementer chosen for the
    issue. It may be the same agent as a reviewer (for example `preflight = "codex-reviewer"` with
    `implementer = "claude-implementer"`), so it does not require a third provider.
  - **Level 2 (`reviews:2`, `default_level = 2`, or sensitive paths):** two separate constraints
    apply — independence from every author of the PR, and distinction between the two reviewers in
    `roles.reviewers`:
    - **With `provider_quorum = false` (default):** each of the two reviewers must be independent
      of every author under `same_agent` (different CLI `kind`, model name, and provider) and under
      `independent` (different GitHub identity and `(kind, model, effort)`), and must not sign with
      a role app. Between themselves, the two reviewers are checked only with `distinct` (different
      GitHub identity and different `(kind, model, effort, review_args)`): `same_agent` is not
      applied between reviewers, so they may share a provider or even the same CLI `kind`. Thus
      **two providers** can already suffice as the minimum — one implementer and two distinct
      reviewers of another provider with separate GitHub identities and different `(kind, model,
      effort, review_args)` (for example `claude-implementer` with two `codex` reviewers at
      different `effort` levels and separate GitHub Apps). **Three providers** (for example
      `claude-implementer` with `codex-reviewer` and `agy-reviewer`) is a sufficient combination,
      not the mandatory minimum.
    - **With `provider_quorum = true`:** the provider quorum rule replaces `same_agent` against
      authors — both reviewers must still be `independent` of every author (different GitHub
      identity and `(kind, model, effort)`) and `distinct` from each other, and at least one of the
      two must be of a provider other than every author's (`provider_quorum`). The second reviewer
      may therefore share the implementer's provider and CLI with a different `(kind, model,
      effort)` and its own GitHub App (for example `claude-implementer` with Opus and
      `[apps.implementer]`, `codex-reviewer` with `[apps.codex]`, and `claude-reviewer` with Sonnet
      and `[apps.claude]`).
- **What happens with only one agent:**
  - **Startup error (`devloop: invalid config: …`).** An empty pool (`roles.reviewers = []`) stops
    with `roles.reviewers: at least one agent is required`; reusing the same key without a role for
    implementer and reviewer stops with `roles: the reviewer must be a different agent from the
    implementer`; putting an `-implementer` key in `roles.reviewers` or `preflight` stops with
    `roles.reviewers: 'claude-implementer' is a implementer key and serves only that role, not the
    reviewer` (or `preflight: 'claude-implementer' is a implementer key and serves only that role,
    not the preflight`; with a key without a role equal to the implementer, `preflight: must be a
    different agent from the implementer`). With the default `devloop/config.toml`, omitting the
    other reviewers' `[apps.*]` tables also stops startup with `agents.<key>.app: no [apps.<app>]
    table`.
  - **Escalation to `agent:needs-operator` with role keys of the same agent or provider.** Because
    `same_agent` is checked per issue and per PR rather than at startup, configuring two role keys
    of the same agent (for example `roles.implementer = "claude-implementer"` and
    `roles.reviewers = ["claude-reviewer"]`, or `agy-reviewer` with a `claude-*` model) lets
    devloop start and then escalates:
    - if `preflight` is the same agent as the implementer (for example `preflight =
      "claude-reviewer"`), at issue takeover devloop escalates (`configuration`) without starting
      the implementer: ``The implementer of the issue cannot be determined: the implementer chosen
      (`claude-implementer`, default) is the same agent as the readiness check (`claude-reviewer`).
      A decision on who implements it is needed.`` (in Italian: ``L'implementer dell'issue non è
      determinabile: l'implementer scelto (`claude-implementer`, default) è lo stesso agent del
      controllo di prontezza (`claude-reviewer`). Serve una decisione su chi la implementa.``);
    - otherwise, the implementer opens the PR and on the first review tick devloop neither reviews
      nor promotes it, sets `agent:needs-operator`, and posts `## Review of level 1: the operator
      is needed` with ``The dispatcher's review policy requires level 1 for this PR, hence one
      independent reviewer, but no configured reviewer is an agent other than the implementer of
      the PR (`claude-implementer`).`` (in Italian: `## Review di livello 1: serve un intervento
      dell'operatore` — ``… ma nessun reviewer configurato è un agent diverso dall'implementer
      della PR (`claude-implementer`).``). With `provider_quorum = true`, or at level 2 when the
      pool lacks two valid reviewers, the escalation uses the same heading for that level and
      reports `the reviewer pool (…) does not have enough: …` (in Italian: `il pool di reviewer
      (…) non ne ha abbastanza: …`).

### Level 2: two independent reviewers

The reviewers come from the pool `roles.reviewers` in `config.toml`. Two reviewers count as
distinct only if they differ both in GitHub identity (their app; agents without an app share the
operator's login) and in the tuple `(kind, model, effort, review_args)`; keys and descriptions
do not count. Neither may share the identity or the `(kind, model, effort)` of whoever wrote
code on the PR: the implementer recorded in the PR marker, the author of every fix, also of
earlier rounds, the agent that resolved the conflicts of every sync, and the agent configured
now under the implementer's key, which runs fixes and syncs. Nor may either be the same agent in
effect as one of them, the same `kind`, model, or provider (#407, at level 1 too, against the
implementer: [Author and reviewer independence](#author-and-reviewer-independence)); with
`review_policy.provider_quorum` the quorum rule on the provider replaces this last condition
([Reviewers by provider](#reviewers-by-provider-and-the-third-reviewer), #409). The dispatcher scans the pool in configuration order and takes the first such pair. The
choice is deterministic, so it stays the same for the whole round, and it is recorded in the
receipt (`reviewers`). With a set of reviewers chosen for the PR (ADR 0012, P12-3) the pair is
the first of that set, in the order of the pool; a set of `rev:` labels that does not give a pair
yet stays pending, and the rounds use the set in effect, or the pool
([The command `/devloop agent reviewers`](#the-command-devloop-agent-reviewers)).

Since #111 the PR marker, every fix, every sync whose conflicts an agent resolved (`sync`
marker) and every review record the identity and tuple actually used (`profile`). At level 2,
when a PR or one of its fixes was recorded before, or a sync marker lacks the profile,
independence cannot be verified and the PR goes to `agent:needs-operator`. At level 1 older markers
stay valid as before.

A round at level 2 works as follows:

- **One review per action.** Each review call is an action of its own and counts against
  `max_actions_per_tick`. The first reviewer opens the round; the PR stays in `agent:review`,
  and a later action runs the second reviewer, which joins the same round as long as the head
  and the recomputed receipt are unchanged. Each reviewer judges the head on its own: its prompt
  has the earlier rounds, not the other reviewer's verdict.
- **Both reviewers in one action** with [parallel actions](#parallel-actions)
  (`max_parallel_actions` above 1, #176). A review action runs at once every reviewer the round
  still waits for, each in its own copy of the worktree (`pr-<N>-review-<reviewer>`) and with
  the same prompt, so each still sees only the earlier rounds. Each verdict is recorded as
  before, one per reviewer, and a round whose reviewers both answer is applied in the same tick.
  If a reviewer fails, the other verdict stays recorded and the round waits only for the
  missing reviewer; the failure goes to `agent:needs-operator` as any failure does, and once a
  human sends the PR back to `agent:review` the next action runs only that reviewer.
- **Aggregation.** The verdicts are applied once both are in: `needs_operator` for a decision
  from either sends the PR to `agent:needs-operator`; otherwise a `request_changes` from either
  starts a single fix that receives every open finding of both; two approvals go to promotion. A
  `needs_operator` for the trust policy (#434) counts as `request_changes` while findings of its
  reviewer stay open, else as an approval whose merge is the operator's (until the same reviewer
  clears it by approving a later round, #461).
- **Quorum.** The PR is promoted only if every reviewer of the receipt recomputed just before
  approved the same head with that same receipt, and no blocking finding is open. A missing
  reviewer, one that timed out (the step goes to `agent:needs-operator`) or one that asked for a
  human is not an approval, and the quorum never goes down. A second review of the same reviewer
  in the same round is ignored, so two approvals of one reviewer are not enough.
- **Another owner's findings.** An approval stays an approval even if another reviewer's
  finding is still open: only its owner, CI or the operator closes it (see
  [Findings](protocol.md#findings-and-who-closes-them)). The dispatcher checks every finding of the round
  before promoting or starting the fix. The exception is a finding of a reviewer the set chosen
  for the PR leaves out of the round (ADR 0012, D10 (a)): the reviewers of the round close it
  together, and one that leaves it `unresolved` does not approve.
- **Restarts and races.** A review already published for the round is never run again: after a
  crash or a failure following the first review, the next action runs only the missing one, and
  a round with both reviews published is applied without any inference. If the head moves while
  a reviewer works, its verdict is discarded without being published, and the new head is
  reviewed in a new round by both reviewers. A round whose head moved, whose receipt changed,
  that a fix answered or that a `/devloop rereview` request voided is closed: the next review
  opens a new round. The request is a trusted user's, or the supervisor's on a round where a
  reviewer of the quorum failed (#491,
  [Escalations to the supervisor](guide.md#escalations-to-the-supervisor)): a retry instead
  resumes the same round, with the profiles it recorded. A receipt that changed only in the commit of base is the exception below.

### When the second reviewer starts

`[review_policy] second_reviewer` (#521) decides when the second reviewer of a round with two
reviewers (level 2) starts. The local overlay sets it; a value other than the three below stops
devloop at startup (`review_policy.second_reviewer: unknown mode`).

| Mode | First reviewer of the pair | Second reviewer |
|---|---|---|
| `parallel` (default) | Runs | Runs with it, as before #521: in the same action with [parallel actions](#parallel-actions), in the next one otherwise |
| `sequential` | Runs alone, even with parallel actions | Runs on the same head only once the first approved |
| `parallel_cancel` | Runs | Runs with it; its turn is stopped as soon as the first does not approve |

- **The first reviewer** is the first of the receipt's `reviewers`, the first independent one in
  the order of `roles.reviewers` (of the set chosen for the PR, when there is one: ADR 0012,
  P12-3). **Approved** is the verdict devloop acts on: an `approve`, or a
  `needs_operator` for the trust policy without blocking findings of its own (#434), which still
  takes the merge to the operator and needs the quorum. A `request_changes`, a `needs_operator`
  for a decision, or an `unproven` verdict does not approve.
- **A round the first reviewer closes.** With `sequential` or `parallel_cancel`, a round whose
  first reviewer did not approve is closed with its verdict alone: its findings go to the fix (a
  decision to the operator), and it counts against `max_review_rounds` as any round. It waits for
  no other reviewer, the [findings-only reviewer](#findings-only-reviewer) included, and lacks
  no verdict: the supervisor's `/devloop rereview` (#491) is refused on it, and the failure of
  another reviewer of the same action does not escalate, except a failed step that
  [prepares its copy](#preparing-the-worktree) (`prepare_failed`, #696) and a turn, a cancelled
  one included, whose [unit](#turn-units) is not proven closed (a critical `failure`, ADR 0011).
- **The cancelled turn.** With `parallel_cancel` the dispatcher kills the whole process group of
  the second's turn (checked every second) and closes its record in the round's register with
  the outcome `cancelled`: not a `tool_failure`, not uncertain, not a review. No fallback model
  runs in its place, and nothing escalates. A second that ended before the first keeps its
  verdict, recorded as usual.
- **What does not change.** Quorum, receipt, closing of the findings and merge conditions: a
  merge still needs the approvals of every reviewer of the quorum on the final head. A mode
  other than `parallel` enters the policy version and the receipt of each round with two
  reviewers (`second_reviewer`), where the round reads it: changing it voids pending approvals,
  as any change of the policy.

```toml
[review_policy]
second_reviewer = "sequential"
```

### When `main` advances during a round

An approval holds only for the base it was given on (#106). When `main` advances while a round
waits for its second reviewer, and the head, the policy version, the level, the reviewers and
their profiles are unchanged, the dispatcher checks whether the new commits of `main` interfere
with the PR (#160):

- it lists the paths changed by **every** commit of the first-parent chain of `main` after the
  round's base, up to the current one, each commit on its own: a change later reverted still
  counts, a rename counts with both paths, a merge is compared with its first parent, so it
  counts the net diff it brought to `main`. The commits of a merged branch are not walked
  (#179): one that merged `main` into the branch would bring back changes the old base already
  had. The net diff between the two bases is not used;
- `main` interferes when one of those paths is a file of the PR's diff (added, changed, deleted
  or renamed, both sides), a directory above one, or a path under one (a file replaced by a
  directory, or the reverse);
- when the commits cannot be listed (the old base is not an ancestor of the new one, because
  `main` was rewritten, or a commit is missing), non-interference is not proven;
- when `main` left the PR's files alone, the PR must also still merge into the new base without
  conflicts. Disjoint paths do not imply it: a directory renamed by `main`, where the PR adds a
  file, is a conflict on the file's location. The dispatcher merges the receipt's head into the
  new base with `git merge-tree --write-tree`, on these two exact commits, because the
  mergeability GitHub reported in the snapshot may predate the new base. A conflict turns the
  check's `outcome` into `conflict` (with `paths`, the files in conflict); a merge git cannot
  compute (a missing commit, a git older than 2.38) into `unverifiable`.

If `main` did not interfere, the round **continues**: only the missing reviewer reviews, with the
receipt of the new base, and the verdicts already given stay valid for the round. Its review
record also carries `bases`, the check from each earlier base of the round to the new one
(`from`, `to`, `outcome`). A PR in conflict with the new base is neither reviewed nor promoted:
the round waits for the sync, which runs as usual once GitHub reports the conflict and changes
the head.

Otherwise the round **restarts**, as before #160: every reviewer reviews again on the new base.
The first review of the new round records `restarts`, the round it replaces and the failed
check. That replaced round does not count against `max_review_rounds`; the new one does. The
exception covers only an incomplete round abandoned for the base alone: CI rounds, rounds
restarted for a new head, a change of policy, level or reviewers, or a `/devloop rereview` keep
counting. For example, with `max_review_rounds = 3`: round 1 is completed; round 2 is abandoned
for the base and does not count; round 3 replaces it and counts as the second; one more round,
number 4, is left. A replaced round that itself did not count, the review of an approved head
after a sync or after a revocation for the base (#235, #252, #458), passes its `resync` to the
round that replaces it: the new round records both, and does not count under the same condition
(after a sync with conflicts, only if it approves).

Promotion recomputes the receipt on the current base, as for any approval. An approval given on
an earlier base, also when `main` advanced during the last review of a round already complete,
is admitted only if the same check passes from its base to the current one. The original review
records stay as they are, and the promotion's `policy` record carries `bases` with the checks
it relied on. If `main` interfered, the PR conflicts with the current base, or non-interference
is not proven, the approval is not promoted (a `stale` record lists the checks): a conflict is
synced first, as usual, and a new round follows. That round does not count when it reviews the
same head again (#252), or a head only a clean sync moved (#235), or approves a head that a sync
with conflicts the implementer resolved moved (#458); otherwise it counts (see
[Resync after approval](protocol.md#resync-after-approval)).

### Level 0: no review

Level 0 (#107, second step of #66) promotes a PR to `agent:ready-to-merge` without any review.
Only a trusted user lowers a level: no heuristic, plan or agent can. It is **off by default**,
and stays off unless `[review_policy.zero]` in `config.toml` has both a non-empty `allowlist`
and a non-empty `checks`. While it is off, everything works as described above, and the policy
version does not change.

A head gets level 0 only when all of these hold:

- **The label.** The latest `labeled` or `unlabeled` event of `reviews:0` (`zero.label`) on the
  PR added it, and a user in `trusted_users` wrote it. A label added by anyone else is ignored;
  removing the label, or someone else adding it again, takes level 0 away.
- **Only level 1.** The label lowers level 1 only. The `reviews:2` label from a trusted user
  (any event in the PR's history), a level 2 already recorded on the PR, a sensitive path and
  `default_level = 2` always prevail.
- **The allowlist.** Every path of the PR's full diff against the base (as for the level: both
  sides of a rename, deletions) is in `allowlist`: under a listed directory (`docs/`) or a
  listed file. A Markdown file (`.md`, `.markdown`, `.mdx`) counts only when listed by its exact
  path, so `docs/` covers none of the Markdown files under it. A symlink never counts. These are
  excluded even when listed: `AGENTS.md` and `CLAUDE.md` at any depth and in any case, `devloop/prompts/`, `standards/`, `.github/`, `schemas/` and every sensitive path. Paths are compared exactly as Git names them, spaces
  included: only the configured entries are trimmed. One path outside the allowlist keeps the
  level computed above.
- **Not refused before.** The level is computed again on every head. When a receipt recorded on
  the PR refused the label (a fix widened the diff out of the allowlist, or a level 2 applied),
  that label event no longer counts, even if a later head is back inside the allowlist: the PR
  stays at least at level 1 until a trusted user adds the label again (remove it, add it back).

At level 0 the dispatcher runs no reviewer. Before promoting it re-reads the head and checks:

- **Expected CI.** Each check in `checks` is a check run identified by its exact `name` and the
  `app_id` of the GitHub App that produces it; commit statuses do not count. For each, the most
  recent run on the current head decides, and only `success` is a success. While one is still
  running the PR waits; a check that is missing (also a filtered workflow), `skipped`,
  `neutral`, `cancelled` or failed sends the PR to `agent:needs-operator`. The test command is
  `test_cmd` of the running dispatcher and the workflows are under `.github/`, which a PR cannot
  change at level 0; still, do not list in the allowlist files that the CI runs as its own
  harness (for example `scripts/run-tests.py`).
- **No open finding.** A blocking finding still open from an earlier round sends the PR to
  `agent:needs-operator`; the operator can close it with a `/devloop finding` command.
- **The integrity check.** The [integrity check of the diff](#integrity-check-of-the-diff) runs
  first, as before a review: a new hit is an integrity finding that stays open, and sends the
  PR to `agent:needs-operator`. The operator withdraws it with `/devloop finding` when the
  change is intended.
- **No standing request for changes.** A native `REQUEST_CHANGES` review from a user in
  `trusted_users` blocks, also after new commits, until it is dismissed or the same user
  approves; a comment does not withdraw it. It sends the PR to `agent:needs-operator`.

The promotion is a dispatcher comment with a `policy` marker that records the receipt (level 0,
the label, who added it and when, the allowlist outcome) and the state of each expected check,
with, as for any promotion, the [receipt of the PR](protocol.md#pr-receipt) in the same comment.
The merge stays the operator's, unless a [merge mode](guide.md#merge-modes) other than `"off"` applies to
level 0, and then these same checks are repeated just before the merge. While the PR is ready, every tick
checks that the head is still the promoted one, that `reviews:0` is still on the PR and
`reviews:2` is not, and that CI is not running again or failing. It also recomputes the receipt
from the running policy (the label history, every `reviews:2` event, the current allowlist),
reads the expected check runs again with the strict rules above and the native reviews: if the
level is no longer 0, if the most recent run of an expected check is not `success`, or if a
trusted user's `REQUEST_CHANGES` now stands, or if any of this cannot be read, readiness is
revoked (or CI becomes a review round) and the level is computed again. A CI failure at level 0 is a
round like any other, and its fix goes back to level 0 only if the diff stays in the allowlist.

```toml
[review_policy.zero]
label = "reviews:0"
allowlist = ["docs/", "docs/guide.md", "tests/fixtures/"]
checks = [{ name = "unittest", app_id = 15368 }]  # 15368: GitHub Actions
```

## GitHub identities

Each agent and the dispatcher can act on GitHub with its own GitHub App (#65), configured under
`[apps]` in the local overlay of the project's `state_dir` (ADR 0006, R6; see
[Identities of a project](#identities-of-a-project)):

| Actor | Does |
|---|---|
| dispatcher | every read, the clone and the fetches of the managed repository (`contents: read`, see [Clone and fetch of the managed repository](#clone-and-fetch-of-the-managed-repository)), labels, escalations, CI rounds, re-runs of failed CI jobs not pertinent to the PR (needs `actions: write`, see [CI failures not pertinent to the PR](#ci-failures-not-pertinent-to-the-pr)), finding closures, a PR's readiness for merge, the labels of the readiness check and its escalation to the supervisor, the record of a [conclave](guide.md#conclave-on-a-block), the restart after a `UNANIMOUS` decision and the suspension after a [veto](guide.md#veto), the summary of an [advisory review](guide.md#advisory-review-for-the-operator), the "blocked by" of a [missing prerequisite](guide.md#missing-prerequisites) with its `prerequisite` record (`issues: write`, as its labels) |
| readiness checker (`preflight`) | the outcome of the [readiness check](guide.md#readiness-check-before-implementation) on the issue, with its `preflight` record, also when a fallback model ran it |
| implementer | commits (author and committer are its bot), push, opens the PR, fix and blocked comments |
| reviewer | one native GitHub review (`APPROVE` or `REQUEST_CHANGES`; for `needs_operator`, `REQUEST_CHANGES` while blocking findings of its own stay open, else `APPROVE`, #418) on the reviewed commit, whose body is the review and its record (#325, see [Where a review is published](protocol.md#where-a-review-is-published)); an agent without an app publishes the review comment instead |
| advisory reviewer (`advisory_reviewer`) | the [advisory review](guide.md#advisory-review-for-the-operator) of a head of a PR in `agent:needs-operator`: always a native review of type `COMMENT`, also from an agent without an app (with the ambient login) and also when it is the PR's implementer; the dispatcher writes its summary and edits the receipt |
| merger | only the merges of the `strict` and `auto` [merge modes](guide.md#merge-modes) and the supervisor's [delegated merges](guide.md#delegated-merge) (see [The merger app](#the-merger-app)) |
| supervisor | not devloop: the supervisor's commands, labels, issues, diary and fix or hold requests, with `[roles.supervisor]` as a table (see [The supervisor app](#the-supervisor-app)) |
| coordinator | retired (ADR 0013, step 5): its labels (#963), its `finding` and substitute `vote` (#965) and the perimeter of its other commands (#964) are removed, and nothing of its counts (see [The coordinator app](#the-coordinator-app)) |

Apps are per agent, not per role: GitHub keeps one review state per identity, and it already
refuses an approval from the author of a PR. Least privilege per role comes from the tokens:
devloop mints an installation token for each action, limited to this repository and to the
permissions that action needs. A reviewer's token can read contents and write pull requests, but
cannot push; labels are always set by the dispatcher.

Private keys are read from `key_dir` (or `$DEVLOOP_APP_KEY_DIR`) as
`<slug>.<date>.private-key.pem`, the newest one per app, and must have mode `600`. The JWT is
signed with the `openssl` binary. Tokens stay in the dispatcher: they reach `gh` through
`GH_TOKEN` and `git push` (and `git fetch`, see [Clone and fetch of the managed
repository](#clone-and-fetch-of-the-managed-repository)) through an HTTP header in the
environment of that single command, never
through a file or the command line. No other credential can join the push: it refuses a URL that
an `insteadOf` or `pushInsteadOf` rule would rewrite, allows only the HTTPS transport, and
disables credential helpers, askpass programs and preconfigured authentication headers. The
header is keyed on the exact push URL, so that no `http.<url>.extraHeader` in a config file is
more specific, and `git -c` settings inherited through `GIT_CONFIG_PARAMETERS` are dropped. A
push that fails for a transient error of GitHub (a 5xx answer, a connection lost) is tried once
more, with a new token when a retry comes later; any other refusal is not
([Transient errors of the push](guide.md#transient-errors-of-the-push), #645). A read of
GitHub with `gh` that fails for a transient error of the server (#1081: an answer 5xx, GitHub's
"No server is currently available to service your request", a connection refused or lost before
the answer) is made again after 5 seconds, and once more after 15 more
(`GitHub.READ_RETRY_PAUSES`), only while the time left to the step is longer than the pause;
the log (`run.log`) records each repetition, with the call, without token nor paths of the
host, the error, the attempt and the pause. A read is a `gh issue|pr list|view`, `gh label
list`, `gh run view`, a `gh api` GET (no `-X`, no field) or a GraphQL query: an answer 4xx, an
object not found, a refusal of the plan and a timeout of the call are never repeated, and
neither is any write, those with an uncertain outcome (`GitHubUncertain`, reconciled by the
outbox) and the others (a merge, a label, a workflow dispatched) alike. When the last attempt
fails too, the error and the escalation are those of a single failed read, and the message
says how many attempts were made; a refusal for a [limit of the GitHub
API](#the-limit-of-the-github-api) is not a transient error, and is not repeated. An actor
without an app uses the ambient `gh` login and its records must come from `trusted_users`, as
before. With `publication_outbox` on (#385), `Identities.github` hands out each client with its
`comment`, `edit_comment`, `submit_review` and `create_pr` through the
[publication outbox](protocol.md#publication-outbox),
which reconciles an uncertain write on the app's login, or on `trusted_users` for the ambient
login; `Identities.direct` gives the client without it. Under the dispatcher lock, and only
with the outbox on (#397), `Identities.hold` gives its descriptor to every client
(`GitHub.lock_fd`), those created before it included, such as the dispatcher's and the merger's
that devloop builds before taking the lock: the `gh` of each
write keeps the lock open while it runs, so no next dispatcher starts while it may still publish.
That `gh` runs under coreutils `timeout`, a limit of its own that outlives the dispatcher: SIGTERM
once the call's timeout (300 seconds) is spent, SIGKILL 5 seconds later, so a `gh` stuck on the
network never holds the lock for ever; stopped so, the write is uncertain. With the outbox on,
and only then, the clients' `submit_review` and `create_pr` tell an uncertain outcome apart
(`GitHub.uncertain_publications`), as `comment` and `edit_comment` always do.
An app that is configured but whose key is missing (except the
[supervisor's](#the-supervisor-app), whose key devloop never reads) stops devloop at startup instead of
silently falling back to the operator's login: remove it from `[apps]` of the overlay to run
that actor without it. `python3 -m devloop apps` checks each app, its installation and its
permissions, and names first the project's `repo` and the `key_dir` it reads. For each app it
gives the installation's `repository_selection`: `selected` (*Only select repositories*) or
`all`, which adds a warning line, since the app then has its permissions on every repository of
the owner, present and future. A warning does not change the exit code. It does not count the
repositories of the installation: that needs a token not limited to the project's repository,
which devloop never mints; the installation's settings on GitHub list them.

The apps have no `Workflows` permission, and devloop never pushes changes under
`protected_paths` (default `.github/`): a workflow or a local action pushed to a branch of this
repository would run in CI before any review. Nor does it push a commit whose tree changes
the configuration of the agent CLIs (`workspace.CLI_CONFIG`: `.claude`, `.mcp.json`,
`CLAUDE.local.md`, `.codex`, `.gemini`, `.agents`, `.agent`, `_agents`, `_agent` as the first
component of the path, a link included) against the start its step checked, whatever
`protected_paths` says, the overlay's included. Before the first push, devloop fixes the
candidate SHA and compares its tree against the applicable starting commits. The first push,
the second attempt, and a retry after a transient GitHub error all use the checked SHA. The
second attempt and retry repeat the checks against the same starting commits. The CI waiting
window is recorded for the SHA sent. The checks compare trees at the ends of each range.
Such a change goes to `agent:needs-operator`
and is applied by a person: the notice lists the paths it touches and, when the implementer or
the fixer declared them, the actions of the operator (`operator_step`,
[Operator steps](guide.md#operator-steps), #762). The instruction files (`AGENTS.md`, `CLAUDE.md`, ...,
in any directory) are pushed like any other file and do not belong in `protected_paths`: a PR
that changes them is operator-only, and the turns that judge or fix it read them as the base
has them ([Agent user](#agent-user)).

Agent CLIs and the test command run without GitHub credentials in reach: `GH_TOKEN` and
`GITHUB_TOKEN` are removed, `gh` gets an empty config directory, and git may only use local
repositories (`GIT_ALLOW_PROTOCOL=file`), so neither SSH keys nor HTTPS credentials apply whatever
the config files say; credential helpers, askpass programs, preconfigured authentication headers
and SSH are disabled as further layers. `DEVLOOP_APP_KEY_DIR` points to a directory without keys,
so the GitHub App helpers in the worktree (`devloop.apps`, `scripts/agent-token.py`,
`scripts/supervisor-token.py`) cannot mint a
token: the dispatcher does every GitHub write. For Claude Code, devloop sets `BASH_MAX_TIMEOUT_MS`
to `test_timeout_seconds`, so a command that asks for it can run the full suite, and
`BASH_DEFAULT_TIMEOUT_MS` to `agent_command_timeout_seconds` (default ten minutes, at most
`test_timeout_seconds`), so a command that sets no timeout, such as a wait loop that never ends,
stops on its own instead of holding the turn for an hour. Values the operator set in the
environment are kept. `PYTHONDONTWRITEBYTECODE=1` is always set, whatever the operator's value
(#660): the tests a turn or the dispatcher runs write no Python bytecode (see [Generated files in
the commits](#generated-files-in-the-commits)). This prevents accidental use of the operator's credentials, not
deliberate access: code running as the same system user can still read files. The isolation
comes from the [agent user](#agent-user), which cannot read the keys at all.

### The limit of the GitHub API

GitHub limits the calls of each installation of an app, and of a user's login (#1159,
`devloop/apilimit.py`). devloop tells three refusals apart in what `gh` reports
(`github.api_limit`):

- the **primary** limit: GitHub's `API rate limit exceeded` (REST) or `already exceeded`
  (GraphQL), its type `RATE_LIMITED`, or a 429 that names no other limit;
- the **secondary** limit, when GitHub names it: `secondary rate limit`, or the older `abuse
  detection mechanism`;
- the refusal of a **permission**: a 403 that names no limit. It opens no wait, and fails as
  before (`permission` in `devloop watch`, a failed tick in `devloop run`).

A refusal for a limit opens an episode for the identity of the client (the slug of its app, or
`gh-login` for the ambient login: each installation has its own limit), recorded in
`<state_dir>/api-limit.json` under the lock `api-limit.lock`, as the quota is. Until the end of
its wait no `gh` of that identity starts, in `devloop run`, in its reader of the events and in
`devloop watch` of the project alike, reads and writes: a call that does not start fails at
once, with nothing written (`GitHubRateLimited`, never an uncertain outcome), and a read whose
caller goes on without it (a log of the CI) is missing as when GitHub cannot give it. The end of
the wait:

- is the one GitHub declares, never shortened: the `Retry-After` of the answer, or its
  `X-RateLimit-Reset` when its `X-RateLimit-Remaining` is 0, or, for a primary limit without
  them, the latest reset of the resources that `GET /rate_limit` reports exhausted (that read
  counts in no limit). Each `gh api` of a client with the wait runs with `--include`: devloop
  reads the headers of the answer that refused the call, and takes them out of the output
  before its callers parse it. The porcelain commands of `gh` (`gh pr list`, `gh issue view`,
  …) cannot print them, so devloop no longer uses them: the reads that were porcelain (the open
  PRs and issues every round starts with, an issue with its comments, a PR, the labels) are
  GraphQL or REST queries of `gh api` with the same fields, and the merge and the labels are
  written with REST. `gh run view` cannot print them either, so the logs of GitHub Actions are
  read with `gh api` too: the failed jobs (`GET .../actions/jobs/<id>`, or the jobs of the latest
  attempt of the run) and the REST log of each (`GET .../actions/jobs/<id>/logs`), of which
  devloop keeps the failed steps, each line after its job and step as `gh run view
  --log-failed` printed it; the whole log of a job is its REST log;
- without one, pauses of 60, 300 and then 1800 seconds, the 1800 again at each further refusal,
  until a call succeeds.

The first call after the wait tries again: a refusal extends the same episode (`extended`), a
success ends it, and records when (`resumed_at`); the next refusal opens a new episode, from the
first pause. A refusal that arrives while the wait runs (a call sent before it began) leaves the
wait as it is, or makes it longer when GitHub declares a later end (`lengthened`), without
reading `GET /rate_limit`. A read repeated after a transient error asks for the wait again
after its pause: one opened meanwhile, by another client, stops it unsent. `run.log` (stderr
for `devloop watch`) has one notice of the limit for each episode and identity (#1263): the
opening, `refused by the <kind> limit of the GitHub API; no call of <identity> until the end of
the wait, opened: …`, with the call, the kind, the end expected and whether GitHub declared it.
Each extension and lengthening of the same episode is a line of diagnostics, not a notice and
with no other message to the operator: `diagnostics of the episode, no notice: refused again by
the <kind> limit of the GitHub API, wait extended: …` (or `lengthened`), with the new end. The
end of the episode is recorded once too (`calls resumed after …`). Each line is written by the
client that made the change; never the token nor the paths of the host. A refusal for a limit is not a transient error: the read is not
repeated after the pauses of the transient errors. The wait does not count as a failure: `devloop
run` starts its next tick at its end, without counting a failed tick, and `devloop watch` its
next round, without counting a failed round and without moving its state past the latest
complete round ([guide](guide.md#continuous-loop)). An implementation whose turn ended when the
limit stops its publication is not escalated: its commit, and the records of its turn refused
by the limit, are kept, and the first tick after the wait publishes them, without a new turn
(#1262, [guide](guide.md#transient-errors-of-the-push)). The wait in `devloop watch` is always the one
of the `state_dir` of the project, the same as the loop's: `--state` moves only its cursor, the
state of its rounds. A file that cannot be read holds nothing; one that cannot
be written is logged, and the refusal fails as a call without the wait.

Two projects of the same installation (a [shared set](#identities-of-a-project) of apps) share
the limit of GitHub, not the wait: each keeps it in its own `state_dir`. The second project
learns of a limit the first already met from a call of its own, sent and refused, then waits
for the same end GitHub declares, with its own episode, its own lines in its `run.log`, and its
own end at its first call after the wait; its checkpoints and the cursor of its `devloop watch`
stay its own. With N projects on an installation whose calls follow one another, as in the
simulation of #1246 (`tests/test_devloop_api_limit_projects.py`), each limit costs N refused
calls, one per project. That is not a bound: the wait is read before a call and written only
after its answer, so the calls a process has already sent when another one meets the limit
are sent and refused too, in the same project or in another one; a wait that GitHub extends
costs more calls again. No coordination between the projects of an installation is
implemented (#1158).

### The checkpoints of the paginated reads

A paginated REST read of a client with the wait of the [limit of the GitHub
API](#the-limit-of-the-github-api) (#1161, `devloop/apipages.py`: the reads that were a `gh api
--paginate`, such as the comments since a time, the open issues, the events and the timeline of
an issue, the check runs of a commit, the jobs of a run) is read one page at a time: devloop
asks for each page itself, following the `Link: <…>; rel="next"` of the previous answer, each
page a call with the wait, the repetitions of the transient errors and the record of the limits
of any call. After each page that has a next one, it records a checkpoint of the logical read in
`<state_dir>/api-pages/<sha256>.json`, under the lock `api-pages.lock`: the output of the pages
read, in their order, and the address of the next page. A logical read is the project (its
`state_dir`), the repository, the identity of the client (the slug of its app, or `gh-login`)
and the query (the arguments of its `gh api`): another identity, another query, another
repository or another project starts from the first page, with its own file. Nothing is shared
between projects, and each reads with the credentials already configured for it.

The paginated GraphQL reads of the same client have the same checkpoints, in the same files
(#1218): the lists (the open issues, those with a label, the open, merged and branch PRs, the PRs
of a search), the comments of an issue or a PR (`issue`), and the timelines of an issue, read
forwards with `$after` (its text, label events and comments, `issue_history`) or backwards with
`$before` (the additions of its "blocked by", `issue_dependencies`). Their next page is the
variables of its pagination (`[["after", "<cursor>"]]`, `[["before", "<cursor>"]]`, with the
`$first` of a list), and their query is the `gh api graphql` of the first page, with the most
nodes a list reads (`limit=<N>`): the same list with another limit is another logical read. The
read resumed asks for the next page in the same direction, with the cursor GitHub gave, and
puts the pages together as an uninterrupted read does: every node once, in the order of the
pages, the oldest page (the last read) first for a timeline read backwards, so the events of the
same second keep the order of the timeline; the stop of each read is as before (the most nodes of a list, the
last page, the 100 pages of `issue_history`, the "blocked by" of every open or dropped block
found), as are its completeness (`complete` of `issue_history`) and which page gives the text
(the last for `issue_history`, the first for `issue` and `issue_dependencies`). The pages read
before the interruption are those of when they were read, at most two hours earlier, as for REST.
`run.log` names them `gh api graphql (<read>)`, such as `gh api graphql (timeline of #7):
resumed from page 2, …`.

- **The result is confirmed only complete.** A read stopped on a page (a limit, a transient
  error, a timeout, no time left, a restart of `devloop run` or of `devloop watch`) fails as a
  call that fails, with no partial result; the read that reaches its last page returns every
  page, in the order GitHub gave them, and removes its checkpoint.
- **Resumption.** The same logical read asked again (the next tick, the next round of `devloop
  watch` with the same cursor, another process of the project with the same identity) starts
  from the page after the last one recorded: no page is read twice, none is skipped. `run.log`
  (stderr for `devloop watch`) records `gh api <endpoint>: resumed from page <N>, after the <N-1>
  pages of the checkpoint of <identity>`. The pages GitHub numbers by offset can still move
  between two pages, as without an interruption.
- **Expiry.** A checkpoint is resumed for two hours after its last page (`MAX_AGE`, more than
  the wait of a limit, which ends at the reset of the hour at the latest, and than the longest
  pause of devloop): an older one is dropped, and the read starts from the first page. The
  stale files, and those that cannot be read, are removed when a read records a checkpoint.
- **Answers that would come again.** A page refused with an answer that is neither a limit nor
  a transient error (the object no longer exists, a query refused) fails the read and drops its
  checkpoint: the next attempt starts from the first page.
- **Diagnosis.** A checkpoint that cannot be read or written is logged (`the checkpoint of the
  paginated read could not be recorded`, or `could not be read` for one whose pages or next
  page cannot be parsed again, which is dropped) and the read goes on, from the first page or
  without a checkpoint. Removing `<state_dir>/api-pages/` with the loop stopped only makes the
  reads stopped meanwhile start from their first page. A client without the wait (a `GitHub`
  built without `limit`) leaves the pagination to `gh api --paginate`, as before, and reads the
  GraphQL pages without a checkpoint.

The guarantee is about the results of the paginated reads, not about what is done with them:
the deliveries of `devloop watch` (stdout, `--exec`: the state saved before the lines are
delivered, a line lost rather than repeated) and of the [stream of the
events](#the-stream-of-the-events) keep their own guarantees, and a checkpoint never moves the
cursor of `devloop watch` nor stands for it ([guide](guide.md#waking-the-supervising-agent)).
A read that the next tick or round asks with another query (another `since`) is another logical
read, from its first page.

**In the rounds of `devloop watch` and in the ticks (#1219).** A round or a tick stopped in the
middle of a paginated read asks the same reads again at the next attempt, so the stopped one
resumes from its checkpoint:

- **The rounds of `devloop watch`** and of the reader of `devloop run` read the comments since
  the `since` of their state, which only a complete round moves: the next round, of the same
  process or of a new one with the same state file, asks the same read. A baseline (the first
  round, without a state) stopped so keeps its `since` for the next attempt, of the same
  process or of a new one with the same state file, while younger than the two hours of a
  checkpoint: in `<state file>.baseline`, next to the state file, written before its reads and
  removed once the baseline is saved. A round confirms only complete: the lines of a round stopped are reported by the
  first complete round after it, each once, and none before it.
- **The ticks of the dispatcher** read the conversation of each PR and issue with the same
  query each time, and the updates since the previous complete read (the choices of the agents,
  the reminders of the escalations) with a `since` that only that read moves: a tick stopped
  decides nothing on the read stopped, and the next one, or the first after a restart with the same
  `state_dir`, starts from the page that was missing. For the updates of the choices the
  `since` of the read is kept in `<state_dir>/agent-choice-resume.json`, with the time of the
  tick that started it, written before its first page and removed once the read completes, so
  that a process that ends in the middle of the pages, for a limit or for any other reason (a
  stop, a crash), leaves it too: the first tick of a new process asks it besides the
  reads at the start of the process (those of every open issue, as before), for at most the two
  hours of a checkpoint. The commands of a thread are applied in
  its order, as without an interruption: a `/devloop hold` read before the limit is applied
  once after it, with the id of its comment in the record, unless a later command of the same
  thread (a `/devloop release`) comes after it.
- **The labels before the merge** are still read again just before the merge call, with a read
  that has no pages and no checkpoint (#519, [guide](guide.md#holding-a-merge)): the pages of
  a resumed read never stand for it.

To tell a resumed read in `run.log` (stderr for `devloop watch`): the line `resumed from page
<N>` of the read, after the line of the limit that stopped it (`refused by the <kind> limit of
the GitHub API`) and, for `devloop watch`, `round stopped by the <kind> limit`. A checkpoint
left by a read no tick or round asks again (a read stopped more than two hours before the next
attempt, a baseline started again with another state file) is never resumed, and goes as a stale one,
after two hours.

### The reads reused within a tick

A tick reads GitHub to plan, from the transition of the labels to the snapshot, the choices of
the agents and the reminders of the operator's waits; within those reads the same list or
thread was read more than once (the issues with `agent:ready` by the choices and by the
snapshot, the thread of a PR by the snapshot and by the choice of its reviewers, the labels of
the repository). Since #1162 (part 3 of #1159, `devloop/tickreads.py`) those reads reuse, within
one tick, the first read with the same arguments:

- **What is reused.** The open PRs, the numbers of the open issues, the issues with a label, the
  labels of the repository, and, of an issue or a PR, its comments, its native reviews and its
  label events. Each later read gets a copy of what the first one gave; a read that failed is
  not kept.
- **Invalidation.** Any write of the tick through the dispatcher's client, or the ledger's when
  it is the same (a comment, an edit, a label, a "blocked by", any call that is not a read of
  the ports), drops everything kept, before it is sent and again after it, whatever its outcome:
  the next read asks GitHub. So does a write of an action running in another thread
  ([continuous mode](guide.md#continuous-mode)) through the same client; a read crossed by one
  is not kept.
- **What is always read again.** Every other read (an issue and its history, the state and the
  head of a PR, the checks, the "blocked by", the events of a label) goes to GitHub each time.
  The reads end before the tick runs or starts an action: the actions read GitHub themselves,
  so the reads again before a merge, a promotion or a start, and those of the checks of trust
  and authorization of the actions (the history of the issue at the start, the reviews and the
  labels before the merge, #519), never come from the reads of the tick. The actions running in
  other threads read GitHub themselves while a tick reads.
- **The commands applied within the tick.** Where the tick checks who wrote a command and
  applies it, the choice of the implementer and of the reviewers of an issue, that of the
  reviewers and of the implementer of a PR, and the runtime defaults on `[report] issue`
  (`tickreads.reads_fresh`), the thread, its comments included, is read from GitHub again: a
  command deleted or edited after the reads that planned is never applied or recorded from
  them. That read takes the place of the one kept, for the reads after it.
- **Scope.** The reads are kept in memory, for the reads of one tick of one project, with the
  client and the credentials already configured for it: nothing is shared between projects,
  identities or ticks, nor written to the `state_dir`. `devloop status` reads as before.

The calls saved are counted in the tests on a simulated tick (`tests/test_devloop_tick_reads.py`):
none of those reads reaches GitHub twice while no write changes it, besides the reads again
where a command is applied, which reach GitHub as they did without the reuse.

### Clone and fetch of the managed repository

The managed repository may be private (#716). Every fetch of the dispatcher (the base branch
before a worktree, a review, a sync or a conclave, with the PR branch when it is needed) goes,
when `[apps]` has the dispatcher's app, to `https://github.com/<repo>.git` with a token of that
app limited to `contents: read`, a permission its manifest
(`ops/github/apps/dispatcher.json`) already has; the remote branches it updates are those of
`origin`, as before. It is the one path, for a public repository too: a repository that becomes
private breaks nothing. The defences are those of the push, in the same environment
(`workspace.app_auth_env`): the token only in the environment of that one command, never in
`.git/config`, on the command line or in the log; credential helpers reset, askpass programs and
SSH off, only the HTTPS transport; a URL that an `insteadOf` or `pushInsteadOf` rule would
rewrite is refused. A token that cannot be minted fails the fetch as a fetch that fails, with
a message that says so (`git fetch: no token of the dispatcher app …`); a token GitHub refuses
fails it with git's message. Without the dispatcher's app, the fetches use `origin` with the
ambient credentials, as before. `tick --dry-run` does not fetch, so it mints no token. The
agents are not concerned: their worktrees come from the dispatcher's clone and they stay
without network credentials.

`devloop clone DEST` makes the first clone of the managed repository the same way, with the
same token and defences: `DEST` absent or empty, `origin` at `https://github.com/<repo>.git`,
no token in its config. Since the clone may come before the checkout and the project file, it
reads only the overlay given with `--local-config` (`repo`, `[apps.dispatcher]` and `[apps]
key_dir`; `$DEVLOOP_APP_KEY_DIR` prevails), and stops without the dispatcher's app or its
key. `setup-devloop.sh` uses it for a repository that GitHub does not give without credentials
(#718), once the overlay and the key are there; the clones of the installation's source
(`SOURCE_REPO`), which is public, are not concerned
([Un repository privato](../../ops/README.md#un-repository-privato)).

`devloop fetch` makes, from the checkout of the managed repository and with the configuration of
the project, the fetch of the base branch as the loop makes it, with the same token and
defences; `devloop fetch --check` writes nothing: a `git ls-remote --exit-code` of the base
branch, with the same token, which fails when the branch is not there. Both stop without the
dispatcher's app or its key, and print no token. `check-host.sh` runs them, as devloop's user,
for a private repository (#718): the first, or the second with `--read-only`.

#### The clone of a role

The supervisor works in a clone of the managed repository (`SUPERVISOR_CLONE` of
`ops/params.env`), where `ops/host/start-role.sh` starts its session; the coordinator, and its
clone (`COORDINATOR_CLONE`), are retired (ADR 0013, step 5, #966). A public repository is
cloned without credentials, as before. A private one
(#717) is read with the role's own app, limited to `contents: read`: `ops/host/setup-supervisor.sh`,
when `https://github.com/<repo>.git` does not read without
credentials, clone it, or fetch it when the clone is already there, as the role's system user,
with

```bash
DEVLOOP_APP_KEY_DIR=<role key_dir> python3 scripts/supervisor-token.py --state-dir <STATE_DIR> \
    --perm contents=read -- python3 scripts/role-git.py fetch <clone>
```

(`clone <clone>` for the first clone), from the clone
of the token script (the clone of the source with `SOURCE_REPO`, else the role's clone itself).
`scripts/role-git.py` takes the repository from `GH_REPO` and the token from `GH_TOKEN`, as the
token script sets them, and passes it to `git` with the defences of the fetches of devloop
(`workspace.app_auth_env`, above): only in the environment of that one command, never in the
clone's config; `fetch` updates the remote branches of `origin`. `ops/host/check-host.sh`
verifies that each role's clone updates, as the role's user and without writing in the clone:
for a public repository, `git ls-remote origin` from the clone, with its own config (its origin,
its URL rewrites), the path of a plain `git fetch`; for a private repository, `role-git.py
check`, which reads the repository with the token (`git ls-remote`); not with
`--no-apps` nor `--read-only`. A role session can update its clone the same way.

**When the permission is needed.** `contents: read` to the role apps is needed only for a private
managed repository. For a public one, devloop's included, it is not: the clones read without
credentials. A set of apps used only for public repositories may lack it; a set that serves a
private repository must have it. The manifest is one, the same for every set, and declares it
(`ops/github/apps/supervisor.json`; the coordinator's is retired with the role, #966). The token
script grants it only with an
explicit `--perm contents=read`, never by default and never to write. With a shared set it holds
on every repository of the set, read only; on a public repository the roles already read the
code.

Without the role's key, or without `scripts/role-git.py` in the clone of the token script (with no
`SOURCE_REPO` the script is in the role's clone itself, which a private repository cannot give
before it exists; with `SOURCE_REPO`, a tag `SOURCE_REF` older than #717), the setup says so among
the steps to do and is run again afterwards.

### Host details in the published texts

The repository is public (#583): what devloop publishes names the parameters of
`ops/params.env`, not the paths of the host. At the start devloop gives `Identities` a redactor
(`devloop/redact.py`), and every client it hands out passes the text of its writes (`comment`,
`edit_comment`, `submit_review`, `create_pr` with its title, the alerts) through it, before the
[publication outbox](protocol.md#publication-outbox), which so records and reconciles the very
body published. It covers every visible text: the output of the tests in a `host_tests` or
`tests_failed` escalation, the summary of a record, the agents' texts.

| On the host | In the published text |
|---|---|
| the `state_dir`, worktrees included | `$STATE_DIR`, e.g. `$STATE_DIR/worktrees/issue-570` |
| the key_dirs | `$DEVLOOP_KEY_DIR`, `$SUPERVISOR_KEY_DIR` |
| the homes of the roles' users | `$DEVLOOP_HOME`, `$AGENT_HOME`, `$SUPERVISOR_HOME` |
| the other directories and files of ops | `$COORDINATION_DIR`, `$SUDOERS_FILE`, `$SYSTEMD_DIR`, ... |
| a role's user, standing alone | `<DEVLOOP_USER>`, `<AGENT_USER>`, ... |
| the name of the service, alone or in a path or a unit | `$SERVICE_NAME`, e.g. `$SYSTEMD_DIR/$SERVICE_NAME.service` |
| the unit of a turn, `devloop-turn-<project>-<id>`, alone or in a path | `<unità del turno>`, e.g. `<unità del turno>.service` |
| the project in the other units of a project (watchdog, sentinel, role boot, role restart, maintenance, mailbox prune, failure notices) | `$PROJECT`, e.g. `devloop-role-watchdog@$PROJECT.timer` |
| a key file, `<slug>.<date>.private-key.pem` | the role of its app: `<chiave dell'app implementer>` |
| in the CI logs of the `ci` finding, the workspace of the runner, `<work>/<name>/<name>` (also `/__w/<name>/<name>` and `D:\a\<name>\<name>`, [The CI finding](#the-ci-finding), #1199) | `$GITHUB_WORKSPACE`, e.g. `$GITHUB_WORKSPACE/tests/test_x.py` |

- The longest path is replaced first: the `state_dir` lies in devloop's home, and becomes
  `$STATE_DIR`, never `$DEVLOOP_HOME/...`. A path ends where a name does (`/home/devloop` does
  not match `/home/devloop-agent`), and a path with fewer than two names (`/`, `/srv`) is never
  replaced. `$HOME` alone is never used: a traceback holds the homes of several users.
- A user is replaced only standing alone (not inside a name or a path), and never when it is a
  documented default (`devloop`, `devloop-agent`, `supervisor`, `coordinator`,
  `role-watchdog`), a common word of devloop's own texts, a name shorter than three characters, or one of `trusted_users`
  or of `operator_mentions` (#593: a mention stays a mention), or the owner or the name of the
  managed repository (`repo`, #939: with `PROJECT=foo` the user `devloop-foo` of the repository
  `devloop-foo` stays, alone, in `OWNER/NAME#N` and in a URL, while its home still becomes
  `$DEVLOOP_HOME`). The
  name of the service follows the same conditions (its default `devloop` stays), but is replaced
  inside a path or the name of a unit too.
- The units need no map (#929): their names follow the schema of ops. The name of a turn's unit
  ([Turn units](#turn-units)), which holds the project and the id of the turn, becomes
  `<unità del turno>` wherever it stands, its suffix kept (an output of `systemd-run` that
  refuses it, the `/tmp` of the turn, its cgroup). The units of the templates of `ops/host/`
  with the project as their instance, but the service's, keep the template and name the
  project `$PROJECT`, alone or in a path (`$SYSTEMD_DIR/devloop-role-boot@$PROJECT.service.d`);
  a template without an instance (`devloop-role-watchdog@.timer`) and the instance `_default` of
  an installation without `PROJECT` stay, as the default name of the service does.
- The markers `devloop:<kind>:v1` that end a body are JSON in Base64, which anyone decodes
  (#620): a name never matches inside their Base64, but the free texts of their records pass
  through the same substitutions, whatever they hold, spaces or not, and the marker is encoded
  again. They are the reasons (`notice`, `hold`, `supervision`, `recheck`, `pin`,
  the closures of a `finding`), the summary, notes, checks and finding texts of a `review`, the
  notes, requests, `summary` (#874), `merge_risk` and `title` (#880) of a `fix`, the reasons of an acceptance map, the `host_step`, the
  `operator_step` and the reasons of the skipped models of `pr`, `fix`, `sync` and `review`, the gaps, split and trust policy
  reason of a `preflight` and of the decisions of a `supervision`, the error, last command,
  denied command, test command and reason of a `ledger` record (in the sections of a register
  too), and the vote reasons, the reserved fields, the missing reasons and `stale` of a
  `conclave`. Everything else stays as devloop wrote it, since devloop compares it when it reads
  the record back and a value of the host may equal it (a `SERVICE_NAME` called `fix`, an
  `AGENT_USER` called `claude`): heads, hashes, comment ids, classes, keys, steps, agents,
  logins, the receipts with their profiles and arguments, the criteria of a map, the test ids. A
  marker with nothing to replace, of a kind without free texts, or that does not decode, is the
  very same line.
- The proposal of a conclave is bound by its hash, which the votes and the `/devloop vote`
  commands cite. devloop redacts a new proposal before hashing it: the voters' prompts and the
  record carry the very text the hash binds, and the publication leaves it as it is. The limit
  of 4000 characters holds for the text as the proposer gave it, and for the redacted one: a
  proposal beyond it stays a failed contribution, even when the redaction shortens it. A record
  whose proposal, written before, would still change is not published: the write fails, and
  the conclave stops there as for any failed write. Its hashes are never computed again, and
  no approval passes to a text other than the one voted.
- The values come from the map `redactions.json` in the `state_dir`, which
  `ops/host/setup-devloop.sh` writes from the resolved parameters (600, devloop's; it reads no
  key). The runtime values of the dispatcher prevail for its `state_dir` and its key_dir
  (`$DEVLOOP_APP_KEY_DIR`, else `[apps] key_dir`), as given and resolved; its own user and home,
  and the user of `[agent_user] name` with its home, fill what the map lacks. Without the map
  (or with one that is not valid, or a link) devloop says so in its log at the start and
  replaces only those runtime values.
- The texts already published are not rewritten: the rule holds for the new ones, and the
  cleanup of the old ones is the operator's. With the defaults, the names of the users and many
  paths are in the public documentation already: the substitution protects a host with values
  that are not the defaults.

`ops/host/check-host.sh` applies the same rule to its output, unless `--verbose`: an error while
it loads the parameters, before the map exists, stays generic (the detail with `--verbose`). The role
scripts that publish on their own refuse a text that still holds a path of the host
([The supervisor app](#the-supervisor-app), [The coordinator app](#the-coordinator-app)).

### Identities of a project

The identities and the trust of a project are the operator's, in the
[local overlay](guide.md#local-config-as-an-overlay) of its `state_dir` (ADR 0006, R6): `repo`,
the managed repository; `trusted_users`; `[apps]`, its set of GitHub Apps with `key_dir`.
The installation's `config.toml` has none of them, and without `repo` or `trusted_users` in the
overlay devloop stops at startup, naming the overlay. The
[project file](#project-file) cannot hold them either. `Identities`, every token devloop mints
and `python3 -m devloop apps` act on that `repo`, with the keys of that `key_dir`.

A project's set of apps comes in one of two modes, chosen per project by whoever installs it
(ADR 0006, D3 and its clarification of 2026-11-23, #570):

- **A set per repository**, the default of the guides: the operator creates the set from the
  manifests of `ops/github/apps/` with an `APP_PREFIX` of its own and installs it on that
  repository only (*Only select repositories*).
- **A shared set**: the same set of apps installed on several repositories, allowed only between
  repositories of the **same owner** served by the **same host**. Another owner, or another
  host, needs a set of its own. The project uses the set's `APP_PREFIX` and slugs, whatever its
  repository is called; the set's existing apps are not created again, only installed on the new
  repository too.

Either way, the keys of the project's apps go in a `key_dir` of that project, readable only by
that project's system user (mode `700`, keys `600`), and devloop mints every installation token
for the project's repository only, so a shared app gives devloop no more access than an app per
repository. devloop's own repository, the source of the installation of the other projects,
keeps a set of its own, never shared with the projects it serves; for the other repositories of
an operator, a set shared between them is a reasonable choice.

The limits of a shared set, to weigh before choosing it:

- **The key is valid on every repository of the installation.** The same private key is in the
  `key_dir` of each project that uses the set, and in the supervisor's and the coordinator's for
  their apps. Whoever reads it in one project, through a flaw of the host or of devloop or with
  root access, mints tokens for every repository the app is installed on: devloop limits its
  tokens to the project's repository, the key has no such limit.
- **The permissions are the same everywhere.** An app has one set of permissions: a repository
  cannot get less than another one needs from the same app.
- **A shared rate limit.** GitHub counts the hourly request limit per installation: the
  repositories served by the same installation spend the same budget, and with many active
  projects the watch and the ticks can come near the limit.
- **Rotation and revocation together.** A compromised key is revoked for every repository of the
  set: every project stops until the new key is in each `key_dir`.
- **An installation widened with a click.** Adding a repository to the installation gives the app
  its permissions there at once, and a mistake in the selection of repositories holds for every
  project of the set.
- **Less distinct records.** On GitHub the actions of every project carry the same login
  (`<slug>[bot]`): which installation of devloop an action comes from is told by its repository.
- **Never across hosts.** A copy of the key on another host multiplies the places it can leak
  from; "one repository, one host" holds too.

The merger app is created and installed only for a repository where devloop merges (`[merge]
mode` `"strict"` or `"auto"`); with a shared set, choose per app which repositories to install
it on. With it configured and the mode `"off"`, `devloop apps` says so, with or without
`[roles.coordinator]`, whose reserved merge is removed (#964). Creating and
installing the apps stay operator actions, since they are credentials.

#### Rename of the repository

`repo_aliases` (empty by default, #540, [ADR 0007](../adr/0007-da-ssdlc-a-devloop.md)) lists
the names `owner/name` the repository had before a rename on GitHub, a trust key of the
operator in the overlay, like `repo`: never in the project file, and a change is recorded in
the journal with the other trust keys. A name appears once and is never `repo` itself. For a
project never renamed it stays empty. With it:

- a link to a comment under a former name counts as one under `repo` wherever devloop checks
  the link of a decision of the operator (the ADR blocks of a [delegated
  merge](guide.md#delegated-merge)), only when the dispatcher finds that comment by id among
  the comments of its issue **in `repo`**, with the API, and its author is in `trusted_users`.
  No date limit is needed: a comment of another repository that took the old name is not in
  `repo` (the read gives a 404, or no such id), and the link is refused. Without
  `repo_aliases` the old name is another repository, and the link is refused;
- the records of the journal (turns, stories, attempts) and the dispatcher's `story` markers
  written under a former name are the repository's: they read as written under `repo`, and
  the journal is never rewritten;
- a native "blocked by" dependency on an issue named under a former name is an issue of the
  repository.

The steps on the host are in
[ops/host/migrate.md](../../ops/host/migrate.md#rinomina-del-repository-in-devloop-adr-0007-r3-540).

**`devloop token`.** An interactive session publishes with an agent's app of the project:

```bash
scripts/devloop-pinned [--state-dir DIR] token <actor> [--perm NAME=LEVEL ...] -- <command> [args...]
python3 scripts/agent-token.py [--state-dir DIR] <actor> [--perm NAME=LEVEL ...] -- <command> [args...]
```

It runs from the pinned copy, with the configuration of the project of that `state_dir` (the
installation's `config.toml`, the project file and the overlay, as the [launcher](guide.md#launcher)
passes them), never with the `config.toml` beside a checkout: `repo` and `[apps.<actor>]` come
from the overlay, and only the actor's key is read, from `$DEVLOOP_APP_KEY_DIR` or the project's
`key_dir`. `scripts/agent-token.py` is a thin wrapper: it runs `scripts/devloop-pinned
--state-dir <DIR> token ...`, with `DIR` by default `.devloop` of the main checkout of its
clone (found through git's common directory, also from a linked worktree), and imports nothing
from the clone. Like the launcher, it stops when that directory is missing and the clone still
has the `state_dir` of before #563, `.ssdlc/devloop`. Run either from the checkout of the managed repository or one of its
worktrees; the command runs in the current directory, and everything after `--` is the
command's. The actors are `claude`, `codex` and `agy`: the dispatcher's, the merger's and the
implementer's apps are reserved to devloop, and the supervisor's is not exposed (it uses
`scripts/supervisor-token.py`, see [The supervisor app](#the-supervisor-app)); the actor and the
permissions are checked before any file is read. Without `--perm` the token gets
`issues=write` and `pull_requests=write`; only `issues` and `pull_requests` (read or write) and
`contents`, `metadata`, `checks`, `statuses` and `actions` (read) may be asked for, so a session
never pushes nor merges. The token reaches the command through `GH_TOKEN` only, beside none of
the caller's `GH_TOKEN`, `GITHUB_TOKEN` and `GH_ENTERPRISE_TOKEN`, and is never printed. The
command's exit code is `devloop token`'s. A pinned copy older than R6 has no `token`: the
wrapper works once the copy of R6 is pinned.

### Agent user

With `[agent_user] name` set (#415), the dispatcher starts every agent CLI, its `--version`
included, and the test command as that system user, so that they cannot read the private keys
of the apps, `state_dir` nor the local overlay. Without it they run as the dispatcher's user, as
before, and devloop warns at each start of `tick` and `run` (not `tick --dry-run`): a line in
the log each time and a comment on `[run].alert_issue` once (`agent-user-alerted` in
`state_dir`, removed when an agent user is set, so that a later return to none is reported
again), without stopping (#490). The operator chose the mechanism on #415: one dedicated user for every agent (their CLI
logins are not isolated from each other); a container would be an alternative. The installation
is in the [guide](guide.md#agent-user) and in the [ops guide](../../ops/README.md).

- **Start.** `sudo -n -E -u <name> -- <argv>`: `-n` fails at once without a sudo rule, `-E`
  keeps the isolated environment above, which needs the `SETENV` tag. The environment gets the
  agent user's `HOME`, `USER` and `LOGNAME`, where its CLIs keep their logins. The worktrees
  belong to the dispatcher's user, and git refuses a repository of another user ("dubious
  ownership"): each turn and each test run gets, in git's command scope (`GIT_CONFIG_COUNT`,
  `GIT_CONFIG_KEY_n`, `GIT_CONFIG_VALUE_n`, after the entries above), `safe.directory` for its
  own worktree only, as given and as resolved, never `*` (#500). In a linked worktree git checks
  the ownership of the worktree alone, so the main checkout is not trusted, and nothing is
  written in the agent user's home. The test
  command runs as `/usr/bin/bash -c <test_cmd>` and the CLIs are found on the `secure_path` of
  the sudoers rule.
- **Stop.** A timeout or a stall `abort` kills the process group of the turn or of the tests as
  the agent user (`sudo -u <name> /usr/bin/kill -KILL -- -<pgid>`), then as the dispatcher's
  user, which may signal only its own processes. The sudoers rule sets `!use_pty`, so that the
  command stays in the process group devloop started and the stall check sees its processes.
  A process that leaves the group (its own session) is not reached: with `[agent_user]
  turn_helper` the turns and the test command run in [turn units](#turn-units) instead, whose
  whole cgroup is stopped.
- **Files outside the worktree.** What a turn reads or writes besides its worktree is in
  `<state_dir>/agent-shared`, which the agent user enters but cannot write: the empty `gh` config
  (`gh-config`), the schema of each turn (`schemas/`, which it cannot write either; codex and agy
  read it from a path), the final message of codex (`last.json` in a new directory of the turn
  in `turns/`), the private temporary directories of the tests (a new directory in `tmp/`, with
  [parallel actions](#parallel-actions)). The agent user writes only in those new directories,
  which inherit a default ACL; `turns/` and `tmp/` themselves are read-only for it, so it cannot
  replace what devloop creates there. devloop opens every component of these paths from
  `state_dir` without following a link (`O_NOFOLLOW`), creates the schema exclusively
  (`O_EXCL`), reads the final message back only from a regular file with a single link (a link,
  a hard link or a FIFO fails the turn), copies it to the turn's log and parses that copy, and
  removes the schema and the directory after the turn. Without an agent user nothing changes:
  the `gh` config stays in `<state_dir>/agent-gh-config`, the final message of codex in `logs/`,
  the schema in `devloop/schemas/` and the temporary directories in the system's.
- **Git metadata.** The git commands devloop runs in a worktree (status, add, commit, merge,
  push, …) get `GIT_DIR`, `GIT_COMMON_DIR` and `GIT_WORK_TREE` from the repository: the entry of
  `.git/worktrees` whose `gitdir` names the worktree, never the worktree's own `.git` file, which
  the agent can rewrite. A `commondir` of that entry leading elsewhere than the repository's
  `.git` stops the command (git would read the refs there). Every such command runs with
  `core.hooksPath=/dev/null` and `core.fsmonitor=false`: no hook nor fsmonitor program, not even
  the repository's. The agent user cannot write `.git`: `worktrees/` is read-only for it, like
  `turns/`, so a worktree cannot be replaced either.
- **Startup check.** At the start of `tick` and `run` (not `tick --dry-run` nor `status`), a
  probe run as the agent user must find that it can neither read nor enter `key_dir` (or
  `$DEVLOOP_APP_KEY_DIR`) and any entry of `state_dir` but `worktrees` and `agent-shared` (a
  directory it can enter without listing it fails too: a file in it would be in reach by name),
  that it cannot read the keys, the `--local-config` file and `state_dir` (list it), and that it
  can write nothing in the repository's `.git`. It must enter but not write `worktrees`,
  `agent-shared` and its `schemas`, `turns` and `tmp`; it must write a new directory devloop
  makes in `turns` and in `tmp`, and read a schema devloop writes. Git, run as the agent user
  through the same `sudo -n -E` and with the environment of the turns plus the
  `safe.directory` of the worktree, must work (`git status`, without optional locks) in a
  linked worktree of the dispatcher's user that the check makes in a new directory of
  `agent-shared/tmp` and removes: a sudo that drops the environment, or a git that refuses the
  worktree, stops devloop with git's message (#500). That directory is the dispatcher's alone
  (mode `0700`, the mask of its inherited ACL empty) while devloop's own git commands make the
  repository there (`core.fsmonitor=false` and no hook on each, no system or global config),
  and is checked again after `git init`; only then the agent user gets read and search on it,
  never write. The git probe runs only when the probe above finds nothing, so that the agent
  user cannot write `agent-shared/tmp` while the dispatcher's git runs. The agent user must also
  differ from the dispatcher's. Otherwise devloop exits, naming each path, before taking the
  lock. `[agent_user] check = false` skips the probe and logs that it is off: for development
  only. Before the probe, also with `check = false`, devloop checks that the environment
  reaches the agent user (#496): a variable with a random value (`DEVLOOP_ENV_PROBE`), passed
  with the same `sudo -n -E -u <name>` as the turns and printed by `/usr/bin/bash`, must come
  back. sudo-rs, the default `sudo` of Ubuntu, ignores `-E` (`'-E' is ignored`) also with
  `SETENV`, and sudo 1.9 refuses `-E` without it: either way devloop exits before taking the
  lock and says which, with the fix of sudo-rs (`update-alternatives --set sudo
  /usr/bin/sudo.ws`, as root).
- **Configuration of the CLIs in the worktree** (advisory GHSA-3xpr-v9h8-27jh). The CLIs also
  load configuration from the root of their working directory: the hooks and the environment of
  claude's `.claude/settings.json`, the MCP servers of `.mcp.json`, of agy's `.agents/`
  customization root and of its plugins, codex's `.codex/config.toml`. What devloop does about
  it, and where it stops:
  - **Checkout.** Every worktree, the copies of a review, of the preflight, of the conclave and
    of the base included, is created as a sparse checkout (`git sparse-checkout set --no-cone`,
    in the worktree's own configuration: `extensions.worktreeConfig`, which git turns on in the
    repository) that leaves out `.claude`, `.mcp.json`, `CLAUDE.local.md`, `.codex`, `.gemini`,
    `.agents`, `.agent`, `_agents` and `_agent` at the root, whatever their type
    (`workspace.CLI_CONFIG`). The files of the commit are written only after the patterns are
    set, so the checkout never writes these paths. The files stay in the repository and in the
    commits, unchanged: a commit of devloop does not delete them, and the checkout of the
    repository is untouched. Git can still write them in a worktree in a few cases: a conflict
    of a merge on one of them, a patch applied, a reset that leaves an untracked file.
    Devloop requires exactly one shared metadata entry whose `gitdir` points back to the
    worktree's `.git`. It resolves relative pointers from the metadata entry's directory.
    A missing or ambiguous match prevents sealing and devloop's Git commands in that worktree.
  - **Before each start and after each turn.** Just before each start of a CLI (its retry
    included) and after each turn, devloop checks that the worktree's `.git` file is a regular
    file of at most 64 KiB owned by the dispatcher's effective UID. It must contain a valid
    UTF-8 `gitdir: <path>` pointer without NUL bytes. The path as written must exist and lead
    to the worktree's metadata. A missing or altered pointer can cause a CLI to look for the
    project root in a parent directory. Devloop moves an altered file to the evidence directory
    and writes the missing or altered pointer again using Git's creation mode and the applicable
    umask or default ACL. Then it reapplies sparse checkout, including in worktrees created
    before the fix, and moves remaining CLI configuration to a new evidence directory under
    `<state_dir>/logs/cli-config/` without following links. It logs an `ALERT:`.
    To move an entry, devloop opens its permissions as the agent user. Without an agent user,
    it adds owner permissions to dispatcher-owned directories only.
    If an entry cannot be moved, devloop refuses to start the turn or discards its result
    after the turn (`agents.WorktreeConfigRefused`). The entry stays in place for the next
    check. Review, preflight, advisory and conclave copies stay as evidence when the turn
    reports that files could not be moved, including when the turn also failed for another
    reason. The review's refusal is a `configuration` escalation. The checks apply to the
    worktree at the moment they run. With the [turn units](#turn-units) (#742) no process of a
    turn survives it: the check after a turn runs once the unit is proven stopped with an empty
    cgroup, and nothing of the turn writes any more. Without them, isolation from processes that
    survive a turn is outside the scope of these checks.
  - **Before a worktree is replaced or removed.** Before devloop replaces a worktree, and before
    it removes one, including in `cleanup` and `gc`, it tries to collect each of
    these paths found on disk and any altered `.git` it can identify. It moves the entries
    to a new directory under `<state_dir>/logs/cli-config/` and logs an `ALERT:`. If collection
    is incomplete or `.git` identity cannot be established, devloop moves the whole remaining
    directory aside as `<worktree>.kept-<stamp>-<random>` under `<state_dir>/worktrees/`,
    sets its mode to `0700` to clear the group-class ACL permissions, logs its path, and
    runs `git worktree prune`. A link in the worktree's place is removed as a link. For a
    registered worktree, Git may need the trusted pointer restored after evidence collection.
    If Git leaves an unlocked worktree on disk, devloop falls back to removing the directory,
    then prunes the Git registration. It opens restrictive permissions through the agent
    user when needed. Without an agent user, the dispatcher opens its own read-only,
    unreadable and unsearchable directories as needed. Without an agent user, the fallback
    also opens the directory that holds the worktree, if the dispatcher owns it, only when it
    lacks the owner's write bit. It adds only the owner's permission bits and leaves the
    holding directory with those bits set. If the holding directory lacks the owner's search
    permission, the initial `lstat` of the worktree, during evidence collection, fails before
    the fallback: `remove` logs an `ALERT:`, and a replacement fails its step. If it lacks the
    owner's write bit and the evidence collection is incomplete (or the identity of `.git` is
    uncertain), the worktree cannot be moved aside either: it stays in place with what was not
    collected, `remove` logs an `ALERT:`, and a replacement fails its step. The fallback never
    changes the mode of a file. Before changing a mode, it uses `lstat` to check that the entry
    itself is a directory, which excludes symbolic links. Only a process with the dispatcher's
    UID could replace the entry between the check and the mode change. Processes with that UID
    already share the same filesystem privileges. On filesystems that omit directory entry
    types, such as XFS made with `ftype=0` (`ftype=1` is the `mkfs.xfs` default), a subdirectory
    of an unsearchable directory can still make removal fail (with its `ALERT:`) or cause the
    step replacing the worktree to fail.
    Evidence collection reads the files on disk. A removal failure logs an
    `ALERT:` without changing the outcome of the step that used the worktree.
    `cleanup` and `gc` must run as the owner of `<state_dir>/worktrees/`. Both refuse another
    effective UID before modifying state. `cleanup` reports removals, directories moved
    aside, and failures, and lists any `.kept-*` directories already present. It exits non-zero
    if a worktree could not be removed or any retained directories remain. The operator
    inspects and removes those directories by hand. `gc` leaves `<state_dir>/logs/cli-config/`
    in place until the operator removes the evidence.
  - **Commit, push and merge.** The `git add` of devloop leaves these paths out, and a push that
    changes them is refused, whatever `protected_paths` says (`Dispatcher._protected_changes`).
    The check is on the difference of the trees of the commit the push sends and of fixed
    starts, fixed before the first push. For implementation the start is the merge base of the
    candidate with the base branch. For a fix it is the head the fix started from and, if
    applicable, the base commit merged before it. For sync it is the base commit merged. The
    second attempt and retry check and send the same candidate SHA even if HEAD or the base
    branch moves. The generated-file report, including files restored by a sync, reads the
    candidate commit. As for `protected_paths`, a change added and then removed inside the
    range is absent from the endpoint diff. A PR that changes these paths is
    merged by the operator, whatever `operator_only_paths` says (`MergePolicy.operator_only`),
    never by a delegated merge. A sync whose conflicts touch them, a conflict of a file
    with a directory too, goes to the operator without a turn. A conflict name such as
    `.agents~HEAD` counts when Git generated it and the name is absent from both merge sides.
    A tracked path such as `.agents~examples` is an ordinary path in both diffs and conflicts.
  - **What it means for a project.** A project that versions these files can still be served,
    but its agents do not see them on disk, and do not change them: an issue that asks to change
    them is the operator's, and a `[prepare]` step or a test that needs them as data fails in
    the worktrees of devloop. An agent can still read their content from the objects of the
    repository (`git show`): what it reads is text, never configuration a CLI loads.
  - **Instruction files** (#759). The instruction files (`workspace.INSTRUCTION_FILES`: a file
    named `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` or `AGENTS.override.md`, in any directory, the
    name compared without case) are text for the model and stay in the worktree: whether they
    reach a turn depends on the CLI and on `[prompts] instructions` (see the settings of claude
    above). An implementation finds them as the base has them. The turns that judge, fix or
    sync a PR, review, advisory review, conclave, fix and sync, find them as they are in the
    base commit of the branch, the merge base of its head with `origin/<base>`, not as the PR
    changes them: before each start of a CLI devloop writes them there, in the index and on
    disk, and removes the ones the base does not have, those git ignores and those of a
    repository nested in the worktree too, such as one a `[prepare]` step or an earlier turn
    left (`Workspace.base_instructions`). One the base has as a link is written on disk as a
    file with the content its target has in the base, since the PR may change the target; one
    whose link leads out of the base, or nowhere, stays off the disk for the turn. Right after
    the start, whatever its outcome, devloop sets every one of them back as the turn found them
    in the index, the head or the merge in progress of a sync, and takes back the commits the
    agent made that touch them, leaving their changes for its own commit
    (`Workspace.head_instructions`), before the local tests, a commit or a push: no commit of
    the step holds the version of the base. The prompts say that the instructions in force are
    those of the base, and that a change of the PR to them is data of the diff, to judge more
    strictly than any other. A fix or a sync does not change them: a turn that changed, added
    or removed one, an ignored one or one in a nested repository included, is not published,
    and the PR goes to the operator (`instruction_files`), who changes them by hand on the
    branch; a finding or a `/devloop fix` that asks to change them is answered with `blocked`,
    and a sync whose conflicts touch one goes to the operator without a turn
    (`sync_sensitive`).
    devloop pushes changes to them like any other file, and a PR that changes them is
    operator-only, whatever `operator_only_paths` says (`MergePolicy.operator_only`, at any
    depth as level 0): devloop never merges it by itself. They need no entry in
    `protected_paths`, which would keep their change out of the PR, for the operator to apply
    by hand without a diff to read: the operator's merge is enough.
- **Directories of the CLIs** (#517). `~/.claude`, `~/.codex`, `~/.gemini`, `~/.gemini/config`
  and `~/.gemini/antigravity-cli` of the agent user are root's, of its group, mode `1770`: the
  probe above wants each a sticky directory it can write but does not own (problem "finds no
  sticky directory at", "cannot write"), and a placeholder of root for each sealed entry
  (`CLI_SEALED`; in `~/.gemini/config` the `config.json` that enables the plugins of agy, the
  `mcp_config.json` that lists the MCP servers it loads, and `projects`) that does not exist.
  Then, and before every turn of any CLI, devloop lists the
  five directories as the agent user (`AgentUser.cli_state`, `/usr/bin/bash` with the system's
  `find`): each may hold only the entries of `CLI_ALLOWED` less `[agent_user] cli_denied`, with
  their type (`f` a regular file, `d` a directory; a link, `l`, only for an entry of
  `CLI_LINKS`: `~/.gemini/antigravity-cli/cli.log`, which agy makes at each start a link to the
  log of the day, and only when the link leads, with a relative path, to a file right inside
  `log/` next to it, `log/<name>`, and `log/<name>` is a regular file, not a link again that
  could lead out of `log/` (the probe reads it with `k:<entry>`); an absolute path, a `..`,
  another directory, a deeper path or a target that is a link, a directory or missing is
  refused, #525), the sealed entries and
  the directories of the CLIs, these two root's. Anything else stops devloop at startup, or
  refuses the turn before its CLI starts (`agents.CliStateRefused`), with an escalation of class
  `configuration` that names the entry; so does a listing that fails or does not end. The same
  listing reads the root of the home too, with its own lists (`HOME_SEALED` and `HOME_ALLOWED`,
  [turn units](#turn-units), #792). Before the listing, before an agy turn, the entries of
  `CLI_CLEARED` (the memories, knowledge and summaries of agy) are removed, without following links. The turns of agy run one at a time,
  also with [parallel actions](#parallel-actions): a turn waits until the agy turn that runs in
  the same process ends, so that no turn reads what another one writes there meanwhile, and a
  turn cancelled while it waits never starts. The memories of codex (`memories_1.sqlite*`) are
  off instead, and its turns are neither cleared nor serialized: at the start devloop reads
  `~/.codex/config.toml` as the agent user (`AgentUser.codex_config`, at most 1 MiB) and stops
  unless it is TOML that sets `[features] memories = false`, with no
  `[profiles.<name>.features]` that sets `memories` to anything else
  (`agentuser.codex_config_problems`); `ops/host/setup-agent-user.sh` writes the line and
  `ops/host/check-host.sh` checks it too.
- **Transcripts.** The stall check and `devloop follow` read the session transcripts in the agent
  user's home.

### Turn units

With `[agent_user] turn_helper` set (#742, [ADR
0011](../adr/0011-turni-in-unita-systemd-temporanee.md)), every turn of an agent CLI and the
test command (the local tests, the selected modules, their retries and `[prepare] cmd`) run in a
transient service of the system manager, `devloop-turn-<project>-<id>.service`, as the agent
user: no process of a turn outlives it. `--version` and the startup checks stay with `sudo -u`,
as above. The installation is the step of [ops/host/migrate.md, «I turni in unità systemd
temporanee (#742)»](../../ops/host/migrate.md#i-turni-in-unità-systemd-temporanee-742); without
the key everything runs as before.

- **The helper.** `ops/host/turn-unit.sh`, installed by `ops/host/setup-agent-user.sh` as root's
  `TURN_HELPER` with the parameters of the host, is the only one that talks to systemd. devloop
  runs it with `sudo -n` (a sudoers rule for root, without `SETENV`) and closed arguments: `start
  <id> <worktree> [--env NAME=VALUE]... -- <command>`, `stop <id>`, `status <id>` and `sweep`.
  The worktree must be a directory under `<state_dir>/worktrees`; the command one of the three
  CLIs of the agent user's `~/.local/bin` or `/usr/bin/bash`; the variables of the isolated
  environment pass only with the names of `ENV_NAMES` in `devloop/turnunit.py` (the locale,
  `GH_CONFIG_DIR`, the `GIT_*` variables of the isolation and the `GIT_CONFIG_*` of
  `safe.directory`, the Bash limits of Claude Code, `PYTHONDONTWRITEBYTECODE`,
  `DEVLOOP_PREPARE_CACHE`, …), since any user reads the environment of a unit with `systemctl
  show`: it holds no secret. `PATH` (`AGENT_PATH`), `HOME`, `USER` and `LOGNAME` are the
  helper's. The user, the limits and every property below are fixed by the helper, never by the
  arguments.
- **The unit.** `systemd-run --wait --pipe`: stdin, stdout and stderr of the turn pass to the
  dispatcher as before, the exit status is the command's, and arguments are not expanded
  (`--expand-environment=no`). Its properties: `User=` the agent user; `WorkingDirectory=` the
  worktree; `NoNewPrivileges=yes` (`crontab`, `at`, `sudo` and setuid binaries give nothing);
  `PrivatePIDs=yes` with `ProtectProc=invisible` and `ProcSubset=all` (a `/proc` of its own: a
  turn neither sees the processes of another turn nor reaches its `/tmp` or working directory
  through `/proc/<pid>/root` and `/proc/<pid>/cwd`; `/proc/sys` and the other entries of the
  system stay readable, since bwrap, the sandbox of codex, reads `/proc/sys` for its user
  namespace, #810); `PrivateIPC=yes` and a private `/dev/shm`;
  `/tmp` and `/var/tmp` bound from a directory of the turn on disk, `<state_dir>/turn-tmp/<unit>`
  (`turn-tmp` is root's, `0700`; the two directories the agent user's, `0700`), created by the
  helper before the unit and removed after it, whatever its result (D8: what a turn leaves in
  `/tmp` reaches neither the next turn nor the turns in parallel, and it is not memory); the
  same two directories bound again at their real paths, over an empty tmpfs of root (`0755`)
  that covers `turn-tmp` in the unit (#818: bwrap, the sandbox of codex, rebuilds the socket of
  the codex daemon, `/tmp/codex-daemon-<uid>`, from the real path of `/tmp`, and the agent user
  does not traverse `turn-tmp`; the tmpfs holds only the mount points of the turn, no data, and
  the directories of the other turns are not in it);
  `InaccessiblePaths=` for the entries of `workspace.CLI_CONFIG` in every directory above the
  worktree up to `/`, for the entries of `state_dir` but `worktrees`, `agent-shared` and
  `turn-tmp`, and for the dispatcher's `key_dir`, whatever their permissions (only what exists
  when the unit starts); `KillMode=control-group`, `SendSIGKILL=yes`, `TimeoutStopSec=10s`;
  `MemoryHigh=`, `MemoryMax=` and `MemorySwapMax=` from `TURN_MEMORY_HIGH` (40%),
  `TURN_MEMORY_MAX` (50%) and `TURN_SWAP_MAX` (0); `OOMPolicy=stop`; `Slice=devloop-turns.slice`,
  whose `MemoryMax=` (`TURNS_MEMORY_MAX`, 75%) caps all the turns of the host together.
  No dependency on the service of devloop (#895): a stop of the service (`devloop role
  disable|enable|switch`, the maintenance, the pause) sends `SIGTERM` to the dispatcher alone
  (`KillMode=mixed`), which waits for the actions in progress, their turns included, to end.
  It asks systemd for more than `TimeoutStopSec` of the service while those turns are within
  their limits (#978, `EXTEND_TIMEOUT_USEC` with `NotifyAccess=main`): up to the end of the
  longest of those running at the signal, its start plus the `agent_timeout_seconds` it started
  with (`AgentRunner.deadlines`), plus 600 seconds, never beyond; a turn started after the signal
  does not move that bound ([guide](guide.md#continuous-loop)).
  With `PartOf=`, the form of #742, the stop reached the turns at once and their CLI ended
  with 143. The units left by a dispatcher killed are stopped by the sweep below.
- **The end of a turn.** A timeout, a stall `abort` or a cancellation stops the unit through
  the helper (`systemctl stop`): every process of its cgroup is killed, also one that opened a
  session of its own, and the processes of the agent user cannot leave the cgroup of a system
  service. Once the command ended, the helper reads `Result=`, makes sure the cgroup is empty,
  removes the unit and the turn's `/tmp`, and writes one last line on stderr
  (`devloop-turn-unit: unit=… result=… closed=… memory_max=…`, with `oom_limit=…` after an OOM
  kill, below), which devloop takes out of the output.
- **The proof.** After every run, before the check of the files of the worktree, devloop asks
  the helper (`status`) whether the unit is stopped with an empty cgroup, once more after a
  `stop` if not. Without that proof the turn fails with `turnunit.TurnNotClosed`: its result is
  not used, its worktree stays as it is, and the escalation is critical, class `failure`, with
  the name of the unit. It is a condition of the host (constraint 5 of ADR 0001).
- **Memory.** A unit stopped by the kernel's OOM killer (`Result=oom-kill`) fails the turn with
  `agents.TurnMemoryExceeded`, a `tool_failure`: no automatic retry and no fallback model (D4);
  its uncommitted work is kept as for a timeout (#374). The retry is the operator's or the
  supervisor's `/devloop retry`. A test command stopped so fails with the same reason in its
  output. The reason names the limit that made the OOM killer act (#1174): with `Result=oom-kill`
  the line of the helper ends with `oom_limit=`, which the helper takes from the first
  `oom-kill:` line of the kernel's log (`journalctl -k`, since the start of the unit) whose
  `task_memcg` is the unit, by its `oom_memcg`:

  | `oom_limit` | `oom_memcg` | The reason |
  |---|---|---|
  | `turn` | the unit | `stopped: over the memory limit of the turn (TURN_MEMORY_MAX=…)` |
  | `turns` | `devloop-turns.slice` | `stopped by the OOM killer: over the memory limit shared by the turns of the host (TURNS_MEMORY_MAX), not over the one of the turn (TURN_MEMORY_MAX=…)`: the kernel stops the turn with the largest process, which may not be the one that went over it (ADR 0011, 2.2) |
  | `host` | none: `global_oom`, with `constraint=CONSTRAINT_NONE` (#1233) | `stopped by the OOM killer: the memory of the whole host ran out (a global OOM of the kernel), not the memory limit of the turn (TURN_MEMORY_MAX=…) nor the one shared by the turns of the host (TURNS_MEMORY_MAX)`: the kernel stops the process it chooses on the whole host, which may not be the one that used up the memory |
  | `unknown` | none: no line of the unit, another limit (another slice), a global OOM of a part of the memory only (`CONSTRAINT_CPUSET`, `CONSTRAINT_MEMORY_POLICY`), a line without the context of the OOM, a log that cannot be read | `stopped by the OOM killer (Result=oom-kill): which limit made it act … is not established` |

  No outcome comes from the times alone: only the kernel's line whose `task_memcg` is the unit
  counts, so a global OOM of other processes of the host during the turn, while the unit ends
  with `Result=oom-kill`, stays `unknown`. A helper installed before #1174 writes no
  `oom_limit`, and one before #1233 never writes `host`: the reason is the one of `unknown`.
  The kernel's line, with its processes and cgroups, stays in the journal of the host; only the
  word reaches devloop. The count of the OOM kills of the host stays the context of the
  [measures of the tests](#cost-of-the-local-tests) (#847), never the attribution.
- **Processes.** The stall check and the measures of the tests (#761) read the processes of the
  turn from the cgroup of its unit (`/sys/fs/cgroup/devloop.slice/devloop-turns.slice/<unit>`):
  its leader, the PID 1 of the unit, from which every process of the unit descends.
- **Sweep.** At the start of `tick` and `run`, under the dispatcher's lock and before any turn,
  devloop runs the helper's `sweep`: the units of the project left by an earlier run (a
  dispatcher killed, a restart of the host stopped halfway) are stopped and removed, with the
  `/tmp` of the turns without a unit. A helper that cannot run, a list of the units that
  `systemctl list-units` does not give, or a unit it cannot stop, stops devloop with the
  helper's lines.
- **Checks of the host.** `ops/host/check-host.sh` checks systemd 257 or later, the helper and
  the slice as the parameters compose them, `turn-tmp` root's `0700` with no directory of a
  finished turn, and the key in the overlay; without `--read-only` and `--dry-run` it starts
  probe units with the helper: the three CLIs, the sandbox of codex (`codex -c
  sandbox_mode="workspace-write" sandbox`, since codex 0.169 refuses `--full-auto` there, with
  the forms of the versions before 0.169 and their `--full-auto` only as a fallback, runs a write in
  the worktree of the unit, which must succeed, and one in a second probe worktree, which the
  agent user writes outside the sandbox and which must fail: a write outside the worktree that
  succeeds fails the probe), the test command, a
  process detached with `setsid` that must not survive, `/tmp`, `/var/tmp` and `/dev/shm`
  gone with the unit, `crontab` and `at` refused, an allocation over a small fixed probe limit
  that must end in `Result=oom-kill` (`turn-unit.sh oom-probe`, so that the probe does not take
  the memory of the host), and the adversarial probe of `/proc` between two units, which
  proves the isolation only when the probing unit exits with 0, is closed and reports its
  attempts on every process of the other one; the probing unit also tries the `/tmp` of the
  other one at its real path under `turn-tmp` (#818).
- **What the cgroup does not cover** (#792, decisions D6 and D7 of the ADR). What a turn leaves
  written, and what another service starts for the agent user, are closed on the host, by
  `ops/host/setup-agent-user.sh` and checked by `ops/host/check-host.sh`:
  - **the root of the home.** The home is root's, `1770`, so the agent user may create new
    entries there. The files of the shell and of start-up (`AGENT_HOME_SEALED` of `ops/lib.sh`:
    `~/.profile`, `~/.bashrc` and the other files of bash and zsh, `~/.inputrc`,
    `~/.pam_environment`, `~/.gitconfig`, the whole `~/.config` (git, pip, the user manager of
    systemd), `~/.ssh`, `~/.npmrc`, `~/.yarnrc`, `~/.yarnrc.yml`, `~/.pip`,
    `~/.pydistutils.cfg`, `~/.curlrc`, `~/.wgetrc`) are root's and not writable, as the sealed
    entries of the CLIs, with a root placeholder of their type where missing (an empty file or
    directory). Besides them, the directories of the CLIs and `~/.local`, the root of the home
    may hold only the entries of `AGENT_HOME_ALLOWED`, of their type, the agent user's: the state
    of Claude Code (`~/.claude.json` and its temporary files), the caches of the CLIs and of the
    tests (`~/.cache`, `~/.npm`) and the histories of the operator's interactive sessions. A new
    entry goes into the list with a PR, in `AGENT_HOME_ALLOWED` of `ops/lib.sh` and in
    `HOME_ALLOWED` of `devloop/agentuser.py`. `check-host.sh` reports as an error a missing
    placeholder, one not root's (or with something not root's inside), one the agent user can
    write or replace, and an entry not in the lists or of another type; `setup-agent-user.sh`
    seals and creates the placeholders, and reports the other entries with the command to remove
    them. Before each turn devloop lists the root of the home as the agent user, with the
    directories of the CLIs (`AgentUser.cli_state`): an entry not in the lists or of another
    type, a directory of the CLIs or a sealed entry not root's (a file of the shell a turn made
    where its placeholder was missing) refuses the turn before the CLI starts, an escalation
    `configuration` that names it. The caches stay writable from turn to turn;
  - **`cron`, `at` and the linger.** `NoNewPrivileges=yes` of the unit already refuses `crontab`
    and `at`. As a second layer, `setup-agent-user.sh` writes the agent user in
    `/etc/cron.deny` (created if missing) and in `/etc/at.deny` when it exists (without
    `/etc/at.allow` and `/etc/at.deny`, `at` admits root only), and turns its linger off
    (`loginctl disable-linger`: with the linger its user manager of systemd, and its timers,
    would run without a session); it reports, without changing them, a `/etc/cron.allow` or
    `/etc/at.allow` that names it and its jobs in the queues. `check-host.sh` reports as an error
    an agent user that may use `cron` or `at` by those files (as `cron` and `at` of Debian and
    Ubuntu read them), a crontab of it in `/var/spool/cron/crontabs` (or `/var/spool/cron`), a
    job of `at` of it in `/var/spool/cron/atjobs` (or `/var/spool/at`), and its linger
    (`/var/lib/systemd/linger/<user>`).
- **Limits.** The worktrees of other turns stay reachable by their path on the host (ADR 0011, Q8);
  an entry created above the worktree after the unit started is not hidden, only refused by the
  permissions. The helper creates and removes the turn's `/tmp` relative to `turn-tmp`, checked
  as root's `0700` once entered, never through a path the dispatcher's user can swap; the binds
  and the tmpfs over `turn-tmp` name the path under `state_dir`, which the dispatcher's user owns, and systemd resolves
  it when the unit starts: a swap in that moment would give the turn another directory as `/tmp`,
  with the agent user's permissions only.

### The merger app

The `strict` and `auto` [merge modes](guide.md#merge-modes), the supervisor's
[delegated merge](guide.md#delegated-merge) among them, merge with an app of their own, `merger` (#201), so that devloop needs neither a `gh` login nor the operator's broader permissions. It is
the only app with `contents=write`, and it does nothing else: comments, labels and pushes stay
with the dispatcher's and the agents' apps, its comments and labels count for no role (the
dispatcher accepts reviews only from configured agents, so a review naming `merger` as
reviewer is ignored even when its app wrote it), and
`scripts/agent-token.py` refuses it, as it refuses the dispatcher's app. Without `[apps.merger]`
the merges use the local `gh` login, as before. The
[reserved merge of the coordinator](guide.md#the-reserved-merge-of-the-coordinator) (#529),
which needed it in mode `off` too, is removed (#964).

Creating it (once, by the operator, in the account that owns the repository: *Settings →
Developer settings → GitHub Apps → New GitHub App*):

- **Name.** For example `brushtyler-devloop-merger`; its slug is the `slug` of the
  configuration, and its bot login `<slug>[bot]`.
- **Webhook.** Off: devloop reads GitHub, it receives no events.
- **Permissions.** Repository permissions `Contents: Read and write` and
  `Pull requests: Read and write`, plus `Metadata: Read-only`, which GitHub requires. Nothing
  else: no `Workflows`, `Issues` or administration permission, and no organisation or account
  permission.
- **Where it can be installed.** *Only on this account*.
- **Installation.** *Install App* → *Only select repositories* → this repository alone. devloop
  mints tokens for this repository only, but an installation limited to it keeps the key from
  reaching any other.
- **Private key.** *Generate a private key*, then put the downloaded file in `key_dir` of the
  user devloop runs as (or `$DEVLOOP_APP_KEY_DIR`) with its name as GitHub gives it,
  `<slug>.<date>.private-key.pem`, and `chmod 600` it. A configured app whose key is missing
  stops devloop at startup.
- **Branch protection.** If a rule of the base branch restricts who can push or merge, add the
  app to those allowed.

Configuring it, in the local overlay of the project (app id and slug are not secret), only for
a repository where devloop merges ([Identities of a project](#identities-of-a-project)):

```toml
[apps.merger]
app_id = 5792929
slug = "brushtyler-devloop-merger"
```

`merger`, like `dispatcher`, cannot be the name of an agent. `python3 -m devloop apps` then
lists `merger` with its installation and permissions; without the app it reports that merges use
the ambient `gh` login. Each merge asks for a new token, limited to `contents=write` and
`pull_requests=write`, when it runs; `--match-head-commit` binds it to the approved head as
before, and the `merged` record carries in `merged_by` the app's login. The text of the
"Merged by devloop" section ("Mergiata da devloop" in Italian), which the dispatcher adds to the
comment of the promotion
([record](protocol.md#merge-directives-and-record)), names the app that ran the merge; without
the app, the local `gh` login.

### The supervisor app

The supervisor has a role app of its own (ADR 0005, P5-4, #408): `brushtyler-devloop-supervisor`,
created by the operator from the manifest `ops/github/apps/supervisor.json` with `Issues: Read and
write`, `Pull requests: Read and write`, `Metadata: Read-only` and, read-only since #643, when the
supervisor reads GitHub with this app, `Actions`, `Checks` and `Commit statuses`, and
`Contents` **read-only** since #717, for the clone of a private managed repository ([The clone
of a role](#the-clone-of-a-role)), never read and write, because the supervisor neither
implements nor merges. The manifest is the reference:
an app created by hand before the manifests may hold permissions it does not list, which anyone
with the key could ask for by minting a token without `scripts/supervisor-token.py`, so the
operator removes them ([ops/README.md](../../ops/README.md#2-github-app), #655). It signs the supervisor's commands on escalations, its labels (`agent:ready`, priorities,
dependencies), its issues, the diary and its `/devloop fix` and `/devloop hold` requests, whatever
agent runs the supervisor. The local overlay of the project declares it:

```toml
[apps.supervisor]
app_id = 5824243
slug = "brushtyler-devloop-supervisor"
```

It counts only when the operator turns it on (D10, off by default), with `[roles.supervisor]` as
the table of the supervisor actor, in the local overlay:

```toml
[roles.supervisor]
name = "claude-supervisor"
kind = "claude"
provider = "anthropic"
model = "claude-opus-5-5"
effort = "medium"   # optional (#1117)
profile = "ordinary" # optional (#1118): active preset from [roles.supervisor.profiles]

[roles.supervisor.profiles.ordinary]
effort = "medium"

[roles.supervisor.profiles.escalation]
effort = "high"
```

- `effort` (#1117) is optional for backwards compatibility: when omitted, devloop loads `effort = ""`
  and `ops/host/start-role.sh` leaves the reasoning level to the CLI's configuration. When set, it
  must be a non-empty string supported by the configured CLI (`claude`: `low`, `medium`, `high`,
  `max`; `codex`: `minimal`, `low`, `medium`, `high`, `xhigh`; `agy`: `minimal`, `low`, `medium`,
  `high`, `xhigh`, `max`, coherent with any level suffix on `model`). devloop also rejects an
  incompatible `kind`, `provider` and `model` combination (for example a `gpt-*` model with `claude`
  or a `claude-*` model with `codex`) at startup. `start-role.sh` passes the explicit `effort` per
  session on the CLI command line (`--effort <effort>` for Claude Code, `-c
  model_reasoning_effort="<effort>"` for Codex), so multiple projects sharing the same supervisor
  system user can use distinct efforts without mutating shared CLI configuration files.
- `profile` and `[roles.supervisor.profiles.<name>]` (#1118) are optional per-project preset
  profiles for the supervisor (for example `ordinary` with `effort = "medium"` as the pilot for
  ordinary supervision, still configurable, and `escalation` with `effort = "high"` for escalations
  that need deeper reasoning). Each preset under `[roles.supervisor.profiles.<name>]` declares a
  non-empty subset of `kind`, `provider`, `model` and `effort`, validated with the same
  compatibility rules as `[roles.supervisor]`; omitted `kind`, `provider` and `model` inherit from
  `[roles.supervisor]` when `kind` is unchanged (changing `kind` requires `model`; when any preset
  uses a different CLI or model every preset must declare `kind`/`model` explicitly, and when
  another preset uses a different provider for the same CLI or a different CLI while this preset
  uses a non-default provider, `provider` must also be declared explicitly so switching back is
  lossless). When `profile` is set, it must name a defined preset whose resolved
  tuple matches the active `[roles.supervisor]` fields. Preset profiles are defined separately from
  quick selection (`devloop --project <project> role profile set|list supervisor` vs `devloop
  --project <project> role select supervisor <profile>`), and remain strictly separate from the
  internal agent profiles of preflight, implementer and reviewers
  ([ADR 0010](../adr/0010-quota-per-gruppi-e-modello-secondo-il-lavoro.md), sections 5.1 and 6).
- `claude-supervisor` is not a key of `[agents]`: devloop does not run the supervisor. Its `name`
  names agent and role in full (`<kind>-supervisor`), and no agent may have it nor be called
  `supervisor`.
- The supervisor's identity is then the login of `[apps.supervisor]` (`<slug>[bot]`), and no
  longer the app of an agent: wherever the commands, labels and requests of the supervisor
  count ([labels](guide.md#labels-from-the-supervisor),
  [holds](guide.md#merge-modes),
  [fixes](guide.md#fix-requested-by-the-operator-or-the-supervisor),
  [escalations](guide.md#escalations-to-the-supervisor)), those of the agent's app that was the
  supervisor stop counting. An issue the supervisor opens with its app counts as one of devloop's
  apps, as one opened with the agent's app did.
- A PR counts as implemented by the supervisor's agent (since #527 only to keep a
  `budget_grantable` escalation on it with the operator) when the `kind`, the `model` or the provider of its
  implementer, as the profile of the PR's marker records them, is the actor's (the configured
  agent the marker names, for a marker without a profile); a PR whose agent cannot be read counts
  as the supervisor's. Since ADR 0012, P12-6 every implementer of the PR counts: the agent of each
  key a [change of the implementer](#the-implementer-of-an-open-pr) chose, the profile of every
  fix and of every sync, and that of every implementer a change replaced; after a change, a
  record without a profile makes the PR count as the supervisor's. The actor's provider is the `provider` it declares; the implementer's is
  read from the prefix of its model
  ([the keys by role](#the-implementer-app-and-the-keys-by-role)). The keys are never compared,
  since `claude-supervisor` is never an implementer's key.
- devloop never reads the app's key and never writes with it: the key is in `key_dir` of the
  supervisor's system user, not in devloop's, and `python3 -m devloop apps` does not list it.
  `devloop token` and `scripts/agent-token.py` refuse it, so no review or interactive session can
  write a command as the supervisor. The supervisor runs, from its own clone and as its own user,
  with `--state-dir` naming devloop's `state_dir` of the project:

  ```bash
  python3 scripts/supervisor-token.py --state-dir <STATE_DIR> -- gh issue comment <ISSUE> --body-file <FILE>
  python3 scripts/supervisor-token.py --state-dir <STATE_DIR> -- gh issue edit <ISSUE> --add-label agent:ready
  python3 scripts/supervisor-token.py --state-dir <STATE_DIR> --perm pull_requests=write -- gh pr comment <PR> --body-file <FILE>
  ```

  The script reads `repo` and `[apps.supervisor]` from the configuration of the project (ADR
  0006, R6): the local overlay of that `state_dir` (`config.local.toml`, readable by the
  supervisor, with no secret) over `devloop/config.toml` of its clone; without `--state-dir`,
  `.devloop` of its clone, and without an overlay there it stops, saying so. It does not
  read the project file, which cannot hold those keys. It reads only the supervisor's key, from
  `$DEVLOOP_APP_KEY_DIR` or `key_dir`: with a `key_dir` of devloop's user in the overlay, the
  supervisor sets `$DEVLOOP_APP_KEY_DIR` to its own. Without `--perm` the token gets `issues=write` and
  `pull_requests=write`; only `issues` and `pull_requests` (read or write), and `actions`,
  `checks`, `statuses`, `metadata` and `contents` read, may be asked for; `contents=read` (#717)
  only for [the clone of a role](#the-clone-of-a-role). The supervisor reads GitHub with
  this script too, asking only the read permissions it needs (`--perm issues=read`, `--perm
  actions=read`, …): since #643 it has no personal token of `gh`. The token reaches the command
  through `GH_TOKEN` only, and is never printed.
  Before any key is read, the text the command publishes (`--body`/`-b`, `--title`/`-t`,
  `--body-file`/`-F`, standard input with `-`; for `gh api`, `--input` and the fields of
  `-f`/`-F`, the content of a file read with `-F key=@file` and standard input with `key=@-`;
  long options with `=`, short ones with their value attached) is checked (#583): one that
  still holds an absolute path of the host (under `/home/`, `/etc/`, `/var/lib/`,
  `/usr/local/lib/`, `/run/`, `/root/`) or the name of a key file is refused, with the
  [names of the parameters](#host-details-in-the-published-texts) to put in their place.
  `--allow-host-details` publishes it anyway; each use is written on standard error and in the
  system log (syslog, tag `devloop-publication`), with the command but not the details.
- Without the table (the key of an agent, or no `roles.supervisor`), nothing changes: the app is
  only declared, and its comments and labels count for no role.

Turning it on is best done with an empty queue: a command or label of the old identity written
before the switch, still unapplied, no longer counts afterwards (an issue admitted only by the
agent's `agent:ready` is no longer admitted, and needs the label again), which stops the flow
rather than widening it.

### The coordinator app

Retired since #938 (ADR 0013, step 5): an overlay that declares `[apps.coordinator]` or
`[roles.coordinator]` stops devloop at startup ([Configuration](#configuration)), so what follows
describes the role as it was, until the issues that follow #938 remove it.

The coordinator is an agent with a role app of its own (#528, the operator's decision recorded
in the [precision of ADR 0002 of 2026-11-22](../adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-22-modello-a-quattro-ruoli-524-527)):
`[apps.coordinator]`, created by the operator from the manifest
`ops/github/apps/coordinator.json` (#549) with `Issues: Read and write`, `Pull requests: Read
and write`, `Metadata: Read-only` and, read-only for the diagnosis of the CI, `Actions`,
`Checks` and `Commit statuses`, and `Contents` **read-only** since #717, for the clone of a
private managed repository ([The clone of a role](#the-clone-of-a-role)), never read and write.
It is distinct from the
supervisor's app, whose work the coordinator verifies: two actors never share an app. The local
overlay of the project declares it, and turns it on with `[roles.coordinator]`, off by default
(D10):

```toml
[apps.coordinator]
app_id = ...
slug = "<prefix>coordinator"

[roles.coordinator]
name = "codex-coordinator"
kind = "codex"
provider = "openai"
model = "gpt-6.1-sol"
```

- `[roles.coordinator]` is only a table, with the keys of the supervisor actor (`name`, `kind`,
  `provider`, `model`), all required. Its optional `max_merges_per_day` (#529), the daily cap of
  the coordinator's reserved merges, is removed with them (#964): it is now an unknown key.
  `name` names agent and role in full (`<kind>-coordinator`) and is not a
  key of `[agents]`: devloop does not run the coordinator, and no agent may be called
  `coordinator`. A table with another key, a missing or empty value, a `kind` that is not an
  agent kind, a `name` other than `<kind>-coordinator` or equal to a key of `[agents]`, a value
  that is not a table, or no `[apps.coordinator]` stops devloop at startup. The table needs a
  restart, as every key of `[roles]`. The roles have no constraint between them; a model of the
  coordinator other than the supervisor's is recommended.
- The coordinator's identity is the login of `[apps.coordinator]` (`<slug>[bot]`). It is never a
  trusted user and never the supervisor, and `trusted_users` refuses a bot. From #595 to #963 it
  was one of devloop's apps, its issues held by the readiness check when they touched the trust
  policy, and its `agent:ready` and priority labels counted where the supervisor's did: all of
  it left with the role (ADR 0013, step 5, #963). Its labels count for nothing, an issue it
  opened is an untrusted author's, which only a trusted user's `agent:ready` admits, and the
  watcher no longer trusts it nor marks its comments as `coordinator comment`
  ([Labels from the supervisor](guide.md#labels-from-the-supervisor)). Its `/devloop authorize` (#607), the dispatcher's record of it and
  the label `agent:needs-coordinator` were removed (#962,
  [Authorization by the coordinator](guide.md#authorization-by-the-coordinator)): `Labels` in
  `devloop/config.py` no longer has the field `needs_coordinator`, and `devloop setup` no longer
  creates the label.
  The **closed perimeter** of its commands (#528) and its reserved `merge` (#529), with their
  caps (10 reserved merges per UTC day, and one round per PR on a `round_limit` escalation to
  the operator), are removed (ADR 0013, step 5, #964): no other command of its identity counts
  ([The coordinator](guide.md#the-coordinator),
  [The reserved merge of the coordinator](guide.md#the-reserved-merge-of-the-coordinator)).
  `finding` (#606) and `vote` (#605) were removed since #965: the closure of findings on an
  `open_findings` escalation and the substitute vote in a conclave are the operator's (ADR 0013,
  point 1; [Closing findings as the coordinator](guide.md#closing-findings-as-the-coordinator)).
- devloop never reads the app's key and never writes with it: `python3 -m devloop apps` does not
  list it, the watcher does not count it among the writers of devloop's records, and
  `devloop token` and `scripts/agent-token.py` refuse it (`unknown actor`). The coordinator's
  own token script, the manifest of its app, its setup on the host (user, key_dir, sudoers, root
  copy, clone) and its runbook are removed (ADR 0013, step 5, #966): nothing mints its tokens
  any more, and the operator deletes the app
  ([ops/README.md](../../ops/README.md#10-coordinatore-facoltativo)).
- Without the table nothing changes: the app is only declared, and its comments and labels count
  for no role, as anyone else's.

### The control plane app

The control plane, a private project apart from devloop ([ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#2-lapp-del-piano-di-controllo),
point 2, #937), has **one app for every project**, created by the operator and installed on the
repositories of the projects: an exception declared to the sets of apps per project of ADR 0006.
The local overlay of each project declares it, off by default:

```toml
[apps.control-plane]
app_id = ...
slug = "<slug of the app of the control plane>"
```

- **Recognition.** The table, `app_id` and `slug` as the other `[apps.*]`, is all: the app's
  identity is the login of its slug (`<slug>[bot]`). `control-plane` is reserved to it, as
  `dispatcher` and the role apps are: no agent may be called so. The table needs a restart, as
  every key of `[apps]`.
- **A trusted provenance, never a request of the operator** ([AGENTS.md](../../AGENTS.md)).
  With the table, `devloop watch` and the stream of the events report its issues, PRs and
  comments as they report the agents', its comments as `control-plane comment`
  ([guide](guide.md#waking-the-supervising-agent)). It is never one of devloop's apps: on an issue it opens only
  a trusted user's `agent:ready` counts, and no label of its counts anywhere. It never writes a
  record of devloop's.
- **No command of it counts with the table alone**: its `/devloop grant-round`, `fix`,
  `retry`, `recheck` and `resume` are ignored as an untrusted author's. The technical unblocks
  of point 3 of the ADR are off by default, and come with their perimeter and caps: `retry`
  (#953), `resume` and `grant-round` (#954), `fix` and `recheck` (#976), with `[delegations]
  control_plane` (below).
- **`/devloop retry <reason>`** (#953, ADR 0013, point 3), with the table and `[delegations]
  control_plane = true` in the overlay, both off by default: the app runs again the step of an
  escalation to the operator (`agent:needs-operator`) as a trusted user's retry does, with every
  check of it (the input that failed, at most 2 retries per input, an issue a merged PR resolved,
  an issue blocked), on the steps a retry runs again (`RETRY_STEPS` in
  `devloop/supervision.py`: `preflight`, `implement`, `review`, `apply_review`, `fix`, `sync`;
  the retry of `apply_review`, #1082, applies again the verdicts already recorded, with no new
  reviewer turn and no round counted), and only when
  - the escalation is the dispatcher's and of a technical class, `CONTROL_PLANE_CLASSES` in
    `devloop/supervision.py`: `tool_failure`, `sync_failed`, `push_failed`,
    `ci_infrastructure`, `failure` and `inconsistent`; never a failed readiness check, a policy
    record, a reviewer's `needs_operator`, an escalation the supervisor handed to the operator,
    nor one whose labels were changed by hand;
  - the command has its reason, on the same line; a reason that says the step is red on the
    base too («rosso anche sulla base», "red on the base too", `RED_ON_BASE` in
    `devloop/supervision.py`) counts only with the link to the red run,
    `https://github.com/<repo>/actions/runs/<run>` of the project or of one of its
    `repo_aliases` (ADR 0013, point 3.3);
  - the unblocks of the app stay within their caps, common to every unblock of it, its `fix`
    and `recheck` included (#976; #954 reuses them too): 3 per issue or PR
    (`max_unblocks_per_pr`), on every day, then the item is the
    operator's alone, and 10 per project per UTC day (`max_unblocks_per_day`, both in
    `[delegations]`, [configuration](#configuration)), under the
    [rule of the caps](guide.md#delegated-merge) of ADR 0013: the overlay lowers them, and only the operator
    raises them, with an expiry at most 7 days ahead, up to 3 times the default; `devloop
    status` shows the raise in force as `raise:<key>`. The caps are read right before the
    unblock is recorded, so that a raise that expires while the retry is checked no longer
    holds. Each unblock is a
    `control_plane_unblock` event of the journal of the turns, written before the step runs
    again, the caps checked in the same step under its lock: the count survives a restart, and
    two commands together never pass it. Without a journal, or one that cannot be written,
    nothing runs.
- **`/devloop resume <reason>`** (#954, ADR 0013, point 3.2), a command of the app alone,
  never of a trusted user, who resumes with the labels: under the same conditions as its
  `retry` (the technical classes of `CONTROL_PLANE_CLASSES`, the reason, «rosso anche sulla
  base» with its link, the caps, shared with every other unblock of the app), the item resumes
  from the state its escalation recorded, which devloop chooses, never the command. A PR goes
  back to the label its escalation recorded for the step (`resume`: `agent:review` or
  `agent:changes`), or to `agent:review` when it records none, such as an `inconsistent`
  escalation; the next tick runs the step from there, with every check of it. A resume is bound
  neither to the input that failed nor to the 2 retries per input of a retry. An issue resumes
  only from the readiness check its escalation kept, with `agent:ready`: devloop never adds
  `agent:ready`, which only a trusted user's label approves (`untrusted_change`), and refuses an
  issue without it, or one a merged devloop PR resolved. The operator labels go; the record is
  the `supervision` record of the command, `resume` with outcome `applied`.
- **`/devloop grant-round <reason>`** (#954, ADR 0013, point 3), the evidences of the technical
  cause in the reason, which may go on in the following lines: as a trusted user's (#553),
  one more round to that PR only, only on a `round_limit` escalation to the operator and on the
  head it recorded, with «rosso anche sulla base» only with its link and within the same caps,
  checked and recorded right before the grant. Only of a technical cause that devloop verifies
  on the thread read then (`_round_cause`): the owner of every finding known, no finding open
  with `security` other than false, the latest round counted against the limit a failure of the
  CI, not a review, and the reason linking a run of GitHub Actions of the project
  (`https://github.com/<repo>/actions/runs/<run>`, `run_linked`), the evidence of the cause,
  that shows the CI red on the base too (`_red_on_base`): of the runs linked, the first 3 read
  with `workflow_run`, one completed with conclusion `failure`, `timed_out` or
  `startup_failure`, of the base branch, of an event other than `pull_request*` and of a commit
  other than the head, whose commit fails every check that fails on the head (`checks`), at
  least one. A limit reached on the findings of the reviewers, a reason without the link, or a
  failed CI the runs linked do not show red on the base too (a regression of the PR, as far as
  devloop can tell) is refused whatever the reason says, and the PR stays the operator's; a run
  or checks that cannot be read do not count.
- **`/devloop fix <request>`** and **`/devloop recheck <reason>`** (#976), under the same
  conditions as its retry, its class, reason and caps, on the same counters:
  - `fix` only on a PR, and not on a head where a fix asked with `/devloop fix` already ran: the
    PR goes back to the label of its step (`agent:review` or `agent:changes`), and the next tick
    runs a fix of its head with the request, before any review, as for a trusted user's
    `/devloop fix`. The app's command counts as a fix request only once its
    `control_plane_unblock` is in the journal, and only with the request of the dispatcher's
    `supervision` record that applied it: the comment edited after its admission is ignored,
    with the reason in the log. Elsewhere, on a PR in review for example, it is ignored as an
    untrusted author's;
  - `recheck` only on an issue, and only on an escalation of its readiness check (step
    `preflight`): it runs the check again as a retry of that step does, and counts as one of
    its at most 2 retries.

  Outside these, and for every other `/devloop` command of the app that the escalations read
  (`accept-defaults`, `decide`, `escalate`, `merge`, `grant-budget`, `rereview`), and for its
  `/devloop push`, `/devloop workflow` and `/devloop commit`
  (`CONTROL_PLANE_REFUSED`, read from the app alone), devloop answers with the reason in a
  `supervision` record and the escalation stays the operator's; on an escalation to the
  supervisor too. Push, merge, workflows and commits are outside its perimeter: its manifest
  grants neither `contents` nor `actions` in writing.
- **Delegated decisions of the assistant** (#1063, ADR 0013, precision of point 2), with the
  table and `[delegations] control_plane_decisions = true` in the overlay, both off by default,
  whatever `control_plane` says: a comment of the app on an issue whose first line after the
  attribution header is `/devloop decide <text>` (the text is the rest of the comment), written
  after the latest change of the issue's title or body and, it and its latest edit, before
  devloop took the issue on, is a decision the operator delegated to the assistant
  (`delegated_decisions` in `devloop/context.py`). devloop gives it, with its author, its time
  and its permalink, to the prompts of the readiness check, of the implementer, of the fix (of
  the findings and asked with `/devloop fix`) and of the reviewers (for the fix and the
  reviewers, only those written before the takeover) in a section of its own, "Delegated
  decisions of the assistant (Decisioni delegate dell'assistente)", apart from the "Decisions of
  the operator on the issue"; it enters the hash of the request, so that a new one runs the
  readiness check again, also of an issue the check blocked. Its perimeter: the gaps of kind
  `operator_decision` and `default_available` and the other choices of product or design of
  the issue, outside the trust policy. Outside it the decision settles nothing: a change that
  touches the trust policy, an ADR or its approval, spending, credentials and permissions, and
  every other decision ADR 0001 or ADR 0002 reserve to the operator stay with the operator's
  `/devloop approve`; the question to the operator that devloop writes for an `uncovered`
  change, and the gap of an issue of the supervisor that touches the trust policy, stay as
  they are. It is never a decision of the operator: not among the decisions of the operator,
  nothing for `trust_policy` `covered`, not a source `approve` of a `Citation:`, and a
  `/devloop approve` of the app is refused as any app's. A reviewer does not ask for the
  confirmation of the operator on a point a delegated decision settles within its perimeter;
  one that goes beyond it goes to the operator, with `needs_operator` and `operator_reason`
  `decision`. On an escalation its `decide` is no command and is not answered. Without the key
  the prompts have no such section, and the app's `decide` is ignored, or refused as out of its
  perimeter with `control_plane` on, as above.
- devloop never reads the app's key and never writes with it: `python3 -m devloop apps` does not
  list it, and `devloop token` and `scripts/agent-token.py` refuse it (`unknown actor`). The
  control plane mints its tokens with `scripts/control-plane-token.py`, as the supervisor does
  with its own script: `repo` and `[apps.control-plane]` from the overlay of the state_dir given
  with `--state-dir`, only its key from `$DEVLOOP_APP_KEY_DIR` (its own key_dir: `[apps]
  key_dir` of the overlay is devloop's), the token only in `GH_TOKEN`, never printed, and
  `GH_REPO` set to the project's `repo`. Without `--perm` the token gets `issues=write` and
  `pull_requests=write`; `actions`, `checks`, `statuses` and `contents` are read only, and only
  with an explicit `--perm`; `contents` and `actions` are never granted in writing, and any other
  permission is refused. Without the table the script refuses. A text with a path of the host or
  a key file is refused as the supervisor's script refuses it, and `--allow-host-details`
  publishes it anyway, logged (#583):

  ```
  DEVLOOP_APP_KEY_DIR=<its key_dir> python3 scripts/control-plane-token.py --state-dir <STATE_DIR> -- gh issue comment <ISSUE> --body-file <FILE>
  DEVLOOP_APP_KEY_DIR=<its key_dir> python3 scripts/control-plane-token.py --state-dir <STATE_DIR> --perm actions=read --perm checks=read -- gh pr checks <PR>
  ```
- Its manifest is `ops/github/control-plane.json`: `Issues` and `Pull requests` read and write,
  `Actions`, `Checks`, `Commit statuses`, `Contents` and `Metadata` read-only. It is not in
  `ops/github/apps/`, whose manifests are those of the set of apps of a project.

### `devloop status --json`

`devloop status --json` (#956, ADR 0013, «Interfaccia stabile») reads what `devloop status`
reads, as it does: nothing is written, no command is answered. It prints **one JSON object on
stdout**, on one line, and nothing else: every line of the log, of the dispatcher and of the
programs it runs goes to stderr. The object is built in `devloop/statusjson.py`.

**Schema v1.** `schema_version` is a number, `1`. Every key below is always present:

| Key | Value |
|---|---|
| `schema_version` | `1` |
| `generated_at` | the time of the reading, ISO 8601 UTC (`2026-12-09T12:00:00Z`) |
| `project` | `repo`, `base_branch`, `merge_mode` (`off`, `strict`, `auto`) and `language` of the configuration |
| `activity` | `actions`, a list with one object per action recorded in `state_dir`, and `restart`, the restart from a new pinned copy that waits for them, `{sha, since, running}`, or `null` |
| `prs` | the open devloop PRs, by number |
| `issues` | the issues in progress without a PR yet, `{number, state}`, `state` `working` |
| `queue` | the ready issues, in start order ([guide](guide.md#start-order-of-ready-issues)) |
| `escalations` | the issues and PRs in `agent:needs-operator` (under both its names) or `agent:needs-supervisor` |
| `capacity` | `open_prs` of `max_open_prs`, `parked_prs` of `max_parked_prs`, with the temporary limits in force, and `held_prs` (#1166), the PRs in full hold (`agent:merge-hold`, not parked), counted against neither limit ([Open PR limits](guide.md#open-pr-limits)) |
| `next` | the next actions, `{kind, number, reason}`, as `devloop status` lists them |
| `diagnostics` | what could not be read without failing the command, `{code, message}` |
| `pin` | the state of the pin (#998): `behind`, `failed` and `held`, below |
| `unavailable_models` | the models an agent skips until their time ([fallback models](#fallback-models)): `agent`, `model`, `since`, `until` and `reason` (#998) |
| `measures` | the temporary measures in force, with the raises of a cap and their expiry ([temporary measures](guide.md#temporary-measures)) (#998) |
| `budget` | the budget of the stories in progress (#998): `enabled` (`[budget] enabled`), `stories` and `no_story`, below |
| `runtime_defaults` | the [runtime default](#the-runtime-default-of-the-project) of each role (#1002): `enabled` (`[report] issue` is set: without it no runtime default applies), `implementer` and `reviewers`, below |
| `choices` | the [choices of the agents](#implementer-and-reviewers-in-devloop-status) (#1002): `issues` (each ready issue, in start order), `prs` (each open devloop PR), `others` and `missing_labels`, below |
| `direction` | the [direction of the project](guide.md#project-direction) (#1005): `issue`, `in_force` and `ignored`, below |
| `notify` | how the operator is warned (#1005): `backend` and `interval` of the [channel of the notices](guide.md#notices-to-the-operator), both `null` without `[notify]`, and `operator_mentions`, the logins the requests for a decision mention (an empty list without any) |
| `tracking` | the label of the tracking issues in use (#1005): `label`, `label_exists`, `issues` and `not_configured`, below |
| `commands` | the test commands the turns of each agent admit (#697, #1012): `test_cmd`, `module_test_cmd` and `turns`, below |
| `label_transition` | the rename of `agent:needs-operator` from its name before #248 (#1012): `old`, `new`, `old_exists`, `new_exists` and `state`, below |
| `unavailable_quota_groups` | the quota groups remembered unavailable until their time ([Memory of unavailable models](#memory-of-unavailable-models), #1090): `group`, `since`, `until` and `reason` |

- An action: `state` (`running`, `stalled`, or `interrupted` when no live dispatcher holds the
  lock), `kind`, `number`, `agent`, `fallback_model`, `started_at`, and `stalled_since` and
  `stalled_command` of a stalled one.
- A PR: `number`, `issue`, `title`, `head_sha`, `labels` (its `agent:*` labels, sorted),
  `rounds` (`counted` against `limit`, `max_review_rounds` plus the `granted` rounds, and
  `not_counted`, as in the text, or `null` for an escalated PR whose thread could not be read),
  `ci` (`pass`, `fail`, `pending`, `none`), `merge_state`
  (`clean`, `conflict`, `unknown`) and `parked` (it counts against `max_parked_prs`); with
  #1012, `integrity_findings`, the open findings of the
  [integrity check](#integrity-check-of-the-diff) that `devloop status` lists under the PR, oldest
  first, each with its `key`, `rule`, `file` and `line` (an empty list without any, `null`
  like `rounds` for an escalated PR whose thread could not be read).
- A ready issue: `position`, `number`, `title`, `priority` (`high`, `normal`, `low`),
  `ready_at` and `labeled_by` (the latest `agent:ready`), `blocked_by` and `cycle` (references
  `#N` or `owner/name#N`), `blocks` and `orphans` (numbers), and `dropped`, the prerequisites
  closed without being completed, `{ref, reason}`.
- An escalation: `item` (`issue` or `pr`), `number`, `to` (`operator` or `supervisor`, from its
  label), `class`, `critical`, `known_class` (a class of the
  [contract](#escalation-classes-as-a-contract)), `technical` (one of `CONTROL_PLANE_CLASSES`),
  `origin_class` (the class the supervisor had, for a `supervisor_escalated` or
  `supervisor_refused`), `record` (`notice`, `policy` or `preflight`: the record that put the
  item there, read as the dispatcher reads it to answer a command there) and its `event`, and
  the state of resumption it recorded: `step`, `resume` (the label a PR resumes from) and `head`.
- `pin` (#998): `behind`, the pinned copy that differs from `origin/<base_branch>`, as last
  fetched, in the files of the installation, or `null`: `copy` (its name), `commit`,
  `base_commit` (the head of the branch), `ancestor` (false when its commit is not an
  ancestor of the branch) and `changed_files`; `failed`, the last auto-pin that failed the
  checks, or `null`: `sha`, `ref`, `reason`, `step` (of the smoke test that refused it, or
  `null`) and `at`; `held`, the steps on the
  host that hold the auto-pin until a pin by hand, one per PR: `pr`, `issue`, `head`, `merge`
  (its merge commit, `null` while not known), `outside` (merged outside devloop), `uncertain`
  (its merge outcome not known yet), `alerted` (its alert published) and `step` (its text,
  `null` when not readable; a record that cannot be read is one hold with `pr` `null`).
- A measure (#998), as `devloop measure list` shows it: `key`, `family` (`pause`,
  `role-stop`, `role-disable`, `merge-hold`, `capacity`, `grant-round`, `merge-budget`,
  `raise`, or `null` for a measure recorded by hand), `what`, `since`, `by`, `reason`, `until`
  (its end as written, a date or a condition) and `until_at` (a date as ISO 8601 UTC), `past`
  (its date is past), `condition` (an end devloop verifies: `kind` `pr-merged` or
  `host-step`, the PR `number`, `state` `met`, `waiting`, `closed` or `unverified`, and
  `note`, why not verified; `null` for another end), `value` (a capacity limit, an extension of
  the merges, a raised cap) and `default` (the default of the code a raised cap goes back to at
  its expiry), `undo` (how it is removed), `registered` (it has a record) and `in_force`
  (`null` when devloop cannot read its state). The caps of `[delegations]` raised with an
  expiry are the measures `raise:<key>`, with their `value`, `default` and `until_at`; the
  temporary capacity limits are `capacity:<key>`.
- `budget` (#998), with `[budget] enabled` and a ledger: `stories`, the
  [state of the budget](#state-of-the-budget) of each story of the issues in progress and of
  the open PRs, once: `story`, `issue` (its root), `at` (the time of the reading), `turns`,
  `roles` and `phases` (by name; each `{consumed, reserved, cap, available}`), `usd` (by
  kind; each `{consumed, unattested, uncovered, reserved, cap, available}`), `time`
  (`{started_at, deadline_at, cap, consumed, available}`) and `extension` (the one granted, or
  `null`); a value not attested is `null`, never 0. `no_story`: the issues of no story, whose
  turns are refused. With the budget off, both empty.
- `runtime_defaults` (#1002): `implementer` and `reviewers`, each `null` without a runtime
  default (and always without `[report] issue`), or `keys`, `scope` (`project`), `state`
  (`in_force`; `lapsing`, at the next tick; `lapsed`, its comment or its journal event not
  recorded yet), `cause` (`default_changed`, `areas_changed` or `not_admitted`, `null` in force)
  and `cause_text` (its words), `by`, `at`, `issue` (where it was chosen), `reason`, and
  `replaces`: `default` (the keys of `roles.implementer` or of the pool) and `areas` (the area
  map it takes the place of, `{label, key}`).
- A choice of a ready issue (`choices.issues`, #1002): `number`; `implementer`, the one its
  takeover would choose now, `{key, source, scope}` (`source` `command`, `label`, `area`,
  `runtime default` or `default`; `scope` `issue` or `project`), or `null` with `problem`, why
  the takeover would send it to the operator (in the project's language), else `null`;
  `reviewers`, the set each round of its PR chooses among: `keys`, `source` (`command`, `label`,
  `runtime default` or `default`, the pool), `scope`, and `target` and `number`, the issue or the
  PR it was chosen on (`null` for the whole project); `pending_reviewers`, the set pending with
  what it lacks, `{keys, missing}`, or `null`; `labels`, the `impl:` and `rev:` labels that do
  not show the records, each with `label`, `role` (`implementer` or `reviewers`) and `state`
  (`without_record`: the next tick reads it as a request or removes it; `missing`: the next
  tick adds it); `unconfigured`, the agents its
  choice in effect names that are no longer admitted, `{implementer, reviewers}` (`null` and an
  empty list without any).
- A choice of an open PR (`choices.prs`, #1002): `number`, `issue`; `implementer`, `{key, source,
  scope}`, the key of its marker with the source and the scope it records (`null` both for a
  PR opened before P12-1), or the one of its latest change, source `command`;
  `marker_implementer` and `implementer_changes` (how many changes); `latest_round`, the
  reviewers of the receipt of its latest round, `{reviewers, level, round}`, or `null` before
  its first; `reviewers`, the set its next round chooses among, as for an issue (`target` `pr`
  for a set chosen on the PR, `issue` for the one carried into its marker); `pending_reviewers`,
  `labels` (its `rev:` labels) and `unconfigured`, as for an issue. An item whose thread could
  not be read (`escalation_unreadable`) has the fields read from it `null`.
- `choices.others` (#1002): the open issues other than the ready ones whose choice in effect
  names an agent no longer admitted, `{number, unconfigured}`; `choices.missing_labels`: the
  labels of the admitted agents the repository lacks.
- `direction` (#1005): `issue`, the one of `[direction] issue` (`null` without it);
  `in_force`, the direction in force, or `null` without one: the `author` of its comment,
  `created_at`, `edited_at` (`null` when the comment was not edited) and its `url`;
  `ignored`, the comments of trusted users after it that look like a direction without
  starting with the line `## Direzione`, not used, each with `author`, `created_at` and `url`.
- `tracking` (#1005): `label`, `tracking:attiva`; `label_exists`, whether the repository has
  it; `issues`, each tracking issue the configuration names (`[report] issue`,
  `[run].alert_issue`, `[direction] issue`), once, with its `number`, the `keys` that name it
  and `labelled`, whether it has the label (false for each when the repository lacks it); `not_configured`, the issues and PRs
  with the label that no key names. When the label could not be read, `label_exists` and each
  `labelled` are `null` and `not_configured` is empty.
- `commands` (#1012), the check of the [test commands of the agents](#test-commands-of-the-agents):
  `test_cmd` and `module_test_cmd` (`[prompts] module_test_cmd`), each `null` when not set;
  `turns`, one per configured agent and mode of its turns, in the order of the agents: `agent`,
  `mode` (`write` or `review`), `key`, the key of the configuration that says what it admits
  (`null` for an agent with no list, codex), and `test_cmd` and `module_test_cmd`, whether it
  admits each: `true`, `false` (the text prints a line `agent commands:` for the agent), or
  `null` (the command is not set, or the agent has no list). An agent of no role runs no
  turn, and has none.
- `label_transition` (#1012), the rename of the operator label from its
  name before #248 (the guide, *Usage*, the section on the rename): `old` (that name) and
  `new` (the operator label of the configuration), `old_exists` and
  `new_exists`, whether the repository has them, and `state`: `rename` (only the old name: the
  next `devloop setup` or tick renames it), `both` (the text warns, with a line `labels:`), or
  `null` (the old name is gone). When the labels could not be read, both flags and `state` are
  `null`.
- The codes of the diagnostics: `activity_unreadable` (the record of the actions),
  `escalation_unreadable` (the thread of an escalated item, wherever it is read, by the
  snapshot too: its fields are `null`, the `rounds` of such a PR too, and `next` lists no
  action on it, since nothing is deduced from a thread not read) and, with #998,
  `pin_unreadable` (the pinned copy not compared with the branch: `behind` is `null`),
  `measures_unreadable` (the registry of the measures, and `measures` is empty, or a family
  of those read on GitHub, whose measures have `in_force` `null`) and `budget_unreadable` (the
  journal: `stories` and `no_story` are empty) and, with #1002,
  `runtime_defaults_unreadable` (the state of the runtime defaults: the configured defaults
  hold) and `agent_labels_unreadable` (the labels of the repository or the open issues:
  `others` and `missing_labels` are empty) and, with #1005, `direction_unreadable` (the
  comments of the issue of the direction: `in_force` is `null`, `ignored` empty) and
  `tracking_unreadable` (the labels of the repository or the issues with the label) and, with
  #1012, `label_transition_unreadable` (the labels of the repository: `old_exists`,
  `new_exists` and `state` are `null`). Each
  diagnostic is in the object and on stderr too, as a line
  `devloop: status --json: <code>: <message>`; that of #998, #1002 and #1005 is the line
  `devloop status` prints for it. Without the labels of the repository `devloop status` fails
  instead, before it reads the rest: `label_transition_unreadable` has no line of the text.

**Values.** The codes (labels, classes, states, kinds of action) are devloop's, never
translated, whatever the `language` of the project. A value devloop does not have is `null`,
never an empty string nor a missing key: a class that no record gives, an action without its
agent yet. The absence of elements is an empty list, never `null`. `critical` is never `null`:
an escalation without a class is critical, as for the dispatcher.

**Errors.** With exit code 0, stdout holds exactly one object. When the reading fails (an
invalid configuration, GitHub or git that cannot be read for the snapshot), stdout stays
empty, the message goes on stderr and the exit code is 1. A part that can be missing without
the rest (the record of the actions, the thread of an escalation) is a diagnostic instead; the
thread of any other item that cannot be read fails the reading.

**Compatibility.** Within one `schema_version`, a change only adds: new keys, new codes of a
diagnostic, new states or values of a code. A reader ignores the keys it does not know and
treats a code it does not know as unknown, not as an error. Removing or renaming a key,
changing its type or its meaning, or turning a list into `null`, raises `schema_version`, and
is a change of ADR 0013. #998 added `pin`, `unavailable_models`, `measures` and `budget` and
three codes of diagnostic to v1, with only added keys; `tests/test_devloop_status_json.py`
checks that a reader of the v1 of #956 still reads the object, and that each line of those
sections of the text of `devloop status` has its field. #1002 added `runtime_defaults` and
`choices` and two codes of diagnostic, with only added keys, under the same checks. #1005
added `direction`, `notify` and `tracking` and two codes of diagnostic, with only added keys,
under the same checks. #1012 added `commands` and `label_transition`, the key
`integrity_findings` of each PR and one code of diagnostic, with only added keys, and
completed the comparison: in each fixture of the test, every line of the text of `devloop
status`, those of the sections of v1 too, belongs to a section whose lines are as many as the
elements of its field in the JSON. #1090 added `unavailable_quota_groups` to v1, with only added
keys and leaving `unavailable_models` unchanged, under the same checks.

### Escalation classes as a contract

The classes of escalation are part of the interface of the control plane (ADR 0013,
«Interfaccia stabile», #956): their codes and their severity are those of the
[table of the guide](guide.md#escalations-to-the-supervisor), of `NON_CRITICAL` and `CRITICAL`
in `devloop/supervision.py`; any other class, or none, is critical.
`tests/test_devloop_status_json.py` checks that the table and the code list the same classes,
with the same severity.

- **Technical classes.** The commands of the control plane apply only to `CONTROL_PLANE_CLASSES`
  ([The control plane app](#the-control-plane-app)): `tool_failure`, `sync_failed`,
  `push_failed`, `ci_infrastructure`, `failure` and `inconsistent`; `technical` in the JSON.
- **The fields an escalation records**, in the `notice` marker of its comment
  ([Escalations to the supervisor](guide.md#escalations-to-the-supervisor)): `class`,
  `critical`, `to` (`operator` or `supervisor`) and, for a step a retry can run again, `step`
  (`preflight`, `implement`, `review`, `fix`, `sync`), `key` (the input it ran on) and, on a
  PR, `resume`, the label it resumes from (`agent:review` or `agent:changes`); a `round_limit`
  records the `head` and the `resume` of its PR. devloop chooses the state of resumption from
  these fields, never from the command; #956 documents and tests them, without changing their
  meaning.
- **Compatibility.** A new class may be added, with its severity in the table; an unknown class
  is critical for every reader. Removing or renaming a class, or changing its severity or the
  meaning of a field, is a change of ADR 0013.

### The permissions of the role apps

`python3 -m devloop apps` does not list the app of the supervisor, whose key devloop never
reads. Its script checks it instead (#726), run as the role's user with its key (the
coordinator's script, which did the same, is retired with #966):

```
DEVLOOP_APP_KEY_DIR=<SUPERVISOR_KEY_DIR> python3 scripts/supervisor-token.py --state-dir <STATE_DIR> --check
```

The [app of the control plane](#the-control-plane-app) has the same `--check` (#937), run by the
control plane with its key against `ops/github/control-plane.json`; `check-host.sh` does not run
it, since the control plane has no user of devloop's on the host:

```
DEVLOOP_APP_KEY_DIR=<its key_dir> python3 scripts/control-plane-token.py --state-dir <STATE_DIR> --check
```

- `--check` reads the permissions of the app's installation on the project's `repo`
  (`GET /repos/{repo}/installation` with the app's JWT, `AppAuth.installation_permissions` of
  `devloop/apps.py`) and compares them with `default_permissions` of the role's manifest,
  `ops/github/apps/supervisor.json` of the clone it runs from. It mints no
  installation token, prints none and runs no command; it takes only `--state-dir` beside it
  (no `--perm`, no command).
- A permission of the manifest missing on the installation, or there at a lower level (not
  granted, or not yet accepted by the owner of the installation), is an error; one the
  installation has above the manifest, or that the manifest does not have, a warning.
  `contents: read` (#717) is needed only for a private managed repository: when it is missing,
  the script asks GitHub for the repository without credentials (`GET /repos/{repo}`), and its
  absence is a warning for a public repository, an error for a private one (or when GitHub does
  not answer). It exits with 1 on an error, with 0 otherwise.
- `ops/host/check-host.sh` runs it for the supervisor, when the overlay declares its app
  (`[apps.supervisor]`): as the role's user, with its key_dir, from the clone the role takes its
  tokens from (the source's clone, with `SOURCE_REPO`). An overlay that still declares the
  retired coordinator (`[apps.coordinator]`) is an error of `check-host.sh`, with no check of
  its app (#966). `--no-apps` and `--read-only` skip it, as
  `devloop apps`; a token script without `--check` is a warning
  ([ops/README.md](../../ops/README.md#8-verifica)).

### The implementer app and the keys by role

The implementer has a role app of its own too (ADR 0005, P5-3, #407):
`brushtyler-devloop-implementer`, created by the operator with `Contents: Read and write`,
`Pull requests: Read and write`, `Issues: Read and write` and `Metadata: Read-only`, without
`Workflows`. The local overlay of the project declares it:

```toml
[apps.implementer]
app_id = 5824194
slug = "brushtyler-devloop-implementer"
```

It signs the commits, the pushes, the PRs and the records of the fixes and of the syncs of every
agent that declares it, whichever agent does the work; the agent and its model stay in the
attribution header, in the `implementer` key and the profile of the PR marker (whose `identity`
is the app's login), and in the commit trailer. **On since #499**: the operator decided it for
devloop's own project (D10), and `config.toml` names its agents by role. The keys are renamed in `config.toml`,
not in the local overlay: the overlay merges the tables key by key and cannot remove one, so the
keys `claude`, `codex` and `agy` would stay beside the new ones. Before #499 nothing declared the
app, devloop did not read its key and `python3 -m devloop apps` did not list it; a copy of
`config.toml` with the keys `claude`, `codex` and `agy` still behaves so. `config.toml` now has:

```toml
[roles]
implementer = "claude-implementer"
reviewers = ["codex-reviewer", "agy-reviewer", "claude-reviewer"]

[agents.claude-implementer]   # the table of [agents.claude] of before
app = "implementer"
provider = "anthropic"
# ...
[agents.codex-reviewer]       # the table of [agents.codex] of before
app = "codex"
provider = "openai"
# ...
[agents.agy-reviewer]         # the table of [agents.agy] of before
app = "agy"
provider = "google"
# ...
[agents.claude-reviewer]      # the third reviewer, with Sonnet 5.5
app = "claude"
provider = "anthropic"
# ...
```

Its agents declare the apps `implementer`, `claude`, `codex` and `agy`: the overlay of every
project that uses the installation has their `[apps.*]` tables, or devloop stops at startup
(`agents.claude-implementer.app: no [apps.implementer] table`). The advisory reviewer stays off
in `config.toml`; this repository's overlay turns it on with `review_policy.advisory_reviewer =
"claude-reviewer"`.

- **One key, one role.** A key may name agent and role in full, `<kind>-implementer` or
  `<kind>-reviewer`, where `<kind>` is the agent's `kind`. Such a key serves that role only:
  `roles.implementer`, the values of `[roles.implementers]` and the `impl:` labels take
  implementer keys; `roles.reviewers` and `review_policy.advisory_reviewer` reviewer keys.
  `preflight` and `conclave`, read-only as a review, take a reviewer key too, never an
  implementer key (ADR 0005, D6, precisation of 2026-11-21, #499): `preflight =
  "codex-reviewer"` runs the readiness check with the app and the model of `codex` before.
  `roles.supervisor` as an agent key takes no key with a role: with the keys by role the
  supervisor is the table of [the supervisor app](#the-supervisor-app). A key used in a role it
  does not name stops devloop at startup. A key without a
  role (`claude`, the keys before the migration) serves the roles it is given, as before; it may
  not be both a reviewer and a key that implements.
- **Declared app.** An agent signs with `[apps.<app>]` of its `app`, or without `app` with the
  table of its key, as before; without such a table, with the ambient `gh` login. Only a
  `<kind>-implementer` key may declare `app = "implementer"`, and several may; an implementer
  key signs with the implementer app or with the ambient login, never with an agent's app. No
  agent declares `dispatcher`, `merger` or `supervisor`. Every other app belongs to one agent
  only; an app no key declares is allowed only for devloop's own apps and for `claude`, `codex`
  and `agy`, whose tables stay to read the records they signed. A declared app without its table
  stops devloop at startup.
- **Records.** The fixes and syncs of a PR count when the app of its implementer's key wrote
  them; a review, a readiness check or a conclave's record never counts when written for a key
  that signs with a role app. `scripts/agent-token.py` refuses `implementer`, as it refuses
  `dispatcher` and `merger`. The records of before name `claude`, `codex` and `agy`: they are
  read as they are, with the app of that name, and never rewritten; the daily summary counts a
  review of `codex` when `codex-reviewer` is configured.
- **Conflicts by agent, never by key.** A reviewer is skipped, at level 1 and at level 2, when
  it is the same agent in effect as the PR's implementer (at level 2 as any author of the PR):
  the same `kind`, the same `model` or the same provider
  ([Author and reviewer independence](#author-and-reviewer-independence)), as the profile of the marker records
  them, and the models of the agent configured under the implementer's key. The provider is the
  one the agent or the fallback declares (`provider`), else the one the prefix of the model's
  name gives (`claude-` Anthropic, `gpt-` OpenAI, `gemini-` Google), and a model with another
  prefix and no declared provider is compared only by `kind` and `model`. So neither
  `claude-reviewer` nor agy run with a Claude model reviews the code of `claude-implementer`.
  At level 2 this is stricter than the quorum rule (ii) of D8, which admits one reviewer of the
  authors' provider: that rule replaces this check with `review_policy.provider_quorum`
  ([Reviewers by provider and the third reviewer](#reviewers-by-provider-and-the-third-reviewer)),
  off by default. A PR whose
  implementer has no profile and no configured key has no reviewer at level 1, and goes to the
  operator. The pool is no longer refused in the configuration because of the implementer's key.
  The check on the PRs of the supervisor's agent compares the agent in the same way, with
  `roles.supervisor` as an agent key too ([The supervisor app](#the-supervisor-app)). The
  reviewer the PR marker records is the first of the pool that is not the implementer's agent.
- **Fallback models of a reviewer.** The same check applies, at both levels, to every model a
  reviewer's turn actually runs, fallbacks included: a model that is the same agent in effect
  as an author of the PR (at level 1 the implementer, as the selection reads it) is skipped
  without running, and when no model of the chain is left the turn fails without a review. At
  level 2 the model must also stay independent by tuple of the authors and distinct from the
  other reviewers of the round, as before.
- **Choice of the implementer** (D7; ADR 0012, P12-2). At the takeover of an issue, in order:
  the dispatcher's `agent-choice` record in effect, written for a `/devloop agent implementer`
  command or an `impl:<kind>` label
  ([The command `/devloop agent implementer`](#the-command-devloop-agent-implementer)); else
  the runtime default of the project (P12-5,
  [The runtime default of the project](#the-runtime-default-of-the-project)), which takes the
  place of the area map too; else the area labels of `[roles.implementers]` (`"<label>" =
  "<implementer key>"`, empty by default); else `roles.implementer`. The `impl:` labels are the projection of that record, and
  the takeover does not read them. An area label counts only while the issue has it and its
  latest `labeled` event comes from a trusted user, or from the supervisor on an issue opened by
  a trusted user or by one of devloop's apps, as for the priority labels (#178); any other is
  ignored. The takeover checks the record in effect again: an implementer no longer configured,
  or the same agent as `preflight`, and area labels that lead to different implementers, send
  the issue to the operator (`configuration`), without a takeover. The key chosen is in the
  `request` record of the ledger and in the PR marker, and a choice made later does not change
  the implementer of an open PR: its fixes and syncs run with the key of its marker.
- **One function for the constraints** (ADR 0012, P12-1). The takeover, the selection of the
  reviewers and the review turn evaluate the constraints of the choice with one function
  (`devloop/choice.py`), with the data each of them used before and the same outcomes and texts:
  the table is in the guide,
  [Choose who works on an issue or a PR](guide.md#choose-who-works-on-an-issue-or-a-pr).
- **Startup.** Before `tick` and `run` devloop moves the memory of the unavailable models to the
  keys by role ([Memory of unavailable models](#memory-of-unavailable-models)), then stops when
  an open devloop PR (of this repository, by a trusted user or one of devloop's apps, on a devloop
  branch) has a marker whose implementer or reviewer is not a configured key, or a key of the
  other role, and when the open PRs cannot be read. Nobody else's PR can stop devloop.
- **An overlay written before** (#499). A local overlay that still has a table of a key of before
  (`[agents.agy]`, `[agents.codex]`, `[agents.claude]`) beside its key by role stops devloop at
  startup with `agents.agy: the agents have keys by role: rename [agents.agy] of the local
  overlay to [agents.agy-reviewer] …`; a value that names a key of before no longer configured
  (`preflight = "codex"`, `conclave`, `roles.implementer`, `roles.reviewers`,
  `roles.supervisor`, `review_policy.advisory_reviewer`) with `preflight: unknown agent 'codex':
  the agents have keys by role, use 'codex-reviewer' …`. Both name the step of
  `ops/host/migrate.md`, "Chiavi per ruolo su un host attivo". The pin of a copy checks its
  configuration with the overlay, so the same error stops the pin, and the copy in use stays.

#### The command `/devloop agent implementer`

Since P12-2 of [ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md#38-il-piano) the
implementer of one issue is chosen with a command or a label, and the dispatcher's
`agent-choice` record on the issue ([protocol](protocol.md#agent-choice-records)) is the only
data the takeover reads for it.

- **The command.** `/devloop agent implementer <value> [reason]`, as the first line of a comment
  on the issue (after the attribution header). `<value>` is the kind of an implementer
  (`codex`, for the key `codex-implementer`), its whole key (`codex-implementer`), or `default`,
  which removes the choice: the takeover then chooses as for any issue, with the area labels and
  `roles.implementer`. The reason is the rest of the line and the lines below. A key that does
  not follow `<kind>-implementer` (such as `claude-findings`) is not chosen for an issue. On an
  open PR the same command changes the implementer of that PR
  ([The implementer of an open PR](#the-implementer-of-an-open-pr)).
- **One agent.** A command whose reason begins with the name of an admitted implementer (its
  kind or its whole key: `roles.implementer`, the keys of `[roles.implementers]`, every
  `<kind>-implementer`) is refused at once, before any constraint, and so is a value with a
  comma: `/devloop agent implementer codex claude` is not read as "codex, because claude".
- **The constraints.** At the next tick the dispatcher checks the choice with the constraints of
  the takeover ([Choose who works on an issue or a PR](guide.md#choose-who-works-on-an-issue-or-a-pr)):
  the key serves the role, the agent is configured, it is not the same agent as `preflight`. A
  choice that breaks one is refused, with why, and the record in effect does not change. The
  takeover checks the record in effect again, with the outcome of before.
- **The labels.** The `impl:` labels are the projection of the record in effect: the dispatcher
  adds the label of the agent chosen, creating it when the repository lacks it, and removes the
  other `impl:` labels. An `impl:<kind>` label added by whoever may choose is a request with
  source `label`, checked in the same way; the latest event, command or label, decides. A
  refused label is removed; the label of anyone else is no request and is removed; the label of
  the choice in effect removed by anyone else is added back; removed by whoever may choose, it
  counts as `default`.
- **Who may choose.** The trusted users, and the supervisor on the issues where its labels count
  (an issue of a trusted user or of one of devloop's apps). The command of
  anyone else is ignored and only logged (`issue #N: ignored /devloop agent by <login>: the
  author may not choose the implementer of this issue`), as for `capacity`.
- **When it holds.** At the takeover: a choice made later does not change an implementation
  already started nor an open PR, which keep the implementer of their marker.
- **The labels of before.** The migration is made once, at the first tick of the dispatcher with
  the command: its time is kept in `<state_dir>/agent-choice-start.json`, so that a restart does
  not make it again. For an issue without any `agent-choice` record, the `impl:` labels it had
  before the second of that time, each counted by the rules of before (its latest `labeled` event
  comes from whoever may choose), are requests with source `label`, oldest first, checked like any
  other; the answer says that the label of before counts as the choice. Every label event of that
  second or later is a request like any other, replayed in its order, even while the issue has no
  record yet: GitHub writes the time to the second, so an event of that second may come after the
  first answer.
- **The order.** The requests of an issue are answered in the order of its timeline, comments and
  label events together: within the same second too, the later of a command and a label decides.
- **When it is read.** At each tick, before the snapshot. At the first tick of the process: the
  ready issues, those with an `impl:` label (of the repository, of the implementers configured,
  or seen on a ready issue), and every open issue whose comments hold a `/devloop agent` command
  or an `agent-choice` record, so that a command written while devloop was stopped is answered,
  however long ago. Then: the issues with a `/devloop agent` comment written or edited since the
  previous read (with a margin of 5 minutes); the open issues updated since then (GitHub's
  `since`, with the same margin) whose `impl:` label events are not answered yet, even when their
  labels end as they were, such as a label added and removed between two ticks; and those not
  answered because of an error of GitHub. The takeover answers the issue it takes first. A dry
  run answers nothing.

The answers, in the project's [language](#language-of-the-texts), each with its `agent-choice`
record; every one says the scope, `only #<issue>` («solo per #N»):

| Case | Title | Text |
|---|---|---|
| Chosen | `Implementer of this issue: <key>` | `<who> chose it with /devloop agent implementer of <time>` (or `with the label impl:<kind>`, or for a label of before `the label … which chose the implementer before the /devloop agent command, counts as this choice`), `Scope: only #N`, the label that shows it, and that an implementation already started and an open PR keep their implementer |
| Default | `Implementer of this issue: the default` | `<who> chose it with …` or `<who> removed the label impl:<kind> of the choice in effect`, `Scope: only #N`, and that the takeover chooses with an area label or `roles.implementer` |
| Refused | `Choice of the implementer refused` | `The command /devloop agent implementer` (or `The label impl:<kind>`) `of <who> of <time> does not change the choice: <why>. Scope: only #N. The choice in effect stays <key or the default>` |

`<why>` is one of: the reason begins with the name of an admitted agent, with the form to write
(`the implementer is one agent only`); the value names more than one agent; the command is not
complete; a role other than `implementer`; a key not of the form `<kind>-implementer`; `<key> is
not configured`; `<key> is the same agent as the readiness check`; a later choice already
replaced it (a command read after a later event). The reason of the command follows (`Reason:
…`), and the `impl:` labels devloop removed (`devloop removed the impl: labels that do not show
the choice in effect: …`). A label the projection creates has the description `Implementer of
the issue: <key> (/devloop agent implementer)`.

#### The implementer of an open PR

Since P12-6 of [ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md#35-quando-la-scelta-vale-d9-d10)
(D9 (b)) the implementer of an open PR can change: its fixes, the fixes asked with `/devloop fix`
and its syncs are made by the implementer in effect, that of the latest change recorded on the
PR, or else that of the PR marker. The dispatcher's `agent-choice` records of the implementer on
the PR ([protocol](protocol.md#agent-choice-records)) are the only data it reads for it.

- **The command.** `/devloop agent implementer <value> [reason]` on the PR, with the grammar and
  the refusals of an issue ([above](#the-command-devloop-agent-implementer)): the kind, the whole
  key or `default`, which goes back to the implementer of the PR marker; one agent only. A
  command for a role other than the implementer or the reviewers is refused.
- **Who may change it.** Only the trusted users (D8 (a)): the command of the supervisor, of the
  coordinator or of anyone else is ignored and only logged (`PR #N: ignored /devloop agent
  implementer by <login>: only the trusted users change the implementer of a PR`). There are no
  `impl:` labels on a PR: the record is the only source.
- **The constraints, when it is written.** Those of the implementer of an issue (the key serves
  the role, the agent is configured, it is not the same agent as `preflight`); not the agent
  already in effect; and, when a set of reviewers is chosen for the PR (or carried from its
  issue), that set must still be enough for the level of the PR's head with the new implementer
  among the authors, as the next round will check it. Without a set of its own the change holds
  even when no reviewer of the pool would be independent of every author: the answer says so,
  and the next round goes to the operator, as for any PR without enough reviewers.
- **The order.** The commands for the implementer and the choices of the reviewers of the PR
  (commands and `rev:` labels) are answered in the order of its timeline, each with what the
  choices before it left: a change of the implementer is checked with the set of reviewers in
  effect at its command, and a choice of the reviewers written after a change with the new
  implementer among the authors.
- **The constraints, at its use.** Before each fix and each sync the implementer chosen is
  checked again with the constraints of the implementer, after any change, `default` included
  (the implementer of the marker, back by a choice): one no longer configured, or that has
  become the same agent as `preflight`, sends the PR to the operator as `configuration`
  (`The implementer of the PR (<key>), chosen with /devloop agent implementer, no longer meets
  the constraints of the implementer: …`). The reviewers are checked at each round, as always.
- **When it holds.** From the next fix or sync, never during a turn: a PR an action is running on
  is read again at the next tick after it, and the turn already running keeps its agent.
- **The authors.** The marker keeps the initial implementer; each fix and each sync keeps the
  profile of who wrote it; each change keeps the key and the profile of the implementer it
  replaced (its profile as configured now, or, for a key no longer configured, the latest one
  a record of the PR keeps of that same implementer: the marker, when it is the marker's, a fix
  or a sync written while it was in effect, a change before that replaced it; `null` when none
  does, never the profile of another implementer). No change removes a profile: every one of
  them is an author of the PR, at every level ([Review level and policy receipt](#review-level-and-policy-receipt)). The
  fixes and the syncs of the PR count when written by any of its implementers, that of the marker
  or one a change chose. Their turns in the [PR receipt](protocol.md#pr-receipt) count only
  when run by the implementer in effect when they started (#834): one outside its period
  blocks the promotion.
- **`devloop status`** shows the implementer in effect, with source `command`, scope only the
  PR, and the marker's it replaced; and a line when the implementer chosen is no longer
  configured ([Implementer and reviewers in `devloop status`](#implementer-and-reviewers-in-devloop-status)).

The answers, in the project's language, each with its `agent-choice` record; every one says the
scope, `only #<PR>` («solo per #N»):

| Case | Title | Text |
|---|---|---|
| Changed | `Implementer of this PR: <key>` | `<who> chose it with /devloop agent implementer of <time>` (with `default`: `back to the implementer of the PR's marker`), `Scope: only #N`, `It replaces <key>, whose profile (<kind> <model> <effort>) this record keeps` (or `whose profile is not known: until it is, the independence of the reviewers of this PR cannot be verified`), that it holds from the next fix or sync, and that every implementer of the PR stays among the authors of its code; when the next round would have no reviewer, `Note: with <key> among the authors of the code, the next round of this PR would have no reviewer: …` |
| Refused | `Change of the implementer of this PR refused` | `The command /devloop agent implementer of <who> of <time> does not change the implementer: <why>. Scope: only #N. The implementer stays <key>` |

`<why>` is one of those of an issue, or: `<key> is already the implementer of this PR`; `with
<key> among the authors of the code, the next round of this PR would have no reviewer: …` (a set
of reviewers chosen for the PR no longer enough).

#### The command `/devloop agent reviewers`

Since P12-3 of [ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md#38-il-piano) (#784) the
reviewers of one issue or one PR are chosen with a command or with the labels, and the
dispatcher's `agent-choice` records of the reviewers on the issue or the PR
([protocol](protocol.md#agent-choice-records)) are the only data the selection reads for it.

- **The command.** `/devloop agent reviewers <value> [reason]`, as the first line of a comment on
  the issue or the PR (after the attribution header). `<value>` is a reviewer (its kind, `codex`,
  for the key `codex-reviewer`, or its whole key), a list of them separated by commas without
  spaces (`codex,agy`), or `default`. The list is the whole set and replaces the one in effect;
  `default` removes the set and every `rev:` label, and the rounds choose from `roles.reviewers`
  again. The reason is the rest of the line and the lines below. On a PR a command for the
  implementer changes it ([The implementer of an open PR](#the-implementer-of-an-open-pr)), and
  one for any other role is refused.
- **A list with spaces.** A command whose reason begins with the name of an agent (the kind or
  the whole key of a reviewer of the pool or of any other agent configured) is refused at once,
  before any constraint, and the answer proposes the list with a comma:
  `/devloop agent reviewers codex claude` is refused with `/devloop agent reviewers codex,claude`.
- **The labels.** A `rev:<kind>` label added by whoever may choose adds `<kind>-reviewer` to the
  set in effect, or opens one; removed, it removes it; without the last one the choice goes back
  to the default. A new label does not replace the others. Commands and labels apply in the order
  of their events: a command starts again from a whole list, the labels after it change it. The
  labels show the record: the dispatcher adds those of the set, creating them when the
  repository lacks them, and removes the others, the labels of anyone else included; while a set
  is pending they show the pending set.
- **The constraints of each reviewer.** Each reviewer added is in the pool (`roles.reviewers`), is
  configured, does not sign with a role app, and is not the same agent as an author: on a PR
  every author, at every level since P12-6 (the implementer of the marker, of every fix and sync,
  each implementer a change replaced and the one in effect), as `_select` reads them (on an
  issue, the implementer its takeover would choose now). A label that breaks one is
  refused with why and removed, and the other events of the tick stay; a command with such a
  reviewer is refused whole.
- **The sufficiency.** The whole set must give as many reviewers as the level that meet every
  constraint together: distinct, independent of the authors, `provider_quorum`. On a PR the level
  is that of the receipt of its pushed head, before the first round too: the default of the
  project, 2 with the `reviews:2` label of a trusted user or with a sensitive path in its diff,
  and the highest one already recorded on the PR (level 0 does not count: a set is checked at
  level 1 at least). On an issue it is the default of the project, and the round of its PR
  checks the set again. A command
  whose list is not enough is refused (`the list is not enough for level <N>: …`). A set built
  with the labels that is not enough yet stays **pending**: a record with outcome `pending`, the
  record in effect unchanged, the labels kept, and the answer says what is missing (`at level 2 a
  second reviewer is needed, distinct from <key> and independent of the authors of the code`). The
  next `rev:` label reads it again: `rev:codex` and then `rev:agy` at level 2 form the pair. A
  command, or the removal of the labels that form it, closes it. While a set is pending the rounds
  use the record in effect, or the default.
- **Who may choose.** On an issue, the trusted users and the supervisor where its labels count (an
  issue of a trusted user or of one of devloop's apps); on a PR, only the trusted users; never
  the coordinator. The command of anyone else is ignored and only logged (`#N: ignored /devloop
  agent by <login>: the author may not choose the reviewers here`).
- **When it holds.** From the next round (ADR 0012, section 3.5): the round open keeps the
  reviewers of its receipt, and so do its promotion and its merge, so no approval is voided; the
  receipt of each round records the set it chose from (`choice`, outside the binding fields,
  [Review level and policy receipt](#review-level-and-policy-receipt)). A new round, also on the
  same head (`/devloop rereview`, a base that touched the PR), chooses from the set in effect.
  The choice of an issue passes to its PR when it opens, in the field `reviewer_choice` of the PR
  marker ([protocol](protocol.md#pr-marker)); a choice on the PR replaces it, `default` included.
  The version of the policy stays that of the pool (D7 (b)): the choice changes neither the
  version nor the receipts of the other PRs.
- **At the round.** The set is checked again with the data of the round, and only its reviewers
  still in `roles.reviewers` count: one the operator removed from the pool after the choice no
  longer reviews, even if still configured. A set no longer enough (the level rose, a fix added
  an author, a reviewer left the pool) gives no reviewers, and the PR goes to the operator as
  `review_level`, as before.
- **The findings of a reviewer left out.** The open findings of a reviewer that the set leaves
  out of a round stay open and go to the fix as any other. The reviewers of the round are told
  ("Reviewers no longer among the reviewers of this PR"), judge them as their own (one left
  `unresolved` keeps them from approving), and close them together when each marks them
  `resolved` or `withdrawn` in the same round, as the findings of the
  [findings-only reviewer](#findings-only-reviewer) (D10 (a)). Its owner still closes them if it
  reviews again. An open finding never brings the reviewer left out back to the round.
- **When it is read.** On an issue, with the implementer's choice, at the same reads (see
  [above](#the-command-devloop-agent-implementer)). On a PR, at each tick after the snapshot: the
  PRs with a `/devloop agent` comment written or edited since the previous read, those whose
  `rev:` labels are not those the previous read left, the open PRs updated since then (GitHub's
  `since`, with the margin of the issues) whose `rev:` label events are not answered yet, even
  when their labels end as they were, such as a label removed and added back between two ticks,
  those not answered because of an error of GitHub or of the read of the diff, and every PR the
  first time the process sees it. On a PR, as on an issue, the requests are answered in the order
  of its timeline, comments and label events together: within the same second too, the later of
  a command and a label decides. A dry run answers nothing.

The answers, in the project's [language](#language-of-the-texts), each with its `agent-choice`
record; every one says the scope, `only #<N>` («solo per #N»):

| Case | Title | Text |
|---|---|---|
| Chosen | `Reviewers of this issue: <keys>` (or `of this PR`) | `<who> chose them with /devloop agent reviewers of <time>` (or `<who> added the label rev:<kind>`, `<who> removed the label rev:<kind>`), `Scope: only #N`, the labels that show it, and, on an issue, that the choice passes to its PR when it opens, on a PR, that it holds from the next round and voids no approval |
| Default | `Reviewers of this issue: the default` | `<who> chose them with …`, `Scope: only #N`, and that each round chooses from `roles.reviewers` |
| Pending | `Reviewers of this PR: a set pending` | `<who> added the label rev:<kind>`, `Scope: only #N. The set <keys> is not enough yet: <what is missing>. The choice in effect does not change and stays <keys or the default>` |
| Refused | `Choice of the reviewers refused` | `The command /devloop agent reviewers` (or `The label rev:<kind>`) `of <who> of <time> does not change the choice: <why>. Scope: only #N. The choice in effect stays <keys or the default>` |

`<why>` is one of: the reason begins with the name of an agent, with the list to write; the
command is not complete; a role other than `implementer` or `reviewers` on a PR; a key not of
the form `<kind>-reviewer`; `<key> is not among the admitted reviewers (roles.reviewers)`; `<key>
is not configured`; `<key> signs with a role app`; `<key> is the same agent as the implementer,
or as another author of the code`; `<key>
is the same agent as an author of the code, or not independent of one`; the independence cannot
be verified; the list is not enough for the level; a later choice already replaced it. The reason
of the command follows (`Reason: …`), and the `rev:` labels devloop changed. A label the
projection creates has the description `Reviewer of the issue or the PR: <key> (/devloop agent
reviewers)`.

#### The runtime default of the project

Since P12-5 of [ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md#34-il-default-a-runtime-d5-d6-d7)
the same command, written on the issue of the [daily summary](guide.md#daily-summary)
(`[report] issue`), chooses the implementer or the reviewers **of the whole project**, without the
overlay and without a restart:

```text
/devloop agent implementer codex <reason>
/devloop agent reviewers codex,agy <reason>
/devloop agent implementer default
```

- **Where and for what.** Only on `[report] issue`; without it the command does not exist, and
  no runtime default applies (a file of before stays, and applies again, under the rules below,
  when `[report] issue` is set again). Only the implementer and the reviewers have one (D11 (a)):
  a command for another role is refused. A `/devloop agent` command on that issue is never a
  choice of the issue itself.
- **The grammar** is that of the command on an issue: the kind or the whole key, the reviewers as
  a list with commas and without spaces (the whole set, used in the order of the pool), `default`
  to go back to the configured default, a reason on the rest of the line and below. A reason that
  begins with the name of an admitted agent is refused at once (clarification 3).
- **Who.** Only the trusted users (D8 (a)). A command of anyone else, the supervisor and the
  coordinator included, is ignored and only logged (`agent defaults: #<N>: ignored /devloop agent
  by <login>: …`).
- **The precedence** (clarification 1): the choice for the issue or the PR, then the runtime
  default, then (for the implementer) the area map `[roles.implementers]`, then the configured
  default. The runtime default of the implementer takes the place of the area map: an issue with
  an area label goes to it too, and the answer lists the areas it replaces.
- **The constraints.** A runtime default is refused as the configuration would be at startup,
  with the one function of the constraints (`choice.check_default`, which calls `choice.check`):
  an implementer among those admitted (`roles.implementer`, the keys of `[roles.implementers]`,
  every `<kind>-implementer`), configured and not the same agent as `preflight`; reviewers of the
  pool `roles.reviewers`, none twice, configured, none signing with a role app. At the takeover
  and at the round the checks of each issue and PR stay, with the outcome of before
  (`configuration` to the operator at the takeover; a PR without enough reviewers, for the
  operator, at the round).
- **When it holds.** The implementer from the next takeover: an implementation already started
  and an open PR keep theirs. The reviewers from the next round of each PR without a choice of
  its own: an open round keeps those of its receipt, which records the set it chose from
  (`choice`, with source `runtime default`, [protocol](protocol.md#receipts)).
  The version of the policy does not change and no approval is voided (D7 (b)); the open
  findings of a reviewer the set leaves out are closed by the quorum, as for a set chosen for the
  PR.
- **The state** is `<state_dir>/agent-defaults.json`, never the overlay: for each role the
  keys, the scope (`project`), who, when, the id of the comment that asked for it, its reason,
  the number of the issue, and what it replaces, `replaces`: the configured default
  (`roles.implementer`, or the pool) and, for the implementer, the area map, as
  `[label, key]` pairs. It is written in one step (a temporary file and a rename), and the
  dispatcher reads it at each tick, as the live keys of the configuration. **Its cleanup:** the
  file is removed when no runtime default is left (both set back to `default`, or lapsed);
  `devloop gc` does not touch it. A file that cannot be read counts as without any runtime
  default, logged once: the configured defaults hold, and no command is answered until it can
  be read again, so that it is not written over.
- **The lapse** (D6 (b), clarification 1). At each tick, so at the first one after a restart, a
  runtime default lapses when the configured default of its role is no longer the one it
  replaced (`roles.implementer`, or the pool `roles.reviewers` with its order), when the area map
  of the configuration is no longer the one it replaced (the implementer), or when it names an
  agent no longer admitted, or that breaks a constraint of startup. The dispatcher marks it as
  lapsed in the state (`lapse`, with its cause), where it no longer applies, and says so in its
  log (`agent defaults: the runtime default of the <role> … lapsed (<cause>)`), in the journal
  and with a comment on `[report] issue`; then it removes it from the state. While the journal
  cannot take the lapse or that comment cannot be published (an error of the journal or of
  GitHub, a stop), the mark stays: each tick, a restart included, tries the journal (when it
  does not hold the lapse yet) and the comment (when it is not published yet) again, and
  answers no command before them; `devloop status` shows the runtime default as `lapsed`, its
  comment or journal event not recorded yet. A restart without these changes, such as a new pinned copy, keeps
  it. `devloop status` and a dry run never apply a runtime default that the next tick removes.
- **The journal.** Each change is an `agent_default` event of the
  [turn journal](protocol.md#turn-journal), as a change of a trust key, with the keys before and
  after. A command's change is written in the journal first, then in the state, where it
  applies: a change the journal cannot take is refused, and nothing changes. A change the
  journal holds for a command not answered yet (a stop between the two writes, or a state that
  could not be written) is completed at the next tick as recorded, without a second event; a
  command named by the state but missing from the journal is recorded before its answer.

The answers, in the project's [language](#language-of-the-texts), each with its `agent-default`
record ([protocol](protocol.md#agent-default-records)); every one says the scope, `the whole
project` («per tutto il progetto»):

| Case | Title | Text |
|---|---|---|
| Implementer | `Implementer of the whole project: <key>` | `<who> chose it with /devloop agent implementer of <time>. Scope: the whole project.`, that every issue taken from then on without a choice of its own goes to it, in place of the configured default and of the area map, with the areas it replaces (`area:docs → claude-implementer`, …), and that a choice for one issue still prevails |
| Reviewers | `Reviewers of the whole project: <keys>` | `<who> chose them with /devloop agent reviewers of <time>. Scope: the whole project.`, the configured pool they replace, and that an open round keeps its reviewers, no approval is voided and the version of the policy does not change |
| Default | `Implementer of the whole project: the configured default` (or `Reviewers …`) | who removed it and when, `Scope: the whole project.`, and the configured default that holds again |
| Refused | `Runtime default refused` | `The command /devloop agent <role> of <who> of <time> does not change the runtime default: <why>. Scope: the whole project. The runtime default of the <role> stays <keys or none>` |
| Lapsed | `Runtime default lapsed` | `The runtime default of the <role> <keys>, chosen by <who> at <time>, lapsed: <cause>. Scope: the whole project. The configured default holds again: <keys>` |

`<why>` is one of the refusals of the command on an issue (the reason begins with the name of an
agent, a list for the implementer, a key not of the form `<kind>-<role>`, the command not
complete), or: a role other than the implementer or the reviewers; `<key> is not among the
admitted implementers`; `<key> is not among the admitted reviewers (roles.reviewers)`; `<key> is
not configured`; the same agent as the readiness check; a role app; an agent listed twice; a
later command already answered; the change cannot be recorded in the journal or in the state of
devloop (the log says why: the published text names no path). The reason of the command follows
(`Reason: …`).

#### The labels of the agents

Since P12-4 of [ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md#33-le-label-degli-agent-configurati-d4)
(D4 (a) and (c)) `devloop setup` creates, besides devloop's other labels, one label for each
agent admitted to a role chosen for an issue or a PR, the default's included:

| Label | For | Color | Description |
|---|---|---|---|
| `impl:<kind>` | each key of the form `<kind>-implementer` among `roles.implementer`, the keys of `[roles.implementers]` and every `<kind>-implementer` | `5319e7` | `Implementer of the issue: <key> (/devloop agent implementer)` |
| `rev:<kind>` | each key of the form `<kind>-reviewer` of `roles.reviewers` (or `roles.reviewer`) | `1d76db` | `Reviewer of the issue or the PR: <key> (/devloop agent reviewers)` |

A key of another form (a key without a role, or `claude-findings`) has no label: no such key is
chosen for an issue. The descriptions are in the project's
[language](#language-of-the-texts); the names never change. The projection of a choice creates
the label of an agent configured after the last `setup`, with the same description; neither
`tick` nor `run` creates them at startup. `setup` lists them in its `labels ready:` line.

**An agent removed from the configuration.** Its label stays: devloop deletes none, and renames
none of the agents'. `setup` gives every `impl:` or `rev:` label of the repository that names an
agent no longer admitted to its role (by kind, `impl:codex`, or by whole key,
`impl:codex-implementer`) the description `Implementer of the issue: <kind>, agent not
configured` (or `Reviewer of the issue or the PR: <kind>, agent not configured`), with the color
above, and says so in its log: `labels: the labels of agents not configured <names> stay, with
their description updated`. A label with those prefixes that names no agent is left alone. The
issues and PRs that have the label keep it, and their choice in effect does not change: at the
takeover an implementer no longer configured sends the issue to the operator as
`configuration`, and at the round only the reviewers still in `roles.reviewers` count, as
before.

`devloop status` warns of the labels of the admitted agents the repository lacks, in one line:

```text
agent labels: missing impl:codex, rev:agy, of the admitted agents: `devloop setup` creates them, and so does the first choice that names the agent
```

and lists the choices that name an agent no longer admitted (next section).

#### Implementer and reviewers in `devloop status`

Since P12-1 of [ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md#38-il-piano) `devloop
status` shows, after the queue of the ready issues, one `agents of` line for each ready issue, in
start order, and one for each open devloop PR, with the implementer and the reviewers in effect, the
source of each choice and its scope: `only #<issue>` for a choice that holds for that issue or PR
only, `whole project` for one that holds for the whole project. The sources are `command` (a
`/devloop agent implementer` command) and `label` (an `impl:<kind>` label), both the
dispatcher's `agent-choice` record of the issue with the issue as scope (P12-2), `area` (an area
label of `[roles.implementers]`), `runtime default` (the
[runtime default of the project](#the-runtime-default-of-the-project), P12-5) and `default`
(`roles.implementer`, `roles.reviewers`), the last three with the whole project as scope. Before
these lines, one line for the runtime default of each role, with its scope (clarification 2): the
one in force with who chose it and what it replaces, one that lapses at the next tick with why,
or none. After the line of a ready issue, one line for each `impl:` label without the record
that chooses it and for a record in effect without its label, which the next tick settles:

```text
runtime default of the implementer: codex-implementer, scope whole project, by brushtyler at 2026-12-03T09:00:00Z on #256, replaces roles.implementer claude-implementer and the areas area:docs → claude-implementer
runtime default of the reviewers: none, scope whole project: the configured default holds
agents of issue #12: implementer codex-implementer, source command, scope only #12; reviewers from the pool codex-reviewer, agy-reviewer, source default, scope whole project: each round of the PR chooses among them
issue #12: label impl:claude without an agent-choice record that chooses it: the next tick reads it as a request, or removes it
issue #12: the agent-choice record chooses codex-implementer (source command, scope only #12) without its label impl:codex: the next tick adds it
agents of issue #15: implementer not determined, to the operator at the takeover: <why>; reviewers from the pool …
agents of PR #34 (issue #10): implementer claude-implementer, source default, scope whole project; reviewers agy-reviewer (level 1, round 2), source default, scope whole project
agents of PR #31 (issue #8): implementer claude-implementer, source not available; reviewers not chosen yet: the first round chooses them on the diff of the PR, from the pool codex-reviewer, agy-reviewer, source default, scope whole project
```

- **A ready issue.** The implementer is the one its takeover would choose now, with the
  `agent-choice` record in effect and the area labels that count (those of the trusted users,
  and of the supervisor where its labels count), or why
  the takeover would send it to the operator as `configuration`, with the text of that
  escalation, in the project's [language](#language-of-the-texts). The reviewers are the pool in
  order: each round of the PR chooses among them on the diff of the PR, so the pool is not
  necessarily who will review.
- **An open PR.** The implementer is the key of its marker, with the source and the scope the
  marker records (`implementer_choice`, [protocol](protocol.md#pr-marker)); a PR opened before
  P12-1 records none, and its source is `not available`: it is never deduced from the labels or
  the configuration of now, which may have changed since the takeover. After a change of the
  implementer of the PR (P12-6, [The implementer of an open PR](#the-implementer-of-an-open-pr))
  it is the implementer in effect: `implementer codex-implementer, source command, scope only
  #34, in place of the marker's claude-implementer (1 change)`. The reviewers are those
  of the receipt of its latest round, with its level; before the first round, none is chosen
  yet.
- **The reviewers chosen** (P12-3). With a set chosen for a ready issue, its line says
  `reviewers from the set <keys>, source <command|label>, scope only #<issue>`; with one in
  effect on a PR, its line ends with `next round: reviewers from the set <keys>, source …, scope
  only #<N>`, the issue's number when the marker carried it from the issue. Then the lines of
  `reviewerchoice.status_lines`: the set in effect (`reviewers of PR #34: codex-reviewer,
  agy-reviewer, source command, scope only #34`, or, carried from the issue, `…, carried into the
  PR's marker`), the set pending with what it lacks (`reviewers of PR #34: set codex-reviewer
  pending: at level 2 a second reviewer is needed …; the rounds use the set in effect`), and a
  line for each `rev:` label without the record that shows it and for each label of the records
  that is missing, which the next tick settles. Without a set of their own, with a runtime
  default of the reviewers (P12-5) the line of a ready issue says `reviewers from the set <keys>,
  source runtime default, scope whole project`, and that of a PR ends with `next round:
  reviewers from the set <keys>, source runtime default, scope whole project`.
- **The choices of agents no longer configured** (P12-4). After all the lines above, one line
  for each open issue and each open devloop PR whose choice in effect names an agent no longer
  admitted: the ready issues and the PRs above, and every other open issue, whatever its
  labels: the `impl:` and `rev:` labels project the set pending, and a choice still in effect
  may name an agent whose label the issue no longer has (a pair at level 2 with one of its
  labels removed). For an issue, the implementer of its `agent-choice` record and the
  reviewers of its set; for a PR, the implementer its latest change chose (P12-6, #834; not
  the marker's, without a change) and the reviewers of its set:

  ```text
  issue #12: its choice names the implementer codex-implementer, which is not configured: the takeover does not apply it and sends the issue to the operator as configuration
  PR #34: its choice names the implementer codex-implementer, which is not configured: the next fix or sync does not run it and sends the PR to the operator as configuration
  PR #34: its choice names the reviewers agy-reviewer, not configured in roles.reviewers: the rounds leave them out, and a set left without enough reviewers goes to the operator as before
  ```

Nothing in these lines is a decision: they read what the takeover and the round decide. The
ready issues need one more read of GitHub each, their history, as at the takeover, and every
other open issue one, its comments.

### Reviewers by provider and the third reviewer

ADR 0005, P5-5 (#409): the reviewers are excluded by the agent in effect and its provider, and
claude becomes the third reviewer of the pool, as a reserve. **Off by default** (D10):
`[review_policy] provider_quorum = false`, and the reviewers are chosen as in
[the keys by role](#the-implementer-app-and-the-keys-by-role).

- **Declared provider** (D8, option (c)). Every agent and every fallback model may declare who
  makes its model: `provider = "anthropic"` in `[agents.<key>]`, and `provider` in each entry of
  `fallback_models`, which never inherits the agent's (agy may fall back on a Claude model). It is
  read lowercase. A table of the known prefixes of the model names (`claude-` Anthropic, `gpt-`
  OpenAI, `gemini-` Google) is the check: a model with one of them declared with another
  provider, or an empty provider, stops devloop at startup, with the rules on or off. Without a
  declared provider devloop reads it from that prefix, as before. A declared provider is in the
  profile of the markers and the receipts (`provider`) and in the policy version: declaring one
  voids the approvals of the open PRs, as any change of the pool does. Without any declared
  provider the version is the one before.
- **Turning it on.** `provider_quorum = true` requires the provider of every agent and of every
  fallback model (`agents.<key>.provider: required with review_policy.provider_quorum` stops
  devloop otherwise), and enters the policy version. Both keys may be set in the local overlay.
  The rules then apply at both levels, to every PR, and replace the exclusion of the same agent:
  - **Independent by tuple** of every author of the PR, at level 1 too: the implementer, every
    fixer, every sync with conflicts and the models of the agent configured under the
    implementer's key, as at level 2. Another GitHub identity and another `(kind, model,
    effort)`. The kind alone no longer excludes: `claude-reviewer` with Sonnet may review the
    code of Opus.
  - **Quorum rule (ii)** of D8: at level 1 the only reviewer is of a provider other than every
    author's; at level 2 at least one of the two is, and the two are distinct as before. A
    provider that is not known, the reviewer's or an author's, is never another one. Level 1
    takes the PR's recorded reviewer, then the pool; level 2 the first valid pair of the pool, in
    configuration order. Without one, the PR goes to `agent:needs-operator` as before.
  - **Every model a turn runs**, fallbacks included, keeps the same rules: independent by tuple
    of the authors, distinct from the round's other reviewers, and the quorum rule on the round
    with that model in it (the reviewers not yet run counted with their configured model). A
    model that breaks them is skipped without running; when none of the chain is left the turn
    fails without a review (`tool_failure`). A fallback model is also never of an author's
    provider, whatever the quorum (D8, "Fallback dello stesso fornitore"): on a PR implemented
    by claude, agy does not fall back on a Claude model even when codex already gives the round
    another provider. Only a reviewer's primary model is subject to the quorum rule alone. The
    authors are those of the selection, with every model of the implementer's chain. The same
    ban without the quorum rule, at both levels, the check at startup and the providers recorded
    for the fallbacks the implementer and the fixers ran are `fallback_provider_ban` (P5-6,
    [No fallback on the authors' provider](#no-fallback-on-the-authors-provider)).
  - **The reviewer the marker records** is the first of the pool of another provider and
    another tuple than the implementer's models.
- **Unavailable reviewer.** When a **new round** chooses its reviewers, a reviewer whose whole
  chain is remembered unavailable ([Memory of unavailable models](#memory-of-unavailable-models):
  by quota group for every agent, even without `fallback_models`, at every configuration with or
  without `provider_quorum`, ADR 0010, section 3.3, #1090; and by per-model memory with
  `provider_quorum` for agents with `fallback_models`) is skipped, and the next valid one of the
  pool takes its place, respecting quorum, independence and roles (`choice.check`). It is never
  skipped when it owns an open finding of the PR, which only it may close in
  a later review: the groups that keep the owners of the open findings come first. When every
  valid group has an unavailable reviewer, the first is kept and its turn fails as
  `tool_failure`, as before. A reviewer is never replaced in the middle of a round: until the
  round ends, the receipt keeps the reviewers it recorded while they still meet the rules, so a
  promotion or a merge recomputes the receipt the round was approved with, whatever the memory
  says by then. The promotion reads the round from the records it applies, not only from the
  snapshot: with parallel reviewers a round that chose another pair than the previous one ends
  in the same action, and is promoted with its own pair. The log names the skipped reviewer.
- **The third reviewer** (D8). `claude-reviewer`, kind `claude`, with a model other than the
  implementer's (Sonnet 5.5 against Opus 5.5), last in the pool, signing with `claude-agent`
  (`app = "claude"`). It needs the keys by role and, for a supervisor run by claude, the
  supervisor's role app: before the migration `claude-agent` also signs the implementer's work,
  and a key of before beside it stops devloop at startup. It reviews
  only when one of the first two is missing, unavailable or not independent, and at level 2 a
  PR of claude only beside a reviewer of another provider. `config.toml` has it since #499, with
  every provider declared; the rules stay off there, and this repository's overlay turns them on with
  `provider_quorum = true`. With them, a level 2 PR of `claude-implementer` whose new round finds
  every model of `agy-reviewer` remembered unavailable is reviewed by `codex-reviewer` and
  `claude-reviewer`; with agy available, by `codex-reviewer` and `agy-reviewer`. Without them
  `claude-reviewer` is the same agent as `claude-implementer` and never reviews its code. The
  configuration of `config.toml`, with the rules on:

```toml
[review_policy]
provider_quorum = true

[roles]
implementer = "claude-implementer"
reviewers = ["codex-reviewer", "agy-reviewer", "claude-reviewer"]

[agents.claude-implementer]   # the table of [agents.claude]
app = "implementer"
provider = "anthropic"
# ...
[agents.codex-reviewer]       # the table of [agents.codex]
app = "codex"
provider = "openai"
# ...
[agents.agy-reviewer]         # the table of [agents.agy]
app = "agy"
provider = "google"
fallback_models = [
    { model = "gemini-4-hydrogen-high", model_label = "Gemini 4 Hydrogen", provider = "google" },
]
# ...
[agents.claude-reviewer]      # the table of [agents.claude], with Sonnet
app = "claude"
provider = "anthropic"
model = "claude-sonnet-5-5"
model_label = "Claude Sonnet 5.5"
# ...
```

Changing the pool, the providers or the rule changes the policy version and voids the approvals
of the open PRs: turn it on when no PR is close to its merge.

### No fallback on the authors' provider

ADR 0005, P5-6 (#410): a reviewer's fallback model never runs on a PR when its provider is that
of an author of the PR. It is a rule apart from the quorum rule of D8: it holds with
`provider_quorum` on or off. **Off by default** (D10): `[review_policy] fallback_provider_ban =
false`. Both keys may be set in the local overlay.

- **Every provider declared.** On, every agent and every fallback model declares its `provider`
  (`agents.<key>.provider: required with review_policy.fallback_provider_ban` stops devloop
  otherwise), checked against the prefixes of the model names as in
  [Reviewers by provider](#reviewers-by-provider-and-the-third-reviewer). So the profile a PR,
  fix or sync marker records carries the provider of the model the turn actually ran, a fallback
  included.
- **At runtime**, at level 1 and at level 2, a fallback model of a reviewer is skipped without
  running when its provider is not another one than every author's: the implementer, every
  fixer and every sync with conflicts as their markers record them, with the models they
  actually ran, and every model of the agent configured now under the implementer's key. A
  provider that is not known, the fallback's or an author's, is never another one; a PR whose
  markers do not record who wrote the code admits no fallback. Another reviewer of the round of
  another provider does not make the fallback admissible: on a PR implemented by claude,
  reviewed by codex and agy, agy does not fall back on a Claude model. When no model of the
  chain is left the turn fails without a review (`tool_failure`). The reviewer's primary model
  stays subject only to the other rules (the exclusion of the same agent, or the quorum rule with
  `provider_quorum`).
- **At startup**, as an early check, the configuration is refused when a reviewer of the pool
  has a fallback model of a provider other than its own model's and the same as the model of an
  agent that may implement: `roles.implementer`, the keys of `[roles.implementers]` and every
  `<kind>-implementer` an `impl:<kind>` label may choose (`agents.agy-reviewer.fallback_models[0]
  .provider: 'anthropic' is the provider of 'claude-implementer', which may implement, …`). It is
  the case of agy with a Claude fallback. The check at runtime still holds the rule: the authors
  of a PR are known only per PR.
- **Policy version.** On, the ban enters the policy version: turning it on voids the approvals
  of the open PRs, so that none given by a fallback of an author's provider survives. Off, the
  version is the one before.

```toml
[review_policy]
fallback_provider_ban = true
```

### Findings-only reviewer

ADR 0005, D8, integration of 2026-11-19 (#416): when the implementer signs with the implementer
app, a reviewer of the same agent as the implementer, with another model, reviews each level 2
round besides the quorum, **for its findings only**. **Off by default** (D10):
`[review_policy] findings_reviewer = ""`. The local overlay may set it.

- **The key.** A configured agent key that may review: a `-implementer` key, an agent that is
  not configured, a key of the reviewer pool (`roles.reviewers`) or a value that is not a string
  stops devloop at startup. Outside the pool, it is never one of the reviewers a level requires,
  not even in the place of a missing one: a pool without enough independent reviewers still
  sends the PR to the operator ([review level](#review-level-and-policy-receipt)), and the
  findings-only reviewer does not run.
- **Which key, with the pool of #499.** `claude-reviewer` is in the pool since #499, so it cannot
  be the findings-only reviewer. The function takes one more key, outside `roles.reviewers`:
  a key without a role in its name, since a key with a role names agent and role in full
  (`<kind>-reviewer`) and `claude-reviewer` is taken. The example below is `claude-findings`,
  claude with Sonnet beside `claude-implementer` with Opus: the same agent in effect as the
  implementer, with another model. Each app belongs to one actor and `[apps.claude]` is
  `claude-reviewer`'s, so the key signs with a GitHub App of its own, `[apps.claude-findings]`,
  with the permissions of the agents' apps and its key in `key_dir`
  ([GitHub identities](#github-identities)). `devloop/config.toml` has the agent's table
  commented, after `[agents.claude-reviewer]`; the three tables and the line of
  `findings_reviewer` go in the local overlay.
- **When it reviews.** Only at level 2, on a PR whose implementer, as its marker records it, signs
  with the implementer app ([the keys by role](#the-implementer-app-and-the-keys-by-role)) and is
  the same agent in effect as the key (the same kind, model or provider): claude-findings with
  Sonnet on the code of claude-implementer with Opus. Every model its turn runs, fallbacks
  included, must differ from every author of the PR by GitHub identity and by model: the same
  model with another effort does not count as another model, nor, for agy, the same name with
  another level at the end of its id (`gemini-4-neon-medium` after `gemini-4-neon-high`, #763).
  Otherwise it does not review, or
  its turn fails. With `fallback_provider_ban` its
  fallbacks on an author's provider never run, as for any reviewer. Its review is blind to the
  author like the others' (#389), and its prompt adds that its role is findings only.
- **Its round.** A new round names it in the policy receipt of its reviews (`findings`, outside
  the fields an approval must match) and waits for its review too: its record has the number of
  the round in progress, which it neither opens nor counts against `max_review_rounds`.
- **Its verdict.** Its blocking findings, with the same rules on evidence, send the PR to the fix
  like any other reviewer's. Its approval, a `needs_operator` or an `unproven` verdict do
  nothing: the round is approved only by the approvals of the reviewers the level requires, and
  the trust policy is theirs to recognize. Its native review is always a `COMMENT`, under the app
  of its agent.
- **Its findings** are closed by the quorum, never by itself: in a later round where every
  reviewer the round's receipt requires marks one `resolved` or `withdrawn`; while one of them
  keeps it `unresolved` its verdict is a request for changes. The operator may close it with
  `/devloop finding`, as any other.
- **Policy version.** It stays out of it, as `advisory_reviewer`: turning it on or off voids no
  approval.
- **Records.** Its review record carries `role` `findings`, its turns in the round's register
  carry the same `role` ("Ruolo: finding-only"), and the receipt of the PR marks its verdicts
  `(finding-only)`: [Findings-only reviews](protocol.md#findings-only-reviews).

```toml
[review_policy]
findings_reviewer = "claude-findings"   # outside roles.reviewers, with another model

[agents.claude-findings]
kind = "claude"
app = "claude-findings"
provider = "anthropic"
display_name = "Claude Code"
model = "claude-sonnet-5-5"
model_label = "Claude Sonnet 5.5"
effort = "high"
review_args = ["--allowedTools", "Bash(git diff *)", "Bash(git log *)", "Bash(git show *)",
               "Bash(python3 -m unittest tests.*)",
               "Bash(PYTHONPATH=tests python3 -m unittest tests.*)",
               "--disallowedTools", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch"]

[apps.claude-findings]   # its own app: [apps.claude] is claude-reviewer's
app_id = 1234567         # the id of the app
slug = "<prefix>claude-findings"
```
