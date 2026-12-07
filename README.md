<p align="center">
  <img src="assets/honjin-icon.png" alt="honjin icon" width="220">
</p>

<h1 align="center">honjin</h1>

<p align="center">
  Orchestrate multiple coding agents (Claude Code, Antigravity, OpenCode) as a coordinated <code>honjin</code> team inside <a href="https://github.com/herdrdev/herdr">herdr</a> panes with isolated git worktrees.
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

- [Overview](#overview)
- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [Roles](#roles)
- [Report UI](#report-ui)
- [Permissions and safety](#permissions-and-safety)
- [License](#license)

## Overview

`honjin` is an agent skill that runs your requests with coding agents organized under a `honjin`: a `pm`, a `pmo` and any number of squads, each with a lead and workers. It places the agents in [herdr](https://github.com/herdrdev/herdr) panes and delivers their messages with [`herdr agent prompt`](https://herdr.dev/docs/agent-automation), so the same mechanism works with Claude Code, Antigravity (`agy`) and OpenCode in any project.

You talk to `pm`. `pm` creates a squad for each mission, with goals that can be verified; in a git repository a squad works in its own worktree. The squad's lead writes the spec, starts workers, reviews, checks the goals, and opens a pull request when code changed. You merge it.

```mermaid
flowchart LR
  user["User"] <--> pm["pm (Point of contact)"]
  pm <--> lead["<squad>-lead (Spec / Review / PR)"]
  lead <--> worker["<squad>-wk-<role> (Implementation)"]
  pm <--> pmo["pmo (Records & conflict detection — gives no orders)"]
  pmo <--> lead
```

## Features

- 🤖 **Multiple CLI support**: Run Claude Code (`claude`), Antigravity CLI (`agy`), and OpenCode (`opencode`) with the same workflow, and mix CLIs per role using `--type`.
- 🌿 **Isolated git worktrees per squad**: Each mission operates in its own worktree under `~/.honjin-wt/` so parallel squads work safely without colliding.
- ⚡ **Daemonless message delivery**: Messages are delivered directly to labeled herdr panes via `herdr agent prompt`—no inbox, background service, or per-CLI notification setting.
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

1. Install the skill globally with the [skills CLI](https://github.com/vercel-labs/skills):

```bash
npx skills add sakamoto66/honjin-skill -g
```

2. Check that the script runs (`<skill-folder>` is the installed `honjin` folder, the one that holds `SKILL.md`):

```bash
python3 "<skill-folder>/scripts/hj.py" --help
```

### Uninstall

To remove the skill:

```bash
npx skills remove honjin -g
```

Removing the skill does not undo what it did while running. The entries added to `trustedWorkspaces`, the worktrees and branches (`~/.honjin-wt/`), `.honjin/` and its line in `.git/info/exclude` remain; see [Permissions and safety](#permissions-and-safety).

## Usage

1. Open a herdr pane in your project and start `claude`, `agy` or `opencode`.
2. Ask it to act as pm, for example `Act as pm with honjin` (in Claude Code, `/honjin pm` also works).
3. `pm` runs `hj.py init`, labels its pane as pm, and places `pmo` and a dashboard.
4. Tell `pm` what you want. For work that changes things or takes long, it creates a squad, which gets its own herdr workspace.
5. Answer spec questions in the lead's pane when `pm` tells you one is waiting. Answer permission prompts yourself, in the pane where they appear.
6. Review the result and the pull request, and merge it yourself.

### Operational Details

- **CLI selection**: Agents start in the same CLI as the one that starts them. `--type claude-code|antigravity|opencode` on `init`, `pmo`, `squad-create` and `worker` chooses another (any other kind listed by `herdr agent` also works; those are not verified with this skill). For a CLI herdr cannot start, `hj.py` starts nothing and says so.
- **Language**: Replies, reports and spec documents are written in your language.
- **Agent communication**: Agents reach each other with `hj.py send <role> --body -` (or `--body-file`). It resolves the role to a labeled herdr pane and delivers the text with `herdr agent prompt`; the message is the prompt, so there is no inbox, background service or per-CLI notification setting.
- **Records and worktrees**: Records are kept in `.honjin/` of the main checkout; in a git repository the folder is added to `.git/info/exclude`. Worktrees are created under `~/.honjin-wt/` (set `HJ_WT_HOME` to change it). Worktrees and branches remain after a squad is closed.
- **Post-restart check and recovery**: After a restart, `hj.py reconcile` (alias: `doctor`) checks active squad/member liveness and lists dead members without auto-restarting them. Review the plan with `hj.py resume <squad> --dry-run`, then run `hj.py resume <squad> --yes` to explicitly restart them from saved prompts under `.honjin/pmo/prompts/`.

To see all commands:

```bash
python3 "<skill-folder>/scripts/hj.py" -h
```

## Roles

| Name | Count | Role |
|---|---|---|
| `pm` | 1 | Your point of contact. Creates, continues and closes squads; sets mission goals |
| `pmo` | 1 | Supports `pm`, keeps records, detects conflicts between squads. Gives no orders |
| `<squad>-lead` | 1 per squad | Owns the spec and the acceptance: manages workers, reviews, checks goals, reports. Does not implement |
| `<squad>-wk-<role>` | 0 or more | Does the assigned work |

The procedures are in [`SKILL.md`](skills/honjin/SKILL.md) and [`references/`](skills/honjin/references/).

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
- The skill's instructions allow agents, without asking you each time, to commit and push to the squad's branches (`hj/<squad>/...`), and to open and update pull requests from them.
- The instructions forbid merging pull requests, pushing directly to the default branch, force pushing and bypassing checks. They require your permission for paid API calls, deleting things the work did not create, changing or sending anything to external services (other than those pushes and pull requests), changing the scope or user-visible behaviour, and answering permission prompts.
- **These rules are instructions to the agents, not technical enforcement.** Use your CLI's permission settings and your repository's branch protection for anything that must not happen.

### What the scripts change on your machine

- `hj.py` starts agents with `herdr agent start`, sends messages with `herdr agent prompt`, and creates, renames and closes herdr panes and workspaces. It does not install a background service or write agent hooks into your projects.
- For Antigravity agents, if the project is already in `trustedWorkspaces` of the Antigravity CLI settings, `hj.py` adds the squad's worktree to that list.
- `hj.py` creates git worktrees and branches and edits `.git/info/exclude`.
- `hj.py issue github` only previews unless `--yes` is given; with `--yes` it creates a GitHub issue and automatically closes the local issue.

### Report UI considerations

- **It has no authentication.** Any user or program that can connect to `127.0.0.1` on your machine can read what it serves.
- Registering an HTML file also serves its folder and everything below it, including uncommitted files. Do not register places that hold secrets or personal information.
- HTML files, including any in `.honjin/` (also ones written by agents), are shown in a sandbox, but their scripts do run and can access the network. Open only files you are willing to run in your browser.

## License

[MIT](LICENSE)
