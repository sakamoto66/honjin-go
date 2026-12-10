<p align="center">
  <img src="assets/honjin-icon.png" alt="honjin-go icon" width="220">
</p>

<h1 align="center">honjin-go</h1>

<p align="center">
  Delegate multiple development tasks in parallel to a team of AI coding agents—so you can focus on spec decisions.<br>
  (Works with Claude Code, Antigravity, and OpenCode inside <a href="https://github.com/herdrdev/herdr">herdr</a>.)
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/CLIs-Claude%20Code%20%7C%20Antigravity%20%7C%20OpenCode-6E40C9" alt="Supported CLIs: Claude Code | Antigravity | OpenCode">
  <img src="https://img.shields.io/badge/OS-Linux%20%7C%20macOS-4EAA25" alt="OS: Linux | macOS">
</p>

<p align="center">
  English | <a href="README.ja.md">日本語</a>
</p>

## Table of Contents

- [What You Can Use It For](#what-you-can-use-it-for)
- [How It Works in Practice](#how-it-works-in-practice)
- [Overview](#overview)
- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [Roles](#roles)
- [Report UI](#report-ui)
- [Permissions and safety](#permissions-and-safety)
- [License](#license)

## What You Can Use It For

1. **Run multiple tasks in parallel with independent PRs**: Isolate bug fixes, feature work, and documentation updates into per-squad git worktrees (`~/.honjin-wt/`) so tasks move forward simultaneously and produce separate pull requests.
2. **Delegate end-to-end from spec checks to independent review, testing, and PR creation**: `lead` handles spec clarification, task splitting, integration, and verification (implementing only small missions itself), while an independent `review` worker (uninvolved in implementation) reviews against the spec—letting you focus on spec decisions and final merges.
3. **Research, design, and artifact comparison without code changes (`--no-worktree` + Report UI)**: For technical investigations, design docs, or HTML/image artifacts that do not modify code, `pm` can spin up a `--no-worktree` squad and surface reports and artifacts in the local Report UI (`127.0.0.1`).
4. **Mix CLIs and models by role (`--type` / `--model`)**: Combine Claude Code (`claude`), Antigravity CLI (`agy`), and OpenCode (`opencode`) inside one `honjin`—for example, using a stronger model for architecture and review and a faster model for routine tasks.
5. **Capture out-of-scope issues discovered along the way**: Any off-mission issues spotted during implementation or research are logged by `pmo` as local issues (`HJ-N`) so nothing gets dropped. You pick and approve only the ones you want promoted to GitHub Issues.

## How It Works in Practice

<p align="center">
  <img src="assets/honjin-workflow.png" alt="honjin-go parallel development workflow illustration" width="760">
</p>

For example, when you tell `pm` *"Fix these 3 GitHub issues in parallel and open a PR for each,"* the workflow runs in five steps:

1. **Team setup**: `pm` creates three squads, each with its own dedicated herdr workspace and git worktree.
2. **Spec confirmation only when needed**: When a decision affects user-visible behavior, `pm` sends a brief plain-text notice telling you which herdr workspace/pane is waiting (without re-asking the question or opening a question UI in the `pm` pane), and you answer directly in the corresponding squad's `lead` pane.
3. **Parallel implementation, independent review, and test verification**: Inside each squad, `lead` coordinates implementation workers (or, for small work, implements it alone) and an independent `review` worker to verify and integrate the changes. Any out-of-scope issues noticed along the way are recorded by `pmo` as `HJ-N`.
4. **PRs and reports delivered**: Each squad delivers a pull request and a completion report backed by verification evidence (browsable in the Report UI).
5. **Human review, merge, and follow-up**: You review the changes and merge the PRs. Squads with open PRs are not automatically closed when the PR is created—they remain active until the PR is merged or closed, or until you explicitly ask to close them, so you can continue requesting review-comment fixes or follow-up changes in the same squad.

## Overview

`honjin-go` is an agent skill that runs your requests with coding agents organized under a `honjin`: a `pm`, a `pmo` and any number of squads, each with a lead and workers. It places the agents in [herdr](https://github.com/herdrdev/herdr) panes and delivers their messages with [`herdr agent prompt`](https://herdr.dev/docs/agent-automation), so the same mechanism works with Claude Code, Antigravity (`agy`) and OpenCode in any project.

You talk to `pm`. `pm` creates a squad for each mission, with goals that can be verified; in a git repository a squad works in its own worktree. The squad's lead writes the spec, decides by work volume whether to implement small work itself (solo) or start implementation workers (team), has an independent worker review, checks the goals, and opens a pull request when code changed. You merge it.

```mermaid
flowchart LR
  user["User"] <--> pm["pm (Point of contact)"]
  pm <--> lead["squad-lead (Spec / Review / PR; implements small work)"]
  lead <--> worker["squad-wk-role (Implementation)"]
  pm <--> pmo["pmo (Records & conflict detection — gives no orders)"]
  pmo <--> lead
```

## Features

- 🤖 **Multiple CLI support**: Run Claude Code (`claude`), Antigravity CLI (`agy`), and OpenCode (`opencode`) with the same workflow, and mix CLIs per role using `--type`.
- 🌿 **Isolated git worktrees per squad**: Each mission operates in its own worktree under `~/.honjin-wt/` so parallel squads work safely without colliding.
- ⚡ **Lightweight, timing-controlled message delivery**: When ready, messages are delivered immediately via `herdr agent prompt` with no background process; when the recipient is `blocked` or a `focused` pane is being typed in, messages queue under `.honjin/pmo/queue/` and drain via a single on-demand worker (which exits once empty)—no permanent resident service or per-CLI notification setting.
- 📊 **Read-only Report UI**: View reports, specs, and registered artifacts in a local browser UI served on `127.0.0.1` only.
- 🔄 **Post-restart liveness check and explicit recovery**: Inspect dead members after a restart with `reconcile` (`doctor`) and explicitly restart them from saved prompts with `resume --dry-run` / `--yes` (no auto-restart).
- 🛡️ **Human-in-the-loop safety design**: Agents follow strict permission boundaries—you review results, answer permission prompts, and merge pull requests yourself.
- 🌐 **Multilingual support**: Replies, reports, and spec documents are written in your language.

## Requirements

| Requirement | Notes |
|---|---|
| Linux or macOS | |
| [herdr](https://github.com/herdrdev/herdr) | Agents must run inside a herdr pane (`HERDR_ENV=1`). Honjin messages use `herdr agent prompt` |
| [Claude Code](https://code.claude.com/docs/en/overview), [Antigravity CLI](https://antigravity.google/product/antigravity-cli) or [OpenCode](https://opencode.ai/) | The CLI the agents run in (`claude`, `agy` or `opencode`) |
| [Python](https://www.python.org/downloads/) 3.9 or later | Standard library only |
| [git](https://git-scm.com/downloads) 2.31 or later | `hj.py init` does not check the version |
| [GitHub CLI `gh`](https://cli.github.com/) (optional) | Pull requests and GitHub issues |
| `flock`, from [util-linux](https://github.com/util-linux/util-linux) (optional) | Serializes heavy jobs of several squads |

`hj.py init`, which `pm` runs inside herdr, checks herdr, git and Python and lists everything that is missing; it warns when `gh` or `flock` is not there.

It has been used with herdr 0.9.5 on Linux (WSL2). It has not been verified on macOS.

## Installation

Install the skill globally with the [skills CLI](https://github.com/vercel-labs/skills):

```bash
npx skills add sakamoto66/honjin-go -g
```

### Uninstall

To remove the skill:

```bash
npx skills remove honjin-go -g
```

Removing the skill does not undo what it did while running. The worktrees and branches (`~/.honjin-wt/`), the worker branches' `pushRemote` settings in git config, `.honjin/` and its line in `.git/info/exclude` remain; see [Permissions and safety](#permissions-and-safety).

## Usage

1. Open a herdr pane in your project and start `claude`, `agy` or `opencode`.
2. Ask it to act as pm, for example `Act as pm with honjin-go` (in Claude Code, `/honjin-go pm` also works).
3. `pm` places `pmo` and a dashboard.
4. Tell `pm` what you want. For work that changes things or takes long, it creates a squad, which gets its own herdr workspace.
5. Answer spec questions in the lead's pane when `pm` tells you one is waiting. Answer permission prompts yourself, in the pane where they appear.
6. Review the result and the pull request, and merge it yourself.

<p align="center">
  <img src="assets/honjin-cli.png" alt="herdr panes after starting honjin-go (pm, pmo, and dashboard)" width="760">
</p>

### Operational Details

- **CLI selection**: Agents start in the same CLI as the one that starts them. `--type claude-code|antigravity|opencode` on `init`, `pmo`, `squad-create` and `worker` chooses another (any other kind listed by `herdr agent` also works; those are not verified with this skill). For a CLI herdr cannot start, `hj.py` starts nothing and says so.
- **Language**: Replies, reports and spec documents are written in your language.
- **Agent communication**: Agents reach each other with `hj.py send <role> --body -` (or `--body-file`). It resolves the role to a labeled herdr pane and prefixes `from: <role>` (the message is the prompt; there is no inbox or per-CLI notification setting):
  - **Fast path & queued delivery**: If the recipient has no queued messages, is not `blocked`, and its pane is not `focused` (delivery proceeds during `working`), `hj.py send` delivers immediately via `herdr agent prompt`. When the recipient is `blocked`, its pane is `focused` (checked via visible output stability for ~4 seconds so user typing is not interrupted), or earlier messages are pending, it queues the message under `.honjin/pmo/queue/` and starts a single on-demand drainer (`hj.py queue drain`, exiting once empty; `hj.py dashboard --watch` also triggers delivery) in per-recipient FIFO order.
  - **Timeouts & queue management**: Messages exceeding the default 30-minute timeout (`--timeout SECONDS`) or targeting a missing pane move to `.honjin/pmo/queue/failed/` and raise alerts in `hj.py dashboard` (`Needs attention`) and `hj.py queue list`. Use `hj.py send --no-queue` to bypass the queue, `hj.py queue list` to inspect queued/failed messages, `hj.py queue flush` to attempt immediate delivery, and `hj.py queue cancel <id>` to cancel a queued entry.
- **Spec-question wait notifications**: When `lead` asks you a spec question in its own pane, `lead` sends `pm` a short wait-only `[report]` identifying only the herdr workspace/pane (without the question body or options). `pm` notifies you in plain text only, without re-presenting the question/options or opening an interactive question UI.
- **Optional manual handoff**: Before a planned worker or CLI transition, at a verified milestone in a long task, or with a completion report, a worker may save a note based on [`handoff.md`](skills/honjin-go/references/handoff.md) as a standalone Markdown file in the main checkout's `.honjin/YYYY-MM-DD/`, using the `report=` path from `hj.py report-path` (not `attachments=`). The reusable template is in English; write the actual note in the language the user is using for the mission and translate headings if needed. The worker reports the path to the lead; only if needed, the lead includes it in the next task file and tells the next assignee where it is. `hj resume` does not automatically load handoff files.
- **Records and worktrees**: Records are kept in `.honjin/` of the main checkout; in a git repository the folder is added to `.git/info/exclude`. Worktrees are created under `~/.honjin-wt/` (set `HJ_WT_HOME` to change it). Worktrees and branches remain after a squad is closed.
- **Branches**: Each squad has one squad branch, the only one that is pushed and opened as a pull request. For a squad with a worktree, `pm` names it with `hj.py squad-create --branch <name>` (not with `--no-worktree`), following the project's branch naming rules (from `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `.github/` or `docs/`), or `<type>/<short-description>` (e.g. `feature/sign-in-form`) when there are none. `hj.py` refuses an invalid name, `hj` and names under `hj/` (reserved), an existing local or remote branch or a parent/child path of one (e.g. `feature` when `feature/x` exists), and the default branch, and refuses `--branch` while the squad's worktree directory still exists. Remote branches are checked against local remote-tracking refs, so `pm` runs `git fetch` before naming. Without `--branch` the name is `hj/<squad>/main`. Squad and worker branches that `hj.py` newly creates get no upstream (an existing branch reused under its default name keeps its settings); the lead pushes the squad branch the first time with `git push -u origin <branch>`. Worker branches (`hj/<squad>/<role>`) are local only; the lead merges them into the squad branch locally.
- **Post-restart check and recovery**: After a restart, `hj.py reconcile` (alias: `doctor`) checks active squad/member liveness and lists dead members without auto-restarting them. Review the plan with `hj.py resume <squad> --dry-run`, then run `hj.py resume <squad> --yes` to explicitly restart them from saved prompts under `.honjin/pmo/prompts/`.
- **Ambiguous pending prompt during workspace recreation**: If the herdr workspace is missing and an active member has an ambiguously delivered boot prompt, `hj.py resume <squad> --recreate-workspace` stops without recreating the workspace and preserves the pending state.
- **Antigravity squad-member startup approval and recovery**: This applies when `hj.py squad-create` starts an Antigravity lead or `hj.py worker` starts an Antigravity squad worker, and to resuming those squad members; it does not apply to starting `pmo`. If starting one of these Antigravity squad members or delivering its initial boot prompt fails before initialization completes (including when it may be waiting for workspace trust or permission approval), honjin-go keeps its pane, workspace and pending task for inspection. This is not a successful initialization, and a startup failure is not automatically fixed. First run `hj.py resume <squad> --dry-run` to review the pending member. Use the member, pane and workdir shown in the notice to locate it, then inspect that pane yourself. If a trust or permission prompt is displayed, check its path and request and approve it yourself only if you understand and accept it; do not approve an unclear request. After resolving any prompt, run `hj.py resume <squad> --yes` to explicitly continue startup and deliver its boot prompt. The dry run only displays the plan. If the boot-prompt send returns nonzero, delivery may be uncertain; inspect the pane before taking action. A normal `--yes` resume does not automatically resend the prompt. Only after inspecting the pane, if you explicitly decide to retry, run `hj.py resume <squad> --member <member> --retry-prompt --yes`; `--member <member>` is required whenever using `--retry-prompt`, even if only one member is pending. The prompt may already have been delivered, so this explicit retry can send a duplicate. If continuation fails, the pane and pending task remain for inspection and retry. The skill does not edit Antigravity settings or bypass trust/permission checks, and does not auto-approve prompts, with one exception: the Workspace Trust dialog is approved automatically, for Antigravity (agy) members only (never for Claude Code or OpenCode) (`herdr agent send-keys <agent> Enter`, then `herdr agent wait <agent> --until idle --timeout 60000`) only when the pane workdir resolves (realpath, no `..`/symlink escape) under `~/.honjin-wt`, the visible screen shows `Do you trust the contents of this project?` and `Yes, I trust this folder` with that option preselected (the known body line `Antigravity CLI requires permission to read, edit, and execute files here.` is tolerated; `No, exit` selected is rejected), and no other prompt is shown. On any mismatch, failure or timeout nothing is approved and the pending flow above applies. A one-line notice goes to stderr.
- **Keeping PR squads open**: A squad that opens a pull request is not closed automatically when the PR is created; it remains active until the PR is merged or closed, or until you explicitly ask `pm` to close it, so you can continue requesting review-comment fixes or follow-up changes in the same squad.

To see all commands:

```bash
python3 "<skill-folder>/scripts/hj.py" -h
```

## Roles

| Name | Count | Role |
|---|---|---|
| `pm` | 1 | Your point of contact. Creates, continues and closes squads; sets mission goals |
| `pmo` | 1 | Supports `pm`, keeps records, detects conflicts between squads. Gives no orders |
| `<squad>-lead` | 1 per squad | Owns the spec and the acceptance: decides solo or team, manages workers, reviews, checks goals, reports. Implements only small missions itself (solo: about 3 files / 100 lines or fewer, still reviewed by an independent `review` worker) |
| `<squad>-wk-<role>` | 0 or more | Does the assigned work |

The procedures are in [`SKILL.md`](skills/honjin-go/SKILL.md) and [`references/`](skills/honjin-go/references/).

## Report UI

A read-only web server for reading the reports and other documents in a browser. The dashboard placed by `pm` also starts it and shows its URL; press `o` in the dashboard pane to open it (in WSL, it opens in the Windows browser). Without the dashboard, run this in the project (herdr is not needed; Ctrl+C stops it):

```bash
python3 "<skill-folder>/scripts/hj.py" ui [--port N]
```

- It listens on `127.0.0.1` only. The port is fixed per project (8700-9699; a following one if it is in use).
- It shows `.honjin/` and the files or folders that `pm` registered with `hj.py artifact add`. Names starting with `.` are not served.
- Markdown is formatted in the browser with marked and mermaid, loaded from jsDelivr with pinned versions and hashes. Offline, the source is shown.

## Permissions and safety

> [!IMPORTANT]
> Read this before you use the skill. It starts several coding agents that act on your machine with your account, and each of them uses your agent CLI's quota or billing.

### What the agents may do

- Agents are started with the permission settings of your own CLI. The skill adds no flag that skips permission prompts. They are started by `herdr agent start` in a herdr pane, with the arguments `hj.py` passes.
- The skill's instructions allow agents, without asking you each time, to commit and push to the squad branch (the one branch `hj.py squad-create` created for the squad and recorded as `branch` in `.honjin/pmo/squads/<squad>.json`), and to open and update a pull request from it. Worker branches (`hj/<squad>/<role>`) are committed to but never pushed.
- The instructions forbid merging pull requests, pushing directly to the default branch, pushing a worker branch, force pushing and bypassing checks. They require your permission for paid API calls, deleting things the work did not create, changing or sending anything to external services (other than those pushes and pull requests), changing the scope or user-visible behaviour, and answering permission prompts.
- **These rules are instructions to the agents, not technical enforcement.** Use your CLI's permission settings and your repository's branch protection for anything that must not happen.

### What the scripts change on your machine

- `hj.py` starts agents with `herdr agent start`, sends messages with `herdr agent prompt`, and creates, renames and closes herdr panes and workspaces. It does not install a permanent resident background service (queued messages use a transient on-demand drainer that exits once the queue is empty) or write agent hooks into your projects.
- `hj.py` does not modify agent CLI configuration files (such as Antigravity CLI settings); workspace trust for worktrees is left to your CLI's normal prompts and your own configuration.
- `hj.py` creates git worktrees and branches and edits `.git/info/exclude`. For each worker branch it sets `branch.<name>.pushRemote` to the nonexistent remote `hj-local-only` in the repository's git config, so a plain `git push` from a worker fails. An explicit `git push origin <name>` is not blocked. If `hj.py squad-create --branch` fails partway, it removes only the worktree and branch created in that run (`git worktree remove`, `git branch -D`).
- `hj.py issue github` only previews unless `--yes` is given; with `--yes` it creates a GitHub issue and automatically closes the local issue.

### Report UI considerations

- **It has no authentication.** Any user or program that can connect to `127.0.0.1` on your machine can read what it serves.
- Registering an HTML file also serves its folder and everything below it, including uncommitted files. Do not register places that hold secrets or personal information.
- HTML files, including any in `.honjin/` (also ones written by agents), are shown in a sandbox, but their scripts do run and can access the network. Open only files you are willing to run in your browser.

## License

[MIT](LICENSE)
