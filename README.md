# devloop

**devloop** is for teams and maintainers who run a repository on GitHub and want AI agents to build changes without giving up control. Hand off GitHub issues to AI agents and get back pull requests that other agents have reviewed and whose tests have passed, while every decision that matters stays yours. Which issues to hand off, trust-policy changes, limit extensions, and (by default) merges remain under the explicit authority of an operator.

Each issue goes through an implementer agent, independent reviewers, and fix rounds, with evidence recorded on GitHub. Supported agent CLIs: **Claude Code (`claude`)**, **OpenAI Codex (`codex`)**, and **Antigravity (`agy`)**; devloop requires at least two agents from different providers ([author and reviewer independence](docs/devloop/reference.md#author-and-reviewer-independence)). This repository is devloop's source: an installation on another repository pins one of its release tags (`SOURCE_REPO=brushtyler/devloop`, see the [quick start for a new project](docs/devloop/quickstart.md)).

## How an issue becomes a merged PR

State lives on GitHub in `agent:*` labels and hidden comment markers. Independent reviewers never see which agent authored a PR, and every decision point reserved to the operator is marked below.

```mermaid
flowchart TD
    start(["Operator: add agent:ready<br/>(or supervisor on authorized issue)"])
    ready["Readiness check<br/>(optional preflight)"]
    impl["agent:working<br/>Implementer in fresh worktree + local tests"]
    pr["agent:review<br/>Independent reviewer(s) + CI"]
    fix["agent:changes<br/>Implementer fixes findings or CI failures"]
    rtm["agent:ready-to-merge<br/>Required approvals + green CI + policy receipt"]
    merge{"Merge mode"}
    human(["Operator: merge PR<br/>(default: mode = off)"])
    auto["devloop merges PR<br/>(strict / auto, under merge directives)"]
    esc(["Operator: agent:needs-operator<br/>Escalation waiting for decision or unblock"])

    start --> ready
    ready -->|ready| impl
    ready -->|"gaps or decision needed"| esc
    impl -->|"local tests pass"| pr
    impl -->|"blocked or failure"| esc
    pr -->|"request_changes or CI fails"| fix
    fix -->|"pushed + local tests pass"| pr
    fix -->|"blocked or failure"| esc
    pr -->|"needs_operator, round limit, or failure"| esc
    pr -->|"all required approvals + green CI"| rtm
    rtm --> merge
    merge -->|"off, operator-only path, or hold"| human
    merge -->|"strict / auto"| auto
```

If `main` advances and creates merge conflicts on a PR in `agent:review` or `agent:ready-to-merge`, the implementer syncs the branch and returns it to `agent:review`. When an escalation stops at `agent:needs-operator`, the operator decides or unblocks it with a `/devloop` command (see [When something goes wrong](#when-something-goes-wrong)). For the full rules, see [The loop](docs/devloop/guide.md#the-loop) and [Merge modes](docs/devloop/guide.md#merge-modes).

## What you control

Start work by adding `agent:ready` to an issue. Steer an active issue or PR by posting a `/devloop` command on the first line of a GitHub comment, for example:

```text
/devloop fix
Keep the existing error message when the project file is missing.
```

### Labels

| Label | Purpose |
|---|---|
| `agent:ready` | Admits an issue to the loop (added by a trusted user, or by the supervisor on authorized issues) |
| `agent:working` | Implementer is working on the issue in a fresh worktree |
| `agent:review` | PR is open for independent review and CI |
| `agent:changes` | Reviewer requested changes or CI failed; waiting for a fix round |
| `agent:ready-to-merge` | Required approvals and green CI are in place; ready to merge |
| `agent:needs-operator` | Work stopped for an operator decision or escalation |
| `agent:merge-hold` | Blocks automatic or delegated merge, and new reviews and fixes, until released ([Holding a merge](docs/devloop/guide.md#holding-a-merge)) |
| `agent:needs-supervisor` | Non-critical escalation routed to the supervisor in `auto` mode ([Escalations to the supervisor](docs/devloop/guide.md#escalations-to-the-supervisor)) |

### Commands

| Command | Purpose |
|---|---|
| `/devloop approve` | Records an explicit operator decision on an issue, including trust-policy changes ([Changes to the trust policy](docs/devloop/guide.md#changes-to-the-trust-policy)) |
| `/devloop fix` | Requests a targeted fix on a PR in `agent:review` or `agent:changes` ([Fix requested](docs/devloop/guide.md#fix-requested-by-the-operator-or-the-supervisor)) |
| `/devloop rereview` | Requests a new review of the same commit without code changes ([Resuming after `needs_operator`](docs/devloop/guide.md#resuming-after-a-needs_operator-verdict-without-code-changes)) |
| `/devloop retry` | Re-runs the failed step recorded by an escalation without counting a round ([Commands on escalations](docs/devloop/guide.md#commands-on-escalations-to-the-operator)) |
| `/devloop grant-round <reason>` | Grants one extra review round to a PR at the round limit ([Commands on escalations](docs/devloop/guide.md#commands-on-escalations-to-the-operator)) |
| `/devloop accept-defaults` / `/devloop decide <decisions>` | Resolves readiness-check gaps and returns the issue to the queue ([Commands on escalations](docs/devloop/guide.md#commands-on-escalations-to-the-operator)) |
| `/devloop hold <reason>` / `/devloop release` | Holds or releases automatic merge, and the PR's new reviews and fixes, in `auto` mode ([Holding a merge](docs/devloop/guide.md#holding-a-merge)) |
| `/devloop hold-merge <reason>` | Holds only the merge, automatic and delegated, while the PR's reviews, fixes and CI go on, in `auto` mode; `/devloop release` releases it ([Holding a merge](docs/devloop/guide.md#holding-a-merge)) |

Full command rules, merge modes, and role delegations live in the [operator guide](docs/devloop/guide.md) and the [reference](docs/devloop/reference.md).

## Set up devloop on a new project

Create a parameters file for your project from `ops/params.env.example` using parameter names rather than hard-coded host paths:

```bash
REPO=<owner>/<repo>
PROJECT=<project>
SOURCE_REPO=brushtyler/devloop
SOURCE_REF=<tag>
APP_PREFIX=<prefix->
STATE_DIR=<state_dir>
```

Then follow the [quick start for a new project](docs/devloop/quickstart.md):

1. **Set project parameters** using the block above — [1. Parameters](docs/devloop/quickstart.md#1-parameters).
2. **Prepare the host and users** (`DEVLOOP_USER`, `AGENT_USER`, clones, and `$STATE_DIR`) — [2. Host](docs/devloop/quickstart.md#2-host).
3. **Create and install GitHub Apps** from `ops/github/apps/` and store their keys in `$DEVLOOP_KEY_DIR` — [3. GitHub Apps](docs/devloop/quickstart.md#3-github-apps).
4. **Write the project file and local overlay** in `$STATE_DIR` (`trusted_users`, test command, review policy, merge mode) — [4. Project file and overlay](docs/devloop/quickstart.md#4-project-file-and-overlay).
5. **Install and log in the agent CLIs** under `$AGENT_USER` — [5. Agent user and CLI logins](docs/devloop/quickstart.md#5-agent-user-and-cli-logins).
6. **Pin the release tag** (`SOURCE_REF`) so devloop runs from a read-only copy — [6. First pin](docs/devloop/quickstart.md#6-first-pin).
7. **Configure optional roles** (supervisor and coordinator) — [7. Supervisor](docs/devloop/quickstart.md#7-supervisor).
8. **Verify the host and start the service** — [8. Checks](docs/devloop/quickstart.md#8-checks) and [9. Start](docs/devloop/quickstart.md#9-start).

For a fresh VM or multiple projects on one host, see the [ops guide](ops/README.md) (in Italian).

## When something goes wrong

When devloop hits a failure, a round limit, or a decision reserved to the operator, it adds `agent:needs-operator` and posts a comment stating the cause and which command applies. For example, to allow one more review round on a PR at the limit:

```text
/devloop grant-round The previous round resolved the blocking findings; one final check is needed.
```

| Situation | How to unblock |
|---|---|
| Failed turn, sync, or push (`tool_failure`, `sync_failed`, `push_failed`) | Comment `/devloop retry` to re-run the failed step without counting a round ([Commands on escalations](docs/devloop/guide.md#commands-on-escalations-to-the-operator)) |
| PR reached `max_review_rounds` (`round_limit`) | Comment `/devloop grant-round <reason>` to grant one extra round ([Commands on escalations](docs/devloop/guide.md#commands-on-escalations-to-the-operator)) |
| Known fix needed on a PR in `agent:review` or `agent:changes` | Comment `/devloop fix` with the requested changes ([Fix requested](docs/devloop/guide.md#fix-requested-by-the-operator-or-the-supervisor)) |
| Resolved a `needs_operator` verdict without code changes | Comment `/devloop rereview`, remove `agent:needs-operator`, and set `agent:review` ([Resuming after `needs_operator`](docs/devloop/guide.md#resuming-after-a-needs_operator-verdict-without-code-changes)) |
| Readiness check found gaps (`preflight_default`) | Comment `/devloop accept-defaults` or `/devloop decide <decisions>` ([Commands on escalations](docs/devloop/guide.md#commands-on-escalations-to-the-operator)) |
| Pause or resume the whole project on the host | Run `devloop --project <PROJECT> pause` and `devloop --project <PROJECT> resume` ([The pause of the operator](docs/devloop/guide.md#the-pause-of-the-operator)) |

## Status and limits

What devloop guarantees and what it does not:

- **At least two agents from different providers are required.** One implements and another reviews; devloop does not work with a single agent ([author and reviewer independence](docs/devloop/reference.md#author-and-reviewer-independence)). This is a design choice for independent review that the project owner may relax on request: if you have one agent and want to use devloop, [open an issue](https://github.com/brushtyler/devloop/issues) with your case.
- **Agent reviews do not replace operator judgment.** Independent reviewers check diffs, tests, and evidence, but trust-policy changes, reserved decisions, and (by default) merges stay with the operator. Issue text is model input: never label untrusted content with `agent:ready` ([Limits](docs/devloop/guide.md#limits)).
- **Merges are explicit by default.** devloop leaves every merge to a human unless the operator enables a [merge mode](docs/devloop/guide.md#merge-modes) or the supervisor's [delegated merge](docs/devloop/guide.md#delegated-merge).
- **Single Linux host, Python 3.11+.** devloop runs on a single Linux host, with Python 3.11 or later, the minimum supported version, using only the Python standard library. It is not a distributed scheduler, and one repository must never be configured on two hosts.
- **Cost accounting is partial.** Claude reports CLI estimates; subscription CLIs such as Codex and Antigravity do not report a cost, and OpenRouter is not a supported backend (see [#43](https://github.com/brushtyler/devloop/issues/43) and [#14](https://github.com/brushtyler/devloop/issues/14)).
- **Active on this repository and installable on others.** devloop develops this repository itself (`ops/host/devloop/project.toml` is its project-file example) and serves other repositories pinned to a release tag ([quick start](docs/devloop/quickstart.md)). Open work is tracked in [GitHub issues](https://github.com/brushtyler/devloop/issues).

<a id="components"></a>

## Documentation by audience

The codebase consists of `devloop/` (the dispatcher) and `core/` (pure budget validators).

| Audience | Documents | Covers |
|---|---|---|
| **Operator** | [Operator guide](docs/devloop/guide.md), [Reference](docs/devloop/reference.md), [devloop index](docs/devloop.md) | Daily loop, labels, `/devloop` commands, merge modes, escalations, configuration keys, review levels, identities |
| **Installer & host ops** | [Quick start](docs/devloop/quickstart.md), [Ops guide](ops/README.md) (IT), [Host migrations](ops/host/migrate.md) (IT) | New project setup, VM installation, multi-project hosts, GitHub Apps, host steps |
| **Roles** | [Supervisor](docs/devloop/roles/supervisor.md), [Host agent](docs/devloop/roles/host.md), [ADR 0002](docs/adr/0002-ruoli-e-responsabilita.md) (IT) | Role boundaries, responsibilities, and operational runbooks |
| **Developers** | [Development guide](docs/development.md), [Self-hosting](docs/self-hosting.md), [Architecture](docs/architecture.md), [Protocol](docs/devloop/protocol.md), [AGENTS.md](AGENTS.md) (IT) | Components (`devloop/`, `core/`), self-hosting, ports and adapters, tests, CI, markers and records, agent rules |
| **Decisions** | [ADR index](docs/adr/README.md) (IT) | Architecture decision records in force |

## Developing devloop

devloop is developed by devloop itself under the project owner's direction (issues, priorities, ADRs, and reserved merges), implementing, reviewing, and merging its own code from a pinned copy. See [How devloop develops itself](docs/self-hosting.md) for the model, safeguards, and limits.

Read the [development guide](docs/development.md): the test suite (`scripts/run-tests.py`) and how to run a single module, the documentation tests, the CI, and the `[docs.map]` rule that keeps documents in step with the code.

```bash
python3 scripts/run-tests.py                             # the whole suite, what CI runs
python3 -m unittest discover -s tests -p 'test_name.py'  # a single module
```

Agents contributing to this repository follow [AGENTS.md](AGENTS.md). Vulnerabilities are reported privately via [SECURITY.md](SECURITY.md), never in an issue.

## License

Apache-2.0
