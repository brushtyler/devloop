# devloop: operator guide

devloop moves issues through implementation, independent review and fixes, so that a human only
decides what starts and, unless a [merge mode](#merge-modes) lets devloop merge, what gets
merged (see the [README](../../README.md#components)). The local SSDLC engine that it worked
next to left `main` with R1 of [ADR 0007](../adr/0007-da-ssdlc-a-devloop.md). Today devloop is
configured for this repository only, and it never touches the main checkout's working tree.

This page is for the operator and the supervisor. Configuration keys, review levels and
identities are in the [reference](reference.md), markers and records in the
[protocol](protocol.md); the [index](../devloop.md) lists the three pages.

## The loop

State lives on GitHub: `agent:*` labels and hidden markers in comments. A tick reads that state,
plans the next steps and runs them. A crashed tick is resumed by the next one.

| Step | Trigger | Result |
|---|---|---|
| Start | A trusted user adds `agent:ready` to an issue (or the [supervisor](#labels-from-the-supervisor), on an issue of a trusted user or of a devloop app; on an issue the supervisor opened, only with its reason in a comment and within 10 a day, [#943](#authorization-by-the-supervisor)) | `agent:working`; the implementer works in a fresh worktree |
| Implement | Changes made and [local tests](reference.md#local-tests) pass | Dispatcher commits, pushes `agent/issue-<n>`, opens a PR labelled `agent:review`; the PR points out the [generated files](reference.md#generated-files-in-the-commits) of the commit, such as `__pycache__/`, without leaving them out; the local tests and the turns run with `PYTHONDONTWRITEBYTECODE=1`, so a tracked bytecode is not rewritten (#660) |
| CI | Checks pending | The review does not wait for them (#271); failing checks become a review round sent back as `agent:changes`, unless no failed test module is pertinent to the PR: then the failed jobs are re-run once, without a round (see [CI failures not pertinent to the PR](reference.md#ci-failures-not-pertinent-to-the-pr)), or every failed job never ran, or failed only because GitHub refused its artifact for the storage quota: then a `ci_infrastructure` escalation, without a round (see [CI failures of the infrastructure](#ci-failures-of-the-infrastructure)) |
| Review | CI pending, passed or absent, not failed (absent CI with `local_tests` other than `full`: the full suite first runs locally, except within the [window of a new head](reference.md#ci-of-a-new-head) or with a [CI expected](reference.md#ci-of-a-new-head), see [Local tests](reference.md#local-tests)) | The dispatcher computes the PR's [review level](reference.md#review-level-and-policy-receipt); at level 1 a **different** agent posts a structured verdict (see [Structured review](protocol.md#structured-review)), at level 2 two [independent reviewers](reference.md#level-2-two-independent-reviewers) do, one per action, and their verdicts are applied together |
| Fix | `agent:changes`, or a [`/devloop fix`](#fix-requested-by-the-operator-or-the-supervisor) command on a PR in `agent:review` or `agent:changes` | The implementer fixes or disputes every open finding of the round, and applies the requests of the command, then back to `agent:review` |
| Sync | A PR in `agent:review` or `agent:ready-to-merge` conflicts with `main` | The implementer resolves the conflicts of a merge of `origin/main`; the dispatcher pushes the merge commit, back to `agent:review` (see [Conflicts with `main`](protocol.md#conflicts-with-main)) |
| Approve | Verdict `approve` from every reviewer the level requires | `agent:ready-to-merge`, only if no [finding](protocol.md#findings-and-who-closes-them) is still open, the PR head is still the reviewed commit, CI passed and the policy receipt recomputed just before promotion matches the one of every approval (an earlier base is admitted only if `main` left the PR's files alone since, see [When `main` advances](reference.md#when-main-advances-during-a-round)), and the [receipt of the PR](protocol.md#pr-receipt) does not contradict the markers; the dispatcher then writes that receipt in the comment of the promotion, where a merge by devloop adds its record too |
| Level 0 | A trusted user's `reviews:0`, the whole diff in the operator's allowlist, every expected check `success` | `agent:ready-to-merge` without a review (see [Level 0](reference.md#level-0-no-review)); off by default |
| Merge | `agent:ready-to-merge` | **A human merges**, unless the [merge mode](#merge-modes) of the PR lets devloop merge |

The review starts while the CI of the head runs (#271), and the reviewer is told the CI is
`pending`. The merge still waits for that CI: an approval leads to `agent:ready-to-merge` only
once the CI of the **same head** passes, without a second review. If that CI fails, the approval
does not count for the merge: the failure joins the round of that approval as a `ci` finding,
without a round of its own (one head, one round, #359), the round's verdict becomes
`request_changes` and the PR goes to `agent:changes` for the fix (or its failed jobs are re-run
once, when no failed test module is pertinent to the PR). The same holds when the CI of the
approved head fails with the PR already in `agent:ready-to-merge`. A round where a reviewer asked
for the operator keeps its escalation. A review that asks for changes while the CI runs sends the PR to
`agent:changes`, but the fix waits for that CI: if it fails, the failure joins the round of that
review as a `ci` finding, without a round of its own (one head, one round, #352), and the same
fix answers the reviewer's findings and the CI failure together. A CI that already
failed before the review sends the PR to the fix without a review, as before. A PR with the [level 0](reference.md#level-0-no-review) label, when level 0
is enabled, has no review to start early: it still waits for its CI.

The review and fix prompts carry a summary of the CI of the head, read by the dispatcher: each
job with its outcome and duration and, for a job that runs `scripts/run-tests.py`, its final
`Ran N tests in S (…)` and `Slowest` lines (#300), when the project declares that format of its
CI logs (`[tests] ci_log_format = "run-tests"`, ADR 0006, R5). The agents, without network, can use those
measures instead of asking the supervisor for them; a job log that cannot be read only leaves
its summary out (see [Summary of the CI in the prompts](reference.md#summary-of-the-ci-in-the-prompts)).
For each failed job the summary, and the `ci` finding of a CI failure, quote the last lines of
its failed step under the name of the job, after the lines that tell which tests failed and why
when the last ones leave them out (#930: Jest's `FAIL` lines and `●` blocks, the common error
lines of the other runners), or why its log cannot be read, without the details of the host
(#873, [The CI finding](reference.md#the-ci-finding)): the workspace of the runner, which may be
another host, becomes `$GITHUB_WORKSPACE` in the finding (#1199).

A project with dependencies to install, such as the `node_modules/` of an npm project, names in
its project file the command that installs them (`[prepare] cmd`, #696): the dispatcher runs it
in each worktree before its first turn or test, a reviewer's copy included, and again when one
of `[prepare] inputs` (its lock files) changes, as the tests run and with a cache of the
project; a failure escalates `prepare_failed` to the operator (see
[Preparing the worktree](reference.md#preparing-the-worktree)). Without `[prepare]` nothing runs.
The browsers of Playwright are not dependencies of the lockfile: a project whose turns need one
names it in `[playwright] browsers` (#1065, off by default), a step on the host installs it for
the agent user at the version of the lockfile of the main branch, and `check-host.sh` reports
one absent or of another version (see [Browsers of Playwright](reference.md#browsers-of-playwright)).

The review prompt does not say who wrote the change (#389): no implementer key or model, no
attribution header or marker in the issue, the PR description and the comments it carries, and
an explicit statement that the reviewer is not the author (see
[What the reviewers read](protocol.md#attribution)). devloop still keeps the implementer out of
the reviewers, from the PR's marker.

A blocking finding carries its evidence (#481): the scenario that shows it, or the code and the
rule it violates with the quotation. One without evidence is recorded as non-blocking and does
not send the PR to the fix, unless it is a security finding, which stays blocking. A reviewer
left with only such findings gives the neutral verdict `unproven`, which is no approval: the PR
is not promoted without the explicit approvals of the quorum, and gets a new review. The fix
prompt asks the implementer to verify the evidence before fixing, and to dispute a finding whose
evidence does not hold; the reviewer who opened it then withdraws it or answers with new
evidence (see [Evidence of a blocking finding](reference.md#evidence-of-a-blocking-finding)).

### Changes to the trust policy

The trust policy decides who devloop believes and when a change is merged, and only the operator
changes it (decision of 2026-11-18, ADR 0005, section 4, #399). The review prompt
(`devloop/prompts/review.md`) and the advisory review prompt (`devloop/prompts/advisory.md`)
carry the same rule, at every review level: a change touches the trust policy when, and only
when, it does one of these five things (a closed list):

1. it changes the value, the default or the way devloop reads `trusted_users`,
   `operator_only_paths`, `protected_paths` (which keeps the branches out of `.github/`, the CI
   the merge depends on), `[merge] mode`, `[merge.levels]`, the levels and paths of
   `[review_policy]` (`sensitive_paths`, `sensitive_path_lists`, `zero`, `advisory_reviewer`),
   `[roles]` (`implementer`, `reviewers`, `supervisor`), `conclave` (which moves the decision on
   a block from the operator to three agents), `max_review_rounds`, `max_requested_fix_rounds`,
   `[pin] auto`, `[apps]`, or
   `write_args`, `review_args` and the other permissions of the agents;
2. it changes the constants that cap the delegations and the retries, such as `MAX_RETRIES`;
3. it changes who is believed: the filter of the trusted authors of the comments, the check of
   the identity of markers and records, the identity required for `/devloop` commands, the names
   by which devloop recognises trusted commands and records (#417): renaming, removing or
   changing the meaning of a `/devloop` command or of a kind of the `<!-- devloop:<kind>:v1 ... -->`
   markers;
4. it changes when a PR is merged or promoted, or who decides on it: the merge conditions, the
   quorum of the reviewers, the checks of `operator_only_paths` and `protected_paths`, the choice
   of the review level, the classes of escalation the supervisor decides in `auto` mode
   (`NON_CRITICAL` in `devloop/supervision.py`) and those that stay with the operator: moving
   `reviewer_decision` among the non-critical ones, for example, would take from the operator
   the very `needs_operator` of this rule. So do the names of the labels that govern merge, hold
   and escalation, defined in the `Labels` dataclass of `devloop/config.py` and not configurable
   (`agent:ready-to-merge`, `agent:merge-hold`, `agent:needs-operator`,
   `agent:needs-supervisor`, #417): renaming, removing or changing the meaning of one of them
   would bypass the hold or the escalations, because devloop would look for a name nobody puts
   any more;
5. it changes one of these prompts in `devloop/prompts/`: the review prompt, the advisory review
   prompt, the conclave prompts (`conclave_proposal.md`, `conclave_vote.md`, which define the
   perimeter reserved to the operator), the parts of `implement.md`, `fix.md` and `preflight.md`
   that instruct the agents on untrusted content and on trust rules, or the rule itself.

Nothing else is policy, unless it also does one of the five things: refactoring without a change
of behaviour, new functions, texts and comments, operational keys such as timeouts, capacities
and intervals. The prompts give examples of both. A change that is not policy is not reported.

**When the operator decides** (#447). The operator decides the policy, not every change that
carries it out ([ADR 0002](../adr/0002-ruoli-e-responsabilita.md): the operator takes the
reserved decisions, devloop and the agents carry them out). A change that touches the policy
needs the operator when, and only when, at least one of these three things holds:

1. it goes beyond or against a decision of the operator, or no decision covers it: a decision
   recorded in the section "Decise dall'operatore" of an ADR approved with the
   [cycle of the ADRs](../adr/README.md#ciclo-di-un-adr) and present on `main`, written by the
   operator in the body of the issue, or a `/devloop approve` of the operator on the issue (#472,
   #483, see below); the points an ADR leaves open are not decisions;
2. it weakens a check and no decision of the operator authorizes that weakening;
3. it changes the rule itself: the "Trust policy" section of the review or the advisory review
   prompt, or the conditions that decide when a change needs the operator, even when an ADR asks
   for it.

Since #472 point 3 is the rule alone. A change to the classes of escalation (`NON_CRITICAL` in
`devloop/supervision.py`), to a `/devloop` command or to a condition of the merge that a decision
of the operator **prescribes explicitly**, naming the class, the command or the condition, is a
faithful implementation and follows point 1: adding to `NON_CRITICAL` the class
`round_grantable` that ADR 0005 names (D2, row P5-1 of its plan) does not go to the operator. What
the decision does not name, such as another class added beside it, still does, under point 1.

Since #483 the prompts list explicitly what point 3 always keeps with the operator, even when a
decision of the operator, a `/devloop approve` on the issue included, prescribes it: the quorum
and the choice of the reviewers, the checks of `operator_only_paths` and `protected_paths`, the
names of the labels of hold, of escalation and of merge, `trusted_users`, and the "Trust policy"
section itself. A PR that lowers the quorum of a level, or narrows the `operator_only_paths`
check, goes to the operator for the merge whatever the issue approves; the prompts give it as an
example.

A **faithful implementation** does not need the operator: the issue cites the section of an ADR
on `main` (or the decision is in the body of the issue or in a `/devloop approve` of the operator
on it), and the change carries out the decision with no deviation. The reviewer checks the
conformity of the whole change to the decision, read on `main` and never in the diff of the PR,
and cites it in the review (file of the ADR, section and point, or the author and time of the
operator's command); its verdict is then the technical one, `approve` or `request_changes`, and devloop
merges the PR like any other of its level. Without the citation the PR needs the operator as
before; every deviation found needs the operator, with its reason and the decision it departs
from. The prompts give an example of each case: a conforming implementation of an ADR, a class
of `NON_CRITICAL` an ADR names, a deviation, a weakening without a decision, a change of the
rule. Unchanged: `operator_only_paths` (`docs/adr/`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`,
`AGENTS.override.md`) keeps the merge
with the operator whatever the reviewers say, the activations of ADR 0005 (D10) are not PRs and
stay with the operator, and a `needs_operator` for a `decision` works as below.

**The decisions of the ADRs in the review prompt** (#942, [ADR
0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md), point 1b, II (a)). The
section "Decise dall'operatore" of an ADR the issue cites reaches the reviewers, as it already
reaches the readiness check, under "Decisions of the operator in the ADRs the issue cites" in
their prompt, after the `/devloop approve` of the operator. devloop takes it from the title and
the body of the issue, which cite the ADR by its path (its `.md` file under `docs/adr/`, also at
the end of a sentence, in a link or a URL), and reads the ADR on the base branch as last fetched (`origin/main`), **never in the PR**:
a section the PR adds to an ADR, or changes, is part of its diff and not a decision, and an ADR
that exists only in the PR, or that has no such section on the base, gives none (the prompt
names it as such). Each section goes in whole, up to the next heading of its level, so the
points it leaves open come with it, and they are still no decision. The directory and the
heading are those of `[prompts.adr]` (`dir`, `decided`), which `operator_only_paths` keeps with
the operator's merge; a project without it gets no such section. An ADR the issue names only by
its number (`ADR 0013`) is not read: the reviewer still reads it on `main` itself, as the rule
above asks.

**The decision on the issue, not on the PR** (#472, decided by the operator on 2026-11-19,
[ADR 0005](../adr/0005-deleghe-e-ruoli-degli-agent.md#4-decisioni-riservate-alloperatore), D10).
The operator approves the policy once, on the issue, before the implementation, and not the code
of every PR:

- **Approval with `/devloop approve`** (#483). A decision of the operator on the issue is a
  command: a comment whose first line is `/devloop approve`, followed by the text of the decision
  (on the same line or below), for example:

  ```text
  /devloop approve
  Approvo la modifica della policy di fiducia descritta qui, punti 1 e 2.
  ```

  It counts for point 1 when a user of `trusted_users` wrote it in person (not starting with the
  attribution header), not from the supervisor's identity nor from any app, after the latest
  change of the title or the body of the issue and before devloop took it on (the first
  `labeled` event of `agent:working` after that change). Any other comment, an approval written
  without the command too, is context for the implementer and authorizes nothing. devloop lists
  the commands that count, with author, time and permalink of the comment (#506), under
  "Decisions of the operator on the issue" in the prompts of the readiness check, of the
  reviewers, of the fix (#786) and of the advisory review; each covers
  only what its text approves, on the conditions it sets, and that is the agents' to judge. A
  change of the text after the command drops it; so does a change of the comment itself after
  the takeover (its `updated_at`), since the agents read it as it is now. The reviewers of a PR
  whose issue was not taken on after the latest change get none. A `/devloop approve` of the
  supervisor or of an app, one after the attribution header, one not on the first line and one
  without a text are refused, and devloop answers each once, with the reason: in the comment of
  the next readiness check, or, when none is due (a command of an app changes nothing that runs
  one), in a comment of the dispatcher. The command of a user outside `trusted_users` is ignored.
- **Complete history** (#483). The bounds above come from the history of the issue, which
  devloop reads in full, 100 events at a time. When the read stops before the last page, no
  command counts.
- **Readiness check.** With `preflight` configured, the check applies the same rule to the issue
  and declares in `trust_policy` whether the change the issue asks for touches the policy:
  `none`, `covered` (a decision of the operator covers it, cited in `trust_policy_reason`) or
  `uncovered`. An `uncovered` issue is not ready: devloop puts first among its gaps one of kind
  `operator_decision` with the question "Do you approve the change to the trust policy
  described here?" ("Approvi la modifica della policy di fiducia descritta qui?" in Italian, the
  project's [language](reference.md#language-of-the-texts) choosing, #632) and the reason, and
  the issue goes to `agent:needs-operator` with class
  `operator_decision`, to the operator also in `auto` mode
  ([Readiness check before implementation](#readiness-check-before-implementation)). The
  operator answers with a `/devloop approve` on the issue: the hash of the request changes and
  the check runs again. The hash also carries the commands that record a decision, by author,
  time and text: a change of the text undone later leaves title and body as they were but drops
  those commands, so a check that relied on them is not reused and runs again.
- **The merge.** With that decision, a faithful PR with no open finding and green CI is merged by
  devloop like any other of its level, except for the paths of `operator_only_paths`. What no
  decision covers, what goes beyond or against one, an unauthorised weakening and a change of the
  rule itself stay with the operator as above.

- **Review of the quorum.** A reviewer for whom the change needs the operator gives the verdict
  `needs_operator`, even when the change is correct and the issue asks for it, and writes in
  `human_reason` the parts touched, each with its point of the list and its file, and which of
  the three points holds. The review prompt asks to assess the rule again at every round, on the
  whole diff of the PR against its base and not only on what the latest fix changed: a PR already
  flagged stays `needs_operator` after a fix, as long as its diff still needs the operator.
- **One hand-off to the operator** (#434). The reviewer says why it asks for the operator in
  `operator_reason`: `trust_policy` for this rule, `decision` for anything else (an ambiguous
  issue, a product or authority decision, a disagreement that cannot be settled technically), and
  lists its blocking findings in both cases. A `trust_policy` does not stop the loop: while
  blocking findings of that reviewer stay open the PR goes to `agent:changes` for the fix, as with
  `request_changes`, with no escalation and within `max_review_rounds` as usual. With no blocking
  finding of any reviewer of the quorum left open, and CI green on the same head, the round counts
  as approved: the PR is promoted to `agent:ready-to-merge` and gets `agent:needs-operator` with
  the [operator merge](#ready-prs-whose-merge-is-the-operators) notice, written once per head, that asks
  for the operator's review and merge and lists the parts of the policy each reviewer named.
  Once a reviewer of the PR has given `trust_policy`, devloop does not merge the PR itself,
  whatever `[merge]` says, with one exception decided by the operator on 2026-11-19 (#461,
  [ADR 0005](../adr/0005-deleghe-e-ruoli-degli-agent.md#4-decisioni-riservate-alloperatore),
  D10): the `trust_policy` of a reviewer no longer holds the merge when that same reviewer
  approves the head of the latest round, it closed its own blocking findings itself with its
  reviews (not the operator with `/devloop finding`, nor the CI), and no reviewer of that round
  gives `trust_policy`. It is the case of a PR that broke a rule in its first round and then
  carried out the decision faithfully: devloop merges it like any other of its level. Otherwise
  the PR goes to the operator as above, and the notice lists the parts each reviewer whose
  `trust_policy` still holds named in its latest one: on the approved head when a reviewer of
  that round gives it. A `decision`, or a
  `needs_operator` without `operator_reason` (a reviewer or a record from before #434), is an
  immediate escalation as before, of class `reviewer_decision`, which is critical and so stays
  with the operator in `auto` mode too
  ([Escalations to the supervisor](#escalations-to-the-supervisor)); only a `decision` suspends
  a round or opens a [conclave](#conclave-on-a-block). With a conclave configured, trust rules are
  in its reserved perimeter.
- **Advisory review.** It has no verdict and does not count for the quorum
  ([Advisory review for the operator](#advisory-review-for-the-operator)): when the change needs
  the operator, its opinion is `dubbi`, or `contrario` when the change weakens a check, and the
  first of its residual risks begins with "Policy di fiducia toccata:" and lists the parts
  touched; a faithful implementation gets an opinion on its merits, with the decision cited in
  the summary. Its schema does not change.

**Residual risks**, accepted by the operator (ADR 0005, section 4):

- the rule depends on the attention of the reviewers, at every round: at level 2 they are two,
  of different vendors, but they may both miss a change, and a reviewer of a later round who
  looks only at the latest fix may approve a PR an earlier round flagged; since #461 that
  approval, by the reviewer who flagged it, also gives the merge back to devloop. Since #447
  they also judge whether a change conforms to the decision it cites, and since #472 whether a
  decision names what the change adds and whether a comment of the operator approves it; the
  readiness check's `trust_policy` is as good as the attention of its agent. devloop checks
  nothing of it in code beyond who wrote a comment and when: no file is reserved to the operator
  for the policy, and `devloop/config.toml` is not in `operator_only_paths`;
- a change deliberately disguised as something else is not covered;
- the operator's local overlay (`config.local.toml`) can weaken the policy without any review;
- with a conclave configured, a change to the policy stays with the operator only if its members
  recognise it as a trust rule of the reserved perimeter;
- a PR that adds this rule, or changes it, is judged with the prompts of the running
  installation, which may not know the rule yet: such a PR is held for the operator by hand
  ([Holding a merge](#holding-a-merge)).

A head just pushed, without CI yet, is reviewed as if its CI were pending: with `local_tests`
other than `full` no full suite runs locally in place of the CI for `[ci] grace_minutes`, and,
with any `local_tests`, as long as a CI is expected (`main` requires checks, a workflow runs on
`pull_request`, an earlier head of the PR had CI, #788) up to `[ci] required_timeout_minutes`:
then neither promotion nor merge, and after that time the PR goes to the operator (see
[CI of a new head](reference.md#ci-of-a-new-head)). A head in conflict with `main` gets no CI
from GitHub, so it is never waited for (#392): the fix of a PR in `agent:changes` starts at once
and aligns the branch with `main`. The ruleset of `main` still requires its checks for any merge
on GitHub.

A project can split its CI in two (#882): a quick part that runs on every head, as before, and a
full **final part**, the workflow named by `[ci] final_workflow`, that devloop runs with
`workflow_dispatch` only on the head that meets the conditions of its promotion, once per head.
The PR is promoted only once that run passed; a failure is a `ci` finding as any CI failure. The
run is on the head of the branch, not on its merge with `main` (see
[Final part of the CI](reference.md#final-part-of-the-ci)). Without the key nothing changes.

Readiness belongs to the approved commit. Every tick re-checks ready PRs:

- if the head is no longer the approved commit, the approval is revoked and the PR goes back to
  `agent:review` for a new review;
- if CI is running again on the approved commit, readiness is suspended (`agent:review`) and the
  recorded approval is applied again, without a new review, once CI passes and if its policy
  receipt still matches; the same when the approved commit has no CI but one is expected
  (#788, [CI of a new head](reference.md#ci-of-a-new-head)), and past `[ci]
  required_timeout_minutes` from the push the PR goes to the operator (`ci_missing`); without a
  CI expected, an absent CI is enough for the merge, as for the promotion;
- if CI fails on the approved commit, the failure joins the round that approved it as a `ci`
  finding, without a round of its own (one head, one round, #359): the approval decays and the
  PR goes to `agent:changes` for the fix. An approval already void, without a policy receipt or
  with a receipt found stale, still takes a CI round of its own; a
  [level 0](reference.md#level-0-no-review) promotion goes back to `agent:review` instead. When
  no failed test module is pertinent to the PR, the failed jobs are re-run once first
  ([CI failures not pertinent to the PR](reference.md#ci-failures-not-pertinent-to-the-pr)).

Any step can stop at `agent:needs-operator` with a comment explaining why: the
[readiness check](#readiness-check-before-implementation) found the issue not ready, the agent declared itself
blocked, tests still fail after the retry, the reviewer asked for a decision, the round limit
was reached, the reviewer pool has not enough independent reviewers for the review level, a
[level 0](reference.md#level-0-no-review) head misses an expected check, has an open finding or a standing
request for changes, an approval left open a finding of another owner, the
owner of a finding cannot be reconstructed from the markers, a sync with `main` failed, an agent, `gh` or `git` call failed or timed out, an agent
stalled with `agent_stall_action = "abort"` (see [Stalled agents](#stalled-agents)), the issue text was changed by an
untrusted user after `agent:ready`, or the PR body lost its marker. While `agent:needs-operator` is
set devloop ignores the PR or issue, so to resume: fix the cause, **remove `agent:needs-operator`**
and set the label that should run next (`agent:ready` on the issue, `agent:review` or
`agent:changes` on the PR). Every escalation comment repeats this. When the escalation records a
step that can run again, a trusted user may instead answer with `/devloop retry`, and the comment
says so ([Commands on escalations to the operator](#commands-on-escalations-to-the-operator)):
with a command no label is changed by hand, devloop changes them (#915). The only exception is the
`agent:needs-operator` the dispatcher adds to a ready PR it does not merge (see
[Ready PRs whose merge is the operator's](#ready-prs-whose-merge-is-the-operators)). Every escalation has a
**class**, recorded in its marker; with `[merge].mode = "auto"`, or with
`[merge] supervisor_escalations = true` (#917), the non-critical ones go to
`agent:needs-supervisor` instead (see [Escalations to the supervisor](#escalations-to-the-supervisor)).

### Fix requested by the operator or the supervisor

A fix normally answers a review that asked for changes on the current head: a PR in
`agent:changes` whose head moved after that review (for example after a sync with `main`) goes
back to review instead, unless the head moved only by the syncs that the fix itself started (see
[Fixes start from the latest `main`](protocol.md#fixes-start-from-the-latest-main)). To ask for a correction that is already known, without waiting for a
review and without spending a round, comment on the PR:

```text
/devloop fix
Add the fakes that came with the merge to the conformance test.
```

- `/devloop fix` must be the **first line** of the comment (after the attribution header, for
  the supervisor). The rest of that line and the lines below it are the request; a command
  without a request is ignored.
- It counts from a user in `trusted_users` and, only when `[roles].supervisor` is configured,
  from the supervisor's GitHub App (the app of that agent, or with `[roles.supervisor]` as a
  table the role app of [The supervisor app](reference.md#the-supervisor-app)), in any merge
  mode, and from the app of the control plane only once admitted on an escalation
  ([Retry of the control plane](#retry-of-the-control-plane), #976). A command from anyone else is ignored and
  logged, and so is text devloop publishes with a record.
- It applies to a PR in `agent:review` or `agent:changes`. On a PR in `agent:needs-operator`,
  `agent:needs-supervisor` or `agent:ready-to-merge` nothing runs.
- The next tick runs a fix of the **current head** with the request as a requirement, before any
  review. In `agent:changes` the fix also answers every finding still open. Every rule of a
  fix holds: [local tests](reference.md#local-tests), `protected_paths`, push with the implementer's
  identity, back to `agent:review`. The fix is made by the implementer in effect of the PR: that
  of its marker or, after a `/devloop agent implementer` of a trusted user on the PR, the one the
  latest change chose ([The implementer of an open PR](#choose-who-works-on-an-issue-or-a-pr),
  ADR 0012, P12-6); a change written while a fix runs holds from the next one. The fix writes no
  review record, so it does not count
  against `max_review_rounds`; the review that follows is a new round as usual. That review
  does not count either, and starts also at the limit, when the command came from a user in
  `trusted_users` on a head the quorum had approved with no finding open, at most
  `max_requested_fix_rounds` times per PR (2, which the overlay may only lower); otherwise,
  and beyond that, it counts (see [Rounds](protocol.md#rounds), #536).
- **One fix per head.** Every command read before the fix starts is answered by that one fix.
  A command on a head where a requested fix already ran (for example one that changed nothing)
  does not run until a new commit reaches the PR, so that commands cannot loop. It is logged
  and, since #874, answered once on the PR by the dispatcher, with the reason and what to do
  (`fix-ignored` record); it stays pending, and runs once a new commit reaches the PR.
- The fix record (`fix` marker) cites the comments that asked for it (their ids, authors and
  requests), the head it ran on and, since #874, the answer of the implementer (its `summary`),
  and belongs to the latest round (round 0 before any review). The next review sees the request
  among the comments of the trusted users, as for any comment, and in the previous rounds of
  its prompt, there with the answer of the implementer (#876), so that it can judge whether
  the request was met or disputed.
- **Requests already handled.** The prompt of a fix asked with `/devloop fix` also carries the
  requests of the fixes asked with it that already ran since the latest verdict (before any
  review, since the first), each with the answer of the implementer, marked as already handled
  (#874): a later request is read together with the earlier ones.
- A fix that stops at `agent:needs-operator` (the agent is blocked, tests still fail) records
  nothing, so the command is still to apply when the PR is resumed in `agent:review` or
  `agent:changes`. To drop it, delete the comment or remove its first line.
- **Logs cited in the request** (#880). The turns of implement and fix have no network: the
  implementer cannot read a log of GitHub Actions by itself, only what the dispatcher gives it
  (the `ci` finding has the error lines of the failed CI of the head). To have it read another
  one, for example the job that verified an operator step on another branch, cite in the
  request the link of the run (`https://github.com/<owner>/<repo>/actions/runs/<run>`) or of
  the job (`…/actions/runs/<run>/job/<job>`): the dispatcher attaches to the request, in the
  prompt, the error lines of its failed jobs, with the limit of the `ci` finding (the last 80
  lines of the failed steps), for at most 5 runs or jobs per fix. A link of another repository
  is ignored, with a warning in the run.log and in the prompt; a log that cannot be read (for
  example expired) is said so. For a log of another repository, paste its lines in the request.
- **Title of the PR** (#880). The fix may give a new title for the PR (`title`): the dispatcher
  applies it before publishing the comment of the fix, with the identity that writes it, and
  notes it in that comment; when GitHub refuses it, the comment says so and the title stays;
  when GitHub does not confirm it (a timeout, a 5xx answer) and reading the title back does not
  settle it, the comment says that the outcome is unknown.
  The description stays as it is: a fix changes only its section "Merge risk" (#825).

#### Completing a request already written

To add to a `/devloop fix` already written, write a new `/devloop fix` with what it adds or
changes, and say in it that it completes the earlier one (#874). What happens depends on when the
fix reads it:

- **Before the fix starts**: the same fix answers both, as requirements of one fix.
- **While the fix runs**: the fix in progress does not see it. Once that fix pushes a new head
  (even with the merge of the base alone), the new command runs as a fix of its own, whose
  prompt carries the earlier request and the answer of the implementer, marked as already
  handled.
- **On a head where a requested fix already ran** (the fix changed nothing): the command does
  not run, and the dispatcher answers it on the PR. It runs once a new commit reaches the PR,
  with the earlier requests handled since the latest verdict.

Editing the comment of a command does not help once a fix answered it: the fix record keeps the
text it answered, and the command is spent.

#### Where to write the indications for the implementer

Write what the implementer must change in `/devloop fix <request>`: the request is a requirement
of the fix, which answers it in its `summary`. Do not rely on the reason of a
`/devloop grant-round` or on a plain comment for that: since #786 the fix sees them, but as
indications to weigh with the findings, not as requests it must answer one by one. What each
role reads of the comments of a trusted user (written in person, without the attribution
header):

| Role | Reads |
|---|---|
| Implementer, first turn | The issue and its comments, the decisions of the operator (`/devloop approve`) among them |
| Implementer, fix | The open findings, the requests of `/devloop fix`, the decisions of the operator on the issue, and the comments on the PR written after the latest verdict, the reason of a trusted user's `grant-round` included; apart, the reasons of the `grant-round` of the supervisor the dispatcher granted after the latest verdict, as delegated indications (#881); before the first review, of the comments on the PR only the requests |
| Reviewer | The issue, the decisions of the operator on it, the description of the PR, the previous rounds (requests of `/devloop fix` included, each with the answer of the implementer, #876), and the comments on the PR written after the previous verdict; apart, the notes of the supervisor's identity written after the previous verdict, as delegated indications, without its commands and devloop's records (#876) |

The comments reach the fix with the same selection as the review, each with its permalink. A
decision of the operator on the scope (what the PR does or leaves out) prevails over a finding
that contradicts it: the fix disputes that finding citing the decision and says so in its
`summary`, instead of choosing in silence. A comment written before the latest verdict reaches
neither the fix nor the next review: repeat it, or write it as `/devloop fix <request>`.

The supervisor and the coordinator are no trusted users, so their comments never reach the fix.
Since #881 the reason of the supervisor's `/devloop grant-round` does (the coordinator's counts
no more since #964), when the dispatcher granted it after
the latest verdict: the fix reads it from the dispatcher's `supervision` record of the grant,
with its author and the permalink of the record, never from the comment of the command, under
"Reasons of the review rounds granted by delegation since the latest verdict", a section apart
from the comments of trusted users. These are delegated indications: the fix weighs them as the
reason of the operator's `grant-round`, but they do not withdraw a finding and are no decision of
the operator, on the scope or on the trust policy. Any other comment of the supervisor or of the
coordinator, a command refused or not applied included, does not reach the fix this way. The
reason of a trusted user's `grant-round` written in person stays among their comments, once.

Since #876 the review prompt also gets the notes of the supervisor's identity (its role app, or
the app of its agent) written on the PR after the previous verdict, for example "this CI
failure is already on `main`, do not fix it here", under "Notes of the supervisor since the
previous verdict", a section apart from the comments of trusted users, without the attribution
header and without the login of the author. They are delegated indications, never decisions of
the operator: they do not withdraw a finding and decide neither the scope nor the trust policy.
A comment of the supervisor whose first line after the header is a `/devloop` command, and any
text with a devloop record, stays out. A note written before the previous verdict does not
reach the review: repeat it. The fix prompt does not get these notes.

### Resuming after a `needs_operator` verdict without code changes

A verdict is bound to the reviewed commit. Back in `agent:review` with the same head, devloop
applies the recorded verdict again without a new review, so a `needs_operator` verdict sends the
PR straight back to `agent:needs-operator`. When the decision the reviewer asked for needs no code
change (for example a linked issue was opened, or the PR description was updated), ask for a
new review of the same commit:

1. A user in `trusted_users` comments on the PR with `/devloop rereview` as the **first line**.
   The lines below it can explain the decision.
2. Remove `agent:needs-operator` and set `agent:review`.

The next tick runs a new review. It is a new round: like any review it may start while the CI
of the head runs, and an approval leads to `agent:ready-to-merge` only once the CI of the same
head passes; it does not start once `max_review_rounds` is reached. The reviewer's prompt includes every
comment the trusted users wrote after the previous verdict. Only a request written after the
latest verdict counts, so it starts one review: once the new verdict is recorded, that verdict
is replayed again until another request. The request is ignored when it comes from anyone
outside `trusted_users`, when the command is not the first line, and in text devloop publishes:
that text starts with the attribution header, also when an actor without a GitHub App publishes
with the operator's login.

devloop says so on the PR (#899). The escalation `reviewer_decision` gives these steps, and the
other way to resume: when the decision needs a change of the code, a comment whose first line is
`/devloop fix` followed by the request ([Fix requested by the operator or the
supervisor](#fix-requested-by-the-operator-or-the-supervisor)), then
`agent:review`. When the PR comes back to `agent:review` on the same head without a request
written after the verdict, devloop escalates `reviewer_decision` again, with a comment that says
the verdict was applied again and that the `/devloop rereview` is missing. A first line that
almost writes the command, such as `/devloop rereview: decided`, is no request: devloop answers
it once with the form, also while the PR waits in `agent:needs-operator` ([Commands almost in their form](#commands-almost-in-their-form)).

**The supervisor's rereview** (#491). The supervisor's identity may also write `/devloop
rereview <reason>`, but only as a command of a `tool_failure` escalation of a PR's review, and
only while a reviewer of the quorum of the latest round has no verdict because its review failed
(a tool failure, a timeout, no model available). A `/devloop retry` resumes that same round, with
the profiles it recorded when it opened, so it tries again models that may still be exhausted;
the rereview opens a new round instead, whose reviewers are chosen with the current
configuration, with a new receipt, and which counts against `max_review_rounds` as every round
does. When every reviewer of the quorum of the latest round has a verdict (`approve`,
`request_changes`, `needs_operator`), or one of them asked for the operator, the command is
refused with the reason, so that the supervisor cannot repeat a review to override a verdict;
so is a round the first reviewer closed without approving, with `second_reviewer` other than
`parallel` (#521): the second reviewer was not asked, and no verdict is missing. It
is refused as well when a new review was already asked after the latest review record and its
round wrote no record: such a round does not count against `max_review_rounds`, so a second
rereview would repeat it without limit; the supervisor uses `/devloop retry`, within its limit, or
hands the PR to the operator. The details are in [Escalations to the supervisor](#escalations-to-the-supervisor). The command does
not touch the merge: on a PR whose merge is the operator's (`operator_only_paths`) it stays the
operator's. For the users in `trusted_users` nothing changes: their `/devloop rereview` is the
request described above, and is never a command of an escalation.

A PR whose marker is missing stays in the flow
(it still counts as an open PR and its issue does not restart) and goes to
`agent:needs-operator`. A PR left without a state label, for example after a crash right after it
was opened, is put back into `agent:review`, and its issue loses `agent:working`. How devloop
recognises its PRs and their marker: [PR marker](protocol.md#pr-marker).

### Intended integrity findings

Before the reviewers of every new round, and before a promotion at level 0, devloop checks the
diff of the PR for changes that loosen a check: a test deleted, removed or skipped, assertions
removed, a suppression comment, an empty exception handler, a stub, a guarded threshold lowered
([Integrity check of the diff](reference.md#integrity-check-of-the-diff), #820). Each hit is a
blocking finding of the owner `integrity`, with file, line and rule: the PR goes to the fix
first, and the finding closes by itself (`resolved`) on a head that no longer has it.
`devloop status` lists the open ones under each PR. A test rewritten in place under a new name,
in the same hunk, is no test removed (#857): the review comments of the round name it (at level
0, the comment of the promotion), so that a reviewer checks that it still verifies what the issue
asks, and its assertions still count.

Sometimes the change is what the issue asks: an issue that removes obsolete tests, a suppression
an ADR allows. Such a finding is closed as `withdrawn`, with a reason:

- **By a reviewer, with a citation.** The reviewer marks it `withdrawn` and writes in its note
  `Citation: <source> "<text>"`: `<source>` is `issue` (the text of the issue as devloop took it
  on), `approve` (a `/devloop approve` of the operator on the issue) or the path of an ADR on
  the base branch, and `<text>` is copied from it literally, at least 10 characters. devloop
  checks that the text is there; otherwise the finding stays open, and the PR says so. To make
  it easy, write in the issue, or in a `/devloop approve`, the sentence that asks for the change
  (for example "remove the tests of the old parser"). A withdrawal covers the hit it names
  only: a later head that adds the same line once more has a new finding to close.
  [When a withdrawn finding comes back](#when-a-withdrawn-finding-comes-back) says how the
  check tells the same removal from a new one.
- **By the supervisor, with a citation.** A comment on the PR whose first line after the
  attribution header is `/devloop finding <key> withdrawn <reason>`, the reason holding the same
  citation: only for an integrity finding, and only `withdrawn`.
- **By the operator, without a citation.** A user in `trusted_users` comments on the PR with
  `/devloop finding <key> withdrawn <reason>`, as for any finding
  ([Closing a finding as the operator](protocol.md#closing-a-finding-as-the-operator)); a PR
  in `agent:needs-operator` takes it once it is back in `agent:review`.

A finding without a valid citation, in a round
that otherwise approves, sends the PR to `agent:needs-operator` with the list of the open
findings, as for any finding no agent can close.

#### When a withdrawn finding comes back

The check runs again on each new head, against the base of the PR, and a finding withdrawn
(or closed by the operator) stays closed as long as the head has the same change (#986):

- **Assertions removed, and Java `@Test` removed**, count lines: the finding records which
  lines of the base it removes. A later head that removes the same lines from the base, in the
  same file, is the same change, even when the net count of the file differs because other
  lines of the diff changed, such as an assertion added or rewritten in a test of the
  documentation: no new finding, no round of the check, and the round goes to the reviewers.
- **A head that removes other lines of the base**, another assertion or another test, is a new
  finding of those lines only: its line is the first of them, and its net count is their
  number. It is closed as any other; once closed, it covers its lines too. A line with the same
  text as one already covered, elsewhere in the file, is another line: the check tells them
  apart by their order among the lines of the base with that text.
- **The base branch merged into the PR** keeps the finding closed only when the file is the same
  at the new merge base. When the merge changed the file, the order of its lines may name other
  lines, so the check does not carry the withdrawal over: the lines it removes are a new
  finding, to close again with its citation.
- **The other rules** cover the line they name, by its text: the same line on a later head is
  the same finding, and one more line with the same text is a new one.

A round whose hits are all covered by withdrawn findings is not opened, so it does not count
against `max_review_rounds`. A finding withdrawn before #986 does not record its lines (nor
does one whose file at the merge base could not be read, or whose round was too long for a
comment with them): it covers its hit only while the net count of the file stays the same, and
a different count is a new finding, which records them. Its count never covers the new finding
of the lines left beyond those another withdrawal covers: that count is the number of those
lines, not the balance of the file.

### Open PR limits

Open devloop PRs are capped by two limits (#199), so unattended work cannot outrun review
capacity:

- `max_open_prs` counts the PRs devloop is working on: `agent:review`, `agent:changes`, a sync,
  CI running, a PR without a state label or without its marker, and any other state not listed
  below.
- `max_parked_prs` (default 3) counts the **parked** PRs, those waiting for a person:
  `agent:needs-operator`, and `agent:ready-to-merge` when devloop does not merge it, because
  the [merge mode](#merge-modes) of the PR is `"off"`; such a PR also gets
  `agent:needs-operator` ([Ready PRs whose merge is the operator's](#ready-prs-whose-merge-is-the-operators)),
  and still counts once. A ready PR that devloop merges
  itself (`strict` or `auto` for its level) is not parked, nor is one whose merge mode cannot
  be computed in that tick.

The PRs in **full hold** (#1166), those with `agent:merge-hold` ([Holding a
merge](#holding-a-merge)), are counted apart and take the slots of neither limit: devloop starts
no review, fix nor merge of them, so independent work goes on while they wait. A held PR that is
also parked (`agent:needs-operator`, or ready with a merge that is the operator's) stays parked
and counts against `max_parked_prs`, as before. When a hold ends the PR counts in progress again:

- a `/devloop release` still to apply takes back its slot of `max_open_prs` in the same plan that
  applies it, so that no new issue starts in that slot meanwhile;
- a label removed by hand counts from the next snapshot, which no longer sees it;
- when the PRs back in progress fill `max_open_prs`, or go past it, the work already started
  (their reviews and fixes, the implementations running) ends as usual, and no new issue starts
  until the count is back under the limit.

A new issue starts only while both limits leave room: fewer PRs in progress than `max_open_prs`,
and fewer parked PRs than `max_parked_prs`, since many open PRs make conflicts more likely.
`devloop status` and every tick log show the counters, as `open PRs: <n>/<max_open_prs> in
progress (max_open_prs), <n>/<max_parked_prs> parked (max_parked_prs), <n> in full hold
(agent:merge-hold)`, with the
[temporary capacity limits](#temporary-capacity-limits) in force when there are any. Issues with a
`blocked_labels` label are skipped.

**Exception for high-priority issues** (#274): once `max_parked_prs` is reached, a ready issue
with priority `high` (`priority:high`, or a label in `priority_labels` such as `prerequisito`,
see [Start order](#start-order-of-ready-issues)) still starts, because it may be the fix the
parked PRs wait for. It still needs a free slot of `max_open_prs`. Issues with priority `normal`
or `low` wait, as do supervisor retries of an issue step. The tick log and the `next:` lines of
`devloop status` give the reason: `implement #<n>: priority high: starts although
<n>/<max_parked_prs> PRs are parked (max_parked_prs)` (with the readiness check, the same reason
follows the one of the `preflight` action).

### Start order of ready issues

New issues start in this order (#146):

1. priority, highest first: `priority:high`, then `priority:normal` (the default, also without
   any priority label), then `priority:low`. A label listed in `priority_labels` (`prerequisito`
   in the distributed configuration) counts as `priority:high`;
2. with the same priority, the oldest `agent:ready`: the time of the **latest** `labeled` event
   of that label, the one behind the current admission. Removing the label and adding it again
   sends the issue to the back of its priority;
3. then the issue number.

Between 1 and 2 comes the work the queue waits for (#277): with the same priority, an issue that
blocks other ready issues starts before one that blocks none, whatever the time of their
`agent:ready` ([Dependencies between issues](#dependencies-between-issues)).

A priority label counts only if the latest `labeled` event of that label on the issue comes from
a user in `trusted_users`, as for `agent:ready` (or from the supervisor, see
[Labels from the supervisor](#labels-from-the-supervisor)). Only the labels the issue has now count: a
priority label removed since is ignored, as is one added by anyone else, and the issue keeps the
highest priority among the valid ones (`normal` when none is left). The same order applies with
the [readiness check](#readiness-check-before-implementation). `devloop setup` creates the three
priority labels.

`devloop status` and `devloop tick --dry-run` list the ready issues in this order, each with its
position, priority, time of `agent:ready` and who added it, for example
`ready 1. #122 priority=high agent:ready=2026-11-16T09:12:00Z labelled by brushtyler: …`. The
list covers every issue labelled `agent:ready`; the planned actions that follow it say which ones
start on this tick (free PR slots, `blocked_labels`, `agent:needs-operator` and an untrusted
`agent:ready` still apply).

An issue with [dependencies](#dependencies-between-issues) (#277) shows them before its title:
`, blocked by #<n>` (the open issues that block it, so it does not start), `, blocks #<n>` (the
ready issues it blocks) and `, dependency cycle #<n>, #<m>`, for example
`ready 2. #124 priority=normal agent:ready=… labelled by brushtyler, blocked by #122: …`.

### Removing `agent:ready` before the start

Removing `agent:ready` from a queued issue stops its start up to the moment of the takeover
(#1249). The tick plans the start on the labels it read, and the takeover reads the issue again
from GitHub just before it adds `agent:working` and records the snapshot of the request. The
issue does not start when:

- `agent:ready` is gone (`issue #<n>: agent:ready was removed after the tick read it; it does
  not start`). The removal is read before the trust of the text: a change of the title or of the
  body made after it, even by an identity outside `trusted_users` such as the supervisor, adds
  no `agent:needs-operator`;
- with a supervisor's identity, the latest `labeled` event of `agent:ready` is no longer the one
  the checks of the start read (`…: agent:ready was added again, by <login>, after the checks of
  the start; …`), for example the operator's label replaced by the supervisor's: the reason and
  the readiness gate of the supervisor, and the count of its authorizations, hold for the label
  they read, and the next tick runs them all on the new one. The same comparison comes before
  the count too, on the read the count already makes: a label replaced before it counts no
  authorization and, at the daily cap, adds no comment and removes no label;
- with the [readiness check](#readiness-check-before-implementation), the title or the body no
  longer has the hash of the check that passed (`…: the title or the body changed after the
  readiness check; …`).

No turn runs and no label changes, and the queue goes on with the next issue, or with a later
tick. The read again is the one the takeover already makes, so it costs no call more, and it
applies the admission rules of the queue unchanged: who may add the label, the
[authorization of the supervisor](#authorization-by-the-supervisor) and its count, the readiness
check. While `agent:ready` is still the label the checks read, a change of the text by someone
outside `trusted_users` escalates `untrusted` as before; so does, without a supervisor's
identity, a latest `agent:ready` added by someone whose label does not admit the issue.

The read narrows the window between the decision and `agent:working`, it does not close it: the
read and the write are two calls to the API of GitHub, not one atomic step, and a removal between
them still lets the issue start. Once `agent:working` is on, removing `agent:ready` no longer
stops the turn under way: it counts only for the turns after it. Before changing the text of a
queued issue, remove the label and check that the issue did not take `agent:working` meanwhile
([the steps of the supervisor](roles/supervisor.md#changing-the-text-of-a-queued-issue-1242)).
An implementation that starts again after waiting for its base branch or its prerequisites
already holds `agent:working`, and so does not read `agent:ready` again; a retry, an extension of
the budget or a conclave restart it after its escalation, without the label.

### Dependencies between issues

devloop reads GitHub's native issue dependencies ("blocked by" / "blocking", #277) and applies
them to the [start order](#start-order-of-ready-issues), so a prerequisite no longer has to be
written in the text and the issues that wait for it queued by hand once it is merged:

- **An issue blocked by an open issue does not start.** It is neither checked by the
  [readiness check](#readiness-check-before-implementation) nor implemented, and takes no slot
  of `max_open_prs`. When the last block closes it becomes eligible by itself, in the usual
  [start order](#start-order-of-ready-issues), without anyone queuing it again. A block closed
  as completed blocks nothing (one closed otherwise, see below). The same holds for a supervisor's `/devloop retry` of the readiness check or of
  the implementation of a blocked issue: the command waits, takes no slot and spends no attempt,
  and runs once the last block closes (the tick log says `the retry waits, blocked by #<n>`).
- **Only trusted blocks count.** A block counts only if the latest timeline event that added it
  to the blocked issue comes from a user in `trusted_users`, or from the supervisor's app on an
  issue it may queue ([Labels from the supervisor](#labels-from-the-supervisor)): the same rule
  as the priority labels. A block the dispatcher added for a
  [missing prerequisite](#missing-prerequisites) counts too, but only while a `prerequisite`
  record the dispatcher signed on the blocked issue names it (#672). A block added by anyone
  else is ignored, and the tick log says so
  (`issue #<n>: ignored the block by #<m>, added by <login>`).
- **Prerequisites first.** With the same priority, an issue that blocks other ready issues
  starts before the issues that block none, whatever the time of their `agent:ready`.
- **Cycles.** devloop follows the open blocks of the repository from the queue, also through
  issues without `agent:ready` (up to 50 of them per tick); a blocking issue of another
  repository counts as open or closed, without reading its own blocks. An issue of the queue on
  a cycle (A blocked by B, B blocked by A) does not start: the tick log and `devloop status`
  show the cycle, and the dispatcher reports it once on the issue with a comment (a `cycle`
  record, see [Protocol](protocol.md#dependency-cycles)), which `devloop watch` shows to the
  supervisor. No label is added: once a block of the cycle is removed, the issues start as
  usual.
- **A prerequisite closed without being done stops the issue** (#671). devloop reads why a
  block was closed (its `stateReason`). Closed as completed, it blocks nothing, as before.
  Closed as not planned, or for any other reason GitHub gives that is not completed (a
  duplicate, for example), it does not release the issue: the issue waits as for an open block,
  and the dispatcher escalates it (`prerequisite_dropped`, a critical class: to the operator in
  every merge mode, also in `"auto"`), without `agent:ready`. The escalation names each
  prerequisite closed so and its reason; whoever receives it decides: remove the block, then
  remove `agent:needs-operator` and add `agent:ready` again, as for any escalation; rethink the
  issue; or close it. The escalation records no step, so `/devloop retry` is refused on it.
  Reopening the prerequisite makes the issue
  wait for it again. The same holds for a block of another repository whose reason can be read;
  a closure without a reason counts as completed. A supervisor's `/devloop retry` of the
  readiness check or of the implementation, or an extension of the budget envelope that would
  run the step, does not run either: the dispatcher escalates the issue in the same way, with no
  slot taken and no attempt spent, and the escalation spends the command (the tick log says `the
  retry does not run, prerequisite closed without being completed: #<n>`). The command is not
  written again: the issue resumes as above, by removing the block and `agent:needs-operator`
  and adding `agent:ready`, which runs the readiness check or the implementation again from the
  start. Only trusted blocks count, as above; the line
  of the issue in `devloop status` adds `, prerequisite closed without being completed #<n> (not
  planned)`.
- **Orphan prerequisites are shown** (#671). When a ready issue is blocked by an open issue of
  the same repository that nobody is doing, with neither `agent:ready` nor `agent:working`, no
  open PR of a trusted user or of devloop's agents (on its devloop branch, or on any branch
  that GitHub links to the prerequisite as closing it: a closing keyword such as `Closes #<m>`
  in a PR towards the default branch, or the "Development" sidebar), the issue would wait for
  ever. `devloop status` and `devloop tick --dry-run`
  show one line per pair after the queue, `orphan prerequisite: #<n> waits for #<m>, …`, and
  `devloop watch` reports `issue #<n> orphan prerequisite #<m>: …` once per pair of issues while
  it stays so (again if it becomes an orphan again later; the baseline of the watch reads no
  dependency, so its first round reports those already there). So the coordinator sees it in
  its periodic check, and the supervisor in its flow. No label is added and no comment written.
  A block of another repository is never an orphan: devloop does not read its labels.

**Write a prerequisite as a native block** (#670), not only in words in the text ("to open after
#N is closed"). devloop does not read the text for prerequisites: such an issue starts, and the
implementer stops because the prerequisite is missing, after a run already spent; devloop then
adds the block itself, or asks the supervisor for it ([Missing
prerequisites](#missing-prerequisites)), but the run is lost. With the native
block ("blocked by" #N, from the issue's sidebar on GitHub or from the REST API of the issue
dependencies) the issue waits and starts by itself once #N closes. The supervisor adds the
block itself, with its app, before it queues an issue whose text names a prerequisite
([supervisor runbook](roles/supervisor.md#tasks)). For a new project the
[readiness check](#readiness-check-before-implementation) is recommended too, with a reviewer
key (`preflight = "<agent>-reviewer"`): it also sees a prerequisite written only in the text,
reports it as a gap with `repository_dependent` and checks the issue again once `main`
advances, before an implementation run is spent. Enabling it stays the operator's choice, per
project.

The dependencies are read once per tick, for each ready issue that may start, usually with one GraphQL
query (`Tracker.issue_dependencies`, see [Ports and adapters](../architecture.md#ports-and-adapters)).
The timeline events that tell who added each block are read 100 at a time, backwards, until
every open block has its latest addition: a long history of blocks added and removed does not
make a trusted block look as if it came from an unknown author.

#### Missing prerequisites

A missing prerequisite is no decision for the operator (#672, the operator's decisions on the
issue): the [readiness check](#readiness-check-before-implementation) and the implementer name
it, and devloop turns it into a native block instead of `agent:needs-operator` or a `blocked`
escalation. Each gap of the check, and the result of a blocked implementer, has two fields:
`prerequisite`, the prerequisite in words, and `blocked_by`, the number of its issue in this
repository when the issue, its comments or the repository give it (`0` otherwise).

- **With the number.** When every gap of a failed check names a prerequisite with its number,
  with no split, or when the implementer stops naming one, the dispatcher writes a
  `prerequisite` record on the issue ([Protocol](protocol.md#prerequisite-blocks)) and adds each
  issue as its "blocked by", with its app. No label is added: a ready issue keeps `agent:ready`
  and leaves the queue; an implementation keeps `agent:working`, its worktree is removed, and it
  waits as one that [waits for the base](#tests-red-on-the-base-too). When every block is
  closed, the issue resumes without other checks: the readiness check runs again, and the
  implementation starts again from the current base. A block closed without being completed
  escalates `prerequisite_dropped`, as above.
- **Conditions.** The dispatcher adds the blocks only when each prerequisite is an open issue
  of the same repository, not a PR nor the issue itself, nor already among its "blocked by"
  that count (an issue transferred to another repository is not, even though GitHub still
  answers for its old number); when the blocks close no dependency cycle, read in full (beyond the 50
  issues the reading of the dependencies explores, `MAX_DEPENDENCY_READS`, a cycle cannot be
  ruled out and the blocks are not added); and within its caps for the issue, constants of
  the code: at most **3** of its blocks open together (`MAX_ACTIVE_PREREQUISITES`) and at most
  **5** added in all, those added again included (`MAX_ADDED_PREREQUISITES`), as its records
  count them. When a condition fails, the escalation of before stays: the check's
  `agent:needs-operator`, with a note that says why, or the implementer's `blocked`, with the
  reason appended.
- **A block that does not count** (#719). A "blocked by" of the prerequisite already there but
  ignored ([only trusted blocks count](#dependencies-between-issues): for example one the
  coordinator's app added) does not stop the dispatcher's: its record names it in `replaced`
  and, when GitHub refuses the duplicate (an answer 422 that says the block is already there), the
  dispatcher removes that block and adds it again, so that the latest event that adds it is its
  own and the block counts. Any other failure of GitHub (a 422 for another cause, such as
  another failed validation or a spammed endpoint, 403, 5xx, a timeout) is no refusal of a
  duplicate: the dispatcher
  removes nothing, and the error stays. The issue does not go
  to the operator for a prerequisite that only lacked a block that counts.
- **Without the number** (a reference in words): an escalation of class `prerequisite`,
  non-critical. In `"auto"`, or in `"off"` and `"strict"` with `[merge] supervisor_escalations`
  (#917), it goes to the supervisor (under the conditions of the
  [routing](#escalations-to-the-supervisor)), which finds the issue, adds the "blocked by" with
  its app (a trusted block) and answers `/devloop retry`: the retry waits until the blocks
  close, then runs the step again. The base of the step does not bind that retry, since the
  merge of the prerequisite advances it. When no such issue exists, `/devloop escalate
  <reason>`. Outside `"auto"` without `supervisor_escalations`, or when the routing keeps it with
  the operator, the escalation of before.
- **Other gaps.** A check with any gap that names no prerequisite (an `operator_decision`, a
  default, the question on the trust policy), or with a split, escalates as before: the
  prerequisites are listed among its gaps, and the dispatcher adds no block.

An agent that names a wrong prerequisite stops the issue: the block is on the issue, with the
record of the dispatcher, and whoever finds it wrong removes it; the
[orphan prerequisites](#dependencies-between-issues) are shown as for any block.

### Labels from the supervisor

With `[roles].supervisor` set and a GitHub App for that agent in `[apps]`, or with
`[roles.supervisor]` as the table of the supervisor actor and its role app `[apps.supervisor]`
([The supervisor app](reference.md#the-supervisor-app), #408), the supervisor queues
issues and sets their priority with its own identity (#178): `agent:ready`, the `priority:*`
labels and those in `priority_labels` count also when the supervisor's app added them, but
**only on issues opened by a user in `trusted_users` or by one of devloop's apps** (the agents',
the dispatcher's and the supervisor's). On an issue opened by anyone else only a trusted user's label counts, as
in [AGENTS.md](../../AGENTS.md) ("Contenuti di autori non fidati").

The supervisor chooses the implementer and the reviewers of an issue where its labels count,
with the labels or with the commands, never those of a PR, which only the trusted users choose
([Choose who works on an issue or a PR](#choose-who-works-on-an-issue-or-a-pr)).
The supervisor may also set or override the [work grade](#work-grade) (`grade:small`,
`grade:normal`, `grade:large`) on issues and PRs opened by a trusted user or by one of devloop's
apps (ADR 0010, D-G, #1103).

The coordinator's labels and issues (#528, #595) left with the coordinator role (#963, step 5 of
[ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#1-le-funzioni-del-coordinatore-e-la-dismissione)):
its `agent:ready` and priority labels no longer count, its app is no longer one of devloop's,
and an issue it opened is an untrusted author's, which only a trusted user's `agent:ready`
admits. The readiness check no longer holds its issues for the operator: the same gate holds on
the issues the supervisor opens ([Authorization by the supervisor](#authorization-by-the-supervisor)).

The issues the supervisor proposes wait without `agent:ready` for the operator, and their body
often says so, unless the supervisor queues them itself, within the limits of
[Authorization by the supervisor](#authorization-by-the-supervisor) (#943;
[runbook](roles/supervisor.md)). The operator's `agent:ready` on
such a proposal is the operator's decision to queue it, on its title and body of that moment, as
for any issue opened by others ([AGENTS.md](../../AGENTS.md)) (#883). The prompt of the
[readiness check](#readiness-check-before-implementation) says, under "Who queued the issue", who
added the latest `agent:ready` and with which role (a trusted user, the supervisor's identity or
anyone else), and its rules say that a trusted user's label satisfies
a sentence of the issue that asks to wait for the operator: the check no longer reports it as a
gap. The supervisor's `agent:ready` is not a decision of the operator, and
the prompt never presents it as one. No label decides anything else: the decisions reserved to the
operator, the trust policy (the gates above, #595, #943, #644) and the ADRs still need their own
decision, as before.

As for the other label checks, the latest `labeled` event of the label decides: a trusted
user's `agent:ready` later replaced by the supervisor's on a stranger's issue no longer admits
it, nor approves its text any longer, exactly as an untrusted edit after the label would void
it. A supervisor's priority on an admitted issue changes the start order exactly as a trusted
user's would. The label approves the title and the body as they are; an edit by anyone outside
`trusted_users` afterwards, the supervisor included, voids it as usual.

Without `[roles].supervisor`, or without an app for it (the supervisor then acts with the
operator's `gh` login), only `trusted_users` count, as before.

#### Authorization by the coordinator

Removed with the coordinator role (#962, step 5 of
[ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#1-le-funzioni-del-coordinatore-e-la-dismissione)).
The coordinator's `/devloop authorize` (#607), the dispatcher's record of it ("Work authorized by
the coordinator", "Lavoro autorizzato dal coordinatore" in Italian, or "`/devloop authorize`
refused") and the label `agent:needs-coordinator` are gone: the dispatcher no longer reads the
command nor writes the record, `devloop setup` no longer creates the label, and nothing reads
it. The records already on the issues stay as history and authorize nothing; the label already
on the repository authorizes nothing either, and can be deleted. The issues the supervisor opens
are its own to authorize, under
[Authorization by the supervisor](#authorization-by-the-supervisor).

#### Authorization by the supervisor

The authorization of the issues the supervisor opens is the supervisor's (#943, point 1 of
[ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#1-le-funzioni-del-coordinatore-e-la-dismissione)).
Its `agent:ready` on such an issue is its authorization, and devloop holds it to four limits:

1. **The reason in a comment.** The label admits the issue only while a comment of the
   supervisor's identity, written after the latest change of the title or the body, holds its
   reason: the first line after the attribution header is text, neither a `/devloop` command nor
   a record of devloop. Without one the label is ignored, and the tick log says so (`issue #<n>:
   ignored agent:ready by <login>: no reason of the supervisor, in a comment written after the
   latest change of the title or of the body, holds for its current text`). A change of the
   text, by anyone, voids the reason: a new comment is needed. An implementation that waited for the base branch and whose text changed
   meanwhile does not start again: it leaves `agent:working`, and the supervisor queues it again
   with a new reason. Whether the issue is coherent with the direction of the project is the
   supervisor's judgement ([runbook](roles/supervisor.md)); devloop checks only that the reason
   is there.
2. **A readiness check.** Without `preflight` nothing says whether the issue touches the trust
   policy, so the supervisor's `agent:ready` does not admit its own issues: only a trusted user's
   does.
3. **The trust policy and the powers of a role stay the operator's** (#595). When the readiness
   check declares `trust_policy` other than `none` and the latest `agent:ready` is not a trusted
   user's, the check fails with a gap of kind `operator_decision` and the issue goes to
   `agent:needs-operator` without starting. The operator admits it by adding `agent:ready` again
   in person: a new check runs, and the gap is gone. The rule holds for a passed check reused
   too: if the supervisor adds `agent:ready` again after the operator's, the passed check reads
   as failed with that gap, and the issue goes back to `agent:needs-operator` before the
   implementation.

   The operator's `/devloop approve` admits it too (#644), without the `agent:ready` in person,
   when all of these hold: the check declares `trust_policy: covered`; at least one
   `/devloop approve` on the issue counts by the rules of #483 ("Approval with `/devloop
   approve`" in [Changes to the trust policy](#changes-to-the-trust-policy): a trusted user in
   person, without the attribution header, after the latest change of the title or the body,
   not changed after the takeover); the supervisor's reason holds for the current text, whoever
   added the label; and the latest `agent:ready` is the supervisor's. The approve is the
   operator's own decision on the text of that moment, and falls with any change of it: only the
   moment of the start is left to the supervisor, which the operator can still stop
   (`/devloop hold`, or removing the label). A `covered` that rests only on an ADR or on the
   body of the issue, without a `/devloop approve`, stays as above: the admission is the
   operator's. An `uncovered` issue stays not ready, and point 3 of the rule and
   `operator_only_paths` stay the operator's at the merge. An approve written after the block
   changes the hash of the request, so the check runs again and admits the issue.
4. **10 authorizations per UTC day.** The start of the implementation counts the authorization
   in the [turn journal](protocol.md#turn-journal), once per issue and text: a start again, even
   on another day, counts nothing. `[delegations] max_authorizations_per_day` lowers the cap, and
   only the operator raises it, with `max_authorizations_per_day_until`, under the
   [rule of the caps](#delegated-merge) of ADR 0013. Past the cap the issue does not start: the
   dispatcher answers on the issue with the reason ("Autorizzazione del supervisore rifiutata",
   with the day and the cap) and removes `agent:ready`, or `agent:working` on an implementation
   that waited for the base branch and starts again, and tells the operator, at most once per
   UTC day ([The notices of the queue](#the-notices-of-the-queue)). The next UTC day the count starts again,
   and the supervisor queues the issue again. Without a journal that can be written the cap
   cannot be verified, and the issue does not start (the label stays, for the next tick).

A trusted user's `agent:ready` needs none of this, nor counts. On the issues of trusted users and
of the other devloop apps the supervisor's labels count as above, with no reason and no cap.

### Instructions of the project and its web interface

The agents read the documents of the project that `[prompts] instructions` (and
`fix_instructions` for a fix or a sync) names, from their checkout
([Project data in the prompts](reference.md#project-data-in-the-prompts)): the project's binding
rules live there, in its repository. A project with a web interface writes its rules of
interface starting from the [UI and UX guidelines](ui-guidelines.md) (#1077): modal or page,
selection by the amount of data, the patterns users expect, accessibility, and how each rule is
checked, by a test or by the reviewer, with the sources. That document is a reference: devloop
does not read it and no prompt contains it; the turns get the project's rules, never the
document. To pass those UI rules (including the HTML mockup criterion and verifiable checks) to
implementers and reviewers only when work touches the interface, list the project's UI document in
a `[[prompts.conditional]]` group
([Instructions for one part of the project](#instructions-for-one-part-of-the-project)) and mark
each verifiable rule with `Verification: <how>` ([reference](reference.md#verifiable-rules)).

### Visual references of an issue

In a project with a visual specification, the operator may give the implementer and the fixer
the reference images of its views (#1061): `[visual_references]` in the
[local overlay](#local-config-as-an-overlay), with the directory of the images and the JSON index
of the views, off by default ([reference](reference.md#visual-references), with the format of
the index). An issue then lists the ids of the views it touches in a section of its own:

```markdown
## Viste visive

- `home`
- checkout
```

One section, titled "Viste visive" (any heading level, without case), with a bullet list of ids,
one per item, each maybe between backticks; ids are compared with their case, and a repeated one
counts once. A heading inside a code block, fenced or indented (four columns, a tab counting up
to the next stop of four), does not count. devloop never infers the views from
the diff or from the text: without the section the issue gets no reference, and with the table
off the section is ignored. A section that is repeated, empty or of another form, or an id the
index does not have, stops the issue before the implementer starts, with an escalation of class
`configuration` that says why: the operator corrects the issue or the index and adds
`agent:ready` again.

The implementer and the fixer find the images of the views, as they are in the commit the branch
of its first turn started from, in their worktree, for their turn only; a retry before the PR
keeps that commit, and so does the PR, so its fixes get the same images even after a sync or a
change of the references on `main`. The implementer lists
in the description of the PR the structural differences that remain against the references, each
with its reason. An agent whose CLI takes no images (agy) works without them, with a line in the
log.

With `ci_workflow` and `ci_artifact` in the same table (#1062), the reviewers also compare each
view with the screenshot of the head that the CI of the project took: the latest successful run
of that workflow on the exact head of the PR, acquired again at every review, so after a fix or
a sync too. The project takes the screenshots and uploads them with a `manifest.json` that
names the commit photographed ([reference](reference.md#visual-comparison-of-the-reviewers),
with the format of the manifest and an example of the job); devloop starts no application. A
structural difference (a block, a filter, a button, a table or a layout missing or different)
is a blocking finding of the reviewer, as any other; a difference of real content is not. When
the screenshots or the references are missing, unreadable, of another commit or not ready yet
because the CI is still running, the reviewer skips the comparison and devloop adds a
non-blocking note to the review: nothing more is required for the promotion or the merge. A
reviewer whose CLI takes no images (agy) skips it with a line in the log. A codex reviewer whose
turn fails with the images attached (a CLI refusing an image it cannot decode) runs once more
without them, with the same note.

### Instructions for one part of the project

`[prompts] instructions` in the project file lists what every agent reads before every turn on an
issue or a PR, whatever the work: put there the rules that hold for any change, such as
`AGENTS.md` and the guide of development. A rule that matters only when the work touches one part
of the project, such as the conventions of the web interface or of a public API, goes in a group
of `[[prompts.conditional]]` instead (#1074): its fragments reach the turns of preflight,
implement, review, fix and sync only of the issues that have the section "Viste visive" (`visual = true`), one of the
labels of the group (`labels`) or that name, in the title or the body, a path one of its globs
matches (`paths = ["apps/web/**"]`, #1078), and the other issues do not see them at all. A path
counts only when the issue writes it explicitly, in inline code (`` `apps/web/` ``) or as the
target of a local link, even for a file that does not exist yet; a path in plain text, in a code
block (fenced or indented) or in a comment of the issue does not count, nor an external URL or an absolute path. A
directory named (ending in `/`) activates the globs of the paths under it. Use a group when a
rule would be noise, or a waste of context, for most issues; keep in `instructions` what an
agent must never miss.

The groups of an issue are chosen at its first readiness check, or at its first implementation
when the check is off, and stay the same for that request, after a restart too: a label added
or removed later, or a table added or changed later, does not change them; a new text of the
issue chooses them again. The turns on the PR (review, fix, sync, #1075) get the same groups,
and add the ones the PR itself activates: a group whose glob matches a path the diff of the PR
touches (a PR that changes `apps/web/header.ts` activates `apps/web/**`, even when the issue
named no path), or whose label the issue or the PR has. They only add: a group stays active
until the PR closes, even when a later fix takes out the paths that activated it, and after a
restart too. The log names the groups active in each turn and why (`path apps/web/` for a
path), the ones the PR added apart (`added on the PR: …`). Keys, the syntax of the globs,
example and limits are in the [reference](reference.md#conditional-instructions).

The review has an item of its own for each group active on the PR (#1076): the reviewer checks
the diff against the rules of the group, and names the group at the start of the title of each
finding (`Group web: …`). A violation blocks the PR only for a rule you mark as **verifiable**,
and only when the reviewer cites the file, the line and the rule; any other violation of the
group is a non-blocking finding, a remark the implementer may follow or not. To mark a rule,
write it in a document the group names (in inline code or as a link, as in `instructions`), and
put right below it a line of its own that says how it is verified:

```markdown
- Every button has a label that a screen reader reads.
  Verifica: test
- Prefer short labels.
```

Here the first rule is verifiable and the second is not. Mark only the rules a reviewer can check
on the diff without a judgement of taste: one that a test, a command or a reading of the changed
lines settles (`Verifica: test`, `` Verifica: `grep -r 'color:' web/` ``). Keep each rule in a
paragraph or a list item of its own, so that the mark is right below its last line, and keep its
text stable: the reviewer quotes it, and devloop looks for the quotation in the document as the
base branch has it, so that a PR cannot mark its own rules. A rule without the mark stays a
recommendation. The convention and what devloop checks are in the
[reference](reference.md#verifiable-rules).

### Project direction

The operator's strategic direction of a project (#604,
[ADR 0002, second precisazione of 2026-11-23, point 7](../adr/0002-ruoli-e-responsabilita.md#seconda-precisazione-del-2026-11-23-modello-operativo-dei-ruoli-597))
lives in an issue dedicated to it, named by `[direction] issue` in the
[local overlay](#local-config-as-an-overlay), validated as `[report] issue`; like it, the issue
may stay closed, with the label `tracking:attiva`, and must not be locked
([Tracking issues in use](#tracking-issues-in-use)). The direction is a
comment of the operator on that issue whose first line is `## Direzione`:

```markdown
## Direzione
1. <theme> — <goal, what "done" means>; issue: #N, #M
2. <theme> — …
In pausa: <themes or issues not to touch for now>
Vincoli: <e.g. budget, what not to change>
```

- **Each direction is complete and replaces the one before**: it does not add to it. To change a
  theme the operator publishes the whole direction again. The comments before stay as history.
- **Only the latest comment that starts with the line `## Direzione`** (blank lines before it
  aside) **and is written by a user of `trusted_users` counts.** The other comments of the issue
  (questions, proposals of the coordinator or of the supervisor) are discussion and do not change
  the direction. The comment of an app, devloop's included, never counts as a direction, even
  with the heading.
- **devloop does not interpret the content**: it gives it back as it is. Its structure (the
  themes in order, "In pausa", "Vincoli", the issues it names) is for the coordinator, who
  translates it into priorities.

`devloop direction` prints the direction in force: a line with the issue, the author, the time
of the comment (and of its last edit, when edited) and its link, then the comment as written.
Without it, it says why: no `[direction] issue` configured, or no valid comment on it. A comment
of a trusted user written after the direction in force that looks like one (a line `Direzione`
as a heading of another level or in another case, or `Direzione:`) but does not start with the
line `## Direzione` is not used: a line in the log says so, with its link. `devloop status` has
a line on it as well, the first line of `devloop direction` (`direction: issue #N, comment of
<login> at <time>: <link>`, or `direction: none: …`); with `[direction] issue`, a failed read of
GitHub is a line of its own and does not stop `status`. Both read GitHub with the identity of
the ticks' reads and write nothing; the configuration is read at each run, so a new
`[direction]` needs no restart.

The coordinator and the supervisor read it with `devloop-pinned direction`, which their sudoers
allow, read only ([ops/README.md](../../ops/README.md); the step on the host:
[ops/host/migrate.md](../../ops/host/migrate.md#direzione-delloperatore-nei-sudoers-dei-ruoli-604)).
The coordinator translates it into priorities, with the priority labels
([Start order of ready issues](#start-order-of-ready-issues)) or in its orders to the supervisor:

- `priority:high`: what unblocks the first theme, and the critical operational problems;
- `priority:normal`: the work of the active themes;
- `priority:low`: the rest that is useful;
- out of the queue: the paused themes and the proposals off theme, reported to the operator in
  the summary.

A priority label the operator put on an issue wins over the direction. devloop itself does not
change: the start order is still that of the priority labels, and the direction never reaches
the prompts of the implementer, the reviewers, the readiness check or the conclave. Without
`[direction]` the roles behave as before: the priorities are those of the operator's labels.

### Choose who works on an issue or a PR

Who does each job is chosen in one model for every role
([ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md)): the agents the configuration admits
to the role, the default of the project, configured or chosen at runtime, and the choice for one
issue or one PR. The precedence: the choice for the issue or the PR, then the default at runtime,
then, for the implementer, the area map `[roles.implementers]`, then the configured default.

| Role | Agents admitted (configuration key) | Choice for an issue or a PR (command and label) | Default at runtime (command) | Who may choose | When it holds | Constraints |
|---|---|---|---|---|---|---|
| Implementer | `roles.implementer`, the keys of `[roles.implementers]`, every `<kind>-implementer` | on an issue, `/devloop agent implementer <kind>\|<kind>-implementer\|default [reason]` or the label `impl:<kind>`, scope only that issue; an area label of `[roles.implementers]`; on an open PR, `/devloop agent implementer <kind>\|<kind>-implementer\|default [reason]`, scope only that PR (`default`: back to the implementer of its marker) | `/devloop agent implementer <kind>\|<kind>-implementer\|default [reason]` on the issue of the [daily summary](#daily-summary), scope the whole project, in place of the area map too; it lapses when the overlay changes the default, the area map or the agents admitted | for one issue, the trusted users and the supervisor on the issues of trusted users and of devloop's apps; on a PR and at runtime, only the trusted users; never the coordinator | at the takeover, recorded in the `request` record and in the PR marker; a later choice on the issue does not change the implementer of an open PR; a change on the PR holds from its next fix or sync, never during a turn | one agent, never a reason that begins with the name of an admitted agent; the key serves the role; the agent is configured; not the same agent as the readiness check; areas that agree; on a PR, another agent than the one in effect, and a set of reviewers chosen for the PR still enough with it among the authors |
| Reviewers | `roles.reviewers` (or `roles.reviewer`), with `[review_policy]` | on an issue or a PR, `/devloop agent reviewers <kind>[,<kind>…]\|default [reason]` (the whole set, with commas and without spaces) or the labels `rev:<kind>` (each adds or removes one), scope only that issue or PR; the choice of an issue passes to its PR | `/devloop agent reviewers <kind>[,<kind>…]\|default [reason]` on the issue of the [daily summary](#daily-summary), scope the whole project: a subset of the pool, in its order; an open round keeps its reviewers; it lapses when the overlay changes the pool or the agents admitted | on an issue, the trusted users and the supervisor on the issues of trusted users and of devloop's apps; on a PR and at runtime, only the trusted users; never the coordinator | from the next round, recorded in its receipt; a round keeps its reviewers until it ends | a list never followed by a reason that begins with the name of an agent; the reviewers are in the pool; a set of labels not enough for the level stays pending; the independence can be verified (every record of a fix, of a sync and of a change of the implementer keeps its profile; at level 1 without `provider_quorum` the implementer of the marker is known by its profile or its key; at level 2 and with `provider_quorum` the marker records its profile); the key serves the role; the agent is configured; no reviewer signs with a role app; at every level, not the same agent as any author of the PR (the implementer of its marker, every fixer, every sync with conflicts, every implementer a change replaced, the implementer in effect), and at level 2 or with `provider_quorum` independent of each; at level 2 two distinct reviewers independent of every author; `provider_quorum`; `fallback_provider_ban` |
| Readiness check | `preflight` | none | none: the overlay and a restart | the operator, in the configuration | before each takeover | a reviewer key or a key without a role, never a key that may implement |
| Advisory reviewer | `review_policy.advisory_reviewer` | none | none: the overlay and a restart | the operator, in the configuration | on a PR in `agent:needs-operator` | a reviewer key or a key without a role; outside the quorum |
| Findings-only reviewer | `review_policy.findings_reviewer` | none | none: the overlay and a restart | the operator, in the configuration | each level 2 round of a PR signed with the implementer app | the same agent as the implementer, another model, outside the pool and the quorum |
| Conclave | `conclave` | none | none: the overlay and a restart | the operator, in the configuration | on a block | three distinct agents, never an implementer key |
| Supervisor | `[roles.supervisor]` (or `roles.supervisor`) | none | `devloop role switch supervisor`, a command of the host | the operator, on the host | from the restart of its session | a CLI ready for the user of the role |
| Host agent | the session of the host | none | `devloop role switch host`, a command of the host | the operator, on the host | from the restart of its session | a CLI ready for the user of the role |

The takeover, the selection of the reviewers and the review turn evaluate these constraints with
one function, with the data each of them reads (ADR 0012, P12-1): a choice that breaks one sends
the issue to the operator as `configuration` at the takeover, and leaves the PR without
reviewers, for the operator, at the round. `devloop status` shows, for each ready issue and each
open PR, the implementer and the reviewers in effect, the source of the choice (`command`,
`label`, `runtime default`, `area`, `default`) and its scope, the issue or the PR only, or the
whole project, the default at runtime of each role with its scope, and a
line for each `impl:` label without the record of its choice or record without its label
([Implementer and reviewers in `devloop status`](reference.md#implementer-and-reviewers-in-devloop-status)).
`devloop role switch` changes the overlay with a copy, restarts the service and the session of
the role ([Role setups of a project](#role-setups-of-a-project)).

Every issue goes to `roles.implementer` unless a choice for the issue, the default at runtime
(below), or an area label, gives it to another (#407, ADR 0005, D7; ADR 0012, P12-2, P12-5). The choice for one issue is a command on the
issue, `/devloop agent implementer codex <reason>` (the kind, or the whole key
`codex-implementer`; `default` removes the choice; the reason may continue on the lines below),
or the label `impl:codex`. The dispatcher answers at the next tick with an `agent-choice` record
on the issue, which says the scope, only that issue, and is the only data the takeover reads;
the `impl:` labels show it: it adds the label of the agent chosen, creating it if needed, and
removes the others. A label added by whoever may choose is a request like the command, without a
reason, and the latest event, command or label, decides, in the order of the issue's timeline
even within the same second. Every event counts, a label added and removed between two ticks
included, and a command written while devloop was stopped is answered at the first tick, however
long ago. A choice that breaks a constraint is
refused, with why, and changes nothing; a refused label is removed. A reason that begins with
the name of an admitted agent, as in `/devloop agent implementer codex claude`, is refused at
once: the implementer is one agent. The label of anyone else is removed, the label of the
choice removed by anyone else is added back, and the label of the choice removed by whoever may
choose counts as `default`; the command of anyone else is ignored and only logged. The `impl:`
labels of before keep working: those an issue has before the second of the first tick of the
dispatcher with the command, a time kept in `state_dir` (`agent-choice-start.json`), count as
choices with source `label`; every event of that second or later is a request, in its order. An area label of `[roles.implementers]` (empty by default) gives the
issue to the implementer it maps to, when no choice for the issue holds; area labels count under
the same rules as the supervisor's labels above: only while the issue has them, and only when
their latest `labeled` event comes from a trusted user, or from the supervisor on an issue of a
trusted user or of devloop's apps. The implementer is fixed at the takeover and recorded in the
`request` record and in the PR marker: a later choice on the issue does not change the
implementer of an open PR. At the takeover the choice in effect is checked again: an implementer no longer
configured, area labels that lead to different implementers, or an implementer that is the same
agent as the readiness check, send the issue to the operator as `configuration`. The texts of
the answers are in the
[reference](reference.md#the-command-devloop-agent-implementer). Every implementer signs with
the implementer app once the keys are renamed by role
([the keys by role](reference.md#the-implementer-app-and-the-keys-by-role)); off by default.

**The implementer of an open PR** (ADR 0012, P12-6, D9 (b)). The same command, written on an
open PR by a trusted user, changes who makes its fixes and its syncs, for that PR only: the
typical case is an implementer left without quota with a PR half done, which no longer has to be
closed and started again. `/devloop agent implementer codex <reason>` gives the next fix, the
next fix asked with `/devloop fix` and the next sync of the PR to `codex-implementer`;
`/devloop agent implementer default` goes back to the implementer of the PR marker. It never
changes a turn already running: the dispatcher answers the command at the first tick after it,
and the turn that comes next is the new agent's. The supervisor, the coordinator and anyone
else cannot ask for it: their command is ignored and only logged. The grammar and the refusals
are those of an issue; the agent already in effect is refused too, and so is a change that would
leave a set of reviewers chosen for the PR without enough reviewers. The dispatcher answers with
an `agent-choice` record on the PR, the record of the change: the new implementer and the one it
replaces, with its key and its profile, who, when, the reason and the scope, only that PR. The
PR marker keeps the initial implementer: the profile of every implementer of the PR stays, the
initial one in the marker, those of the fixes and of the syncs in their records, those replaced
in the records of the changes, and no change removes one. Each of them is an **author** of the
PR: no reviewer of that PR is the same agent as any of them, at level 1 as at level 2, with or
without `provider_quorum`, in the selection and in every model the review turn runs. After
claude, then codex, then agy, none of the three reviews that PR; when the pool has no other
agent, the answer to the change says so, and the next round goes to the operator. A record
without a profile leaves the independence unverifiable, at level 1 too. At the fix and at the
sync the implementer chosen is checked again, after any change, `default` included (configured,
not the same agent as the readiness check), with the outcome of before: the PR goes to the
operator as `configuration`. The commands for the implementer and the choices of the reviewers
of the PR are answered in the order they were written, each with what the choices before it
left. Every implementer of the PR also counts for the extension of the budget: on a PR that the
supervisor's agent implemented, before or after a change, it stays with the operator. The texts
of the answers are in the
[reference](reference.md#the-implementer-of-an-open-pr).

Every round chooses its reviewers from `roles.reviewers` unless a choice for the issue or the PR
narrows them (ADR 0012, P12-3, #784). The choice is a command on the issue or on the PR,
`/devloop agent reviewers codex,agy <reason>` (the kinds or the whole keys, separated by commas
without spaces: the list is the whole set and replaces the one in effect; `default` removes it),
or the labels `rev:codex`, `rev:agy`: a label added by whoever may choose adds that reviewer to
the set in effect, or opens one, and a label removed removes it; without the last one the choice
goes back to the default. Commands and labels apply in the order of their events. The dispatcher
answers with an `agent-choice` record of the reviewers, which says the scope, only that issue or
PR, and shows the set with the `rev:` labels, creating them if needed. Each reviewer added must
be in the pool and meet its constraints (configured, not signing with a role app, not the same
agent as an author): one that breaks them is refused, with why, and its label removed, while the
other events stay. The whole set must be enough for the level (how many, distinct, independent,
`provider_quorum`): a command whose list is not is refused; a set built with the labels that is
not enough yet **stays pending**: the record in effect does not change, the labels stay, the
answer says what is missing (at level 2, a second reviewer independent of the first), and the
set is read again at each change of a `rev:` label. So `rev:codex` and then `rev:agy` on a level
2 PR form the pair. While a set is pending the rounds use the set in effect, or the default. A
reason that begins with the name of an agent, as in `/devloop agent reviewers codex claude`, is
refused at once, and the answer proposes `codex,claude`. On an issue the trusted users and the
supervisor (where its labels count) choose; on a PR only the trusted users; the coordinator
never. The choice holds from the next round: an open round keeps the reviewers of its receipt,
and the choice voids no approval, of this PR or of any other, nor changes the version of the
policy, which stays that of the pool (D7 (b)). The choice of an issue passes to its PR when the
PR opens, in its marker; a choice on the PR replaces it. At each round the set is checked again
with the data of the round, and only its reviewers still in `roles.reviewers` count: one no
longer enough (the level rose, a fix added an author, a reviewer left the pool) leaves the PR
without reviewers, for the operator, as before. On a PR the level a choice is checked at is that
of its head, the sensitive paths of its diff included, before the first round too. The open findings of a reviewer the set
leaves out stay open and go to the fix as any other; the reviewers of the later rounds close them
together, when each marks them `resolved` or `withdrawn`, as the findings of the findings-only
reviewer (D10 (a)); an open finding never brings the reviewer left out back to the round. The
texts of the answers are in the
[reference](reference.md#the-command-devloop-agent-reviewers).

**The default at runtime** (ADR 0012, P12-5). The same command, written on the issue of the
[daily summary](#daily-summary) (`[report] issue`), changes the implementer or the reviewers of
**the whole project**, without the overlay and without a restart: the typical case is an
implementer left without quota, whose work all goes to another agent.
`/devloop agent implementer codex <reason>` gives every issue taken from then on to
`codex-implementer`, the issues with an area label of `[roles.implementers]` included, unless a
choice for the issue holds; the answer lists the areas it takes the place of.
`/devloop agent reviewers agy <reason>` makes each new round of a PR without a choice of its own
choose among `agy-reviewer` only; an open round keeps its reviewers, no approval is voided and the
version of the policy, that of the pool, does not change (D7 (b)). `default` goes back to the
configured default. Every answer says the scope, the whole project, and `devloop status` shows the
default at runtime of each role. Only the trusted users choose it: the command of the supervisor,
of the coordinator or of anyone else is ignored and only logged. A default at runtime that the
overlay would refuse at startup (an agent not admitted, an implementer that is the same agent as
the readiness check) is refused; at the takeover and at the round the checks of before stay. It
is kept in `state_dir` (`agent-defaults.json`), never in the overlay, and every change is in the
journal. It survives a restart, a new pinned copy included, and **lapses** when the overlay no
longer has the configured default or the area map it replaced, or no longer admits its agent:
devloop says so in its log, in the journal and with a comment on the issue of the summary.
Without `[report] issue` the command does not exist. The details and the texts are in the
[reference](reference.md#the-runtime-default-of-the-project).

The labels of the agents (ADR 0012, P12-4, D4 (a) and (c)): `devloop setup` creates `impl:<kind>`
for every implementer admitted, the default's included, and `rev:<kind>` for every reviewer of
`roles.reviewers`, with the description of the agent and of the role; only a key of the form
`<kind>-<role>` has one. The first choice that names an agent configured later creates its label
too; neither `tick` nor `run` creates them at startup, and `devloop status` warns of those still
missing. An agent removed from the configuration keeps its label: devloop deletes no label, and
`setup` only updates its description (`agent not configured`). `devloop status` lists, a line
each, the open issues and PRs whose choice in effect still names it; at the takeover or at the
round that choice is not applied, as above: the issue goes to the operator as `configuration`,
and the PR is left without the reviewers it lacks, for the operator
([the agents' labels in the reference](reference.md#the-labels-of-the-agents)).

Once the keys are renamed, claude can join the reviewer pool as its third reviewer,
`claude-reviewer`, last and with another model than the implementer's (#409, ADR 0005, P5-5).
With `[review_policy] provider_quorum = true`, off by default, every agent declares its
`provider`; a reviewer must differ by tuple from everyone who wrote the PR, at least one
reviewer of the round is of another provider, a reviewer never falls back on a model of an
author's provider, and a new round skips a reviewer whose models are all remembered unavailable
(a reviewer whose quota group is remembered exhausted is skipped at a new round even without
`provider_quorum` or `fallback_models`, never mid-round and never dropping an owner of an open
finding: ADR 0010, section 3.3, #1090).
See
[Reviewers by provider and the third reviewer](reference.md#reviewers-by-provider-and-the-third-reviewer).
With `[review_policy] fallback_provider_ban = true` (#410, ADR 0005, P5-6), off by default and
independent of `provider_quorum`, a reviewer never falls back on a model of an author's provider
at either level, and a reviewer of the pool that falls back on the provider of an agent that may
implement stops devloop at startup: see
[No fallback on the authors' provider](reference.md#no-fallback-on-the-authors-provider).
With `[review_policy] findings_reviewer` (#416, ADR 0005, D8), off by default, a reviewer of the
same agent as the implementer, with another model and outside the pool, reviews each level 2
round of a PR signed with the implementer app for its findings only: they go to the fix and the
quorum closes them, while its approval never counts nor takes the place of a missing reviewer.
Since `claude-reviewer` is in the pool (#499), it takes a key and a GitHub App of its own, such
as `claude-findings`. See [Findings-only reviewer](reference.md#findings-only-reviewer).

### When the second reviewer starts

`[review_policy] second_reviewer` (#521), in the local overlay, decides when the second reviewer
of a level 2 round starts, to spare the quota of the scarcest agent:

- `parallel` (the default): both reviewers of the pair run together, as before.
- `sequential`: only the first of the pair runs (the first in the order of `roles.reviewers`).
  The second runs on the same head only once the first approved; a `needs_operator` for the trust
  policy without findings of its own counts as an approval, and starts it. A request for
  changes, or for a decision of the operator, closes the round with the first verdict alone.
- `parallel_cancel`: both run together, and a request for changes (or for a decision) of the
  first stops the second's turn, recorded as cancelled: no `tool_failure`, no escalation.

A round closed by the first reviewer goes to the fix, or to the operator, and counts against
`max_review_rounds` as any round; it lacks no verdict, so the supervisor's `/devloop rereview`
does not apply to it. Quorum, receipt and merge conditions do not change, and a value other than
the three stops devloop at startup. With a set of reviewers chosen for the PR
([Choose who works on an issue or a PR](#choose-who-works-on-an-issue-or-a-pr)) the first of the
pair is the first of the set in the order of `roles.reviewers`. See
[When the second reviewer starts](reference.md#when-the-second-reviewer-starts).

### Work grade

Every issue at takeover and every PR head is classified into one of three work grades: `small`,
`normal` or `large` ([ADR 0010](../adr/0010-quota-per-gruppi-e-modello-secondo-il-lavoro.md#52-chi-assegna-il-grado),
Q10-5, #1103):

- **Issues** (for the implementer): from the [readiness check](#readiness-check-before-implementation)
  (`grade`, `grade_reason`, `security`), or `normal` by default when the readiness check is off.
- **PRs** (for reviewers, fixers and conflict syncs): from the PR's full diff against `main`
  (`small`: at most 40 changed lines across at most 3 files, no binary file, review level 1 and
  no section 5.3 exception; `large`: more than 400 changed lines or more than 15 files;
  `normal`: the rest). A PR's grade may rise between heads and never goes down when the diff
  shrinks.
- **Override labels:** `grade:small`, `grade:normal` and `grade:large` (created by
  `devloop setup`), on issues and PRs, override the readiness check and the diff when currently
  present and added by a trusted user — or by the supervisor on issues and PRs opened by a
  trusted user or a devloop app ([Labels from the supervisor](#labels-from-the-supervisor), D-G).
  Two or more admitted `grade:*` labels on the same issue or PR escalate to the operator as
  `configuration`.
- **Minimum `normal` exceptions** (ADR 0010, section 5.3, prevailing over labels): review
  level 2, a security finding in any round of the PR or `security: true` from the readiness
  check, operator-only paths (including CLI instruction files and CLI configuration), and
  trust-policy paths, readiness-check `trust_policy` other than `none` or a reviewer declaring
  the trust policy touched in any round.

The grade, its source and its reasons are recorded in the `request` snapshot, the PR marker, the
policy receipt's `reasons`, the authenticated `fix` and `sync` markers (so the grade acquired on
a fix or conflict sync is recovered across restarts even without the optional ledger) and the
ledger turns (`implement`, `review`, `fix`, `sync`). An agent may declare a scale,
`[agents.<key>.grades.small]` and `[agents.<key>.grades.large]`, off by default: then the
implementer works with the model and effort of the grade of the issue, the fixers and the
reviewers with those of the grade of the PR, and the receipt binds them
([Model and effort by grade](reference.md#model-and-effort-by-grade), Q10-6, #1104).

The quota left shifts the grade, only downwards and only for an agent with a `small` grade in
its scale (ADR 0010, section 5.4, D-D, D-H, Q10-7, #1105): when the weekly window of its quota
group has less than `shift_percent` of `[quota]` (default 30%) left, with the reset more than 24
hours away, on a reading not older than `max_age_hours`, that agent does a `normal` work at
`small`, and its turn records the grade `small` with the source `quota`. A missing or old
reading, a `large` work, a section 5.3 exception or an agent without scale keep the ordinary
grade. On a PR the decision is taken once, at its first round, and kept for every later head
unless the diff makes it `large`, so a new reading never changes a reviewer's profile nor voids
its approval ([The quota left shifts the grade](reference.md#the-quota-left-shifts-the-grade)).

### Readiness check before implementation

With `preflight = "<agent>"` in the configuration, an issue is checked before the implementer
starts on it (#114). The distributed `devloop/config.toml` leaves it **disabled**, with a
commented example: enabling it is the operator's decision. Without `preflight`, issues start as
described above.

The checker is a configured agent other than the implementer: a key without a role or, since
#499, a reviewer key such as `codex-reviewer`, never an implementer key. It runs in review mode (the
read-only arguments and sandbox of a reviewer, see [Configuration](reference.md#configuration)) in a
disposable detached worktree at `origin/main`, `issue-<n>-preflight`, removed afterwards, and
gets the implementer's context: title, body and the comments of `trusted_users`. Its answer
follows [`devloop/schemas/preflight.json`](../../devloop/schemas/preflight.json):

- `ready`, a boolean;
- `gaps`, each with a `kind` (`operator_decision`, `default_available` or `tool_unavailable`),
  a `description`, the `code_refs` that show it, a `proposed_default` (`""` if none) and
  `repository_dependent` (#270), `true` when the gap closes by itself once `main` gains some
  content (a prerequisite not merged yet, a file that does not exist yet), whatever its `kind`;
- `split`, how to divide an issue too large for one run, `""` if not needed;
- `trust_policy` and `trust_policy_reason` (#472): whether the change the issue asks for touches
  the [trust policy](#changes-to-the-trust-policy), `none`, `covered` or `uncovered`, with the
  parts touched and the decision of the operator that covers them, or why none does. The check
  gets the rule of the review prompt, whole, and the comments that may record a decision of the
  operator on the issue;
- `references` (#1068): the library, the components or the conventions the project declares in
  its rules for the area the issue touches, and an existing element that already does what the
  issue asks, each on one line with its file, or `[]`. They are informative, never a gap: the
  comment of the check lists them under "References for the implementer", and the implementer
  gets them in its prompt, so that it reuses them
  ([The reuse](reference.md#evidence-of-a-blocking-finding));
- `grade`, `grade_reason` and `security` (ADR 0010, Q10-5, #1103): the [work grade](#work-grade)
  assigned to the issue (`small`, `normal` or `large`), its reason and whether the issue has
  security implications. When `security` is `true` or `trust_policy` is other than `none`,
  devloop enforces at least `normal` regardless of `grade` or labels.

The prompt also says who added the latest `agent:ready`, and with which role (#883): only a
trusted user's label is the operator's decision to queue the issue
([Labels from the supervisor](#labels-from-the-supervisor)).

An issue is ready only if the agent says so **and** lists no gap and no split: a
`default_available` gap blocks too, until a trusted comment accepts the proposed default. A
default the repository or the issue already prescribes is not a gap. An `uncovered` change to the
trust policy is a gap of kind `operator_decision` that devloop writes itself, first, with the
question "Do you approve the change to the trust policy described here?" (in the project's
[language](reference.md#language-of-the-texts), #632): the issue goes to the
operator, never to the supervisor; a `covered` one is shown in the comment of the check, with
the decision it cites.

Two checks of the prompt end in a `default_available` gap with its default (#823):

- **Size and split.** The checker estimates how large the work is, and proposes to split the
  issue when it expects more than about 1,000 changed lines, when the issue has more than 3
  blocks of independent acceptance criteria, or when the title joins two pieces of work. The
  default is the split itself: child issues as vertical slices, each complete and verifiable on
  its own, with the order among them as dependencies, created by the operator or by the
  supervisor when its delegations allow it. The proposal is in the gap, not in `split`: it is
  not a block, and the issue waits until a trusted comment accepts the split or decides, with a
  reason, to keep the issue whole. `split` keeps its use, and an outcome with it stays an
  `operator_decision`.
- **Autonomy.** The checker verifies that the turn can finish the work without questions and
  without people: the decisions it needs are taken, the commands and access it needs are among
  those a turn allows (`write_args` or `write_commands`, no root, nothing on the host), and the
  acceptance criteria are verified by the tests of the repository. The checker does not see the
  permissions in force, which the overlay may change: it judges from what the issue and the
  repository declare and certifies no allowlist. A part that only the host or a person can
  verify gets the default of #810: the tests of the PR cover the properties and the simulated
  verdicts, and the real verification is a `host_step` the PR declares, a step on the host after
  the merge, not an `operator_step`, whose confirmation the merge would wait for (#1064).

**How to write the acceptance criteria.** devloop reads them from the first section whose
heading is "Criteri di accettazione" or "Acceptance criteria", one criterion per item of a
checkbox list (`- [ ]`), of a numbered list (`1.`, `1)`) or of a bullet list (`-`, `*`, `+`,
#878), also mixed in the same section. Indented lines and nested bullets continue the item above
them, and so does any nested item under a bullet; text is not a criterion.
A section from which devloop recognises no criterion, only text for example, is a
`default_available` gap that devloop adds to the check itself, with the default "the items of the
section, one per criterion": accept it, or rewrite the section as a list. The full rules are in
[Acceptance criteria coverage](protocol.md#acceptance-criteria-coverage).

A decision that an ADR on `main` records as taken by the operator ("Decise dall'operatore") counts
as an operator decision for the issues that cite it (#367): `docs/adr/` is in
`operator_only_paths`, so it reaches `main` only through the operator's merge. A point the ADR
leaves open, or an ADR that is only proposed, settles nothing and stays an `operator_decision`
gap. The lifecycle of an ADR, from proposal to the recorded decisions, is in
[`docs/adr/README.md`](../adr/README.md). This rule is this repository's datum in the prompt, in
`[prompts.adr]` of its project file (ADR 0006, R4): the directory, which must be in
`operator_only_paths`, and the words of the ADRs. A project without it gets no such rule, and
a decision in its ADRs settles no gap
([Project data in the prompts](reference.md#project-data-in-the-prompts)).

The outcome is a comment on the issue, with a marker that records it and a hash of the request
(see [Readiness check records](protocol.md#readiness-check-records)). The outcome is reused
while the hash stays the same:

- **ready**: the issue starts on a later tick, in the usual order and within `max_open_prs` and `max_parked_prs`.
  The implementer starts only if the hash read just before still matches;
- **not ready**: the issue goes to `agent:needs-operator` (it keeps `agent:ready`), and the comment
  lists the gaps with the proposed defaults and the split. If `agent:needs-operator` is removed
  without changing the issue, the next tick blocks it again with the same outcome. When every
  gap names a missing prerequisite, and there is no split, the issue is handed to no one
  instead: devloop adds the prerequisites as "blocked by", or asks the supervisor for them
  ([Missing prerequisites](#missing-prerequisites), #672). When every gap is a tool not
  available, the check escalates as a technical impediment instead
  ([Tools not available](#tools-not-available), #1184).

An issue blocked by the check is examined again on every tick, even in `agent:needs-operator`. A
new check runs when the hash changed (a trusted user decided a point, accepted a default, or
edited the issue) or when a trusted user wrote a comment whose **first line** is
`/devloop recheck`. Each request starts one check: it counts only if written after devloop's
latest record on the issue. The command is ignored, and logged, when anyone outside
`trusted_users` writes it. If the new check passes, the dispatcher removes `agent:needs-operator`
and the issue goes back in the queue.

A failed check is also repeated, without a change to the text and without `/devloop recheck`
(#270):

- **when `main` advances**, if at least one gap is `repository_dependent`: such an outcome holds
  only for the commit of `main` it ran on, recorded with it. The first tick that finds `main` at
  another commit checks the issue again, within the free PR slots of the tick like any check
  nobody asked for; if the prerequisite has arrived, the check passes. A failure whose gaps all
  concern the text holds as before, whatever `main` does;
- **when `agent:ready` is added again** after the failed check, by someone who may admit the
  issue: a trusted user or, where its labels count, the supervisor's app
  ([Labels from the supervisor](#labels-from-the-supervisor)). The supervisor only asks for the gaps to be
  evaluated again; it decides a default with `/devloop decide`. The latest `labeled` event of
  `agent:ready` must come after the check's comment (a label in the same second does not count);
  a label from anyone else is ignored, as it does not admit the issue at all.

Checks recorded before #270 carry neither the commit nor `repository_dependent`: they keep
holding for their text alone, devloop does not infer the dependency from their descriptions, and
`agent:ready` added again repeats them too. The next check records both.

A check nobody asked for (the text changed, `main` advanced) runs only for a block the check
owns: when the check owns `agent:needs-operator` is described in
[Readiness check records](protocol.md#readiness-check-records). A note of the supervisor, such as
its "Decisione per l'operatore" listing the options, does not take the block away from the
check: only a comment of the supervisor with an escalation or a readiness check record does
(#468). A record of the coordinator's `/devloop authorize`, which did not take it away either
(#722), is no longer written (#962): one already on an issue counts as any other text devloop
may have published, and leaves the block to the operator.

A request of a person, `/devloop recheck` from a trusted user or `agent:ready` added again by
someone who may admit the issue, needs less (#468): the block need only be still the issue's
**latest**. The latest check set it (class `operator_decision` or `preflight_default`), no
escalation of another class came after it, and the label was not added again by anyone else.
Any other comment after the check, with the header or not, does not stop the request. When the
check runs, the block is the check's again: a pass removes it, a failure keeps it, unless it is
routed again to the supervisor (below). A request
that runs no check, because the latest block is another one (an escalation of another class, for
example), leaves the block in place: devloop logs why and answers once on the issue with a
"Readiness check not run again" comment ("Controllo di prontezza non ripetuto" in Italian) that
gives the reason. The answer spends a
`/devloop recheck`; an `agent:ready` added again is answered once for each time it is added.
An issue in `agent:needs-supervisor` (a recheck that failed and went to the supervisor as
`tool_failure`, for example) runs no check either: a request there gets the same answer, naming
the escalation the issue waits on, and every block stays.

Each new outcome of a check on a block the check owns is routed again from its own class, as a
new escalation would be (#928). When an earlier check of class `operator_decision` (an
`operator_decision` gap, for example) set `agent:needs-operator`, and the new check, once its
cause is solved, leaves only `default_available` gaps (`preflight_default`), the escalation goes
to the supervisor in merge mode `auto` (or with `[merge] supervisor_escalations`), under the same
conditions as a new one: the dispatcher writes the escalation record with `to: supervisor`,
adds `agent:needs-supervisor` and removes `agent:needs-operator`, and the supervisor's
`/devloop accept-defaults` or `/devloop decide` applies. A new outcome that still has a gap the
operator must decide keeps the block with the operator, where a command of the supervisor is
answered as not applicable. A command of a trusted user applies on the escalation passed to the
supervisor too. A block someone else set, or that the check no longer owns, stays with the
operator whatever the new outcome.

Each check is an agent action: it takes a slot of `max_actions_per_tick`, and a check of an
issue that may start also takes one of the free PR slots of the tick. It runs under
`agent_timeout_seconds`. A check that fails or times out sends the issue to
`agent:needs-operator` with a comment, removing `agent:ready` like any failed step, and the
implementer does not start. The check runs on the checker's chain of
[fallback models](reference.md#fallback-models) like any other turn (#148): an unavailable model
(a quota exhausted, for example) leaves the check to the next one, and the issue goes to
`agent:needs-operator` only when no model is left. An agy check stopped on a denied permission
is first run once more, told what was denied and which commands it may run
([agy permissions](reference.md#agy-permissions), #180, #319). An agy check or review whose
model is denied twice moves to the next fallback model, and the denied model is skipped for
`denied_cooldown_hours`; without another model it escalates naming the model and the command.

#### Tools not available

A check whose gaps are all `tool_unavailable`, with no split, could not read the checkout or run
the verifications it needed (#1184, [the operator's
decision](https://github.com/brushtyler/devloop/issues/1184#issuecomment-8202451702)): a
technical impediment, not a decision. A `tool_unavailable` gap that is `repository_dependent`
or names a `prerequisite` does not count as one: `main` advancing or the prerequisite closes it,
as above. The check's class is then `tool_failure`, and it escalates as a check whose agent
failed does:

- the comment of the check keeps its gaps, the evidence of the impediment, and sets no block of
  its own; an escalation of class `tool_failure` follows it, which names the technical
  impediment and repeats the descriptions of the gaps, with the step `preflight` and the key of
  its input (the commit of `main` and the hash of the request);
- in `"auto"`, or with `[merge] supervisor_escalations`, it goes to the supervisor
  ([routing](#escalations-to-the-supervisor)), otherwise to the operator. The issue keeps
  `agent:ready`, and only it stops: the other issues and PRs go on;
- once the tool is back, `/devloop retry` (of the supervisor, or of a trusted user on the
  escalation to the operator) runs the check again, and so does the `/devloop recheck <reason>`
  of the app of the control plane where its delegation is on
  ([Retry of the control plane](#retry-of-the-control-plane)), within the caps already in force:
  at most two runs again of the same input, retries and rechecks together, then the operator,
  and the caps of the unblocks of the app. No permission changes: `accept-defaults` and `decide`
  do not apply to it, and a trusted user's `/devloop recheck` gets the answer of a block the
  check did not set, as on any escalation of another class;
- the new outcome is routed from its own class: a pass lets the implementer start, the same
  outage escalates again on the same key, and a gap of product, trust or explicit requirements
  goes to the operator as `operator_decision`.

A mixed outcome, a tool not available with any other gap, keeps the class `operator_decision`
and its gate. Unlike any other failed check, an outcome of class `tool_failure` holds for no
input, as a check whose agent failed records none: its escalation keeps the issue stopped, not
the outcome. Once that escalation no longer holds the issue, because the `/devloop resume
<reason>` of the app of the control plane lifted it or someone removed `agent:needs-operator` or
`agent:needs-supervisor` by hand, the next tick runs the check again on the current commit of
`main`, also after `main` advanced (when a retry of the old input is `superseded`) or after the
limit of the retries. A block someone else set stays with the operator, as for any outcome; once
it is removed, the check runs again too.

### Conclave on a block

With `conclave = ["claude-reviewer", "codex-reviewer", "agy-reviewer"]` in the configuration
(#141, part 2 of #114), a block gets a conclave of three agents that votes on one written
resolution. Its members are reviewer keys or keys without a role, never an implementer key
(#499): a block of an implementer key, whose agent is not a member, convenes none. The distributed
`devloop/config.toml` leaves it **disabled**, with a commented example: enabling it is the
operator's decision. Without `conclave` the escalation is the one described above, and nothing
else happens. A `UNANIMOUS` decision restarts the work once (#142, [After a unanimous
decision](#after-a-unanimous-decision)), and a trusted user can annul it with `/devloop veto`
([Veto](#veto)). With any other outcome nothing is unblocked: the issue or PR stays in
`agent:needs-operator`, and the operator decides as before.

**When.** A block is an escalation to the operator of one of these kinds, when it is the latest
escalation of the issue or PR and nothing moved the item on after it (a review, fix or sync
record, a command applied, a passed readiness check, a policy record of no escalation):

- the implementer or a fixer that stopped as `blocked` (`Work blocked`, `Lavoro bloccato` in
  Italian): its notice, written
  with the agent's identity, records the agent, the step, the commit it started from and the
  reason. A sync that stops is not a block of the conclave;
- a review round whose verdict is `needs_operator` for a decision; one for the
  [trust policy](#changes-to-the-trust-policy) is no block (#434). With `conclave` configured the
  **first** such `needs_operator` suspends the round: its verdict applies at once, even while the policy receipt
  still waits for other reviewers, and none of them is asked. When several reviewers of the round
  asked for the operator, the first record of the round is the block and its author the
  proposer: the round opens one conclave.

An item in `agent:needs-supervisor` gets none.

**Members.** The three agents of `conclave`, distinct by GitHub identity and by `(kind, model,
effort)`; the configuration refuses fewer or more than three, an unknown agent or two equal
tuples. The agent that stopped is one of the three and makes the proposal; the other two vote,
in configuration order. When the agent that stopped is not one of the three, or two of them share
an identity (without GitHub Apps every agent has the operator's), there is no conclave: the
escalation stays as it is, and the log says why. The three stay distinct on [fallback
models](reference.md#fallback-models) too: a member may run only on a model whose tuple differs
from the profile each other member contributed with, as the record keeps it, and from the
configured one of each member still to be asked. A fallback that would coincide is not used; with
no model left the contribution fails. Every contribution records the profile it was given with.

**Protocol.** It is finite:

1. the agent that stopped gets its reason and the context, and writes **one** resolution
   ([`devloop/schemas/conclave_proposal.json`](../../devloop/schemas/conclave_proposal.json):
   `reserved`, `resolution`, `reserved_reason`, `operator_question`, `options`), or declares
   that the gap falls in the perimeter reserved to the operator;
2. the other two get the context, the reason and **exactly that text**, identified by its
   SHA-256, and vote `APPROVA` or `BLOCCA` with their reason
   ([`devloop/schemas/conclave_vote.json`](../../devloop/schemas/conclave_vote.json): `vote`,
   `reason`, and the same reserved fields). There are no negotiated revisions. Before each vote
   the dispatcher checks that the recorded text still has its hash, and every vote records the
   hash it was given on.

The resolution may be at most 4000 characters, every other text 1000, and the options at most 5
of 200 characters each: an answer beyond these limits is a failed contribution.

**Reserved perimeter.** The conclave never decides on rollout and activation on real runs, budget
and costs (extensions of budget and of rounds included), credentials and permissions, trust
rules, or merge (the revisions of the replay gate baseline left the list with the SSDLC engine,
ADR 0007, R1). A member that flags it writes the
question for the operator and the options. When the proposer flags it, the conclave ends at once:
no proposal and no votes.

**Outcome.**

- `RESERVED`, when any member flagged the reserved perimeter: it prevails over everything. The
  comment holds the question for the operator with the options;
- `UNANIMOUS`, with three consents: the proposal and two `APPROVA`;
- `BLOCKED`, with even one `BLOCCA`, a member that failed or timed out, which counts as `BLOCCA`
  and not as an abstention, or a context that changed. After a first `BLOCCA` or a failure the
  other vote is still collected, because it may flag the reserved perimeter; after a first
  voter's flag of the perimeter too, because it may write its own question for the operator.

Every missing contribution is recorded as `missing`, with its reason.

**Substitute vote of the operator.** A voter whose call fails (an exhausted quota, a CLI in
error, no distinct fallback model left) does not close the conclave (#605): its vote **waits for
the substitute vote**, until `conclave_substitute_timeout_seconds` (default 7200, two hours)
from that first unavailability. The record says which member is missing and why, and keeps the
deadline in UTC, so that it survives a restart; the other vote is still collected. The
substitute vote is the operator's
([ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md), point 1, #945): it
touches the outcome of the review. A user of `trusted_users` in person (never an app, nor the
supervisor's identity) reads the resolution and votes with a comment whose first line is

```text
/devloop vote <conclave> <sha256> APPROVE|BLOCK|RESERVED <reason>
```

where `<conclave>` is the id of the conclave's comment and `<sha256>` the hash of its current
proposal, both written in the comment while it waits. The reason may continue on the next lines,
up to 1000 characters. The dispatcher counts the first such command, written after the wait
started, that names this conclave and this hash, before the deadline: it records it as a
**substitute** vote of the operator (`role: operator` in the record, with the operator's login
and no agent nor model; `APPROVE` and `BLOCK` are `APPROVA` and `BLOCCA`; `RESERVED` flags the
reserved perimeter, and the conclave ends `RESERVED`) and closes the conclave with the rules
above. A malformed command, one for another conclave or another hash, or one written or last
edited after the deadline (a comment written in time and turned into a vote later included) is
refused, and listed in the comment; the operator may write a new one while the wait lasts. Past
the deadline without a vote the vote is missing, and the conclave closes with the rules above.

The supervisor never votes in place of a member: a `/devloop vote` of its identity is refused,
with the reason ("the substitute vote is the operator's"), and listed in the comment. A
`/devloop vote` of anyone else, an agent's app included, is ignored and only logged. The
coordinator's substitute vote (#605) was removed with the role (ADR 0013, step 5, #965): a
`/devloop vote` of its identity is ignored too, as anyone else's; the votes of the coordinator
recorded before stay in their records, and are still shown as they were.

- **The proposer is never substituted**: when the agent that stopped fails, the conclave ends
  `BLOCKED` as before.
- **One substitute vote per conclave**: when the second voter is missing too, before or after
  the operator's vote, the conclave is `BLOCKED`, to the operator, at once: a failed call, an
  output over the limits, or a call started without a result alike, and in either order (a
  voter that fails after the other is already missing opens no wait).
- **It is visible**: the vote is shown as the operator's in place of the member, with the
  operator's login; the three distinct profiles rule does not apply to it, and the
  [daily summary](#daily-summary) lists it, so that the operator sees when the diversity of the
  voters was reduced.
- **The operator's [veto](#veto)** annuls a decision taken with a substitute vote as any other.

**Record.** The dispatcher publishes one comment with its own identity on the issue or PR of the
block, with the proposal, the votes with their reasons and the outcome, and a `conclave` marker
(see [Conclave records](protocol.md#conclave-records)), bound to the block's durable reference,
the hash of the proposal and, on a PR, its head. The comment is written before the first call and
edited as the conclave goes on.

**One conclave per block.** A block is identified by its durable reference: the comment of the
notice of the agent that stopped, or the round, the reviewer and the head of the first
`needs_operator` verdict. Restarts and replays of the same verdict (a round applied again
announces it again) never convene a second conclave, once one is concluded or recorded.

**Frozen context and staleness.** Every call gets the same context: the issue as the implementer
gets it (title, body and the trusted comments), read when the conclave opens, with its hash, and
the commit the block started from, in a disposable read-only checkout (`issue-<n>-conclave` or
`pr-<n>-conclave`) removed after each call. The changes the agent that stopped left uncommitted
in its worktree are attached to the prompts as a diff, read only: the tracked files as `git diff`
against the commit, and each new file git does not ignore with its content (a binary file, or one
above 256 KiB, by its size and SHA-256). If the PR's head, the hash of the issue or that diff
changes before the conclusion, the outcome is `BLOCKED` (`RESERVED` still prevails), and the same
block does not convene it again. The context is read again before each call and once more after
the last one, before the outcome is published: a change during the last call counts too. A PR whose head is no longer the commit of the block when the
conclave would open gets a `BLOCKED` conclave at once, without calls.

**Capacity and restarts.** Each call (the proposal and each vote) is one `conclave` action and
takes a slot of `max_actions_per_tick`; the calls left beyond it run on the next ticks, from the
recorded point. Each runs under `agent_timeout_seconds`, in review mode, on the member's chain of
[fallback models](reference.md#fallback-models). No limit or round grows. Before each call the
record marks it `started`: a call **not started** (no slot, a checkout that failed) runs on a
later tick; a call **started without a durable result** (a crash after the start) counts as a
failure, that is `BLOCCA`, and is not repeated. A failed `conclave` action, or one stopped by an
unexpected error of the dispatcher (with `max_parallel_actions` above 1 too), is only logged: the
item is already the operator's, and no other escalation is added, which would end the block.

#### After a unanimous decision

A `UNANIMOUS` decision restarts the step that stopped **once** (#142, part 3 of #114), with one
more `conclave` action on a later tick, while the item is still in `agent:needs-operator` (not in
`agent:needs-supervisor`). Before anything restarts, the dispatcher marks the record `resumed`:
a restart is never repeated, also after a crash.

- **Implementation or fix.** The step restarts from the **published commit**, as it always does:
  the implementation from the base branch, on its branch created again, a fix from the PR's
  head. The changes the agent that stopped left uncommitted in its worktree are not taken up as
  work: the dispatcher saves them as a diff in its logs (`<state_dir>/logs/conclave-<issue-n or
  pr-n>-<comment>.diff`), and the record cites the file, its size and its SHA-256 as
  **evidence**. The implementation runs at once, within the same action, and takes a free slot
  of `max_open_prs` as any implementation (without one it waits for a later tick); in the
  continuous mode the action keeps that slot while it runs, so the ticks planned meanwhile do not
  start another issue in its place. While the issue is blocked by an open issue
  ([Dependencies](#dependencies-between-issues)) the restart waits, takes no slot and is not
  spent: it runs on the tick after the block closes. It does not restart when the readiness check
  no longer covers the text, or the issue already has a devloop PR, open or merged. A fix goes
  back to `agent:changes`, and the next tick runs it.
- **Review with `needs_operator`.** The PR goes back to `agent:review`: the verdict of the block
  is **not applied again**, and the next tick reviews the same head in a new round, within the
  rounds `max_review_rounds` still allows; with none left the PR escalates for the round limit,
  as usual.

No limit, round or slot grows. The normal review of the PR and a merge that is not devloop's own
stay mandatory after every restart: the decision only settles the gap the step stopped on. Once
a record of the issue or of its PR is `resumed`, devloop **never merges** that PR by itself, whatever `[merge]` says
(`strict` or `auto`), also after the resolution lapses or is vetoed: the PR counts as one in
mode `off`, ready PRs get the [operator merge](#ready-prs-whose-merge-is-the-operators) notice with the comment of the decision,
and the final check before a merge refuses it as well: such a PR is merged by a person. The
[reserved merge of the coordinator](#the-reserved-merge-of-the-coordinator) that could take it
(#624) is removed (#964).

**What reaches the prompts.** The trust in bots' comments does not widen, and `trusted_users`
stays as it is. The prompts of the implementation, of the fixes and of the reviews of that issue
and of its PR get **only the verified record** of the latest decision: a `conclave` record the
dispatcher signed, that holds together, with outcome `UNANIMOUS`, on the thread of its block (an
implementation on the issue, a fix or a review on the PR), with the resolution, the block it
settled and the comment that records it. A comment of any other author, a bot included, never
reaches a prompt as a resolution. The resolution **lapses**, and no prompt gets it, when:

- the content it was taken on changed: the hash of the issue's request (title, body and trusted
  comments, as for the [readiness check](#readiness-check-before-implementation));
- on a PR, the head it was bound to changed (a decision on a fix or a review); a decision on an
  implementation is bound to the issue's text only, and reaches the PR's fixes and reviews too;
- a trusted user vetoed it.

Every step that ran with a resolution records the comment of the decision (`conclave`) in its
marker: the PR's, the fix's, the review's, or the notice of an agent that stopped. A block raised
by such a step convenes **no other conclave**: the escalation stays with the operator, so that
the protocol stays finite.

#### Veto

A trusted user annuls the latest applicable decision with a comment whose **first line** is
`/devloop veto`, optionally followed by a reason, on the issue or on its PR. The same command
from anyone else, a bot or a devloop app included, is ignored and logged.

- The decision is annulled at once: from then on no prompt gets its resolution, and a decision
  not yet applied no longer restarts anything.
- From the next tick the steps after it are **suspended**: a PR devloop works on (`agent:review`,
  `agent:changes` or `agent:ready-to-merge`) goes to `agent:needs-operator` with an escalation of
  class `conclave_veto`, before any other action of the tick on it, a merge included. The
  escalation records the decision and the veto, which it spends.
- Before publishing anything a step produced with the resolution (the push of an implementation
  or of a fix, a review), the dispatcher reads the comments again: with a veto written meanwhile
  it publishes nothing, and suspends the item the same way. The implementation's commit stays in
  the local worktree.
- Commits already published are not reverted. A veto after the merge has no effect: the merge
  stays a human act.

### Tests red on the base too

PRs green on their own base can leave `main` red once merged together. An issue started from
that `main` then fails its local tests for a defect that is not its own (#459). So, when the
local tests of an implementation or of a fix fail, before counting the failure against the
implementer devloop reads the identities of the failed tests from the whole output and runs their
modules, one at a time, on the base commit of the branch, in a disposable worktree:

- **every failed test fails on the base too**: the step is `base_broken`. No other attempt of
  the agent and no escalation: the dispatcher writes a comment "Tests red on the base too"
  ("Test rossi anche sulla base" in Italian) with
  a `basebroken` record (the base commit and the failed tests) on the issue or on the PR, and
  nothing is pushed. The issue keeps `agent:working`, the PR its label. When `main` moves past
  that commit the step starts again by itself: the issue as a new implementation, in a free slot
  of `max_open_prs`; the fix at its next tick. Until then the issue is not `stale`. The blocks of
  the issue hold its restart as they hold a ready issue: `agent:needs-operator`,
  `agent:needs-supervisor` or a label of `blocked_labels`. With the readiness check (`preflight`)
  the restart goes through it: an issue whose request changed during the wait, or with a new
  `/devloop recheck`, is checked again before the implementation, and one whose check failed is
  blocked as a ready issue is. An escalation of that check keeps `agent:working` and the wait,
  so the issue is never `stale` meanwhile: gaps that all have a default go to the supervisor,
  and once `/devloop accept-defaults` or `/devloop decide` (or the operator, after a
  `/devloop escalate`) settles them the check runs again; a check that failed with its step
  recorded (a `tool_failure`, for one) resumes with `/devloop retry`, from the supervisor or,
  in `agent:needs-operator`, from a trusted user;
- **every failed test fails on the base too, and the CI of that base commit is green** (#497):
  the tests fail only where devloop runs them (its user, the permissions, the programs of the
  host), and a new commit of `main` would not change that. The step is `host_tests`, a critical
  escalation to the operator, never to the supervisor, with the failed tests, the base commit
  and the link to its green CI: no wait for `main`, and nothing is pushed. The issue leaves
  `agent:working`, the PR its label, as with `tests_failed`. The CI is green only when every
  check of that commit concluded with a success: a skipped or neutral check does not prove that
  its tests ran. A CI of the base commit that failed, is still running, has no check, has a
  check without a success or cannot be read leaves `base_broken`; while that wait holds, devloop
  reads the CI of the same commit again at each tick, and once it is green the step escalates
  `host_tests` as above, without waiting for `main` to move (the blocks of the issue hold that
  escalation as they hold its restart);
- **the same, but the failed tests pass once run again alone** (#598): the base runs right after
  the branch, on the same host and under the same load, so a test that fails only under load
  (the local tests of several actions run in parallel) fails there too. Before escalating
  `host_tests`, and before waiting as `base_broken`, devloop waits 5 seconds and runs once
  again, on the branch as it is, only the failed tests, one module at a time, each with its own
  `test_timeout_seconds` (a failed `setUpClass` or `tearDownClass` runs its whole class, a
  failed `setUpModule` or `tearDownModule` its whole module); the other actions go on.
  When they all pass the tests are unstable, not the host nor `main`: the step goes on as after
  passing tests, without another turn of the agent and without spending an attempt of
  correction. The failed verification stays in the [ledger](protocol.md#evidence-and-telemetry),
  and the retry is a `verification` of its own whose comment names the unstable tests, so that
  the supervisor can open an issue to fix them. When they fail again, the step escalates
  `host_tests` or waits as `base_broken`, as above: so the `host_tests` that comes from that
  wait, once the CI of the base commit is green, follows a failed retry too;
- **a test fails only on the branch**, or the failed tests cannot be identified (a timeout, an
  output without them, a module that does not start, whose id unittest makes up the same whatever
  the error, a project whose `[tests].selection` is not
  `python-unittest-modules`): the failure stays the implementer's, as before:
  `implement_test_retries` more attempts, then `tests_failed`.

The output of the tests that these escalations and records quote names the parameters of the
host, not its paths (#583): `$STATE_DIR/worktrees/issue-570/...`, `$AGENT_HOME/...`,
`<AGENT_USER>`, as every visible text devloop publishes, and so do the free texts of the
markers of the records, whose identifiers stay as they are
([Host details in the published texts](reference.md#host-details-in-the-published-texts)).

### Red CI on `main`

With `[run].alert_issue`, at each tick (not in a dry run) devloop reads the checks of the current
commit of `origin/main`. When one ended with a failure, it publishes **one** alert "Red CI on
`main`" ("CI rossa su `main`" in Italian) on that issue, with the commit, the failed checks and the commits of `main` since the
latest green one, at most 10 back on its first-parent chain. A new alert comes only for a new red
commit; the commit alerted is kept in `state_dir` (`main-ci-alert.json`), so a restart does not
repeat it. Pending, missing or unreadable checks give no alert, and without `[run].alert_issue`
nothing is read. It is only a report: merges go on as before.

### Cost of the local tests

The dispatcher measures each local test command it runs, and `[prepare] cmd` (#761): the
duration, the sampled memory peak of its processes, the load and the memory available of the
host before and after, a signal that terminated it or one of its processes, the OOM kills of the
host, a timeout. The measures go in its `verification` record and in a history of the project in
the `state_dir`, where each command is a run compared on its own. A run beyond a
threshold of `[test_cost]`, or much slower than the comparable runs, gives one alert per kind of
problem in a window (24 hours by default) on `[run].alert_issue`, for the supervisor: no ping to
the operator, and the queue goes on. The supervisor judges it
([runbook](roles/supervisor.md#tasks)). The measures, the history, the thresholds and their
defaults are in the [reference](reference.md#cost-of-the-local-tests).

The local tests of parallel actions share the CPUs of the host (#1200): the parallel runner
`scripts/run-tests.py` starts with as many workers as the CPUs devloop may run on less the load
at its start, at least one, and any other test command, such as Jest, runs one at a time in each
dispatcher, in the order of the requests. The wait is recorded apart from the duration, and at
the end of each wait of `test_timeout_seconds` the tests stay pending, neither passed nor
failed, never an attempt spent, and the same action waits again in their place
([reference](reference.md#the-cpu-of-the-host)). Nothing is shared
between the projects of a host.

The quota of the agents is alerted in the same way (#1093, ADR 0010): a quota group beyond 80%
of its weekly window or 90% of its five-hour window (`[quota]`), a group remembered without
quota, or one of an agent with a reading whose latest reading is more than two hours old (or,
with none, its first turn that expected one), gives one alert per kind and
group in a window (24 hours by default) on `[run].alert_issue`, for the supervisor, with the
group, the window, the latest reading and the reset; no ping to the operator, and the work that
can still run goes on. The kinds, the thresholds and their defaults are in the
[reference](reference.md#alerts-of-the-quota). agy, whose turns give no reading, has one only from
the offline reader of its `/status` screen (`/usage` before agy 1.6.6), `ops/host/agy-usage.py`
(#1142, #1224), and only with
`[quota] agy_reader`, off by default, which the operator turns on after its step on the host.
A failed reading of that reader keeps the latest valid one and records beside it the time, the
category of its reason and the attempts since the latest valid reading, which a `quota_stale`
of the group then shows (#1239).

A verification already green is not run again (#863): when the latest run of the same issue or
PR on the same tree, with the same command, environment and pinned copy of devloop, passed
without warnings of cost, the dispatcher records a reused `verification` that names it instead
of running the tests, for example for a fix that changed no file, or for the full suite before
the promotion of a head it already ran on before the review. `reuse_local_tests = false` turns it
off ([reference](reference.md#reused-verifications)).

## Merge modes

This is the only description of the merge modes in this guide; the other sections link here.
Which modes exist, and that choosing one is the operator's decision, is set by
[ADR 0002](../adr/0002-ruoli-e-responsabilita.md) (see [Who does what](#who-does-what)).

`[merge].mode` decides who merges a PR in `agent:ready-to-merge` (#172):

| `mode` | Who merges |
|---|---|
| `"off"` (default, and this repository's) | A person, as before |
| `"strict"` | devloop, only when every [merge directive](protocol.md#merge-directives-and-record) holds |
| `"auto"` | As `"strict"`; in addition the supervisor can [hold a merge](#holding-a-merge) and [decide non-critical escalations](#escalations-to-the-supervisor) |

- **Escalations to the supervisor, merges to the operator** (#917). With
  `[merge] supervisor_escalations = true`, in `"off"` or `"strict"` too, the non-critical
  escalations go to the supervisor as in `"auto"`
  ([Escalations to the supervisor](#escalations-to-the-supervisor)), with the same commands,
  delegations and caps. Who merges does not change: with `"off"` every merge stays a person's,
  with `"strict"` devloop merges what `"strict"` merges. The supervisor can still neither
  [hold a merge](#holding-a-merge), nor release one, nor make a [delegated merge](#delegated-merge):
  those stay `"auto"`'s. The key needs `roles.supervisor`, is off by default, and is the
  overlay's alone, as `mode`; in `"auto"` it changes nothing. The modes stay three
  ([ADR 0002](../adr/0002-ruoli-e-responsabilita.md)).
- **Per level.** `[merge.levels]` gives a mode to a review level, for example `"2" = "off"`.
  The most restrictive of that mode and `mode` applies: `off`, then `strict`, then `auto`. An
  override never relaxes `mode`.
- **Operator-only paths.** A PR whose diff touches `operator_only_paths` (default `docs/adr/`,
  `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and `AGENTS.override.md`) is merged by a person,
  whatever the mode. The instruction files of the agent CLIs, a file of one of those four names
  in any directory and in any case (`frontend/AGENTS.md` too, as for level 0), and the
  configuration of the CLIs (`.claude`, `.mcp.json`, `.agents`, ...) count as operator-only
  whatever the list says (advisory GHSA-3xpr-v9h8-27jh, #759). A PR that changes instruction
  files does not instruct the agents that judge it: the turns of review, advisory review,
  conclave, fix and sync find them as they are in the base of the branch, a link as its target
  is in the base, and read the change as data of the diff. A fix or a sync never changes them:
  devloop sets them back as the turn found them before any commit, takes back the commits of
  the agent that touch them, and a turn that changed them goes to the operator
  (`instruction_files`), who changes them by hand on the branch, as a sync conflict on them
  does (`sync_sensitive`). So the instruction files are published like any other
  file and need no entry in `protected_paths`, which would keep their change out of the PR: the
  operator's merge is enough ([reference](reference.md#agent-user)).
- **The coordinator's exception, removed.** Until #964 a PR whose merge was the operator's for
  any of these reasons could also be merged on a `/devloop merge` of the coordinator
  ([The reserved merge of the coordinator](#the-reserved-merge-of-the-coordinator), #529). No
  more: the merge mode decides only what devloop merges by itself, and the PR stays a
  person's.
- **The merge mode of a PR** is therefore `mode`, made more restrictive by the override of the
  PR's review level, and `"off"` when its diff touches an operator-only path. Elsewhere in this
  guide, "the merge mode of a PR" means this one.
- **Merge directives and record.** What devloop checks just before a merge, how it merges and
  what it records: [Merge directives and record](protocol.md#merge-directives-and-record).
- **From `"off"` to `"strict"` or `"auto"`.** A new mode applies after a
  [restart](#changes-while-the-loop-runs). For the PRs already ready that carry the dispatcher's
  `agent:needs-operator`, with its comment "The merge is the operator's", devloop recomputes the
  reasons on the new configuration from the tick after the restart (#673): when none is left, it
  removes its own label itself and edits that comment, saying that the merge passed to devloop
  ([Ready PRs whose merge is the operator's](#ready-prs-whose-merge-is-the-operators)); there is
  no need to remove it by hand. The merge follows on a later tick, if the
  [merge directives](protocol.md#merge-directives-and-record) still hold. The other reasons of
  that comment still hold in the new mode: an operator-only path, a level whose override is
  `"off"`, work restarted after a [conclave](#after-a-unanimous-decision), a reviewer's
  `trust_policy` not cleared. The PRs held by one of them keep the label and stay in the
  operator's queue.

### Closing the issue

With a merge made by the merger app, GitHub does not apply the PR's "Closes #N" (#228). After
every merge in `"strict"` or `"auto"` the dispatcher therefore closes the issue named by the
PR's marker itself, with its own identity (the merger app gets no new permission): a dispatcher
comment with a `closed` marker records the PR, the merged head, the merge commit and the mode,
then the issue is closed as completed and loses `agent:ready`. An issue that is already closed,
because GitHub closed it or a person merged, is left alone. A failure to close is written to the
dispatcher log and leaves the merge as it is.

**Safety net in the planner.** An open issue in `agent:ready` with a merged devloop PR (a PR from
its branch, `<branch_prefix><issue>`, or with `attempt_identity` the branch of one of its later
[attempts](protocol.md#attempt-identity), by a trusted user or a devloop app, merged by anyone) is
never checked nor implemented again. It becomes a `merged_issue` escalation, non-critical: in
`"auto"`, or with `[merge] supervisor_escalations`, it goes to `agent:needs-supervisor` and
keeps `agent:ready`, otherwise to
`agent:needs-operator` without `agent:ready`. `/devloop retry` is refused for it: closing the issue,
or `/devloop escalate <reason>`, settles it. More work on the same subject needs a new issue.
The same check runs before a `/devloop retry` of an issue already escalated for another class
(a `tool_failure` of its readiness check or implementation, for example): with a merged devloop
PR the retry is refused, the step is not run, and the issue gets a `merged_issue` escalation
routed as above.

### Ready PRs whose merge is the operator's

In `"auto"` or `"strict"`, `agent:ready-to-merge` usually means that devloop merges the PR. When
it does not (#248), because the [merge mode](#merge-modes) of the PR is `"off"`, the dispatcher also adds
`agent:needs-operator` once the PR is ready, with a comment ("The merge is the operator's", "Il
merge spetta all'operatore" in Italian) that says why: the reserved paths the diff touches, the mode or the level, the restart of its
work after a [conclave](#after-a-unanimous-decision) (#142), a reviewer who said that it
touches the [trust policy](#changes-to-the-trust-policy) (#434) and whose `trust_policy` a
later approval did not clear (#461), with the parts each such reviewer named, or
[actions of the operator](#operator-steps) that the PR declares and no trusted user confirmed
(#762), or an **explicit operator merge reservation** from an already-authorized source (#1112:
a cited ADR on `main` reserving the issue's step or `#<issue>`, an operator `/devloop approve`
on the issue, the authorized issue text, the readiness check or a quorum review); these last
three reasons are stated with `[merge] mode = "off"` too. Technical approval of the diff
(`verdict: "approve"`) does not authorize automatic merge when such a reservation holds, and
the reservation stays in force across base realignments and receipt regenerations (and refuses
[delegated merge](#delegated-merge) too). The comment
carries a `notice` marker of event `operator_merge` with the head, how many `labeled` events of
the label came before, and the promotion it belongs to (how many promotions the PR's policy
records count). There is one comment per head: a head promoted again, after its CI ran again
for example, gets the label back and its comment edited with the new promotion and count, not a
second comment. A label the operator removes while the PR stays ready is not added again.
`agent:merge-hold` is not such a case: there the supervisor decides. With `[delegations] merge`
on, the supervisor may merge such a PR itself, under the conditions of
[Delegated merge](#delegated-merge) (#486).

That label does not stop devloop, which keeps working on the PR as on any ready PR: it
[syncs](protocol.md#conflicts-with-main) it when it conflicts with `main`, re-checks its CI, and with a new
commit revokes the readiness and sends the PR back to review. The review after a sync of the
approved head, also one whose conflicts the implementer resolved, starts even with no round left
and, if it approves, spends no round and makes the PR ready again without a `round_limit`
escalation ([Resync after approval](protocol.md#resync-after-approval), #458). Whenever the readiness decays
without an escalation (a revocation, a sync, a failed CI round, a stale receipt), the dispatcher
removes `agent:needs-operator` together with `agent:ready-to-merge`. It recognises its own label
by the notice of the current promotion: no other notice of the dispatcher and no escalation was
recorded after it (or after the promotion, for a comment edited), and the label's only
`labeled` event since is the dispatcher's. Any other
`agent:needs-operator`, such as one added by an escalation, an agent that stopped, or a person,
keeps today's behaviour: devloop leaves the PR alone. These PRs are already counted among the
[parked PRs](#open-pr-limits): the count does not change.

The reasons are recomputed on every tick, on the current configuration (#673) and on the PR's
conversation. When none is left, because the configuration changed and a restart applied it
(`[merge] mode` from `"off"` to `"strict"` or `"auto"`, a level no longer `"off"` in
`[merge.levels]`, a path no longer operator-only) or because a trusted user confirmed the
actions of the operator (`/devloop operator-step done`, [Operator steps](#operator-steps)),
devloop removes its own `agent:needs-operator` itself from the next tick: there is no need to
remove it by hand. It says so in the log and edits the same comment,
adding a section ("The merge passed to devloop", "Il merge passa a devloop") with the merge mode
that now lets it merge; the comment's record gets `released`. Then the merge is the normal one,
on a later tick, with every merge directive checked again. While a reason is left (merge off, a
level `off`, operator-only paths, the restart after a conclave, a reviewer's `trust_policy`,
an explicit operator merge reservation,
actions of the operator not confirmed), the label stays, and with it the operator's queue and
the supervisor's delegated merge, which actions of the operator not confirmed and explicit
merge reservations refuse too. A label that is not the dispatcher's (an escalation, an agent, a
person) is never removed. If a reason comes back later on the same head, the dispatcher edits
the comment again and adds the label back.

To weigh such a merge, the description of the PR ends with the section "Merge risk" ("Rischio
del merge" in Italian, #825), one sentence per item: the **reversibility** (whether a revert
undoes the change, and if not why: a step on the host, a migration of state, a change of the
format of the records), the **blast radius** if it is wrong (the turns, the review, the merge, a
role, a served project) and **how to notice** it (the symptom and where: the log,
`devloop status`, an escalation). The implementer writes it and the reviewer checks it against
the diff: a false reversibility, such as a step on the host not declared, is a finding. devloop
does not rewrite the description after a fix: a fix that changes the risk gives the section
updated in its comment ("Merge risk, updated by this fix", "Rischio del merge, aggiornato da
questa correzione"), and the reviewers of the next rounds check that one against the diff.

### Operator steps

A change may need something that devloop does not publish or that the project reserves to the
operator (#762): a workflow under `.github/` or another path of `protected_paths`, a file the
project reserves to the operator, a setting of the repository on GitHub. Implementer and fixer
declare it in `operator_step`, in their structured output, as they declare a
[step on the host](#step-on-the-host): a short text of the actions of the operator on the
repository, for example "add `npm --prefix backend run test:perf` to the workflow `Test`",
empty when there are none. A text made only of quotes, such as `""`, is empty too, for both
declarations and for the merge risk of a fix (#893,
[reference](reference.md#evidence-of-a-blocking-finding)). The latest declaration holds: the
PR's, or that of its latest fix. devloop shows it:

- in the PR description, under "Operator steps" ("Azioni dell'operatore" in Italian), and in
  the comment of each fix that declares it. A fix that changes the declaration says so in its
  comment, above the new text; a fix that withdraws it writes that the PR no longer declares
  actions of the operator and that the section of the description no longer holds (#875);
- in the description again, after such a fix: devloop rewrites the section "Operator steps" and
  its own marker with the declaration of the fix, removes the section when the fix withdraws
  it, and adds one when the PR had none (decision of the operator on
  [#875](https://github.com/brushtyler/devloop/issues/875#issuecomment-7456176403)). The rest
  of the description stays as the implementer wrote it, as for the merge risk
  ([reference](reference.md#evidence-of-a-blocking-finding), #825). A rewrite that fails is
  logged, and the dispatcher says on the PR, in a comment "Description not updated", that the
  description was not updated and that the record of the fix holds: the comment of the fix
  already says what holds;
- in the comment "The merge is the operator's" while no confirmation covers it: the text in
  force, quoted, and where it comes from, the description of the PR or the fix of round N with
  its commit;
- in the notice of `agent:needs-operator` of a change it does not publish: for
  `protected_paths`, after the list of the paths; when the implementer or the fixer stops as
  `blocked`, after its reason.

The reviewer gets the declaration and checks it: one is needed when, and only when, the issue
or the change needs a change to a path that devloop does not publish or that is reserved to the
operator, or a setting of the repository on GitHub. A missing declaration is a blocking finding,
a superfluous one only a non-blocking finding. An acceptance criterion that asks for an action
of the operator is met by the declaration: its entry in the acceptance map is `not_covered`, with
a reason that refers to it.

`operator_step` is only for what must happen before the merge for the merge to be safe: the
approval of a text of an ADR, a credential the CI uses, a decision. The installation, the
activation and the real verification on the host of the code of the PR happen after the merge,
from the main branch, so they are a [step on the host](#step-on-the-host) (`host_step`), which
does not hold the merge: as an `operator_step` the PR would wait in `agent:needs-operator` for a
confirmation that only the merge makes possible (#1064, decision of the operator on
[#1064](https://github.com/brushtyler/devloop/issues/1064#issuecomment-7681114949)). The
prompts of implementer and fixer say so, and the reviewer reports such an `operator_step` as a
blocking finding, proposing to move it to `host_step`. The checks of devloop on the two
declarations stay those of #762.

devloop does not merge a PR whose declaration is not empty until the operator confirms it
(decision of the operator on
[#762](https://github.com/brushtyler/devloop/issues/762#issuecomment-7320502400)): a PR comment
of a user of `trusted_users` whose first line is

```text
/devloop operator-step done
```

when the actions are done, or no longer needed. The supervisor, the coordinator and the apps do
not confirm, even when `trusted_users` lists them. A confirmation holds while the text of the
declaration does not change: a later fix that declares another text needs a new one, while a
fix that declares the same text again keeps it. Until then the merge mode of the PR is `"off"`:
once ready, the PR gets the dispatcher's `agent:needs-operator` and the comment "The merge is the
operator's" ([Ready PRs whose merge is the operator's](#ready-prs-whose-merge-is-the-operators)),
and the supervisor's [delegated merge](#delegated-merge) does not take it. After the confirmation the
next tick removes that label, and the merge is the normal one of a later tick. The operator may
also merge the PR by hand, after the actions.

#### Commands almost in their form

The commands of a PR or of an issue count only in their form, as the first line of the
comment. A comment of a user of `trusted_users` in person, or of the supervisor's identity,
whose first line, after the attribution header if any, starts with `/devloop` and the name of
one of its commands, also with punctuation attached to the name, but that the command does not
accept, applies nothing, as before (#899). The commands of a PR, with the form devloop shows:

- of a trusted user: `/devloop operator-step done` and `/devloop rereview`, with nothing else
  on the line ([Resuming after a `needs_operator`
  verdict](#resuming-after-a-needs_operator-verdict-without-code-changes)), `/devloop fix
  <request>`, `/devloop finding <round/reviewer/ID> resolved|withdrawn <reason>`, `/devloop
  veto [<reason>]`, `/devloop reconcile <turn> <outcome>`, with the note in the lines below,
  and the commands of an escalation, such as `/devloop retry` or `/devloop decide <text>`;
- of the supervisor: `/devloop fix <request>`, `/devloop finding <round/reviewer/ID> withdrawn
  <reason>`, its `/devloop rereview <reason>` and the other commands of an escalation; it
  confirms no actions of the operator, and neither vetoes nor reconciles;
- of both, only with `[merge] mode = "auto"`: `/devloop hold <reason>`, `/devloop hold-merge
  <reason>` and `/devloop release`.

For example `/devloop operator-step done: the workflow is not needed` or `/devloop rereview
decided`, with text on the same line, `/devloop fix: rename x`, `/devloop hold` without a
reason, `/devloop veto: void the decision`, `/devloop finding: 1/codex/R1-1 withdrawn why`, or
the supervisor's `/devloop rereview: quotas restored`. devloop answers it once on the
PR (`command-malformed` record): the comment, the form accepted, and why nothing was applied.
It does so also while the PR waits in `agent:needs-operator` or `agent:needs-supervisor`, where
it applies nothing else. To apply the command, write it again in a new comment, in that form.
The forms accepted, and who may write each command, do not change. A command of an escalation
that its reader already answers, such as one without its text (`missing_text`), is not answered
twice. A `/devloop reconcile` with its name in its form but a turn, an outcome or the note
missing or not valid is answered once too: by its reader, which refuses it while an uncertain
turn waits ([turn journal](protocol.md#turn-journal)), otherwise by this answer, and then its
reader no longer answers it. The comments of the coordinator and of the apps are not answered
either.

The issues have the same answer (#968), on an issue that waits in `agent:needs-supervisor` or
in `agent:needs-operator`, with the commands of an issue: the commands of an escalation, of a
trusted user in person or of the supervisor's identity, such as `/devloop retry`, `/devloop
accept-defaults`, `/devloop decide <text>` or `/devloop escalate <reason>`, and a trusted user's
`/devloop recheck`, with nothing else on the line. For example the supervisor's `/devloop
decide: use YAML` on a `preflight_default` escalation: devloop answers it once on the issue
(`command-malformed` record), applies nothing, and the issue stays where it is until the command
is written again in its form. The other commands written on an issue, such as a `/devloop veto`
or `/devloop approve`, and those of a PR, such as `/devloop fix`, are not answered there.

### Holding a merge

Only in `"auto"`. A PR comment whose first line, after the attribution header if any, is

```text
/devloop hold <reason>
/devloop hold-merge <reason>
/devloop release
```

holds or releases the merge. `hold` adds `agent:merge-hold`: the PR stays ready and is not
merged. `release` removes the label, and the PR is merged once the directives hold; removing the
label by hand does the same. A hold needs a reason.

There are two holds, with the same label and the same block of the merge:

- **`/devloop hold`** holds the merge and the work of the PR (#877, below): for a PR that waits
  for a prerequisite, such as another PR that must reach `main` first, and that should spend
  nothing meanwhile.
- **`/devloop hold-merge`** holds only the merge (#1165): the reviews, the fixes, a `/devloop
  fix` included, the CI and its rounds go on as without a hold. It is for a PR whose merge
  waits for something outside devloop while its work may still change, such as the evidence of
  a visual comparison that must be made, or attested again, on the head the fixes produce.

The merge stays held in the same way by both, for as long as the label stays: devloop merges
neither by itself nor with a [`/devloop merge`](#delegated-merge) of the supervisor, also after
new commits, new reviews, a CI that runs again and a restart of the dispatcher, since the label
is on GitHub and every check of the merge reads it again, up to the last moment. Every check of
the current head stays as it is: after the release the PR is merged only once its current head
meets every directive. Who may apply each hold, and who may release it, is the same: the
identities below. The latest command applied sets the hold: a `hold` after a `hold-merge`
stops the work too, a `hold-merge` after a `hold` lets it go on, and one `release` removes the
label whichever hold set it. The dispatcher records which hold is in force in its `hold` record
(`scope` `merge` for a `hold-merge`), so it is known again after a restart; an
`agent:merge-hold` without such a record, added by hand or after a release, is a `hold`, while
one removed and added again by hand keeps the hold of the latest record. The
notice of a `hold-merge` is "Merge held, the work goes on" ("Merge trattenuto, il lavoro
prosegue" in Italian).

A hold is not an [explicit operator merge reservation](reference.md#explicit-operator-merge-reservations)
(#1185). A merge held until a condition is met, such as a new visual test on the head, is a
hold: the supervisor or a trusted user releases it with `/devloop release` once the condition
holds on the exact head, and devloop merges that head only once its review, its CI and every
directive hold. The review and readiness check prompts tell the reviewers so, and to keep a
reservation when a text is ambiguous. A reservation, once recorded, stays binding after a
release: the release notice then says that it lifts only the hold, and lists the reservation
that keeps the merge with the operator, or says that devloop could not verify the sources.

A hold stops the rounds of the PR too (#877): while `agent:merge-hold` is set, in any
[merge mode](#merge-modes) and also added by hand, unless its latest record is a
`hold-merge`, devloop starts no new review and no new fix of the PR, a [`/devloop fix`](#fix-requested-by-the-operator-or-the-supervisor) included, so a PR held until another one
reaches `main` spends neither quota nor rounds meanwhile. A review or a fix already running when
the hold arrives ends, and its outcome is recorded: its verdict, its fix, its labels. The rest
goes on as usual: a hold or release command, the closures of findings, a sync with `main`, a
failed CI, a recorded verdict applied, the escalations. After `release`, or once the label is
removed, the review or the fix starts again from where the PR stood: a `/devloop fix` written
meanwhile runs then. While held, the PR takes no slot of `max_open_prs` nor of
`max_parked_prs`, unless it is also parked; once released it takes back its slot of
`max_open_prs` and admits no work in excess ([Open PR limits](#open-pr-limits), #1166). The
notice of the hold says what it stops, and the temporary measures (`devloop status`, the summary of `[report] issue`, [Temporary measures](#temporary-measures))
show the held PR with its reason.

An `agent:merge-hold` added by hand counts up to
the last moment: devloop reads the labels of the PR again just before the merge call, and a label
added after the other checks stops the merge (#519,
[Merge directives and record](protocol.md#merge-directives-and-record)).

The commands count only from the identity of `[roles].supervisor` (the GitHub App of that agent,
or with `[roles.supervisor]` as a table the role app of
[The supervisor app](reference.md#the-supervisor-app)) and from `trusted_users`. The dispatcher applies a command with a dispatcher comment that carries
a `hold` marker (event, author, reason, head, `scope` `merge` for a `hold-merge`, and in
`comment` the id of the comment it applied; the text, "Merge held", "Merge held, the work goes
on" or "Merge released", is in the project's
[language](reference.md#language-of-the-texts), #634),
and that record spends the command it applied and every command written before it: a command
written after it, even one that arrived while the record was being written, still waits to be
applied. Among the commands that wait the latest wins. A command is applied before anything else
on its PR in that tick, so no merge of the same tick overtakes it, and a merge about to run reads
the comments again and stops if a command is waiting. A command is ignored, and written to the
dispatcher log, when the [merge mode](#merge-modes) of its PR is not `"auto"` (so a PR at a
level overridden to `"strict"` ignores it even with `mode = "auto"`), from anyone else, without
a reason, and in text devloop
publishes (a comment that ends with a devloop marker). As for
`/devloop finding`, devloop reads the comments of a PR only while it is in `agent:review`,
`agent:changes` or `agent:ready-to-merge`.

`"auto"`, also as the override of a level, without `[roles].supervisor` stops devloop at
startup. The supervisor names a configured agent without a role, or is the supervisor actor of
`[roles.supervisor]` as a table, with its role app ([The supervisor app](reference.md#the-supervisor-app),
off by default); the escalations it decides are described below. Since #499 `config.toml` names
its agents by role, and a key with a role is never the supervisor: with it, the supervisor is
the table.

```toml
[roles.supervisor]
name = "claude-supervisor"
kind = "claude"
provider = "anthropic"
model = "claude-opus-5-5"

[merge]
mode = "auto"
operator_only_paths = ["docs/adr/", "AGENTS.md", "CLAUDE.md"]

[merge.levels]
"2" = "off"
```

### Escalations to the supervisor

Every escalation of the dispatcher has a **class** (#182), recorded in its marker: the `notice`
marker of an escalation comment (`class`, `critical`, and `to`, `operator` or `supervisor`), the
`notice` of an agent that stopped (`blocked`), the `preflight` marker of a failed readiness
check, and the `policy` marker of a level that cannot be reviewed or promoted. A reviewer's
`needs_operator` verdict for a decision gets an escalation comment of class `reviewer_decision`
next to the review; one for the trust policy gets none (#434, see
[Changes to the trust policy](#changes-to-the-trust-policy)).

| Class | When | Critical |
|---|---|---|
| `tool_failure` | The agent or its model produced no result: a crash, a timeout, a stall with `agent_stall_action = "abort"`, no model available, a denied permission, a [refusal of the provider](reference.md#fallback-models) for the turn's content (named, never remembered as an unavailable model, #777), a block for [background work still running](reference.md#no-background-work-in-a-turn), an agent that [could not start](protocol.md#failed-agent-turns) even after its retry (also in a sync with conflicts on sensitive paths), a turn whose command would get a prompt longer than one argument may be (`not started: its prompt is <n> bytes`, #1122; since #1124 agy too reads its prompt from standard input, so no CLI devloop runs gets there), a readiness check whose gaps are all [tools not available](#tools-not-available) (#1184) | No |
| `preflight_default` | A failed [readiness check](#readiness-check-before-implementation) whose gaps are all `default_available`, with no split | No |
| `sync_failed` | A [sync](protocol.md#conflicts-with-main) that failed, with no file in conflict under a sensitive path (`sensitive_paths`) or `operator_only_paths`; one whose agent could not start is a `tool_failure` | No |
| `push_failed` | The push of the branch of an implementation, a fix or a sync that failed twice for a [transient error of GitHub](#transient-errors-of-the-push) (a 5xx answer, a connection lost): the commits of the turn are kept for a retry | No |
| `merged_issue` | An open issue in `agent:ready` that a merged devloop PR already resolved ([Closing the issue](#closing-the-issue)) | No |
| `prerequisite` | A failed readiness check whose gaps all name a missing prerequisite, or an implementer that stopped for one, without the number of its issue ([Missing prerequisites](#missing-prerequisites)): the supervisor adds the "blocked by" and answers `/devloop retry` | No |
| `ci_infrastructure` | The CI of a PR's head failed for the infrastructure, not for the code: every failed job never started, ran no step, or failed only because GitHub refused its artifact for the storage quota ([CI failures of the infrastructure](#ci-failures-of-the-infrastructure)); no `ci` finding, no round, and the PR resumes by itself when the CI of the same head runs again | No |
| `round_grantable` | The limit of review rounds, with `[delegations] rounds` on and every condition of [granting a round](#granting-a-review-round) verified: the supervisor may grant one more | No |
| `round_limit` | The limit of review rounds, when the supervisor may not grant another one | Yes |
| `operator_decision` | A readiness check with an `operator_decision` gap, a `tool_unavailable` gap together with another gap, or a split | Yes |
| `untrusted` | The issue text changed after `agent:ready` by someone outside `trusted_users` | Yes |
| `reviewer_decision`, `open_findings` | A reviewer asks for a decision; an approval leaves open findings no agent can close any more, which the operator closes ([Closing a finding as the operator](protocol.md#closing-a-finding-as-the-operator)) (`ci` findings with the head's CI still running, or passed during the review, wait for it instead) | Yes |
| `review_level`, `level_zero` | Not enough independent reviewers; a level-0 head that cannot be promoted | Yes |
| `sync_sensitive`, `protected_paths` | A sync conflict on a sensitive or operator-only path; a change to `protected_paths` | Yes |
| `instruction_files` | A fix or a sync whose turn changed, added or removed an [instruction file of the agent CLIs](#merge-modes): devloop set them back as the turn found them and pushed nothing of the turn | Yes |
| `tests_failed`, `blocked`, `interrupted`, `unattributable`, `lost_meta`, `inconsistent`, `configuration`, `failure` | Tests still failing (or no change), an agent that declared itself blocked, an interrupted implementation, findings without an owner, a lost PR marker, an inconsistent PR state, a configuration to decide (a turn refused for an entry of the directories of the CLIs, #517, or of the root of the home of the agent user, #792, that is not in the [list](#agent-user), also in a sync), a `gh`, git or dispatcher error (a push the remote refused, for its permissions, the rules of the branch or a conflict, included) | Yes |
| `host_tests` | Local tests that fail on the base commit of the branch too, but pass in the CI of that commit: a [failure of the host](#tests-red-on-the-base-too), not of `main` | Yes |
| `prepare_failed` | The step that [prepares a worktree](reference.md#preparing-the-worktree) (`[prepare] cmd`, #696) failed or reached its time limit, before a turn or a test | Yes |
| `receipt_conflict` | The [receipt of the PR](protocol.md#pr-receipt) contradicts the markers at its promotion | Yes |
| `prerequisite_dropped` | A ready issue, or one with a retry or an extension that would run its step, whose trusted "blocked by" was closed for a reason other than completed, such as not planned ([Dependencies between issues](#dependencies-between-issues)) | Yes |
| `retry_limit`, `supervisor_escalated`, `supervisor_refused` | The supervisor's retries are spent, it handed the escalation over, or it gave a command the escalation does not admit | Yes |
| `conclave_veto` | A trusted user annulled the latest decision of a [conclave](#conclave-on-a-block) with `/devloop veto` | Yes |
| `uncertain_turn` | With `block_uncertain_turns` on, a turn refused because its work has [uncertain turns](protocol.md#turn-journal) a trusted user has not reconciled with `/devloop reconcile` | Yes |
| `attempt` | With `attempt_identity` on, a PR whose [attempt](protocol.md#attempt-identity) the journal does not confirm, or concluded already (a PR reopened after it was merged or closed) | Yes |
| `budget_grantable` | With `[budget] enabled` on, a turn the [budget envelope](reference.md#budget-envelope) of its story refused, with `[delegations] budget` on and every condition of [extending the budget envelope](#extending-the-budget-envelope) verified: the supervisor may extend the envelope once | No |
| `budget` | With `[budget] enabled` on, a turn the [budget envelope](reference.md#budget-envelope) of its story does not cover, refused before it starts, when the supervisor may not extend it | Yes |

Any other class, or none (escalations written before #182), is critical.

The classes of this table are a contract (#956, [ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#interfaccia-stabile-verso-il-piano-di-controllo)):
their codes, their severity and the fields of resumption an escalation records, read by the
control plane in [`devloop status --json`](reference.md#devloop-status---json), change only with
a change of that ADR ([Escalation classes as a contract](reference.md#escalation-classes-as-a-contract)).
`tests/test_devloop_status_json.py` checks that this table lists every class of the code with
its severity.

#### Transient errors of the push

The push of the branch of a step, an implementation, a fix or a sync, goes to GitHub after the
agent's turn, with its commits already made (#645). When git reports a transient error of the
remote, a 5xx answer (`Internal Server Error`, `Bad Gateway`, `Service Unavailable`, `Gateway
Timeout`) or a connection lost (a host that does not resolve, a connection reset or timed out,
the remote end that hung up, the push's own time limit), the dispatcher tries the push once
more, after a short pause (`PUSH_RETRY_PAUSE`, 10 seconds), and its log records both attempts.
A veto of a conclave written during the pause is checked before the second attempt, as before
the first: nothing is pushed, and the step is suspended (`conclave_veto`, [Veto](#veto)).
A push that succeeds at the second attempt opens no escalation. Any other refusal of the remote
(its permissions, a rule of the branch, a conflict such as a non-fast-forward) is never tried
again: it stays a `failure`, critical, to the operator, also when its message has a sign of a
transient error too.

When the second attempt fails too for a transient error, the escalation is `push_failed`,
non-critical: to the supervisor in `"auto"` or with `[merge] supervisor_escalations` (under
the conditions of the routing below), to the
operator otherwise, with the step and the key of its input recorded as for any retry. Its
comment names the commit kept. `/devloop retry`, of the supervisor or of a trusted user, then
pushes the same commits again, without a new turn of the agent: an issue's
implementation pushes its branch at once and opens the PR; a PR goes back to the label of its
step and the next tick pushes the fix, or the sync, and records it. A veto of a conclave written
in the meantime is checked again before that push. What the step publishes after the push (the
PR with its marker, the record of the fix or of the sync) is prepared before it, and kept with
the commit in `<state_dir>/pending-pushes.json`: a restart of `devloop run`, or a `devloop tick`
of its own, does not lose it, and the worktree, when it is gone, is recreated at that commit.
Only a step that runs again for another reason (the operator puts `agent:ready` back by hand, a
new head of the PR) drops it, and then a retry runs the step again, with a new turn, as for a
`tool_failure`. A push that fails again for a transient error is a new `push_failed`
escalation, within the same `MAX_RETRIES` of the step and key.

A connection lost may lose the answer of a push that reached GitHub. On a PR whose head is then
the commit kept, the retry does not refuse the input as superseded: that head is the step's own
push, so the retry records the fix, or the sync, without a new push nor a new turn. A veto of a
conclave written since is checked before that record too: nothing is published, and the step is
suspended (`conclave_veto`, [Veto](#veto)). A head
that is neither the one the step started from nor the commit kept refuses the retry, as
before.

**A GitHub error during the publication** (#1160). The same record keeps a step whose turn,
tests and commit are done when a call to GitHub fails between that commit and the end of its
publication: a check before the push (a limit of the API on the comments of the veto), the read
that completes the marker of the PR, the opening of the PR, its labels, the record of a fix or
of a sync. The escalation keeps its class, `failure`, critical, to the operator, as any failed
`gh`; its comment names the commit kept, and it records the step and the key of its input, so
that `/devloop retry` of a trusted user resumes the publication without a new turn and without
starting another model. Before resuming, the retry applies the checks of now, as for a push:
the input of the step (a request changed since refuses the retry as superseded, with the field
that changed), the blocks, the trust of the issue and the authorization of its `agent:ready`,
the veto, and the protected paths with the current policy over the spans checked by the turn.
An implementation then looks at the PRs of its branch: one open at the commit kept is the PR
already opened, whose answer was lost, and is only recorded, with no new push and no second PR;
one open at another head, or the PR of the commit kept closed or merged since, stops the retry,
as a `failure` to the operator, without pushing nor opening a PR (a closed PR at another head is
that of an earlier attempt, and does not count). The implementation reads its branch on the
remote when its publication begins, before any check and any push, and keeps that commit with
the record: an earlier attempt, or none, which its push replaces, as the step does, under a
lease (`--force-with-lease`) of that commit. The retry reads the branch again: at the commit
kept, a push had reached it, even one whose answer was lost and could not be read back, and the
PR opens without a new push, with the push kept as confirmed before it opens; at the commit read when the publication began, the push is made
again under the same lease; at any other commit, or gone, someone changed it meanwhile, and the
retry stops in the same way, without overwriting it, as it does when the branch is no longer at
the commit kept after a push confirmed, even back at the commit read when the publication
began. A branch that moves between the read and the push is not
overwritten either, and the retry stops. A record kept before this read takes the commit the
retry reads as the earlier attempt. The set of reviewers chosen on the issue joins the marker of the PR when it opens, read
then. A refusal of the push that is not transient (a rule of the branch) keeps nothing, as
before.

**Routing.** With `[merge].mode = "auto"` a non-critical escalation adds
`agent:needs-supervisor` instead of `agent:needs-operator`, and an issue keeps `agent:ready`.
With `[merge] supervisor_escalations = true` the same holds in `"off"` and `"strict"` too
(#917), while the merges stay where the mode puts them ([Merge modes](#merge-modes)). It
stays with the operator, with a comment that says why, when:

- the [merge mode](#merge-modes) of the PR is not `"auto"`; with `supervisor_escalations`, in
  `"off"` or `"strict"`, when the override of its level is more restrictive than
  `[merge].mode` or its diff touches an operator-only path, as in `"auto"`;
- the escalation is `budget_grantable` and the supervisor's agent implemented the PR: an
  extension of the budget is not among the escalations of process the operator delegated on
  those PRs. Every other non-critical escalation on a PR of the supervisor's agent goes to the
  supervisor like any other (#527, principle 4 of
  [ADR 0002](../adr/0002-ruoli-e-responsabilita.md#principi) as clarified on #524): `retry`,
  `rereview`, `grant-round` within the caps, `accept-defaults`, `decide`, hold and release and
  the delegated merge are decisions of process, which never override nor replace a reviewer's
  verdict. A verdict that asks for the operator stays a critical class, which never reaches the
  supervisor, and the supervisor's rereview is refused when every reviewer has a verdict, on
  these PRs as on any other. This replaces option (a) of ADR 0005, P5-2 (#406):
  `[delegations] retry_own_prs` has no effect any more, and is still accepted so that an overlay
  that sets it keeps loading. The PR is the supervisor's agent's when the `kind`, the `model` or
  the provider of its implementer, as the PR's marker records them, is the supervisor's: the
  supervisor actor's, with `[roles.supervisor]` as a table (#408), or the agent's that
  `roles.supervisor` names (#407, which also counts a PR whose implementer is that key); since
  ADR 0012, P12-6 every implementer of the PR counts, those a change of the implementer chose or
  replaced too
  ([The supervisor app](reference.md#the-supervisor-app),
  [the keys by role](reference.md#the-implementer-app-and-the-keys-by-role));
- the issue was opened by someone outside `trusted_users` and devloop's apps, or its text is no
  longer approved by `agent:ready`;
- the issue (or the PR) has the label `phase:design`;
- any of this cannot be verified.

With `"off"` and `"strict"`, without `supervisor_escalations`, every escalation goes to
`agent:needs-operator`, as before. An item in
`agent:needs-supervisor` is not worked on, and a merge does not run, until the supervisor
decides. `devloop setup` creates the label.

**Commands.** A comment on the issue or PR whose first line, after the attribution header if
any, is one of:

```text
/devloop retry
/devloop accept-defaults
/devloop decide <decisions>
/devloop escalate <reason>
/devloop grant-round <reason>
/devloop grant-budget <reason>
/devloop rereview <reason>
```

They count only in `"auto"` or with `[merge] supervisor_escalations`, from the identity of
`[roles].supervisor` (the GitHub App of that
agent, or with `[roles.supervisor]` as a table the role app of
[The supervisor app](reference.md#the-supervisor-app)) or from `trusted_users`, only on an item in `agent:needs-supervisor` without
`agent:needs-operator`, and only when written after the latest escalation. On an item in
`agent:needs-operator` the commands of trusted users follow
[Commands on escalations to the operator](#commands-on-escalations-to-the-operator). A command
from anyone else is ignored and written to the dispatcher log only; text devloop publishes is
never a command. A command from an allowed author that does not apply (outside `"auto"`, a
`decide` or an `escalate` without its text, or one refused below) always gets an answer: a
dispatcher comment with the reason and how to resume, besides the log line (outside `"auto"`
means here without `supervisor_escalations` too). As for
[holding a merge](#holding-a-merge), a dispatcher record, the answer included, spends the command
it handled and every command before it, and among the commands that wait the latest applicable
one wins; without one, the latest that does not apply is answered.

- `/devloop retry` runs the failed step again, for `tool_failure`, `sync_failed`,
  `push_failed` (for this one, only the push: [Transient errors of the
  push](#transient-errors-of-the-push)) and `prerequisite` ([Missing
  prerequisites](#missing-prerequisites)). The steps a retry runs again are the readiness
  check, the implementation, the review, the application of a review already recorded
  (`apply_review`, #1082: the verdicts of the round are read again and applied, with no new
  reviewer turn and no round counted, and the PR goes on to its promotion or merge), the fix
  and the sync. A PR goes
  back to the label of its step (`agent:review` for a review, an `apply_review` or a sync, `agent:changes` for a
  fix, `agent:review` for a [requested fix](#fix-requested-by-the-operator-or-the-supervisor)
  that started there, `agent:changes` for a sync that a fix in `agent:changes` started because
  its branch conflicted with `main`) and the next tick runs it; an issue's readiness check or implementation runs at once, and
  takes a free PR slot as it would; while the issue is blocked by an open issue it waits,
  unspent ([Dependencies between issues](#dependencies-between-issues)). A failed attempt writes no review record, so a retry
  **counts no round**. After the initial failure the supervisor may authorise **two** retries
  for the same key; the third command is not run and the item goes to `agent:needs-operator`
  (`retry_limit`). The automatic retries inside one run (a permission denied to agy,
  [fallback models](reference.md#fallback-models)) do not count. The key is durable, read from the
  escalation and the dispatcher's records on GitHub: the item, the step and, for a review, the
  reviewer; for a PR the head the step failed on, for an issue the commit of the base branch and
  the hash of the request (title, body and trusted comments). An issue's key is taken before the
  step runs, from the commit its checkout starts at and the request its prompt gets, so a base
  or a text that changes during the turn already makes the retry refer to a superseded input.
  The base does not bind the retry of an **implementation** (#475): with automatic merges `main`
  moves every few minutes, and the step starts again from the current base anyway, with the work
  its timed-out turn saved reapplied ([timeouts](protocol.md)); only its request binds it, for
  the refusal and for the count of retries. The base of a readiness check still does, except on
  a `prerequisite` escalation (#672): the merge of the prerequisite advances the base, so the
  base binds the retry of neither step there.
  The retries are counted per reviewer: when several reviewers fail together and later only
  some of them, each keeps the retries it already had. A retry whose input has changed
  since (a new head, base or request) is refused, and the escalation stays with the supervisor.
  Before a retry runs, what made the escalation non-critical is checked again on data read
  then (the conditions of **Routing** above: `phase:design`, author and text of the issue, merge
  mode and implementer of the PR): if one no longer holds, the retry is refused and the item
  goes to `agent:needs-operator` (`supervisor_refused`).
- `/devloop accept-defaults` accepts the defaults of a `preflight_default` escalation, only when
  **every** gap of the latest check is `default_available`, no split is needed, the issue has no
  `phase:design` label, was opened by a trusted user or a devloop app, and the check is the one of
  the current text. The dispatcher records the accepted defaults; that record counts as a
  trusted comment, both in the hash of the request and in the agents' prompts. The issue goes
  back in the queue: the readiness check runs again with the defaults and, if ready, the
  implementer starts. An issue with an `operator_decision` gap is refused and goes to
  `agent:needs-operator`. The readiness prompt tells the checker that a gap touching a decision ADR
  0001 reserves to the operator (rollout, budget and rounds, credentials and permissions, trust
  rules, the merge mode, the continuous loop and automatic pinning, ADR approval; the replay gate
  baseline left the list with the SSDLC engine, ADR 0007, R1), or a change to
  `operator_only_paths`, is always `operator_decision`.
- `/devloop decide <decisions>` decides the gaps of a `preflight_default` escalation otherwise
  than `accept-defaults` does: the supervisor may accept some defaults and replace others. The
  decisions are the rest of the comment, from the text after the command on its first line to
  the end; a command without them is ignored. It admits the same escalations as
  `accept-defaults`, under the same conditions, and is refused in the same cases. The dispatcher
  records the decisions with the gaps they answer and removes `agent:needs-supervisor`; the
  issue goes back in the queue and the readiness check runs again with the decisions as a
  trusted comment, as it does with accepted defaults (they count in the hash of the request and
  reach the prompts of the check and of the implementer). The decisions reach the prompts **only
  through that record**: the supervisor's own comment, as any comment of an author outside
  `trusted_users`, never does. Since #848 the reviewers of the PR get these records too, those of
  `accept-defaults` included, each with its author and the gaps it answers, under "Decisions on
  the gaps of the readiness check" in their prompt, apart from the "Decisions of the operator on
  the issue": they are decisions delegated on those gaps, not decisions of the operator, and
  count for nothing under the trust policy, where only a `/devloop approve` the operator wrote
  in person is one. A finding that asks for what one of them settled otherwise (for example a
  part of the issue the decision left out of the scope) is non-blocking at most; it stays
  blocking only when the decision contradicts an ADR, the trust policy or an acceptance
  criterion of the issue, and the reviewer says which. Gaps reserved to the operator (`operator_decision`) are not the
  supervisor's: the operator decides them with a comment of their own on GitHub.
- `/devloop escalate <reason>` hands the escalation to the operator: `agent:needs-operator`, with
  the reason (`supervisor_escalated`). It needs a reason.
- `/devloop grant-round <reason>` grants one more review round to a PR in a `round_grantable`
  escalation, as described in [Granting a review round](#granting-a-review-round). It needs a
  reason, which may go on in the lines below the command.
- `/devloop grant-budget <reason>` extends once the budget envelope of the story of an issue or
  PR in a `budget_grantable` escalation, as described in
  [Extending the budget envelope](#extending-the-budget-envelope). It needs a reason, which may
  go on in the lines below the command.
- `/devloop rereview <reason>` opens a **new review round** of a PR whose review failed (#491,
  a decision of the operator recorded in
  [ADR 0005](../adr/0005-deleghe-e-ruoli-degli-agent.md)). It counts only from the supervisor's
  identity: the `/devloop rereview` of a user in `trusted_users` stays the request described in
  [Resuming after a `needs_operator` verdict](#resuming-after-a-needs_operator-verdict-without-code-changes),
  and is never a command of an escalation; from anyone else it is ignored and logged. It applies
  only to a `tool_failure` escalation of a PR's **review**, on the head of its key, and only while
  a reviewer of the quorum of the latest round of that head has no verdict, because its review
  failed (a tool failure, a timeout, no model available). Unlike `/devloop retry`, which resumes
  that same round with the profiles it recorded when it opened, the new round chooses its
  reviewers with the current configuration, has a new receipt, and **counts against
  `max_review_rounds`** as every round does; the retries are not touched. The command is refused
  with the reason, and the escalation stays where it is, when every reviewer of the quorum of the
  latest round has a verdict (`approve`, `request_changes`, `needs_operator`) or one of them asked
  for the operator, so that a new review never overrides a verdict; when the first reviewer
  closed the latest round without approving, with
  [`second_reviewer`](#when-the-second-reviewer-starts) other than `parallel` (#521); when no round of the head
  waits for a reviewer (then a `retry` already opens a round with the current configuration);
  when a new review was already asked after the latest review record, by a trusted user or by a
  rereview of the supervisor applied, and its round wrote no record (a round without records does
  not count against `max_review_rounds`, so a second rereview would have no limit); on any other
  escalation or step. Its input and what made the escalation non-critical are checked
  again as for a retry, on a PR the supervisor's agent implemented too (#527). Applied, the
  dispatcher's
  `supervision` record voids the round as a trusted user's request does, and the PR goes back to
  `agent:review`. It needs a reason, which may go on in the lines below the command. The command
  does not touch the merge, so it also applies to a PR whose merge is the operator's (a level
  override or `operator_only_paths`), whose tool failure goes to `agent:needs-operator`: there
  the supervisor's rereview is accepted on the `tool_failure` escalation of the review when every
  other condition of **Routing** still holds, a command of a trusted user waiting on the same item
  wins over it, and after the new round the merge stays the operator's.
- `/devloop capacity` is not a command of an escalation: on one it is answered as not applicable
  and the escalation stays where it is. It applies only on `[report] issue`, as described in
  [Temporary capacity limits](#temporary-capacity-limits).

An escalation whose class is critical or unknown, or that was not routed to the supervisor,
accepts no command: the command is refused and the item goes to `agent:needs-operator`. A command
the class does not admit (`accept-defaults` or `decide` on a tool failure, `retry` on defaults,
`grant-round` on anything but `round_grantable`, `grant-budget` on anything but
`budget_grantable`, `rereview` on anything but the `tool_failure` of a PR's review) is refused
and the escalation stays with the supervisor. The answer lists the commands that apply to the
escalation (`retry` for `tool_failure`, `sync_failed`, `push_failed`, `prerequisite` and `ci_infrastructure`, `accept-defaults` and `decide` for
`preflight_default`, `grant-round` for `round_grantable`, `grant-budget` for `budget_grantable`,
none of them for an input changed since, `escalate` always) and the manual steps without the
supervisor.

#### CI failures of the infrastructure

A CI can fail without running the code of the PR: jobs that never started, with no runner or no
step run, or stopped by GitHub for a limit of the account (#879). Such a failure is no defect of
the code, and the [re-run of the failures not pertinent to the
PR](reference.md#ci-failures-not-pertinent-to-the-pr) does not apply to it: its logs name no
failed test module. The rule, the operator's decision on the issue: the CI failure of a head is
of the infrastructure only when **every** failed check of that head is a GitHub Actions job with
conclusion `startup_failure`, or one whose data, read with the API (`actions/jobs/<id>`), show
that it completed without a runner or without running any step (a step skipped or still queued
did not run). A `cancelled` job counts only when it meets one of these conditions too; a job
cancelled for a newer head is ignored as before, since the dispatcher reads the CI of the
current head. A failed check that is not such a job, such as a commit status, one job that ran
a step, or a job whose data cannot be read make the failure one of the code, as before: a `ci`
finding.

A job whose steps ran fails for the infrastructure too when GitHub refused to store its
artifact because the artifact storage quota of the account is hit (#1146): the tests may all
have passed, and the upload after them failed with `Failed to CreateArtifact: Artifact storage
quota has been hit`. The dispatcher reads it in the failed step it reads for the `ci` finding
(`--log-failed`, or the REST log of the job), in all its lines and not only in those the finding
shows: the job must have a single failed step in its data, and the error annotations of the
runner in the whole log of that step (`##[error]`) must all be that refusal, so that an error of
the step that the limits of the finding leave out still makes it a failure of the code. The same phrase in another line, such as the output of a test, in a step that
did not fail, or in a step that also failed for its own command (`Process completed with exit
code 1.`), and a red test in the same job or in another one, keep the failure one of the code:
a `ci` finding. When the log of the failed step is missing the finding waits for it, as
[below](#ci-failures-without-the-log-of-the-failed-step). The failure is of the infrastructure
when every failed job is such a job or one of the jobs above. Such a refusal is no re-run
either: a [re-run of the failures not pertinent to the
PR](reference.md#ci-failures-not-pertinent-to-the-pr) is not made when the log of a failed job
holds it, since it would meet the same quota. Its escalation records `cause:
ci_artifact_quota` and the failed jobs of the head: the same failure, read again, does not
resume the PR, which resumes by itself only when the CI of the same head runs again, with
other failed jobs (a re-run) or none.

Such a failure opens no `ci` finding and counts no review round, at the round limit too, where
it does not become a `round_limit`. The PR gets an escalation of class `ci_infrastructure`,
non-critical: to the supervisor in `"auto"` or with `[merge] supervisor_escalations` (under the
conditions of **Routing** above), to the operator otherwise. Its comment names the failed jobs and why each one counts, and gives the
text of their annotations (`check-runs/<id>/annotations`, read with the `checks: read` of the
dispatcher's app), where GitHub writes the cause, such as an account locked; when they cannot
be read it says so. The escalation records the head and the label the PR resumes from
(`agent:review`, or `agent:changes` for a fix waiting for the CI).

- **When the CI of the same head runs again** (a re-run from GitHub, once the cause is solved)
  the PR resumes by itself, without `/devloop grant-round` and without a command: as soon as
  that CI is pending, passed, or failed no longer for the infrastructure, the dispatcher edits
  the comment of the escalation, whose record gets `resumed` and concludes it, writes a
  comment, removes `agent:needs-supervisor` (or the `agent:needs-operator` of its own
  escalation) and gives the PR back its label. A new failure of the code then becomes its `ci`
  finding, as any other. A head moved since the escalation does not resume it, and a concluded
  escalation resumes nothing more: a label put back by hand later, on the same head too, stays.
  An escalation the PR moved on from is concluded the same way: a `/devloop retry` applied (or
  another command applied), or a review, fix or sync after it.
- **The supervisor** may only check it again, with `/devloop retry`, which gives the PR back its
  label at once (a CI still failing for the infrastructure escalates again, still without a
  round, within the `MAX_RETRIES` of the head), or hand it to the operator with `/devloop
  escalate <reason>`. Handed to the operator, the PR no longer resumes by itself: it is the
  operator's.
- **The operator**, when the escalation went to the operator directly, may retry it as any
  escalation that records its step ([Commands on escalations to the
  operator](#commands-on-escalations-to-the-operator)).

#### CI failures without the log of the failed step

A job can fail while other jobs of its run are still in progress, or its failed log can return
no lines even after the run completes: for a completed failed job the dispatcher reads again the
single-job REST log endpoint and extracts the failed step using the job's metadata (#1109; since
#1159 the failed log itself comes from that endpoint, not from `gh run view --log-failed`). A `ci` finding without those lines leaves the implementer nothing to
diagnose, so the dispatcher never sends one (#1055): while the log of the failed step of a failed job
is empty or cannot be read from either source, the finding waits, and each tick reads the logs again, without
holding the dispatcher, up to `[ci] required_timeout_minutes` (default 30) from the first read
without them for that head and that attempt of the run (the `run_attempt` GitHub gives the
failed job), also when another job of the same attempt fails later without its log; a re-run
from GitHub, of all the failed jobs or of only some of them, is a new attempt, with a wait of
its own. A read of the job that cannot tell its attempt does not start the wait again, nor
does the read that tells it later: the wait still counts from the first read without the log.
The wait is in the journal of the turns and survives a restart. As soon as every
failed job has its lines, the finding goes out as any other
([The CI finding](reference.md#the-ci-finding)).

When the log is still missing after the wait, the failure is a technical failure of the CI, not
a decision of the operator: the PR gets a `ci_infrastructure` escalation, routed and unblocked
as those of the [section above](#ci-failures-of-the-infrastructure), with the technical
unblocks of that class and their caps (the operator's decision on the issue). It opens no `ci`
finding and counts no round; its comment names each job without the log and why. Its record
has `cause: ci_log_missing` and the failed jobs of the head:

- **When the CI of the same head runs again** (a re-run from GitHub: the failed jobs are new
  ones) the PR resumes by itself, as above; a CI that stays the same failure without the log
  does not resume it.
- **`/devloop retry`** gives the PR back its label: the next tick reads the logs again, and the
  finding goes out with its lines, or the PR escalates again, within the `MAX_RETRIES` of the
  head.
- **`/devloop fix`** with the log starts the correction with the lines it reports: on this
  escalation it is a command, of the supervisor on an escalation of its own, of a trusted user
  on either, of the app of the control plane where it is delegated
  ([its fix](#retry-of-the-control-plane)). The PR goes back to the label of its step, and the
  next tick runs that fix, before any review and without a round; one fix asked with
  `/devloop fix` per head, as always. Without the request it is answered as not in its form.
  On any other escalation a `/devloop fix` stays what it always was.

#### Granting a review round

A delegation of the operator to the supervisor (#405, [ADR 0005](../adr/0005-deleghe-e-ruoli-degli-agent.md#round-di-review),
P5-1), **off by default**: `[delegations] rounds = false`. It replaces raising
`max_review_rounds` by hand, which applies to every PR: a round granted applies to one PR only,
and `max_review_rounds` does not change.

With `rounds = true`, in merge mode `"auto"` or with `[merge] supervisor_escalations` (#917), a
PR that reaches its round limit goes to `agent:needs-supervisor` as `round_grantable` instead
of `agent:needs-operator` as `round_limit`, when every one of these holds, each verified by the
dispatcher:

- the conditions of **Routing** above: the merge mode of the PR is `"auto"` (so it touches no
  `operator_only_paths`), or with the key no override of its level more restrictive than
  `[merge].mode` and no `operator_only_paths`, the issue is trusted and still approved, no `phase:design`; since #527
  the PR may be one the supervisor's agent implemented;
- the latest round that counts against the limit is a CI failure, **or** the blocking findings
  left open are fewer than after the round before;
- no open blocking finding is a security finding: one whose `security` field (in the
  [review schema](protocol.md#structured-review)) is not `false`, a finding of a review written
  before the field existed included;
- the owner of every finding can be reconstructed;
- the caps are not reached: **2** rounds granted per PR (`max_rounds_per_pr`) and **3** grants
  per UTC day across every PR (`max_grants_per_day`, all delegations together, retries
  excluded). The caps are constants of the code (`MAX_GRANTED_ROUNDS` and `MAX_DAILY_GRANTS` in
  `devloop/supervision.py`); the configuration and the local overlay may only lower them, and a
  higher value is refused at startup. The grants of the day are read from the
  [turn journal](protocol.md#turn-journal): without a journal that can be read none applies.

Otherwise the escalation is `round_limit`, to the operator, and with the delegation on its
comment says which condition failed. The supervisor answers a `round_grantable` escalation with:

```text
/devloop grant-round <reason>
```

The reason is required and carries the analysis of the causes, or cites it in the diary issue:
the cause (findings new or decreasing, a sync, the CI, a PR too large, the interaction with other
PRs) and, when the cause can be corrected, the issue opened to correct it. devloop refuses the
command without a reason; the content of the analysis is checked by the coordinator, today the
operator. Before granting, the dispatcher checks every condition again on the PR read then: a
head moved since the escalation is refused and the escalation stays with the supervisor; a
delegation turned off, a cap reached or a condition that no longer holds hand the PR to the
operator as `round_limit`. The daily cap is checked once more when the grant is written in the
turn journal, in one step with the write: two grants applied together on different PRs
(parallel actions) never pass it, and the one that finds the last grant of the day taken hands
its PR to the operator as `round_limit`. Granted, the PR's limit becomes `max_review_rounds` plus the rounds
granted to it (plus the rounds that do not count, as before), and the PR goes back to
`agent:review` or `agent:changes`, where it was. The grant leaves a `grant` event in the turn
journal, a `supervision` record with outcome `granted` and a ledger `event`
`delegation_grant` with the caps, the value granted and what remains (see
[Supervision trace](protocol.md#supervision-trace)). A third round on the same PR goes back to the
operator as `round_limit`. The supervisor never approves: the judgement of the code stays with
the reviewers. When the only open blocking findings of the PR are those of the CI, the comment of
the grant warns, as the operator's does, that the round serves only with a new commit or a new
run of the CI (#1088, [Granting a review round on an escalation to the
operator](#granting-a-review-round-on-an-escalation-to-the-operator)).

**Revocation.** `rounds = false` revokes the delegation. `devloop run` reads `[delegations]` again
before every tick, as it does `max_review_rounds`: from the next tick a round limit goes to the
operator, and a `grant-round` on an escalation already with the supervisor is refused and hands
the PR to the operator. On a `round_limit` escalation to the operator a trusted user grants one
more round to that PR with the same command, outside the caps of the delegation
([Granting a review round on an escalation to the operator](#granting-a-review-round-on-an-escalation-to-the-operator), #553);
raising `max_review_rounds` still grants more rounds to every PR.

#### Limits and resources: who decides

The delegated commands that change limits or resources, `/devloop capacity` and
`/devloop grant-budget`, follow one rule (#611, decided by the operator on the issue): the
supervisor decides within the delegation, only in merge mode `"auto"`; the rest is the
operator's. The coordinator, which decided beyond the delegation, no longer does (#964). The
one exception is the supervisor's `grant-budget` on a `budget_grantable` escalation, which
follows the routing of the escalations: in `"auto"`, or in `"off"` and `"strict"` with `[merge] supervisor_escalations`
(#917).

| Who | `capacity` ([Temporary capacity limits](#temporary-capacity-limits)) | `grant-budget` ([Extending the budget envelope](#extending-the-budget-envelope)) |
|---|---|---|
| Supervisor (and a trusted user's `capacity`) | Only with `[delegations] capacity` on, within the caps of the delegation (`capacity_max_open_prs`, `capacity_max_parked_prs`, `capacity_max_hours`), in merge mode `"auto"` | Only with `[delegations] budget` on, on a `budget_grantable` escalation, the one extension of the story within the tolerance of the code, in merge mode `"auto"` or with `[merge] supervisor_escalations` |
| Operator | The configured values and the caps themselves; everything in merge mode `"strict"` and `"off"` | The values of the envelope, a second extension of a story; everything in merge mode `"strict"` and `"off"`, except the supervisor's grant on a `budget_grantable` escalation with `[merge] supervisor_escalations` |

Every grant of the supervisor counts against the daily cap of the delegations
(`max_grants_per_day`). A command outside these conditions is refused, with why, and changes
nothing.

Without the coordinator ([ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md),
point 1, #945) both commands are the supervisor's, within `[delegations]` and the caps of D3
and D4 of [ADR 0005](../adr/0005-deleghe-e-ruoli-degli-agent.md#4-decisioni-riservate-alloperatore)
(the first row of the table); beyond them they are the operator's.

#### Extending the budget envelope

A delegation of the operator to the supervisor (#411, [ADR 0005](../adr/0005-deleghe-e-ruoli-degli-agent.md#budget-dopo-365),
P5-7), **off by default**: `[delegations] budget = false`. It applies only with the
[budget](reference.md#budget-envelope) on, whose activation is a decision of the operator of its
own ([Prerequisites of activation](reference.md#prerequisites-of-activation)). Who grants an
extension, and within which caps, is in [Limits and resources: who decides](#limits-and-resources-who-decides).

With `budget = true`, in merge mode `"auto"` or with `[merge] supervisor_escalations` (#917), a
turn of `implement`, `review`, `fix` or `sync`
that the envelope of its story refuses goes to `agent:needs-supervisor` as `budget_grantable`
instead of `agent:needs-operator` as `budget`, when every one of these holds, each verified by
the dispatcher:

- the conditions of **Routing** above;
- the story was **never extended**: the extension is once per story, ever;
- the envelope refuses the turn at a limit (`LIMIT_REACHED`), and the envelope with the
  extension would cover it now. The extension adds to every turn cap (in total, per role and per
  kind of phase) and to `wall_seconds` **25%** of the value frozen at the story's first booking,
  **rounded down** (`floor`), so that it never goes beyond 25%: 10 turns get 2 more, 3 turns
  none. It never adds dollars nor tokens. An extension that would not cover the turn (a nothing
  added to the exhausted cap, a dollar cap, an outcome still uncertain, a role not in the
  envelope) is not offered and does not spend the story's extension: the turn goes to the
  operator as today;
- the daily cap of the delegations is not reached (`max_grants_per_day`, shared with the rounds
  granted), read from the [turn journal](protocol.md#turn-journal).

The tolerance is a constant of the code (`BUDGET_TOLERANCE_PERCENT` in `devloop/supervision.py`,
ADR 0005, D3). Otherwise the escalation is `budget`, to the operator, and with the delegation on
its comment says which condition failed. The supervisor answers a `budget_grantable` escalation
with:

```text
/devloop grant-budget <reason>
```

The reason is required and carries the analysis of the causes, as for `grant-round`. As a retry,
the extension is bound to the input of the refused turn: on an issue a merged devloop PR already
resolved the command is refused and the issue becomes a `merged_issue` escalation, and when the
input changed after the escalation (the PR's head, the issue's base or request) the command is
refused and spent while the escalation stays with the supervisor; nothing is extended in either
case. Before granting, the dispatcher checks every condition again on data read then; a
delegation turned off, a story extended in the meantime, a cap reached or an extension that
would no longer cover the turn hand the item to the operator as `budget`. The extension is
written in the turn journal
first, in one step with the checks that the story has none and that the daily cap is not
reached: two commands applied together never extend a story twice. From then on it is part of
the envelope of the story, across restarts: the frozen limits stay those of the first booking,
and the journal's extension is added on top of them. A PR goes back to `agent:review` or
`agent:changes`, where it was; an issue leaves `agent:needs-supervisor` and its implementation
runs at once, as after a retry: as a retry it takes a free PR slot of `max_open_prs`, waiting for
a later tick without one, and while the issue is blocked by an open issue the command waits,
unspent, taking no slot. The grant leaves a `grant` event in the turn
journal with the story and the extension, a ledger `event` `delegation_grant` and a
`supervision` record with outcome `granted`, in this order (see
[Supervision trace](protocol.md#supervision-trace)): a dispatcher stopped before the record
completes the same command at its next tick, before any later command and even on an issue
resolved meanwhile, without extending the story again. When the stop was a GitHub error that
handed the item to the operator, or a later escalation came, the records are completed all the
same, and the item stays where it is, without resuming the step;
`devloop status` and the refusals show the extension in the state of the budget. A later turn
the extended envelope refuses goes to the operator as `budget`: a second extension, the dollars
and the values of the envelope stay the operator's (ADR 0004, D2).

**The grant books the extension; the turn spends it** (#466). A PR's turn runs at a later tick,
and may wait for capacity or a reviewer: meanwhile even the extended deadline (`wall_seconds`)
may pass. The extension is spent by the first turn of the story booked after the grant. If that
turn is refused all the same, before any turn used the extension, the extension lapses: the
journal records a `grant_lapsed` event, the envelope goes back to the frozen one, and the story
keeps its one extension. The refusal says so and goes through the delegation again, to the
supervisor as `budget_grantable` when an extension would cover the turn now, otherwise to the
operator as `budget` (for a deadline already past, an extension of 25% of `wall_seconds` usually
no longer covers it). The lapsed grant still counts against the daily cap of its day, and the
same command never applies again; a story never has more than one extension in force. Only the
refusal of a booking makes it lapse: the read-only check of the envelope before a conclave call
or an advisory review, and `devloop tick --dry-run`, refuse the turn and leave the extension
booked.

**The coordinator.** Its `grant-budget` (#595, #611), on a `budget_grantable` escalation and on
a `budget` escalation to the operator, is removed with the perimeter of its commands (#964):
its identity's command is anyone else's, ignored, and a `budget` escalation to the operator no
longer records the story, the kind and the agent of the refused turn for it.

**Revocation.** `budget = false` revokes the delegation from the next tick, as for `rounds`: a
refused turn goes to the operator, and a `grant-budget` on an escalation already with the
supervisor is refused and hands the item to the operator. A trusted user's `grant-budget` on an
escalation to the operator does not apply.

**Trace.** Every command applied leaves a dispatcher record, described in
[Supervision trace](protocol.md#supervision-trace).

#### Temporary capacity limits

A delegation of the operator to the supervisor (#412, [ADR 0005](../adr/0005-deleghe-e-ruoli-degli-agent.md#capacità),
P5-8), **off by default**: `[delegations] capacity = false`. It lets the supervisor raise or lower
`max_open_prs` or `max_parked_prs` for a while, without touching the configuration or the
overlay, which stay the operator's. It needs `[report] issue`: the command is written there, on
the issue of the [daily summary](#daily-summary), never on an escalation. With `capacity = true`
and no `[report] issue` devloop does not start. Who sets a limit, and within which caps, is in
[Limits and resources: who decides](#limits-and-resources-who-decides).

With `capacity = true`, in merge mode `"auto"`, the supervisor (or a trusted user) writes, as the
first line of a comment on that issue:

```text
/devloop capacity <key> <value> <duration> <reason>
```

- `<key>` is `max_open_prs` or `max_parked_prs`. `max_parallel_actions` is refused: it sizes the
  workers when `devloop run` starts, so only a restart applies it, and only the operator changes
  it. Any other key is refused.
- `<value>` is a whole number from 1 to the cap of the key: **6** for `max_open_prs` and **6** for
  `max_parked_prs`. A value lower than the configured one applies too.
- `<duration>` is `<N>h` or `<N>m`, at most **24 hours**, counted from when the command was
  written: a command the dispatcher reads late applies only for what is left, and one whose
  duration is already over is refused.
- `<reason>` is required, may go on in the lines below, and carries the analysis of the causes,
  or cites it in the diary issue, as for [granting a round](#granting-a-review-round).

The caps are constants of the code (`MAX_CAPACITY` and `MAX_CAPACITY_HOURS` in
`devloop/supervision.py`); `capacity_max_open_prs`, `capacity_max_parked_prs` and
`capacity_max_hours` in `[delegations]` may only lower them, and a higher value is refused at
startup. Every grant counts against the daily cap of the delegations (`max_grants_per_day`, 3,
with the rounds granted), checked and written in the [turn journal](protocol.md#turn-journal) in
one step: without a journal that can be read no grant applies.

At every tick, with the delegation on, the dispatcher reads the comments of the issue, answers the
commands written after the latest one it answered, and plans with the limits in force: for each
key the latest grant, until its end. The configuration itself does not change: when the limit
expires the next tick plans with the configured value again, and the log says
`capacity: <key> back to the configured <value>`. A later command on the same key replaces the
earlier one, even when it ends sooner. A grant whose value is above a cap the operator lowered
afterwards stops applying. When the issue cannot be read, the configured values apply. A command
from anyone but the supervisor's identity or a trusted user, the coordinator's identity included
(#964), is ignored and only logged;
`/devloop merge-budget` is answered as in [Delegated merge](#delegated-merge), any other
`/devloop` command on the issue as not applicable.

Each answer is a `supervision` record on the issue (see
[Supervision trace](protocol.md#supervision-trace)): `refused`, with why, changes nothing; a grant
(`granted`) records the key, the value, the configured value, the cap and the end, and the
same figures go in a ledger `event` `delegation_grant` and in a `grant` event of the turn journal.

With the delegation off, the dispatcher still reads the issue at every tick that is not a dry run
and answers each command with a `refused` record, "not applicable": the delegation is off. The
answer spends the command, so turning the delegation on later grants nothing written before: the
supervisor writes the command again.

A value or a duration in characters other than the ASCII digits `0`-`9` (such as `²`), or with
more than 9 digits, makes the command malformed: it is refused, and the tick goes on.

`devloop status` reads the issue like a dry run, without answering any command, and shows the
counters and the `next:` lines with the limits in force, the same a tick plans with.

**The coordinator.** Its `capacity` (#595, #611), beyond the caps of `[delegations]` and on
with `[roles.coordinator]` whatever `capacity` says, is removed with the perimeter of its
commands (#964): its identity's command is ignored and logged. A grant it got before, a record
with `role: coordinator`, applies no more: when it is the latest grant of its key, the
configured value applies, never an earlier grant it replaced. The supervisor's and the trusted
users' grants are in force only while `capacity = true`.

**Revocation.** `capacity = false` revokes the delegation from the next tick: the limits in force
stop applying, and the commands written from then on are refused as not applicable.

#### Delegated merge

A delegation of the operator to the supervisor (#486, [ADR 0005](../adr/0005-deleghe-e-ruoli-degli-agent.md#4-decisioni-riservate-alloperatore),
precision of 2026-11-21 to D2 and D10), **off by default**: `[delegations] merge = false`. It lets
the supervisor merge a ready PR whose merge is the operator's
([an operator merge](#ready-prs-whose-merge-is-the-operators)) when that merge does not really
need the operator. It needs `review_policy.advisory_reviewer`: with `merge = true` and no advisory
reviewer devloop does not start.

With `merge = true`, in merge mode `"auto"`, the supervisor's identity writes, as the first line
of a comment on such a PR, in `agent:ready-to-merge` with the dispatcher's own
`agent:needs-operator` and its comment "The merge is the operator's":

```text
/devloop merge <sha> <reason>
```

`<sha>` is the full id (40 characters) of the head to merge; `<reason>` is required and may go
on in the lines below. The dispatcher plans the command in the [merge lane](#the-merge-lane) and,
just before merging, verifies every condition on `<sha>`, mechanically, with no other attester.
When one does not hold, or cannot be verified (a record, a diff or a comment that cannot be
read), the command is refused, the answer says why, and the PR stays with the operator:

- `<sha>` is the PR's head and the head the latest round approved; the approvals of the quorum
  match the policy receipt recomputed now, no finding is open, the acceptance map holds, GitHub
  reports `MERGEABLE` and `CLEAN`, and the CI is `pass`, or `none` without a CI expected
  (#788, [CI of a new head](reference.md#ci-of-a-new-head));
- each reviewer of the quorum, on its latest review of `<sha>`, has `operator_reason` `none` or
  `decision`; one `trust_policy` (a change no decision of the operator covers), or a
  `trust_policy` of an earlier round that still holds the merge, refuses it;
- the [advisory review](#advisory-review-for-the-operator) of `<sha>` has the opinion `ok` or
  `dubbi`: `contrario`, a failed one, or none refuses it;
- the PR declares no [step on the host](#step-on-the-host) (`host_step`): a step on the host as
  root stays the operator's;
- the PR declares no [actions of the operator](#operator-steps) (`operator_step`) that a trusted
  user has not confirmed;
- the diff touches no file where the delegations, their caps, `operator_only_paths` and the
  merge conditions are set and applied: `devloop/config.py`, `devloop/config.toml`,
  `devloop/dispatch_merge.py`, `devloop/dispatch_supervision.py` (`DELEGATION_PATHS`), and
  `devloop/supervision.py`, which holds these lists and the caps. devloop cannot tell from the
  diff whether a change there touches them, so it refuses every one, even from a faithful PR
  (ADR 0013, point 1b, limit 2);
- the diff touches a file of the trust rule only when the PR is **faithful** to a decision of
  the operator (#944, [ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md),
  point 1b, I (a)). The files of the trust rule are `AGENTS.md`, `CLAUDE.md`,
  `devloop/prompts/review.md`, `devloop/prompts/advisory.md`, `devloop/prompts/preflight.md`,
  `devloop/policy.py`, `devloop/supervision.py` (excluded above), `devloop/context.py`,
  `ops/host/devloop/project.toml` (`TRUST_RULE_PATHS`, a constant of the code that
  `[delegations] merge_trust_paths` may only lengthen: a path it adds is one of the rule, and
  follows the same condition). A PR is faithful when each reviewer of the quorum has
  `operator_reason` `none` or `decision`, never `trust_policy` (the condition above), and the
  advisory review of `<sha>` has the opinion `ok`: `dubbi` is enough for any other PR, not for
  one on the trust rule. Even a faithful PR may not change the "Trust policy" section of
  `devloop/prompts/review.md`, `devloop/prompts/advisory.md` or `devloop/prompts/preflight.md`,
  the rule itself: devloop compares that section between the merge base and `<sha>`, and a
  change of it, a prompt removed or one that cannot be read refuses the merge. The other limits
  of point 1b are the conditions of this list that hold for every PR: the files of the
  delegations stay excluded, the paths of `operator_only_paths` (`AGENTS.md` and `CLAUDE.md`
  always, as instruction files of the agent CLIs) stay the operator's, after a conclave the
  merge stays human, and one daily cap of 10 counts every merge of the supervisor;
- the work of the PR did not restart after a [conclave](#after-a-unanimous-decision), and the
  [merge mode](#merge-modes) of the PR without its paths under `docs/adr/` is `"auto"`: any other
  operator-only path, or a level overridden to `"off"` or `"strict"`, stays the operator's;
- under `docs/adr/` the diff has only added lines, as plain text (no line removed or changed, no
  file removed, binary or with a new mode), and each block of consecutive added lines carries
  the link to a comment of this repository
  (`https://github.com/<repo>/issues/<N>#issuecomment-<id>`, or `/pull/<N>`) whose author, read
  now with the API, is in `trusted_users`: the record of a decision of the operator already
  written on GitHub, never a new one. A link under a former name of the repository
  (`repo_aliases`, [rename of the repository](reference.md#rename-of-the-repository)) counts
  the same way, only when that comment is found by id among the comments of issue `<N>` in
  `repo`: a comment that is not there (a 404) is refused;
- the diff creates no file under `docs/adr/` (#886): a new file there is a new ADR, and approving
  an ADR stays the operator's ([ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md),
  point 1b). The whole PR is refused, the lines it adds to `docs/adr/README.md` included, even
  when every block carries a valid link; without a new file, the added lines of an existing ADR
  or of that README follow the rule above;
- no `/devloop hold` or `/devloop hold-merge` (#1165) of the supervisor or of a trusted user
  was written after the command: a trusted user cancels a command still waiting this way;
- the daily cap of the delegated merges is not reached.

So two cases stay the operator's whatever the PR touches (ADR 0013, point 1b): a PR that
approves an ADR (a new file under `docs/adr/`), and a merge against a negative verdict, a latest
round that does not approve `<sha>` or an advisory review `contrario`.

With every condition true devloop merges the PR with the merger's app, as an automatic merge:
the same `merged` record, with the command, its author, its comment and its reason in
`delegation`, the same receipt, and the issue closed. Then a `supervision` record `merged` on the
PR spends the command. A refused command is answered with a `refused` record and spent: the
supervisor writes a new one once the cause is gone. A `/devloop merge` from a trusted user is
answered as not applicable (the operator merges by hand); from anyone else, an agent's app
included, it is ignored and only logged; on an escalation to the supervisor it is refused.

**Daily cap.** At most **10** delegated merges per UTC day, one cap for every merge of the
supervisor (`MAX_DELEGATED_MERGES` in `devloop/supervision.py`, ADR 0013, point 1b). It is a cap
of its own: delegated merges do not take the common daily cap of the grants
(`max_grants_per_day`, 3, for rounds, budget and capacity), a deliberate exception decided by the
operator. The cap is checked and the merge recorded in the [turn journal](protocol.md#turn-journal)
in one step, before the merge: without a journal that can be read no delegated merge runs.

**The rule of the caps (#941, ADR 0013, point 1).** The cap is a constant of the code.
`[delegations] max_merges_per_day` lowers it, with no expiry. Only the operator raises it, in the
local overlay, never in the installation's configuration nor in the project file, with an
**expiry required, at most 7 days ahead**, and up to **3 times the default** (30):

```toml
[delegations]
max_merges_per_day = 20
max_merges_per_day_until = 2026-12-12T18:00:00Z   # or a day, 2026-12-12 (the last one), in UTC
```

A raise with no expiry, an expiry more than 7 days ahead, a value above 30, or an expiry with no
raise is a configuration error, with the rule in the message. At the expiry the cap is 10 again
by itself, with no restart: devloop compares the expiry with the clock at each merge. An expiry
already past still loads. While the raise is in force, `devloop status` and today's summary
show it among the [temporary measures](#temporary-measures), with its end.

A trusted user, and only a trusted user, extends the cap with a comment on `[report] issue`
whose first line is

```text
/devloop merge-budget <N> <until> <reason>
```

with `N` from 1 to 20, a required expiry `<until>`, a day `YYYY-MM-DD` (the last one) or an
instant `YYYY-MM-DDTHH:MMZ`, in UTC, at most 7 days after the command, and a reason. The
extension adds `N` to the cap of every UTC day from the command until its expiry; the extensions
in force add up, and at the expiry of each the cap goes back by its `N`, with no restart. The cap
in force with every extension never goes beyond 3 times the default (30), the raise of the
overlay included. The dispatcher answers each command at the next tick with a `supervision`
record on that issue, `granted` with `N`, the expiry and the cap with it, or `refused` with why:
from the supervisor's identity, with the delegation off, malformed, with no expiry, an expiry
past or more than 7 days after the command, or a cap that would go beyond 30. An extension
recorded before #941, with no expiry, counted only on its UTC day, and never counts again (the
[operator's decision](https://github.com/brushtyler/devloop/issues/941#issuecomment-7533866736)).
The command of an app other than the supervisor's is ignored and only logged. When `[report]
issue` cannot be read, the cap of the configuration applies, never more. The
[daily summary](#daily-summary) lists every delegated merge with its reason, and every extension
with its author, its reason and its expiry. Every extension in force, also on the days after its
command, is among the [temporary measures](#temporary-measures) of `devloop status` and of the
summary, `merge-budget:<comment>`, with the merges it adds and its end, until its expiry.

**Revocation.** `merge = false` revokes the delegation from the next tick: a command waiting is
refused as not applicable.

### Commands on escalations to the operator

On an issue or PR in `agent:needs-operator` (#321) a user in `trusted_users` may use the same
commands, in every merge mode, written after the record that put the item there: the latest
dispatcher notice (an escalation, an agent that stopped, an [operator merge](#ready-prs-whose-merge-is-the-operators),
which counts from the promotion it was last written for), escalation of the review level
(`review_level`, `level_zero`) or failed readiness check. When the item moved on after that
record (a command applied, a passed readiness check, a review, a fix, a sync, a policy record
that is no escalation), the label is no longer that record's, for example one added by hand:
no command applies, and the answer gives the manual steps. The commands valid there are:

- `/devloop retry`, when that record is an escalation that records the step that failed and the
  key of its input. Every escalation of a failed agent, `gh` or git step (`tool_failure`,
  `failure`, `untrusted`, `push_failed`), the application of a review already recorded
  included (`apply_review`, #1082: a 503 of `gh` while the approval is applied, for one, whose
  retry applies the recorded verdicts again with no new reviewer turn), and of a sync with conflicts that failed (`sync_failed`,
  `sync_sensitive`, `tool_failure`) records it, also when it goes to the operator; so do `supervisor_escalated` and `supervisor_refused`
  of a `tool_failure`, `sync_failed`, `push_failed`, `prerequisite`, `ci_infrastructure` or `budget_grantable` escalation, which keep the step of
  the supervisor's escalation. Their comment says that `/devloop retry` applies. An issue whose readiness check
  failed this way keeps `agent:ready`, so that the check can run again. The
  class may be critical: a retry runs the step again and bypasses none of its checks. The
  conditions are the supervisor's: the input of the step must still be the one that failed (the
  same head, base and request; for an implementation the request only, #475), the issue must
  not be resolved by a merged devloop PR, a blocked
  issue waits, and at most **two** retries run for the same key, the supervisor's and the
  operator's together (so not after `retry_limit`). The readiness check runs again only on an
  issue that still has `agent:ready`, or `agent:working` while its implementation waits for the
  base branch ([Tests red on the base too](#tests-red-on-the-base-too)). devloop removes `agent:needs-operator` (and
  `agent:needs-supervisor`); a PR goes back to the label of its step and the next tick runs it,
  an issue's step runs at once.
- `/devloop accept-defaults` and `/devloop decide <decisions>`, when that record is a failed
  readiness check of class `preflight_default`, or the supervisor's escalation of one handed to
  the operator (`supervisor_escalated`, `supervisor_refused`), under the conditions of the
  supervisor's commands above. devloop records the defaults or the decisions and removes
  `agent:needs-operator`, and the issue goes back in the queue. On a failed check, an ordinary
  comment of a trusted user with the decisions works as well
  ([Readiness check](#readiness-check-before-implementation)): the dispatcher's answers to
  commands leave the block to the check.
- `/devloop grant-round <reason>`, when that record is a `round_limit` escalation of a PR: one
  more review round for that PR only, as described in
  [Granting a review round on an escalation to the operator](#granting-a-review-round-on-an-escalation-to-the-operator)
  (#553).

`/devloop escalate` never applies: the escalation is already the operator's. A command of the
supervisor's identity on an escalation to the operator does not apply either, except its
`/devloop rereview <reason>` on the `tool_failure` of the review of a PR whose merge is the
operator's (#491, see the supervisor's commands above), and its `/devloop merge` on an operator
merge, with `[delegations] merge` on ([Delegated merge](#delegated-merge)); a trusted user's
command waiting on the same item wins over the rereview, and a trusted user's
`/devloop rereview` is no command here. A trusted user's `/devloop merge` does not apply: the
operator merges by hand. Every command that
does not apply gets a dispatcher comment with the reason and how to resume (the manual steps
above, `/devloop recheck` for a readiness check, the manual merge for an operator merge), and the
item stays in `agent:needs-operator`. A command from outside `trusted_users` and the supervisor's
identity is only logged. The trace is the one of the supervisor's commands, under the title
"Command on an escalation to the operator" ("Comando su un'escalation all'operatore" in Italian,
the project's [language](reference.md#language-of-the-texts) choosing, #633).

A command needs no change of label: devloop changes them itself when it applies the command.
The labels are changed by hand only to resume without a command, and the escalation comment
says so. Since #915 a `/devloop retry`, `grant-round`, `decide` or `accept-defaults` written by
an admitted identity after the escalation to the operator it answers applies even if
`agent:needs-operator` was already removed and the label of the step set again when the
dispatcher reads it: on that tick the command is the item's only action, so the review, the
readiness check or the implementation do not run without it. Every other check stays (author,
delegation, caps), and so does the input: the head of the PR, or the title and body of the
issue, must still be those of the escalation. If they changed, or the escalation is already
closed (by another command, by the step that resumed, or by a CI of the infrastructure that ran
again and resumed the PR by itself), the command is not applied and
devloop answers why; the item keeps the labels set by hand and goes on from them. This holds
only for the escalations to the operator, and only on the items devloop is about to run: a PR
in `agent:review`, `agent:changes` or `agent:ready-to-merge`, an issue in `agent:ready`.

#### Retry of the control plane

The [app of the control plane](reference.md#the-control-plane-app) (ADR 0013, point 3, #953,
#954, #976) is not a trusted user: with `[apps.control-plane]` alone its commands are ignored, as an
untrusted author's. With `[delegations] control_plane = true` in the overlay as well (off by
default) three of its commands apply on an escalation to the operator, each with its reason,
the evidences of the technical cause, on the same line (`grant-round` may go on in the
following lines):

- `/devloop retry <reason>` applies as a trusted user's retry, with every condition above;
- `/devloop resume <reason>`, a command of the app alone (a trusted user resumes with the
  labels, as the escalation says), gives the item back the state its escalation recorded:
  devloop chooses it, never the command. A PR goes back to the label of the step that failed,
  `agent:review` or `agent:changes`, or to `agent:review` when the escalation records none, and
  the next tick runs that step with every check of it. Unlike a retry it is bound neither to the
  input that failed nor to the 2 retries per input: the caps below hold instead. An issue
  resumes only from the readiness check its escalation kept, with `agent:ready`: devloop never
  adds `agent:ready` itself, since only a trusted user's label approves an issue, and an issue
  without it is refused, as one a merged devloop PR resolved;
- `/devloop grant-round <reason>` grants one more review round as a trusted user's does, only
  on a `round_limit` escalation of a PR and on the head it recorded, and only of a technical
  cause that devloop verifies: no finding open of security or of unknown owner, the latest
  round counted a failure of the CI and not a review, and the reason linking a run of GitHub
  Actions of the project (`https://github.com/<repo>/actions/runs/<run>`), its evidence, that
  shows the CI red on the base too: devloop reads the runs linked (the first 3) and needs one
  completed and failed on the base branch, started by no pull request, whose commit fails every
  check that fails on the head of the PR, of which there is at least one. A limit reached on
  the findings of the reviewers, or a failed CI that may be a regression of the PR, stays the
  operator's; a run or checks that cannot be read do not count.

`retry` and `resume` apply only on an escalation of the dispatcher of a technical class:
`tool_failure`, `sync_failed`, `push_failed`, `ci_infrastructure`, `failure` (`gh`, git, the
dispatcher or the environment of the host, such as a full disk) or `inconsistent`. Never on a
failed readiness check, a reviewer's `needs_operator`, the trust policy, a text changed by an
untrusted author, an operator merge, or an escalation the supervisor handed to the operator.
None of them applies on an escalation whose labels were changed by hand, and all of them, with
the `fix` and `recheck` below, stay within the caps common to every unblock of the app, every
command together: **3 per issue or PR**, then the item is the operator's alone, and **10 per project per UTC day**.
`[delegations] max_unblocks_per_pr` and `max_unblocks_per_day` lower them; only the operator
raises them, with `max_unblocks_per_pr_until` or `max_unblocks_per_day_until`, under the rule
of the caps of [Delegated merge](#delegated-merge). devloop counts them in the journal of the
turns, and reads the caps right before it records the unblock: a raise that expires while the
command is checked no longer holds.

A reason that says the step is red on the base too («rosso anche sulla base», "red on the base
too") counts only with the link to the red run, `https://github.com/<repo>/actions/runs/<run>`
of the project (ADR 0013, point 3.3); without it the command is refused.

With the same key, the same classes, the same reason rule and on the same counters, the app has
two more unblocks (#976):

- `/devloop fix <request>`, the request on the same line and the lines below, only on a PR:
  the PR goes back to `agent:review` or `agent:changes`, where its step was, and the next tick
  runs a fix of its head with the request, before any review, as for a
  [fix requested by the operator](#fix-requested-by-the-operator-or-the-supervisor). The review
  that follows counts as a round. It is refused on a head where a fix asked with `/devloop fix`
  already ran. Written anywhere else, on a PR in review for example, it is ignored as an
  untrusted author's: it counts only once admitted on an escalation, and only with the text
  the admission verified, so that the comment edited afterwards runs no fix;
- `/devloop recheck <reason>`, only on an issue, and only on an escalation of its readiness
  check (a tool that failed, for example): the check runs again as with a retry, and the
  recheck counts as one of its at most two retries. A failed readiness check itself
  (`operator_decision`, `preflight_default`) stays the operator's.

So a PR retried twice and fixed once by the app is at its cap of 3, and so is a day of 10
unblocks of any kind.

Anything else of the app that reads as a command of an escalation (`accept-defaults`, `decide`,
`escalate`, `merge`, `grant-budget`, `rereview`, a retry, resume, grant-round, fix or recheck
without the reason, on an escalation to the supervisor, of another class or beyond a cap, a fix
on an issue, a recheck on a PR or on another step), and its `/devloop push`,
`/devloop workflow` and `/devloop commit`, gets a dispatcher comment with the reason, and the
escalation stays with the operator (or the supervisor). Push, merge, workflows and commits are
outside its perimeter. A trusted user's
command waiting on the same item wins over the app's.

#### Delegated decisions of the assistant

The operator delegates to the assistant, the [control plane](reference.md#the-control-plane-app),
the decisions that are not of direction (#1063, ADR 0013, precision of point 2). With
`[apps.control-plane]` and `[delegations] control_plane_decisions = true` in the overlay, both
off by default and apart from `control_plane`, the app writes them on the issue as a comment
whose first line, after the attribution header, is `/devloop decide <text>`; the text is the
rest of the comment. One written after the latest change of the issue's title or body, and
before devloop takes the issue on, reaches the prompts of the readiness check, of the
implementer, of its fixes (of the findings and asked with `/devloop fix`) and of the reviewers in
a section of its own, "Delegated decisions of the assistant", apart from the decisions of the
operator. A new one runs the readiness check again, also on an
issue it blocked with `agent:needs-operator`, and the check no longer lists the gaps it settles:
the issue resumes without the operator.

It settles the gaps of kind `operator_decision` and `default_available` only outside the trust
policy. The trust policy, the ADRs, the spending, the credentials and the other decisions ADR
0001 and ADR 0002 reserve to the operator stay with the operator's `/devloop approve`: the
question devloop asks the operator on an `uncovered` change stays, and the app's `/devloop
approve` is refused as any app's. A reviewer does not ask the operator to confirm a point a
delegated decision settles within its perimeter; when the change relies on one that goes beyond
it, the reviewer says so and that point goes to the operator (`needs_operator`, `decision`). On
an escalation the app's `decide` is no command: devloop does not answer it.

A turn left without an outcome, because devloop stopped while it ran, becomes `uncertain` in the
[turn journal](protocol.md#turn-journal) and is never run again automatically. With
`block_uncertain_turns = true` (off by default) it also refuses every new turn of the same issue
and its PRs, with an escalation of class `uncertain_turn` that lists the turns; so does a turn
whose outcome could not be written, from the next turn of the same step (a retry, a fallback)
onwards, and a legacy turn imported from `ledger-open-turns.json` on the issue or on one of its
PRs, open or closed (read on GitHub to find its issue; until it can be read, it blocks every
work). A conclave call refused this way ends that conclave with the escalation; an advisory
review refused this way escalates once for those turns and waits for their reconciliation.
Only a trusted
user reconciles them, with a comment whose first line is
`/devloop reconcile <turn id> <returned|failed|not_dispatched>` and whose next lines give the
reason, mandatory. The outcome is recorded once, also with the block off; then the step resumes
as from any escalation to the operator.

With `story_identity = true` (#363, off by default) the takeover of an issue also records its
[story](protocol.md#story-identity), the unit of the future budget: the journal assigns one to
the issue, or adds the hash of the new request to the one it has, and the comment of the
`request` record carries the dispatcher's `story` marker. An issue belongs to another's story
only through that marker of the dispatcher, never through what its text, an agent or a user
writes. With it off, and for issues taken over before, nothing changes.

With `attempt_identity = true` too (#384, off by default) the implementation of a story's root
runs in an [attempt](protocol.md#attempt-identity), opened in the journal before its first turn:
its PR marker and its turn records carry it. Retries before the PR resume the same attempt; a new
one starts only once the PR of the previous one is merged or closed, and is refused while that PR
is open. Each attempt has its own branch and PR: the first keeps `agent/issue-<n>`, the next ones
use `agent/issue-<n>-attempt-<k>`, so a new attempt never overwrites the branch of the previous
one. A PR reopened after its attempt concluded, or whose marker lost the attempt the journal ties
to it, is escalated (`attempt`). PRs opened before, without an attempt in their marker, are
handled as before.

The budget cannot be turned on yet: `[budget] enabled = true` stops devloop at startup until the
operator lifts the gate of its activation. A story at its limit can now be extended once, by the
supervisor ([Extending the budget envelope](#extending-the-budget-envelope), ADR 0005, off by
default); lifting the gate stays a decision of the operator. The
[prerequisites of activation](reference.md#prerequisites-of-activation) list what is settled
and what is still open (#396). What follows describes the envelope as it works once on.

With `[budget] enabled = true` (#365, off by default; it needs `story_identity = true`) each turn
of an agent is booked, before its CLI starts, in the [budget envelope](reference.md#budget-envelope)
of its story: turns in total, per role and per phase, time, and dollars where a CLI attests them.
A turn the envelope does not cover is refused before it starts, with an escalation of class
`budget` that says which limit and how much the story has used; so is a turn of an issue with no
story, such as one taken over before `story_identity` (excluded, and named by `devloop status`).
Consumption is cumulative across child issues, attempts, fallback models, retries and restarts,
and nothing refunds a booking. A story keeps the limits of its first booking, recorded in the
journal, and its time starts there: a later change of `[budget]` applies to new stories only, and
a role configured later escalates as `ROLE_NOT_IN_ENVELOPE`. Every agent declares a rule for
unknown usage, claude included; agy and codex accept only `unmetered_quota`, with the turn caps.
The readiness check stays outside the envelope. The
[state of the budget](reference.md#state-of-the-budget) of each story (#393), consumed, reserved
and available per dimension, with the dollars no CLI reports shown as `non attestato` and never
as 0, appears in `devloop status`, in a section of the PR receipt and in the escalation of a
refused turn. With it off, devloop books nothing, shows no budget and behaves as before.

With `publication_outbox = true` (#385, off by default), every comment, native review and pull
request devloop writes is saved in the same journal before it is sent, through the
[publication outbox](protocol.md#publication-outbox). A write whose outcome is uncertain (a
timeout, a 5xx answer) is looked for on GitHub before anything else is sent: found, it is not
sent again; not found once it can no longer take effect (30 seconds after the attempt, waited
for in the step), it is sent once more. After a restart, the first tick finishes what was left
half published, without duplicates: a write cut short is sent again only when it is still absent
30 seconds after the restart (counted from when the new dispatcher first read the journal, never
from when the write was recorded). The `gh` of each write holds the dispatcher lock while it
runs: if the dispatcher is killed while one of them runs, the next dispatcher does not start
(`another dispatcher is running (lock held)`) until that `gh` has ended, so that it never sends
again a write the `gh` may still publish. That `gh` runs under coreutils `timeout` (#397): it
ends at most about 5 minutes after it started, even with its dispatcher gone, and so does the
wait; a `gh` left stopped (SIGSTOP) is not counted by that clock, and keeps devloop from
starting until it is ended (`pgrep -a gh` lists it). With the outbox off, no `gh` holds the lock,
and a killed dispatcher restarts at once, as before #385.
A native review whose outcome stays uncertain is not retried by the review step: the outbox
settles it. A line `publication <id> ... not settled` in
the log is a write that could not be checked on GitHub yet, or not conclusively: the next tick
tries again, and nothing new is sent on that issue or PR until it is settled. If the journal
cannot take an outcome, nothing is sent until it does. A write the outbox dropped, never to be
published, is reported to the operator (#397): a `WARNING: publication <id> ... dropped` line in
the log at each start and, with `[run].alert_issue`, one alert on that issue, once per write; its
body stays in the journal.

The journal has a limit, `journal_max_mib` (64 MiB by default, #397). From 80% of it devloop
warns the operator with the current size, once per threshold on `[run].alert_issue`, or with a
`WARNING: the journal of the turns is <n> bytes` line in the log at each start without it; the
turns go on. Beyond the limit the journal is not loaded and takes no event: no turn starts, and
devloop removes nothing from it and has no compaction of its own: raise the limit in the local
overlay before it gets there.

#### Granting a review round on an escalation to the operator

A decision of the operator on #553: a PR at its round limit with a `round_limit` escalation in
`agent:needs-operator` gets one more round, for that PR only, when a user in `trusted_users`
writes, after that escalation:

```text
/devloop grant-round <reason>
```

`max_review_rounds` stays the default of every PR and does not change: the round raises the
limit of this PR only, as a round of the [delegation](#granting-a-review-round) does, and in
every merge mode, with the delegation on or off. It is **outside the caps of the delegation**,
which stay apart: it takes neither the rounds the supervisor may grant to the PR
(`max_rounds_per_pr`) nor the grants of the day (`max_grants_per_day`), and a later round limit
of the same PR may still go to the supervisor as `round_grantable` when the delegation applies.
The dispatcher checks, on the PR read then:

- the reason is there, and may go on in the lines below the command: a command without it is
  answered as malformed and the PR stays where it is;
- the record that put the PR in `agent:needs-operator` is a `round_limit` escalation: on an
  escalation of any other class (`supervisor_escalated` included) the command is refused;
- the head of the PR is the one the escalation recorded: a head moved since, or a `round_limit`
  escalation written before #553, which records none, refuses the command;
- the [turn journal](protocol.md#turn-journal) can take the grant: without one nothing is
  granted.

Each refusal is answered with why, spends the command, and leaves the PR in
`agent:needs-operator`. Granted, the round is recorded as those of the delegation, with its
author: a `grant` event in the turn journal (delegation `operator_rounds`, which counts against
no daily cap), a `supervision` record with outcome `granted`, `operator: true`, the head and the
rounds granted this way to the PR (`granted`), which raises its limit and spends the command, and
a ledger `event` `delegation_grant` with the same figures (see
[Supervision trace](protocol.md#supervision-trace)). The PR goes back to `agent:review` or
`agent:changes`, where it was, and the operator labels go. Another round needs another command,
at the next round limit.

**A failed CI on the same head** (#1088). When the only open blocking findings of the PR are those
of the failed CI (`ci`), the comment of the grant warns that the round serves only with a new
commit or with a new run of the CI: a review of the same head would read the same failed CI and
spend the round. So, after the grant, a fix that makes no commit (one that answers the `ci`
finding as not applicable, for example a flaky test unrelated to the PR), with only `ci` findings
open and the CI of the head still failed when the fix is recorded (its checks, or with
`[ci] final_workflow` the run of its final part, even with the checks passed), does not go to
review: the fix
record is published, no review starts, no round counts, and the `round_limit` escalation comes
back at once, on the same head, with the reason «CI failed on the same head, no new commit: a new
run of the failed jobs is needed, or a `/devloop fix` that changes the code» («CI fallita sullo
stesso head, nessun commit nuovo: serve una nuova esecuzione dei job falliti oppure un `/devloop
fix` che cambi il codice» in Italian). The round granted is not spent: re-run the failed jobs from
GitHub, or write a `/devloop fix <request>` that changes the code, then give the PR back
`agent:review` (the escalation records it as the label to resume from), and the next tick closes
the `ci` finding of a CI that passed, or runs the requested fix before any review. A fix with a new
commit, or with a merge of the base, goes to review and its round counts, as before. The rule
holds for every fix that meets these conditions, not only for the one after a grant: the
escalation is then `round_limit` too, and says how many rounds counted of the PR's limit.
devloop does not re-run the failed jobs by itself here: the automatic re-run of
[CI failures not pertinent to the PR](reference.md#ci-failures-not-pertinent-to-the-pr) keeps its
own conditions.

The supervisor's identity cannot use the command there, as any command on an escalation to the
operator, and neither can the coordinator's since its perimeter was removed (#964).

### The coordinator

**Retired** ([ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#1-le-funzioni-del-coordinatore-e-la-dismissione),
step 5, #938): its functions are the supervisor's or the operator's, and a local overlay that
still has `[roles.coordinator]` or `[apps.coordinator]` stops devloop at startup, with a message
that names the section of `ops/host/migrate.md` that removes them ([Il coordinatore tolto (ADR
0013, passo 5, #938)](../../ops/host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938)).
What follows describes the role as it was, until the issues that follow #938 remove it.

The coordinator is an agent, run periodically and on the alarms, that verifies the work of the
supervisor, writes the problems of the system as issues and prepares the operator's decisions
(the [four roles of ADR 0002](../adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-22-modello-a-quattro-ruoli-524-527),
#524). devloop does not run it: it knows only its identity, the role app `[apps.coordinator]`,
which counts with `[roles.coordinator]` in the local overlay, **off by default** (#528;
[The coordinator app](reference.md#the-coordinator-app)). Without that table nothing changes:
the coordinator's app is anyone else's.

**The perimeter of its commands is removed** (ADR 0013, step 5, #964). Until then, with the
table, the coordinator's identity had a closed perimeter of commands that counted as a trusted
user's (#528, #595, #611): `retry`, `rereview`, `recheck`, `fix`, `hold`, `release`,
`grant-round` (with at most one round per PR on a `round_limit` escalation to the operator),
`capacity` and `grant-budget` beyond the caps of the supervisor's delegations, `accept-defaults`,
`decide` and its reserved `merge`. Now, with the table on too, these commands of its identity
count as anyone else's: on an escalation they are ignored and logged, never answered nor
recorded, and so are the commands reserved to the operator (`approve`, `merge-budget`,
`reconcile`) and any other. The `capacity` limits it granted before stop applying. Its labels,
its issues as devloop's and its comments in the watch were removed with #963 ([Labels from the
supervisor](#labels-from-the-supervisor)). Its `authorize` ([Authorization by the coordinator](#authorization-by-the-coordinator)) was
removed with #962; its `finding` ([Closing findings as the
coordinator](#closing-findings-as-the-coordinator)) and its substitute `vote` ([Conclave on a
block](#conclave-on-a-block)) were removed with #965.

The coordinator writes as an agent, with the attribution header of AGENTS.md: those commands are
read on the first line after the header. Like the supervisor's, its comments never reach a
prompt as the operator's: only the dispatcher's records of what it applied do.

#### The reserved merge of the coordinator

**Removed** (ADR 0013, step 5, #964), with its daily cap and `[roles.coordinator]
max_merges_per_day`. Until then the coordinator's `/devloop merge <sha> <reason>` merged a ready
PR whose merge was the operator's that the [delegated merge](#delegated-merge) of the supervisor
did not cover (#529, #624). Now its `/devloop merge` is anyone else's, ignored: a PR whose merge
is the operator's waits for the operator, or for the supervisor's delegated merge when its
conditions hold. A key `max_merges_per_day` in the table is an unknown key. The records written
before keep `role: coordinator`; the [daily summary](#daily-summary) no longer lists them, and the
`coordinator_merge` events of the [turn journal](protocol.md#turn-journal) count no more.

#### Closing findings as the coordinator

When every reviewer of a round approves but a finding no agent can close any more is still open
(another reviewer's, or one of an earlier round), the PR goes to `agent:needs-operator` with the
class `open_findings` ([Findings and who closes them](protocol.md#findings-and-who-closes-them)).
The closure of these findings is the operator's
([ADR 0013](../adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md), point 1, #945): a
user of `trusted_users` writes the
[operator's closure](protocol.md#closing-a-finding-as-the-operator) on the PR and puts it back in
`agent:review`, where the recorded approval is applied again without a new review. A
`/devloop finding` of the supervisor's identity on an escalation, to the operator or to the
supervisor, is refused, answered and spent, with the reason, unless its lines are all
withdrawals of integrity findings, which stay the supervisor's
([Intended integrity findings](#intended-integrity-findings), #820).

The coordinator's closure of these findings (#606) was removed with the role (ADR 0013, step 5,
#965): a `/devloop finding` of the coordinator's identity is anyone else's, on an escalation
too since its perimeter was removed (#964), ignored and logged, and closes nothing. The closures of the coordinator the dispatcher recorded before (a `finding` record with
`by: coordinator`) still count, and the [PR receipt](protocol.md#pr-receipt) still shows them;
the [daily summary](#daily-summary) no longer lists them.

### Advisory review for the operator

With `[review_policy] advisory_reviewer` set (#369; empty, and so off, by default: the local
overlay turns it on, for example `advisory_reviewer = "claude-reviewer"`), a devloop PR in
`agent:needs-operator` gets one more review for the person who decides on it: after an
escalation to the operator, or when its merge is the operator's
([Ready PRs whose merge is the operator's](#ready-prs-whose-merge-is-the-operators): `[merge]`
off, a level `off`, an `operator_only_paths` path). A PR also in `agent:needs-supervisor` waits
for the supervisor. The agent may be the PR's implementer: each turn is a new CLI process, so it
does not have the implementer's context, and having the same model it could never count for the
quorum anyway. Like the review prompt, the advisory one is blind to the author (#389): it names
neither the implementer nor its model, tells the agent it is not the author, and passes on the
issue and the PR description without attribution headers and markers (see
[What the reviewers read](protocol.md#attribution)). A change to the trust policy that needs
the operator gets the opinion `dubbi` or `contrario` and a first residual risk that says so (see
[Changes to the trust policy](#changes-to-the-trust-policy)).

- **One per head.** An `advisory` action, which takes a slot of `max_actions_per_tick`, runs one
  read-only turn of that agent in a disposable checkout of the head (`pr-<n>-advisory`), with
  the issue, the PR, its changed files and the reviews of the quorum, and the schema
  [`devloop/schemas/advisory.json`](../../devloop/schemas/advisory.json): a summary of the PR,
  the residual risks, what the operator should look at, points the reviewers of the quorum may
  have missed, the findings of the quorum whose evidence does not hold and the fixes that were
  not needed ("Findings without evidence or fixed without need", #481), and a non-binding opinion (`ok`, `dubbi`, `contrario`). A head gets one turn,
  even when it failed or its publication did (an action that failed before its result was kept
  gets one retry, see below); a new head gets its own while the PR is still in
  `agent:needs-operator`. The PR is read again before the turn and after it: when it is no
  longer open, its head moved, or it left `agent:needs-operator` or went to
  `agent:needs-supervisor` before the turn ended, nothing is published.
- **Publication.** The result of the turn is kept in `<state_dir>/advisory-results.json` before
  anything is published. The native review comes first, then the receipt, then the dispatcher's
  summary, last: a head is done once it has that summary. When a write fails, a later tick
  publishes what is missing from the kept result, or from the native review already published,
  without a new turn; a PR back to the operator on the same head gets the result kept for it.
- **Failed actions** (#381). An action that fails before the result of its turn is kept (an
  unexpected error of the dispatcher, a git or GitHub failure) is recorded for its head in
  `<state_dir>/advisory-failures.json`, so that the limit holds across a restart: the head is
  not planned again for 60 seconds, then gets **one** more turn, and after a second failure no
  turn again (`no new turn on this head` in the tick log). A new head starts over. When the
  failure cannot be written to that file, the limit could not hold across a restart: the head
  gets no new turn until devloop restarts (`no new turn on this head until a restart` in the
  tick log). The turn of
  a failed action is always closed in the ledger, with outcome `failure`, never left `open`;
  each attempt writes its own turn record and nothing else. A result already kept, or a native
  review already published, is still published by the next ticks, without a turn.
- **Where.** A native GitHub review of type `COMMENT` on the head, never `APPROVE` nor
  `REQUEST_CHANGES` (GitHub accepts a `COMMENT` from the PR's author too), with the agent's
  identity and the title "Advisory review: does not count for the quorum". The dispatcher then
  adds the opinion to the current [receipt](protocol.md#pr-receipt) of the same head, if any, and
  writes its summary for the operator ("Advisory review for the operator"), with the agent and
  the opinion only. Titles and notes follow the project's
  [language](reference.md#language-of-the-texts) (#632): in Italian they are "Review consultiva:
  non conta per il quorum" and "Review consultiva per l'operatore". A failed turn gets only the summary, which says so.
- **No effect.** It opens no round and does not count against `max_review_rounds`, creates no
  finding, changes no label and no promotion; devloop reads it to know whether a head already
  has one and to show its opinion, and for one decision only: with the
  [delegated merge](#delegated-merge) on (`[delegations] merge`), a `/devloop merge` of the
  supervisor on a head is refused unless the advisory review of that head has the opinion `ok`
  or `dubbi`; with `contrario`, or none, the merge stays the operator's. It still stays out of
  the quorum. The prompt and the texts devloop publishes say so. A failed action is never escalated:
  the PR is already the operator's. The exception is a turn refused by the
  block on [uncertain turns](protocol.md#turn-journal) (`block_uncertain_turns`): it
  escalates as `uncertain_turn`, with the turns to reconcile, once for those turns (taking
  `agent:ready-to-merge` away, as every escalation does), and the PR gets no other advisory
  action until they are reconciled. So does a turn the [budget envelope](reference.md#budget-envelope)
  refuses: it escalates as `budget` once for that refusal on that head, and the PR gets no other
  advisory action on that head while the story does not cover the turn; a new head is tried
  again, and escalated again if refused.
- **Cost.** One turn per head, recorded in the [ledger](protocol.md#evidence-and-telemetry) as a
  `turn` of kind `advisory`, and counted in the totals of the receipt.

## Who does what

Roles (operator, coordinator, supervisor, dispatcher, preflight, implementer, reviewer), what
each one does and does not do, the merge modes and the critical and non-critical decisions are
defined in [ADR 0002](../adr/0002-ruoli-e-responsabilita.md). The ADR is the only source for
them, and this guide does not repeat them: it describes how devloop applies them, in
[Merge modes](#merge-modes), [Labels from the supervisor](#labels-from-the-supervisor),
[Escalations to the supervisor](#escalations-to-the-supervisor) and
[The coordinator](#the-coordinator). Which agent holds each role is
in `[roles]` of the configuration ([reference](reference.md#configuration)).

The agents of the roles that devloop does not run have a runbook each, valid for any CLI, with
their inputs, privileges, tasks and prohibitions: the [supervisor](roles/supervisor.md) and the
[agent of the host](roles/host.md); the coordinator's, with its token script, its manifest and
its setup, is retired with the role (ADR 0013, step 5, #966).
`ops/host/start-role.sh`, with the role (`supervisor` or `host`), starts its
session in tmux, as
the role's user, with the CLI and the model of `[roles.supervisor]`
(for `host`, those the operator chooses at launch) and the runbook as its first message
([ops/README.md](../../ops/README.md#i-quattro-ruoli)); it refuses `coordinator`, a role
retired (ADR 0013, step 5, #966). For the supervisor it says
that the session started only after the first heartbeat of the role, within
`--startup-timeout` seconds (300 by default); otherwise it exits with an error, the last lines of
the pane (naming the question of the trust of the folder, when the CLI stopped there) and the
command to enter the session; for `host` it checks only that the tmux session started (#745).
The supervisor serves one
project only, with no channel with the roles of other projects; with `PROJECT` its session is
`devloop-<role>-<project>`
([ADR 0002](../adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-24-ruoli-per-progetto-629),
#629). Its system user is per role and per set of apps, shared by the projects of the set, and
it reads and writes GitHub with its app, with no personal token
([ADR 0002](../adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-24-utenti-dei-ruoli-per-insieme-di-app-643),
#643).

### Role setups of a project

Each project chooses whether it has the supervisor, the only role that devloop does not run
since the coordinator is retired (#751; ADR 0013, step 5, #938, #966). The supervisor is
**turned on** by `[roles.supervisor]` as a table in the overlay of the host. The coordinator can
no longer be turned on: an overlay with `[roles.coordinator]` or `[apps.coordinator]` stops
devloop at startup, with the section of
[ops/host/migrate.md](../../ops/host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938)
that removes them. Its `/devloop authorize` is gone (#962): the supervisor's labels count
directly, and on the issues it opens within the limits of [Authorization by the
supervisor](#authorization-by-the-supervisor). Two setups, with the criteria to choose one (the
third, with both roles, is retired with the coordinator, as its reserved merge, [The reserved
merge of the coordinator](#the-reserved-merge-of-the-coordinator), #964):

- **The supervisor alone**: the operator decides the backlog and the merge is automatic
  (`auto`), or the repository is public, the code changes devloop itself, the agents propose
  much work, or merges are reserved to the operator. The supervisor handles the non-critical
  escalations.
- **No role**: merge mode `strict` or `off`, or a project for trials.

With **the supervisor alone** the supervisor decides the queue and the priorities, queues the
issues it proposes only when coherent with the direction, with its reason in a comment and
within 10 a day, while the others and those on the trust policy or the powers of a role wait for
the operator's `agent:ready` ([Authorization by the
supervisor](#authorization-by-the-supervisor), #943), and it sends the operator a daily summary in
`to-operator/` of the mailbox (its runbook, [Without the
coordinator](roles/supervisor.md#without-the-coordinator-751)). The host follows the roles turned
on:

- the **watchdog** and the **sentinel** of the roles watch and wake only the supervisor, when it
  is turned on (#967, #991: the coordinator's flag does not count); of a supervisor turned off
  they say once in their journal that it is off. When the only role turned
  on is stopped, nobody else is there to act: the watchdog alerts the operator directly (in
  `to-operator/`, in its journal and with `devloop notify`, as for a stopped coordinator). They
  do not read the overlay, which holds the secrets of the project: they read the two flags in
  `events/roles` of the `state_dir` (such as `supervisor=on coordinator=off`), which `devloop run`
  writes at its start and `setup-supervisor.sh` writes when it installs them. A file missing or that cannot be read is an error of the installation, never
  roles turned off: the watchdog fails (and says so in the mailboxes of the roles turned on at
  its last check, or in `to-operator/`), and the sentinel stops. `setup-supervisor.sh` installs
  them, and updates their copies, for the supervisor alone; `check-host.sh` checks them whenever
  the supervisor is turned on or their instance is installed;
- the **rest** of a role turned off holds no work in `devloop run`, and stays where it is: its
  file is not removed;
- the coordinator is retired (ADR 0013, step 5, #938, #966): `ops/host/start-role.sh` does not
  start it, its setup, wrapper, sudoers, token script, manifest and runbook are gone, and
  `ops/host/check-host.sh` only checks that the overlay declares neither `[apps.coordinator]`
  nor `[roles.coordinator]`, which stop devloop; the first message of the supervisor's session
  names neither the coordinator nor `to-coordinator/` (#992), and the supervisor's runbook
  always applies its section Without the coordinator.

To change the setup, stop the service, change the overlay, run `setup-supervisor.sh` so that
the flags follow it, then start the
service and run `check-host.sh` ([ops/host/migrate.md](../../ops/host/migrate.md#ruoli-accesi-per-progetto-751)).
A change of the overlay while the service runs reaches the watchdog and the sentinel only at the
next start of `devloop run` or the next setup.

The operator manages the supervisor with one command of the host (#753, #1117, #1118): `devloop --project
<project> role` moves it to another CLI, model or validated per-project effort (`role switch`,
allowing `--cli` to be omitted for model-only or effort-only switches on the same provider, after
checking profile compatibility and that the CLI is ready for the user of the role: installed,
logged in, trusted in the working directory, with an approval mode the operator admitted; `role
status` and `--dry-run` show requested profile, effective profile and configuration origin, reporting
effective effort as unknown when the CLI does not attest it; #1098 keeps durable state, one
explicit `role retry` and verified `role rollback`), manages per-project preset profiles separately
from quick selection (`role profile set supervisor` and `role profile list supervisor` define presets
such as `ordinary` — with `medium` as the configurable pilot — and `escalation` — `high` — under
`[roles.supervisor.profiles]`, while `role select supervisor <profile>` switches to a preset through
the same checked switch and recovery path, #1118), and stops or starts it without touching the
configuration (`role stop`, `role start`: a role stopped so is still expected, and the watchdog
reports it stopped «by the operator»). The role keeps its GitHub app whatever CLI runs it; the
internal roles of devloop (preflight, implementer and reviewers, ADR 0010 sections 5.1 and 6, and
ADR 0012 D11) follow their own rules and remain separate from the supervisor's profiles. The procedure is in [ops/README.md, «Il cambio
di CLI dei ruoli»](../../ops/README.md#il-cambio-di-cli-dei-ruoli-753). The command no longer
knows the coordinator (#992): a role named `coordinator` is refused with a message that points
to ADR 0013, and `role disable coordinator` and `role enable coordinator`, which turned it off
and on (#751), are gone; a coordinator still turned on is turned off by hand with the section of
[ops/host/migrate.md](../../ops/host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938),
which removes `[roles.coordinator]` before the pin.

## Notices to the operator

Without them the operator learns that devloop needs them only by looking at GitHub (#593).
Three channels reach them, each with a rule on what goes in it:

| What | Channel | Who writes |
|---|---|---|
| Ordinary decisions on an issue or a pull request (approvals, choices, reserved merges, a step on the host) | A **mention** of the logins of `operator_mentions` in the comment that asks for the decision; GitHub Mobile brings it to the phone | the dispatcher, and the roles' apps (supervisor, coordinator) |
| What does not or cannot stay on GitHub: a service down, a refused start, a stopped loop, the host's problems with their details, incidents, GitHub unreachable | `devloop notify`, outbound only: **Telegram**, or **`to-operator/` of the mailbox** between the roles ([below](#the-mailbox-channel)) | devloop, the roles and the `OnFailure=` unit of the service |
| A vulnerability of devloop not yet fixed | A **private advisory** of GitHub ([below](#vulnerabilities-private-advisories)), with no ping on Telegram | whoever finds it, through the operator |

Two rules hold for every channel: **never a secret** (tokens, keys, the content of the overlay),
and **never the details of a vulnerability outside its advisory**. Telegram is not end-to-end
encrypted for bots: it is private with respect to the repository, not confidential.

### Mentions

`operator_mentions` of the overlay lists the GitHub logins, without `@`, mentioned in the
comments of the dispatcher that ask the operator for a decision: the escalations to the
operator (`agent:needs-operator`), the notice of an agent that stops as `blocked`, a
`needs_operator` verdict, the round limit, a level of
review without enough reviewers, a level 0 refused, a block of the readiness check, a ready PR
whose merge is the operator's and the alert of a step on the host. The line `For the operator:
@login …` (in the project's `language`) ends the readable text, before the markers. It is a list
of its own, independent of `trusted_users`: who is warned is not who may authorize. Without it
nobody is mentioned, the dispatcher writes in its log that it mentioned nobody, and no login is
ever written in the code. `devloop status` shows the list, so that the roles mention the same
logins in their own requests for a decision.

### `devloop notify` and Telegram

`devloop notify "<message>"` sends a notice on the channel of `[notify]` of the overlay
([reference](reference.md#notify)): the backend `telegram`, the `chat_id` and the absolute
path of the file of the bot's token. Without `[notify]` the command writes in the log that there
is no channel and exits with 0. The bot only sends: devloop never reads the messages it receives,
so the phone is never a channel of commands.

- **Key and interval.** Each notice has a key (`--key`; without it, the hash of the message):
  the same key is not sent again within `interval` seconds of `[notify]` (900 by default). The
  state is `notify-state.json` in the state_dir, shared by every caller of the project, and it
  is updated at every attempt, a failed one too: one attempt per key and interval, no automatic
  retry. A failed send is a line in the log and the exit code 1; it never stops a tick.
- **What devloop sends by itself.** The loop stopped after three failed ticks
  ([Continuous loop](#continuous-loop)), with the number of the issue of its alert; a
  `devloop run` that did not start, or stopped, with its message (a crash names only the class
  of its error), once per interval however often systemd restarts it; a ping with the number of
  the issue for each other alert of the operator published on `[run].alert_issue` (the red CI
  of the base branch, a refused pin, a step on the host, the dropped publications, the size of
  the journal, the warnings of the start), one per interval, never for the supervisor's alert of
  the [cost of the local tests](#cost-of-the-local-tests): the alert stays on the issue as
  before; and, with the backend `mailbox` only, the reminders of the [waits of the
  operator](#the-waits-of-the-operator) beyond their thresholds and the [notices of the
  quota](#the-notices-of-the-quota).
- **A service down.** A dead process cannot warn: the units of the service
  (`ops/host/devloop.service`, `ops/host/devloop@.service`) have an
  `OnFailure=devloop-failed@<project>.service`, which runs `devloop notify --service-failed
  <project>` through the devloop command of the host (`_default` for an installation without
  `PROJECT`). With `Restart=on-failure` systemd puts the
  service in the failed state only when it stops restarting it: the exit code 4 of a stopped
  loop, or the limit of its restarts. A start refused at each restart is told by devloop itself,
  above. The stop of the loop and the failed state that follows it are the same episode, the
  execution of `devloop run` (#1175): one urgent notice, `run-stopped:-:<episode>`, and the
  failed state on its own (`service-failed:-:<episode>`) only when the notice of the stop did
  not go or the execution ended otherwise ([reference](reference.md#notify)).
- **The roles.** Supervisor and coordinator send a notice for what the first table sends to
  Telegram with `sudo -u <devloop user> <launcher> notify --key <role>:<topic> "<message>"`: one
  bot, whose token only devloop's user reads, and the interval and the deduplication of devloop
  (choice N2 (a) of the operator, #593); their sudoers allow `notify` and its arguments.
- **The watchdog of the roles.** With the supervisor stopped, or at rest with an anomaly, the
  watchdog writes its notice to the operator in `to-operator/` of the mailbox and in its journal,
  once per change of state (#744); since #967 it watches the supervisor alone, the coordinator
  being retired. It has no key nor token: a unit of root started after each of
  its checks, `devloop-role-watchdog-notify@<project>`, passes the notice to `devloop notify`
  through the devloop command of the host, with a key of its own
  (`roles-stopped:<project>:<since>`), so that the notice comes again at each interval while the
  supervisor stays stopped. Without `[notify]` that unit writes in its journal that the notice
  is only in `to-operator/` and in the journal of the watchdog
  ([ops/README.md](../../ops/README.md#10-coordinatore-facoltativo), "Watchdog dei ruoli").
  With the [mailbox channel](#the-mailbox-channel) the notice reaches `to-operator/` once,
  through `devloop notify`, with the direct write of the watchdog as its fallback.

To set the channel up, on the host, with the loop stopped
(`ops/host/migrate.md`, "Avvisi all'operatore (#593)"):

1. **The bot.** In Telegram, write to `@BotFather`, send `/newbot` and choose its name and
   username: BotFather answers with the token of the bot. It is a secret: never in the overlay,
   in an issue, in a log or in a chat other than the one with BotFather.
2. **The `chat_id`.** Send any message to the new bot from the operator's account, then read
   `https://api.telegram.org/bot<TOKEN>/getUpdates` once, by hand, from the operator's machine:
   the `chat_id` is `message.chat.id` of that message. devloop never calls `getUpdates`.
3. **The token.** Write it alone in a file of the key_dir of devloop's user (`$DEVLOOP_KEY_DIR`),
   owned by that user, mode 600: `devloop notify` refuses a file that is a link, of another
   user or readable by others, and `ops/host/check-host.sh` checks it when the overlay has
   `[notify]`.
4. **The overlay.** `[notify]` with `backend = "telegram"`, `chat_id` and `token_file`, and
   `operator_mentions`.
5. **The check.** `devloop notify --test` sends a test notice whatever the interval, and exits
   with 1 when it is not sent or there is no channel.

### The mailbox channel

With `[notify] backend = "mailbox"` (#1050, [decision of the
operator](https://github.com/brushtyler/devloop/issues/1048#issuecomment-7627640636)) the
notices of `devloop notify` go to `to-operator/` of the mailbox of the project, which the
operator, and the reader user of `[mailbox] operator_reader`, read on the host, instead of
Telegram. The key and the rule of `interval` stay as above: the same notice comes again at
each interval while its condition lasts. `operator_mentions` stays as it is, and Telegram stays
possible, but it is not the channel of these notices.

- **The access** ([decision of the
  operator](https://github.com/brushtyler/devloop/issues/1048#issuecomment-7630192248), point 1).
  devloop's user sends with the script of the mailbox, `ops/host/mailbox.sh send --to operator`
  of the root copy of `ops/` of the supervisor (`[notify] mailbox`), and with nothing else. Its
  only permission is one rule of sudo of `ops/host/sudoers-supervisor`, which
  `setup-supervisor.sh` installs and `check-host.sh` checks: that exact command, as root, with
  the text on stdin. The script, which recognizes devloop's user behind sudo, admits it for that
  command alone, and refuses it `--file`, `list`, `show`, `done`, `read`, `prune` and every other
  box; run without sudo, it refuses it everything. devloop's user has no permission on the
  mailbox, no ACL on `to-operator/`, and the message is root's: it never reads, rewrites, moves
  nor removes a message, its own included. devloop runs the script only when the copy, its
  `host/`, `lib.sh` and `params.env` are root's, not links and not writable by others.
- **The contract of the message.** Each notice is a versioned envelope, then its text (the
  [reference](reference.md#notify) has the format): the event (activation, resolution or
  reopening), the class (urgent or ordinary), the project and the condition (the key of the
  notice), the issue or PR, the episode, what is stopped and since when, the action that unblocks
  it and who can take it, whether it unblocks by itself and when. The identity of a notice is
  project, condition, issue or PR and episode: activation, resolution and reopening are distinct
  events, each deduplicated on its own, and the age of the condition alone never changes the
  identity. The free messages of the existing callers keep their text, with the condition of
  their key, the class ordinary but for the failures already recognized as urgent (the loop
  stopped or not started, a service or the sentinel failed, the supervisor stopped, the
  maintenance expired, the rest of the roles not readable), and each metadatum they do not have
  written `not available`. No detail of the host beyond those the mailbox already admits, and
  never a secret: the script refuses a text with a key or a token.
- **The callers.** All the callers of `devloop notify` go through the channel: devloop itself,
  the roles, the `OnFailure=` unit of the service, the alarm of the maintenance and the watchdog
  of the roles. The watchdog does not read the overlay: it learns the backend from the file
  `events/notify` that `devloop run` writes at its start, and with `mailbox` it leaves its notice
  to `devloop notify`, for a single delivery. When `devloop notify` does not deliver it (a failed
  send, or no channel any more), or the overlay no longer says `mailbox` (another backend, or a
  file that does not parse), the devloop command of the host runs the direct write of the
  watchdog, as the watchdog, once per notice. With Telegram, or without `[notify]`, the watchdog
  writes the notice itself, as before.
- **The key shared with the supervisor** (#1120). A message of the supervisor about a block that
  devloop also tells (an escalation to the operator, a step on the host that holds the auto-pin,
  the stopped queue, the cap of its authorizations, the blocked backlog) goes with `devloop
  notify --condition`: devloop sends it with the envelope and the key of the open episode of
  that block in its own state, so that the control plane groups it with devloop's notice in one
  item; the episode is the start of the block, never the time of the message, and a reopening
  keeps its own key and event. Without an open episode or without the mailbox nothing is sent,
  and the supervisor writes its free message in `to-operator/` as before
  ([reference](reference.md#notify)).

The channel is set up on the host, with the loop stopped (`ops/host/migrate.md`, "Gli avvisi
nella casella con devloop notify (#1050)"): the root copies and the rule of sudo first, then, on the
word of the operator, the table `[notify]` with `backend = "mailbox"` and `mailbox` (no
`chat_id` nor `token_file`), and `devloop notify --test` as devloop's user.

### The notices of the queue

The dispatcher tells the operator four conditions of the queue by itself (#1051, #1127, #1156, [decision of
the operator](https://github.com/brushtyler/devloop/issues/1048#issuecomment-7627640636)), in
the mailbox only (`[notify] backend = "mailbox"`), with the contract of the message of the
[mailbox channel](#the-mailbox-channel); the first three of the class ordinary, the saturation of
the queue urgent, without mentions nor external channels: with `telegram` each event is a line
in the log of the loop alone, and without `[notify]` too.

| Condition | When | Threshold (overlay, `[notify]`) | Unblocks by itself |
|---|---|---|---|
| **The stopped queue** (`queue-stopped`) | ready issues that nothing blocks (admitted; without `blocked_labels`, `agent:needs-operator`, `agent:needs-supervisor` or `agent:working`, an open prerequisite, a dependency cycle or a merged PR) and no turn nor PR in progress (no action planned or running, no issue being worked on, no open PR) | **2 hours**, `queue_stopped_minutes` (default `120`) | not known: the notice names the ready issues and asks to find the cause (`devloop status`, the log of the loop) |
| **The cap of the authorizations of the supervisor** (`authorization-cap`) | an issue the supervisor opened and authorized refused because its authorizations of the UTC day reached `[delegations] max_authorizations_per_day` ([above](#authorization-by-the-supervisor)) | **once per UTC day** and project, `authorization_cap_notices_per_day` (default `1`), however many issues are refused | yes, at midnight UTC; before it, `agent:ready` of a trusted user on the refused issue, or the operator raises the cap |
| **The blocked backlog** (`queue-blocked`, #1127) | no turn in progress (no action planned or running, no issue being worked on but the implementations that wait, no PR but those on hold) and no ready issue that may start, while admitted work waits blocked: ready issues held by a label, an open prerequisite, a dependency cycle or a merged PR; implementations in `agent:working` that wait for their prerequisites or for the base branch, or that a label holds; issues in `agent:needs-operator` or `agent:needs-supervisor`; PRs in `agent:needs-operator`, `agent:needs-supervisor` or `agent:merge-hold`, or ready for a merge devloop does not do. Not an empty queue, not the pause of the operator nor the maintenance of the host | **2 hours**, the same `queue_stopped_minutes` (the default accepted on #1127); **at most once per UTC day for the same block** | not known: the notice names the blocked work, each item with its reason, for the supervisor to split out the independent work or unblock it |
| **The saturation of the queue** (`queue-saturated`, #1156), **urgent** | admitted work that would start or move on without a common block is impeded by it: ready issues that `max_parked_prs` does not let start (a `priority:high` issue, which starts past it, is not impeded), or that `max_open_prs` does not let start while PRs that do not move on (in `agent:needs-supervisor`, or waiting on a CI cause) hold its slots (a PR in full hold, `agent:merge-hold`, holds none, #1166); and PRs that wait on the same CI cause of their `ci_infrastructure` escalation, such as the artifact quota of #1146, or whose CI only waits in the queue of GitHub Actions, no check of it running. A PR whose CI runs, or whose escalation resumes because its CI runs again, is neither impeded nor movement; a single PR that waits, alone, is its own escalation, but a block begun with more lasts while one stays. Not the pause of the operator nor the maintenance of the host | **2 hours**, the same `queue_stopped_minutes`; **at most once per UTC day for the same cause** | not known: the notice gives the start, the work impeded, the cause (verified, or to verify), the first next authorized action and who takes it, and when it ends |

- **Episodes.** A condition is told once per episode: the activation, then nothing while the
  state does not change (its age alone never repeats the notice), then the **resolution**, a
  distinct event, once the queue moves again (a turn or a PR in progress, or no ready issue
  left; for the blocked backlog, a turn or a PR in progress, a ready issue that may start, no
  blocked work left, or the pause or the maintenance) or, for the cap, once the UTC day ends or
  the authorizations of the day are below the cap in force. A new episode on the UTC day the
  previous one began is a **reopening**.
- **The stopped queue and the blocked backlog** count from the first tick that sees them, in
  ticks not farther apart than the threshold or than twice the wait of the loop
  (`--idle-timeout`, 15 minutes by default), whichever is longer: the normal wait between two
  ticks never starts the count again, however short the threshold, while after a longer stop
  of the loop (a pause, a maintenance, a restart) the count starts again.
- **The daily limit of the cap** holds for the activations and the reopenings; the resolution
  is always sent, outside the limit. A reopening whose notice the limit suppresses is still a
  new episode, with a line in the log. The next UTC day the block, if it comes again, is told
  again.
- **The daily limit of the blocked backlog** holds for the same block, the same work with the
  same reasons: its reopening on the UTC day it was told is a new episode, with a line in the
  log alone, and so is the resolution of that episode. A block with other work or other reasons
  is told when it opens a new episode. **A change of the blocked work while its episode is
  open** (#1209), such as an escalation removed with the rest still blocked and no turn
  started in between, is the same stop: the episode stays, with its key and its start, and
  neither its resolution nor a new notice goes; the work blocked now is updated in
  `queue-notices.json` (`items`) and in a line of the log of the loop. Only an episode not told
  yet, whose block the daily limit held back, is told then, once, if its new block was not told
  that UTC day. The resolution goes when the condition really ends, and a stop after it is a new
  episode, told within the same daily limit. The blocked backlog never changes labels,
  priorities, decisions nor the admission:
  the escalated issues are read from GitHub (`agent:needs-operator`, `agent:needs-supervisor`)
  only at the ticks when nothing else moves. A ready issue that may start stays the stopped
  queue, as before; one that a capacity limit does not let start is no movement (#1156).
- **The saturation of the queue** (the decision of the supervisor on #1156, on the request of
  the operator) is a block per project and **cause**: `max-parked-prs`, `max-open-prs`, or the CI
  cause of the escalations, `ci-artifact-quota` and `ci-infrastructure` verified, `ci-unverified`
  (a log missing, #1055) kept apart as a cause to verify, and `ci-queued`, a CI of the head whose
  checks only wait in the queue of GitHub Actions (`queued`, `waiting`, `requested`; none
  `in_progress`, nor a commit status `pending`, which may be running), read from the checks of
  the head. A PR whose `ci_infrastructure` escalation resumes because its CI runs again (the
  `ci-resume` of #879) no longer counts on its cause. The ready issues a limit holds count
  under the CI cause when every PR that holds the limit waits on that same cause, else under
  the limit. A block begins with a ready issue impeded, or with at least two PRs on the cause;
  once begun, before its notice or after, it lasts while any work stays impeded by the same
  cause, a single PR too. Each cause has its own episode, `queue-saturated:-:<cause>.<since>`:
  while work stays impeded by it the work may change (a PR merged, an issue started, another
  ready), and the episode and its start stay the same: a single start or restart is no end. It ends, with its
  resolution, when no work is impeded by it any more, when the limit no longer stops it, or with
  the pause or the maintenance. A cause told, or open, on a UTC day is not told again that day:
  its reopening is a new episode with a line in the log alone, and an episode open at midnight
  is not repeated. A block the saturation tells is not told as the blocked backlog too. The
  activation and the resolution told are also lines of the [stream of the
  events](reference.md#the-stream-of-the-events), with the same key and the next action, which
  wake the supervisor; a line that cannot be written stays in the state, with those after it,
  and is written again at the next ticks in its order, without a second notice in the mailbox.
  devloop changes no limit, review, CI, label nor decision: the independent
  work and the remedy of the cause enter the queue by the policy in force (a `priority:high`
  issue starts past `max_parked_prs`, #274).
- **The temporary raise of a saturated limit** (#1180). The action of a block of
  `max-parked-prs` or `max-open-prs`, after the remedies of the PRs that hold the slots (merge,
  close, answer the escalations), names the raise of that limit alone: the slots of the parked
  PRs and those of the PRs in progress are two limits, each told with its own key. With the
  [delegation](#temporary-capacity-limits) usable (`[delegations] capacity` on, with
  `[report] issue`, merge mode `"auto"`, the least value that lets the work start within the
  cap of the delegation, and the grants of the UTC day in the turn journal below
  `max_grants_per_day`) it is `/devloop capacity <key> <value> <duration> <reason>` on the
  issue of the summary, with the values allowed, the longest duration and the grants of the
  day, by the supervisor or a trusted user; otherwise, with why the delegation does not apply
  (off, the merge mode, the limit already at the cap of the delegation, the daily cap reached,
  a journal that cannot be read), the hot change of the key in the overlay reserved to the
  operator ([Changes while the loop runs](#changes-while-the-loop-runs)), to the least value
  that lets the work start, with the previous value back at a time fixed in advance, since the
  overlay has no expiry of its own. A grant of the same key still in force prevails over the
  overlay whatever its value, so the notice names it with its end: the command replaces it,
  while the change of the overlay applies only at the end of the grant, or once the operator
  turns `[delegations] capacity` off, which revokes the grants of every key. The action also
  says whether the raise alone ends the
  block: not while the slots of `max_open_prs` are full too, for `max_parked_prs`, nor while
  another cause saturates the queue (a CI cause names no raise). It is only a text: the
  grant follows the conditions of the delegation, verified when the command is answered, and
  the notice is told once per episode as above, also when the grants of the day change.
- **The state** is `queue-notices.json` in the state_dir, so that a restart of the dispatcher
  neither repeats nor forgets an episode, nor tells the same block twice in a day. The two
  thresholds are read again by `devloop run`
  before each tick ([reference](reference.md#notify)).

### The waits of the operator

Two conditions in which devloop waits for the operator are told in the mailbox, `[notify]` with
`backend = "mailbox"` (#1052, [decision of the
operator](https://github.com/brushtyler/devloop/issues/1048#issuecomment-7627640636)), with the
contract of the message above, class ordinary, no mention and no external channel: with the
backend `telegram` a reminder is only a line in the log, as without `[notify]`.

| Condition | Threshold (overlay) | The wait runs from | It ends when |
|---|---|---|---|
| `operator-escalation`: an issue or a devloop PR in `agent:needs-operator` (under both its names) | `[notify] escalation_hours`, 12 hours | the latest `labeled` event of the label | the label is removed, or the issue or the PR closes |
| `host-step-pending`: a step on the host that holds the auto-pin, its merge confirmed | `[notify] host_step_hours`, 24 hours | the `at` of the hold | the hold is released (a pin by hand, `devloop pin`) |

- **Only the holds of the auto-pin.** The second condition reads the persistent holds of
  `pin-held.json` with `[pin] auto` on, and only those whose merge is confirmed: the hold records
  the merge commit read on GitHub once the PR is merged, or the PR was found merged on the base
  branch. A hold is written before the merge: until the merge is confirmed (a devloop stopped
  before it leaves the PR open), or while its outcome is unknown, it waits. The wait runs all
  the same from the `at` of the hold. A step on the host declared with the auto-pin off
  holds nothing, and has no reminder ([decision of the
  operator](https://github.com/brushtyler/devloop/issues/1048#issuecomment-7630192248)).
- **Episodes.** Each occurrence of a condition on an issue or a PR is an episode, whose identity
  is the time it began (the `episode` of the envelope). Below the threshold nothing is sent; past
  it one activation, with what waits and since when, the action that unblocks it and who can
  take it (the operator), and the issue or the PR; the age that grows alone never sends it
  again. The end of an episode that was notified sends one resolution, a distinct event; an
  episode that ends below the threshold sends nothing, unless the supervisor told it under its
  key (#1120, `devloop notify --condition`): then its end sends the resolution, and the next
  episode on the same issue or PR is a reopening, while the reminder keeps its threshold. A
  new episode on the same issue or PR,
  after a resolution, is a reopening, sent past the threshold as an activation. An escalation
  whose label is removed and added again between two ticks, or while devloop is stopped, is a
  new episode too: devloop reads the label events again for the issues and the PRs that GitHub
  reports updated since its previous read.
- **Delivery.** An event counts as delivered once sent in the mailbox, or as a line of the log
  without it; a failed send is tried again at the next ticks, once per `interval`. The episodes are
  in `operator-waits.json` of the state_dir, so that a restart does not send them again. A list
  of GitHub or a file of the holds that cannot be read leaves its condition as it was: a failed
  read is never taken for the end of a wait.

### The notices of the quota

The [alerts of the quota](reference.md#alerts-of-the-quota) of #1093, near the limit
(`quota_week`, `quota_short`), exhausted (`quota_exhausted`) or not read (`quota_stale`), go to
the supervisor on `[run].alert_issue`; a group without quota can stop that supervisor too. So
the dispatcher also tells them to the control plane in the mailbox (#1097, ADR 0010, section
4.5), with the contract of the [mailbox channel](#the-mailbox-channel): from the loop itself, so
with the supervisor stopped and without `[run].alert_issue`, class ordinary, no mention and no
external channel; with the backend `telegram` each event is a line in the log alone, as without
`[notify]`.

- **Episodes.** Each kind and group that #1093 alerts opens an episode, told with its
  activation (a reopening after a resolution of the same kind and group); while its cause
  lasts, it is told again at each re-arm of #1093 (once per `[quota] window_hours`), under the
  same key. The thresholds and the re-arm are those of #1093, nothing of its own.
- **The end, when ascertained.** An episode ends with one resolution only when a reading of the
  group, taken after the episode began and not older than `max_age_hours`, shows the cause over:
  the use of the window within its threshold, or simply a recent reading for `quota_stale`; for
  `quota_exhausted`, no window exhausted and each window the episode saw exhausted (without any,
  both `five_hour` and `seven_day`) present with an explicit status of available quota. The
  memory of a group without quota that expires lets a turn try again, but proves nothing; a
  reading grown old, a window whose reset passed without a new reading, or a partial reading (the
  window exhausted missing, or with a use or a reset alone) prove nothing either: the episode
  stays open, without notices. An episode whose activation was never delivered ends without a
  resolution.
- **What it says.** The condition is the kind, the episode the group and the time the episode
  began, and the last line of the envelope, `correlation: quota/<group>`, is the same in every
  project for the same group, so that the control plane correlates the episodes of one quota
  across projects. The text has the group, the window, the use, the status, the time of the
  reading and the reset where available, and the agents of the project in the group; what is
  stopped (the turns of the group, when exhausted), the action (change the models of the agents
  of the group, or wait for the reset), who can take it, and whether it ends by itself (the reset
  of the window, or the end of the memory). A `quota_stale` (#1248) says instead that the
  current quota of the group is unknown and needs a new valid reading, from an ordinary turn of
  the group or from a reader already configured for it, since the reset of a window gives none;
  when the recent turns of the group gave no reading (one after the latest reading, or no
  reading at all), the action is the check of the telemetry of the quota already provided for.
  The turns of the group still run. Nothing of the account: the readings keep only
  percentages, statuses and times. A `quota_stale` of a group of agy whose offline reader failed
  after its latest valid reading (#1239) also says the category, the time and the attempts of
  the failure, and takes its follow-up as the action: a format not recognised is a fix of the
  parser, by the supervisor; a result absent, an input of agy or a `state_dir` not writable are
  the operator's (the login, the session, the timer). Each further failure updates the same
  episode, with no notice of its own, and the first valid reading ends it.
- **Delivery.** An event counts as delivered once sent in the mailbox, or as a line of the log
  without it, and stays due until that is recorded, after the send: a failed send, one that the
  interval of its key holds back, or one that a stop of the dispatcher interrupts before its
  record is tried again at the next ticks, never lost. The mailbox gives no receipt, so the
  delivery is at least once: every copy of an event carries the same line `delivery` of the
  envelope (`<key>@<event>.<n>`, `n` the number of the re-arm), distinct for each re-arm, and
  the control plane keeps one copy. A record that fails after the send is written again by the
  same dispatcher without another send; only a stop between the send and its record tells the
  event again. An episode whose activation may have gone (marked before the send) ends with its
  resolution, also when the attempts after it fail or are held back. The episodes are in `quota-alerts.json` of the
  state_dir, beside the alerts of #1093, so that a restart forgets none, and repeats only the
  event of a stop between its send and its record, with the same `delivery`. A
  notice stops nothing: the turns that can still run go on, as with the alerts.

### Vulnerabilities: private advisories

A vulnerability of devloop not yet fixed follows [SECURITY.md](../../SECURITY.md):

- it **never goes in a public issue**, nor in a pull request, a comment, a review, the journal
  of the project or a notice on Telegram, not even as an indirect reference; on the host, the
  roles tell each other in the mailbox;
- it goes in a **private advisory** of GitHub, which **only the operator creates** (choice N1
  (a) of the operator, #593): the coordinator prepares its text on the host, in a file of its
  own or in the mailbox, never on GitHub, and tells the operator that a text is ready, without
  the details;
- **the fix** is made in the temporary private fork of the advisory, outside devloop, which
  works on public pull requests. Alternatively, with a public pull request that says the
  minimum, accepting that the fix itself reveals the problem: the choice is the operator's, case
  by case;
- after the fix, the operator publishes the advisory.

There is no ping on Telegram for an advisory (choice N3): the notification of GitHub reaches the
phone. The operator turns private vulnerability reporting on in the settings of the repository,
and checks that the notification of a new advisory really reaches the phone; otherwise a ping on
Telegram is added.

### Host details out of the public texts

The rule of [AGENTS.md](../../AGENTS.md#dettagli-dellhost-nei-testi-pubblici) (#583) holds, and
`devloop notify` completes it: in `ops/` and in the issues the details of the host stay **only
as generic procedures**, with the names of the parameters; the real values (paths, users,
effective configuration) and the incidents go on the private channel, Telegram, or in the files
on the host. Telegram takes the details of the host, never a secret nor a vulnerability.

## Usage

```bash
# Run directly, devloop needs the project file and the overlay of the state_dir, before the
# command (the launcher, scripts/devloop-pinned, passes them itself):
devloop="python3 -m devloop --project-config .devloop/project.toml --local-config .devloop/config.local.toml"
$devloop setup            # create the agent:* labels, the priority:* labels, the review level labels (reviews:0 only when level 0 is on) and the impl:<kind> and rev:<kind> labels of the admitted agents (see Choose who works on an issue or a PR)
$devloop status           # running action, devloop PRs (with rounds counted on max_review_rounds, merge state and conflicts), ready issues in start order with their priority, planned actions; with [budget] on, the budget of the stories in progress; a pinned copy behind origin/main in the files of the installation; the operator's direction in force; the channel of the notices and operator_mentions; the label tracking:attiva of the tracking issues in use (see Tracking issues in use); an agent that does not admit test_cmd or prompts.module_test_cmd (reference, "Test commands of the agents"); the missing labels of the admitted agents and the open issues and PRs whose choice names an agent no longer configured (reference, "The labels of the agents")
$devloop status --json    # the same reading as one JSON object of schema v1 on stdout, the diagnostics on stderr, for the control plane; with the pin, the models and quota groups unavailable, the temporary measures with the raised caps, the budget, the runtime defaults, the choices of the agents, the direction, the channel of the notices, the label of the tracking issues, the test commands the agents admit, the transition of the operator label and the open integrity findings of each PR too: every section of the text has its field (reference, "devloop status --json")
$devloop apps             # check the GitHub App of each actor, on the project's repo and with its key_dir
$devloop tick --dry-run   # print the ready issues in start order and the plan, change nothing (no lock: it runs beside a dispatcher)
$devloop tick             # run one round
$devloop run --idle-timeout 900  # tick continuously (see Continuous loop)
$devloop cleanup          # remove worktrees, report failures and retained evidence
$devloop gc               # clean up state_dir now: old pinned copies, worktrees of closed issues and PRs, old logs (see Cleanup of the state directory)
$devloop follow issue-52  # follow live the implementer of issue #52 (pr-<N>: reviewer or fixer)
$devloop watch --timeout 3600  # wait for the next change on GitHub, for the supervising agent
$devloop pin origin/main  # pin a commit of origin, after its smoke test (see Run from a pinned installation)
$devloop report --day 2026-11-16  # print the summary of a UTC day from devloop's records (default: today; --publish: on [report] issue, see Daily summary)
$devloop direction        # print the operator's direction in force, from [direction] issue (see Project direction)
$devloop fallback reset agy-reviewer  # forget the models agy-reviewer remembers unavailable and the quota groups of its chain (or --group <name> for one quota group; see Memory of unavailable models)
$devloop token claude -- gh pr comment 70 --body-file reply.md  # run a command as an agent's app of the project (see GitHub identities; scripts/agent-token.py calls it)
$devloop clone /path/of/the/clone  # the first clone of the managed repository, private too, with a token of the dispatcher's app limited to contents=read; it reads only repo and [apps] of the overlay (reference, "Clone and fetch of the managed repository")
$devloop fetch --check    # reach the base branch of the managed repository with the dispatcher's token, writing nothing; without --check, its fetch as the loop makes it (reference, "Clone and fetch of the managed repository")
$devloop notify --key host:disk "disk almost full"  # a notice to the operator on [notify], once per key and interval (see Notices to the operator); --test to check the channel
```

Run it from any checkout of this repository. Worktrees, agent prompts and logs, and the lock that
prevents two dispatchers from running at once live under `state_dir` (default `.devloop`)
in the main checkout. Run `cleanup` and `gc` as the owner of `state_dir/worktrees/`. Both
refuse another effective UID before modifying state. `cleanup` reports failed removals and `.kept-*`
directories and exits non-zero while either remains. It sets directories it moves aside to
mode `0700`. The operator inspects and removes them by hand. During a step, a removal failure
logs an alert and the step keeps its outcome.

Devloop logs an `ALERT:` when it collects CLI configuration as evidence. Git can write a
reserved path during a sync conflict. In a project that tracks reserved paths, the first seal
of a worktree created before the pin can also report entries from the original checkout that
remain after Git applies the sparse patterns.

`tick --dry-run` writes nothing and does not take that lock, so the
[smoke test of a pin](#pin) runs it while `run` is active. Like `status`, it reads the
[turn journal](protocol.md#turn-journal) without writing it: the running dispatcher alone does.
For the same reason they never use the [publication outbox](protocol.md#publication-outbox).
Not even its git commands write to the repository: it does not fetch, so it plans from the remote branches as last fetched (a
branch never fetched leaves its merge mode not computable), and the objects that `git
merge-tree` writes go to a temporary directory. In daily use run it from the pinned copy, through
`scripts/devloop-pinned` ([Run from a pinned installation](#run-from-a-pinned-installation)),
which also passes the [project file](reference.md#project-file) of the `state_dir`: since
ADR 0006, R3 `devloop/config.toml` has no `test_cmd`, so run directly devloop needs
`--project-config <state_dir>/project.toml`, before the command, as in the block above (from the
main checkout).
`--local-config <file>`, before the command, applies a local overlay to the configuration
([Local config as an overlay](#local-config-as-an-overlay)); the launcher passes
`<state_dir>/config.local.toml` when it exists, and so does the block above. `state_dir` does not grow without
limits: see [Cleanup of the state directory](#cleanup-of-the-state-directory).

### Cleanup of the state directory

Every pin adds a copy `pinned-<sha12>`, every turn adds its prompt and its log to `logs/`, and
the worktrees of finished work stay in `worktrees/`. devloop cleans `state_dir` up (#380) as
`[gc]` sets ([Configuration](reference.md#configuration)). The cleanup runs at a tick, before
planning, when no action is running (in the [continuous mode](#continuous-mode) only at a tick
with none running), at most every `interval_minutes` (default 60; 0: at every such tick; the
time of the last one is in `state_dir/gc-state.json`), and at once with `devloop gc`, which
holds the dispatcher lock like a tick. `devloop gc` refuses an effective UID other than the
owner of `state_dir/worktrees/`. `tick --dry-run` never cleans up. Each removal is a line
of the log that starts with `gc:`; a cleanup that fails is logged and never stops the tick.

- **Pinned copies** (`pins`, on by default). After a successful pin, by hand or
  [after a merge](#pin-after-a-merge), and at each cleanup, `current` and the `keep_pins`
  (default 5) other copies pinned most recently stay; the other `pinned-<sha12>` are removed.
  The order is the time of the last successful pin of each copy, a reused copy (a rollback)
  included, recorded in `state_dir/pin-times.json`; a copy pinned before that record existed
  counts with the time its directory was last modified. A copy is never removed while a process
  uses it: the copy the dispatcher runs from, or one named by the `PYTHONPATH`, the command line
  or the working directory of a process of the same user (read in `/proc`). Where `/proc` cannot
  be read, or a live process of the same user cannot be inspected (one that is not dumpable, as
  `ssh-agent`, hides its environment and its working directory), or `/proc` is mounted with
  `hidepid` other than `0`/`off` (as in a unit of the turns, `[agent_user] turn_helper`, [ADR
  0011](../adr/0011-turni-in-unita-systemd-temporanee.md), with
  `ProtectProc=invisible`, where such a process has no entry at all) or its mount options cannot
  be read in `/proc/self/mountinfo`, no copy is removed: it cannot be told which copies are
  unused. Such a copy stays, and a later cleanup tries again. The rejected
  copies (`rejected-<sha12>`) are never touched. A pin that runs meanwhile leaves the copies to a
  later cleanup.
- **Worktrees** (`worktrees`, on by default). The worktrees of a closed issue (`issue-<n>` and
  its `issue-<n>-…` copies) and of a closed or merged PR (`pr-<n>`, `pr-<n>-review`, …) are
  removed, their state read fresh from GitHub. Never one of an issue or PR with a turn still
  open in the ledger (`state_dir/ledger-open-turns.json`), nor one whose state cannot be read;
  when the ledger cannot be read, no worktree is removed. A worktree with another name is left
  to `devloop cleanup`. Without an agent user, devloop grants itself owner permissions on its
  own read-only, unreadable and unsearchable directories as needed for removal, never on files.
  Before changing a mode, it uses `lstat` to check that the entry itself is a directory, which
  excludes symbolic links. Only a process with the dispatcher's UID could replace the entry
  between the check and the mode change. Processes with that UID already share the same filesystem
  privileges. See [Agent user](reference.md#agent-user) for how removal handles the directory
  that holds the worktree and filesystems without directory entry types.
- **Logs** (`logs`, off by default: turn it on in the
  [local overlay](#local-config-as-an-overlay)). The files directly in `state_dir/logs` not
  modified for `log_days` days (default 14) are removed, except every file of an open issue or
  PR in `agent:needs-operator` or `agent:needs-supervisor`: its evidence (`timeout-…` and
  `conclave-…` files) and the logs of its turns, which the escalation cites. Nor every file of
  an issue or PR with a turn still open in the ledger, nor an evidence whose name has no issue
  or PR. The state and the labels of each issue or PR are read fresh, one at a time, not from a
  list of the escalations that a limit of GitHub could cut short. When an issue or PR cannot be
  read its files stay, and when the ledger cannot be read every file of an issue or PR stays.
  `gc` leaves `<state_dir>/logs/cli-config/` in place until the operator removes that evidence.

```toml
# .devloop/config.local.toml
[gc]
logs = true
log_days = 30
keep_pins = 3
```

### From `agent:needs-human` to `agent:needs-operator`

Before #248 the label `agent:needs-operator` was called `agent:needs-human`, and the reviewers'
verdict `needs_operator` was `needs_human`. The configuration has no alias: `[labels]` is not
configurable, only the default name changed.

- **`devloop setup` renames the label** when the repository has `agent:needs-human` and not
  `agent:needs-operator`: it edits the label's name (with its new colour and description,
  "devloop: serve una decisione dell'operatore"), so the issues and PRs that have it keep it,
  and logs `labels: renamed …`. When **both** labels exist it renames nothing and touches
  neither: it logs a warning, and `devloop status` shows the same warning while both exist. Move
  the issues and PRs of the old label to the new one, then delete the old one.
- **The first tick of each process does the same**, before planning, in `devloop tick` and in
  `devloop run` (also in its continuous mode), so that the label the dispatcher adds exists
  even if nobody ran `setup` after the update: it renames the old label, or logs the warning
  when both exist. `devloop tick --dry-run` only logs `[dry-run] labels: would rename …`. A
  read or a rename that fails is logged and tried again at the next tick; meanwhile the old
  label keeps blocking as the new one.
- **Until the rename**, and while both exist, `agent:needs-human` blocks exactly as
  `agent:needs-operator` wherever that label blocks or authorizes: planning, merge, promotion,
  readiness check, the supervisor's commands. The tick does not stop. Who added the label counts
  under both names (the events recorded before the rename keep the old name), and the
  dispatcher removes only the label it added itself, under whichever name it has.
- **Records already published** are read as before: a review marker with the verdict
  `needs_human` counts as `needs_operator`.

### Watching a tick

While a tick runs an action it records it in `state_dir/activity.json`: the action, the issue or
PR, the agent and the path of its prompt once an agent turn starts, the model when the turn runs
on a [fallback model](reference.md#fallback-models), the start time and the dispatcher's process id. The
record is removed when the action ends, also when it fails. While several
[parallel actions](reference.md#parallel-actions) run, the file holds `{"actions": [...]}`, one record per
action, and `devloop status` shows one line for each; a reviewer running alongside another one
in the same action leaves the action's record as it is. `devloop status` shows it first, with
how long it has been running and, for a fallback, `on fallback model <model>`. If no dispatcher holds the
lock, or the recorded process is gone, the action is reported as `interrupted`: the tick was
killed before it could clean up, and the next tick overwrites the record when it starts an action.
While a restart from a new pinned copy waits for the running actions
([Pin after a merge](#pin-after-a-merge)), `state_dir/restart.json` records it, and
`devloop status` shows `restart to <sha12> pending since <time> (<N> running): no new implement
until the restart` as long as its dispatcher holds the lock.

devloop writes an agent's log only when its turn ends. To follow the agent while it works,
`devloop follow issue-<N>` (implementer) or `devloop follow pr-<N>` (reviewer or fixer) prints
the messages and tool calls of the newest Claude (`~/.claude/projects`) or Codex
(`~/.codex/sessions`) session transcript whose working directory is that worktree, then keeps
following it, and switches to a newer transcript of the same worktree when one appears, for
example the next attempt of a turn. The reviewer works in a disposable copy of the PR worktree,
`pr-<N>-review` (`pr-<N>-review-<reviewer>` for each reviewer of a level-2 round running in
parallel), so `devloop follow pr-<N>` looks at all of them and follows the newest session: the
reviewer's while a review runs, the fixer's while a fix runs. It reads local files only and needs no GitHub access. Ctrl-C
stops it. Antigravity sessions are not supported. For this reason devloop runs `codex exec`
without `--ephemeral` (and with `--json`, for the [telemetry](protocol.md#evidence-and-telemetry)): Codex saves the session of every turn in `~/.codex/sessions`, and these
transcripts stay there after the turn; devloop also reads Codex quota windows from `--json`
stdout or, when absent there, in read-only mode from the session attributed to that turn (#1092,
[Codex quota readings](reference.md#codex-quota-readings)), updating `<state_dir>/quota-state.json`.
Claude turns run with `--output-format stream-json
--verbose` (#1091, [Claude Code quota readings](reference.md#claude-code-quota-readings)), which
keeps the session transcripts in `~/.claude/projects` unchanged for `devloop follow` and stores
the latest quota reading per group in `<state_dir>/quota-state.json`.

### Waking the supervising agent

devloop works in ticks that someone starts, by hand or with the
[continuous loop](#continuous-loop). The agent that supervises it (Claude Code, Codex or
Antigravity) needs to know when something changed on GitHub. `devloop watch` (#173) reads the
repository every `--interval` seconds (default 60) and prints one line per change:

```text
HH:MM <type> #N <detail>
```

On a host installed with `ops/` the wake-up of the supervisor (`ops/host/role-wait.sh`, which
serves the supervisor only since #991: the coordinator is retired) no longer runs `devloop watch`
(#683): the [continuous loop](#continuous-loop) reads GitHub once for everyone and writes the same
lines to the [stream of the events](reference.md#the-stream-of-the-events) of the `state_dir`,
which the wake-up reads as the supervisor, with a cursor of its own. `devloop watch` stays on GitHub, with its
options and its state file, for an interactive session or an agent outside the host.

The time is UTC. A line carries no secret and no local path, and is a single line: titles and
comment text are cut short and control characters removed. What it reports:

| Change | Line |
|---|---|
| Issue or PR opened | `new PR #N [labels] title`, `new issue #N [labels] title` |
| Issue or PR closed or merged | `PR #N merged: title`, `issue #N closed (completed): title` |
| Labels added or removed | `PR #N labels +agent:changes -agent:review` |
| New head of a PR | `PR #N new head abc1234` |
| CI turning `pass` or `fail` on the head (the checks the dispatcher reads); never `pass` while a GitHub Actions workflow run of the head, a re-run of failed jobs included, is queued or running (#615) | `PR #N CI pass @abc1234` |
| devloop review: the valid `review` record in the conversation, from the identity that may write it (its native review is not reported again) | `PR #N review codex approve round 2 @abc1234` |
| devloop review in the body of the native review of an agent with its own app (#325), from that app | `PR #N review by brushtyler-devloop-codex-agent[bot]: approve round 2 @abc1234` |
| Native `APPROVED` or `CHANGES_REQUESTED` review of a trusted user | `PR #N review by brushtyler: APPROVED @abc1234` |
| Comment of a trusted user or of a devloop app; one a trusted user wrote in person (no attribution header) is an `operator comment` | `issue #N operator comment by brushtyler: first line` |
| An `operator comment` that answers (#676): its first line, read as devloop reads commands (without leading spaces), is a `/devloop` command, or the issue or PR has `agent:needs-operator` (at the previous read or now; for one outside the open listings, closed or beyond their limit, the labels GitHub gives now). The roles' wake-up wakes on it, not on the other comments of the operator | `issue #N operator reply by brushtyler: /devloop approve` |
| Comment of a role app (#682): the supervisor's role app, only with `[roles.supervisor]` as a table (without it the supervisor signs with its agent's app, and its comments are plain comments). The `coordinator comment` left with the coordinator role (#963) | `issue #N supervisor comment by brushtyler-devloop-supervisor[bot]: first line` |
| Comment of the [app of the control plane](reference.md#the-control-plane-app) (#937), only with `[apps.control-plane]` in the overlay: a trusted provenance, never a request of the operator, and none of its commands counts but its [retry, resume, grant-round, fix and recheck](#retry-of-the-control-plane) with `[delegations] control_plane` (#953, #954, #976) and its [decide](#delegated-decisions-of-the-assistant) with `[delegations] control_plane_decisions` (#1063) | `issue #N control-plane comment by <slug>[bot]: first line` |
| The archive of a day of the [daily summary](#daily-summary) (#682): its `report` record, from the dispatcher's identity only; the same text from anyone else is a comment as the others. The update of the body of the summary issue is no event | `issue #N report by brushtyler-devloop-dispatcher[bot]: first line` |
| An issue in `agent:ready` blocked by an open issue nobody is doing, once per pair ([orphan prerequisites](#dependencies-between-issues), #671) | `issue #N orphan prerequisite #M: open, without agent:ready, agent:working or an open PR` |
| The opening and the end of an urgent [saturation of the queue](#the-notices-of-the-queue) (#1156), written by the ticks of `devloop run` in the stream alone, not by `devloop watch`, with the key of its notice, in the language of the project | `queue-saturated:-:max-parked-prs.1796810400 (activation) urgent since 2026-12-09T10:00:00Z: 1 items impeded by max-parked-prs (verified): #7; next: … (the operator); ends when …` |

The [ledger](protocol.md#evidence-and-telemetry) records (`## devloop ledger`, or `## Registro devloop`
in Italian, whatever the [language](reference.md#language-of-the-texts) of the project today) are not
reported: they are too frequent. Trust follows [AGENTS.md](../../AGENTS.md): an issue or PR counts if its author is in
`trusted_users` or is one of devloop's apps (the `[apps]` logins of the agents and the
dispatcher; not the [merger app](reference.md#the-merger-app), which only merges: its comments and the
`review` records naming it are ignored). The [coordinator's app](reference.md#the-coordinator-app),
trusted with `[roles.coordinator]` until #963 (#648), left with the coordinator role: its
issues, PRs and comments are an untrusted author's, and its `agent:ready` admits nothing. With
`[apps.control-plane]` the [app of the
control plane](reference.md#the-control-plane-app) (#937) is a trusted author: its issues and
comments are reported as the agents' are, its comments as `control-plane
comment`, but it writes no record of devloop's; it is never one of devloop's apps, so on its
issues only a trusted user's `agent:ready` counts. The marks of the role apps and of the summary come from the author
the watcher verifies, never from the text: the [wake-up of the
roles](../../ops/README.md#10-coordinatore-facoltativo) skips each role's own comments, the other
role's on `[run].alert_issue` (the issue of the diary) and the archives of the summary. Anyone else's issue or PR
produces only `new issue #N by an untrusted author (ignored)` (or `new PR`), with no title nor
content, and nothing after it. The exception is an issue that the dispatcher admits (#623): its
latest `agent:ready`, whether the label is still there or the dispatcher already replaced it with
`agent:working`, was added by one of the logins whose `agent:ready` the dispatcher accepts on an
issue of that author. A user in `trusted_users` always; on an issue of one of devloop's apps,
the supervisor's identity too. While so it is reported
(`issue #N admitted with agent:ready by <login>`), its labels, closure and trusted comments, never
its title. A later `agent:ready` added by anyone else ends the admission. The labeled events of an
external issue are read when it is first seen and whenever its labels change, with its author
when the label is the supervisor's.
Labels, heads, CI and closures of a trusted issue or PR are
reported whoever changed them; comments and reviews only when their author is trusted or a
devloop app. A trusted comment on an issue or PR outside the open listings (closed before the
baseline, say) is reported too: the watcher reads its author once and remembers it. On such an
external issue the admission can change while it stays closed, so the watcher reads its latest
`agent:ready` again in every round with a new trusted comment on it. The state records the
trusted authors: when they change (`trusted_users`, `[apps.control-plane]` added or removed, or
a state written before #648 or with the coordinator's app trusted, before #963), the authors read for the objects outside the open listings are read
again, and an open issue or PR whose author has become trusted is reported once as `issue #N
author now trusted [labels] title` (or `PR #N`, with its reviews), then followed as any trusted
one.

Two modes:

- **`--until-change`** (default): the command ends at the first round with news, exit code 0,
  with its lines on stdout. With `--timeout <seconds>` it exits with code 3 once that many
  seconds passed since it started without news, failed reads included (monotonic clock): each
  `gh` call gets at most the time left, and so does each step (signature, HTTP request) of
  the mint of the dispatcher app's token; a round that ends after the timeout is dropped
  without saving, so what it read is reported by the next run. Without `--timeout` it waits
  forever. It suits any agent that is woken when a command ends.
  For Claude Code, run it as a background Bash command: Claude Code is woken when it exits, reads
  the lines, acts and starts it again.

  ```bash
  python3 -m devloop watch --until-change --timeout 3600   # Bash tool, run_in_background: true
  ```

- **`--exec "<command>"`**: the watcher keeps running and, after each round with news, runs the
  command with the lines on its stdin, and waits for it to end: never two at a time. The
  command is split as a shell would (`shlex.split`) but runs without a shell. It suits agents
  without a notification when a command ends, such as Codex or Antigravity resuming a session:

  ```bash
  python3 -m devloop watch --exec "codex exec resume --last -"   # "-": Codex reads the prompt from stdin
  ```

  A command that does not start or exits with an error is reported on stderr, and the watcher
  goes on without delivering those lines again. `--timeout` is refused with `--exec`.

The first run records the starting state and prints `watch baseline: N open PRs, M open issues`,
which is not news. The state is saved in `state_dir/watch-state.json` of the main checkout
(`--state <path>` for another file), atomically, after every successful round and **before** its
lines are printed or delivered: a restarted watcher does not repeat lines, and the next run of
`--until-change` reports at once what changed meanwhile. A state file that cannot be read gets a
new baseline. Run one watcher per state file.

A failed read of GitHub (a transient `gh` error) does not end the watcher: the round is retried
after the interval and the state of the latest successful round is kept. Each failed round
writes `devloop watch: round failed (<class>)` on stderr, with the class of the error and never
`gh`'s output, tokens or paths: `authentication` (no `gh` login, bad credentials, an app token
that could not be minted), `permission`, `not found`, `rate limit`, `server error`, `network`,
`gh unavailable`, `cli_version` (the installed `gh` does not know a `--json` field: `Unknown
JSON field`), or the name of the error's type when none applies. After three consecutive
failed rounds it emits one line, `watch error: 3 consecutive rounds could not read GitHub, the
last valid state is kept`, without `gh`'s output; it counts as news (`--until-change` exits with
0, `--exec` delivers it). A successful round resets the count. This includes the read of an issue
or PR that left the open listings: only GitHub's answer that it does not exist (deleted or
transferred) gives `no longer open`.

A round stopped by a [limit of the GitHub API](reference.md#the-limit-of-the-github-api) (#1159)
is not a failed round: it writes `devloop watch: round stopped by the <primary|secondary> limit
of the GitHub API: next round in <N>s`, keeps the state of the latest complete round, does not
count towards the `watch error:` line, and the next round starts at the end of the wait of that
limit (at least the interval), not before. That wait is the same one `devloop run` of the project
waits: while it runs neither process calls GitHub with that identity, and what happened before
the limit (an operator's command included) is reported by the first round after it. A refusal
of a permission (`permission`, a 403 that names no limit) is a failed round as before. A round
stopped in the middle of the pages of a paginated read keeps them in a
[checkpoint](reference.md#the-checkpoints-of-the-paginated-reads) (#1161, REST; #1218, GraphQL):
the next round, with the same cursor, reads only the pages that were missing, also when it is
the round of a new process of `devloop watch` (#1219). A baseline stopped so keeps the time of its
comments for the next attempt, of the same process or of a new one (in `<state file>.baseline`,
next to the state file, until the baseline completes), so it resumes too. The checkpoint is about
the read: the cursor, and so what stdout and `--exec` deliver, moves only with a complete round,
as before, and each line of the round stopped comes once, with the first complete round.

The watcher reads with the same identity as the ticks' reads (#197): the dispatcher's app,
when `[apps]` configures one, with its installation token in `GH_TOKEN`, so it works without
any `gh` login (as the `devloop` user does); the keys of the `[apps]` are needed, as for `tick`. Without a
dispatcher app it reads with the local `gh` login. Each round reads the open PRs
and issues (`gh pr list`, up to 200, and `gh issue list`, up to 300), the comments since the
previous round, for each trusted open PR its checks and native reviews, and the labeled events
of an external issue whose labels changed or, outside the open listings, with a new trusted
comment.

### Continuous loop

`devloop run` (#177) moves devloop forward without anyone starting the ticks:

1. it runs a tick;
2. if the tick ran at least one action, the next tick starts at once;
3. otherwise it waits for news on GitHub
   ([Waking the supervising agent](#waking-the-supervising-agent)), for at most
   `--idle-timeout` seconds (default 900, 15 minutes); at the first news, or at the timeout, it
   runs the next tick.

With `max_parallel_actions` above 1 the loop runs in [continuous mode](#continuous-mode): a tick
starts its actions without waiting for them, and while some run the loop waits for one to end
or, with a slot free, for news on GitHub; either way the next tick plans at once.

**One reader of GitHub (#683).** A thread of the loop reads GitHub every 60 seconds from the
start of the loop to its end, during a long action and with every slot taken too, as `devloop
watch` does, with the same identity as the ticks' reads and its state in
`state_dir/run-watch-state.json`, apart from the state of a `devloop watch` of the supervising
agent. The first read records the starting state; after a restart the reads go on from the
saved state, so what changed while the loop was stopped is news too. Each read writes what
changed, the lines of `devloop watch`, to the [stream of the
events](reference.md#the-stream-of-the-events) of the `state_dir`, and the time of the read to
its sign of life; a read whose events cannot be written is not confirmed, and its events come
again at the next read. The wake-ups of the roles read that
stream instead of reading GitHub themselves. A wait for news ends at once when a read found news
since the previous wait, so changes made by ticks with actions in between count as news and
cost at most one more tick; three failed reads in a row are news too (`watch error:`). A read
that fails is logged with the class of its error and retried after the interval: the wait goes
on until the timeout. `--interval <seconds>`, the option of the loop before #177, is a
deprecated alias of `--idle-timeout`: it still works, with a warning in the log, and the two
together are refused.

**Clean stop.** `SIGTERM` or `SIGINT` (Ctrl-C), or the file `state_dir/STOP`
(`.devloop/STOP` of the main checkout), stop the loop: the tick in progress ends, no other
starts, and a wait in progress ends at once; the reader of GitHub ends with the loop (after the
read of GitHub in progress, if any: no other read starts). A stop requested during a tick that ends with a new
[pin after a merge](#pin-after-a-merge) ends the loop too, without the restart from the new copy;
the next start runs the new copy. The exit code is 0. Agent turns and tests
run in process groups of their own, so the signal reaches only devloop and the tick finishes its
actions. devloop never removes `STOP`: while it exists `devloop run` says so in the log and exits
with 0 at once, without a tick, so not even a restart by systemd starts the loop again. The
operator removes it to start again.

**Failed ticks.** A tick fails when it ends with an error (`gh` or `git` unreachable, a failed
[pin after a merge](#pin-after-a-merge), any unexpected error), not when one of its actions
fails: the tick escalates that action as usual and counts as a success. After a failed tick the
loop waits 1 minute, after the second failure in a row 5 minutes, and the third failure in a row
stops the loop at once (the 30 minutes that would follow it are never waited), with an alert:

- with `[run].alert_issue` (an issue number, unset by default: the operator chooses it in the
  [local overlay](#local-config-as-an-overlay); it may stay closed, with the label
  `tracking:attiva`, and must not be locked: [Tracking issues in use](#tracking-issues-in-use)),
  a comment of the dispatcher on that issue, with
  the attribution header and the class of each error (`network`, `authentication`, … as in
  `devloop watch`, or the name of the error's type), never its message, paths or tokens. One
  attempt only: if it fails, the log says so, with the class of that error;
- without it, a line `ALERT: 3 consecutive ticks failed (…): the loop stops` in the local log.

Then, with `[notify]`, a notice to the operator's phone that names the issue of the alert, or the
local log when the alert was not published ([Notices to the operator](#notices-to-the-operator),
#593). Either way the loop exits with code 4 and runs no other tick. A successful tick resets the count.
The log keeps the full message of each failed tick.

**The limit of the GitHub API (#1159).** A tick stopped by a [limit of the GitHub
API](reference.md#the-limit-of-the-github-api), primary or secondary, is not a failed tick: the
log says `tick stopped by the <primary|secondary> limit of the GitHub API: next tick in <N>
seconds, at the end of its wait; not counted as a failed tick`, the count of the failed ticks
stays as it was, and the next tick starts at the end of that wait instead of after 1, 5 or 30
minutes. A stop ends the wait at once, as any other. During it the reader of GitHub of the loop
reads nothing either, and its reads stopped by the limit count as no failed read. To tell a limit
from another failure in `run.log`: a line `refused by the <kind> limit of the GitHub API; no
call of <identity> until the end of the wait, opened: …` opens the episode, once, with its end
and whether GitHub declared it; `extended` when the first call after the wait was refused again;
`lengthened` when a call sent before the wait was refused with a later end declared by GitHub;
`calls resumed after …` ends it. A refusal of a permission is a failed tick as before. A tick
stopped in the middle of a paginated read (the conversation of a PR, say) decides nothing on it;
the next tick, or the first after a restart, asks the same read (for the updates of the choices
of the agents, the `since` kept in `state_dir/agent-choice-resume.json` from before the first
page until the read completes, also when the process ends in the middle of it), which resumes from its
[checkpoint](reference.md#the-checkpoints-of-the-paginated-reads) (`resumed from page <N>` in
the log, #1219), and applies the commands of the thread in their order, a `/devloop hold` read
before the limit included, each once. Within the reads that plan a tick, a list or a thread
already read is [read once](reference.md#the-reads-reused-within-a-tick) until a write of the
tick changes it (#1162); the actions, the checks they make again before a merge or a start,
and the choices of the agents and the runtime defaults where the tick applies a command, always
read GitHub again.

**Lock.** The loop holds the dispatcher lock (`state_dir/dispatcher.lock`) for as long as it
runs, waits included: a manual `devloop tick` (or `cleanup`) exits with `another dispatcher is
running (lock held)`, and a loop does not start while a manual tick runs. To run a tick by hand,
stop the loop first. The `gh` of each GitHub write holds the lock too while it runs (#385): one
that outlived a dispatcher killed meanwhile keeps the next one from starting until it ends. A [pin after a merge](#pin-after-a-merge) restarts the loop from the new
copy with the same arguments and the lock still held, unless a stop was requested meanwhile.
With `repo_lock_dir`, the loop and a tick hold the lock of the repository too, and a dispatcher
on the same repository with another `state_dir` does not start
([Several projects on one host](#several-projects-on-one-host)).

**Activation is the operator's.** The loop runs unsupervised and spends the agents' quotas, so
devloop installs no service. An example unit, `devloop.service`, for the
[installation as a dedicated user](#installation-as-a-dedicated-user), running the
[launcher](#launcher) of the pinned copy, which applies `.devloop/config.local.toml` when
it exists ([local overlay](#local-config-as-an-overlay)):

```ini
[Unit]
Description=devloop continuous loop
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=devloop
Group=devloop
WorkingDirectory=/home/devloop/devloop
# Where the agent CLIs, gh and git are found for the devloop user.
Environment=PATH=/home/devloop/.local/bin:/usr/local/bin:/usr/bin:/bin
# The launcher adds --local-config .devloop/config.local.toml when that file exists.
ExecStart=/usr/bin/python3 /home/devloop/devloop/scripts/devloop-pinned run --idle-timeout 900
# SIGTERM to devloop only: the tick in progress ends, its agent turns and tests are not killed.
# The default KillMode=control-group would send SIGTERM to them too.
KillMode=mixed
# Longer than the longest tick; after it systemd kills the tick (its action shows as
# interrupted in `devloop status`).
TimeoutStopSec=4h
# devloop asks for more time while it stops and turns run within their limits (#978).
NotifyAccess=main
# A crash restarts the loop; a clean stop (0, STOP file included) and exit code 4 (three failed
# ticks in a row, alert sent) do not.
Restart=on-failure
RestartSec=5min
RestartPreventExitStatus=4

[Install]
WantedBy=multi-user.target
```

```bash
sudo install -m 644 devloop.service /etc/systemd/system/devloop.service
sudo systemctl daemon-reload
sudo systemctl start devloop      # start the loop now
sudo systemctl enable devloop     # and at every boot (optional)
journalctl -u devloop -f          # follow its log
sudo systemctl stop devloop       # SIGTERM: the tick in progress ends, then the loop exits
sudo -u devloop touch /home/devloop/devloop/.devloop/STOP  # stop after the tick, and stay stopped
sudo -u devloop rm /home/devloop/devloop/.devloop/STOP     # then `systemctl start devloop`
```

**The stop waits for the turns running (#978).** `TimeoutStopSec` is a fixed value (4200 s in
the units of [`ops/`](../../ops/README.md), for the default `agent_timeout_seconds` of 3600 s):
with a longer limit of the turns, systemd would kill the loop while a turn is still within its
own, and the result of the turn would be lost. With `NotifyAccess=main` in the unit, systemd gives
devloop a `NOTIFY_SOCKET`, and after the `SIGTERM` of a stop or a restart `devloop run` asks for
more time on it every 10 seconds (`EXTEND_TIMEOUT_USEC`, `devloop/stopextend.py`) while the
turns running at the signal run: up to the end of the longest of them, its start plus the
`agent_timeout_seconds` it started with, plus 600 seconds to collect its result. A turn started
after the signal (the retry of an action already running, for one) does not move that bound: it
ends within it, or is killed with the loop as every turn was before #978. The bound is never
lowered during the stop and never set beyond a turn's limit plus those 600 seconds; with no turn
running at the signal nothing is asked, and `TimeoutStopSec` alone applies, as an extension never
shortens it. The log of the loop says
`stop: the stop timeout of the service extended by N seconds …` once for each new bound.
The local tests of an action running at the signal are not interrupted either (#1119): they run
in a session of their own, the log says `waiting for <action> #N to end`, and their outcome, a
pass or a real failure with its tests, is recorded as without the stop, with no signal in its
measures; the `SIGINT` of a terminal to `devloop run` does not reach them. The fixture of
`tests/test_devloop_stop_extend.py` checks it with a selection really running.
Without `NotifyAccess` (a unit installed before #978, or `devloop run` outside a service) the
log says `stop: no NOTIFY_SOCKET …` and the stop is bound by `TimeoutStopSec` as before: the unit
is updated with `ops/host/migrate.md`, "L'arresto del servizio e i turni in corso (#978)".

After an alert (exit code 4) the unit stays stopped: remove the cause, then
`systemctl start devloop`. The units of [`ops/`](../../ops/README.md) also have
`OnFailure=devloop-failed@<project>.service`, the notice of a service in the failed state
([Notices to the operator](#notices-to-the-operator), #593).

The host that develops this repository runs, since #563, the instance `devloop@devloop` of the
template unit of [`ops/`](../../ops/README.md) (`PROJECT=devloop`), with the same users: there the
commands name `devloop@devloop` instead of `devloop`.

### Roles at rest

With an empty queue the loop uses no tokens, but each role used to wake up at its periodic check
and re-read its whole context for nothing. Since #684 a role with nothing to do rests instead
([ADR 0002, precision of
2026-11-26](../adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-26-il-riposo-dei-ruoli-684)):
it declares its rest in the mailbox between the roles, writes no heartbeat, and a service of the
host without a model or keys, the sentinel of the roles, which serves the supervisor only since
#991, wakes it on an event, a message, the service stopped, and once a day at a fixed UTC hour
([ops/README.md](../../ops/README.md#10-coordinatore-facoltativo), "Il riposo dei ruoli"). The
watchdog of the roles tells a role at rest from a stopped one.

With `[run] rest_dir` in the overlay ([reference](reference.md#the-roles-at-rest)) the loop stays
on, but **starts no readiness check and no implementation while a role rests**: the other actions
run as before. The work it holds, and a queue that is not empty even when no action can start
(an issue blocked by a prerequisite), wake the roles at rest, through the sentinel; the held work
starts as soon as their rest ends (`rest: … held until the roles leave their rest` in the log,
then `the roles left their rest: next tick`). If a role does not wake up within
`rest_wake_timeout` seconds (300) the work stays held and the operator gets a notice
(`rest-hold`, [Notices to the operator](#notices-to-the-operator)): look at the sessions of the
roles, `journalctl -u devloop-role-sentinel@<project>` and the watchdog. If the loop cannot read
the rest of the roles (`rest_dir` missing, or the ACL of devloop on the mailbox missing), it
holds the work all the same and the operator gets the notice `rest-unreadable`: run
`check-host.sh`. To start the work without the roles, remove the rest state of the role, as
root, from the mailbox (`$COORDINATION_DIR/rest/<role>`), or remove `rest_dir` from the overlay
and restart the loop. Only the roles turned on count: the rest left by a role turned off holds
nothing ([Role setups of a project](#role-setups-of-a-project), #751).

### The pause of the operator

The rest holds only when there is nothing to do. To stop everything, open issues and pull
requests included, the operator pauses the project (#685; [ADR 0002, precision of 2026-11-26 on
the
pause](../adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-26-la-pausa-delloperatore-685)),
with the devloop command of the host, as root:

```bash
devloop --project <project> pause    # the service stopped, the roles in pause
devloop --project <project> resume   # the service started again, the roles woken up
```

`pause` writes the pause, `$COORDINATION_DIR/rest/pause`, root's, then stops the service: the
loop ends the tick and the actions in progress, and at `SIGTERM` starts no other tick. `resume`
removes the pause, then starts the service. Only the operator opens and closes it: only root's
file counts, the roles cannot remove it from `rest/`, and no role has a rule of sudo for the
command. While the pause is on, `devloop run` (with `[run] rest_dir`) starts no tick: it exits at
once (`the operator has paused devloop (#685): no tick runs until the operator resumes it` in the
log), even when someone else starts the service, and a loop that sees the pause begin stops after
the tick in progress (`stop requested (the pause of the operator)`). The roles wait in pause with
the same command and state as at rest, the reason `pausa`; only a message in their mailbox or an
alarm of the sentinel wakes them (the service active again during the pause), and the resume
wakes them all. The watchdog of the roles sees them in
pause, and tells once per pause, in its journal, that the project is in pause by order of the
operator since when, with the work waiting: the queue of the latest tick, which each tick writes
to `events/queue` ([reference](reference.md#the-roles-at-rest)). The procedure is in
[ops/README.md](../../ops/README.md#10-coordinatore-facoltativo), "La pausa dell'operatore".

In pause the session of the supervisor stays open. For a project with nothing to do that should
not hold the session of the agent for days (#748), the operator pauses it with the roles off:

```bash
devloop --project <project> pause --roles-off   # the pause, then the sessions of the roles closed
devloop --project <project> resume              # the sessions started again, then the resume
```

`pause --roles-off`, also with a pause already open, writes the pause and stops the service as
`pause`, then waits up to 300 seconds for the open session of the supervisor to wait in pause
(the state `pausa` of its wake-up, and its lock), checking it again until the ok (a supervisor
the sentinel wakes meanwhile is awaited again), and closes it with `tmux kill-session`, checking
the ok just before; an absent session is already closed. The supervisor alone (#992, #993): the
coordinator is retired (ADR 0013, step 5), and the reopening at the boot of the host, the
periodic restart, the roles off and the resume neither start nor close a session of it. Before
the first close it writes a record of the close in `$COORDINATION_DIR/rest/roles-off`, root's,
which nobody takes for the roles off; only once they are all closed does it write there the state
of the roles off, which holds only with the pause. Without the ok of a role, or with a session
that does not close, the pause stays, no session is closed by force, and the command fails
saying why; the record stays, and a new `pause --roles-off` or `resume` find in it the sessions
already closed. With the roles off the
watchdog of the roles reports no anomaly nor notice for the closed sessions and the locks not
held, and tells once, in its journal, that the roles are off by order of the operator since
when; the sentinel writes no wake-up signal, and the messages stay in the mailboxes until the
resume. `resume` first starts again, with `ops/host/start-role.sh` (which waits for the first
heartbeat), the session that the roles off closed, then removes the state and the pause and
starts the service; when a role does not start, it says so with the command to retry. It runs
`start-role.sh` from the operator's checkout, `ROLES_CHECKOUT` of the parameters. As the pause,
only the operator turns the roles off and on.

A long session of a role compacts its context many times (#949). The operator can have the
sessions restarted once a day (#950), **off by default**: `ROLE_RESTART_HOUR` of the parameters,
an hour UTC from 0 to 23, turns on, with `setup-supervisor.sh`, the timer `devloop-role-restart@<project>.timer`, which runs `devloop --project <project> role
restart` at that hour. The command, as root and with the lock of the host of `role boot` (one
start at a time), then with a lock of the project held until the sessions are open again, which
`pause`, `maintenance start` and `role stop` wait for before writing their block,
restarts nothing during the maintenance or the pause (also with the roles off),
nor a role turned off in the overlay or stopped with `role stop`, nor a closed session. It
restarts an open session only at a safe point: the role at rest, its state `riposo` in
`$COORDINATION_DIR/rest/<role>` with the lock of its wake-up held, checked again with the
processes of the session stopped (`SIGSTOP`) until the close, so the wake-up cannot end the rest
in between. A busy role, one whose state is uncertain (a process of its CLI outside the session
without the session it came from), or one that woke up before it was stopped, is put off to the
next day's attempt, with the session left open. Otherwise it closes the session, ends only the processes that came from it, and opens it
again with `ops/host/start-role.sh` from `ROLES_CHECKOUT`, which waits for the first heartbeat; a
role that does not start is not retried: the unit fails with what to do, and the watchdog of the
roles reports the role stopped. The new session starts from "At startup" of its runbook, from the
mailboxes and from GitHub. The procedure is in [ops/host/migrate.md](../../ops/host/migrate.md),
"Il riavvio periodico delle sessioni dei ruoli (#950)".

### Temporary measures

A pause, a role stopped, the coordinator turned off, a key of the overlay changed in a procedure
(`[pin] auto = false`, say): each is a temporary measure of the operator, and each has its own
state, which does not say why, nor until when. With #838 the measure carries its reason and its
end, and devloop reminds it while it is in force:

```bash
devloop --project <project> pause --reason "<why>" --until 2026-12-10
devloop --project <project> role stop supervisor --reason "<why>" --until "until the merge of #813"
devloop --project <project> measure add pin-auto --what "[pin] auto = false in the overlay" \
    --reason "<why>" --until "<end>" --undo "<how it is removed>"
devloop --project <project> measure close pin-auto
devloop --project <project> measure list
```

- **The record.** `pause` and `role stop` of the devloop command of the host take `--reason` and
  `--until` and record the measure, after putting it on, in the registry of the state_dir
  (`measures.json`, with `devloop measure add` as devloop's user); never in the overlay, which
  stays the operator's. The inverse command (`resume`, `role start` or any command that removes
  the stop) closes the record. `role disable` and `role enable`, which did the same for the
  coordinator turned off, are gone with it (#992): a record of before is closed by hand, with
  `devloop measure close`. A key of the overlay changed by hand is
  recorded and closed by hand, with a key of its own, what it is (`--what`) and how it is removed
  (`--undo`); the procedure of `ops/host/migrate.md` that changes it says so. A key of the
  overlay that `devloop run` reads again at each tick (`agent_timeout_seconds` raised for a
  while, say, #980) takes effect, and is undone, from the next tick, without a restart; any other
  key, `[pin] auto` among them, needs one
  ([Changes while the loop runs](#changes-while-the-loop-runs)). A record not written
  never stops the command: it says how to write it by hand. `measure add` on a measure already
  recorded completes it: the fields given replace the others, and its start stays. A measure
  devloop sees in force shows the start of its state, not the day its record was written.
- **The end** is a date (`YYYY-MM-DD`, the last day, in UTC, or `YYYY-MM-DDTHH:MMZ`), a
  condition devloop verifies (#846, below), or a condition in words. A condition in words (the
  steps on the host of an advisory, say) is not verified: it is reminded until someone closes
  the record.
- **Shown.** `devloop status`, `devloop measure list` and today's summary on `[report] issue`
  list each measure: what, since when, why, until when, and how it is removed. A measure devloop
  sees in force without a record (the pause and the stops of the roles in `[run] rest_dir`, the
  coordinator turned off by `role disable`) shows its reason and its end *to complete*, never
  invented; a record whose measure devloop sees removed shows *no longer in force*, until someone
  closes it.
- **Told.** The timer `devloop-maintenance@<project>.timer` runs `devloop measure check` every 5
  minutes, also during the pause: a measure whose end date is past, or whose condition devloop
  verifies is met, brings a notice to the operator with `devloop notify`, once per interval of
  `[notify]` while it stays. A notice, never a restore: removing a measure stays an act of the
  operator, and closing a record grants or revokes nothing. During the pause, when no tick publishes the summary, the same check publishes
  it, at most every `[report] interval` minutes.

**The conditions devloop verifies (#846).** Two ends, written in `--until` instead of a date, are
verified as well:

```bash
devloop --project <project> role stop supervisor --reason "<why>" --until pr-merged:813
devloop --project <project> measure add pin-auto --what "[pin] auto = false in the overlay" \
    --until host-step:813
```

| End | Met when | Read from |
|---|---|---|
| `pr-merged:<PR>` | the PR is merged: a PR closed without merge does not meet it, nor does an issue closed | the state of the PR on GitHub, with the dispatcher's client |
| `host-step:<PR>` | the step on the host that the merged PR declared, which devloop saw holding the auto-pin, no longer holds it (the operator did it and pinned by hand) | the holds of the auto-pin of the state_dir (`pin-held.json`) |

devloop sees a step pending only as the hold of a merged PR (its merge commit known): `devloop
measure check` and `devloop measure add` record in the registry when they first see it, and a
new end forgets it. A step never seen pending stays *not verified*: its absence from the holds
does not prove it was done, for instance with `[pin] auto` off, where no step holds. A reference
devloop cannot read stays *not verified* too, with the reason: GitHub not read (`devloop measure
list`), a PR it cannot read, the holds not readable, a hold of its PR still there but with a
merge commit that cannot be read or an uncertain merge (only a PR absent from holds that can be
read is released). `devloop status`, `devloop measure list` and
today's summary show the state of each such end (met, not met yet, PR closed without merge, not
verified); `devloop measure check` reads GitHub only when an end `pr-merged:<PR>` is there. A
condition met only brings the notice, as a past date: the measure stays, and a measure on the
policy of trust (`[pin] auto`, say) stays a decision of the operator.

All the measures of this registry are the operator's, and their notices go to the operator. The
step on the host is in [ops/host/migrate.md, "Le misure temporanee
(#838)"](../../ops/host/migrate.md#le-misure-temporanee-838).

**The measures read on GitHub (#845).** Four more measures keep their own state and records, and
`devloop status` and today's summary read them on GitHub, with the dispatcher's client, beside
those of the registry; only the records the dispatcher signed count:

| Measure | Key | In the list while | Why, since when, until when |
|---|---|---|---|
| A PR held with `/devloop hold`: its merge, its new reviews and its fixes (#877); with `/devloop hold-merge`, its merge only (#1165) | `merge-hold:<PR>` | the open PR has `agent:merge-hold`: `/devloop release` or removing the label takes it out | the latest `hold` record of the PR, when it is a hold; a label added by hand has none |
| A temporary capacity limit | `capacity:<key>` | a tick plans with it: the latest grant of the key, until its end, with its delegation on and within the caps, the rules of the tick | the `supervision` record of the grant on `[report] issue`, its end included |
| A review round granted with `/devloop grant-round` | `grant-round:<PR>.<n>` | the PR is open, also once the round is used: closing the PR takes it out | the `supervision` record of the grant |
| An extension of the cap of the delegated merges granted with `/devloop merge-budget` (#941) | `merge-budget:<comment>`, the id of the comment of the command | the cap of a tick counts it: from its command until its expiry, or only on its UTC day for one recorded before #941, the rules of the tick | the `supervision` record of the grant on `[report] issue`: the merges it adds per day and its expiry |

What their records do not give, the end of a hold or of a round for one, shows *to complete*:
`devloop measure add <key> --reason "<why>" --until "<end>"` completes it, without `--what` and
`--undo`, which devloop knows; the why and the end of their own record come first. A record of
one whose measure is no longer on GitHub shows *no longer in force* until `devloop measure close
<key>`. They are informative only: the registry grants and revokes nothing, and a hold, a capacity
limit and a round keep their own rules, expiries, caps and grants. `devloop measure list` and
`devloop measure check` do not read these four on GitHub: they show and tell only the records of
the registry, with their state not known (`measure check` reads only the PRs of the ends
`pr-merged:<PR>`).

**The raises of a cap (#941).** A cap the operator raised in the overlay under the
[rule of the caps](#delegated-merge) (`[delegations] max_merges_per_day` with
`max_merges_per_day_until`, or `max_authorizations_per_day` with
`max_authorizations_per_day_until`, #943, or `max_unblocks_per_pr` and `max_unblocks_per_day`
of the [control plane](#retry-of-the-control-plane) with their `_until`, #953) is a measure too, `raise:<key>` (`raise:max_merges_per_day`), that
`devloop status`, `devloop measure list` and today's summary read from the configuration: the cap
raised, its default, and its end, the expiry. It leaves the list at the expiry, when the cap is
the default again, with nothing to remove. Its why is only in the registry: `devloop measure add
raise:max_merges_per_day --reason "<why>"` writes it; a record whose raise has expired shows *no
longer in force* until `devloop measure close`.

### The maintenance of the host

A step on the host (the sections of `ops/host/migrate.md`) opens the maintenance of the host
(#705) with the devloop command of the host, as root, and closes it at its end:

```bash
devloop --project <project> maintenance start "<sections>"   # the service stopped
devloop --project <project> maintenance end                  # the service started again
```

`start` refuses with a maintenance or a pause already open; it creates
`$COORDINATION_DIR/rest/maintenance`, root's, then stops the service and writes the expiry,
`MAINTENANCE_TIMEOUT` seconds (two hours) after the stop. `end` removes it and starts the service,
unless a pause of the operator began in the meantime: the pause wins. The unit is `Type=simple`,
so `systemctl start` succeeds even when the loop exits right after: `end` waits 5 seconds, checks
`systemctl is-active`, and exits with 2 when the service is not active (#739); look at `run.log`
and the journal of the unit. While the maintenance is
on, also after its expiry, `devloop run` (with `[run] rest_dir`) starts no tick (`the host is in
maintenance (#705) since …: no tick runs until it ends` in the log; a loop that sees it begin
stops after the tick in progress, `stop requested (the maintenance of the host)`), and `devloop
pin` refuses (`pin refused, the pinned copy is unchanged: the host is in maintenance (#705) …`),
whoever runs them. A pin already running when the maintenance begins checks it again under the
lock of the pins, after its fetch and its smoke test, and refuses before the pinned copy moves;
`start` waits for it to end. Only the pin of the step itself passes: `devloop pin` from the
devloop command of the host, as root, which gives it the start of the maintenance. The roles are
told of each change (the start, the expiry once the service is stopped, the expiry, the end) by
their wake-up, and wait in maintenance; at the expiry the operator gets a notice with `devloop
notify`, from a timer of root that `setup-devloop.sh` enables (`devloop-maintenance@<project>`),
every 5 minutes and also after a reboot, until the maintenance is ended. The procedure is in
[ops/README.md](../../ops/README.md#10-coordinatore-facoltativo), "La manutenzione dell'host".

Only the agent of the host, within a section of `ops/host/migrate.md` the operator asked for, and
the operator open and close it (#706; [ADR 0002, precision of
2026-11-27](../adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-27-la-manutenzione-dellhost-706)):
step zero and last step of each section that stops the service or touches what the roles use
([ops/host/migrate.md, "Ogni cambio con un passo
sull'host"](../../ops/host/migrate.md#ogni-cambio-con-un-passo-sullhost)). While it is on, the
supervisor neither starts, stops or restarts the service nor pins
([supervisor](roles/supervisor.md#maintenance-of-the-host)).

### Continuous mode

With `max_parallel_actions` above 1, actions run in one of two modes (#227):

- **`devloop tick`: one round with a barrier.** The tick plans, runs its actions as
  [Parallel actions](reference.md#parallel-actions) describes, and ends when every one has ended. This is
  the mode of manual use and of the tests, unchanged.
- **`devloop run`: no barrier at the end of a tick.** A tick plans and starts in the free slots
  the actions that fit, up to `max_parallel_actions` running at once, and returns without
  waiting for them. As soon as one ends, the next tick reads GitHub again and plans the free
  slots; while a slot is free, news on GitHub (a CI that passes, a new ready issue) starts a
  tick too, within the usual `--idle-timeout`. A long action (a 45-minute implementation) no
  longer holds the reviews and fixes that become ready meanwhile. An action that ends while a
  tick reads GitHub starts the next tick at once, even when it was the last one running.

In `devloop run` a plan leaves out the issues and PRs of the running actions: no second action
starts on the same number, nor on a PR and its issue, until the first has ended; of two actions
planned on the same number only the first starts, and the next tick, which sees its result,
decides the other. An implementation or readiness check that is running keeps its slot of
`max_open_prs`. A global action (a pin) starts only when nothing runs, alone: while one is
planned and actions are running, no other action starts, so they end and the global action runs
next; the actions planned with it start in the ticks after it. While a global action runs, no
other action starts, even when news on GitHub start a tick and slots are free. The
[pin after a merge](#pin-after-a-merge) does not stop the planning: the pin runs at once, and
only the restart from the new copy waits until no action runs. A merge is not a global action: it runs in [the merge lane](#the-merge-lane).
The turns of running actions are not marked incomplete by the ticks that run meanwhile; they are
checked once their action ends.

#### The merge lane

In `devloop run` a merge of a ready PR (#264) starts in the first tick that plans it with a free
slot, alongside the actions running on other issues and PRs: it does not wait for a 40-minute
implementation or local test suite to end, and while it is planned or running it holds back no
other action (a review, a readiness check, a fix). Merges have a lane of their own: **one merge
at a time**; a [delegated merge](#delegated-merge) (`delegated_merge`, #486) takes the same lane. A merge planned while another one runs waits for a later tick, and still keeps its
PR and its issue: no other action on them starts meanwhile. A merge takes a slot of
`max_parallel_actions` like any action. Of `max_actions_per_tick`, a tick spends a slot only on
the merge that can start: the merges waiting for the lane leave the slots to the other actions.
A merge that finds the limit already spent does not take the lane: it waits for a later tick,
and so do the merges after it, so none of them starts past the limit.

Why a merge may run alongside the other actions:

- the merge reads every merge directive again just before merging, recomputes the policy
  receipt on the current base, and GitHub merges into the current `main`
  (`--match-head-commit`);
- the actions on other numbers work in worktrees of their own and push only to their own
  branches; a `main` that moves under them is the case of any merge made by a person, and the
  existing mechanisms already handle it: the revocation when the base touches the PR's files
  ([When `main` advances](reference.md#when-main-advances-during-a-round)), the sync of a PR that conflicts
  with `main`, and the fix on an aligned base. No action depends on `main` in a way they do not
  cover, so no action is exclusive with a merge;
- actions on the same PR or on its issue never run with its merge, as for any action.

The [pin after a merge](#pin-after-a-merge) is not a global action either: the next tick pins
at once, while the other actions run, and keeps planning with the code it loaded, except new
implementations; the restart from the new copy waits for the first tick at which nothing runs,
or for `[pin] restart_max_wait_minutes`, after which no new action starts until the restart. A merge
that requests the pin while a tick reads GitHub does not stop that tick's actions: the next
tick pins. In
`devloop tick` a merge still runs alone, as a global action
([Parallel actions](reference.md#parallel-actions)).

The dispatcher lock stays one: the loop runs the actions in threads of its own process. A stop
(`SIGTERM`, `SIGINT`, the `STOP` file) starts no other tick and waits for the running actions to
end before the loop exits; so does the failed tick that stops the loop, before the alert
([Continuous loop](#continuous-loop)). Each action logs its
`outcome of <action> #<N>: …` line when it ends. With `max_parallel_actions = 1`, `devloop run`
runs ticks with the barrier, one action at a time, as before.

### Daily summary

`devloop report` (#256) prints the summary of a day, by default today, in UTC, generated from
devloop's own records: the ledger and the markers the dispatcher reads, the same as
`devloop status`, never a local log of a session ([records](protocol.md#daily-summary)).
`--day YYYY-MM-DD` chooses another day. It reads GitHub with the identity of the ticks' reads,
and writes nothing without `--publish`. The summary lists:

- the actions, one per line: each agent turn (implement, fix, sync, review, readiness check) with
  its UTC time, the issue or PR (`#N`, a link once published), kind, agent, outcome and duration,
  marked `(fallback)` when it ran with a fallback model, and each sync without an agent;
- the merges: devloop's with their mode and level, a person's as such;
- the escalations, with their class and whether they went to the operator or the supervisor;
- the CI blocks (a failed CI round) and the re-runs of failed jobs;
- the grants of the supervisor (#466, ADR 0005, section 3.1, rule 4), so that they are
  verified without reading each thread: every `grant-round`, `grant-budget` and `capacity`
  the dispatcher answered that day, granted or refused, from its `supervision` records, with the
  UTC time, the issue or PR, the first line of the reason, the outcome and the caps left: the
  rounds still grantable to the PR, the story's one budget extension (booked until the turn
  starts) or the capacity limit in force with its expiry, and the grants of the day still
  available across every delegation;
- the delegated merges (#486, [Delegated merge](#delegated-merge)), in a table of their own:
  every `/devloop merge` the dispatcher answered that day, merged or refused, with its author and
  the first line of its reason (which starts with the sha) and, once merged, how many of the
  day's cap it took; and every `/devloop merge-budget`, with its author, its reason and, once
  granted, the delegated merges it adds per day, its expiry and the cap with it;
  The reserved merges of the coordinator (#529), listed apart until #964, are no longer listed
  ([The reserved merge of the coordinator](#the-reserved-merge-of-the-coordinator));
- the substitute votes in a conclave (#605, #945, [Conclave on a
  block](#conclave-on-a-block)), under "Substitute votes in the conclave"
  ("Voti sostitutivi nel conclave"): from
  the dispatcher's `conclave` records, each vote recorded that day, with its UTC time, the issue
  or PR, the member it replaced, its author (the operator's login), "operator, in person"
  ("operatore, di persona") (for a vote of the coordinator recorded before #965, its identity,
  agent and model), and the vote, so that the operator sees when the diversity of the voters was
  reduced;
- the auto-pins that did not move `current` (#453): from the `pin` record of the alert on
  `[run].alert_issue`, one per commit, the UTC time, the commit of `origin/main` the running copy
  stays behind and the reason (the step of the smoke test, or the first line of the failed check;
  see [Pin after a merge](#pin-after-a-merge));
- the totals: PRs opened and merged that day, review rounds opened that day (each round once,
  on the day of its first review comment or of its [round register](protocol.md#round-register),
  counted once a review turn of the round succeeded or its CI was recorded: the native reviews
  of the agents with an app are not among the comments the summary reads), turns run with a
  fallback model, and the permissions headless agy denied, per model (#479): each turn stopped
  on a denied permission, whether agy reported the command or not, counted under the model it
  ran with, as in ``Permissions denied per model: 3 (`<model>`: 2, …)``. Those turns are also
  among the actions, as failures.

The summary is in the project's [language](reference.md#language-of-the-texts) (#635), the
titles of the archives and the index included; the records it reads are the same in every
language.

A turn belongs to the day it started, with its whole duration; a merge of devloop to the day
GitHub reports for it, since its record goes in the comment of the promotion (#338); any other
record to the day it was written. A PR counts only with the marker of the implementer that
opened it.

**Publication.** With `[report] issue = <number>` in the
[local overlay](#local-config-as-an-overlay), an issue **dedicated** to the summary (not the
supervisor's diary), `--publish` publishes it as the dispatcher. The body of that issue is the
dispatcher's, and devloop rewrites it: on top the summary of today, below the index of the past
days, newest first, each a link to its archive. When the day changes, the next publication
generates the summary of the closed day again from the records and archives it in a comment of
its own, one per day; the days in between with activity are archived too (at most the last 31),
the empty ones are not. The index is found under its heading in any language devloop has
(`## Previous days`, `## Giorni precedenti`), so a body written before a change of `language`
keeps its summary and its index, written again in the new language. An archive already written is edited if the records changed, never
written again: more runs on the same day, or a run repeated after a failure, leave one comment
per day. A day archived while one of its turns was still open (a turn started just before
midnight, say) is generated again at every publication, and its archive edited when the records
change, until none of its turns is open: the outcome and the duration of that turn reach the
archive of the day it started. `--publish --day <past day>` writes or updates only the archive of that day and the
index, and keeps today's summary as it is; a future day is refused. Without `[report] issue`,
`--publish` stops with an error that says so, and nothing is read or written. Any error of a
`devloop report` exits with a non-zero code and its message. The issue may stay closed, with the
label `tracking:attiva`, and must not be locked
([Tracking issues in use](#tracking-issues-in-use)).

**Commands on the issue of the summary.** Besides `/devloop capacity` and `/devloop merge-budget`
([Temporary capacity limits](#temporary-capacity-limits), [Delegated merge](#delegated-merge)), a
trusted user writes there `/devloop agent implementer|reviewers <value> [reason]` to choose the
default at runtime of the whole project (ADR 0012, P12-5,
[Choose who works on an issue or a PR](#choose-who-works-on-an-issue-or-a-pr)). The dispatcher
answers on the same issue, with the scope, and comments there when a default at runtime lapses.
Without `[report] issue` these commands do not exist.

**In `devloop run`.** With `[report] issue`, the [continuous loop](#continuous-loop) publishes
the summary at the end of a tick, at most every `[report] interval` minutes (default 15): the
first time at once, then no sooner than the interval since the last attempt, restarts included
(the time is kept in `state_dir/report-state.json`). A publication that fails is logged and
tried again at the next interval; it does not count as a failed tick. Without `[report] issue`
the loop publishes nothing. A manual `--publish` always publishes, even while the loop runs:
the two never publish at once (`state_dir/report.lock`). During the pause of the operator, when
no tick runs, `devloop measure check` of the periodic check of the host publishes it with the same
interval and the same state; today's summary ends with the temporary measures in force
([Temporary measures](#temporary-measures), #838).

### Tracking issues in use

The issues of `[report] issue`, `[run].alert_issue` and `[direction] issue`, in every project
devloop serves, are tracking issues still in use (#690). The operator may close them, so that the
open issues, and their count, show only the work to do:

- **They may stay closed.** devloop uses them by number: the dispatcher rewrites the body of the
  summary and comments on it, reads the `/devloop capacity` commands there, comments the alerts,
  reads the comments of the direction, and `devloop watch` sees the comments of closed issues too.
  None of these checks that the issue is open, and GitHub allows comments and edits of the body
  on a closed issue that is not locked. **They must not be locked** (lock).
- **They carry the label `tracking:attiva`**, which tells them from the tracking issues that are
  done and finds them with the filter `is:issue label:tracking:attiva`. The label `tracking`
  stays on every tracking issue, done or in use.

The labels are the operator's: devloop and the roles never add nor remove them. `devloop status`
only warns, with a line `tracking: …` that does not change its outcome:

- an issue of one of the three keys without `tracking:attiva` (`tracking: issue #N ([report]
  issue) has no label tracking:attiva: …`, an issue named by more keys once, with all of them);
- `tracking:attiva` on an issue or PR that none of the three keys names, for example after a
  change of `[report] issue`: the operator moves the label, or removes it if the issue is done;
- with one of the keys set and no `tracking:attiva` label in the repository, a single line that
  says so and how to create it (`gh label create tracking:attiva -R <owner>/<repo>`), with the
  issues to put it on;
- a failed read of GitHub, a line of its own.

`ops/host/check-host.sh` does not check it: in read only it uses no app.

### Stalled agents

An agent can wait without progress until a Bash command's maximum timeout or until
`agent_timeout_seconds`, for example on a command that never ends. While a turn runs, the
dispatcher checks two signals every `agent_stall_seconds / 10` seconds (between 1 and 30):

- the newest session transcript of the turn's worktree, the files `devloop follow` reads, in the
  home of the [agent user](#agent-user) when there is one: a new event counts as activity;
- the processes the agent CLI started (its descendants and the other members of its session, the
  CLI itself excluded): CPU use of at least 1% of the time since the previous check counts as
  activity. A test suite running in the foreground is active; `sleep`, or a loop that waits for
  a line in a file, is not.

When neither shows activity for `agent_stall_seconds` (default 900), the tick log gets a
`stalled` line, and the activity record a `stalled` entry with the time of the last activity and,
if the transcript shows one, the tool call still in progress. `devloop status` then reports
`stalled: <action> #<n> with <agent>, no agent activity for <time> (since <time>, command: <call>)`.
If the agent becomes active again, the log says so and the mark is removed.

`agent_stall_action` decides what follows:

| Value | Effect |
|---|---|
| `warn` (default) | Report only. The turn goes on; stopping it is the operator's decision |
| `abort` | Also stop the turn (its whole process group) and escalate it like any agent failure: the issue or PR goes to `agent:needs-operator` with a comment giving the reason |

The CPU signal reads `/proc`, so the check works on Linux only; elsewhere it is off and the tick
log says so once per turn. Antigravity writes no transcript that devloop can read, so for it only
the CPU signal counts: a long silence of the model alone is reported as a stall.

### Run from a pinned installation

devloop works on this repository, including on its own code, so it runs from a pinned,
read-only copy of one commit of `origin`, never from the checkout it is changing (#174). This is
the same rule as the pinned controller this repository uses to develop itself. The configuration, schemas
and prompts come from the pinned copy; GitHub state and worktrees come from the clone.

#### Installation as a dedicated user

The installation in use since 2026-11-16 (#185). To recreate it on another machine, together
with the supervisor's user, its sudoers and the GitHub Apps, or to reuse it for another project,
see the [ops guide](../../ops/README.md) (#402): parametric scripts, the systemd unit, the app
manifests, a host check and the migration steps.

- an unprivileged system user `devloop`, with a clone of its own (`/home/devloop/devloop`);
- state, pinned copies and the local config in `.devloop` of that clone;
- the GitHub App keys in `~/.ghapps` of that user (each key mode `600`), and no `gh` login:
  devloop acts with its apps. A [merge mode](#merge-modes) other than `off` merges with the
  [merger app](reference.md#the-merger-app), whose key is there too; without that app it would
  need a local `gh` login;
- a second system user, `devloop-agent`, that runs the agent CLIs and the tests: devloop starts
  them as that user through `sudo`, so that they cannot read the keys, `state_dir` nor the local
  overlay ([Agent user](#agent-user), #415);
- the agent CLIs installed in the home of `devloop-agent` and logged in with logins of that user
  ([Agent CLIs](#agent-clis)).

From the beginning to the end, as root or with `sudo`:

1. **User and clone.** `python3`, `git`, `gh` and `openssl` (it signs the apps' tokens) come
   from the system.

   ```bash
   sudo useradd --create-home devloop
   sudo -u devloop -H git clone https://github.com/brushtyler/devloop.git /home/devloop/devloop
   ```

   Until #563 the clone kept the path of before the rename of the repository (ADR 0007), like
   the rest of the host; the host moved to these paths with
   [ops/host/migrate.md](../../ops/host/migrate.md#percorsi-devloop-e-istanza-devloopdevloop-563).

2. **Keys.** The apps are the repository's own set, created once by the operator from the
   manifests of [`ops/github/apps/`](../../ops/github/apps/) and never shared with another
   repository ([GitHub identities](reference.md#github-identities), and
   [The merger app](reference.md#the-merger-app) for the merger). Since ADR 0006, R6 they are
   declared in `[apps]` of the local overlay (step 4), not in `devloop/config.toml`: this repository's
   are in [`ops/host/devloop/overlay.toml`](../../ops/host/devloop/overlay.toml). Each private key goes to
   `~/.ghapps` of the `devloop` user, under the name GitHub gives it,
   `<slug>.<date>.private-key.pem`, mode `600`; a configured app whose key is missing stops
   devloop at startup.

   ```bash
   sudo -u devloop -H install -d -m 700 /home/devloop/.ghapps
   sudo install -o devloop -g devloop -m 600 <slug>.<date>.private-key.pem /home/devloop/.ghapps/
   ```

3. **Agent user and CLIs.** Prepare `devloop-agent` with `ops/host/setup-agent-user.sh`
   ([Agent user](#agent-user)), then, after `setup-agent-user.sh --unseal`, install Claude Code,
   codex and agy as that user and log in to each one with its logins, as described in
   [Agent CLIs](#agent-clis), and run `setup-agent-user.sh` again without `--unseal`.

4. **Overlay.** Write `/home/devloop/devloop/.devloop/config.local.toml`, owned by
   `devloop` ([Local config as an overlay](#local-config-as-an-overlay)). It is required: since
   ADR 0006, R6 it holds the project's `repo`, `trusted_users` and `[apps]`, with its `key_dir`
   (step 2), and for devloop's own project the agy commands too, all from
   [`ops/host/devloop/overlay.toml`](../../ops/host/devloop/overlay.toml). Without the file, or
   without `repo` and `trusted_users` in it, devloop stops at startup. The other keys are the
   operator's overrides, each the operator's choice: the merge mode, `[pin] auto`
   ([Pin after a merge](#pin-after-a-merge)) and `[run] alert_issue`
   ([Continuous loop](#continuous-loop)). On this installation it also sets
   `[agent_user] name = "devloop-agent"` ([Agent user](#agent-user)).

5. **Pin.** The first pin runs the clone's devloop; every later command runs the pinned copy,
   through the [launcher](#launcher). The pin applies the overlay and runs the
   [smoke test](#pin), so a key the copy refuses stops here. Before it, the
   [project file](reference.md#project-file) is in the `state_dir` (copied from
   [`ops/host/devloop/project.toml`](../../ops/host/devloop/project.toml), with the keys of
   [`ops/host/devloop/overlay.toml`](../../ops/host/devloop/overlay.toml) in the overlay, ADR 0006,
   R3): the clone's devloop gets it and the overlay before the command, as the launcher would.

   ```bash
   sudo -u devloop -H sh -c 'cd ~/devloop && python3 -m devloop \
       --project-config .devloop/project.toml \
       --local-config .devloop/config.local.toml pin origin/main'
   ```

6. **Checks.** From the pinned copy, as the `devloop` user: every app, its installation and its
   permissions, then the state and the plan, without changing anything.

   ```bash
   sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned apps
   sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned status
   sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned tick --dry-run
   ```

   On a host prepared with the ops guide the same checks are `devloop apps`, `devloop status` and
   `devloop tick --dry-run`, with the
   [devloop command of the host](#the-devloop-command-of-the-host).

7. **Start.** `devloop run` in the background, with an unbuffered log
   ([Starting and stopping the loop](#starting-and-stopping-the-loop)), or as a systemd unit
   ([Continuous loop](#continuous-loop)).

8. **Rollback.** A pin that turns out wrong goes back to an earlier copy
   ([Rollback](#rollback)); an update of an agent CLI goes back to the earlier version the same
   way it was installed ([Agent CLIs](#agent-clis)).

Turns must not depend on an update of an agent CLI in progress: a CLI that replaces its own
binary leaves, for a few seconds, nothing to start (#218; the start is retried once, see
[Failed agent turns](protocol.md#failed-agent-turns)). For the CLIs devloop uses, both:

- disable their automatic updates: for Claude Code, `DISABLE_AUTOUPDATER=1` in the launcher's
  environment. The [launcher](#launcher) exports it unless the environment already sets it, and
  the agent user's `~/.claude/settings.json` sets it too;
- and install them in the home of the agent user, Claude Code included, so that the updates
  of the operator's sessions do not touch them. They change only when the operator updates them
  by hand, with the loop stopped.

#### Agent user

The agent CLIs (claude, codex, agy) and the tests the dispatcher runs (`Workspace.run_tests`)
run as a system user of their own, `devloop-agent` on this installation (#415, decision of the
operator): a user that cannot read the private keys of the apps (`key_dir`), `state_dir`
(journal, logs, registers, pinned copies) nor the local overlay. Without it they would run as
`devloop`, and an agent could read the key of the merger or of the dispatcher with its own file
tools. `[agent_user] name` in the local overlay turns it on; empty, the default, they run as the
dispatcher's user, as before, and devloop says so at each start in the log and once on
`[run].alert_issue`, without stopping ([reference](reference.md#agent-user)). The activation on
a host already in service is in
[ops/host/migrate.md](../../ops/host/migrate.md#attivazione-dellutente-degli-agent-415).

- devloop starts each CLI, the test command and its own startup probe with
  `sudo -n -E -u devloop-agent`. The sudoers rule (`ops/host/sudoers-agent`) allows the `devloop`
  user only the three CLIs in `/home/devloop-agent/.local/bin`, `/usr/bin/bash` (the test command)
  and `/usr/bin/kill`, with the environment devloop builds (`SETENV`) and without a terminal
  (`!use_pty`), so that the command stays in the process group devloop started.
- A timeout or an `abort` of the [stall check](#stalled-agents) kills that process group as
  `devloop-agent`: the `devloop` user cannot signal another user's processes.
- With `[agent_user] turn_helper` in the overlay (#742, [ADR
  0011](../adr/0011-turni-in-unita-systemd-temporanee.md)), each turn of a CLI and the test
  command run instead in a transient systemd unit of their own, started as `devloop-agent` by a
  root helper of the host (`ops/host/turn-unit.sh`, which the sudoers rule lets `devloop` run as
  root): at the end of the turn, or at a timeout, an `abort` or a cancellation, the whole cgroup
  of the unit is stopped, so no process of the turn survives it, also one that left its process
  group; devloop checks that the unit is stopped with an empty cgroup before it looks at the
  worktree, and escalates to the operator (class `failure`) when it is not. The unit has its own
  `/tmp` and `/var/tmp` on disk (removed at its end), `/dev/shm`, `/proc` and process
  namespace, cannot gain privileges (`crontab`, `at`, `sudo`), cannot see the configuration of
  the CLIs above the worktree nor the rest of `state_dir`, and has a memory limit (by default
  50% of the RAM per turn, 75% for all the turns of the host): a turn the OOM killer stops
  fails as a `tool_failure` that says which of the two limits made it act, that the memory of
  the whole host ran out (a global OOM, #1233), or that it is not established (#1174), retried
  only with `/devloop retry`. At each start of `tick` and
  `run` devloop removes the units an earlier run left. The details are in the
  [reference](reference.md#turn-units), the host step in
  [ops/host/migrate.md](../../ops/host/migrate.md#i-turni-in-unità-systemd-temporanee-742).
- `devloop-agent` writes only inside the worktrees (`state_dir/worktrees/<name>`) and in the
  directories devloop creates for each turn and test run in a shared directory without secrets
  (`state_dir/agent-shared`: the empty `gh` config, the schema and the final message of codex
  for each turn, the temporary directories of the tests), through default ACLs. It enters but
  cannot write `worktrees`, `agent-shared` and the directories in it that hold what devloop
  creates, so that it cannot replace them with a link; devloop also opens those paths without
  following links, and reads the final message of codex only from a regular file. Every other
  entry of `state_dir` has an ACL entry that gives `devloop-agent` no access, and `state_dir`
  itself only lets it through to those two.
- `devloop-agent` cannot write the clone's `.git`. devloop's own git commands in a worktree take
  the repository from `.git`, not from the worktree's `.git` file, and run no hook: an agent
  cannot make devloop run a hook or a configuration of its own.
- `devloop` reads the session transcripts in the home of `devloop-agent` (for the stall check and
  `devloop follow`) through read ACLs on `~/.claude/projects` and `~/.codex/sessions`.
- At the start of `tick` and `run` devloop checks, as `devloop-agent`, that it can neither read
  nor enter `key_dir` (or `$DEVLOOP_APP_KEY_DIR`) and the entries of `state_dir` other than the
  two above, that it cannot read the keys, `state_dir` and the overlay, that it can write
  nothing in `.git` nor the directories that hold the worktrees and its turns, that it can
  write the directories devloop makes for its turns, and that git, run as `devloop-agent` with
  the environment of the turns, works in a worktree of `devloop` (#500: each turn and test run
  trusts its own worktree with `safe.directory`, never `*`; devloop makes that worktree with
  its own git in a directory `devloop-agent` cannot reach, and opens it read-only afterwards,
  so no config of `devloop-agent` runs as `devloop`); otherwise it refuses to start and
  says what is wrong. `[agent_user] check = false` skips the check, in development only.
- Before it, also with `check = false`, devloop checks that the environment it builds reaches
  `devloop-agent` through `sudo -E` (#496), and otherwise refuses to start and says why.
  `sudo` must be sudo 1.9: sudo-rs, the default of Ubuntu, ignores `-E` also with `SETENV`, so
  the agents would run without the isolated environment. The fix, as root:
  `update-alternatives --set sudo /usr/bin/sudo.ws`; `check-host.sh` reports sudo-rs as an
  error.
- One user runs implementers and reviewers, so a turn must not change what later turns use
  (#438, decision of the operator): the instructions, the configuration and the binaries of the
  CLIs are root's, and `devloop-agent` writes only its credentials, sessions, caches and logs.
  Its home is root's and sticky (`1770`, its group): it creates the state and cache entries of
  the CLIs there (such as `~/.claude.json`, which stays its own) but cannot rename nor remove
  root's, such as the sealed files of the shell and of start-up (#792, below). `~/.claude`, `~/.codex`, `~/.gemini`, `~/.gemini/config` and
  `~/.gemini/antigravity-cli` are the same
  (#517, decision of the operator): root's, of its group, `1770`, so the CLIs save their logins
  with a temporary file and a `rename` (`.credentials.json` of claude, `auth.json` of codex with
  its `auth.lock`), create their locks, caches and temporary files, but `devloop-agent` neither
  renames nor removes what is root's there, nor the directories themselves. `~/.local` stays
  root's, `755`. What carries instructions, configuration, plugins or binaries is root's, of the
  group of `devloop-agent`, which reads it but cannot write it: `CLI_SEALED` in
  `devloop/agentuser.py` (`settings.json`, `CLAUDE.md`, `rules`, `agents`, `commands`, `skills`,
  `hooks`, `output-styles` and `plugins` of `~/.claude`; `config.toml`, `AGENTS.md`,
  `AGENTS.override.md`, `prompts`, `rules`, `skills`, `packages`, `plugins` and `memories` of
  `~/.codex`; `~/.gemini/settings.json`, `~/.gemini/GEMINI.md`; `config.json`, which enables
  the plugins of agy, `mcp_config.json`, which lists the MCP servers it loads, and `projects` of
  `~/.gemini/config`, where only `.migrated` stays `devloop-agent`'s;
  `~/.gemini/antigravity-cli/settings.json`; all of `~/.local`). Each one that does not exist is
  a placeholder of root, made by the setup script (an empty file when the name has a suffix,
  `{}` for a JSON file, an empty directory otherwise), so `devloop-agent` cannot create it. The
  startup check above also refuses to start when, as `devloop-agent`, it can write, own (an
  owner changes the mode), create, rename or remove any of them, or a CLI of
  `~/.local/bin`, the file it leads to and that file's directory; in a directory above them that
  it can write, only the sticky bit protects an entry, and only when neither the entry nor the
  directory is its own. A link along these paths, or inside them, is followed one step at a
  time, and what it leads to must be protected the same way; a link that cannot be followed (a
  loop) is refused. It also refuses a file of them that `devloop-agent` cannot read, or a
  directory it cannot enter, and a directory of the CLIs that is not sticky, or that it cannot
  write. The check runs only the system's tools (`PATH=/usr/bin:/bin`), never those of
  `~/.local/bin`, which comes first in the PATH of `devloop-agent`.
- The directories of the CLIs may hold only the entries of a list in the code, each with its
  type (#517, `CLI_ALLOWED` in `devloop/agentuser.py`, `AGENT_CLI_ALLOWED` in `ops/lib.sh`:
  logins and their temporary files and locks, sessions, caches, logs, databases of the CLIs),
  besides the sealed entries and the directories of the CLIs, which must be root's. At the
  start, in `ops/host/check-host.sh` and before every turn, devloop lists them as
  `devloop-agent`: an unknown entry, one of another type (a link where a file is expected), a
  link allowed for its name that leads elsewhere (#525: only `cli.log` of agy may be a link, to
  `log/<name>` next to it, a regular file and not a link again, as agy makes it at each start;
  `CLI_LINKS` in `devloop/agentuser.py`,
  `AGENT_CLI_LINKS` in `ops/lib.sh`), or a sealed one that `devloop-agent` made, refuses the turn before its CLI starts, with an
  escalation `configuration` to the operator that names the entry (also in a sync, and when the
  chain of models wraps it); a listing that fails refuses it too. `[agent_user] cli_denied` in
  the overlay may take entries away from this list, `CLI_ALLOWED`
  ([reference](reference.md#agent-user)), never add one: a new entry goes through a pull
  request.
- The root of the home of `devloop-agent` (#792, [ADR
  0011](../adr/0011-turni-in-unita-systemd-temporanee.md), D6) is closed the same way, with
  lists of its own. The files of the shell and of start-up (`HOME_SEALED` in
  `devloop/agentuser.py`, `AGENT_HOME_SEALED` in `ops/lib.sh`: `~/.profile`, `~/.bashrc` and
  the other files of bash and zsh, `~/.inputrc`, `~/.pam_environment`, `~/.gitconfig`, the
  whole `~/.config`, `~/.ssh`, the configuration of npm, yarn, pip, curl and wget) are sealed
  as the entries of `CLI_SEALED`: root's, not writable by `devloop-agent`, a placeholder of
  root of their type where missing, made by the setup script. Besides them, the directories of
  the CLIs and `~/.local`, the root of the home may hold only the entries of another list
  (`HOME_ALLOWED` in `devloop/agentuser.py`, `AGENT_HOME_ALLOWED` in `ops/lib.sh`: the state of
  Claude Code, the caches of the CLIs and of the tests, the histories of the interactive
  sessions), of their type, never a link. At the start, in `ops/host/check-host.sh` and before
  every turn, devloop lists the root of the home as `devloop-agent` with the directories of the
  CLIs: an entry not in the lists or of another type, or a directory of the CLIs or a sealed
  entry that is not root's (a file of the shell a turn made where its placeholder was missing),
  refuses the turn before its CLI starts, with the same escalation `configuration`.
  `cli_denied` does not touch this list; a new entry goes through a pull request, in both lists.
- `cron`, `at` and the linger of `devloop-agent` (#792, ADR 0011, D7): with the turn units,
  `NoNewPrivileges=yes` already refuses `crontab` and `at`. As a second layer, the setup script
  writes `devloop-agent` in the `deny` files of `cron` and `at` and turns off its linger (with
  it, its user manager of systemd and its timers would run without a session), and reports the
  `allow` files that name it and its jobs in the queues; `check-host.sh` reports as an error an
  agent user that may use `cron` or `at`, a crontab or a job of `at` of it, and its linger. The
  details are in the [reference](reference.md#turn-units), the host step in
  [ops/host/migrate.md](../../ops/host/migrate.md#la-home-sigillata-e-cron-e-at-dellutente-degli-agent-792).
- What a CLI may read again as context in a later session (#517): the memories, knowledge and
  summaries of agy (`brain`, `implicit`, `builtin`, `conversation_summaries.db*` and
  `jetbox_summaries_proto.pb*` of `~/.gemini/antigravity-cli`), which no known setting of agy
  turns off, are removed, as `devloop-agent`, before each agy turn (`CLI_CLEARED`). agy starts
  them again empty. Since turns that run together share the home, the turns of agy run one at a
  time, also with [parallel actions](reference.md#parallel-actions): a turn waits until the
  agy turn that runs ends, without a timeout of its own (that turn has one), and a turn
  cancelled while it waits (`parallel_cancel`) never starts. The memories of codex
  (`~/.codex/memories_1.sqlite*`) are off instead: the sealed `~/.codex/config.toml` sets
  `[features] memories = false` in so many words, so that a change of the default of codex does
  not turn them on, and no profile of it may turn them on. The setup script writes the line,
  and the startup check, which reads the file as `devloop-agent`, and `check-host.sh` refuse a
  file without it or with another value. The turns of codex are neither cleared nor serialized:
  they run together, as those of claude and of different CLIs. `memories_1.sqlite*` stays in
  the list, `~/.codex/memories` stays sealed, and the auto memory of Claude Code is off
  (below).
- What a CLI creates on its first use inside the directories of the CLIs stays its own (#494): `CLI_WRITABLE` in `devloop/agentuser.py`,
  `~/.gemini/antigravity-cli/bin`, where agy writes the wrapper of its shell tool. The setup
  script creates it as `devloop-agent`'s, mode `700`, and the startup check refuses to start
  when `devloop-agent` cannot write it. Since a turn could leave there an executable for the
  turns after it, devloop reads it as `devloop-agent` before each agy turn and refuses the turn
  before it starts, with a `tool_failure`, when it holds anything but `agentapi`, or an
  `agentapi` that is not a regular file with the content agy writes (`#!/bin/sh` and
  `exec "<home>/.local/bin/agy" agentapi "$@"`, with or without the final newline:
  `agentuser.agy_wrapper`). An empty or missing `bin` is accepted.
- What the CLIs keep writable must not carry instructions into the next turn either. Every
  claude turn runs with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, whatever the operator's
  environment says: the auto memory of `~/.claude/projects/<project>/memory`, shared by the
  worktrees of a repository, is neither loaded nor written. Devloop also passes the same
  value and `autoMemoryEnabled: false` in `--settings`. With `--setting-sources user`, Claude
  skips the project's `.claude/settings.json`, `.claude/settings.local.json` and `CLAUDE.md`.
  With `--strict-mcp-config`, it ignores the MCP servers of `~/.claude.json`. Devloop refuses
  `--settings`, `--setting-sources`, `--mcp-config`, `--plugin-dir`, `--plugin-url` and
  `--add-dir` in a Claude agent's `write_args` and `review_args` at startup.

`ops/host/setup-agent-user.sh` creates the user, its directories, the ACLs and the sudoers rule,
and makes the files of the CLIs root's; `ops/host/check-host.sh` verifies them
([ops guide](../../ops/README.md)). Run the setup script again after copying files into
`state_dir`: the ACL entries of the entries that already exist are its own. All agents share
this one user, so their CLI logins are not isolated from each other.

#### Agent CLIs

The agent CLIs devloop runs belong to the agent user (`devloop-agent`, [Agent user](#agent-user)):
installed in its home and logged in with its logins. sudo finds them on the `secure_path` of
`ops/host/sudoers-agent`, with `/home/devloop-agent/.local/bin` first. Without an agent user they
belong to the `devloop` user and devloop finds them on the `PATH` of the process that runs it
(the [unit](#continuous-loop) and the [start command](#starting-and-stopping-the-loop) set
`/home/devloop/.local/bin` first).

- **Claude Code** in `~/.local/bin`, installed with npm under the prefix `~/.local`, with its
  automatic updates off in `~/.claude/settings.json` of the agent user:

  ```bash
  sudo -u devloop-agent -H npm install -g --prefix /home/devloop-agent/.local @anthropic-ai/claude-code
  ```

  ```json
  {
    "autoUpdates": false,
    "env": {
      "DISABLE_AUTOUPDATER": "1"
    }
  }
  ```

- **codex** and **agy**, also in `~/.local/bin` of the agent user.

Installing them, logging in and updating them need the directories of the CLIs open to the agent
user: `sudo bash ops/host/setup-agent-user.sh --unseal`, with the loop stopped, gives them back
to it, and the same script without `--unseal` makes them root's again (#438, [Agent
user](#agent-user)); until then devloop refuses to start. Log in to each CLI once, in an
interactive session of the agent user (`sudo -iu devloop-agent`), and check that
`claude --version`, `codex --version` and `agy --version` answer there.

Each CLI renews and saves its own login in its directory, sticky since #517: the long-lived
token of claude of #507 (`[claude_token]`) was removed, and a configuration that still names
that table is refused at startup with what to do
([ops/host/migrate.md](../../ops/host/migrate.md#directory-delle-cli-con-lo-sticky-bit-517)).

**Updating them by hand, with the loop stopped** (decision of the operator, 2026-11-17). No turn
may start while a binary is being replaced, so:

1. stop the loop with the `STOP` file and wait until `devloop run` has exited
   ([Starting and stopping the loop](#starting-and-stopping-the-loop)): the tick in progress
   and its actions end first;
2. open the directories of the CLIs to the agent user with
   `sudo bash ops/host/setup-agent-user.sh --unseal`;
3. update the CLI as the agent user, for Claude Code with the same `npm install` as above
   (`@anthropic-ai/claude-code@<version>` for a given version), codex and agy each with its own
   installer;
4. check the new version with `--version`, as the agent user, and start it once, so that it
   creates the entries it needs;
5. make them root's again with `sudo bash ops/host/setup-agent-user.sh`;
6. remove `STOP` and start `devloop run` again.

To go back, install the earlier version the same way, again with the loop stopped.

#### Starting and stopping the loop

`devloop run` ([Continuous loop](#continuous-loop)) is a background process of the `devloop`
user, started through the [launcher](#launcher) from the clone:

```bash
sudo -u devloop -H sh -c 'cd ~/devloop && PATH=/home/devloop/.local/bin:/usr/local/bin:/usr/bin:/bin PYTHONUNBUFFERED=1 nohup python3 scripts/devloop-pinned run --idle-timeout 900 < /dev/null >> .devloop/run.log 2>&1 &'
sudo -u devloop -H tail -f /home/devloop/devloop/.devloop/run.log   # follow the log
```

- **`PATH`.** The command sets the same `PATH` as the [unit](#continuous-loop), with
  `/home/devloop/.local/bin` first. `sh -c` is not a login shell and does not read the profile
  of the `devloop` user: without it the loop would keep the `PATH` of `sudo`, which may leave
  out `~/.local/bin`, and every agent turn would fail to start, even though `--version` answers
  in an interactive session. The launcher passes this `PATH` to the agents.
- **Unbuffered log.** `PYTHONUNBUFFERED=1` makes every line reach the log as it is written, so
  `tail -f` shows the tick in progress and a crash leaves its last lines. The launcher passes its
  environment to the pinned copy it starts; a `-u` given to the launcher would not reach it.
- **Stop.** Create the `STOP` file. The loop logs `stop requested (…): no further tick`, ends
  the tick in progress and waits for its running actions, then exits with code 0; while `STOP`
  exists, a new `devloop run` exits at once, without a tick. The process has exited when
  `pgrep` no longer finds it. Remove `STOP` to start again.

  ```bash
  sudo -u devloop -H touch /home/devloop/devloop/.devloop/STOP   # stop after the tick
  pgrep -u devloop -af 'm devloop'                                    # nothing: it has exited
  sudo -u devloop -H rm /home/devloop/devloop/.devloop/STOP      # then start it again
  ```

- **`[pin] auto`.** With `auto = true` in the overlay, a merge, by devloop or by the operator, that touches
  `devloop/`, `core/` or a file of `sensitive_path_lists` pins `origin/main`, and the loop restarts by
  itself from the new copy, in the same process and log ([Pin after a merge](#pin-after-a-merge)). Otherwise, after a pin by hand, stop the loop and
  start it again: a running loop keeps the code it started with.
- **`[run] alert_issue`.** Three failed ticks in a row stop the loop with exit code 4. With
  `alert_issue` in the overlay the dispatcher also comments on that issue; without it the alert
  is only a line in the log. The background process does not start again by itself: remove the
  cause, then start it again.
- **`[report] issue`.** With it in the overlay the loop keeps the
  [daily summary](#daily-summary) on that issue, at most every `[report] interval` minutes;
  without it the loop publishes no summary.
- **Limits.** A new `max_open_prs`, `max_parked_prs`, `max_review_rounds`, `[delegations]` or
  operating limit (the times of the turns and of the tests, `agent_timeout_seconds` among them,
  #980) in the overlay takes effect at the next tick, without a stop; any other key needs a
  restart ([Changes while the loop runs](#changes-while-the-loop-runs)).

A systemd unit does the same with restarts on a crash: see [Continuous loop](#continuous-loop).

#### Pin

`python3 -m devloop --project-config <state_dir>/project.toml --local-config
<state_dir>/config.local.toml pin <ref>`, from the main checkout (or `scripts/devloop-pinned pin
<ref>`, which passes both itself), takes the commit from the [installation's source](#installation-source), which is this clone
unless `source` names another:

1. updates the branches and tags of `origin`, dropping those deleted on `origin` (the tags of
   `origin` go to `refs/devloop/origin-tags/`, apart from the local tags), and resolves `<ref>`:
   a name without prefix is a branch of `origin` (`main` is `origin/main`, never a local
   `main`), otherwise a tag of `origin`, and the commit must be reachable from a branch or a tag
   of `origin`. A commit only local, or reachable only from a local tag or from a branch deleted
   on `origin`, is refused. The commit of a copy already pinned (also abbreviated) is used
   without a fetch: that is the rollback. When the source is the managed repository (no
   `source`, no `SOURCE_REF` on the host, or a `source` naming the managed checkout itself, as
   for the auto-pin, #737), the commit must also be on the first-parent
   history of `origin/<base_branch>` as last fetched: the steps on the host are read along it,
   and a commit inside a branch already merged could skip or anticipate one, so it is refused
   (`<sha12> is not on the first-parent history of origin/main`). `pin --allow-non-first-parent
   <ref>` skips this check alone, for exceptional cases, and the log says `first-parent check
   of <sha12> on origin/main skipped (--allow-non-first-parent)`; the other checks stay. A
   project whose `source` is another clone pins tags of it and has no such check;
2. reads `devloop/config.toml` of that commit with the [project file](reference.md#project-file)
   of the `state_dir` and the local overlay applied, and takes the files
   of `review_policy.sensitive_path_lists` (this repository's come from its project file since
   ADR 0006, R3): each must be a relative path inside the root and a
   regular file of the commit. The documents of the [documentation map](reference.md#documentation-map) are
   not taken: they belong to the repository, not to the installation;
3. extracts `devloop/`, `core/` when the commit has it (devloop imports it for the
   [budget envelope](reference.md#budget-envelope), #365), and those files into
   `.devloop/pinned-<sha12>`, with a `pin.json` naming the commit, and makes the copy
   read-only;
4. checks the copy: in a Python with only the copy on its module path, the package imports, and
   its configuration, with the overlay, loads (a `[docs] map` of the wrong shape fails here) and
   reads `sensitive_path_lists` from the copy;
5. runs the **smoke test** of a new copy: from the copy (only the copy on the module path), in
   the main checkout and with the same overlay, `python3 -m devloop tick --dry-run` (it plans,
   without agents and without writes, not even to the repository) and one round of `python3 -m devloop watch`, on a state
   file of its own, at most 30 seconds. Step 4 has already loaded the configuration with the
   overlay;
6. points `.devloop/current` at the copy, with an atomic rename of a symlink.

A failure at any step leaves `current` as it was, and leaves no new copy behind, with one
exception: a copy that fails the smoke test stays in `.devloop/rejected-<sha12>` (replacing
an earlier one of the same commit), for the analysis, and the pin fails with `smoke test of
<sha12> failed at <step>: <error>`. A rejected copy is never reused: a later pin of the same
commit extracts and tests it again. A step that fails with a transient error (a network error,
a GitHub 5xx, its time limit) runs once more before the copy is refused; any other error (an
import error, an invalid configuration, another GitHub error) refuses it at once. `pin --no-smoke
<ref>` skips the smoke test, for exceptional cases, and the log says `smoke test of <sha12>
skipped (--no-smoke)`. The smoke test needs the GitHub access of the dispatcher; a copy of a
commit from before the smoke test takes the dispatcher lock in `tick --dry-run`, so its smoke
test fails while `run` is active. A copy that already exists for the same commit is reused,
without a smoke test, but checked again against the current overlay: if a file it needs is
missing, the pin fails. Earlier copies stay for the rollback, up to `[gc] keep_pins` (default
5) besides `current`: after a successful pin the older ones that no process uses are removed
([Cleanup of the state directory](#cleanup-of-the-state-directory)). `pin` uses the
overlay given with `--local-config`, or `.devloop/config.local.toml` when it exists, and
the [project file](reference.md#project-file) of the `state_dir` when it exists: the lists it
adds are extracted, and a copy that cannot read it is refused. A
`run` already started keeps the code it started with: restart it after a pin by hand (a pin
after a merge restarts it by itself, see below). Run `devloop cleanup` as the owner of
`state_dir/worktrees/` to remove agent worktrees. It refuses any other effective UID before
modifying state. It reports failed removals and `.kept-*` directories and exits non-zero while
either remains. It sets directories it moves aside to mode `0700`. The operator inspects and
removes them by hand. During a step, a removal failure logs an alert and the step keeps its
outcome. `devloop gc` has the same owner requirement and removes the pinned copies beyond
`[gc] keep_pins`.

#### Launcher

`scripts/devloop-pinned [--allow-root] <devloop arguments>` runs devloop from the copy that
`.devloop/current` points at:

```bash
python3 scripts/devloop-pinned status
python3 scripts/devloop-pinned run --idle-timeout 900
sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned tick --dry-run
```

It runs `python3 -P -m devloop` from the root of its clone, with `PYTHONPATH` on the copy only
and, when `.devloop/config.local.toml` exists, `--local-config` on it; when
`.devloop/project.toml` exists, `--project-config` on it (the
[project file](reference.md#project-file), ADR 0006, R2). It imports nothing
from the clone, and works both run directly by the `devloop` user and through `sudo -u devloop
-H`. Without a pin it stops and says so. It refuses to run as root, unless `--allow-root` is its
first argument. `-P` is required: without it `python3 -m` puts the current directory first on
the module path and imports the checkout's `devloop/` instead of the pinned one. Agents and test
commands do not inherit that `PYTHONPATH`: the tests of a worktree import the worktree's code.
It exports `DISABLE_AUTOUPDATER=1`, which the agents inherit, so that Claude Code does not update
itself while devloop runs it; a value already in the environment (the operator's) is kept.

With `--state-dir DIR` (ADR 0006, R1), an absolute path, the launcher takes the copy, the
overlay and the project file from `DIR/current`, `DIR/config.local.toml` and `DIR/project.toml`
instead of `.devloop` of its clone,
so it can live anywhere, for example installed on the host as
`/usr/local/lib/devloop/devloop-pinned` (see [Installation source](#installation-source)). It then
runs devloop in the current directory, which must be in the checkout of the managed repository
(the `WorkingDirectory` of the service; otherwise it stops and says so), and passes `DIR` to
devloop in `DEVLOOP_STATE_DIR`: devloop stops with `invalid config: state_dir: <path> is not the
directory given to the launcher, DIR` when the `state_dir` of its configuration is another
directory, so that pins and state never end up where the launcher does not look. The agents and
the test commands do not get that variable. Without `--state-dir` nothing changes.

#### The devloop command of the host

On a host prepared with the [ops guide](../../ops/README.md#4-host-di-devloop), the operator does
not write the launcher's command by hand: `setup-devloop.sh` installs `devloop`
(`/usr/local/bin/devloop`, root's; #588), a wrapper that runs the launcher of a project as its
systemd unit does, as the project's `devloop` user (`sudo -u … -H`), in its clone, with the pinned
copy of the service and the project's `--state-dir`, and passes subcommand and arguments as they
are:

```bash
devloop status
devloop pin origin/main
devloop follow issue-12
devloop --project widget pin v1.2.0   # with several projects on the host
```

The projects are the files `params-<project>.env` that `setup-devloop.sh` writes in a directory
of root (`/etc/devloop/projects`; `_default` for an installation without `PROJECT`). Without
`--project` the wrapper takes the only one; with several it stops and lists them. It runs as
root, and another user's call runs it again through `sudo`. It has no subcommand of its own, and
does not replace the sudoers of the supervisor and the coordinator, which keep the exact commands
of the launcher. `check-host.sh` verifies it.

#### Installation source

The **installation's source** is the clone `devloop pin` takes the code from; the **managed
repository** is the one of the worktrees, the issues and the PRs, whose main checkout is the
directory devloop runs in (ADR 0006, R1). For devloop's own repository (the project devloop) they
are the same clone, and nothing above changes. For a project that does not contain devloop, the
overlay names a clone of devloop (`brushtyler/devloop`) in
`source` (absolute, with `~`, or relative to the managed checkout; it must be the top of a git
checkout, else the configuration is refused), and usually a `state_dir` of the host:

```toml
source = "/home/devloop/devloop-source"
state_dir = "/var/lib/devloop/widget"
```

- `devloop pin <ref>` resolves and extracts `<ref>` from the source and its `origin`, with the
  same checks as above: a tag of devloop, so that an update is an explicit act. The smoke test runs
  in the managed repository, with the copy and the overlay. The managed repository is not fetched
  by a pin.
- The [pin after a merge](#pin-after-a-merge) is off: a merge in the managed repository never
  touches the installation. With `[pin] auto = true` the log says `auto-pin off: the installation
  comes from <source>, not from the managed repository`; `devloop status` does not compare the
  copy with `origin/<base_branch>`.
- The launcher is installed on the host from the source at the pinned tag, outside the pinned
  copy and the managed repository, and gets the `state_dir` with `--state-dir`; the
  [ops guide](../../ops/README.md) does it with `SOURCE_REPO` and `SOURCE_REF`.
- The first pin runs devloop of the source clone in the managed checkout, with the project file
  (below; since ADR 0006, R3 the installation has no `test_cmd`) and the overlay:

  ```bash
  cd /home/devloop/widget
  PYTHONPATH=/home/devloop/devloop-source python3 -P -m devloop \
      --project-config /var/lib/devloop/widget/project.toml \
      --local-config /var/lib/devloop/widget/config.local.toml pin v1.2.0
  ```

  later pins go through the launcher, with the
  [devloop command of the host](#the-devloop-command-of-the-host) (`devloop --project widget pin
  <tag>`, which passes it `--state-dir /var/lib/devloop/widget`).
- A [new tag](#releases-of-devloop) is more than a pin: with the loop stopped, the new tag goes
  in `SOURCE_REF`, the sections of `ops/host/migrate.md` added since the earlier tag run, and
  `setup-project.sh` moves the launcher and the clones of the roles to the tag, before the pin;
  then the service starts and the sessions of the roles restart. When the earlier tag has the
  maintenance of the host (#705), all of it runs inside one maintenance, opened in place of the
  stop and closed with `maintenance end` in place of the start, rollback included (#731). The
  steps, in their order, are
  in [Un progetto con la sorgente a un tag nuovo](../../ops/host/migrate.md#un-progetto-con-la-sorgente-a-un-tag-nuovo-666),
  with its rollback.
- **Everything from the checkout of the tag** (#687). For such a project every script of
  `ops/host/` (the sections of `migrate.md`, `setup-*.sh`, `check-host.sh`, `start-role.sh`) runs
  from a checkout of the operator at the pinned tag, never from one on `main`: the scripts install
  the root copies of `ops/` of the roles (with `host/role-wait.sh`) from the checkout they run
  from, so from `main` the project would have the loop of its tag with the wake-ups of `main`. A
  section of `migrate.md` added on `main` after the tag, even one that says "per ogni progetto
  dell'host", reaches the project only with the next tag that contains it, through that
  procedure; so does a fix of `ops/` merged on `main`. `check-host.sh` of a project with
  `SOURCE_REPO` warns when the checkout it runs from is not at `SOURCE_REF`, since it compares the
  root copies with those of that checkout.
- **The files shared by the projects of the host** (#916): the devloop command of the host and the
  two units of the maintenance are one per host, so the setup from the checkout of a tag does not
  replace them with an older version than the installed one. Each has a line
  `# devloop-shared-version: N`, a positive integer raised at each change of the file; the setup
  compares the installed number with its checkout's and keeps an installed file that is newer, or
  has no readable version, with a warning, also with `--dry-run`. `--replace-newer` replaces it,
  only to take the installed version off the host, as in a rollback (#733). The project at an older
  tag then runs with the newer command, and `check-host.sh` from its checkout warns. A tag from
  before #916 has no such protection and leaves the three files without the version line: right
  after its setup, the setup from the newest checkout of the host restores them with
  `--replace-newer`, since without it the files stay as they are. The steps are in
  [Le versioni dei file condivisi dell'host](../../ops/host/migrate.md#le-versioni-dei-file-condivisi-dellhost-916).

The facts of the project (`test_cmd`, `[docs.map]`, …) and the restrictions it adds go in the
[project file](reference.md#project-file) `DIR/project.toml` (ADR 0006, R2), on the host; the
trust keys stay in the overlay. The whole installation of such a project, step by step, is in the
[quick start for a new project](quickstart.md). The prompts and the selection of the tests are still those of
devloop's own project.

#### Releases of devloop

A version of devloop is an annotated tag of `brushtyler/devloop`, which the projects with their
own [installation source](#installation-source) pin. devloop's own installation follows `main`
with the [pin after a merge](#pin-after-a-merge) and needs no tag. This is the practice followed
for v0.3.0 (#666); it gives no role new powers.

- **Who.** The operator creates and pushes the tag, with their own account: the apps of the roles
  have no `contents: write` permission, and the agent of the host does not write on GitHub
  ([ADR 0002](../adr/0002-ruoli-e-responsabilita.md), [Privileges](roles/host.md#privileges)).
- **When.** On the commit that devloop's own installation has pinned, after its pin (the copy
  `current` of its `state_dir` points at, `pinned-<sha12>`, [Pin](#pin)), once the loop has run
  well on it for at least an hour: no `Traceback` and no `ALERT:` in `run.log`, and
  `check-host.sh` without errors.
- **Numbers.** `v0.MINOR.PATCH` until there is a 1.0. MINOR goes up when, since the earlier tag,
  at least one section of `ops/host/migrate.md` was added (a step on the host) or the behaviour
  of the roles or of the configuration changed. PATCH goes up for fixes alone, with no step on
  the host.
- **Message.** The tag is annotated. Its message lists the main issues since the earlier tag and
  the titles of the sections of `ops/host/migrate.md` added since then, in the order of the
  file: the same titles a project runs in step 3 of
  [Un progetto con la sorgente a un tag nuovo](../../ops/host/migrate.md#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).
- **How the projects learn of it.** From the message of the tag, which is enough for that
  procedure, run from a checkout of the new tag (#687). The coordinator of devloop's repository notes the new tag in the project's journal;
  it has no channel with the projects devloop serves, which follow the releases as anyone does.

The commands of the operator, in a checkout of `brushtyler/devloop`, with `<commit>` the pinned
commit, `<earlier tag>` the last `v*` tag it contains and `<new tag>` the new one:

```bash
git fetch origin --tags
git describe --tags --abbrev=0 --match 'v*' <commit>             # the earlier tag
git log --oneline --first-parent '<earlier tag>'..<commit>      # the merges since: the main issues
git show '<commit>:ops/host/migrate.md' | grep '^## ' \
    | grep -vxF -f <(git show '<earlier tag>:ops/host/migrate.md' | grep '^## ') \
    | grep -vxF '## Un progetto con la sorgente a un tag nuovo (#666)'   # the sections added
git tag -a '<new tag>' <commit> --cleanup=verbatim -F <message file>
git push origin '<new tag>'
```

`--cleanup=verbatim` keeps the message file as written. Without it, `git tag` cleans the message
in its default `strip` mode, also with `-F`, and drops every line that starts with `#` as a
comment: the titles `## …` of the sections below would be lost, as in the messages of v0.4.0 and
v0.5.0 (#714).

The message file, for example:

```text
devloop v0.4.0

Issue principali da v0.3.0: #N, #M, …

Sezioni di ops/host/migrate.md introdotte:
## <title of the first section added>
## <…>
```

With no section added, the message says `Sezioni di ops/host/migrate.md introdotte: nessuna`.

#### Several projects on one host

One host can run devloop for several projects, each with its own system user (and agent user),
clone, `state_dir`, `key_dir` with the keys of its set of apps, and service (ADR 0006, R8,
decision D6). The [ops guide](../../ops/README.md) does it with one parameters file per project
and `PROJECT`: the template unit `devloop@.service`, an instance `devloop@<project>` per project
with its parameters in a drop-in, a sudoers of the supervisor per unit, a clone and a `key_dir`
of the supervisor per project, and `check-host.sh` run once per project. The
[devloop command of the host](#the-devloop-command-of-the-host) then wants `--project <project>`
before the subcommand (`devloop --project widget status`). The scripts refuse a
user that another installation of devloop on the host already has, in any role: only the
supervisor is the same for every project. A value written in `params.env` stands with `PROJECT`
too: the host of this repository became the instance `devloop@devloop` keeping its users, its
`key_dir`s and its supervisor's clone written there (#563,
[ops/host/migrate.md](../../ops/host/migrate.md#percorsi-devloop-e-istanza-devloopdevloop-563)).

**One repository, one host.** A repository is served by exactly one dispatcher, on one host.
The lock of `state_dir` (`state_dir/dispatcher.lock`) excludes only the dispatchers of the same
`state_dir`: two services configured on the same `repo` with two `state_dir`s would both act on
its issues and PRs, with double work and markers in conflict. So the host has a **repository
lock** too (decision of the operator, L1 of ADR 0006, section 3.8):

- with `repo_lock_dir` in the overlay ([reference](reference.md#configuration)), `tick` and
  `run` take, without waiting, `<repo_lock_dir>/<owner>--<name>.lock`, owner and name of `repo`
  in lower case, besides the lock of `state_dir`. While another dispatcher on the same repository
  holds it, whatever its `state_dir` or its user, devloop stops with `another dispatcher is running
  on <repo> (repository lock <path> held)`; dispatchers of different repositories run together;
- the kernel releases it when the process ends; a [restart from a new copy](#pin-after-a-merge)
  passes it on open, like the lock of `state_dir`. With the outbox of the publications, the `gh`
  of each GitHub write holds it too while it runs, as it holds the lock of `state_dir`: a
  dispatcher with another `state_dir` does not take over the repository while a publication of
  one that stopped may still be running. `tick --dry-run`, `status`, `cleanup` and `gc` do not
  take it;
- the directory is the host's, the same for every project: `/run/devloop/repos` with the ops
  scripts, created at every boot by `systemd-tmpfiles`, owned by root, mode `3770`, of a group
  (`devloop-repos`) that holds the devloop users of the host and nobody else. The group gives no
  access to the `state_dir`s; the agent users and the supervisor do not enter it. devloop does
  not create it: a `repo_lock_dir` that does not exist stops `tick` and `run`. It opens a lock
  read-only and never through a symlink. A lock that exists is opened as it is, without
  creating or replacing it and with its owner and mode left alone; only a missing one is
  created, readable by the other devloop users;
- devloop has no container for now: R7 of ADR 0006 is suspended, because codex's sandbox does
  not start in a container without `--privileged` (decision of the operator of 2026-11-21, on
  #426), and every project is installed on the host. If a container comes back, it has to mount
  that directory of the host, so that the lock spans the containers and the services of the host;
- it holds **on one host only**: the same repository from two hosts is not excluded. Serving a
  repository from several hosts would need a lease on the tracker (L2 of the ADR), to be weighed
  with the fencing of step 4 of ADR 0001.

Without `repo_lock_dir` devloop holds only the lock of `state_dir`, as before; `check-host.sh`
reports an overlay without it as an error.

#### Local config as an overlay

`.devloop/config.local.toml` holds the project's identities and trust and **the keys the
operator overrides**, for example:

```toml
repo = "brushtyler/devloop"
repo_aliases = ["brushtyler/ssdlc"]
trusted_users = ["brushtyler"]
preflight = "codex-reviewer"
max_open_prs = 3
max_review_rounds = 4

[merge]
mode = "strict"

[pin]
auto = true

[run]
alert_issue = 123

[apps]
key_dir = "~/.ghapps"

[apps.dispatcher]
app_id = 5747835
slug = "brushtyler-devloop-dispatcher"
```

devloop applies it over `devloop/config.toml` of the pinned copy: a table merges key by key
(`[merge]` above keeps `operator_only_paths` of the copy), any other value, a list too, replaces
the one of the copy. A new pin therefore needs no realignment of the config by hand. A key that
`config.toml` cannot have (`bogus = 1`, `[merge] method = "squash"`) stops devloop, and so does
any value the copy's config would refuse. An overlay cannot remove a key of the copy, only
replace it.

Beside it, `.devloop/project.toml` is the [project file](reference.md#project-file)
(ADR 0006, R2), with the same permissions: the facts of the managed repository (`test_cmd`,
`local_tests`, `[tests]`, `language`, `priority_labels`, `[docs.map]`) and the restrictions it adds
(`protected_paths`, `blocked_labels`, sensitive paths and lists, level-0 checks,
`operator_only_paths`). The order is installation < project file < overlay, but a restriction
of the project file only adds to those of the installation and the overlay. Any other key in it
stops devloop, naming the key; the trust keys stay in the overlay, and its `test_cmd` never
enters the default commands of agy: the overlay alone admits it. It must be a regular file of
its own: a symbolic link, or a file with other hard links, stops devloop. Its hash is part of
the policy version, and each start and reload records the configuration in the journal.

Since ADR 0006, R3 the installation's `config.toml` holds none of these keys: this repository's facts
and restrictions are in its project file, whose example is
[`ops/host/devloop/project.toml`](../../ops/host/devloop/project.toml), and the agy commands derived
from its tests in its overlay ([`ops/host/devloop/overlay.toml`](../../ops/host/devloop/overlay.toml)).
Without a project file, or a `test_cmd` in the overlay, devloop stops at startup (`missing
'test_cmd'`), and so does the pin of a copy, whose check loads the configuration. The migration
of a running host, and the order to follow so that the pin after the merge finds the project
file, are in [ops/host/migrate.md](../../ops/host/migrate.md#migrazione-di-r3-su-un-host-attivo).

Since ADR 0006, R6 the installation's `config.toml` has no `repo`, `trusted_users` nor `[apps]`
either: the managed repository, the logins devloop trusts and the project's set of GitHub Apps,
with its `key_dir`, are the operator's, in the overlay of the project's `state_dir`. By default
each repository has its own set of apps, installed on that repository only; whoever installs may
choose instead a set shared between repositories of the same owner served by the same host, with
the limits listed in [Identities of a project](reference.md#identities-of-a-project) (D3 and its
clarification of 2026-11-23, #570). Each project has its own `key_dir` either way, and
devloop's own repository keeps a set of its own; the merger app only where devloop merges (D3,
[GitHub identities](reference.md#github-identities)). This repository's are in
[`ops/host/devloop/overlay.toml`](../../ops/host/devloop/overlay.toml). Without `repo` and
`trusted_users` in the overlay devloop stops at startup, naming the overlay, and so does the pin
of a copy. The overlay of a host gains them before devloop takes a copy of R6
([ops/host/migrate.md](../../ops/host/migrate.md#identità-di-ssdlc-nelloverlay)).

Since #499 the installation's `config.toml` names its agents by role (ADR 0005, P5-3):
`claude-implementer`, which signs with the implementer app, `codex-reviewer`, `agy-reviewer` and,
last in the pool, `claude-reviewer` with Sonnet 5.5, the reserve of agy
([The implementer app and the keys by role](reference.md#the-implementer-app-and-the-keys-by-role),
[Reviewers by provider and the third reviewer](reference.md#reviewers-by-provider-and-the-third-reviewer)).
Its agents declare the apps `implementer`, `claude`, `codex` and `agy`: the overlay of every
project has their `[apps.*]` tables, or devloop stops at startup. An overlay written before,
whose tables or values name the keys `claude`, `codex` or `agy` (`[agents.agy]`, `preflight =
"codex"`, `roles.supervisor = "claude"`), stops devloop at startup with an error that names the
key by role to use and the step of [ops/host/migrate.md](../../ops/host/migrate.md#chiavi-per-ruolo-su-un-host-attivo),
which renames them with the queue empty. `preflight` and `conclave` take a reviewer key, such as
`codex-reviewer`: the same app and model as `codex` before. With
`review_policy.provider_quorum`, which this repository's overlay turns on, a new round of a level 2 PR whose
reviewer agy has every model remembered unavailable is reviewed by `codex-reviewer` and
`claude-reviewer`; with agy available the pair stays `codex-reviewer` and `agy-reviewer`, and
`claude-reviewer` never reviews a PR of claude without a reviewer of another provider beside it.

#### Changes while the loop runs

A running `devloop run` reads `devloop/config.toml` of its copy, the overlay and the
[project file](reference.md#project-file) again before
each tick (#278), and loads them at the first tick and then when their content changed (the hash
of each file), so a change made while the loop was starting is not missed. Each load whose
hashes differ from the last recorded ones leaves a `config` event in the
[turn journal](protocol.md#turn-journal), with the trust keys changed (ADR 0006, T1). Only these
keys take effect without a restart:

- `max_open_prs`, `max_parked_prs` and `max_review_rounds`: the new values apply from the next
  tick, with a line `config: <key> <old> -> <new> from this tick` in the log. The actions already
  running go on and are not interrupted: a higher `max_open_prs` lets the next tick start an
  issue alongside them.
- `[delegations]` (#405, #411, #412, #486): a delegation turned off, `rounds`, `budget`,
  `capacity` or `merge`, is revoked from the next tick (`retry_own_prs` has no effect since #527)
  ([Granting a review round](#granting-a-review-round),
  [Extending the budget envelope](#extending-the-budget-envelope),
  [Escalations to the supervisor](#escalations-to-the-supervisor),
  [Temporary capacity limits](#temporary-capacity-limits),
  [Delegated merge](#delegated-merge)). A temporary capacity limit of the
  supervisor is not a change of the configuration: it applies over the configured value of
  `max_open_prs` or `max_parked_prs` until it expires.
- The operating limits (#980):
  - the times of the turns and of the tests: `agent_timeout_seconds`, `test_timeout_seconds`,
    `agent_command_timeout_seconds`, `agent_stall_seconds`, `agent_stall_action`,
    `conclave_substitute_timeout_seconds`;
  - the limits of attempts and of actions: `max_requested_fix_rounds`, `max_actions_per_tick`,
    `implement_test_retries`;
  - the wait for the CI: `[ci] grace_minutes` and `required_timeout_minutes`;
  - the wait for the restart of the pin: `[pin] restart_max_wait_minutes`, the only key of `[pin]`
    (of `devloop/config.toml`: the overlay sets only `[pin] auto`);
  - the cleanup and the rhythms: the keys of `[gc]`, `[report] interval`, `[notify] interval`,
    `queue_stopped_minutes` and `authorization_cap_notices_per_day`, `journal_max_mib`.

  A new value holds for the actions that start from the next tick, with a line
  `config: <key> <old> -> <new> from this tick` in the log (`config: <table>.<key> …` for a key
  of a table). An action already running keeps the limits it started with: a turn running keeps
  its `agent_timeout_seconds` and its stall check to its end, and in continuous mode
  (`max_parallel_actions` above 1) an action keeps all of these values, for its next turns and
  test runs too, the parallel reviews it starts included. The limits of #278 above are not held:
  a running action reads them as the current tick does, so a delegation turned off is revoked
  for it too. The stop of the service waits for the turns within the limit each started
  with ([The stop waits for the turns running](#continuous-loop)).

**Every other key needs a restart**, including the merge modes (`[merge]`), `[pin] auto` and
`[pin] paths`, the roles, `trusted_users`, the trust, the agents and the models, the reviewers and
the implementers, the identities (`[apps]`), `state_dir`, the commands and the levels of the
tests, `[budget]`, `max_parallel_actions`, the issues of `[run]`, `[report]` and `[direction]`,
`[ci] final_workflow` and the channel of `[notify]`. When one of them changes, the log says
`config: <keys> changed: the change applies only after a restart, the running values stay in use`,
and the loop keeps the value it started with until it is
[stopped and started again](#starting-and-stopping-the-loop) (a
[pin after a merge](#pin-after-a-merge) restarts it too). No rule of trust or merge changes while
the loop runs. After the restart, a move from `[merge] mode = "off"` to `"strict"` or `"auto"`
reaches the PRs already ready whose merge is the operator's from the next tick: devloop removes
their `agent:needs-operator` itself, if no reason is left (#673; [Merge modes](#merge-modes),
[Ready PRs whose merge is the operator's](#ready-prs-whose-merge-is-the-operators)).

A configuration that does not load (a TOML error, an unknown key, a value out of range, an
overlay removed or unreadable) does not stop the loop: the log says
`config: changed but not valid, the previous configuration stays in use: <error>`, the tick goes
on with the previous configuration, and the files are loaded again at their next change. The
overlay must exist when the loop starts: the [launcher](#launcher) passes `--local-config` only
for an overlay it finds, so an overlay created later needs a restart; the same holds for the
project file and `--project-config`. `devloop tick` reads the
configuration at each run, as before.

#### Rollback

Pin the earlier commit again: its copy is reused, checked against the current overlay, and
`current` points back at it, with no fetch needed. The pinned copies are the directories
`.devloop/pinned-<sha12>`: `current` and the `[gc] keep_pins` (default 5) pinned most
recently ([Cleanup of the state directory](#cleanup-of-the-state-directory)). A commit whose
copy was removed is pinned again from `origin`, with a new copy and its smoke test.

```bash
sudo -u devloop -H ls /home/devloop/devloop/.devloop/                  # the pinned-<sha12> copies
devloop pin 1a2b3c4d5e6f   # an earlier sha12, with the devloop command of the host
```

Any pin, by hand or after a merge, also drops a pin requested by a merge and not yet done, so a
rollback is not undone by the next tick. A running `devloop run` keeps the code it started with:
stop it and start it again ([Starting and stopping the loop](#starting-and-stopping-the-loop))
to run the earlier copy. With `[pin] auto = true` the next [merge that requests a
pin](#pin-after-a-merge) pins `origin/main` again: to stay on the earlier copy, set
`auto = false` in the overlay before starting the loop again. For a project with its own
[installation source](#installation-source), going back to the earlier tag also takes back
`SOURCE_REF` and the steps on the host run for the new one: the rollback of
[Un progetto con la sorgente a un tag nuovo](../../ops/host/migrate.md#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**A rollback to a copy before #1159** (the [wait on the limit of the GitHub
API](reference.md#the-limit-of-the-github-api)) needs no step on the files of `state_dir`:

- **What stays.** `api-limit.json` and `api-limit.lock` stay as they are: the earlier copy
  neither reads nor writes them, nor removes them. The cursors of `devloop watch`
  (`watch-state.json`, or the file of `--state`) and of the reader of the events of `devloop
  run` (`run-watch-state.json`) have the same format in both copies: a round stopped by the
  limit did not move them past the latest complete round, so the earlier copy reads again from
  there, and an operator's command written before the limit, a `/devloop hold` included, is
  reported by its first round that GitHub answers, once.
- **The wait in the earlier copy.** It does not wait for the end of an episode still running:
  its calls go to GitHub, and a refusal for the limit is a failure as before #1159, a failed
  round of `devloop watch` (`round failed (rate limit)`, the cursor kept, the `watch error:` line
  at the third in a row) and a failed tick of `devloop run`, with the backoff of 1 minute after
  the first and 5 after the second, and the third failed tick in a row stops the loop at once
  with code 4 and an alert ([Continuous loop](#continuous-loop)). To keep such ticks from stopping the loop, start it
  again on the earlier copy after the end of the wait, which `run.log` records in its line
  `refused by the <kind> limit of the GitHub API; … until <end>`.
- **What to check.** In the log of the earlier copy, no line that names `api-limit`; in the
  first round of `devloop watch` that does not fail, the commands written during the wait; the
  holds in force ([Holding a merge](#holding-a-merge)) as before the rollback.
- **Pinned again after it.** The copy with #1159 reads the episode left in `api-limit.json`:
  one whose end has passed holds nothing, and its first call that succeeds ends it (`calls
  resumed after …`); one still running holds the calls until its end, as before the rollback.
  The cursors moved by the earlier copy are read as they are, and what it reported is not
  reported again.

**A rollback to a copy before #1161** (the [checkpoints of the paginated
reads](reference.md#the-checkpoints-of-the-paginated-reads)) needs no step either: the earlier
copy leaves the pagination to `gh` and ignores `api-pages/` and `api-pages.lock`; pinned again,
this copy resumes a checkpoint younger than two hours, and drops the older ones. **A rollback
to a copy before #1218** needs none either: the earlier copy reads the GraphQL pages without a
checkpoint, never resumes those of this copy, and removes them as any stale checkpoint, once
older than two hours.

`tests/test_devloop_api_limit.py` (`RollbackTests`) reproduces this sequence, with the cursor
read at each start of the earlier copy by its reader, frozen in `tests/helpers/legacy_watch.py`:
a cursor that reader rejects fails the test.

#### Pin after a merge

With `[pin] auto = true` (default `false`: the operator's decision), after a merge done by
devloop ([merge modes](#merge-modes)) whose diff touches `devloop/`, `core/` (which devloop
imports since #365) or a file of
`sensitive_path_lists` (those of the running configuration), devloop records the request in
`.devloop/pin-pending.json` (only when the [installation's source](#installation-source) is
the managed repository: with `source` set the pin after a merge is off). The next tick, before
planning, runs `pin origin/main` (the
`base_branch` of `origin`). If the pin succeeds, `run` and `tick` start again from the new copy
with the same arguments: configuration, policy and dispatcher load again, and the lock stays
held across the restart, so no other dispatcher can start in between. If the pin fails before it
resolves the commit (the fetch of `origin`, another pin running), the tick
stops with `auto-pin of origin/main failed, the pinned copy is unchanged: <reason>`, `current`
stays as it was, and the request stays: the next tick tries again (`run` counts it as a
[failed tick](#continuous-loop), with its backoff; `tick` exits with it). A copy that fails its
checks once the commit is resolved is not a failed tick (see below). With `auto = false` a merge
requests nothing, and a request left from before is ignored.

A merge devloop did not make (#430), such as a PR of `operator_only_paths` or one the operator
merges by hand, requests the pin too. At each tick, before reading the request (not in
`tick --dry-run`), devloop fetches `origin/main` and compares its head with the head the last
tick saw, recorded in `.devloop/pin-base.json` (the first time, with the commit of
`current`). When it advanced with changes to the same paths, the log says `auto-pin:
origin/main advanced to <sha12> with <N> changed files of the installation (<files>): pin
requested`, and the pin follows with the same rules as above (`auto-pin of origin/main after the
advance of origin/main to <sha12>`). An advance that touches none of them requests nothing; nor
does one whose head `current` already holds, nor one seen while a request is pending (the
request of devloop's merge stays). The head is recorded as seen also when the copy is then
refused by the smoke test, so a refused commit is not tried again until `origin/main` advances.
A fetch that fails is logged (`auto-pin: the advance of origin/main not checked, next tick:
<reason>`) and the tick goes on. With `auto = false` nothing is fetched or recorded.

`devloop status` says when the pinned copy it runs from (the one `current` points at, through the
[launcher](#launcher)) differs from `origin/main`, as last fetched, in those paths: `pinned copy:
pinned-<sha12> (<sha12>) is behind origin/main (<sha12>, as last fetched) in <N> files of the
installation: <files>` (`is not an ancestor of` for a copy of a commit off the branch). It says
nothing when the copy is up to date in those paths, or when devloop runs from a checkout.

In the [continuous mode](#continuous-mode) of `devloop run` (#301) the pin does not wait for
the running actions. The next tick runs `pin origin/main` at once, smoke test included, and
moves `current`; the actions already running, and those the tick and the next ones start, run
with the code the process loaded, as they would without `[pin] auto`. While the restart is
pending no new implementation (`implement`, the long action) starts (#342): a ready issue waits
for the new copy, without taking a slot of `max_open_prs` or `max_actions_per_tick` from the
other actions, while the short actions (review, fix, sync, merge, readiness checks) still
start, so that devloop reaches on its own a moment without long actions and restarts soon. The
log says `restart from pinned-<sha12> deferred`, and each tick while actions run says
`restart to <sha12> pending since <time> (<N> running): no new implement until the restart`;
`devloop status` shows the same line.
The restart from the new copy happens at the first tick at which nothing runs, from the copy
`current` points at then (a pin by hand meanwhile counts; when that is the running copy, no
restart). A further merge that requests a pin while the restart waits pins again, and the
restart goes to the newer copy; the wait keeps counting from the first pin. After
`[pin] restart_max_wait_minutes` (default 30; 0 drains at once) of a pending restart, the last
resort, no new action starts, the log says `… (<N> running): over [pin] restart_max_wait_minutes
(<M>), no action starts until the restart`, and the restart follows the end of the running ones. The fetch of the pin waits for
the fetches of the running actions, and they for it. With one action at a time
(`max_parallel_actions = 1`) and in `devloop tick` nothing runs between ticks, so the pin
restarts at once, as above.

A copy refused by the [smoke test](#pin) is not a failed tick: the request is dropped, `current`
stays on the previous copy, the log says `auto-pin of origin/main refused, the pinned copy is
unchanged and the request is dropped: <reason>`, and the tick plans and runs its actions from
the running copy, so `run` goes on. With `[run].alert_issue` the dispatcher comments on that
issue once per refused commit (its commit and failed step; the error stays in the local log),
recorded in `.devloop/pin-alerted.json`; a comment that cannot be published is only
logged. The next merge that requests a pin, or the next advance of `origin/main` that touches
the installation, tries again, on the new `origin/main`.

The same holds for a copy that fails the checks before the smoke test (#453): a required file
missing, the import, or the configuration with the overlay and the project file (such as
`config: missing 'test_cmd'` when the project file is not on the host yet). The log says
`auto-pin of origin/main failed the checks, the pinned copy is unchanged and the request is
dropped: the copy of <sha12> failed the checks: <reason>`, the tick plans and runs its actions from
the running copy, and `run` counts no failed tick. The alert on `[run].alert_issue`, once per
commit (`pin-alerted.json`), gives the commit and the first line of the reason, with each
absolute path reduced to its last name. The commit is not tried again at each tick: only a new
commit of `origin/main` that touches the installation, or a pin by hand (`devloop pin`), after
fixing the cause, tries again. When `origin/main` advanced while the tick ran, between the check
of its advance and the fetch of the pin, the next tick requests the commit that failed: the
auto-pin finds it in `pin-failed.json` and drops the request without checking it again (the log
says `the auto-pin of <sha12> already failed (<reason>): not tried again …`), with no second alert.

Both alerts, of the smoke test and of the checks, carry a `pin` record: the commit, the branch,
the time and the reason the alert shows. The [daily summary](#daily-summary) lists them under
`Failed auto-pin` (`Pin automatico non riuscito` in Italian), so the summary says on which day the running copy stayed behind
and why. Without `[run].alert_issue` there is no alert, and the summary does not show it.

A failure after `current` moved to the new copy (the removal of the request, the record of the
pin's time, the cleanup of old copies) is only logged: the pin stands and the process starts
again from the new copy. A request that could not be removed makes the next tick pin the same
commit again, reusing its copy.

The last auto-pin refused by the checks or by the smoke test is recorded in
`.devloop/pin-failed.json`, and `devloop status` shows it next to the line of the copy
behind `origin/main`: `auto-pin failed at <time>: origin/main at <sha12> is not pinned, the running
copy stays: <reason>; a new commit of origin/main or a pin by hand (devloop pin) tries again`.
Any successful pin, automatic or by hand, removes it.

#### Step on the host

A PR whose code needs a step on the host before it is pinned (#462), such as a new table of the
project file or of the overlay, declares it (what the operator must do on the repository instead
is an [operator step](#operator-steps)): implementer and fixer return `host_step` in their
structured output (a short text with a reference to the document of the step, such as a section
of `ops/host/migrate.md`; empty when there is none), the PR description shows it under
"Step on the host" ("Passo sull'host" in Italian), and the reviewer checks it (#473): a declaration is needed when, and only
when, the pinned code cannot run as intended without a file in the `state_dir`, a key or table
of the project file or of the overlay that is required, or a command run as root or on the
service; a change only to the documents of `ops/host/`, or an optional key or table with a
default, needs none. Since #531 the reference names a section of `ops/host/migrate.md` or a
script of `ops/host/`, which the PR adds or updates when none describes the step yet, never free
commands: the reviewer verifies that it exists on the head of the PR and describes the step, and
a needed declaration whose reference does not counts as missing. After the merge the operator
launches the agent of the host (`ops/host/start-role.sh host`,
[runbook](roles/host.md)), which runs only that section or script, as `main` has it. A missing
declaration is a blocking finding, a superfluous one only a non-blocking finding. The latest
declaration holds: the PR's, or that of its latest fix. As for the
[operator steps](#operator-steps) (#875), a fix that changes the step says so in its comment, one
that withdraws it writes that the PR no longer declares a step and that the section of the
description no longer holds, and devloop rewrites the section "Step on the host" of the
description and its own marker with the declaration of the fix; the alert after the merge quotes
the step in force, that of the latest fix.

devloop merges such a PR as any other: the queue does not stop. With `[pin] auto = true`,
though, the merge does not request the pin. Before merging, devloop records a hold of the
auto-pin in `.devloop/pin-held.json` (a hold that cannot be recorded stops the merge), and
after the merge it comments on `[run].alert_issue` with the step and adds `agent:needs-operator`
to the issue the PR closes; with `[pin] auto = false` only the alert and the label. A merge that
fails may still have happened (a timeout of `gh pr merge` loses GitHub's answer): its hold stays,
marked uncertain, and at the next tick devloop reads the PR. Merged, the hold stays and the alert
and the label follow then (`auto-pin: #<N> was merged despite the error: …`); not merged, the hold
goes (`auto-pin: #<N> was not merged: its hold of the auto-pin goes`). Each hold names its merge
attempt, and the tick settles only the hold of the attempt it read the PR for: when the merge
worker of `run` merges the same PR again meanwhile, the hold of that new attempt stays, even if
it too is uncertain, until a later tick reads the PR for it. The auto-pin reads the
hold again once it has resolved `origin/main`: a merge that the merge worker of `run` makes
while a pin is fetching writes its hold first, so a commit that contains it is never pinned.
While the hold stays, no auto-pin runs, of that commit nor of later ones:
a pending request (of a later merge, or of an advance of `origin/main`) waits, and the log says
`auto-pin of origin/main held: the step on the host of #<N> waits for the operator, who pins by
hand after it (devloop pin, or devloop --project <name> pin on a host with several projects)`;
`devloop status` shows `auto-pin held: …` and, for each hold, its
PR, its merge commit, whether its alert went out, and its step. The warnings and the alert name
the [devloop command of the host](#the-devloop-command-of-the-host) (#588), which the ops guide
installs. The operator does the
step with the loop stopped, then pins by hand (`devloop pin origin/main` with that command, or
through the [launcher](#launcher)): that pin releases, under the lock of the pins, the holds whose merge the
pinned commit contains (`auto-pin resumed: the hold after the step on the host of #<N> is
released`) and drops the pending request, and the auto-pin resumes with the next merge. A hold
whose merge the pinned commit does not contain, such as after a rollback to an older commit or
for a merge that landed during the pin, stays (`auto-pin held: the pinned commit does not
contain the merge of #<N>; …`), until a pin by hand of a commit that contains it. Only the merge
commit counts, never the head of the PR, which a commit without the merge may contain: devloop
reads it on GitHub (`mergeCommit`) at each tick for every hold that does not know it yet, alerted
or not, and until then the hold stays after any pin by hand (`auto-pin held: the merge commit of
#<N> is not known yet …`; pin by hand again once `devloop status` shows it). A hold that names no
PR (a `pin-held.json` that cannot be read) goes with any pin by hand.

A merge devloop did not make (#473), such as the operator's merge on GitHub of a PR in
`agent:needs-operator`, holds the auto-pin too. At each tick, after it has looked at
`origin/main` (`observe`), and again once an auto-pin has resolved its commit, devloop reads on
GitHub the PRs merged by each commit of the first-parent line of `origin/main` that neither the
pinned copy nor its last look contains (`.devloop/pin-scanned.json`; with neither, it
starts from the head it sees). A devloop PR, recognised by its branch and its marker, whose
latest declaration (of the marker or of a fix its implementer recorded) is not empty gets a hold
with the merge commit GitHub reports for the PR (for a rebase, its last commit, even when the
scan met the PR on an earlier one), and the alert says `La PR #<N> è stata mergiata fuori da devloop`. When
the PRs of the commit about to be pinned cannot be read, nothing is pinned and the log says
`auto-pin of origin/main waits for the next tick, the pinned copy is unchanged: …`.

Each hold records whether its alert went out (`alerted` in `pin-held.json`, and `commented` for
the comment alone). A comment or a label that failed, or a process stopped between the merge and
the alert, is tried again at each tick until it goes out, without repeating the part that did; a
hold whose PR turns out closed without merge goes. With no `[run].alert_issue` there is nothing to
publish, and the alert counts as gone out after the label.

At the start of `tick` and `run`, and at each reload of `run`, devloop checks the tables of the
project file that change its behaviour (`[prompts]`, `[tests]`): when the running copy reads one
of them and neither the project file nor the overlay sets it, the log says `config: this copy
reads [prompts], [tests] from the project file, and the configuration has none: devloop runs
without them; add them to the project file`, followed by one line for each effect, and the
dispatcher comments once on `[run].alert_issue` for each set of missing tables, with the same
effects (recorded in `.devloop/project-tables-alerted.json`, forgotten once none is missing).
The copy still starts. The effects tell what is degraded from what is not (#1172):

- without `[prompts]`, the prompts lack the data of the project;
- without `[tests]`, with `local_tests = "full"` (or `"none"`) the local tests do not change,
  since they need no selection; with `local_tests = "changed"` the line says that it falls back
  to `"full"`: the whole `test_cmd` runs, no test is lost, only time;
- without `[tests]`, for the CI logs: with `ci_rerun_unrelated = true` it says that the rerun is
  off, so a failure of the CI always takes a round, and that the summary of the CI has no suite
  lines; with it already off, only the summary.

The modes named are those the configuration asks for: the fallbacks, and the thresholds and
checks of the merge, are the same as without the warning. At a reload of `run` these effects
are those of the next start: `local_tests`, `ci_rerun_unrelated` and `[tests]` change only
after a restart. When the modes in use differ from them (for example `[tests]` removed while
`local_tests = "changed"` runs with its selection), one more line says that the effects apply
only after a restart and names the values still in use until then.

devloop may import only the Python standard library, itself and the `core` package, and a test
enforces this (`tests/test_devloop_boundary.py`). [ADR 0001](../adr/0001-prodotto-unico-fasi-su-tracker.md) kept
devloop and the SSDLC engine in one repository and allowed reuse of the engine's code only through
`core`, pure functions that import no engine module ([Architecture](../architecture.md#future-core-package));
the engine left `main` with [ADR 0007](../adr/0007-da-ssdlc-a-devloop.md), and `core` stayed.

## Limits

- **Merge off by default.** A human merges every PR unless the operator chooses another
  [merge mode](#merge-modes), or delegates the merge to the supervisor
  ([Delegated merge](#delegated-merge)).
- **Identities need apps.** An agent without a GitHub App publishes through the operator's `gh`
  login, and then cannot submit a native review of a PR opened with that same login.
- **Trust comes from labels and identities.** Only issues whose `agent:ready` label was added by
  a user in `trusted_users` start (or by the supervisor's app, on issues of trusted users and of
  devloop's apps, see [Labels from the supervisor](#labels-from-the-supervisor)), only comments by those users reach the prompts, and markers are
  read only from the identity that may write them (see GitHub identities). Labelling approves the issue's title and body as they are: if someone outside
  `trusted_users` changes them later (or in the same second, since GitHub timestamps cannot
  order the two), implementation, review and fixes stop at
  `agent:needs-operator` until a trusted user adds `agent:ready` again. Issue text is still model
  input: do not label untrusted content.
- **Failures escalate immediately.** A timeout or a transient error of an agent, `gh` or `git`
  goes to `agent:needs-operator` rather than being retried. The exceptions are an unavailable
  model (quota exhausted, rate limit, or a model the CLI no longer knows, such as one agy
  retired, #763) of an agent with [fallback models](reference.md#fallback-models), which runs
  the turn again on the next one, the push of a branch ([Transient errors of the
  push](#transient-errors-of-the-push), #645) and a read of GitHub with `gh` that fails for a
  transient error of the server, repeated twice within the time of the step
  ([reference](reference.md#github-identities), #1081). A step whose publication a GitHub
  error stops after its commit keeps that commit for the retry, which publishes it without a new
  turn ([A GitHub error during the publication](#transient-errors-of-the-push), #1160). The uncommitted work of an implementation or a fix that timed out is saved, never
  committed, and given back to the retry of the same step
  ([Failed agent turns](protocol.md#failed-agent-turns)).
- **Single host.** One dispatcher runs at a time. With `max_parallel_actions = 1` (the
  default) a tick runs its actions one at a time; above 1, actions on different issues and PRs
  run in threads of that one process ([Parallel actions](reference.md#parallel-actions)), and in
  `devloop run` without waiting for the end of the tick ([Continuous mode](#continuous-mode)).
- **`devloop watch` compares states.** Each round compares what it reads with the latest
  successful round, so a change undone between two reads (a label added and removed, an issue
  opened and closed, a CI that fails and passes again on the same head, an `agent:ready` removed
  and added again by someone else on an external issue) is not reported.
  Comments and reviews have persistent ids: each one still there at the next read is reported.
  The state is saved before the lines are delivered, so an interruption in between (the watcher
  killed, an `--exec` command that fails) loses those lines rather than repeating them. The
  [checkpoints of the paginated reads](reference.md#the-checkpoints-of-the-paginated-reads)
  (#1161, #1218) do not change this: they make a read stopped in the middle of its pages complete when
  asked again, with no page lost or repeated, but never move the state nor deliver a line.
- **`gh` compatibility.** Every read and write goes through `gh api`, REST or GraphQL, so
  devloop does not depend on newer porcelain flags such as `gh pr checks --json`, nor on the
  `--json` fields a `gh` knows (#211: `gh issue view --json stateReason` is newer than `gh`
  2.46). The reads that were porcelain commands (`gh issue list/view`, `gh pr list/view`,
  `gh label list`) are GraphQL or REST queries that give their callers the same fields, and the
  merge and the labels are written with REST (#1159): only `gh api` prints the headers of the
  answers, where GitHub declares the wait of a [limit of its
  API](reference.md#the-limit-of-the-github-api). The logs of GitHub Actions too: the jobs and
  the REST log of each one (`GET /repos/<repo>/actions/jobs/<id>/logs`), of which devloop keeps
  the failed steps, in place of `gh run view --log` and `--log-failed`.
  For commit statuses the aggregate state counts, including contexts beyond the first page.
  Of the check runs with the same name and app (a re-run of the workflows starts a new suite,
  and the old run stays on the commit) only the most recent counts: the greatest `started_at`
  and, on a tie, the greatest id, as GitHub does in a PR's rollup. A superseded run still
  `in_progress` does not keep the CI pending, an old failure does not fail it, and the failed
  run ids (the logs sent back to the implementer) come only from the latest runs (#221).
