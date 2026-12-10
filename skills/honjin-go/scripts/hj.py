#!/usr/bin/env python3
"""honjin-go operations: herdr layout and messages, squad state, dashboard.

Run `hj.py <command> -h` for options. Needs herdr, git and python 3.9+; `init` checks them.
"""

import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shlex
import select
import shutil
import signal
import subprocess
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

HOME = Path.home()
WT_HOME = Path(os.environ.get("HJ_WT_HOME") or HOME / ".honjin-wt")
SCRIPT = Path(__file__).resolve()
SKILL_DIR = SCRIPT.parent.parent

TYPES = ("claude-code", "antigravity", "opencode")
# honjin type -> kind accepted by `herdr agent start`.
HERRDR_KINDS = {"claude-code": "claude", "antigravity": "agy", "opencode": "opencode"}
SQUAD_STATES = ("planning", "working", "review", "waiting_user", "done", "aborted", "closed")
FINISHED = ("done", "aborted", "closed")
# pushRemote of worker branches: a remote that must not exist, so a bare `git push` fails.
LOCAL_ONLY_REMOTE = "hj-local-only"
ROW_WIDTH = 3
STALL_SECONDS = 600
QUEUE_TTL_SECONDS = 1800
QUEUE_QUIET_SECONDS = 4.0
QUEUE_POLL_INTERVAL = 2.0
QUEUE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_QUEUE_SEQ = 0


class Fail(Exception):
    pass


class StartupPending(Fail):
    """An Antigravity startup phase failed but its pane was deliberately retained."""

    def __init__(self, name, pane_id, phase):
        self.name = name
        self.pane_id = pane_id
        self.phase = phase
        super().__init__(
            f"Antigravity startup for {name} is pending in pane {pane_id} "
            f"(phase={phase}); inspect the pane and resolve any trust/approval prompt yourself, "
            "then use the explicit resume flow"
        )


def run(cmd, check=True, env=None, cwd=None, stdin=None):
    p = subprocess.run(
        [str(c) for c in cmd], capture_output=True, text=True, env=env, cwd=cwd, input=stdin
    )
    if check and p.returncode != 0:
        raise Fail(f"{shlex.join(str(c) for c in cmd)}\n{(p.stderr or p.stdout).strip()}")
    return p


def herdr(*args):
    out = run(["herdr", *args]).stdout.strip()
    return json.loads(out)["result"] if out.startswith("{") else out


def require_herdr():
    if os.environ.get("HERDR_ENV") != "1" or not os.environ.get("HERDR_PANE_ID"):
        raise Fail("run this inside a herdr pane (HERDR_ENV=1 is required)")


# ---------- requirements ----------

MIN_PYTHON = (3, 9)


def check_requirements():
    """(missing, warnings): what stops honjin-go from running, and what only limits some of its work."""
    missing, warnings = [], []
    if sys.version_info < MIN_PYTHON:
        missing.append("python %d.%d or later is required" % MIN_PYTHON)
    if not shutil.which("herdr"):
        missing.append("herdr: the `herdr` command is not on PATH")
    elif os.environ.get("HERDR_ENV") != "1" or not os.environ.get("HERDR_PANE_ID"):
        missing.append("herdr: run this inside a herdr pane (HERDR_ENV=1 is required)")
    elif run(["herdr", "pane", "list"], check=False).returncode != 0:
        missing.append("herdr: `herdr pane list` failed; check that herdr is running")
    if not shutil.which("git"):
        missing.append("git: the `git` command is not on PATH")
    for command, effect in (
        ("gh", "no pull requests or GitHub issues"),
        ("flock", "heavy jobs of several squads cannot be serialized"),
    ):
        if not shutil.which(command):
            warnings.append(f"`{command}` is not on PATH: {effect}")
    return missing, warnings


def require_all():
    missing, warnings = check_requirements()
    if missing:
        raise Fail("missing requirements:\n" + "\n".join(f"- {m}" for m in missing))
    for warning in warnings:
        print(f"warning: {warning}")


# ---------- project ----------


def git(args, cwd, check=True):
    return run(["git", *args], check=check, cwd=cwd)


def is_git(path):
    return git(["rev-parse", "--git-dir"], path, check=False).returncode == 0


def project_root_at(path):
    """Resolve the canonical project root for a pane cwd, including Git worktrees."""
    cwd = Path(path).resolve()
    p = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd, check=False)
    if p.returncode == 0:
        common = Path(p.stdout.strip())
        if common.name == ".git":
            return common.parent
    for d in (cwd, *cwd.parents):
        if d != HOME and (d / ".honjin").is_dir():
            return d
    return cwd


def _validate_hj_root(raw):
    """Validate and canonicalize HJ_ROOT to an existing directory."""
    if not raw or not raw.strip():
        raise Fail("invalid HJ_ROOT: empty path")
    if "\x00" in raw:
        raise Fail("invalid HJ_ROOT: contains NUL byte")
    if ".." in Path(raw).parts:
        raise Fail("invalid HJ_ROOT: path traversal is not allowed")
    resolved = os.path.realpath(raw)
    if not resolved.startswith(os.sep) or os.path.commonpath([os.sep, resolved]) != os.sep:
        raise Fail("invalid HJ_ROOT: must resolve to an absolute path")
    if not os.path.isdir(resolved):
        raise Fail(f"invalid HJ_ROOT: directory does not exist: {raw}")
    return Path(resolved)


def project_root():
    """Main checkout (also from a worktree); outside git, the nearest .honjin."""
    if "HJ_ROOT" in os.environ:
        return _validate_hj_root(os.environ["HJ_ROOT"])
    return project_root_at(Path.cwd())


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "project"


def honjin_name(root):
    # Non-cryptographic deterministic identifier; SHA-1 is kept for backward compatibility
    # with existing pane labels and worktree directory names.
    digest = hashlib.sha1(str(root).encode(), usedforsecurity=False).hexdigest()[:4]
    return f"hj-{slug(root.name)[:24]}-{digest}"


def data_dir(root):
    return root / ".honjin"


def squads_dir(root):
    return data_dir(root) / "pmo" / "squads"


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def squad_path(root, s):
    return squads_dir(root) / f"{s}.json"


def load_squad(root, s):
    path = squad_path(root, s)
    if not path.exists():
        raise Fail(f"squad {s} does not exist")
    state = json.loads(path.read_text())
    # Backward compat: old states may miss newer fields.
    state.setdefault("members", {})
    state.setdefault("reports", [])
    state.setdefault("goals", [])
    for member_state in state["members"].values():
        if isinstance(member_state, dict):
            member_state.setdefault("active", True)
    return state


