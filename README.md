# project-team

English | [日本語](README.ja.md)

## Overview

`project-team` is an agent skill that runs your requests with a team of coding agents: a `pm`, a `pmo` and any number of groups, each with a leader and workers. It places the agents in [herdr](https://github.com/herdrdev/herdr) panes, lets them talk to each other through [agmsg](https://github.com/fujibee/agmsg), and works with Claude Code and Antigravity (`agy`) in any project.

You talk to `pm`. `pm` creates a group for each mission, with goals that can be verified; in a git repository a group works in its own worktree. The group's leader writes the spec, starts workers, reviews, checks the goals, and opens a pull request when code changed. You merge it.

## Installation

Install the skill globally with the [skills CLI](https://github.com/vercel-labs/skills) (needs [Node.js](https://nodejs.org/en/download) 22.20 or later):

```bash
npx skills add sakamoto66/project-team-skill -g -a claude-code -a antigravity -y
```

This puts the files in `~/.agents/skills/project-team/` and links them from `~/.claude/skills/project-team` (Claude Code) and `~/.gemini/config/skills/project-team` (Antigravity).

The skill refers to `~/.agents/skills/project-team/` by that fixed path, so:

- Keep both `-a` options, even if you use only one of the two CLIs. With a single `-a`, the skills CLI (checked with 1.10.1) copies the files into that agent's own folder instead.
- Do not add `--copy`, for the same reason.
- Install globally (`-g`). A project-level install does not match the path.

Check that the script runs:

```bash
python3 ~/.agents/skills/project-team/scripts/pt.py --help
```

To update, run the install command again. To remove:

```bash
npx skills remove project-team -g
```

This removes only the skill's files. The `agmsgd` background service, the hooks written into your projects, the entries added to `trustedWorkspaces`, the worktrees and branches (`~/.project-team-wt/`), `.project-team/`, its line in `.git/info/exclude` and the agmsg teams remain; see [Permissions and safety](#permissions-and-safety). Note that `agmsg daemon disable` also affects other projects that use `agmsgd`.

## Requirements

| Requirement | Notes |
|---|---|
| Linux or macOS | |
| [herdr](https://github.com/herdrdev/herdr) | Agents must run inside a herdr pane (`HERDR_ENV=1`) |
| [agmsg](https://github.com/fujibee/agmsg) | Installed in `~/.agents/skills/agmsg/` (for example with `npx agmsg`, keeping the default name). agmsg has its own requirements. This skill uses agmsg's `agmsgd` delivery, which needs Node.js 22.13 or later and a systemd user service (Linux) or launchd (macOS). Without them `pt.py` only warns and goes on, and automatic message delivery is not set up |
| [Claude Code](https://code.claude.com/docs/en/overview) or [Antigravity CLI](https://antigravity.google/product/antigravity-cli) | The CLI the agents run in (`claude` or `agy`) |
| [Python](https://www.python.org/downloads/) 3.9 or later | Standard library only |
| [git](https://git-scm.com/downloads) 2.31 or later | `pt.py init` does not check the version |
| [GitHub CLI `gh`](https://cli.github.com/) (optional) | Pull requests and GitHub issues |
| `flock`, from [util-linux](https://github.com/util-linux/util-linux) (optional) | Serializes heavy jobs of several groups |

`pt.py init`, which `pm` runs inside herdr, checks herdr, agmsg, git and Python and lists everything that is missing; it warns when `gh` or `flock` is not there.

It has been used with herdr 0.9.5 and agmsg 1.9.5 on Linux (WSL2). It has not been verified on macOS.

## Usage

1. Open a herdr pane in your project and start `claude` or `agy`.
2. Ask it to act as pm, for example `Act as pm with project-team` (in Claude Code, `/project-team pm` also works).
3. `pm` runs `pt.py init`, joins the project's agmsg team, and places `pmo` and a dashboard.
4. Tell `pm` what you want. For work that changes things or takes long, it creates a group, which gets its own herdr space.
5. Answer spec questions in the leader's pane when `pm` tells you one is waiting. Answer permission prompts yourself, in the pane where they appear.
6. Review the result and the pull request, and merge it yourself.

Replies, reports and spec documents are written in your language.

Records are kept in `.project-team/` of the main checkout; in a git repository the folder is added to `.git/info/exclude`. Worktrees are created under `~/.project-team-wt/` (set `PT_WT_HOME` to change it). Worktrees and branches remain after a group is closed.

To see all commands:

```bash
python3 ~/.agents/skills/project-team/scripts/pt.py -h
```

## Roles

| Name | Count | Role |
|---|---|---|
| `pm` | 1 | Your point of contact. Creates, continues and closes groups; sets mission goals |
| `pmo` | 1 | Supports `pm`, keeps records, detects conflicts between groups. Gives no orders |
| `<group>-leader` | 1 per group | Owns the spec and the acceptance: manages workers, reviews, checks goals, reports. Does not implement |
| `<group>-wk-<role>` | 0 or more | Does the assigned work |

The procedures are in [`SKILL.md`](skills/project-team/SKILL.md) and [`references/`](skills/project-team/references/).

## Report UI

A read-only web server for reading the reports and other documents in a browser. The dashboard placed by `pm` also starts it and shows its URL; press `o` in the dashboard pane to open it. Without the dashboard, run this in the project (herdr is not needed; Ctrl+C stops it):

```bash
python3 ~/.agents/skills/project-team/scripts/pt.py ui [--port N]
```

- It listens on `127.0.0.1` only. The port is fixed per project (8700-9699; a following one if it is in use).
- It shows `.project-team/` and the files or folders that `pm` registered with `pt.py artifact add`. Names starting with `.` are not served.
- Markdown is formatted in the browser with marked and mermaid, loaded from jsDelivr with pinned versions and hashes. Offline, the source is shown.

## Permissions and safety

Read this before you use the skill. It starts several coding agents that act on your machine with your account, and each of them uses your agent CLI's quota or billing.

**What the agents may do**

- Agents are started with the permission settings of your own CLI. The skill adds no flag that skips permission prompts. If you have configured extra launch options for agmsg (`~/.agmsg/config/spawn_options.yaml` or `AGMSG_SPAWN_OPTIONS_FILE`), they apply to these agents too.
- The skill's instructions allow agents, without asking you each time, to commit and push to the group's branches (`pt/<group>/...`), and to open and update pull requests from them.
- The instructions forbid merging pull requests, pushing directly to the default branch, force pushing and bypassing checks. They require your permission for paid API calls, deleting things the work did not create, changing or sending anything to external services (other than those pushes and pull requests), changing the scope or user-visible behaviour, and answering permission prompts.
- **These rules are instructions to the agents, not technical enforcement.** Use your CLI's permission settings and your repository's branch protection for anything that must not happen.

**What the scripts change on your machine**

- `pt.py` turns on agmsg's `agmsgd` delivery for the project directory and the directories where it starts agents, unless it is already on or another choice was made there. agmsg registers a background service that starts at login for this (`~/.agents/skills/agmsg/scripts/agmsg daemon disable` stops and removes it, for every project that uses `agmsgd`).
- agmsg also writes its hooks into the project and the group worktrees: `.claude/settings.local.json` (Claude Code) or `.agent/rules/agmsg.md` (Antigravity). The skill does not add them to git's exclude list; check before committing.
- For Antigravity agents, if the project is already in `trustedWorkspaces` of the Antigravity CLI settings, `pt.py` adds the group's worktree to that list.
- `pt.py` creates git worktrees and branches, edits `.git/info/exclude`, and creates, renames and closes herdr panes and spaces.
- `pt.py issue github` only previews unless `--yes` is given; with `--yes` it creates a GitHub issue.

**Report UI**

- **It has no authentication.** Any user or program that can connect to `127.0.0.1` on your machine can read what it serves.
- Registering an HTML file also serves its folder and everything below it, including uncommitted files. Do not register places that hold secrets or personal information.
- HTML files, including any in `.project-team/` (also ones written by agents), are shown in a sandbox, but their scripts do run and can access the network. Open only files you are willing to run in your browser.

## License

[MIT](LICENSE)