def save_squad(root, state):
    state["updated"] = now()
    path = squad_path(root, state["squad"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def all_squads(root):
    return [json.loads(p.read_text()) for p in sorted(squads_dir(root).glob("*.json"))]

def prompts_dir(root):
    return data_dir(root) / "pmo" / "prompts"


def relative_to_root(root, path):
    path = Path(path).resolve()
    root = Path(root).resolve()
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def persist_task(root, squad, name, task_text, source=None):
    """Store the boot task under .honjin so resume can read it after reboot."""
    path = prompts_dir(root) / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(task_text.rstrip("\n") + "\n")
    tmp.replace(path)
    return relative_to_root(root, path)


def task_text_from_state(root, state, member_name):
    root_resolved = Path(root).resolve()
    member = state.get("members", {}).get(member_name, {})
    for path in (member.get("task_file"), state.get("task_file")):
        if not path or "\x00" in str(path):
            continue
        p = Path(path)
        try:
            candidate = (p if p.is_absolute() else root_resolved / p).resolve()
            candidate.relative_to(root_resolved)
            if candidate.is_file():
                return candidate.read_text().strip()
        except (OSError, ValueError):
            continue
    return ""


# ---------- panes ----------


def panes():
    return herdr("pane", "list")["panes"]


def panes_in_workspace(workspace_id):
    """List only panes in a known workspace; never fall back to the global pane list."""
    response = herdr("pane", "list", "--workspace", workspace_id)
    listed = response.get("panes", [])
    if not isinstance(listed, list):
        raise Fail(f"could not list panes for workspace {workspace_id}")
    return [
        pane for pane in listed
        if isinstance(pane, dict)
        and isinstance(pane.get("pane_id"), str)
        and pane["pane_id"].strip()
        and pane["pane_id"] == pane["pane_id"].strip()
        and (pane.get("workspace_id") is None or pane.get("workspace_id") == workspace_id)
    ]


def role_label(honjin, role, squad=None):
    """Herdr pane label: <honjin>:<role> or <honjin>:<squad>-<role>."""
    return f"{honjin}:{squad}-{role}" if squad else f"{honjin}:{role}"


def squad_member_label(honjin, squad, member_name):
    if member_name == f"{squad}-lead":
        return role_label(honjin, "lead", squad)
    prefix = f"{squad}-wk-"
    if member_name.startswith(prefix):
        return role_label(honjin, f"wk-{member_name[len(prefix):]}", squad)
    return None


def member_label(honjin, member_name):
    """Pane label for a member name such as pm, pmo, abc-lead or abc-wk-impl."""
    if member_name in ("pm", "pmo"):
        return role_label(honjin, member_name)
    match = re.fullmatch(r"([a-z]{3})-(lead|wk-.+)", member_name)
    return squad_member_label(honjin, match.group(1), member_name) if match else None


@contextlib.contextmanager
def _file_lock(path, *, blocking=True, busy_message="already locked by another hj process"):
    """Hold an exclusive flock on path for the block.

    With blocking=False, a lock already held fails at once with Fail(busy_message).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as lock_file:
        operation = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.flock(lock_file.fileno(), operation)
        except BlockingIOError as e:
            raise Fail(busy_message) from e
        yield


def hashed_lock_path(root, kind, key):
    """Lock file for one logical name: pmo/<kind>-locks/<sha256(key)>.lock."""
    return (
        data_dir(root) / "pmo" / f"{kind}-locks"
        / (hashlib.sha256(key.encode("utf-8")).hexdigest() + ".lock")
    )


@contextlib.contextmanager
def role_lock(root, label):
    """Serialize claims for one logical honjin/squad role across hj processes."""
    with _file_lock(
        hashed_lock_path(root, "role", label),
        blocking=False,
        busy_message=f"role {label!r} is already being claimed by another hj process",
    ):
        yield


@contextlib.contextmanager
def squad_lock(root, squad):
    """Serialize updates to one squad's state across hj processes."""
    with _file_lock(hashed_lock_path(root, "squad", squad)):
        yield


@contextlib.contextmanager
def squad_state(root, squad):
    """Read-only snapshot of one squad, taken under its lock (nothing is saved)."""
    with squad_lock(root, squad):
        yield load_squad(root, squad)


@contextlib.contextmanager
def locked_squad(root, squad, *, save=True):
    """Load one squad under its lock and save it on normal exit, unless save is false."""
    with squad_lock(root, squad):
        state = load_squad(root, squad)
        yield state
        if save:
            save_squad(root, state)


def deactivate_member(root, squad, name):
    """Mark a member inactive, if it is still in the squad state."""
    with squad_lock(root, squad):
        state = load_squad(root, squad)
        if name in state["members"]:
            state["members"][name]["active"] = False
            save_squad(root, state)


def pane_project_root(pane, label):
    cwd = pane.get("cwd")
    if not cwd:
        raise Fail(f"pane {pane.get('pane_id', '?')} named {label!r} has no cwd to verify its project")
    try:
        return project_root_at(cwd)
    except (OSError, ValueError) as e:
        raise Fail(f"could not verify project root for pane {pane.get('pane_id', '?')} named {label!r}: {e}") from e


def labeled(label, root=None, pane_list=None):
    matches = [p for p in (pane_list if pane_list is not None else panes()) if p.get("label") == label]
    if root is None:
        if len(matches) > 1:
            details = ", ".join(
                f"{p.get('pane_id', '?')} (cwd={p.get('cwd', 'unknown')})" for p in matches
            )
            raise Fail(f"multiple Herdr panes are named {label!r}: {details}")
        return matches[0] if matches else None

    expected = Path(root).resolve()
    valid, invalid = [], []
    for pane in matches:
        actual = pane_project_root(pane, label)
        (valid if actual == expected else invalid).append((pane, actual))
    if len(valid) > 1:
        details = ", ".join(
            f"{p.get('pane_id', '?')} (cwd={p.get('cwd', 'unknown')})" for p, _ in valid
        )
        raise Fail(f"multiple panes named {label!r} belong to project {expected}: {details}")
    if valid:
        return valid[0][0]
    if invalid:
        details = ", ".join(
            f"{p.get('pane_id', '?')} belongs to {actual}" for p, actual in invalid
        )
        raise Fail(f"pane label {label!r} exists, but none belongs to project {expected}: {details}")
    return None


def layout(pane_id):
    return herdr("pane", "layout", "--pane", pane_id)["layout"]


# ---------- agents ----------


def caller_type():
    if os.environ.get("HJ_AGENT_TYPE"):
        return os.environ["HJ_AGENT_TYPE"]
    marked = [
        agent_type
        for agent_type, names in (
            ("antigravity", ("ANTIGRAVITY_SOURCE_METADATA",)),
            ("claude-code", ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID")),
            ("opencode", ("OPENCODE",)),
        )
        if any(os.environ.get(n) for n in names)
    ]
    if len(marked) == 1:
        return marked[0]
    # No marker, or several: a CLI started from another CLI inherits its variables,
    # so the nearest parent process decides.
    pid = os.getpid()
    for _ in range(10):
        out = run(["ps", "-o", "ppid=,comm=", "-p", pid], check=False).stdout.split(None, 1)
        if len(out) != 2:
            break
        comm = out[1].strip()
        if comm.startswith(("agy", "antigravity")):
            return "antigravity"
        if comm.startswith("claude"):
            return "claude-code"
        if comm.startswith("opencode"):
            return "opencode"
        pid = int(out[0])
        if pid <= 1:
            break
    return marked[0] if marked else "claude-code"


def herdr_kind_list():
    """Kinds accepted by `herdr agent start`, read from the installed CLI."""
    p = run(["herdr", "agent"], check=False)
    text = p.stdout + p.stderr
    line = next((l for l in text.splitlines() if "kinds:" in l), "")
    return set(re.findall(r"[a-z0-9]+", line.split("kinds:", 1)[1])) if line else set()


def launch_type(requested):
    """The type to launch: --type, else the caller's. Fails before anything is created."""
    agent_type = requested or caller_type()
    if agent_type in TYPES:
        return agent_type
    valid = re.fullmatch(r"[a-z0-9][a-z0-9-]*", agent_type)
    if valid and agent_type in herdr_kind_list():
        print(f"warning: {agent_type} is not verified with honjin-go", file=sys.stderr)
        return agent_type
    raise Fail(
        f"herdr has no agent kind that can start {agent_type!r}. Nothing was started.\n"
        f"Use {', '.join(TYPES)}, or another kind listed by `herdr agent`."
    )


def launch_model(agent_type, requested):
    """OpenCode's interactive CLI uses its configured default, not a --model flag."""
    if agent_type == "opencode":
        if requested:
            print("warning: --model is ignored for OpenCode; using its default model", file=sys.stderr)
        return None
    return requested


def herdr_agent_name(root, name):
    """Herdr agent name: [a-z][a-z0-9_-]{0,31}, unique within the project honjin."""
    base = re.sub(r"[^a-z0-9_-]+", "-", f"hj-{honjin_name(root)[-4:]}-{name}".lower()).strip("-_")
    return (base or "hj-agent")[:32].rstrip("-_")


def pane_agent_session(pane):
    """Best-effort agent session id from herdr pane/agent metadata."""
    for key in ("agent_session_id", "session_id", "agentSessionId", "sessionId"):
        value = pane.get(key)
        if value:
            return str(value)
    agent = pane.get("agent")
    if isinstance(agent, dict):
        for key in ("session_id", "sessionId", "id"):
            value = agent.get(key)
            if value:
                return str(value)
    pane_id = pane.get("pane_id")
    if not pane_id:
        return ""
    for cmd in (("agent", "get", "--pane", pane_id), ("pane", "get", pane_id)):
        try:
            out = herdr(*cmd)
        except Exception:
            continue
        obj = out.get("agent") if isinstance(out, dict) and isinstance(out.get("agent"), dict) else out
        if isinstance(obj, dict):
            for key in ("session_id", "sessionId", "id"):
                value = obj.get(key)
                if value:
                    return str(value)
    return ""


def record_spawned_member(root, squad, name, pane_id):
    pane = {}
    with contextlib.suppress(Exception):
        pane = herdr("pane", "get", pane_id).get("pane", {})
    with squad_lock(root, squad):
        state = load_squad(root, squad)
        member_state = state.get("members", {}).get(name)
        if not member_state:
            return
        member_state["label"] = pane.get("label") or member_label(honjin_name(root), name) or ""
        member_state["pane_id_last"] = pane_id
        session_id = pane_agent_session(pane)
        if session_id:
            member_state["agent_session_id"] = session_id
        status = pane.get("agent_status")
        if status:
            member_state["last_seen_status"] = status
            member_state["last_seen_at"] = now()
        save_squad(root, state)


def update_startup_state(root, squad, name, pane_id, phase=None, prompt_attempted=False):
    """Persist pending startup metadata, or clear it after successful initialization."""
    with squad_lock(root, squad):
        state = load_squad(root, squad)
        member_state = state.get("members", {}).get(name)
        if not member_state:
            raise Fail(f"cannot save startup state: {name} is not a member of {squad}")
        if pane_id:
            member_state["pane_id_last"] = pane_id
        member_state["label"] = member_label(honjin_name(root), name) or ""
        if phase is None:
            for key in ("startup_pending", "startup_phase", "startup_prompt_attempted"):
                member_state.pop(key, None)
        else:
            member_state["startup_pending"] = True
            member_state["startup_phase"] = phase
            member_state["startup_prompt_attempted"] = bool(prompt_attempted)
        save_squad(root, state)


TRUST_QUESTION = "Do you trust the contents of this project?"
TRUST_YES = "Yes, I trust this folder"
TRUST_BODY = "Antigravity CLI requires permission to read, edit, and execute files here."
TRUST_SELECTED = re.compile(r"^\s*[❯>›»●→▶]\s*(?:\d+[.)]\s*)?" + re.escape(TRUST_YES))
TRUST_NO_SELECTED = re.compile(r"^\s*[❯>›»●→▶]\s*(?:\d+[.)]\s*)?No\b")
OTHER_PROMPT = re.compile(
    r"\(y/n\)|\[y/N\]|allow (?:this|once|always)|do you want to|permission|approve|run this command",
    re.I,
)
TRUST_WAIT_MS = "60000"


def workdir_in_wt_home(workdir):
    """True only when workdir resolves (symlinks and `..` included) under WT_HOME."""
    try:
        resolved = Path(os.path.realpath(str(workdir)))
        base = Path(os.path.realpath(str(WT_HOME)))
    except (OSError, ValueError, TypeError):
        return False
    return resolved != base and base in resolved.parents


def trust_screen_is_default_yes(text):
    """Exact Workspace Trust dialog with 'Yes, I trust this folder' preselected, and no other prompt."""
    if TRUST_QUESTION not in text or TRUST_YES not in text:
        return False
    known = "\n".join(l for l in text.splitlines() if l.strip() != TRUST_BODY)
    if OTHER_PROMPT.search(known.replace(TRUST_QUESTION, "")):
        return False
    lines = text.splitlines()
    if any(TRUST_NO_SELECTED.match(line) for line in lines):
        return False
    return any(TRUST_SELECTED.match(line) for line in lines)


def approve_workspace_trust(agent_name, workdir):
    """Approve the Workspace Trust dialog only for panes under WT_HOME. Never edits settings.

    Returns True on success; False means fall back to the normal StartupPending flow.
    """
    if not workdir_in_wt_home(workdir):
        return False
    try:
        p = run(["herdr", "agent", "read", agent_name, "--source", "visible"], check=False)
        if p.returncode != 0 or not trust_screen_is_default_yes(p.stdout or ""):
            return False
        if run(["herdr", "agent", "send-keys", agent_name, "Enter"], check=False).returncode != 0:
            return False
        if run(
            ["herdr", "agent", "wait", agent_name, "--until", "idle", "--timeout", TRUST_WAIT_MS],
            check=False,
        ).returncode != 0:
            return False
    except Exception:
        return False
    sys.stderr.write(f"honjin-go: auto-approved Workspace Trust for {agent_name} (workdir under WT_HOME)\n")
    return True


def spawn(
    root, name, agent_type, project, anchor, split, model, prompt,
    *, pending_callback=None, existing_pane_id=None, start_agent=True, send_prompt=True,
    approve_trust=True,
):
    """Create/reuse a pane, start the CLI and send the boot prompt. Returns pane_id."""
    honjin = honjin_name(root)
    label = member_label(honjin, name)
    if not label:
        raise Fail(f"{name} is not a valid member role")
    direction = "down" if split == "v" else "right"
    agent_name = herdr_agent_name(root, name)
    args = []
    if model and agent_type != "opencode":
        args = ["--", "--model", str(model)]
    pane_id = existing_pane_id
    created_pane = False
    try:
        if not pane_id:
            pane_id = herdr(
                "pane", "split", anchor, "--direction", direction, "--no-focus", "--cwd", str(project)
            )["pane"]["pane_id"]
            created_pane = True
            herdr("pane", "rename", pane_id, label)
        if pending_callback and start_agent:
            pending_callback("start", pane_id, False)
        if start_agent:
            cmd = [
                "herdr", "agent", "start", agent_name,
                "--kind", HERRDR_KINDS.get(agent_type, agent_type), "--pane", pane_id, *args,
            ]
            try:
                p = run(cmd, check=False)
            except Exception:
                if agent_type == "antigravity" and pending_callback:
                    raise StartupPending(name, pane_id, "start") from None
                raise
            sys.stderr.write(p.stderr)
            sys.stdout.write(p.stdout)
            if p.returncode != 0:
                if agent_type == "antigravity" and pending_callback:
                    if not approve_workspace_trust(agent_name, project):
                        raise StartupPending(name, pane_id, "start")
                else:
                    raise Fail(f"could not start {name} (herdr agent start exit {p.returncode})")
        elif agent_type == "antigravity" and pending_callback and send_prompt and approve_trust:
            # Resume from the prompt phase: the trust dialog may still be on screen.
            approve_workspace_trust(agent_name, project)
        if send_prompt:
            if pending_callback:
                # Save before sending: a nonzero exit cannot prove the prompt was not delivered.
                pending_callback("prompt", pane_id, True)
            try:
                p = run(["herdr", "agent", "prompt", pane_id, prompt], check=False)
            except Exception:
                if agent_type == "antigravity" and pending_callback:
                    raise StartupPending(name, pane_id, "prompt") from None
                raise
            sys.stderr.write(p.stderr)
            sys.stdout.write(p.stdout)
            if p.returncode != 0:
                if agent_type == "antigravity" and pending_callback:
                    raise StartupPending(name, pane_id, "prompt")
                raise Fail(
                    f"started {name}, but could not send the boot prompt "
                    f"(herdr agent prompt exit {p.returncode})"
                )
        if pending_callback:
            pending_callback(None, pane_id, False)
        return pane_id
    except StartupPending:
        raise
    except Exception:
        if pane_id and created_pane:
            with contextlib.suppress(Fail, json.JSONDecodeError, KeyError, TypeError):
                herdr("pane", "close", pane_id)
        raise


def boot_prompt(root, name, role, task):
    # Quoted only when a path needs it (whitespace, for example).
    skill, procedure, script = (
        shlex.quote(str(p)) for p in (SKILL_DIR / "SKILL.md", SKILL_DIR / "references" / f"{role}.md", SCRIPT)
    )
    return (
        f"Read {skill} and {procedure}, "
        f"then act as {name} of honjin-go.\n"
        "Write messages and reports in the user's language.\n"
        f"honjin={honjin_name(root)} root={root} hj={script}\n"
        f"{task}"
    )


def print_pending_instructions(squad, name, label, pane_id, workdir, *, prompt_attempted=False):
    print(
        f"startup pending: member={name} pane={label} pane_id={pane_id} workdir={workdir}",
        file=sys.stderr,
    )
    print(
        "Inspect that pane and personally resolve any displayed workspace trust/permission prompt; "
        "hj will not approve it or send another prompt automatically.",
        file=sys.stderr,
    )
    print(f"then run: hj resume {squad} --dry-run", file=sys.stderr)
    if prompt_attempted:
        print(
            "If the pane confirms the boot prompt was not received, an explicit retry may duplicate "
            "a prompt that was delivered: hj resume "
            f"{squad} --member {name} --retry-prompt --yes",
            file=sys.stderr,
        )
    else:
        print(f"after resolving the prompt, run: hj resume {squad} --yes", file=sys.stderr)


def read_task(path):
    return Path(path).read_text().strip() if path else ""


# pm writes this file when the user declines the check of the project's working rules.
METHODS_OFF = "methods-hint-off"


def methods_hints(root):
    """What pm should do about the project's instruction files; empty when the user declined."""
    if (data_dir(root) / "pmo" / METHODS_OFF).exists():
        return []
    root = Path(root)
    claude = [p.read_text(errors="replace") for n in ("CLAUDE.md", ".claude/CLAUDE.md") if (p := root / n).is_file()]
    hints = ["check that the project's instructions have rules to investigate, implement, test and review"]
    if (root / "AGENTS.md").is_file() and claude and not any(re.search(r"@(\.{1,2}/)?AGENTS\.md\b", c) for c in claude):
        hints.append("CLAUDE.md does not import AGENTS.md, so Claude Code may not read AGENTS.md. Tell the user")
    return hints


# ---------- commands ----------


def cmd_init(args):
    # Before anything is created, and with everything that is missing listed at once.
    require_all()
    agent_type = launch_type(args.type)
    root = project_root()
    honjin = honjin_name(root)
    squads_dir(root).mkdir(parents=True, exist_ok=True)
    label = role_label(honjin, "pm")
    with role_lock(root, label):
        pane = herdr("pane", "get", os.environ["HERDR_PANE_ID"])["pane"]
        if pane_project_root(pane, label) != root:
            raise Fail(f"the current pane does not belong to this project root ({root}); pm was not joined")
        existing = labeled(label, root)
        if existing and existing["pane_id"] != pane["pane_id"]:
            raise Fail(f"pm role {label!r} is already assigned to pane {existing['pane_id']}")
        if is_git(root):
            exclude = Path(
                git(["rev-parse", "--path-format=absolute", "--git-path", "info/exclude"], root)
                .stdout.strip()
            )
            text = exclude.read_text() if exclude.exists() else ""
            if ".honjin/" not in text.splitlines():
                exclude.parent.mkdir(parents=True, exist_ok=True)
                exclude.write_text(text.rstrip("\n") + ("\n" if text else "") + ".honjin/\n")
        herdr("pane", "rename", pane["pane_id"], label)
    print(f"honjin={honjin}\nroot={root}\ntype={agent_type}\nhj={shlex.quote(str(SCRIPT))}")
    print("next: place pmo and the dashboard with `hj pmo`")
    for hint in methods_hints(root):
        print(f"methods: {hint} (see references/pm.md)")
    # Detect dead active squads after reboot etc. Never auto-restart.
    try:
        rows = reconcile_state(root)
    except Exception as e:
        rows = []
        print(f"warning: could not check squad liveness: {e}")
    dead = dead_member_rows(rows)
    if dead:
        squads = ", ".join(sorted({r["squad"] for r in dead}))
        print(f"warning: active members appear dead/missing (no auto-restart): {squads}")
        for r in dead:
            print(f"  - {r['squad']} {r['member']}: {r['status']} ({r.get('reason') or r.get('agent_status') or 'unknown'})")
        print("resume (explicit): hj.py reconcile  # details")
        for s in sorted({r["squad"] for r in dead}):
            print(f"resume (explicit): hj.py resume {s} --dry-run")
            print(f"resume (explicit): hj.py resume {s} --yes")


def pm_pane(root, honjin):
    """Resolve this project's unique pm pane, or label this verified caller pane."""
    label = role_label(honjin, "pm")
    with role_lock(root, label):
        pm = labeled(label, root)
        if pm:
            return pm
        if not squads_dir(root).is_dir():
            raise Fail("there is no pm pane. Run `hj.py init` first")
        pane = herdr("pane", "get", os.environ["HERDR_PANE_ID"])["pane"]
        if pane_project_root(pane, label) != Path(root).resolve():
            raise Fail(f"the current pane does not belong to this project root ({root}); it cannot be labeled pm")
        old = pane.get("label") or ""
        # A caller already labeled as any pm/pmo/dashboard/squad role cannot be claimed as pm.
        _, colon, role = old.rpartition(":")
        if old.startswith(f"{honjin}:") or (colon and re.fullmatch(r"pmo|dashboard|[a-z]{3}-(lead|wk-.+)", role)):
            raise Fail(f"there is no pm pane, and this pane belongs to another role ({old}). Run `hj.py pmo` in pm's pane")
        herdr("pane", "rename", pane["pane_id"], label)
        print(f"labeled this pane {label}" + (f" (it was {old})" if old else ""))
        return pane


def cmd_pmo(args):
    require_herdr()
    root = project_root()
    honjin = honjin_name(root)
    pm = pm_pane(root, honjin)
    pmo_label = role_label(honjin, "pmo")
    pmo = labeled(pmo_label, root)
    agent_type = None
    model = None
    if not pmo:
        agent_type = launch_type(args.type)
        model = launch_model(agent_type, args.model)
    with role_lock(root, pmo_label):
        pmo = labeled(pmo_label, root)
        if not pmo:
            if agent_type is None:
                agent_type = launch_type(args.type)
                model = launch_model(agent_type, args.model)
            spawn(
                root, "pmo", agent_type, root, pm["pane_id"], "h", model,
                boot_prompt(root, "pmo", "pmo", read_task(args.task_file)),
            )
            pmo = labeled(pmo_label, root)
        if not pmo:
            raise Fail(f"pmo pane {pmo_label!r} was not created or could not be verified")
        dashboard_label = role_label(honjin, "dashboard")
        if not labeled(dashboard_label, root):
            pane_id = herdr(
                "pane", "split", pmo["pane_id"], "--direction", "down", "--no-focus", "--cwd", str(root)
            )["pane"]["pane_id"]
            herdr("pane", "rename", pane_id, dashboard_label)
            pane = herdr("pane", "get", pane_id)["pane"]
            if pane_project_root(pane, dashboard_label) != Path(root).resolve():
                raise Fail(f"new dashboard pane {pane_id} does not belong to project root {root}")
            labeled(dashboard_label, root)
            command = f"HJ_ROOT={shlex.quote(str(root))} python3 {shlex.quote(str(SCRIPT))} dashboard --watch"
            herdr("pane", "run", pane_id, command)
    print("placed pmo and the dashboard")


def check_squad_name(s):
    if not re.fullmatch(r"[a-z]{3}", s) or s == "pmo":
        raise Fail("a squad name is 3 lowercase letters (pmo is reserved)")


def worktree_path(root, rel):
    return WT_HOME / f"{root.name}-{honjin_name(root)[-4:]}" / rel


def make_worktree(root, rel, branch, base, new=False):
    """Add the worktree, reusing the branch if it exists unless new is set.

    A branch created here gets no upstream (--no-track), so a bare `git push`
    cannot go to the branch it started from (e.g. origin/main).
    """
    path = worktree_path(root, rel)
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], root, check=False)
    if exists.returncode == 0 and not new:
        git(["worktree", "add", path, branch], root)
    else:
        git(["worktree", "add", "--no-track", "-b", branch, path, base], root)
    return path


def remove_new_worktree(root, path, branch):
    """Undo make_worktree(new=True): remove the worktree and the branch it just created."""
    for args in (["worktree", "remove", "--force", str(path)], ["branch", "-D", branch]):
        result = git(args, root, check=False)
        if result.returncode != 0:
            print(f"warning: git {' '.join(args)} failed: {result.stderr.strip()}", file=sys.stderr)
    with contextlib.suppress(OSError):
        Path(path).parent.rmdir()


def default_branch_names(root):
    """Names of the default branch: what origin/HEAD points to, plus main and master."""
    names = {"main", "master"}
    head = git(["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], root, check=False)
    ref = head.stdout.strip()
    if head.returncode == 0 and ref.startswith("refs/remotes/origin/"):
        names.add(ref[len("refs/remotes/origin/"):])
    return names


def check_new_branch(root, squad, branch):
    """Refuse a --branch name that is invalid, already exists or is the default branch.

    Only local refs are read (remote-tracking refs included); nothing is fetched.
    """
    checked = git(["check-ref-format", "--branch", branch], root, check=False)
    if checked.returncode != 0 or checked.stdout.strip() != branch:
        raise Fail(f"{branch!r} is not a valid branch name")
    # hj/... is reserved for the default names hj/<squad>/main and hj/<squad>/<role>.
    if branch == "hj" or branch.startswith("hj/"):
        raise Fail(f"{branch!r} is reserved: names hj and hj/... are for branches hj names itself")
    if branch in default_branch_names(root):
        raise Fail(f"{branch!r} is the default branch name; choose a new branch name")
    parts = branch.split("/")
    parents = ["/".join(parts[:i]) for i in range(1, len(parts))]
    places = [("refs/heads/", "locally")] + [
        (f"refs/remotes/{remote}/", f"on remote {remote!r}") for remote in git(["remote"], root).stdout.split()
    ]
    for prefix, where in places:
        if git(["rev-parse", "--verify", "--quiet", prefix + branch], root, check=False).returncode == 0:
            raise Fail(f"branch {branch!r} already exists {where}; choose a new branch name")
        # A ref cannot be both a branch and a folder of branches (feature vs feature/x).
        for parent in parents:
            if git(["rev-parse", "--verify", "--quiet", prefix + parent], root, check=False).returncode == 0:
                raise Fail(f"{branch!r} conflicts with the existing branch {parent!r} {where}")
        child = git(["for-each-ref", "--count=1", "--format=%(refname)", f"{prefix}{branch}/"], root).stdout.strip()
        if child:
            raise Fail(f"{branch!r} conflicts with the existing branch {child[len(prefix):]!r} {where}")


def make_local_only(root, branch):
    """Point the branch's pushRemote at a missing remote so a bare `git push` fails."""
    git(["config", f"branch.{branch}.pushRemote", LOCAL_ONLY_REMOTE], root)


def squad_branch_base(root):
    """Choose the current branch's upstream, local branch, or detached HEAD."""
    branch = git(["symbolic-ref", "--quiet", "--short", "HEAD"], root, check=False)
    if branch.returncode != 0:
        return "HEAD"
    upstream = git(
        ["rev-parse", "--symbolic-full-name", "@{upstream}"],
        root,
        check=False,
    )
    upstream_ref = upstream.stdout.strip()
    if upstream.returncode == 0 and upstream_ref.startswith("refs/remotes/"):
        return upstream_ref
    return branch.stdout.strip()


def cmd_squad_create(args):
    require_herdr()
    root = project_root()
    honjin = honjin_name(root)
    s = args.squad
    check_squad_name(s)
    if args.branch is not None and args.no_worktree:
        raise Fail("--branch cannot be used with --no-worktree")
    task = read_task(args.task_file)
    if not task:
        raise Fail("the request in --task-file is empty")
    agent_type = launch_type(args.type)
    model = launch_model(agent_type, args.model)
    name = f"{s}-lead"
    label = role_label(honjin, "lead", s)
    with role_lock(root, label):
        with squad_lock(root, s):
            if squad_path(root, s).exists():
                raise Fail(f"squad name {s} is already used. Choose another name")
            if labeled(label, root):
                raise Fail(f"lead role {label!r} already has a pane; resolve it before creating this squad")
            state = {
                "squad": s, "mission": args.mission, "status": "planning", "created": now(),
                "goals": [{"text": t, "done": False} for t in args.goal],
                "note": "", "waiting_on_user": "", "members": {},
                "workdir": str(root), "branch": "", "reports": [],
            }
            if args.branch is not None:
                if not is_git(root):
                    raise Fail("--branch needs a git repository")
                check_new_branch(root, s, args.branch)
                if worktree_path(root, f"{s}/main").exists():
                    raise Fail(f"{worktree_path(root, f'{s}/main')} already exists; remove it or choose another squad name")
            # A --branch branch is new; undo it if creating the squad fails afterwards.
            created = None
            if is_git(root) and not args.no_worktree:
                branch = args.branch if args.branch is not None else f"hj/{s}/main"
                base = args.base if args.base is not None else squad_branch_base(root)
                path = make_worktree(root, f"{s}/main", branch, base, new=args.branch is not None)
                if args.branch is not None:
                    created = (path, branch)
                state["workdir"] = str(path)
                state["branch"] = branch
            workdir = Path(state["workdir"])
            try:
                ws = herdr("workspace", "create", "--label", f"{s}: {args.mission}"[:60], "--cwd", str(workdir),
                           "--no-focus")
                state["workspace"] = ws["workspace"]["workspace_id"]
                root_pane = ws["root_pane"]["pane_id"]
                composed = f"squad={s}\n{task}"
                task_file = persist_task(root, s, name, composed, args.task_file)
                state["task_file"] = task_file
                member_state = member(agent_type, workdir, model, root, task_file, state["branch"])
                if agent_type == "antigravity":
                    member_state.update({
                        "startup_pending": True, "startup_phase": "pane",
                        "startup_prompt_attempted": False,
                    })
                state["members"][name] = member_state
                save_squad(root, state)
            except BaseException:
                if state.get("workspace"):
                    with contextlib.suppress(Exception):
                        herdr("workspace", "close", state["workspace"])
                squad_path(root, s).unlink(missing_ok=True)
                if created:
                    remove_new_worktree(root, *created)
                raise
        try:
            callback = (
                lambda phase, pane_id, attempted: update_startup_state(
                    root, s, name, pane_id, phase, attempted
                )
            ) if agent_type == "antigravity" else None
            prompt = boot_prompt(root, name, "lead", composed)
            if callback:
                pane_id = spawn(
                    root, name, agent_type, workdir, root_pane, "v", model,
                    prompt, pending_callback=callback,
                )
            else:
                pane_id = spawn(root, name, agent_type, workdir, root_pane, "v", model, prompt)
            record_spawned_member(root, s, name, pane_id)
        except StartupPending as e:
            print_pending_instructions(
                s, name, label, e.pane_id, workdir,
                prompt_attempted=e.phase == "prompt",
            )
            raise
        except Exception:
            with squad_lock(root, s):
                try:
                    herdr("workspace", "close", state["workspace"])
                finally:
                    squad_path(root, s).unlink(missing_ok=True)
                    if created:
                        remove_new_worktree(root, *created)
            raise
        lead = labeled(label, root)
        if not lead:
            raise Fail(f"lead pane {label!r} was not created or could not be verified")
        if lead["pane_id"] != root_pane:
            herdr("pane", "close", root_pane)
        print(f"squad={s} workspace={state['workspace']} lead={name} workdir={workdir}")


def member(agent_type, project, model, root, task_file="", branch=""):
    data = {
        "type": agent_type, "dir": str(project), "model": model or "",
        "active": True, "since": now(),
    }
    if task_file:
        data["task_file"] = task_file
    if branch:
        data["branch"] = branch
    return data


def worker_anchor(root, s, state):
    """Where the next worker goes: three columns under the lead, then stack them."""
    honjin = honjin_name(root)
    lead_pane = labeled(role_label(honjin, "lead", s), root)
    if not lead_pane:
        raise Fail(f"there is no {s}-lead pane")
    lead = lead_pane["pane_id"]
    ids = set()
    for name, member_state in state["members"].items():
        label = squad_member_label(honjin, s, name)
        if member_state.get("active") and label and "-wk-" in name:
            worker_pane = labeled(label, root)
            if worker_pane:
                ids.add(worker_pane["pane_id"])
    if not ids:
        return lead, "v"
    rects = [(p["rect"], p["pane_id"]) for p in layout(lead)["panes"] if p["pane_id"] in ids]
    if not rects:
        return lead, "v"
    columns = {}
    for rect, pane in sorted(rects, key=lambda r: (r[0]["x"], r[0]["y"])):
        columns.setdefault(rect["x"], []).append(pane)
    if len(columns) < ROW_WIDTH:
        return columns[max(columns)][0], "h"
    shortest = min(sorted(columns), key=lambda x: len(columns[x]))
    return columns[shortest][-1], "v"


def equalize_columns(root, s):
    """Give the worker columns equal widths while they are still a single row."""
    honjin = honjin_name(root)
    lead_pane = labeled(role_label(honjin, "lead", s), root)
    if not lead_pane:
        return
    lead = lead_pane["pane_id"]
    state = load_squad(root, s)
    ids = set()
    for name, member_state in state["members"].items():
        label = squad_member_label(honjin, s, name)
        if member_state.get("active") and label and "-wk-" in name:
            worker_pane = labeled(label, root)
            if worker_pane:
                ids.add(worker_pane["pane_id"])
    rects = sorted(
        (p for p in layout(lead)["panes"] if p["pane_id"] in ids),
        key=lambda p: p["rect"]["x"],
    )
    if len({p["rect"]["y"] for p in rects}) != 1:
        return
    for i in range(len(rects) - 1):
        r = rects[i]["rect"]
        ratio = next(
            (sp["ratio"] for sp in layout(lead)["splits"]
             if sp["direction"] == "right" and sp["rect"]["x"] == r["x"]
             and sp["rect"]["y"] == r["y"] and sp["rect"]["width"] > r["width"]),
            None,
        )
        if ratio is None:
            continue
        delta = 1 / (len(rects) - i) - ratio
        if abs(delta) < 0.0001:
            continue
        pane = rects[i + 1]["pane_id"] if delta < 0 else rects[i]["pane_id"]
        herdr("pane", "resize", "--pane", pane, "--direction", "left" if delta < 0 else "right",
              "--amount", f"{abs(delta):.4f}")


def cmd_worker(args):
    require_herdr()
    root = project_root()
    s = args.squad
    if not re.fullmatch(r"[a-z0-9]+(-[0-9]+)?", args.role):
        raise Fail("a role is lowercase letters and digits (number the same role -1, -2)")
    name = f"{s}-wk-{args.role}"
    task = read_task(args.task_file)
    if not task:
        raise Fail("the request in --task-file is empty")
    label = role_label(honjin_name(root), f"wk-{args.role}", s)
    with role_lock(root, label):
        with squad_state(root, s) as state:
            if state["status"] in FINISHED:
                raise Fail(f"squad {s} is {state['status']}")
            if state["members"].get(name, {}).get("active"):
                raise Fail(f"{name} is already running. Add a number suffix")
            if labeled(label, root):
                raise Fail(f"worker role {label!r} already has a pane; release it before starting another")
            agent_type = launch_type(args.type)
            model = launch_model(agent_type, args.model)
            workdir = Path(state["workdir"])
            extra = f"squad={s}\n"
            branch = ""
            if args.worktree:
                if not state["branch"]:
                    raise Fail("this squad does not use a worktree")
                if git(["config", "--get-regexp", rf"^remote\.{LOCAL_ONLY_REMOTE}\."], root,
                       check=False).stdout.strip():
                    raise Fail(f"a remote named {LOCAL_ONLY_REMOTE!r} exists; worker branches rely on it not existing")
                branch = f"hj/{s}/{args.role}"
                workdir = make_worktree(root, f"{s}/{args.role}", branch, state["branch"])
                make_local_only(root, branch)
                extra += f"branch={branch} (merge into {state['branch']})\n"
            anchor, split = worker_anchor(root, s, state)
        composed = extra + task
        task_file = persist_task(root, s, name, composed, args.task_file)
        member_state = member(agent_type, workdir, model, root, task_file, branch)
        callback = None
        if agent_type == "antigravity":
            member_state.update({
                "startup_pending": True, "startup_phase": "pane",
                "startup_prompt_attempted": False,
            })
            with locked_squad(root, s) as state:
                state["members"][name] = member_state
                if not state.get("task_file"):
                    state["task_file"] = task_file
            callback = lambda phase, pane_id, attempted: update_startup_state(
                root, s, name, pane_id, phase, attempted
            )
        try:
            prompt = boot_prompt(root, name, "worker", composed)
            pane_id = spawn(
                root, name, agent_type, workdir, anchor, split, model, prompt,
                pending_callback=callback,
            ) if callback else spawn(root, name, agent_type, workdir, anchor, split, model, prompt)
        except StartupPending as e:
            print_pending_instructions(
                s, name, label, e.pane_id, workdir,
                prompt_attempted=e.phase == "prompt",
            )
            raise
        except Exception:
            if agent_type == "antigravity":
                with locked_squad(root, s) as state:
                    state["members"].pop(name, None)
            raise
        if agent_type != "antigravity":
            with locked_squad(root, s) as state:
                state["members"][name] = member_state
                if not state.get("task_file"):
                    state["task_file"] = task_file
        record_spawned_member(root, s, name, pane_id)
        # A non-unique or unverified label must not be used as an anchor later.
        labeled(label, root)
        try:
            equalize_columns(root, s)
        except Fail as e:
            print(f"warning: could not adjust the widths: {e}", file=sys.stderr)
        print(f"worker={name} workdir={workdir}")


def despawn(root, sender, name, force):
    """Close the member's pane. Without force, refuse to stop a working or blocked agent."""
    label = member_label(honjin_name(root), name)
    if not label:
        return False
    pane = labeled(label, root)
    if not pane:
        return True
    if not force and pane.get("agent_status") in ("working", "blocked"):
        return False
    herdr("pane", "close", pane["pane_id"])
    return True


def cmd_release(args):
    root = project_root()
    name = f"{args.squad}-wk-{args.role}"
    label = squad_member_label(honjin_name(root), args.squad, name)
    if not label:
        raise Fail(f"{name} is not a valid member role")
    with role_lock(root, label):
        with squad_state(root, args.squad) as state:
            if name not in state["members"]:
                raise Fail(f"{name} is not a member")
        ok = despawn(root, f"{args.squad}-lead", name, args.force)
        if not ok and labeled(label, root):
            raise Fail(f"could not stop {name}. Check that it is idle; use --force if needed")
        with locked_squad(root, args.squad) as state:
            state["members"][name]["active"] = False
    print(f"stopped {name} (the worktree and branch remain)")


def dirty_dirs(state):
    dirty = []
    for d in sorted({m["dir"] for m in state["members"].values()}):
        if not Path(d).is_dir() or not is_git(d):
            continue
        lines = git(["status", "--porcelain", "--untracked-files=all"], d).stdout.splitlines()
        if any(l[3:] for l in lines):
            dirty.append(d)
    return dirty


def ensure_closable(root, args):
    """Refuse a squad that is unfinished or, for a worktree squad, has uncommitted changes."""
    with squad_state(root, args.squad) as state:
        if args.force:
            return
        if state["status"] not in FINISHED:
            raise Fail(f"status is {state['status']}. Set it to done or aborted before closing")
        # A shared workdir (no worktree) holds the user's own changes too.
        dirty = dirty_dirs(state) if state["branch"] else []
        if dirty:
            raise Fail("there are uncommitted changes:\n" + "\n".join(dirty))


def stop_members(root, squad):
    """Stop active members, workers first and the lead last. Returns those still running."""
    with squad_state(root, squad) as state:
        names = sorted(state["members"], key=lambda n: n.endswith("-lead"))
    left = []
    for name in names:
        with squad_state(root, squad) as state:
            active = state["members"].get(name, {}).get("active")
        if not active:
            continue
        label = squad_member_label(honjin_name(root), squad, name)
        if not label:
            left.append(name)
            continue
        with role_lock(root, label):
            # A member whose pane is already gone cannot block the close.
            if despawn(root, "pm", name, True) or not labeled(label, root):
                deactivate_member(root, squad, name)
            else:
                left.append(name)
    return left


def cmd_close(args):
    require_herdr()
    root = project_root()
    ensure_closable(root, args)
    left = stop_members(root, args.squad)
    if left:
        raise Fail("members that cannot be stopped: " + ", ".join(left))
    with squad_state(root, args.squad) as state:
        workspace = state.get("workspace")
    if workspace and any(w["workspace_id"] == workspace for w in herdr("workspace", "list")["workspaces"]):
        herdr("workspace", "close", workspace)
    with locked_squad(root, args.squad) as state:
        state["status"] = "closed"
    print(f"closed {args.squad} (the worktrees and branches remain)")


def state_changes_requested(args):
    """Whether the options ask for any state change (and so the file must be rewritten)."""
    return any(
        v is not None
        for v in (args.status, args.goal_add, args.goal_done, args.goal_undone, args.note,
                  args.waiting_user, args.report)
    )


def apply_state_changes(state, args):
    """Apply the state options to state; fails before anything is saved."""
    if args.status:
        state["status"] = args.status
    if args.goal_add:
        state["goals"] += [{"text": t, "done": False} for t in args.goal_add]
    for numbers, done in ((args.goal_done, True), (args.goal_undone, False)):
        for n in numbers or []:
            if not 1 <= n <= len(state["goals"]):
                raise Fail(f"goal {n} does not exist")
            state["goals"][n - 1]["done"] = done
    if args.note is not None:
        state["note"] = args.note
    if args.waiting_user is not None:
        state["waiting_on_user"] = args.waiting_user
    if args.report:
        state["reports"].append(args.report)
    if args.status == "done":
        open_goals = [i for i, g in enumerate(state["goals"], 1) if not g["done"]]
        if open_goals or not state["goals"]:
            raise Fail(f"cannot set done. Unmet goals: {open_goals or 'no goals set'}")


def cmd_state(args):
    root = project_root()
    with locked_squad(root, args.squad, save=state_changes_requested(args)) as state:
        apply_state_changes(state, args)
    print(json.dumps(state, ensure_ascii=False, indent=2))


def cmd_report_path(args):
    root = project_root()
    title = re.sub(r"[\\/\x00-\x1f\s]+", "-", args.title).strip("-.")[:60] or "report"
    t = datetime.now()
    day = data_dir(root) / t.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    stem = f"{t.strftime('%H%M')}-{args.squad}-{title}"
    print(f"report={day / (stem + '.md')}\nattachments={day / stem}")


# ---------- issues ----------

# Problems outside the running missions. `hj issue` is the only writer of this file.
CLOSE_REASONS = ("resolved", "dropped")
LOCAL_PATH = re.compile(r"/(?:home|Users|tmp|root|mnt|private|var/folders)/|~[/\\]|\b[A-Za-z]:[\\/]")
SECRET_WORD = re.compile(
    r"cookie|token|passw(?:or)?d|secret|api[_ -]?key|\u30af\u30c3\u30ad\u30fc|\u30c8\u30fc\u30af\u30f3|\u30d1\u30b9\u30ef\u30fc\u30c9|\u79d8\u5bc6\u9375",  # also Japanese: cookie, token, password, private key
    re.IGNORECASE,
)
ISSUE_URL = re.compile(r"https://[^/\s]+/[^/\s]+/[^/\s]+/issues/(\d+)")


def issues_path(root):
    return data_dir(root) / "pmo" / "issues.json"


def valid_issue(i):
    if not isinstance(i, dict) or not isinstance(i.get("id"), int):
        return False
    if not all(isinstance(i.get(k), str) for k in ("title", "detail", "from", "status")):
        return False
    if not {"github", "closed_reason", "closed_note"} <= i.keys():
        return False
    github = i["github"]
    if github is None:
        return i["status"] != "github"
    return isinstance(github, dict) and {"repo", "number", "url"} <= github.keys()


def load_issues(root):
    path = issues_path(root)
    if not path.exists():
        return {"next": 1, "issues": []}
    try:
        data = json.loads(path.read_text())
    except ValueError as e:
        raise Fail(f"cannot read {path}: {e}")
    if not (
        isinstance(data, dict)
        and isinstance(data.get("next"), int)
        and isinstance(data.get("issues"), list)
        and all(valid_issue(i) for i in data["issues"])
    ):
        raise Fail(f"{path} has the wrong shape")
    return data


@contextlib.contextmanager
def issues_lock(root):
    """Hold across load_issues .. save_issues; never across a gh call."""
    with _file_lock(issues_path(root).with_suffix(".lock")):
        yield


def save_issues(root, data):
    path = issues_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def issue_ref(number):
    """Local number for display. A bare #N would link to a GitHub issue or PR."""
    return f"HJ-{number}"


def find_issue(data, number):
    issue = next((i for i in data["issues"] if i["id"] == number), None)
    if issue is None:
        raise Fail(f"issue {issue_ref(number)} does not exist")
    return issue


def one_line(text):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()


def gh(args, cwd, stdin=None):
    try:
        p = run(["gh", *args], check=False, cwd=cwd, stdin=stdin)
    except FileNotFoundError:
        raise Fail("gh was not found. Install the GitHub CLI and log in")
    if p.returncode != 0:
        raise Fail(
            f"gh {' '.join(args[:2])} failed "
            "(check the gh login and that this is a GitHub repository)\n"
            f"{(p.stderr or p.stdout).strip()}"
        )
    return p.stdout


def local_paths(root, text):
    """Local paths in the text; any of them stops the post."""
    reasons = []
    for path in (str(root), str(HOME)):
        if path != "/" and path in text:
            reasons.append(f"local path: {path}")
    reasons += [f"local path: {m}" for m in sorted(set(LOCAL_PATH.findall(text)))]
    return reasons


def cmd_issue_add(args):
    root = project_root()
    title = one_line(args.title)
    if not title:
        raise Fail("--title is empty")
    with issues_lock(root):
        data = load_issues(root)
        number, stamp = data["next"], now()
        data["next"] = number + 1
        data["issues"].append(
            {
                "id": number,
                "title": title,
                "detail": args.detail.strip(),
                "from": args.source,
                "status": "open",
                "created": stamp,
                "updated": stamp,
                "github": None,
                "closed_reason": None,
                "closed_note": "",
            }
        )
        save_issues(root, data)
    print(f"issue={issue_ref(number)}")


def cmd_issue_list(args):
    issues = load_issues(project_root())["issues"]
    if not args.all:
        issues = [i for i in issues if i["status"] == "open"]
    if args.json:
        print(json.dumps(issues, ensure_ascii=False, indent=2))
        return
    if not issues:
        print("no issues")
    for i in issues:
        extra = [f"from={i['from']}"] if i["from"] else []
        if i["github"]:
            extra.append(i["github"]["url"])
        if i["status"] == "closed":
            extra.append(f"{i['closed_reason']} {i['closed_note']}".strip())
        suffix = f"  ({', '.join(extra)})" if extra else ""
        print(f"{issue_ref(i['id'])} {i['status']} {i['title']}{suffix}")


def close_issue(issue, reason, note=""):
    issue.update(status="closed", closed_reason=reason, closed_note=note, updated=now())


def cmd_issue_close(args):
    root = project_root()
    with issues_lock(root):
        data = load_issues(root)
        issue = find_issue(data, args.number)
        if issue["status"] == "closed":
            raise Fail(f"issue {issue_ref(args.number)} is closed")
        github = issue["github"]
        close_issue(issue, args.reason, one_line(args.note))
        save_issues(root, data)
    print(f"closed={issue_ref(args.number)} reason={args.reason}")
    if github:
        print(f"the GitHub issue was not closed: {github['url']}")


def cmd_issue_github(args):
    root = project_root()
    issue = find_issue(load_issues(root), args.number)
    if issue["github"]:
        raise Fail(f"issue {issue_ref(args.number)} is already registered: {issue['github']['url']}")
    if issue["status"] != "open":
        raise Fail(f"issue {issue_ref(args.number)} is closed")
    title, body = issue["title"], issue["detail"] or issue["title"]
    text = f"{title}\n{body}"
    reasons = local_paths(root, text)
    if reasons:
        raise Fail(
            f"issue {issue_ref(args.number)} cannot be posted to GitHub. Rewrite the issue "
            "(close --reason dropped, then add)\n" + "\n".join(f"  {r}" for r in reasons)
        )
    repo = args.repo
    if not repo:
        out = gh(["repo", "view", "--json", "nameWithOwner"], root)
        try:
            repo = json.loads(out)["nameWithOwner"]
        except (ValueError, KeyError, TypeError):
            raise Fail("cannot determine the target repository. Pass --repo owner/name")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise Fail(f"--repo must have the form owner/name: {repo}")
    words = ", ".join(sorted(set(SECRET_WORD.findall(text))))
    warning = f"Caution: check that no secrets are included (matched words: {words})" if words else ""
    if not args.yes:
        print(f"repo: {repo}\ntitle: {title}\nbody:\n{body}\n---")
        if warning:
            print(warning)
        print(f"Not posted. To post: hj issue github {args.number} --repo {repo} --yes")
        return
    if warning:
        print(warning)
    out = gh(["issue", "create", "--repo", repo, "--title", title, "--body-file", "-"], root, body)
    match = ISSUE_URL.search(out)
    if not match:
        raise Fail(f"cannot read the issue URL. It may have been posted, so check GitHub\n{out}")
    # Read again: the list may have changed while gh was running.
    github = {"repo": repo, "number": int(match.group(1)), "url": match.group(0)}
    with issues_lock(root):
        data = load_issues(root)
        target = find_issue(data, args.number)
        target["github"] = github
        close_issue(target, "github")
        save_issues(root, data)
    print(f"closed={issue_ref(args.number)} reason=github github={github['url']}")


def issue_section(root):
    """Dashboard lines for unresolved issues; reads the file only, never calls gh."""
    try:
        lines = [
            f"  {issue_ref(i['id']):<6} {i['title']}"
            for i in load_issues(root)["issues"]
            if i["status"] == "open"
        ]
    except (Fail, OSError, KeyError, TypeError, AttributeError):
        return ["", "Cannot read the issue list: pmo/issues.json"]
    if not lines:
        return []
    return ["", f"ISSUES {len(lines)}", *lines]


# ---------- reconcile / resume ----------

RECONCILE_STATES = ("alive", "pane_missing", "agent_missing_or_dead", "workspace_missing", "label_conflict")


def pane_is_alive(pane):
    status = (pane or {}).get("agent_status")
    if status in ("blocked", "working", "idle", "done"):
        return True, status
    if status in ("dead", "exited", "gone", "missing"):
        return False, status or "dead"
    # Unknown status but pane exists: treat as present but not confidently alive.
    return False, status or "no_agent"


def member_health(root, state, name, member_state, pane_list=None):
    s = state["squad"]
    honjin = honjin_name(root)
    label = member_state.get("label") or squad_member_label(honjin, s, name)
    if not label:
        return {
            "squad": s, "member": name, "label": label or "", "status": "label_conflict",
            "pane_id": "", "agent_status": "", "session_id": member_state.get("agent_session_id", ""),
            "task_file": member_state.get("task_file", ""), "reason": "unrecognized member role",
        }
    try:
        pane = labeled(label, root, pane_list)
    except Fail as e:
        return {
            "squad": s, "member": name, "label": label, "status": "label_conflict",
            "pane_id": "", "agent_status": "", "session_id": member_state.get("agent_session_id", ""),
            "task_file": member_state.get("task_file", ""), "reason": str(e),
        }
    if pane is None:
        status = "pane_missing"
        if state.get("workspace"):
            # workspace missing is stronger signal than pane missing when dir is gone too
            ws_dir = Path(member_state.get("dir", ""))
            if ws_dir and not ws_dir.exists():
                status = "workspace_missing"
        return {
            "squad": s, "member": name, "label": label, "status": status,
            "pane_id": "", "agent_status": "gone", "session_id": member_state.get("agent_session_id", ""),
            "task_file": member_state.get("task_file", ""), "reason": "no pane for label",
        }
    if member_state.get("startup_pending"):
        agent_status = pane.get("agent_status", "")
        session_id = member_state.get("agent_session_id", "") or pane_agent_session(pane)
        member_state.setdefault("label", label)
        member_state["pane_id_last"] = pane.get("pane_id", member_state.get("pane_id_last", ""))
        if session_id:
            member_state["agent_session_id"] = session_id
        member_state["last_seen_status"] = agent_status
        member_state["last_seen_at"] = now()
        return {
            "squad": s, "member": name, "label": label, "status": "startup_pending",
            "pane_id": pane.get("pane_id", ""), "agent_status": agent_status,
            "session_id": session_id, "task_file": member_state.get("task_file", ""),
            "startup_phase": member_state.get("startup_phase", "start"),
            "prompt_attempted": bool(member_state.get("startup_prompt_attempted")),
            "reason": "Antigravity startup is pending",
        }
    alive, agent_status = pane_is_alive(pane)
    # A pane with no agent status is suspicious after reboot; treat as dead/missing agent.
    if pane and not pane.get("agent_status") and not pane_agent_session(pane):
        alive, agent_status = False, "no_agent"
    result = "alive" if alive else "agent_missing_or_dead"
    session_id = member_state.get("agent_session_id", "") or pane_agent_session(pane)
    # Opportunistically remember metadata for future reconcile/resume.
    member_state.setdefault("label", label)
    member_state["pane_id_last"] = pane.get("pane_id", member_state.get("pane_id_last", ""))
    if session_id:
        member_state["agent_session_id"] = session_id
    member_state["last_seen_status"] = agent_status
    member_state["last_seen_at"] = now()
    return {
        "squad": s, "member": name, "label": label, "status": result,
        "pane_id": pane.get("pane_id", ""), "agent_status": agent_status,
        "session_id": session_id, "task_file": member_state.get("task_file", ""),
        "reason": "" if alive else f"agent_status={agent_status}",
    }


def reconcile_state(root, squad=None, pane_list=None):
    if pane_list is None:
        try:
            pane_list = panes()
        except Exception:
            pane_list = []
    states = [load_squad(root, squad)] if squad else all_squads(root)
    rows = []
    for state in states:
        if state.get("status") == "closed":
            continue
        with squad_lock(root, state["squad"]):
            state = load_squad(root, state["squad"])
            dirty = False
            for name, member_state in state.get("members", {}).items():
                if not member_state.get("active"):
                    continue
                row = member_health(root, state, name, member_state, pane_list)
                rows.append(row)
                dirty = True
            if dirty:
                # member_health may have refreshed metadata.
                save_squad(root, state)
    return rows


def dead_member_rows(rows):
    return [r for r in rows if r["status"] != "alive"]


def print_reconcile(rows):
    if not rows:
        print("no active members")
        return
    for r in rows:
        parts = [
            f"squad={r['squad']}", f"member={r['member']}", f"status={r['status']}",
            f"label={r['label'] or '-'}", f"pane={r['pane_id'] or '-'}",
            f"agent={r['agent_status'] or '-'}",
        ]
        if r.get("session_id"):
            parts.append(f"session={r['session_id']}")
        if r.get("task_file"):
            parts.append(f"task={r['task_file']}")
        if r.get("status") == "startup_pending":
            parts.append(f"phase={r.get('startup_phase', 'start')}")
            parts.append(f"prompt_attempted={str(bool(r.get('prompt_attempted'))).lower()}")
        if r.get("reason"):
            parts.append(f"reason={r['reason']}")
        print(" ".join(parts))
    dead = dead_member_rows(rows)
    if dead:
        squads = sorted({r["squad"] for r in dead})
        print("")
        print("resume candidates (explicit only; no auto-restart):")
        for s in squads:
            print(f"  hj.py resume {s} --dry-run")
            print(f"  hj.py resume {s} --yes")
    else:
        print("")
        print("all active members are alive")


def cmd_reconcile(args):
    require_herdr()
    root = project_root()
    rows = reconcile_state(root, args.squad)
    print_reconcile(rows)


def cmd_doctor(args):
    # Alias with the same behavior.
    cmd_reconcile(args)


def workspace_exists_for_squad(state):
    ws = state.get("workspace")
    if not ws:
        return False
    try:
        return any(w.get("workspace_id") == ws for w in herdr("workspace", "list").get("workspaces", []))
    except Exception:
        return False


def resume_anchor(root, state):
    """Anchor for resumed members: lead pane, workspace root, workspace pane, else fail."""
    honjin = honjin_name(root)
    s = state["squad"]
    ws = state.get("workspace")
    workspace_panes = None
    if ws:
        try:
            workspace_panes = panes_in_workspace(ws)
        except Exception:
            workspace_panes = []
    # prefer existing lead pane
    lead_name = f"{s}-lead"
    lead = state.get("members", {}).get(lead_name, {})
    lead_label = lead.get("label") or role_label(honjin, "lead", s)
    pane = None
    with contextlib.suppress(Exception):
        pane = labeled(lead_label, root, workspace_panes) if ws else labeled(lead_label, root)
    if pane:
        return pane["pane_id"], "v", "lead-pane"
    if ws:
        try:
            for w in herdr("workspace", "list").get("workspaces", []):
                if w.get("workspace_id") == ws:
                    root_pane = w.get("root_pane_id") or w.get("root_pane")
                    if isinstance(root_pane, dict):
                        root_pane = root_pane.get("pane_id")
                    if isinstance(root_pane, str) and root_pane.strip():
                        return root_pane.strip(), "v", "workspace-root"
        except Exception:
            pass
        try:
            for workspace_pane in workspace_panes:
                if not isinstance(workspace_pane, dict):
                    continue
                pane_workspace = workspace_pane.get("workspace_id")
                if pane_workspace is not None and pane_workspace != ws:
                    continue
                pane_id = workspace_pane.get("pane_id")
                if isinstance(pane_id, str) and pane_id.strip():
                    return pane_id.strip(), "v", "workspace-pane"
        except Exception:
            pass
    raise Fail(
        f"squad {s} has no live lead pane and no reusable herdr workspace; "
        f"recreate the squad or restore the herdr workspace manually"
    )


def cmd_resume(args):
    require_herdr()
    if args.retry_prompt and not args.yes:
        raise Fail("--retry-prompt requires --yes")
    if args.retry_prompt and not args.member:
        raise Fail("--retry-prompt requires --member so the ambiguous prompt retry is targeted")
    root = project_root()
    with squad_state(root, args.squad) as state:
        if state.get("status") in FINISHED:
            raise Fail(f"squad {args.squad} is {state['status']}")
    workspace_exists = workspace_exists_for_squad(state)
    if state.get("workspace") and not workspace_exists and not args.recreate_workspace:
        raise Fail(
            f"herdr workspace {state['workspace']} is missing; "
            "rerun with --recreate-workspace to resume safely"
        )
    recreate_workspace = args.recreate_workspace and not workspace_exists
    if recreate_workspace:
        ambiguous_members = sorted(
            name for name, member_state in state.get("members", {}).items()
            if isinstance(member_state, dict)
            and member_state.get("active")
            and member_state.get("startup_phase") == "prompt"
            and member_state.get("startup_prompt_attempted")
        )
        if ambiguous_members:
            raise Fail(
                "cannot recreate workspace while prompt delivery is ambiguous for active "
                f"member(s): {', '.join(ambiguous_members)}"
            )
    if recreate_workspace:
        # A missing workspace ID may make herdr pane list fail with workspace_not_found.
        # Treat its pane set as empty until the replacement workspace has been created.
        pane_list = []
    else:
        pane_list = panes_in_workspace(state["workspace"]) if state.get("workspace") else panes()
    rows = []
    for name, member_state in state.get("members", {}).items():
        if not member_state.get("active"):
            continue
        if args.member and name != args.member:
            continue
        rows.append(member_health(root, state, name, member_state, pane_list))
    if args.member and not rows:
        raise Fail(f"{args.member} is not an active member of {args.squad}")
    dead = [r for r in rows if r["status"] != "alive"]
    if not dead:
        print("no members to resume")
        return
    # Safety: refuse ambiguous/conflicting targets.
    conflicts = [r for r in dead if r["status"] == "label_conflict"]
    if conflicts:
        details = "; ".join(f"{r['member']}: {r['reason']}" for r in conflicts)
        raise Fail(f"cannot resume because labels conflict: {details}")
    missing_workspace = [r for r in dead if r["status"] == "workspace_missing"]
    if missing_workspace and not args.recreate_workspace:
        names = ", ".join(r["member"] for r in missing_workspace)
        raise Fail(
            f"herdr workspace/workdir missing for: {names}. "
            f"Restore the workdir/herdr workspace or rerun with --recreate-workspace"
        )
    plan = []
    for r in dead:
        member_state = state["members"][r["member"]]
        task_file = member_state.get("task_file") or state.get("task_file")
        task = task_text_from_state(root, state, r["member"])
        if not task:
            raise Fail(f"no saved task/prompt found for {r['member']} (task_file={task_file or '-'})")
        plan.append((r, member_state, task, task_file))
    print("resume plan:")
    for r, member_state, _task, task_file in plan:
        print(
            f"  - {r['member']} type={member_state.get('type','')} model={member_state.get('model','') or '-'} "
            f"dir={member_state.get('dir','')} task={task_file} status={r['status']}"
        )
        if r["status"] == "startup_pending":
            print(
                f"    pane={r['label']} pane_id={r['pane_id'] or '-'} workdir={member_state.get('dir','')} "
                f"phase={r.get('startup_phase','start')}"
            )
            print("    inspect pane; user must resolve any displayed trust/approval prompt")
            if r.get("prompt_attempted"):
                print(
                    "    ordinary --yes will not resend this prompt; after inspecting, use "
                    f"`hj resume {args.squad} --member {r['member']} --retry-prompt --yes` "
                    "only if a retry is intended "
                    "(it may duplicate a delivered prompt)"
                )
            else:
                print(f"    after resolving any prompt, run `hj resume {args.squad} --yes`")
    if not args.yes:
        print("dry-run only. Re-run with --yes to start these members. Existing live members are never restarted.")
        return
    if args.retry_prompt:
        retry_rows = [r for r in dead if r["member"] == args.member]
        if len(retry_rows) != 1 or retry_rows[0]["status"] != "startup_pending" or not retry_rows[0].get("prompt_attempted"):
            raise Fail("--retry-prompt is only valid for a pending member whose prompt delivery was already attempted")

    # Recreate herdr workspace if requested and missing.
    if recreate_workspace:
        workdir = Path(state.get("workdir") or root)
        workdir.mkdir(parents=True, exist_ok=True)
        ws = herdr("workspace", "create", "--label", f"{state['squad']}: {state.get('mission','')}"[:60],
                   "--cwd", str(workdir), "--no-focus")
        workspace_id = ws["workspace"]["workspace_id"]
        with locked_squad(root, args.squad) as latest:
            latest["workspace"] = workspace_id
        state["workspace"] = workspace_id
        print(f"recreated workspace={workspace_id}")

    # Resume lead first when needed so workers can anchor below it.
    plan.sort(key=lambda item: (0 if item[0]["member"].endswith("-lead") else 1, item[0]["member"]))
    honjin = honjin_name(root)
    for r, member_state, task, task_file in plan:
        name = r["member"]
        label = r.get("label") or squad_member_label(honjin, args.squad, name)
        if not label:
            raise Fail(f"{name} is not a valid member role")
        with role_lock(root, label):
            # Re-check liveness just before spawn without holding squad_lock across pane queries.
            workspace_id = state.get("workspace")
            current_panes = panes_in_workspace(workspace_id) if workspace_id else panes()
            skip_msg = None
            with squad_lock(root, args.squad):
                latest = load_squad(root, args.squad)
                if latest.get("workspace") != workspace_id:
                    raise Fail("squad workspace changed during resume; retry after reconciling")
                latest_member = latest.get("members", {}).get(name, {})
                if not latest_member.get("active"):
                    skip_msg = f"skip {name}: no longer active"
                else:
                    health = member_health(root, latest, name, latest_member, current_panes)
                    if health["status"] == "alive":
                        save_squad(root, latest)
                        skip_msg = f"skip {name}: already alive"
                    elif health["status"] == "label_conflict":
                        raise Fail(f"cannot resume {name}: {health['reason']}")
                    else:
                        agent_type = latest_member.get("type") or "opencode"
                        model = launch_model(agent_type, latest_member.get("model") or None)
                        project = Path(latest_member.get("dir") or latest.get("workdir") or root)
                        existing_pane_id = (
                            health["pane_id"] if health["status"] == "startup_pending" else None
                        )
                        startup_phase = health.get("startup_phase", "start")
                        prompt_attempted = health.get("prompt_attempted", False)
                        already_started_pending_start = (
                            health["status"] == "startup_pending"
                            and startup_phase == "start"
                            and agent_type == "antigravity"
                            and health.get("agent_status") in ("idle", "working", "done")
                        )
            if skip_msg:
                print(skip_msg)
                continue
            if (
                health["status"] == "startup_pending" and prompt_attempted
                and not (args.retry_prompt and name == args.member)
            ):
                print(
                    f"keep pending {name}: prompt delivery is ambiguous; inspect pane "
                    f"{health['label']} ({health['pane_id']}) and use --member {name} "
                    "--retry-prompt --yes only if a duplicate may be acceptable"
                )
                continue
            if not project.exists():
                if args.recreate_workspace:
                    project.mkdir(parents=True, exist_ok=True)
                else:
                    raise Fail(f"workdir missing for {name}: {project}")
            anchor, split, anchor_kind = resume_anchor(root, latest)
            task_lines = task.splitlines()
            extra_lines = []
            if f"squad={args.squad}" not in task_lines:
                extra_lines.append(f"squad={args.squad}")
            if name.endswith("-lead"):
                role = "lead"
            else:
                role = "worker"
                prefix = f"{args.squad}-wk-"
                worker_role = name[len(prefix):] if name.startswith(prefix) else name
                if f"role={worker_role}" not in task_lines:
                    extra_lines.append(f"role={worker_role}")
            extra = "".join(f"{line}\n" for line in extra_lines)
            prompt = boot_prompt(root, name, role, extra + task)
            callback = (
                lambda phase, pane_id, attempted: update_startup_state(
                    root, args.squad, name, pane_id, phase, attempted
                )
            ) if agent_type == "antigravity" else None
            try:
                pane_id = spawn(
                    root, name, agent_type, project, anchor, split, model, prompt,
                    pending_callback=callback,
                    existing_pane_id=existing_pane_id,
                    start_agent=(startup_phase != "prompt" and not already_started_pending_start),
                    send_prompt=True,
                    approve_trust=not already_started_pending_start,
                ) if callback else spawn(root, name, agent_type, project, anchor, split, model, prompt)
            except StartupPending as e:
                print_pending_instructions(
                    args.squad, name, label, e.pane_id, project,
                    prompt_attempted=e.phase == "prompt",
                )
                raise
            with locked_squad(root, args.squad) as latest:
                m = latest["members"][name]
                m["task_file"] = task_file or m.get("task_file", "")
                m["active"] = True
            record_spawned_member(root, args.squad, name, pane_id)
            print(f"resumed {name} pane={pane_id} anchor={anchor_kind}")
    print("resume done")




def snapshot(root, pane_list=None):
    """Join squad state files with what herdr sees now."""
    honjin = honjin_name(root)
    if pane_list is None:
        pane_list = panes()
    rows, alerts = [], []
    for state in all_squads(root):
        if state["status"] == "closed":
            continue
        s = state["squad"]
        members = {}
        for name, m in state["members"].items():
            if not m["active"]:
                continue
            label = squad_member_label(honjin, s, name)
            if not label:
                members[name] = "blocked"
                alerts.append((s, name, f"unrecognized member role {name}"))
                continue
            try:
                pane = labeled(label, root, pane_list)
            except Fail as e:
                members[name] = "blocked"
                alerts.append((s, name, str(e)))
                continue
            members[name] = pane.get("agent_status", "unknown") if pane else "gone"
            if members[name] in ("blocked", "gone"):
                alerts.append((s, name, members[name]))
        if state["waiting_on_user"]:
            alerts.append((s, "user", state["waiting_on_user"]))
        rows.append((state, members))
    for item in _load_queue_items(queue_failed_dir(root)):
        alerts.append((
            "queue",
            item.get("to", "?"),
            f"message {item.get('id', '?')} failed ({item.get('last_reason') or 'unknown'})",
        ))
    return rows, alerts


# East Asian Wide emoji only: no U+FE0F, no ambiguous width.
MEMBER_ICONS = {
    "idle": "💤",
    "working": "🔄",
    "done": "✅",
    "gone": "❌",
    "blocked": "⛔",
    "unknown": "❓",
}
SQUAD_ICONS = {
    "planning": "📝",
    "working": "🔄",
    "review": "🔍",
    "waiting_user": "🙋",
    "done": "✅",
    "aborted": "🛑",
    "closed": "📦",
}


def char_widths(text):
    """Columns per character; errs wide so a line never overflows."""
    previous = 0
    for ch in text:
        if ch == "\ufe0f":  # turns a narrow symbol into a two-column emoji
            w = 1 if previous == 1 else 0
        elif unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            w = 0
        else:
            w = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        yield ch, w
        previous = w


def text_width(text):
    return sum(w for _, w in char_widths(text))


def head(text, width):
    """Longest prefix that fits in width columns."""
    out, used = "", 0
    for ch, w in char_widths(text):
        used += w
        if used > width:
            break
        out += ch
    return out


def clip(text, width):
    text = re.sub(r"[\t\r\n]", " ", text)
    return text if text_width(text) <= width else head(text, width - 1) + "…"


def wrap(items, width, sep="   ", indent="  "):
    """Lay items out side by side, folding instead of cutting."""
    lines, line = [], ""
    for item in items:
        if line and text_width(line + sep + item) <= width:
            line += sep + item
            continue
        if line:
            lines.append(line)
        line = indent + item
        while text_width(line) > width:
            first = head(line, width)
            lines.append(first)
            line = indent + line[len(first):]
    return lines + [line] if line else lines


def indent_for(columns, width):
    """Narrow screens shrink the indent so wrap() keeps room for one wide character."""
    return " " * min(columns, width - 6)


def legend(width):
    """Member states, then the squad states not already shown; first two columns aligned."""
    top = [f"{icon} {name}" for name, icon in MEMBER_ICONS.items()]
    # closed squads are not listed
    bottom = [f"{i} {n}" for n, i in SQUAD_ICONS.items() if n not in MEMBER_ICONS and n != "closed"]
    for k, pair in enumerate(list(zip(top, bottom))[:2]):
        widest = max(map(text_width, pair))
        top[k], bottom[k] = (cell + " " * (widest - text_width(cell)) for cell in pair)
    title = "legend: "
    indent = indent_for(len(title), width)
    first = wrap(top, width, sep=" ", indent=indent)
    if len(indent) == len(title):
        first[0] = title + first[0][len(indent):]
    else:
        first.insert(0, title.strip())
    return first + wrap(bottom, width, sep=" ", indent=indent)


def fold_url(line, width):
    """The Report UI line within width: the label and the hint go to their own lines, the URL is never cut."""
    m = re.search(r"https?://\S+", line)
    if text_width(line) <= width or not m:
        return [clip(line, width)]
    lines = []
    for piece in (line[:m.start()].strip(), m.group(0), line[m.end():].strip()):
        if not piece:
            continue
        if lines and text_width(lines[-1] + " " + piece) <= width:
            lines[-1] += " " + piece
        else:
            lines.append(piece)
    # The URL may be wider than the pane: the terminal wraps it whole. The rest is clipped as before.
    return [l if m.group(0) in l else clip(l, width) for l in lines]


def render(rows, alerts, stalled, width, issues=(), ui_line=""):
    width = max(width, 8)  # wrap() needs room for the indent and one wide character
    top = [clip(f"honjin-go dashboard {now()}", width), *(fold_url(ui_line, width) if ui_line else [])]
    lines = legend(width)
    labels = {"blocked": "stopped at a permission or question prompt", "gone": "pane is missing"}
    if alerts or stalled:
        lines += ["", "■ Needs attention"]
        for s, who, what in alerts:
            text = f"Waiting for user decision: {what}" if who == "user" else f"{who}: {labels.get(what, what)}"
            lines.append(f"  [{s}] {text}")
        lines += [f"  [{s}] Stalled: all members idle for {STALL_SECONDS // 60}+ minutes" for s in sorted(stalled)]
    if not rows:
        lines += ["", "No active squads"]
    for state, members in rows:
        goals = state["goals"]
        done = sum(1 for g in goals if g["done"])
        status = SQUAD_ICONS.get(state["status"], state["status"])
        lines.append("")
        lines.append(f"[{state['squad']}] {status} GOAL {done}/{len(goals)} {state['mission']}")
        lines.append(f"      {state['updated']}")
        if state["note"]:
            lines.append(f"      {state['note']}")
        lines += wrap(
            [f"{MEMBER_ICONS.get(st, st)} {n.removeprefix(state['squad'] + '-')}" for n, st in members.items()],
            width,
            indent=indent_for(9, width),
        )
    lines += issues
    return "\n".join(top + [clip(l, width) for l in lines])


def sender_name(root):
    """This pane's member name, taken from its honjin label."""
    pane_id = os.environ.get("HERDR_PANE_ID")
    if not pane_id:
        raise Fail("run this inside a herdr pane (HERDR_PANE_ID is required)")
    pane = herdr("pane", "get", pane_id)["pane"]
    label = pane.get("label") or ""
    prefix = f"{honjin_name(root)}:"
    if not label.startswith(prefix):
        raise Fail(f"this pane is not labeled as a honjin-go member ({label or 'no label'})")
    return label[len(prefix):]


# ---------- message queue ----------


def queue_dir(root):
    return data_dir(root) / "pmo" / "queue"


def queue_failed_dir(root):
    return queue_dir(root) / "failed"


def validate_queue_id(msg_id):
    if not isinstance(msg_id, str) or not QUEUE_ID_RE.fullmatch(msg_id):
        raise Fail(f"invalid queue id: {msg_id!r}")
    return msg_id


def queue_item_path(root, msg_id, *, failed=False):
    validate_queue_id(msg_id)
    base = queue_failed_dir(root) if failed else queue_dir(root)
    return base / f"{msg_id}.json"


def new_queue_id(now_ts=None):
    global _QUEUE_SEQ
    _QUEUE_SEQ += 1
    ts = time.time() if now_ts is None else now_ts
    return f"{int(ts * 1_000_000):016d}-{os.getpid()}-{_QUEUE_SEQ:04d}-{os.urandom(3).hex()}"


def _atomic_write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{os.urandom(3).hex()}")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def queue_lock(root):
    """Serialize queue file updates across hj processes."""
    with _file_lock(hashed_lock_path(root, "queue", "main")):
        yield


def queue_worker_lock_path(root):
    return hashed_lock_path(root, "queue-worker", "main")


def _iter_queue_files(directory):
    if not directory.is_dir():
        return []
    return sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix == ".json" and not p.name.startswith(".") and QUEUE_ID_RE.fullmatch(p.stem)
    )


def _load_queue_items(directory):
    items = []
    for path in _iter_queue_files(directory):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        msg_id = data.get("id")
        if not isinstance(msg_id, str) or not QUEUE_ID_RE.fullmatch(msg_id):
            continue
        items.append(data)
    items.sort(key=lambda item: (item.get("created_at", 0), item.get("id", "")))
    return items


def has_pending_queue(root, to=None):
    if to is None:
        return bool(_iter_queue_files(queue_dir(root)))
    return any(item.get("to") == to for item in _load_queue_items(queue_dir(root)))


def enqueue_message(root, to, body, sender=None, *, reason="queued", timeout=None, now_fn=None):
    ts = (now_fn or time.time)()
    ttl = QUEUE_TTL_SECONDS if timeout is None else timeout
    msg_id = new_queue_id(ts)
    item = {
        "id": msg_id,
        "to": to,
        "sender": sender,
        "body": body,
        "created_at": ts,
        "expires_at": ts + ttl,
        "attempts": 0,
        "last_reason": reason,
        "last_attempt_at": None,
    }
    _atomic_write_json(queue_item_path(root, msg_id), item)
    return item


def _move_queue_item_to_failed(root, item, reason, now_ts):
    failed_item = dict(item, last_reason=reason, failed_at=now_ts)
    _atomic_write_json(queue_item_path(root, item["id"], failed=True), failed_item)
    queue_item_path(root, item["id"]).unlink(missing_ok=True)


def _is_agent_blocked(proc):
    return "agent_blocked" in f"{proc.stderr or ''}\n{proc.stdout or ''}".lower()


def read_pane_visible_hash(pane_id):
    p = run(["herdr", "pane", "read", pane_id, "--source", "visible"], check=False)
    if p.returncode != 0:
        return None
    raw = p.stdout
    stripped = raw.strip()
    if stripped.startswith("{"):
        with contextlib.suppress(ValueError, TypeError):
            data = json.loads(stripped)
            res = data.get("result") if isinstance(data, dict) else None
            if isinstance(res, dict):
                for key in ("text", "content", "output", "screen"):
                    if isinstance(res.get(key), str):
                        raw = res[key]
                        break
            elif isinstance(res, str):
                raw = res
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()


def start_queue_drainer(root):
    """Spawn a single detached queue drainer unless one already holds the worker lock."""
    try:
        with _file_lock(queue_worker_lock_path(root), blocking=False):
            pass
    except Fail:
        return False
    env = os.environ.copy()
    env["HJ_ROOT"] = str(root)
    subprocess.Popen(
        [sys.executable, str(SCRIPT), "queue", "drain", "--daemon"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
        env=env,
    )
    return True


def _save_deferred_item(root, item, reason, now_ts):
    item["last_reason"] = reason
    item["last_attempt_at"] = now_ts
    _atomic_write_json(queue_item_path(root, item["id"]), item)


def drain_queue_once(
    root, *, pane_list=None, screen_state=None, quiet_seconds=QUEUE_QUIET_SECONDS, now_fn=None
):
    """Attempt one recipient-scoped FIFO pass over pending queued messages."""
    now_fn = now_fn or time.time
    if screen_state is None:
        screen_state = {}
    with queue_lock(root):
        items = _load_queue_items(queue_dir(root))
        if not items:
            return {"delivered": 0, "deferred": 0, "failed": 0, "pending": 0}
        if pane_list is None:
            pane_list = panes()
        honjin = honjin_name(root)
        delivered = deferred = failed = 0
        seen_recipients = set()
        for item in items:
            to = item.get("to", "")
            if to in seen_recipients:
                continue
            seen_recipients.add(to)
            now_ts = now_fn()
            if now_ts >= item.get("expires_at", 0):
                _move_queue_item_to_failed(root, item, "timeout", now_ts)
                failed += 1
                continue
            label = member_label(honjin, to)
            if not label:
                _move_queue_item_to_failed(root, item, "pane_gone", now_ts)
                failed += 1
                continue
            try:
                pane = labeled(label, root, pane_list)
            except Fail as e:
                _save_deferred_item(root, item, str(e), now_ts)
                deferred += 1
                continue
            if pane is None:
                _move_queue_item_to_failed(root, item, "pane_gone", now_ts)
                failed += 1
                continue
            if pane.get("agent_status") == "blocked":
                _save_deferred_item(root, item, "blocked", now_ts)
                deferred += 1
                continue
            pane_id = pane["pane_id"]
            if pane.get("focused"):
                digest = read_pane_visible_hash(pane_id)
                if digest is None:
                    screen_state.pop(pane_id, None)
                    _save_deferred_item(root, item, "focused", now_ts)
                    deferred += 1
                    continue
                prev = screen_state.get(pane_id)
                if prev is None:
                    screen_state[pane_id] = (digest, now_ts)
                    if quiet_seconds > 0:
                        _save_deferred_item(root, item, "focused", now_ts)
                        deferred += 1
                        continue
                else:
                    prev_digest, stable_since = prev
                    if digest != prev_digest:
                        screen_state[pane_id] = (digest, now_ts)
                        _save_deferred_item(root, item, "typing", now_ts)
                        deferred += 1
                        continue
                    if now_ts - stable_since < quiet_seconds:
                        _save_deferred_item(root, item, "focused", now_ts)
                        deferred += 1
                        continue
            else:
                screen_state.pop(pane_id, None)

            sender = item.get("sender")
            text = f"from: {sender}\n{item.get('body', '')}" if sender else item.get("body", "")
            p = run(["herdr", "agent", "prompt", pane_id, text], check=False)
            if p.returncode == 0:
                queue_item_path(root, item["id"]).unlink(missing_ok=True)
                screen_state.pop(pane_id, None)
                delivered += 1
            else:
                item["attempts"] = item.get("attempts", 0) + 1
                reason = "agent_blocked" if _is_agent_blocked(p) else ((p.stderr or p.stdout).strip() or f"exit {p.returncode}")
                _save_deferred_item(root, item, reason, now_ts)
                deferred += 1
        return {
            "delivered": delivered,
            "deferred": deferred,
            "failed": failed,
            "pending": len(_iter_queue_files(queue_dir(root))),
        }


def drain_queue_daemon(
    root, *, interval=QUEUE_POLL_INTERVAL, quiet_seconds=QUEUE_QUIET_SECONDS, now_fn=None, sleep_fn=None
):
    """Run the single-instance drainer loop until the pending queue is empty."""
    sleep_fn = sleep_fn or time.sleep
    try:
        with _file_lock(queue_worker_lock_path(root), blocking=False):
            screen_state = {}
            while True:
                result = drain_queue_once(
                    root, screen_state=screen_state, quiet_seconds=quiet_seconds, now_fn=now_fn
                )
                if result["pending"] == 0:
                    break
                sleep_fn(interval)
            return True
    except Fail:
        return False


def send_message(root, to, body, sender=None, *, no_queue=False, timeout=None):
    """Deliver a message to a member's pane with `herdr agent prompt`, queueing when blocked or focused."""
    honjin = honjin_name(root)
    label = member_label(honjin, to)
    if not label:
        raise Fail(f"{to!r} is not a member role")
    pane = labeled(label, root)
    if not pane:
        raise Fail(f"there is no {to} pane ({label}) in this project")
    if timeout is not None and timeout <= 0:
        raise Fail("--timeout must be positive")
    text = f"from: {sender}\n{body}" if sender else body
    if no_queue:
        p = run(["herdr", "agent", "prompt", pane["pane_id"], text], check=False)
        if p.returncode != 0:
            detail = (p.stderr or p.stdout).strip()
            raise Fail(f"could not send to {to} ({pane['pane_id']}): {detail or f'exit {p.returncode}'}")
        return {"status": "sent", "to": to}

    with queue_lock(root):
        if has_pending_queue(root, to):
            reason = "queued_ahead"
        elif pane.get("agent_status") == "blocked":
            reason = "blocked"
        elif pane.get("focused"):
            reason = "focused"
        else:
            reason = None

        if reason is not None:
            item = enqueue_message(root, to, body, sender, reason=reason, timeout=timeout)
            queued_result = {"status": "queued", "to": to, "id": item["id"], "reason": reason}
        else:
            p = run(["herdr", "agent", "prompt", pane["pane_id"], text], check=False)
            if p.returncode == 0:
                return {"status": "sent", "to": to}
            if _is_agent_blocked(p):
                item = enqueue_message(root, to, body, sender, reason="agent_blocked", timeout=timeout)
                queued_result = {"status": "queued", "to": to, "id": item["id"], "reason": "agent_blocked"}
            else:
                detail = (p.stderr or p.stdout).strip()
                raise Fail(f"could not send to {to} ({pane['pane_id']}): {detail or f'exit {p.returncode}'}")

    start_queue_drainer(root)
    return queued_result


def cmd_send(args):
    root = project_root()
    if args.body_file:
        try:
            body = Path(args.body_file).read_text()
        except OSError as e:
            raise Fail(f"cannot read {args.body_file}: {e}")
    elif args.body is None or args.body == "-":
        body = sys.stdin.read()
    else:
        body = args.body
    if not body.strip():
        raise Fail("the message body is empty")
    sender = sender_name(root)
    result = send_message(root, args.to, body, sender, no_queue=args.no_queue, timeout=args.timeout)
    if result["status"] == "sent":
        print(f"sent to {args.to}")
    else:
        print(f"queued for {args.to} (id={result['id']}, reason={result['reason']})")


def cmd_queue_list(args):
    root = project_root()
    with queue_lock(root):
        pending = _load_queue_items(queue_dir(root))
        failed = _load_queue_items(queue_failed_dir(root))
    if args.json:
        print(json.dumps({"pending": pending, "failed": failed}, ensure_ascii=False, indent=2))
        return
    if not pending and not failed:
        print("queue is empty")
        return
    for kind, items in (("pending", pending), ("failed", failed)):
        for item in items:
            print(
                f"{kind} {item['id']} to={item.get('to', '-')} "
                f"from={item.get('sender') or '-'} reason={item.get('last_reason') or '-'}"
            )


def cmd_queue_flush(args):
    require_herdr()
    root = project_root()
    r = drain_queue_once(root)
    print(
        f"flushed: delivered={r['delivered']} deferred={r['deferred']} "
        f"failed={r['failed']} pending={r['pending']}"
    )


def cmd_queue_cancel(args):
    root = project_root()
    msg_id = validate_queue_id(args.id)
    with queue_lock(root):
        path = queue_item_path(root, msg_id, failed=args.failed)
        if not path.is_file():
            scope = "failed queue" if args.failed else "queue"
            raise Fail(f"message {msg_id} was not found in {scope}")
        path.unlink()
    prefix = "canceled failed" if args.failed else "canceled"
    print(f"{prefix} {msg_id}")


def cmd_queue_drain(args):
    require_herdr()
    if args.interval <= 0:
        raise Fail("--interval must be positive")
    if args.quiet_seconds < 0:
        raise Fail("--quiet-seconds must be non-negative")
    root = project_root()
    if args.daemon:
        drain_queue_daemon(root, interval=args.interval, quiet_seconds=args.quiet_seconds)
        return
    r = drain_queue_once(root, quiet_seconds=args.quiet_seconds)
    print(
        f"drained: delivered={r['delivered']} deferred={r['deferred']} "
        f"failed={r['failed']} pending={r['pending']}"
    )


def notify(root, squad, text):
    """Tell the user and prompt pm / the lead; an idle agent only reacts to a message."""
    run(["herdr", "notification", "show", f"honjin-go [{squad}]", "--body", text,
         "--sound", "request"], check=False)
    honjin = honjin_name(root)
    body = f"[auto-monitor] honjin-go [{squad}] {text}\nOnly the user answers permission prompts and questions. Do not approve on their behalf."
    recipients = ["pm"]
    if re.fullmatch(r"[a-z]{3}", squad) and squad != "pmo" and not text.startswith(f"{squad}-lead"):
        recipients.append(f"{squad}-lead")
    sender = "pmo" if labeled(role_label(honjin, "pmo"), root) else "pm"
    for to in recipients:
        if to == sender:
            continue
        try:
            send_message(root, to, body, sender)
        except Fail as e:
            print(f"warning: {e}", file=sys.stderr)


def load_ui():
    """scripts/ui.py, loaded only by the commands that use it: a broken ui.py never stops the others."""
    spec = importlib.util.spec_from_file_location("hj_report_ui", SCRIPT.parent / "ui.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def start_report_ui(root):
    """(screen line, url) of the Report UI started for the dashboard; on failure the line says why."""
    try:
        server = load_ui().start(root)
    except Exception as e:  # the dashboard keeps running without it
        return f"Report UI: not started ({one_line(str(e)) or type(e).__name__})", None
    hint = "  (press o to open)" if sys.stdin.isatty() else ""
    return f"Report UI: {server.url}{hint}", server.url


@contextlib.contextmanager
def key_input(enabled):
    """Yield stdin's descriptor in cbreak mode (None when not a TTY); the terminal is restored on every exit."""
    if not enabled or not sys.stdin.isatty():
        yield None
        return
    import termios
    import tty

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)

    def leave(signum, frame):
        raise SystemExit(128 + signum)

    previous = {sig: signal.signal(sig, leave) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        tty.setcbreak(fd)
        yield fd
    finally:
        with contextlib.suppress(termios.error, OSError):
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def pause(seconds, fd, url):
    """Sleep until the next refresh; `o` opens the Report UI meanwhile without shortening the wait."""
    end = time.monotonic() + seconds
    while fd is not None and (left := end - time.monotonic()) > 0:
        if not select.select([fd], [], [], left)[0]:
            continue
        typed = os.read(fd, 64)
        if not typed:
            break
        if url and set(typed) <= set(b"oO"):  # o itself, not part of an escape sequence such as ESC O A
            try:
                load_ui().open_browser(url)
                print(f"opening {url} in the browser", flush=True)
            except Exception as e:
                print(f"cannot open the browser: {one_line(str(e))}", flush=True)
    time.sleep(max(0.0, end - time.monotonic()))


def cmd_dashboard(args):
    require_herdr()
    root = project_root()
    ui_line, url = start_report_ui(root) if args.watch and not args.no_ui else ("", None)
    with key_input(url is not None) as keys:
        watch_dashboard(args, root, ui_line, keys, url)


def watch_dashboard(args, root, ui_line, keys, url):
    idle_since, sent = {}, set()
    queue_screen_state = {}
    while True:
        try:
            pane_list = panes()
            if has_pending_queue(root):
                with contextlib.suppress(Fail, OSError):
                    res = drain_queue_once(root, pane_list=pane_list, screen_state=queue_screen_state)
                    if res["pending"] > 0:
                        start_queue_drainer(root)
            rows, alerts = snapshot(root, pane_list=pane_list)
            t = time.monotonic()
            stalled = set()
            for state, members in rows:
                s = state["squad"]
                quiet = (
                    state["status"] in ("planning", "working", "review")
                    and not state["waiting_on_user"]
                    and members
                    and all(st in ("idle", "done") for st in members.values())
                )
                if not quiet:
                    idle_since.pop(s, None)
                elif t - idle_since.setdefault(s, t) >= STALL_SECONDS:
                    stalled.add(s)
            width = os.get_terminal_size().columns if sys.stdout.isatty() else 100
            screen = render(rows, alerts, stalled, width, issue_section(root), ui_line)
            if not args.watch:
                print(screen)
                return
            print("\033[H\033[2J" + screen, flush=True)
            current = {(s, f"{who}: {what}") for s, who, what in alerts if who != "user"}
            current |= {(s, "Stalled. Please check the status") for s in stalled}
            for s, text in sorted(current - sent):
                notify(root, s, text)
            sent = current
        except (Fail, json.JSONDecodeError) as e:
            if not args.watch:
                raise
            print(*filter(None, (ui_line, f"dashboard error: {e}")), sep="\n", flush=True)
        pause(args.interval, keys, url)


# ---------- report UI ----------


def cmd_ui(args):
    try:
        ui = load_ui()
    except Exception as e:
        raise Fail(f"cannot load ui.py: {e}")
    try:
        ui.serve_forever(project_root(), args.port)
    except ui.UIError as e:
        raise Fail(str(e))


def artifact_ui():
    try:
        return load_ui()
    except Exception as e:
        raise Fail(f"cannot load ui.py: {e}")


def cmd_artifact_add(args):
    root = project_root()
    if args.squad:
        check_squad_name(args.squad)
        if not squad_path(root, args.squad).exists():
            raise Fail(f"squad {args.squad} does not exist")
    ui = artifact_ui()
    try:
        item = ui.add_artifact(root, args.path, args.title, args.squad)
    except ui.UIError as e:
        raise Fail(str(e))
    print(f"artifact={item['id']} path={item['path']}")


def cmd_artifact_list(args):
    root = project_root()
    ui = artifact_ui()
    try:
        items = ui.load_artifacts(root)["artifacts"]
    except ui.UIError as e:
        raise Fail(str(e))
    if not items:
        print("no artifacts")
    for a in items:
        squad = f" [{a.get('squad')}]" if a.get("squad") else ""
        missing = "" if os.path.exists(a["path"]) else "  (missing)"
        print(f"{a['id']} {a.get('title', '')}{squad}  {a['path']}{missing}")


def cmd_artifact_remove(args):
    ui = artifact_ui()
    try:
        item = ui.remove_artifact(project_root(), args.number)
    except ui.UIError as e:
        raise Fail(str(e))
    print(f"removed artifact {item['id']} (the files are not touched)")


def main():
    parser = argparse.ArgumentParser(prog="hj.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, func, help_text):
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.set_defaults(func=func)
        return p

    type_help = f"{', '.join(TYPES)} or another kind listed by `herdr agent` (default: the caller's CLI)"

    def launch_options(p):
        p.add_argument("--type", help=type_help)
        p.add_argument(
            "--model",
            help="model ID for the launched CLI (ignored for OpenCode; it uses its default model)",
        )

    p = add("init", cmd_init, "pm: prepare the project")
    p.add_argument("--type", help=type_help)
    p = add("pmo", cmd_pmo, "pm: place pmo and the dashboard")
    launch_options(p)
    p.add_argument("--task-file")
    p = add("squad-create", cmd_squad_create, "pm: create a squad (herdr workspace and lead)")
    p.add_argument("squad")
    p.add_argument("--mission", required=True, help="mission name")
    p.add_argument("--goal", action="append", required=True, help="goal, with how to verify it; repeatable")
    p.add_argument("--task-file", required=True)
    p.add_argument(
        "--base",
        help="start point of the squad branch (default: current upstream, else local branch or HEAD when detached)",
    )
    p.add_argument(
        "--branch",
        help="name of the squad branch, pushed and used for the PR (default: hj/<squad>/main). "
             "Refused: invalid names, hj and hj/... (reserved), the default branch, names that exist "
             "or clash with a local or remote-tracking branch, a leftover <squad>/main worktree, "
             "and use with --no-worktree",
    )
    p.add_argument("--no-worktree", action="store_true", help="mission that changes no code (not with --branch)")
    launch_options(p)
    p = add("worker", cmd_worker, "lead: start a worker")
    p.add_argument("squad")
    p.add_argument("role")
    p.add_argument("--task-file", required=True)
    p.add_argument(
        "--worktree", action="store_true",
        help="own worktree for a worker that changes code; its branch hj/<squad>/<role> is local-only "
             f"(pushRemote is set to {LOCAL_ONLY_REMOTE!r}, so a bare `git push` fails)",
    )
    launch_options(p)
    p = add("release", cmd_release, "lead: stop a worker whose role is finished")
    p.add_argument("squad")
    p.add_argument("role")
    p.add_argument("--force", action="store_true")
    p = add("close", cmd_close, "pm: close a squad")
    p.add_argument("squad")
    p.add_argument("--force", action="store_true", help="close even if unfinished or uncommitted")
    p = add("state", cmd_state, "show or update the squad state")
    p.add_argument("squad")
    p.add_argument("--status", choices=[s for s in SQUAD_STATES if s != "closed"])
    p.add_argument("--goal-add", action="append")
    p.add_argument("--goal-done", type=int, action="append")
    p.add_argument("--goal-undone", type=int, action="append")
    p.add_argument("--note", help="current situation (one line)")
    p.add_argument("--waiting-user", help="what you are asking the user; empty string once resolved")
    p.add_argument("--report", help="path of the report")
    p = add("report-path", cmd_report_path, "decide where to save the report")
    p.add_argument("squad")
    p.add_argument("title")
    p = add("send", cmd_send, "send a message to a member through herdr")
    p.add_argument("to", help="pm, pmo, <squad>-lead or <squad>-wk-<role>")
    p.add_argument("--body", help="message body; use - to read standard input (recommended)")
    p.add_argument("--body-file", help="read the message body from a file")
    p.add_argument("--no-queue", action="store_true", help="bypass the queue and send directly")
    p.add_argument("--timeout", type=float, help="queue TTL in seconds (default: 1800)")
    help_text = "inspect or drain the message delivery queue"
    p = sub.add_parser("queue", help=help_text, description=help_text)
    queue_sub = p.add_subparsers(dest="action", required=True)
    p = queue_sub.add_parser("list", help="list pending and failed queued messages")
    p.set_defaults(func=cmd_queue_list)
    p.add_argument("--json", action="store_true")
    p = queue_sub.add_parser("flush", help="attempt immediate delivery of pending queued messages")
    p.set_defaults(func=cmd_queue_flush)
    p = queue_sub.add_parser("cancel", help="remove a message from the queue")
    p.set_defaults(func=cmd_queue_cancel)
    p.add_argument("id")
    p.add_argument("--failed", action="store_true", help="cancel a message in failed/")
    p = queue_sub.add_parser("drain", help="drain pending queued messages")
    p.set_defaults(func=cmd_queue_drain)
    drain_mode = p.add_mutually_exclusive_group()
    drain_mode.add_argument("--daemon", action="store_true", help="run until the queue is empty")
    drain_mode.add_argument("--once", action="store_true", help="run a single drain pass (default)")
    p.add_argument("--interval", type=float, default=QUEUE_POLL_INTERVAL, help="poll interval in seconds")
    p.add_argument("--quiet-seconds", type=float, default=QUEUE_QUIET_SECONDS, help="required quiet screen time for focused panes")
    p = add("dashboard", cmd_dashboard, "show progress and items that need attention")
    p.add_argument("--watch", action="store_true")
    p.add_argument("--interval", type=float, default=10)
    p.add_argument("--no-ui", action="store_true", help="with --watch: do not start the Report UI")
    p = add("reconcile", cmd_reconcile, "check active squad/member liveness and show resume candidates (no auto-restart)")
    p.add_argument("squad", nargs="?")
    p = add("doctor", cmd_doctor, "alias of reconcile")
    p.add_argument("squad", nargs="?")
    p = add("resume", cmd_resume, "explicitly restart dead members from saved task/prompt (no auto-restart)")
    p.add_argument("squad")
    p.add_argument("--member", help="resume only this member")
    p.add_argument("--all", action="store_true", help="resume all dead active members (default when --member is omitted)")
    p.add_argument("--recreate-workspace", action="store_true", help="recreate missing herdr workspace/workdir when safe")
    p.add_argument(
        "--retry-prompt", action="store_true",
        help="explicitly resend an ambiguously delivered boot prompt (may duplicate it; requires --member and --yes)",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="show resume plan without starting members (default when --yes is omitted)")
    mode.add_argument("--yes", action="store_true", help="actually start members; without this, show dry-run plan only")
    p = add("ui", cmd_ui, "serve the Report UI (read-only pages of .honjin/) until Ctrl+C")
    p.add_argument("--port", type=int, help="only this port; default: fixed per project, next free if busy")
    help_text = "pm: register files or folders for the user to view in the Report UI"
    p = sub.add_parser("artifact", help=help_text, description=help_text)
    artifact_sub = p.add_subparsers(dest="action", required=True)
    p = artifact_sub.add_parser("add", help="register a file or folder (nothing is copied)")
    p.set_defaults(func=cmd_artifact_add)
    p.add_argument("path")
    p.add_argument("--title", required=True)
    p.add_argument("--squad", default="", help="squad name")
    p = artifact_sub.add_parser("list", help="show the registered artifacts")
    p.set_defaults(func=cmd_artifact_list)
    p = artifact_sub.add_parser("remove", help="unregister (the files are not touched)")
    p.set_defaults(func=cmd_artifact_remove)
    p.add_argument("number", type=int)
    help_text = "pmo: manage issues outside the missions"
    p = sub.add_parser("issue", help=help_text, description=help_text)
    issue_sub = p.add_subparsers(dest="action", required=True)

    def issue(name, func, help_text):
        p = issue_sub.add_parser(name, help=help_text, description=help_text)
        p.set_defaults(func=func)
        return p

    p = issue("add", cmd_issue_add, "record an issue")
    p.add_argument("--title", required=True)
    p.add_argument("--detail", default="")
    p.add_argument("--from", dest="source", default="", help="squad name, pm, or user")
    p = issue("list", cmd_issue_list, "show unresolved issues")
    p.add_argument("--all", action="store_true", help="also show closed issues")
    p.add_argument("--json", action="store_true")
    p = issue("close", cmd_issue_close, "mark as resolved or dropped")
    p.add_argument("number", type=int)
    p.add_argument("--reason", choices=CLOSE_REASONS, required=True)
    p.add_argument("--note", default="")
    p = issue("github", cmd_issue_github, "register as a GitHub issue (preview only without --yes)")
    p.add_argument("number", type=int)
    p.add_argument("--repo", help="owner/name; default: the repository of root")
    p.add_argument("--yes", action="store_true", help="post it; needs the user's approval")

    args = parser.parse_args()
    try:
        args.func(args)
    except Fail as e:
        print(f"hj: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
