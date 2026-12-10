"""Agent type selection, herdr messaging, squad lifecycle, and Report UI in hj.py/ui.py. Runs without herdr."""

import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills/honjin-go/scripts"
SCRIPT = SCRIPTS_DIR / "hj.py"
UI_SCRIPT = SCRIPTS_DIR / "ui.py"

spec = importlib.util.spec_from_file_location("hj", SCRIPT)
hj = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hj)
spawn_impl = hj.spawn

ui_spec = importlib.util.spec_from_file_location("ui", UI_SCRIPT)
ui = importlib.util.module_from_spec(ui_spec)
ui_spec.loader.exec_module(ui)


def processes(*comms):
    """A fake `ps`: comms[0] is this process, each following one its parent."""
    chain = iter(comms)

    def run(cmd, **kwargs):
        comm = next(chain, None)
        out = f"100 {comm}\n" if comm else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    return run


class CallerType(unittest.TestCase):
    def detect(self, env, *comms):
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(hj, "run", processes(*comms)):
            return hj.caller_type()

    def test_environment_marker(self):
        self.assertEqual(self.detect({"OPENCODE": "1"}), "opencode")
        self.assertEqual(self.detect({"CLAUDECODE": "1"}), "claude-code")
        self.assertEqual(self.detect({"CLAUDE_CODE_SESSION_ID": "x"}), "claude-code")
        self.assertEqual(self.detect({"ANTIGRAVITY_SOURCE_METADATA": "x"}), "antigravity")

    def test_parent_process(self):
        for comm, expected in (("opencode", "opencode"), ("claude", "claude-code"), ("agy", "antigravity")):
            self.assertEqual(self.detect({}, "python3", "bash", comm), expected)

    def test_nearest_parent_decides_between_inherited_markers(self):
        env = {"OPENCODE": "1", "CLAUDECODE": "1"}
        self.assertEqual(self.detect(env, "python3", "bash", "opencode", "bash", "claude"), "opencode")
        self.assertEqual(self.detect(env, "python3", "bash", "claude", "bash", "opencode"), "claude-code")

    def test_several_markers_without_a_known_parent(self):
        env = {"ANTIGRAVITY_SOURCE_METADATA": "x", "CLAUDECODE": "1"}
        self.assertEqual(self.detect(env, "python3"), "antigravity")

    def test_hj_agent_type_overrides_detection(self):
        self.assertEqual(self.detect({"HJ_AGENT_TYPE": "antigravity", "OPENCODE": "1"}), "antigravity")

    def test_unknown_caller(self):
        self.assertEqual(self.detect({}, "python3", "bash"), "claude-code")


class Launch(unittest.TestCase):
    """hj commands with herdr faked."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = self.root / "task.md"
        self.task.write_text("do it\n")
        self.spawned = []
        self.commands = []
        self.created_panes = {}
        patches = [
            mock.patch.dict(os.environ, {"OPENCODE": "1", "HERDR_PANE_ID": "p0"}, clear=True),
            mock.patch.object(hj, "project_root", return_value=self.root),
            mock.patch.object(hj, "require_all"),
            mock.patch.object(hj, "require_herdr"),
            mock.patch.object(hj, "is_git", return_value=False),
            mock.patch.object(hj, "herdr", side_effect=self.fake_herdr),
            mock.patch.object(hj, "run", side_effect=self.fake_run),
            mock.patch.object(hj, "spawn", side_effect=self.fake_spawn),
            mock.patch.object(hj, "labeled", side_effect=self.fake_labeled),
            mock.patch.object(hj, "pm_pane", return_value={"pane_id": "p0"}),
            mock.patch.object(hj, "worker_anchor", return_value=("p1", "v")),
            mock.patch.object(hj, "equalize_columns"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def fake_run(self, cmd, **kwargs):
        self.commands.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_spawn(self, root, name, agent_type, *args, **kwargs):
        self.spawned.append((name, agent_type))
        label = f"{hj.honjin_name(root)}:{name}"
        self.created_panes[label] = {
            "pane_id": f"spawned-{name}", "cwd": str(self.root), "label": label,
        }

    def fake_labeled(self, label, root=None, pane_list=None):
        return self.created_panes.get(label)

    def fake_herdr(self, *args):
        if args[:2] == ("pane", "get"):
            label = next((name for name, pane in self.created_panes.items()
                          if pane["pane_id"] == args[2]), "")
            return {"pane": {
                "pane_id": args[2], "cwd": str(self.root), "label": label,
            }}
        if args[:2] == ("workspace", "create"):
            return {"workspace": {"workspace_id": "w1"}, "root_pane": {"pane_id": "p1"}}
        if args[:2] == ("pane", "split"):
            return {"pane": {"pane_id": "dashboard", "cwd": str(self.root)}}
        if args[:2] == ("pane", "rename"):
            self.created_panes[args[3]] = {
                "pane_id": args[2], "cwd": str(self.root), "label": args[3],
            }
        return {}

    def hj(self, *argv):
        with mock.patch.object(sys, "argv", ["hj.py", *argv]), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            hj.main()

    def check_squad_and_worker(self, expected, *options):
        self.hj("squad-create", "abc", "--mission", "m", "--goal", "g", "--task-file", str(self.task), *options)
        self.hj("worker", "abc", "impl", "--task-file", str(self.task), *options)
        self.assertEqual(self.spawned, [("abc-lead", expected), ("abc-wk-impl", expected)])
        state = hj.load_squad(self.root, "abc")
        self.assertEqual(state["squad"], "abc")
        members = state["members"]
        self.assertEqual({n: m["type"] for n, m in members.items()}, dict(self.spawned))


class LaunchedType(Launch):
    """Under an OpenCode parent, what is spawned or joined is what is recorded."""

    def test_default_is_opencode(self):
        self.check_squad_and_worker("opencode")

    def test_explicit_type_wins(self):
        for agent_type in ("claude-code", "antigravity"):
            with self.subTest(agent_type):
                self.setUp()
                self.check_squad_and_worker(agent_type, "--type", agent_type)

    def test_explicit_opencode_under_another_parent(self):
        os.environ.pop("OPENCODE")
        os.environ["CLAUDECODE"] = "1"
        self.check_squad_and_worker("opencode", "--type", "opencode")

    def test_explicit_type_wins_over_hj_agent_type(self):
        os.environ["HJ_AGENT_TYPE"] = "antigravity"
        self.check_squad_and_worker("claude-code", "--type", "claude-code")

    def test_init_and_pmo(self):
        for options, expected in (((), "opencode"), (("--type", "claude-code"), "claude-code")):
            with self.subTest(expected):
                self.commands.clear()
                self.spawned.clear()
                self.created_panes.clear()
                self.hj("init", *options)
                self.assertIn(f"{hj.honjin_name(self.root)}:pm", self.created_panes)
                self.assertTrue((self.root / ".honjin" / "pmo" / "squads").is_dir())
                self.hj("pmo", *options)
                self.assertEqual(self.spawned, [("pmo", expected)])


class RoleClaims(Launch):
    def test_squad_create_refuses_an_existing_lead_pane(self):
        label = f"{hj.honjin_name(self.root)}:abc-lead"
        self.created_panes[label] = {"pane_id": "old-lead", "cwd": str(self.root), "label": label}
        with self.assertRaises(SystemExit):
            self.hj("squad-create", "abc", "--mission", "m", "--goal", "g", "--task-file", str(self.task))
        self.assertEqual(self.spawned, [])
        self.assertFalse(hj.squad_path(self.root, "abc").exists())

    def test_worker_refuses_an_existing_role_pane(self):
        self.hj("squad-create", "abc", "--mission", "m", "--goal", "g", "--task-file", str(self.task))
        label = f"{hj.honjin_name(self.root)}:abc-wk-impl"
        self.created_panes[label] = {"pane_id": "old-worker", "cwd": str(self.root), "label": label}
        with self.assertRaises(SystemExit):
            self.hj("worker", "abc", "impl", "--task-file", str(self.task))
        self.assertEqual(self.spawned, [("abc-lead", "opencode")])


class SquadCreateBase(unittest.TestCase):
    """Verify squad branch start points against real temporary Git repositories."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.container = Path(tmp.name)
        self.root = self.container / "project"
        self.root.mkdir()
        self.task = self.container / "task.md"
        self.task.write_text("do it\n")
        self.worktrees = self.container / "worktrees"
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Test User")
        self.git("config", "user.email", "test@example.com")
        (self.root / "file").write_text("initial\n")
        self.git("add", "file")
        self.git("commit", "-m", "initial")
        self.local = self.git("rev-parse", "HEAD")
        (self.root / "file").write_text("upstream\n")
        self.git("commit", "-am", "upstream")
        self.upstream = self.git("rev-parse", "HEAD")
        (self.root / "file").write_text("custom base\n")
        self.git("commit", "-am", "custom base")
        self.custom = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.upstream)
        self.git("update-ref", "refs/heads/main", self.local)
        self.git("config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        self.git("config", "branch.main.remote", "origin")
        self.git("config", "branch.main.merge", "refs/heads/main")

    def git(self, *args):
        result = subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        )
        return result.stdout.strip()

    def create_squad(self, *options):
        labels = [None, {"pane_id": "lead"}]

        def fake_herdr(*args):
            if args[:2] == ("workspace", "create"):
                return {"workspace": {"workspace_id": "w1"}, "root_pane": {"pane_id": "lead"}}
            return {}

        argv = [
            "hj.py", "squad-create", "abc", "--mission", "mission", "--goal", "goal",
            "--task-file", str(self.task), *options,
        ]
        with mock.patch.object(hj, "project_root", return_value=self.root), \
                mock.patch.object(hj, "require_herdr"), \
                mock.patch.object(hj, "herdr", side_effect=fake_herdr), \
                mock.patch.object(hj, "spawn", return_value="lead"), \
                mock.patch.object(hj, "labeled", side_effect=labels), \
                mock.patch.object(hj, "WT_HOME", self.worktrees), \
                mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            hj.main()
        return self.git("rev-parse", "refs/heads/hj/abc/main")

    def test_default_uses_upstream_even_when_it_differs_from_local_head(self):
        self.assertNotEqual(self.upstream, self.local)
        self.assertEqual(self.create_squad(), self.upstream)

    def test_default_without_upstream_uses_current_local_branch(self):
        self.git("config", "--unset", "branch.main.remote")
        self.git("config", "--unset", "branch.main.merge")
        self.assertEqual(self.create_squad(), self.local)

    def test_explicit_base_takes_precedence_over_upstream(self):
        self.assertEqual(self.create_squad("--base", self.custom), self.custom)

    def test_detached_head_uses_head(self):
        self.git("checkout", "--detach", self.local)
        self.assertEqual(self.create_squad(), self.local)


class SquadBranchName(SquadCreateBase):
    """squad-create --branch and local-only worker branches against real temporary Git repositories."""

    def setUp(self):
        super().setUp()
        self.workspaces = []
        self.closed_workspaces = []
        self.spawned = []
        self.fail_on = None

    def fake_herdr(self, *args):
        if args[:2] == ("workspace", "create"):
            if self.fail_on == "workspace":
                raise hj.Fail("herdr down")
            self.workspaces.append(args)
            return {"workspace": {"workspace_id": "w1"}, "root_pane": {"pane_id": "lead"}}
        if args[:2] == ("workspace", "list"):
            return {"workspaces": []}
        if args[:2] == ("workspace", "close"):
            self.closed_workspaces.append(args[2])
        return {}

    def fake_labeled(self, label, root=None, pane_list=None):
        # The lead pane exists once it has been spawned; worker panes are never looked up as anchors.
        if label.endswith(":abc-lead") and "abc-lead" in self.spawned:
            return {"pane_id": "lead"}
        return None

    def fake_spawn(self, root, name, *args, **kwargs):
        if self.fail_on == "spawn":
            raise hj.Fail("spawn failed")
        self.spawned.append(name)
        return f"pane-{name}"

    def hj_main(self, *argv):
        """Run hj; return (exit code, stderr)."""
        err = io.StringIO()
        code = 0
        with mock.patch.object(hj, "project_root", return_value=self.root), \
                mock.patch.object(hj, "require_herdr"), \
                mock.patch.object(hj, "herdr", side_effect=self.fake_herdr), \
                mock.patch.object(hj, "spawn", side_effect=self.fake_spawn), \
                mock.patch.object(hj, "labeled", side_effect=self.fake_labeled), \
                mock.patch.object(hj, "worker_anchor", return_value=("lead", "v")), \
                mock.patch.object(hj, "equalize_columns"), \
                mock.patch.object(hj, "despawn", return_value=True), \
                mock.patch.object(hj, "WT_HOME", self.worktrees), \
                mock.patch.dict(os.environ, {"OPENCODE": "1"}, clear=False), \
                mock.patch.object(sys, "argv", ["hj.py", *argv]), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            try:
                hj.main()
            except SystemExit as e:
                code = e.code
        return code, err.getvalue()

    def squad_create(self, *options):
        return self.hj_main(
            "squad-create", "abc", "--mission", "mission", "--goal", "goal",
            "--task-file", str(self.task), "--type", "opencode", *options,
        )

    def worker(self, role="impl"):
        return self.hj_main("worker", "abc", role, "--task-file", str(self.task), "--worktree",
                            "--type", "opencode")

    def ref_exists(self, ref):
        return subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", ref], cwd=self.root, capture_output=True
        ).returncode == 0

    def assert_refused(self, branch, message):
        code, err = self.squad_create(f"--branch={branch}")
        self.assertEqual(code, 1)
        self.assertIn(message, err)
        self.assertFalse(hj.squad_path(self.root, "abc").exists())
        self.assertFalse((self.worktrees / f"project-{hj.honjin_name(self.root)[-4:]}" / "abc").exists())
        self.assertEqual(self.workspaces, [])
        self.assertEqual(self.spawned, [])

    def test_branch_names_the_squad_worktree_branch_and_is_recorded(self):
        code, err = self.squad_create("--branch", "feature/login-form")
        self.assertEqual(code, 0, err)
        state = hj.load_squad(self.root, "abc")
        self.assertEqual(state["branch"], "feature/login-form")
        workdir = Path(state["workdir"])
        self.assertEqual(workdir.parts[-2:], ("abc", "main"))
        self.assertEqual(
            subprocess.run(["git", "branch", "--show-current"], cwd=workdir, check=True,
                           capture_output=True, text=True).stdout.strip(),
            "feature/login-form",
        )
        self.assertEqual(self.git("rev-parse", "refs/heads/feature/login-form"), self.upstream)
        self.assertFalse(self.ref_exists("refs/heads/hj/abc/main"))
        self.assertEqual(state["members"]["abc-lead"]["branch"], "feature/login-form")
        # The squad branch is the one that is pushed: no local-only pushRemote on it.
        self.assertEqual(subprocess.run(
            ["git", "config", "--get", "branch.feature/login-form.pushRemote"], cwd=self.root, capture_output=True,
        ).returncode, 1)

    def test_default_branch_name_is_unchanged(self):
        code, err = self.squad_create()
        self.assertEqual(code, 0, err)
        state = hj.load_squad(self.root, "abc")
        self.assertEqual(state["branch"], "hj/abc/main")
        self.assertEqual(state["members"]["abc-lead"]["branch"], "hj/abc/main")
        self.assertTrue(self.ref_exists("refs/heads/hj/abc/main"))

    def test_default_branch_name_reuses_an_existing_branch(self):
        self.git("branch", "hj/abc/main", self.local)
        code, err = self.squad_create()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.git("rev-parse", "refs/heads/hj/abc/main"), self.local)

    def test_invalid_name_is_refused(self):
        for name in ("bad..name", "-x", "HEAD", "with space", "@{-1}"):
            with self.subTest(name=name):
                self.assert_refused(name, "not a valid branch name")

    def test_existing_local_branch_is_refused(self):
        self.git("branch", "feature/taken", self.local)
        self.assert_refused("feature/taken", "already exists locally")
        self.assertEqual(self.git("rev-parse", "refs/heads/feature/taken"), self.local)

    def test_existing_remote_tracking_branch_is_refused(self):
        self.git("update-ref", "refs/remotes/origin/feature/remote", self.local)
        self.assert_refused("feature/remote", "already exists on remote 'origin'")
        self.git("remote", "add", "upstream", str(self.container / "nowhere.git"))
        self.git("update-ref", "refs/remotes/upstream/feature/other", self.local)
        self.assert_refused("feature/other", "already exists on remote 'upstream'")

    def test_default_branch_names_are_refused(self):
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        for name in ("trunk", "master", "main"):
            with self.subTest(name=name):
                self.assert_refused(name, "default branch")

    def test_hj_names_are_reserved(self):
        for name in ("hj", "hj/abc", "hj/abc/main", "hj/abc/impl", "hj/xyz", "hj/xyz/main"):
            with self.subTest(name=name):
                self.assert_refused(name, "is reserved")

    def test_names_clashing_with_existing_branches_are_refused(self):
        self.git("branch", "feature/x", self.local)
        self.git("branch", "topic", self.local)
        self.git("update-ref", "refs/remotes/origin/release/1", self.local)
        self.git("update-ref", "refs/remotes/origin/fix", self.local)
        for name, message in (
            ("feature", "existing branch 'feature/x' locally"),
            ("topic/a", "existing branch 'topic' locally"),
            ("release", "existing branch 'release/1' on remote 'origin'"),
            ("fix/a/b", "existing branch 'fix' on remote 'origin'"),
        ):
            with self.subTest(name=name):
                self.assert_refused(name, message)

    def test_leftover_worktree_directory_is_refused(self):
        leftover = self.worktrees / f"project-{hj.honjin_name(self.root)[-4:]}" / "abc" / "main"
        leftover.mkdir(parents=True)
        code, err = self.squad_create("--branch", "feature/x")
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertFalse(self.ref_exists("refs/heads/feature/x"))
        self.assertFalse(hj.squad_path(self.root, "abc").exists())
        self.assertEqual(self.workspaces, [])

    def test_branch_outside_git_is_refused(self):
        self.root = self.container / "plain"
        self.root.mkdir()
        code, err = self.squad_create("--branch", "feature/x")
        self.assertEqual(code, 1)
        self.assertIn("needs a git repository", err)
        self.assertFalse(hj.squad_path(self.root, "abc").exists())
        self.assertEqual(self.workspaces, [])

    def assert_rolled_back(self, step):
        self.fail_on = step
        code, err = self.squad_create("--branch", "feature/x")
        self.assertEqual(code, 1)
        self.assertIn("failed" if step == "spawn" else "herdr down", err)
        self.assertFalse(self.ref_exists("refs/heads/feature/x"))
        self.assertFalse((self.worktrees / f"project-{hj.honjin_name(self.root)[-4:]}" / "abc").exists())
        self.assertNotIn("abc/main", self.git("worktree", "list"))
        self.assertFalse(hj.squad_path(self.root, "abc").exists())
        # The same command succeeds once the failure is gone.
        self.fail_on = None
        code, err = self.squad_create("--branch", "feature/x")
        self.assertEqual(code, 0, err)
        self.assertEqual(hj.load_squad(self.root, "abc")["branch"], "feature/x")

    def test_new_branch_is_removed_when_the_workspace_cannot_be_created(self):
        self.assert_rolled_back("workspace")

    def test_new_branch_is_removed_when_the_lead_cannot_be_started(self):
        self.assert_rolled_back("spawn")
        self.assertEqual(self.closed_workspaces, ["w1"])

    def test_default_branch_is_kept_when_creation_fails(self):
        self.fail_on = "spawn"
        code, _ = self.squad_create()
        self.assertEqual(code, 1)
        self.assertTrue(self.ref_exists("refs/heads/hj/abc/main"))
        self.assertFalse(hj.squad_path(self.root, "abc").exists())

    def test_created_branches_have_no_upstream(self):
        self.assertEqual(self.squad_create("--branch", "feature/x")[0], 0)
        self.assertEqual(self.worker()[0], 0)
        for branch in ("feature/x", "hj/abc/impl"):
            with self.subTest(branch=branch):
                for key in ("remote", "merge"):
                    self.assertEqual(subprocess.run(
                        ["git", "config", "--get", f"branch.{branch}.{key}"], cwd=self.root, capture_output=True,
                    ).returncode, 1)

    def test_default_squad_branch_has_no_upstream(self):
        self.assertEqual(self.squad_create()[0], 0)
        self.assertEqual(self.git("rev-parse", "refs/heads/hj/abc/main"), self.upstream)
        self.assertEqual(subprocess.run(
            ["git", "config", "--get", "branch.hj/abc/main.merge"], cwd=self.root, capture_output=True,
        ).returncode, 1)

    def test_branch_with_no_worktree_is_refused(self):
        code, err = self.squad_create("--branch", "feature/x", "--no-worktree")
        self.assertEqual(code, 1)
        self.assertIn("--no-worktree", err)
        self.assertFalse(hj.squad_path(self.root, "abc").exists())
        self.assertEqual(self.workspaces, [])

    def test_worker_branch_is_local_only_and_recorded(self):
        remote = self.container / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
        self.git("config", "remote.origin.url", str(remote))
        # Without the guard, a bare `git push` would create the branch on origin.
        self.git("config", "push.default", "current")
        self.assertEqual(self.squad_create("--branch", "feature/login-form")[0], 0)
        code, err = self.worker()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.git("config", "branch.hj/abc/impl.pushRemote"), hj.LOCAL_ONLY_REMOTE)
        self.assertEqual(self.git("rev-parse", "refs/heads/hj/abc/impl"), self.upstream)
        state = hj.load_squad(self.root, "abc")
        worker = state["members"]["abc-wk-impl"]
        self.assertEqual(worker["branch"], "hj/abc/impl")
        self.assertEqual(Path(worker["dir"]).parts[-2:], ("abc", "impl"))
        pushed = subprocess.run(["git", "push"], cwd=worker["dir"], capture_output=True, text=True)
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn(hj.LOCAL_ONLY_REMOTE, pushed.stderr)
        self.assertEqual(
            subprocess.run(["git", "branch", "--list"], cwd=remote, check=True,
                           capture_output=True, text=True).stdout.strip(),
            "",
        )

    def test_worker_refuses_when_the_local_only_remote_exists(self):
        self.assertEqual(self.squad_create()[0], 0)
        self.git("remote", "add", hj.LOCAL_ONLY_REMOTE, str(self.container / "nowhere.git"))
        code, err = self.worker()
        self.assertEqual(code, 1)
        self.assertIn(hj.LOCAL_ONLY_REMOTE, err)
        self.assertNotIn("abc-wk-impl", hj.load_squad(self.root, "abc")["members"])

    def test_worker_without_worktree_records_no_branch(self):
        self.assertEqual(self.squad_create("--branch", "feature/x")[0], 0)
        code, err = self.hj_main("worker", "abc", "rev", "--task-file", str(self.task), "--type", "opencode")
        self.assertEqual(code, 0, err)
        self.assertNotIn("branch", hj.load_squad(self.root, "abc")["members"]["abc-wk-rev"])

    def test_close_and_release_work_with_a_custom_branch(self):
        self.assertEqual(self.squad_create("--branch", "feature/x")[0], 0)
        self.assertEqual(self.worker()[0], 0)
        self.assertEqual(self.hj_main("release", "abc", "impl")[0], 0)
        self.assertFalse(hj.load_squad(self.root, "abc")["members"]["abc-wk-impl"]["active"])
        state = hj.load_squad(self.root, "abc")
        (Path(state["workdir"]) / "new-file").write_text("unsaved\n")
        code, err = self.hj_main("state", "abc", "--goal-done", "1", "--status", "done")
        self.assertEqual(code, 0, err)
        code, err = self.hj_main("close", "abc")
        self.assertEqual(code, 1)
        self.assertIn("uncommitted changes", err)
        self.assertIn(state["workdir"], err)
        (Path(state["workdir"]) / "new-file").unlink()
        code, err = self.hj_main("close", "abc")
        self.assertEqual(code, 0, err)
        self.assertEqual(hj.load_squad(self.root, "abc")["status"], "closed")


class OpenCodeModel(Launch):
    """OpenCode's interactive CLI uses its configured default model."""

    def test_explicit_model_is_ignored_and_not_recorded(self):
        self.hj(
            "squad-create", "abc", "--mission", "m", "--goal", "g",
            "--task-file", str(self.task), "--model", "opencode-go/gpt-6-luna",
        )
        self.hj(
            "worker", "abc", "impl", "--task-file", str(self.task),
            "--model", "opencode-go/gpt-6-luna",
        )
        members = hj.load_squad(self.root, "abc")["members"]
        self.assertEqual({name: member["model"] for name, member in members.items()}, {
            "abc-lead": "", "abc-wk-impl": "",
        })

    def run_spawn(self, agent_type, model):
        commands = []

        def fake_herdr(*args):
            if args[:2] == ("pane", "split"):
                return {"pane": {"pane_id": "p9", "cwd": str(self.root)}}
            return {}

        def fake_run(cmd, **kwargs):
            commands.append([str(part) for part in cmd])
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(hj, "herdr", side_effect=fake_herdr), mock.patch.object(
            hj, "run", side_effect=fake_run
        ):
            spawn_impl(
                self.root, "abc-lead", agent_type, self.root, "p0", "v",
                model, "boot",
            )
        return commands

    def test_spawn_omits_model_flag_for_opencode(self):
        commands = self.run_spawn("opencode", "opencode-go/gpt-6-luna")
        start = next(c for c in commands if c[:3] == ["herdr", "agent", "start"])
        self.assertNotIn("--model", start)

    def test_spawn_keeps_model_flag_for_other_clis(self):
        commands = self.run_spawn("claude-code", "claude-sonnet")
        start = next(c for c in commands if c[:3] == ["herdr", "agent", "start"])
        self.assertIn("--model", start)
        self.assertIn("claude-sonnet", start)
        # --pane is a herdr option; the model flag is passed through to the CLI after --.
        self.assertLess(start.index("--pane"), start.index("--"))
        self.assertLess(start.index("--"), start.index("--model"))

    def test_spawn_sends_the_boot_prompt_through_herdr(self):
        commands = self.run_spawn("opencode", None)
        prompt = next(c for c in commands if c[:3] == ["herdr", "agent", "prompt"])
        self.assertEqual(prompt[3], "p9")
        self.assertEqual(prompt[4], "boot")


class AntigravitySettings(unittest.TestCase):
    def test_trust_antigravity_is_removed(self):
        self.assertFalse(hasattr(hj, "trust_antigravity"))

    def test_spawn_antigravity_does_not_modify_settings_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "project"
            wt_home = base / "wt"
            worktree = wt_home / "sec" / "impl"
            app_dir = base / "agy-app"
            root.mkdir()
            worktree.mkdir(parents=True)
            app_dir.mkdir()
            settings_path = app_dir / "settings.json"
            original = json.dumps({"trustedWorkspaces": [str(root)]}, indent=2) + "\n"
            settings_path.write_text(original)

            def fake_herdr(*args):
                if args[:2] == ("pane", "split"):
                    return {"pane": {"pane_id": "p9", "cwd": str(worktree)}}
                return {}

            def fake_run(cmd, **kwargs):
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with mock.patch.dict(os.environ, {"ANTIGRAVITY_APP_DATA_DIR": str(app_dir)}), \
                    mock.patch.object(hj, "WT_HOME", wt_home), \
                    mock.patch.object(hj, "herdr", side_effect=fake_herdr), \
                    mock.patch.object(hj, "run", side_effect=fake_run):
                hj.spawn(root, "sec-wk-impl", "antigravity", worktree, "p0", "v", None, "boot")

            self.assertEqual(settings_path.read_text(), original)
            self.assertEqual(json.loads(settings_path.read_text()), {"trustedWorkspaces": [str(root)]})


TRUST_SCREEN = (
    "Do you trust the contents of this project?\n"
    "  \u276f 1. Yes, I trust this folder\n"
    "    2. No, exit\n"
)

REAL_TRUST_SCREEN = (
    "Accessing workspace:\n\n/work/trs/impl\n\n"
    "Do you trust the contents of this project?\n\n"
    "Antigravity CLI requires permission to read, edit, and execute files here.\n\n"
    "> Yes, I trust this folder\n  No, exit\n\n"
    "  \u2191/\u2193 Navigate \u00b7 enter Confirm\n"
)


class WorkspaceTrustAutoApprove(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.wt = self.base / "wt"
        self.workdir = self.wt / "sec" / "impl"
        self.workdir.mkdir(parents=True)
        self.root = self.base / "project"
        self.root.mkdir()

    def spawn(self, workdir=None, screen=TRUST_SCREEN, fail=None, start_code=1):
        calls = []

        def fake_run(cmd, **kwargs):
            sub = cmd[2]
            calls.append(tuple(cmd[2:4]))
            if sub == "start":
                return subprocess.CompletedProcess(cmd, start_code, "", "")
            if sub == "read":
                return subprocess.CompletedProcess(cmd, 0, screen, "")
            code = 1 if sub == fail else 0
            return subprocess.CompletedProcess(cmd, code, "", "")

        phases = []
        err = io.StringIO()
        with mock.patch.object(hj, "WT_HOME", self.wt), \
                mock.patch.object(hj, "herdr", return_value={"pane": {"pane_id": "p9"}}), \
                mock.patch.object(hj, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                hj.spawn(
                    self.root, "abc-lead", "antigravity", workdir or self.workdir, "p0", "v", None,
                    "boot", pending_callback=lambda *a: phases.append(a),
                )
                error = None
            except hj.StartupPending as e:
                error = e
        return error, calls, phases, err.getvalue()

    def subs(self, calls):
        return [c[0] for c in calls]

    def test_approves_and_continues_to_prompt(self):
        error, calls, phases, err = self.spawn()
        self.assertIsNone(error)
        self.assertEqual(self.subs(calls), ["start", "read", "send-keys", "wait", "prompt"])
        self.assertEqual(phases[-1][0], None)
        self.assertIn("auto-approved", err)

    def test_real_screen_fixture_is_approved(self):
        error, calls, _p, _e = self.spawn(screen=REAL_TRUST_SCREEN)
        self.assertIsNone(error)
        self.assertEqual(self.subs(calls), ["start", "read", "send-keys", "wait", "prompt"])

    def test_real_screen_with_extra_permission_text_rejected(self):
        screen = REAL_TRUST_SCREEN + "Grant permission to run commands?\n"
        error, calls, _p, _e = self.spawn(screen=screen)
        self.assertIsNotNone(error)
        self.assertNotIn("send-keys", self.subs(calls))

    def test_dash_and_star_markers_not_selection(self):
        for mark in ("-", "*"):
            screen = REAL_TRUST_SCREEN.replace("> Yes", mark + " Yes")
            error, calls, _p, _e = self.spawn(screen=screen)
            self.assertIsNotNone(error)
            self.assertNotIn("send-keys", self.subs(calls))

    def test_no_exit_selected_not_approved(self):
        screen = REAL_TRUST_SCREEN.replace("> Yes", "  Yes").replace("  No, exit", "> No, exit")
        error, calls, _p, _e = self.spawn(screen=screen)
        self.assertIsNotNone(error)
        self.assertNotIn("send-keys", self.subs(calls))
        both = REAL_TRUST_SCREEN.replace("  No, exit", "> No, exit")
        error, calls, _p, _e = self.spawn(screen=both)
        self.assertNotIn("send-keys", self.subs(calls))

    def test_outside_wt_home_not_approved(self):
        outside = self.base / "other"
        outside.mkdir()
        error, calls, _p, _e = self.spawn(workdir=outside)
        self.assertEqual(error.phase, "start")
        self.assertEqual(self.subs(calls), ["start"])

    def test_wt_home_itself_not_approved(self):
        error, calls, _p, _e = self.spawn(workdir=self.wt)
        self.assertIsNotNone(error)
        self.assertNotIn("send-keys", self.subs(calls))

    def test_dotdot_escape_not_approved(self):
        error, calls, _p, _e = self.spawn(workdir=self.workdir / ".." / ".." / ".." / "project")
        self.assertIsNotNone(error)
        self.assertNotIn("send-keys", self.subs(calls))

    def test_symlink_escape_not_approved(self):
        link = self.wt / "sec" / "link"
        link.symlink_to(self.root)
        error, calls, _p, _e = self.spawn(workdir=link)
        self.assertIsNotNone(error)
        self.assertNotIn("send-keys", self.subs(calls))

    def test_text_mismatch_not_approved(self):
        screen = TRUST_SCREEN.replace("Yes, I trust this folder", "Yes, trust it")
        error, calls, _p, _e = self.spawn(screen=screen)
        self.assertIsNotNone(error)
        self.assertNotIn("send-keys", self.subs(calls))

    def test_default_not_yes_not_approved(self):
        screen = TRUST_SCREEN.replace("\u276f 1.", "  1.").replace("    2.", "  \u276f 2.")
        error, calls, _p, _e = self.spawn(screen=screen)
        self.assertIsNotNone(error)
        self.assertNotIn("send-keys", self.subs(calls))

    def test_other_prompt_not_approved(self):
        screen = TRUST_SCREEN + "Allow this command to run? (y/n)\n"
        error, calls, _p, _e = self.spawn(screen=screen)
        self.assertIsNotNone(error)
        self.assertNotIn("send-keys", self.subs(calls))
        error, calls, _p, _e = self.spawn(screen="Do you want to proceed?\n  \u276f 1. Yes\n")
        self.assertNotIn("send-keys", self.subs(calls))

    def test_wait_timeout_falls_back_to_pending(self):
        error, calls, _p, _e = self.spawn(fail="wait")
        self.assertEqual(error.phase, "start")
        self.assertNotIn("prompt", self.subs(calls))

    def test_send_keys_failure_falls_back_to_pending(self):
        error, calls, _p, _e = self.spawn(fail="send-keys")
        self.assertEqual(error.phase, "start")
        self.assertNotIn("wait", self.subs(calls))

    def test_wait_uses_60s_timeout(self):
        seen = []
        orig = hj.run

        def fake_run(cmd, **kw):
            seen.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, TRUST_SCREEN, "")

        with mock.patch.object(hj, "WT_HOME", self.wt), mock.patch.object(hj, "run", side_effect=fake_run), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(hj.approve_workspace_trust("a", self.workdir))
        wait = [c for c in seen if c[2] == "wait"][0]
        self.assertEqual(wait[-4:], ["--until", "idle", "--timeout", "60000"])

    def test_settings_json_untouched(self):
        app = self.base / "app"
        app.mkdir()
        settings = app / "settings.json"
        settings.write_text("{}\n")
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_APP_DATA_DIR": str(app)}):
            error, _c, _p, _e = self.spawn()
        self.assertIsNone(error)
        self.assertEqual(settings.read_text(), "{}\n")
        self.assertEqual(os.listdir(app), ["settings.json"])


class SpawnFailureHandling(unittest.TestCase):
    def run_spawn(
        self, agent_type, start_code=0, prompt_code=0, *, callback=True, exception_phase=None
    ):
        root = Path("/project")
        calls = []

        def fake_herdr(*args):
            calls.append(args)
            if args[:2] == ("pane", "split"):
                return {"pane": {"pane_id": "p9"}}
            return {}

        def fake_run(cmd, **kwargs):
            phase = cmd[2]
            if phase == exception_phase:
                raise OSError("private diagnostic /sensitive/local/path")
            code = start_code if phase == "start" else prompt_code
            return subprocess.CompletedProcess(cmd, code, "", "opaque diagnostic")

        phases = []
        pending_callback = (
            lambda phase, pane_id, attempted: phases.append((phase, pane_id, attempted))
        ) if callback else None
        with mock.patch.object(hj, "herdr", side_effect=fake_herdr), \
                mock.patch.object(hj, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                hj.spawn(
                    root, "abc-lead", agent_type, root, "p0", "v", None, "boot",
                    pending_callback=pending_callback,
                )
            except Exception as error:
                return error, calls, phases
        return None, calls, phases

    def test_antigravity_start_failure_retains_pane_and_marks_start_phase(self):
        error, calls, phases = self.run_spawn("antigravity", start_code=1)
        self.assertIsInstance(error, hj.StartupPending)
        self.assertEqual(error.phase, "start")
        self.assertNotIn(("pane", "close", "p9"), calls)
        self.assertEqual(phases, [("start", "p9", False)])

    def test_antigravity_prompt_failure_records_attempt_and_retains_pane(self):
        error, calls, phases = self.run_spawn("antigravity", prompt_code=1)
        self.assertIsInstance(error, hj.StartupPending)
        self.assertEqual(error.phase, "prompt")
        self.assertNotIn(("pane", "close", "p9"), calls)
        self.assertEqual(phases, [("start", "p9", False), ("prompt", "p9", True)])

    def test_antigravity_start_oserror_retains_pane_without_exposing_exception(self):
        error, calls, phases = self.run_spawn("antigravity", exception_phase="start")
        self.assertIsInstance(error, hj.StartupPending)
        self.assertEqual(error.phase, "start")
        self.assertNotIn("sensitive", str(error))
        self.assertNotIn(("pane", "close", "p9"), calls)
        self.assertEqual(phases, [("start", "p9", False)])

    def test_antigravity_prompt_oserror_retains_pane_and_attempt_marker(self):
        error, calls, phases = self.run_spawn("antigravity", exception_phase="prompt")
        self.assertIsInstance(error, hj.StartupPending)
        self.assertEqual(error.phase, "prompt")
        self.assertNotIn("sensitive", str(error))
        self.assertNotIn(("pane", "close", "p9"), calls)
        self.assertEqual(phases, [("start", "p9", False), ("prompt", "p9", True)])

    def test_non_antigravity_start_failure_keeps_existing_cleanup(self):
        error, calls, _phases = self.run_spawn("opencode", start_code=1, callback=False)
        self.assertIsInstance(error, hj.Fail)
        self.assertNotIsInstance(error, hj.StartupPending)
        self.assertIn(("pane", "close", "p9"), calls)

    def test_non_antigravity_start_oserror_keeps_existing_cleanup(self):
        error, calls, _phases = self.run_spawn("opencode", callback=False, exception_phase="start")
        self.assertIsInstance(error, OSError)
        self.assertIn(("pane", "close", "p9"), calls)


class TrustApprovalAntigravityOnly(unittest.TestCase):
    """Workspace Trust auto-approval must never run for non-Antigravity agents."""

    def run_spawn(self, agent_type, *, start_code=0, callback=True, **kwargs):
        root = Path("/project")
        herdr_calls = []
        run_calls = []

        def fake_herdr(*args):
            herdr_calls.append(args)
            if args[:2] == ("pane", "split"):
                return {"pane": {"pane_id": "p9"}}
            return {}

        def fake_run(cmd, **kw):
            run_calls.append(list(cmd))
            code = start_code if cmd[2] == "start" else 0
            return subprocess.CompletedProcess(cmd, code, "", "")

        cb = (lambda *a: None) if callback else None
        with mock.patch.object(hj, "herdr", side_effect=fake_herdr), \
                mock.patch.object(hj, "run", side_effect=fake_run), \
                mock.patch.object(hj, "approve_workspace_trust") as approve, \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                hj.spawn(
                    root, "abc-lead", agent_type, root, "p0", "v", None, "boot",
                    pending_callback=cb, **kwargs,
                )
            except Exception:
                pass
        return approve, run_calls

    def assert_no_trust_control(self, approve, run_calls):
        approve.assert_not_called()
        subs = [c[2] for c in run_calls if len(c) > 2 and c[:2] == ["herdr", "agent"]]
        self.assertNotIn("read", subs)
        self.assertNotIn("send-keys", subs)

    def test_start_failure_never_approves_for_non_antigravity(self):
        for agent_type in ("claude-code", "opencode"):
            for callback in (True, False):
                with self.subTest(agent_type=agent_type, callback=callback):
                    approve, run_calls = self.run_spawn(agent_type, start_code=1, callback=callback)
                    self.assert_no_trust_control(approve, run_calls)

    def test_resume_never_approves_for_non_antigravity(self):
        for agent_type in ("claude-code", "opencode"):
            for callback in (True, False):
                with self.subTest(agent_type=agent_type, callback=callback):
                    approve, run_calls = self.run_spawn(
                        agent_type, callback=callback, existing_pane_id="p1",
                        start_agent=False, send_prompt=True,
                    )
                    self.assert_no_trust_control(approve, run_calls)

    def test_antigravity_still_approves_on_start_failure_and_resume(self):
        approve, _ = self.run_spawn("antigravity", start_code=1)
        approve.assert_called_once()
        approve, _ = self.run_spawn(
            "antigravity", existing_pane_id="p1", start_agent=False, send_prompt=True,
        )
        approve.assert_called_once()


class AntigravityPendingStartup(Launch):
    def test_squad_create_retains_workspace_and_state_after_startup_failure(self):
        def pending_spawn(root, name, agent_type, *args, **kwargs):
            kwargs["pending_callback"]("start", "p-lead", False)
            raise hj.StartupPending(name, "p-lead", "start")

        calls = []

        def herdr(*args):
            calls.append(args)
            return self.fake_herdr(*args)

        with mock.patch.object(hj, "spawn", side_effect=pending_spawn), \
                mock.patch.object(hj, "herdr", side_effect=herdr), \
                self.assertRaises(SystemExit):
            self.hj(
                "squad-create", "abc", "--mission", "m", "--goal", "g",
                "--task-file", str(self.task), "--type", "antigravity",
            )

        state = hj.load_squad(self.root, "abc")
        lead = state["members"]["abc-lead"]
        self.assertEqual(state["workspace"], "w1")
        self.assertTrue(lead["startup_pending"])
        self.assertEqual(lead["pane_id_last"], "p-lead")
        self.assertEqual(lead["startup_phase"], "start")
        self.assertTrue((self.root / lead["task_file"]).is_file())
        self.assertNotIn(("workspace", "close", "w1"), calls)

    def test_worker_pending_member_and_task_are_saved_before_return(self):
        self.hj("squad-create", "abc", "--mission", "m", "--goal", "g", "--task-file", str(self.task))

        def pending_spawn(root, name, agent_type, *args, **kwargs):
            kwargs["pending_callback"]("start", "p-worker", False)
            raise hj.StartupPending(name, "p-worker", "start")

        with mock.patch.object(hj, "spawn", side_effect=pending_spawn), self.assertRaises(SystemExit):
            self.hj("worker", "abc", "impl", "--task-file", str(self.task), "--type", "antigravity")

        worker = hj.load_squad(self.root, "abc")["members"]["abc-wk-impl"]
        self.assertTrue(worker["active"])
        self.assertTrue(worker["startup_pending"])
        self.assertEqual(worker["pane_id_last"], "p-worker")
        self.assertTrue((self.root / worker["task_file"]).is_file())


class PaneRoles(unittest.TestCase):
    def test_project_root_at_resolves_git_worktree(self):
        git_dir = subprocess.CompletedProcess([], 0, "/workspace/project/.git\n", "")
        with mock.patch.object(hj, "git", return_value=git_dir):
            self.assertEqual(hj.project_root_at("/workspace/project/.honjin-wt/abc/main"), Path("/workspace/project"))

    def test_role_labels_match_member_names(self):
        self.assertEqual(hj.role_label("honjin", "pm"), "honjin:pm")
        self.assertEqual(hj.role_label("honjin", "lead", "abc"), "honjin:abc-lead")
        self.assertEqual(hj.role_label("honjin", "wk-impl", "abc"), "honjin:abc-wk-impl")
        self.assertEqual(hj.squad_member_label("honjin", "abc", "abc-lead"), "honjin:abc-lead")
        self.assertEqual(hj.squad_member_label("honjin", "abc", "abc-wk-impl"), "honjin:abc-wk-impl")
        self.assertIsNone(hj.squad_member_label("honjin", "abc", "other-lead"))
        self.assertEqual(hj.member_label("honjin", "pm"), "honjin:pm")
        self.assertEqual(hj.member_label("honjin", "abc-lead"), "honjin:abc-lead")
        self.assertEqual(hj.member_label("honjin", "abc-wk-impl"), "honjin:abc-wk-impl")
        self.assertIsNone(hj.member_label("honjin", "other"))

    def test_lookup_is_exact(self):
        pane_list = [
            {"pane_id": "p1", "label": "honjin:abc-lead-old", "cwd": "/project"},
            {"pane_id": "p2", "label": "honjin:abc-lead", "cwd": "/project"},
        ]
        with mock.patch.object(hj, "pane_project_root", return_value=Path("/project")):
            self.assertEqual(hj.labeled("honjin:abc-lead", Path("/project"), pane_list)["pane_id"], "p2")

    def test_lookup_fails_on_duplicate_exact_labels(self):
        pane_list = [
            {"pane_id": "p1", "label": "honjin:pm", "cwd": "/one"},
            {"pane_id": "p2", "label": "honjin:pm", "cwd": "/two"},
        ]
        with mock.patch.object(hj, "panes", return_value=pane_list), self.assertRaisesRegex(
            hj.Fail, "multiple Herdr panes"
        ):
            hj.labeled("honjin:pm")

    def test_lookup_fails_on_duplicate_labels_in_one_project(self):
        pane_list = [
            {"pane_id": "p1", "label": "honjin:pm", "cwd": "/project/a"},
            {"pane_id": "p2", "label": "honjin:pm", "cwd": "/project/b"},
        ]
        with mock.patch.object(hj, "pane_project_root", return_value=Path("/project")), self.assertRaisesRegex(
            hj.Fail, "multiple panes named"
        ):
            hj.labeled("honjin:pm", Path("/project"), pane_list)

    def test_lookup_fails_on_project_root_mismatch(self):
        pane_list = [{"pane_id": "p1", "label": "honjin:pm", "cwd": "/wrong"}]
        with mock.patch.object(hj, "pane_project_root", return_value=Path("/wrong")), self.assertRaisesRegex(
            hj.Fail, "none belongs to project /expected"
        ):
            hj.labeled("honjin:pm", Path("/expected"), pane_list)

    def test_lookup_uses_project_root_to_ignore_stale_foreign_label(self):
        pane_list = [
            {"pane_id": "stale", "label": "honjin:pm", "cwd": "/other-project"},
            {"pane_id": "current", "label": "honjin:pm", "cwd": "/expected"},
        ]

        def pane_root(pane, label):
            return Path(pane["cwd"])

        with mock.patch.object(hj, "pane_project_root", side_effect=pane_root):
            pane = hj.labeled("honjin:pm", Path("/expected"), pane_list)
        self.assertEqual(pane["pane_id"], "current")

    def test_role_claim_lock_rejects_concurrent_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with hj.role_lock(root, "honjin:abc-lead"):
                with self.assertRaisesRegex(hj.Fail, "already being claimed"):
                    with hj.role_lock(root, "honjin:abc-lead"):
                        pass

    def test_squad_lock_serializes_concurrent_state_updates(self):
        import threading, time as _time

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hj.squads_dir(root).mkdir(parents=True, exist_ok=True)
            state = {
                "squad": "abc", "mission": "m", "status": "working", "created": hj.now(),
                "goals": [], "note": "", "waiting_on_user": "", "members": {
                    "abc-lead": {"type": "opencode", "dir": str(root), "model": "", "active": True, "since": hj.now()},
                },
                "workdir": str(root), "branch": "", "reports": [],
            }
            hj.save_squad(root, state)

            barrier = threading.Barrier(2)
            errors = []

            def add_member(name):
                try:
                    barrier.wait(timeout=2)
                    with hj.squad_lock(root, "abc"):
                        current = hj.load_squad(root, "abc")
                        current["members"][name] = {
                            "type": "opencode", "dir": str(root), "model": "", "active": True, "since": hj.now(),
                        }
                        # Widen the window so a missing lock would lose one update.
                        _time.sleep(0.2)
                        hj.save_squad(root, current)
                except Exception as e:
                    errors.append(e)

            t1 = threading.Thread(target=add_member, args=("abc-wk-a",))
            t2 = threading.Thread(target=add_member, args=("abc-wk-b",))
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)

            self.assertEqual(errors, [])
            final = hj.load_squad(root, "abc")
            self.assertEqual(
                sorted(final["members"]),
                ["abc-lead", "abc-wk-a", "abc-wk-b"],
            )


class OtherKind(Launch):
    """Types outside TYPES are started only when herdr lists the kind."""

    def test_defined_by_herdr(self):
        with mock.patch.object(hj, "herdr_kind_list", return_value={"pi"}):
            self.check_squad_and_worker("pi", "--type", "pi")

    def test_without_kind_nothing_is_created(self):
        with mock.patch.object(hj, "herdr_kind_list", return_value={"pi"}):
            for argv in (
                ("init",),
                ("pmo",),
                ("squad-create", "abc", "--mission", "m", "--goal", "g", "--task-file", str(self.task)),
            ):
                for name in ("unknown", "../x"):
                    with self.subTest(command=argv[0], type=name), self.assertRaises(SystemExit):
                        self.hj(*argv, "--type", name)
        self.assertEqual(self.spawned, [])
        self.assertFalse(hj.squad_path(self.root, "abc").exists())
        self.assertFalse((self.root / ".honjin").exists())
        self.assertFalse([c for c in self.commands if c[0] != "bash"])


class UnsavedWork(unittest.TestCase):
    def test_untracked_files_count_as_unsaved_work(self):
        state = {"members": {"abc-lead": {"dir": str(SCRIPT.parent)}}}

        def dirty(status):
            with mock.patch.object(hj, "is_git", return_value=True), mock.patch.object(
                    hj, "git", return_value=subprocess.CompletedProcess([], 0, status, "")):
                return hj.dirty_dirs(state)

        self.assertEqual(dirty(""), [])
        self.assertEqual(dirty("?? any-file.md\n"), [str(SCRIPT.parent)])


class ReconcileResume(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".honjin" / "pmo" / "squads").mkdir(parents=True)
        (self.root / ".honjin" / "pmo" / "prompts").mkdir(parents=True)
        self.honjin = hj.honjin_name(self.root)
        self.panes = []
        self.herdr_calls = []
        patches = [
            mock.patch.object(hj, "project_root", return_value=self.root),
            mock.patch.object(hj, "pane_project_root", return_value=self.root),
            mock.patch.object(hj, "panes", side_effect=lambda: self.panes),
            mock.patch.object(hj, "herdr", side_effect=self.fake_herdr),
            mock.patch.object(hj, "run", side_effect=self.fake_run),
            mock.patch.object(hj, "require_herdr"),
            mock.patch.dict(os.environ, {"HERDR_PANE_ID": "p0"}, clear=True),
        ]
        for pch in patches:
            pch.start()
            self.addCleanup(pch.stop)
        self.commands = []

    def fake_run(self, cmd, **kwargs):
        self.commands.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_herdr(self, *args):
        self.herdr_calls.append(args)
        if args[:2] == ("pane", "get"):
            for pane in self.panes:
                if pane["pane_id"] == args[2]:
                    return {"pane": pane}
            return {"pane": {"pane_id": args[2], "cwd": str(self.root), "label": ""}}
        if args[:2] == ("pane", "list"):
            return {"panes": self.panes}
        if args[:2] == ("workspace", "list"):
            return {"workspaces": [{"workspace_id": "w1"}]}
        if args[:2] == ("pane", "rename"):
            return {}
        return {}

    def write_squad(self, state):
        hj.save_squad(self.root, state)
        return state

    def write_pending_worker(self, phase="start", prompt_attempted=False):
        lead_task = hj.persist_task(self.root, "abc", "abc-lead", "lead task")
        worker_task = hj.persist_task(self.root, "abc", "abc-wk-impl", "squad=abc\nrole=impl\nworker task")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {
                "abc-lead": {
                    "type": "opencode", "dir": str(self.root), "model": "", "active": True,
                    "task_file": lead_task, "label": f"{self.honjin}:abc-lead",
                },
                "abc-wk-impl": {
                    "type": "antigravity", "dir": str(self.root), "model": "", "active": True,
                    "task_file": worker_task, "label": f"{self.honjin}:abc-wk-impl",
                    "pane_id_last": "p-worker", "startup_pending": True, "startup_phase": phase,
                    "startup_prompt_attempted": prompt_attempted,
                },
            },
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = [
            {"pane_id": "p-lead", "label": f"{self.honjin}:abc-lead", "cwd": str(self.root),
             "agent_status": "idle"},
            {"pane_id": "p-worker", "label": f"{self.honjin}:abc-wk-impl", "cwd": str(self.root),
             "agent_status": "blocked"},
        ]

    def test_reconcile_reports_pane_missing_and_dead_agent(self):
        task = self.root / ".honjin" / "pmo" / "prompts" / "abc-lead.md"
        task.write_text("do it\n")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {
                "abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                             "task_file": str(task.relative_to(self.root))},
                "abc-wk-impl": {"type": "claude-code", "dir": str(self.root), "model": "m", "active": True,
                                "task_file": str(task.relative_to(self.root))},
            },
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = [{"pane_id": "p1", "label": f"{self.honjin}:abc-lead", "cwd": str(self.root),
                       "agent_status": "dead"}]
        rows = hj.reconcile_state(self.root)
        by = {r["member"]: r for r in rows}
        self.assertEqual(by["abc-lead"]["status"], "agent_missing_or_dead")
        self.assertEqual(by["abc-wk-impl"]["status"], "pane_missing")
        # metadata refreshed
        state = hj.load_squad(self.root, "abc")
        self.assertEqual(state["members"]["abc-lead"]["last_seen_status"], "dead")

    def test_reconcile_alive(self):
        task = self.root / ".honjin" / "pmo" / "prompts" / "abc-lead.md"
        task.write_text("do it\n")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {"abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                                     "task_file": str(task.relative_to(self.root))}},
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = [{"pane_id": "p1", "label": f"{self.honjin}:abc-lead", "cwd": str(self.root),
                       "agent_status": "working"}]
        rows = hj.reconcile_state(self.root)
        self.assertEqual(rows[0]["status"], "alive")

    def test_resume_dry_run_does_not_spawn(self):
        task = self.root / ".honjin" / "pmo" / "prompts" / "abc-lead.md"
        task.write_text("do it\n")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {"abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                                     "task_file": str(task.relative_to(self.root))}},
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = []
        with mock.patch.object(hj, "spawn", side_effect=AssertionError("should not spawn")):
            with mock.patch.object(sys, "argv", ["hj.py", "resume", "abc"]):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    hj.main()
        self.assertIn("dry-run", out.getvalue())

    def test_resume_explicit_dry_run_flag_does_not_spawn(self):
        task = self.root / ".honjin" / "pmo" / "prompts" / "abc-lead.md"
        task.write_text("do it\n")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {"abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                                     "task_file": str(task.relative_to(self.root))}},
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = []
        with mock.patch.object(hj, "spawn", side_effect=AssertionError("should not spawn")):
            with mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--dry-run"]):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    hj.main()
        self.assertIn("resume plan:", out.getvalue())
        self.assertIn("dry-run", out.getvalue())

    def test_resume_dry_run_and_yes_are_mutually_exclusive(self):
        with mock.patch.object(hj, "spawn", side_effect=AssertionError("should not spawn")):
            with mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--dry-run", "--yes"]):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as cm:
                        hj.main()
        self.assertEqual(cm.exception.code, 2)

    def test_resume_yes_spawns_only_dead_members(self):
        task = self.root / ".honjin" / "pmo" / "prompts" / "abc-lead.md"
        task.write_text("lead task\n")
        wtask = self.root / ".honjin" / "pmo" / "prompts" / "abc-wk-impl.md"
        wtask.write_text("worker task\n")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {
                "abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                             "task_file": str(task.relative_to(self.root)), "label": f"{self.honjin}:abc-lead"},
                "abc-wk-impl": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                                "task_file": str(wtask.relative_to(self.root)), "label": f"{self.honjin}:abc-wk-impl"},
            },
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        # lead alive, worker missing
        self.panes = [{"pane_id": "p1", "label": f"{self.honjin}:abc-lead", "cwd": str(self.root),
                       "agent_status": "idle"}]
        spawned = []

        def fake_spawn(root, name, agent_type, project, anchor, split, model, prompt):
            spawned.append((name, anchor, split, prompt))
            self.panes.append({"pane_id": "p-new", "label": f"{self.honjin}:{name}", "cwd": str(self.root), "agent_status": "idle"})
            return "p-new"

        with mock.patch.object(hj, "spawn", side_effect=fake_spawn), \
             mock.patch.object(hj, "record_spawned_member") as rec, \
             mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--yes"]), \
             contextlib.redirect_stdout(io.StringIO()):
            hj.main()
        self.assertEqual([s[0] for s in spawned], ["abc-wk-impl"])
        # lead was alive at plan time and must not be spawned
        self.assertNotIn("abc-lead", [s[0] for s in spawned])
        rec.assert_called_once()

    def test_resume_dry_run_shows_pending_blocked_pane_without_spawning(self):
        self.write_pending_worker()
        with mock.patch.object(hj, "spawn", side_effect=AssertionError("should not spawn")), \
                mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--dry-run", "--member", "abc-wk-impl"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            hj.main()
        text = out.getvalue()
        self.assertIn("status=startup_pending", text)
        self.assertIn("pane_id=p-worker", text)
        self.assertIn("user must resolve", text)

    def test_resume_continues_pending_start_in_same_blocked_pane_once(self):
        self.write_pending_worker()
        with mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--yes", "--member", "abc-wk-impl"]), \
                contextlib.redirect_stdout(io.StringIO()):
            hj.main()

        self.assertEqual([cmd[2] for cmd in self.commands], ["start", "prompt"])
        self.assertEqual(self.commands[0][self.commands[0].index("--pane") + 1], "p-worker")
        self.assertFalse(any(call[:2] == ("pane", "split") for call in self.herdr_calls))
        worker = hj.load_squad(self.root, "abc")["members"]["abc-wk-impl"]
        self.assertFalse(worker.get("startup_pending", False))

    def test_resume_pending_start_in_idle_pane_sends_prompt_without_restarting(self):
        for status in ("idle", "working", "done"):
            with self.subTest(agent_status=status):
                self.write_pending_worker()
                self.commands.clear()
                self.herdr_calls.clear()
                self.panes[1]["agent_status"] = status
                with mock.patch.object(sys, "argv", [
                    "hj.py", "resume", "abc", "--yes", "--member", "abc-wk-impl",
                ]), mock.patch.object(hj, "approve_workspace_trust") as approve, \
                        contextlib.redirect_stdout(io.StringIO()):
                    hj.main()

                self.assertEqual([cmd[2] for cmd in self.commands], ["prompt"])
                self.assertEqual(self.commands[0][3], "p-worker")
                self.assertEqual(len([cmd for cmd in self.commands if cmd[2] == "prompt"]), 1)
                self.assertFalse(any(call[:2] == ("pane", "split") for call in self.herdr_calls))
                approve.assert_not_called()
                worker = hj.load_squad(self.root, "abc")["members"]["abc-wk-impl"]
                self.assertFalse(worker.get("startup_pending", False))

    def test_ambiguous_prompt_is_not_retried_without_explicit_retry(self):
        self.write_pending_worker(phase="prompt", prompt_attempted=True)
        with mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--yes", "--member", "abc-wk-impl"]), \
                contextlib.redirect_stdout(io.StringIO()):
            hj.main()
        self.assertEqual(self.commands, [])
        self.assertTrue(hj.load_squad(self.root, "abc")["members"]["abc-wk-impl"]["startup_pending"])

    def test_explicit_prompt_retry_failure_stays_pending_and_reuses_pane(self):
        self.write_pending_worker(phase="prompt", prompt_attempted=True)

        def fail_prompt(cmd, **kwargs):
            self.commands.append([str(c) for c in cmd])
            if cmd[:3] == ["herdr", "agent", "prompt"]:
                return subprocess.CompletedProcess(cmd, 1, "", "untrusted diagnostic")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(hj, "run", side_effect=fail_prompt), \
                mock.patch.object(sys, "argv", [
                    "hj.py", "resume", "abc", "--member", "abc-wk-impl",
                    "--retry-prompt", "--yes",
                ]), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                hj.main()

        self.assertEqual([cmd[2] for cmd in self.commands], ["prompt"])
        self.assertEqual(self.commands[0][3], "p-worker")
        self.assertFalse(any(call[:2] == ("pane", "split") for call in self.herdr_calls))
        worker = hj.load_squad(self.root, "abc")["members"]["abc-wk-impl"]
        self.assertTrue(worker["startup_pending"])
        self.assertTrue(worker["startup_prompt_attempted"])

    def test_explicit_prompt_retry_success_clears_pending(self):
        self.write_pending_worker(phase="prompt", prompt_attempted=True)
        with mock.patch.object(sys, "argv", [
            "hj.py", "resume", "abc", "--member", "abc-wk-impl",
            "--retry-prompt", "--yes",
        ]), contextlib.redirect_stdout(io.StringIO()):
            hj.main()
        self.assertEqual([cmd[2] for cmd in self.commands], ["prompt"])
        worker = hj.load_squad(self.root, "abc")["members"]["abc-wk-impl"]
        self.assertFalse(worker.get("startup_pending", False))

    def run_recreated_workspace_resume(
        self, pane_list, foreign_lead=False, resume_worker=True, workspace_root=None
    ):
        workdir = self.root / "recreated-workdir"
        task_file = hj.persist_task(self.root, "abc", "abc-lead", "lead task")
        members = {
            "abc-lead": {
                "type": "opencode", "dir": str(workdir), "model": "", "active": True,
                "task_file": task_file, "label": f"{self.honjin}:abc-lead",
            },
        }
        if foreign_lead and resume_worker:
            worker_task = hj.persist_task(self.root, "abc", "abc-wk-impl", "worker task")
            members["abc-lead"]["dir"] = str(self.root)
            members["abc-wk-impl"] = {
                "type": "opencode", "dir": str(workdir), "model": "", "active": True,
                "task_file": worker_task, "label": f"{self.honjin}:abc-wk-impl",
            }
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": members,
            "workdir": str(workdir), "branch": "", "reports": [], "workspace": "w1",
        })
        if foreign_lead:
            self.panes = [{
                "pane_id": "p-old-lead", "label": f"{self.honjin}:abc-lead",
                "cwd": str(self.root), "agent_status": "idle", "workspace_id": "w1",
            }]
        calls = []
        created = {"workspace": False}

        def fake_herdr(*args):
            calls.append(args)
            if args[:2] == ("workspace", "list"):
                if not created["workspace"]:
                    return {"workspaces": []}
                workspace = {"workspace_id": "w2"}
                if workspace_root:
                    workspace["root_pane_id"] = workspace_root
                return {"workspaces": [workspace]}
            if args[:2] == ("workspace", "create"):
                created["workspace"] = True
                return {"workspace": {"workspace_id": "w2"}}
            if args[:2] == ("pane", "list"):
                if args[-1] == "w1":
                    raise hj.Fail("workspace_not_found")
                return {"panes": pane_list if args[-1] == "w2" else []}
            return {}

        spawned = []

        def fake_spawn(root, name, agent_type, project, anchor, split, model, prompt):
            spawned.append((name, anchor))
            return "p-new"

        err = io.StringIO()
        with mock.patch.object(hj, "herdr", side_effect=fake_herdr), \
                mock.patch.object(hj, "spawn", side_effect=fake_spawn), \
                mock.patch.object(hj, "record_spawned_member"), \
                mock.patch.object(sys, "argv", [
                    "hj.py", "resume", "abc", "--yes", "--recreate-workspace",
                ]), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                hj.main()
                error = None
            except SystemExit as exc:
                error = exc
        return calls, spawned, error, err.getvalue()

    def test_resume_recreated_workspace_uses_target_workspace_pane_as_anchor(self):
        calls, spawned, error, _stderr = self.run_recreated_workspace_resume([
            {"pane_id": "p-foreign", "workspace_id": "w-other"},
            {"pane_id": "p-anchor", "workspace_id": "w2"},
        ])

        self.assertIsNone(error)
        self.assertEqual(spawned, [("abc-lead", "p-anchor")])
        self.assertIn(("pane", "list", "--workspace", "w2"), calls)
        self.assertNotIn(("pane", "list"), calls)

    def test_resume_recreated_workspace_ignores_foreign_same_label_lead_pane(self):
        calls, spawned, error, _stderr = self.run_recreated_workspace_resume(
            [{"pane_id": "p-anchor", "workspace_id": "w2"}],
            foreign_lead=True,
        )

        self.assertIsNone(error)
        self.assertEqual(
            spawned, [("abc-lead", "p-anchor"), ("abc-wk-impl", "p-anchor")]
        )
        self.assertIn(("pane", "list", "--workspace", "w2"), calls)
        self.assertNotIn(("pane", "list"), calls)

    def test_resume_recreated_workspace_restarts_lead_missing_from_target_workspace(self):
        calls, spawned, error, _stderr = self.run_recreated_workspace_resume(
            [{"pane_id": "p-new-root", "workspace_id": "w2"}],
            foreign_lead=True,
            resume_worker=False,
            workspace_root="p-new-root",
        )

        self.assertIsNone(error)
        self.assertEqual(spawned, [("abc-lead", "p-new-root")])
        self.assertNotIn(("pane", "list", "--workspace", "w1"), calls)
        self.assertIn(("pane", "list", "--workspace", "w2"), calls)
        self.assertNotIn(("pane", "list"), calls)

    def test_resume_pending_pane_outside_recreated_workspace_is_not_reused(self):
        workdir = self.root / "recreated-workdir"
        task_file = hj.persist_task(
            self.root, "abc", "abc-wk-impl", "squad=abc\nrole=impl\nworker task"
        )
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {
                "abc-wk-impl": {
                    "type": "antigravity", "dir": str(workdir), "model": "", "active": True,
                    "task_file": task_file, "label": f"{self.honjin}:abc-wk-impl",
                    "pane_id_last": "p-old-pending", "startup_pending": True,
                    "startup_phase": "start", "startup_prompt_attempted": False,
                },
            },
            "workdir": str(workdir), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = [{
            "pane_id": "p-old-pending", "label": f"{self.honjin}:abc-wk-impl",
            "cwd": str(self.root), "agent_status": "idle", "workspace_id": "w1",
        }]
        calls = []
        created = {"workspace": False}

        def fake_herdr(*args):
            calls.append(args)
            if args[:2] == ("workspace", "list"):
                return {
                    "workspaces": [
                        {"workspace_id": "w2", "root_pane_id": "p-anchor"}
                    ] if created["workspace"] else []
                }
            if args[:2] == ("workspace", "create"):
                created["workspace"] = True
                return {"workspace": {"workspace_id": "w2"}}
            if args[:2] == ("pane", "list"):
                if args[-1] == "w1":
                    raise hj.Fail("workspace_not_found")
                return {"panes": [{"pane_id": "p-anchor", "workspace_id": "w2"}]
                        if args[-1] == "w2" else []}
            if args[:2] == ("pane", "split"):
                return {"pane": {"pane_id": "p-replacement"}}
            if args[:2] == ("pane", "rename"):
                return {}
            return {}

        with mock.patch.object(hj, "herdr", side_effect=fake_herdr), \
                mock.patch.object(hj, "record_spawned_member"), \
                mock.patch.object(sys, "argv", [
                    "hj.py", "resume", "abc", "--yes", "--recreate-workspace",
                ]), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            hj.main()

        self.assertNotIn(("pane", "list", "--workspace", "w1"), calls)
        self.assertIn(("pane", "list", "--workspace", "w2"), calls)
        self.assertNotIn(("pane", "list"), calls)
        self.assertIn(("pane", "split", "p-anchor", "--direction", "down", "--no-focus",
                       "--cwd", str(workdir)), calls)
        self.assertEqual([cmd[2] for cmd in self.commands], ["start", "prompt"])
        self.assertEqual(self.commands[0][self.commands[0].index("--pane") + 1], "p-replacement")
        self.assertEqual(self.commands[1][3], "p-replacement")
        self.assertNotIn("p-old-pending", self.commands[1])
        worker = hj.load_squad(self.root, "abc")["members"]["abc-wk-impl"]
        self.assertFalse(worker.get("startup_pending", False))

    def test_resume_without_recreation_fails_when_workspace_is_missing(self):
        self.write_pending_worker()
        calls = []

        def fake_herdr(*args):
            calls.append(args)
            if args[:2] == ("workspace", "list"):
                return {"workspaces": []}
            return {}

        with mock.patch.object(hj, "herdr", side_effect=fake_herdr), \
                mock.patch.object(hj, "spawn", side_effect=AssertionError("must not spawn")), \
                mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--yes"]), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                hj.main()

        self.assertIn(("workspace", "list"), calls)
        self.assertNotIn(("pane", "list", "--workspace", "w1"), calls)
        self.assertNotIn(("pane", "list"), calls)
        self.assertEqual(self.commands, [])

    def test_recreate_missing_workspace_blocks_ambiguous_prompt_without_side_effects(self):
        self.write_pending_worker(phase="prompt", prompt_attempted=True)
        calls = []

        def fake_herdr(*args):
            calls.append(args)
            if args[:2] == ("workspace", "list"):
                return {"workspaces": []}
            raise AssertionError(f"unexpected herdr call: {args}")

        spawn = mock.Mock(side_effect=AssertionError("must not spawn"))
        with mock.patch.object(hj, "herdr", side_effect=fake_herdr), \
                mock.patch.object(hj, "spawn", spawn), \
                mock.patch.object(sys, "argv", [
                    "hj.py", "resume", "abc", "--yes", "--recreate-workspace",
                ]), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                hj.main()

        self.assertEqual(calls, [("workspace", "list")])
        spawn.assert_not_called()
        self.assertEqual(self.commands, [])
        before = {
            "startup_pending": True,
            "startup_phase": "prompt",
            "startup_prompt_attempted": True,
        }
        worker = hj.load_squad(self.root, "abc")["members"]["abc-wk-impl"]
        self.assertEqual({key: worker.get(key) for key in before}, before)

    def test_resume_recreated_workspace_fails_without_valid_workspace_pane(self):
        calls, spawned, error, stderr = self.run_recreated_workspace_resume([
            {}, {"pane_id": "  "}, {"pane_id": "p-foreign", "workspace_id": "w-other"},
        ])

        self.assertIsNotNone(error)
        self.assertEqual(spawned, [])
        self.assertIn(("pane", "list", "--workspace", "w2"), calls)
        self.assertIn("no live lead pane and no reusable herdr workspace", stderr)

    def test_retry_prompt_requires_explicit_yes_and_single_member(self):
        for argv in (
            ["hj.py", "resume", "abc", "--retry-prompt"],
            ["hj.py", "resume", "abc", "--retry-prompt", "--yes"],
        ):
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    hj.main()

    def test_init_warns_but_does_not_restart(self):
        task = self.root / ".honjin" / "pmo" / "prompts" / "abc-lead.md"
        task.write_text("do it\n")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {"abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                                     "task_file": str(task.relative_to(self.root))}},
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        # pm pane exists for init
        self.panes = [{"pane_id": "p0", "label": f"{self.honjin}:pm", "cwd": str(self.root), "agent_status": "idle"}]
        with mock.patch.object(hj, "require_all"), \
             mock.patch.object(hj, "is_git", return_value=False), \
             mock.patch.object(hj, "spawn", side_effect=AssertionError("must not auto-restart")), \
             mock.patch.object(sys, "argv", ["hj.py", "init"]), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            hj.main()
        text = out.getvalue()
        self.assertIn("no auto-restart", text)
        self.assertIn("hj.py resume abc --dry-run", text)

    def test_backward_compat_old_state_without_task_file(self):
        # old state shape has no task_file/metadata
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {"abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True, "since": "2026-01-01 00:00"}},
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = []
        rows = hj.reconcile_state(self.root)
        self.assertEqual(rows[0]["status"], "pane_missing")
        # no crash; state still loadable
        state = hj.load_squad(self.root, "abc")
        self.assertEqual(state["members"]["abc-lead"]["type"], "opencode")

    def test_resume_yes_rejects_when_role_lock_held(self):
        task = self.root / ".honjin" / "pmo" / "prompts" / "abc-lead.md"
        task.write_text("lead task\n")
        wtask = self.root / ".honjin" / "pmo" / "prompts" / "abc-wk-impl.md"
        wtask.write_text("worker task\n")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {
                "abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                             "task_file": str(task.relative_to(self.root)), "label": f"{self.honjin}:abc-lead"},
                "abc-wk-impl": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                                "task_file": str(wtask.relative_to(self.root)), "label": f"{self.honjin}:abc-wk-impl"},
            },
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = [{"pane_id": "p1", "label": f"{self.honjin}:abc-lead", "cwd": str(self.root),
                       "agent_status": "idle"}]
        err = io.StringIO()
        with hj.role_lock(self.root, f"{self.honjin}:abc-wk-impl"):
            with mock.patch.object(hj, "spawn", side_effect=AssertionError("should not spawn")), \
                 mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--yes"]), \
                 contextlib.redirect_stdout(io.StringIO()), \
                 contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as cm:
                    hj.main()
        self.assertNotEqual(cm.exception.code, 0)
        self.assertIn("already being claimed", err.getvalue())

    def test_resume_yes_acquires_role_lock_before_squad_lock(self):
        task = self.root / ".honjin" / "pmo" / "prompts" / "abc-lead.md"
        task.write_text("lead task\n")
        wtask = self.root / ".honjin" / "pmo" / "prompts" / "abc-wk-impl.md"
        wtask.write_text("worker task\n")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {
                "abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                             "task_file": str(task.relative_to(self.root)), "label": f"{self.honjin}:abc-lead"},
                "abc-wk-impl": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                                "task_file": str(wtask.relative_to(self.root)), "label": f"{self.honjin}:abc-wk-impl"},
            },
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = [{"pane_id": "p1", "label": f"{self.honjin}:abc-lead", "cwd": str(self.root),
                       "agent_status": "idle"}]

        orig_role_lock = hj.role_lock
        orig_squad_lock = hj.squad_lock
        held_role = []
        held_squad = []
        events = []
        role_while_squad = []

        @contextlib.contextmanager
        def spy_role_lock(root, label):
            if held_squad:
                role_while_squad.append(label)
            with orig_role_lock(root, label):
                held_role.append(label)
                events.append(("role_enter", label))
                try:
                    yield
                finally:
                    events.append(("role_exit", label))
                    held_role.pop()

        @contextlib.contextmanager
        def spy_squad_lock(root, squad):
            with orig_squad_lock(root, squad):
                held_squad.append(squad)
                events.append(("squad_enter", squad))
                try:
                    yield
                finally:
                    events.append(("squad_exit", squad))
                    held_squad.pop()

        def fake_spawn(root, name, agent_type, project, anchor, split, model, prompt):
            self.assertIn(f"{self.honjin}:{name}", held_role)
            self.assertEqual(held_squad, [])
            self.panes.append({"pane_id": "p-new", "label": f"{self.honjin}:{name}", "cwd": str(self.root), "agent_status": "idle"})
            return "p-new"

        with mock.patch.object(hj, "role_lock", side_effect=spy_role_lock), \
             mock.patch.object(hj, "squad_lock", side_effect=spy_squad_lock), \
             mock.patch.object(hj, "spawn", side_effect=fake_spawn), \
             mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--yes"]), \
             contextlib.redirect_stdout(io.StringIO()):
            hj.main()

        role_label = f"{self.honjin}:abc-wk-impl"
        self.assertEqual(role_while_squad, [])
        self.assertIn(("role_enter", role_label), events)
        self.assertIn(("squad_enter", "abc"), events)
        first_squad_exit = events.index(("squad_exit", "abc"))
        role_enter = events.index(("role_enter", role_label))
        role_exit = events.index(("role_exit", role_label))
        self.assertLess(first_squad_exit, role_enter)
        inside_role = events[role_enter + 1:role_exit]
        self.assertIn(("squad_enter", "abc"), inside_role)

    def test_resume_does_not_duplicate_squad_or_role_lines(self):
        # Case A: prompts saved via persist_task already contain squad=abc (and role=impl for worker).
        lead_tf = hj.persist_task(self.root, "abc", "abc-lead", "squad=abc\nlead body")
        worker_tf = hj.persist_task(self.root, "abc", "abc-wk-impl", "squad=abc\nrole=impl\nworker body")
        self.write_squad({
            "squad": "abc", "mission": "m", "status": "working", "created": "2026-01-01 00:00",
            "goals": [{"text": "g", "done": False}], "note": "", "waiting_on_user": "",
            "members": {
                "abc-lead": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                             "task_file": lead_tf, "label": f"{self.honjin}:abc-lead"},
                "abc-wk-impl": {"type": "opencode", "dir": str(self.root), "model": "", "active": True,
                                "task_file": worker_tf, "label": f"{self.honjin}:abc-wk-impl"},
            },
            "workdir": str(self.root), "branch": "", "reports": [], "workspace": "w1",
        })
        self.panes = []
        prompts_a = {}

        def fake_spawn_a(root, name, agent_type, project, anchor, split, model, prompt):
            prompts_a[name] = prompt
            return f"p-{name}"

        with mock.patch.object(hj, "resume_anchor", return_value=("p-root", "v", "workspace-root")), \
             mock.patch.object(hj, "spawn", side_effect=fake_spawn_a), \
             mock.patch.object(hj, "record_spawned_member"), \
             mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--yes"]), \
             contextlib.redirect_stdout(io.StringIO()):
            hj.main()

        self.assertEqual(prompts_a["abc-lead"].splitlines().count("squad=abc"), 1)
        self.assertIn("lead body", prompts_a["abc-lead"])
        self.assertEqual(prompts_a["abc-wk-impl"].splitlines().count("squad=abc"), 1)
        self.assertEqual(prompts_a["abc-wk-impl"].splitlines().count("role=impl"), 1)
        self.assertIn("worker body", prompts_a["abc-wk-impl"])

        # Case B: legacy prompts without squad= or role= still receive them once.
        (self.root / lead_tf).write_text("lead legacy\n")
        (self.root / worker_tf).write_text("worker legacy\n")
        prompts_b = {}

        def fake_spawn_b(root, name, agent_type, project, anchor, split, model, prompt):
            prompts_b[name] = prompt
            return f"p-{name}"

        with mock.patch.object(hj, "resume_anchor", return_value=("p-root", "v", "workspace-root")), \
             mock.patch.object(hj, "spawn", side_effect=fake_spawn_b), \
             mock.patch.object(hj, "record_spawned_member"), \
             mock.patch.object(sys, "argv", ["hj.py", "resume", "abc", "--yes"]), \
             contextlib.redirect_stdout(io.StringIO()):
            hj.main()

        self.assertEqual(prompts_b["abc-lead"].splitlines().count("squad=abc"), 1)
        self.assertIn("lead legacy", prompts_b["abc-lead"])
        self.assertEqual(prompts_b["abc-wk-impl"].splitlines().count("squad=abc"), 1)
        self.assertEqual(prompts_b["abc-wk-impl"].splitlines().count("role=impl"), 1)
        self.assertIn("worker legacy", prompts_b["abc-wk-impl"])


class Messaging(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_send_message_uses_herdr_agent_prompt(self):
        pane = {"pane_id": "p9", "label": "honjin:abc-lead", "cwd": str(self.root)}
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append([str(part) for part in cmd])
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(hj, "labeled", return_value=pane), mock.patch.object(
            hj, "run", side_effect=fake_run
        ):
            hj.send_message(self.root, "abc-lead", "body", "pm")

        self.assertEqual(calls, [["herdr", "agent", "prompt", "p9", "from: pm\nbody"]])

    def test_send_message_fails_without_a_pane(self):
        with mock.patch.object(hj, "labeled", return_value=None), self.assertRaisesRegex(
            hj.Fail, "there is no abc-lead pane"
        ):
            hj.send_message(self.root, "abc-lead", "body", "pm")

    def test_sender_name_comes_from_the_pane_label(self):
        pane = {"pane": {"pane_id": "p9", "label": f"{hj.honjin_name(self.root)}:abc-wk-impl"}}
        with mock.patch.dict(os.environ, {"HERDR_PANE_ID": "p9"}), mock.patch.object(
            hj, "herdr", return_value=pane
        ):
            self.assertEqual(hj.sender_name(self.root), "abc-wk-impl")


class MessageQueue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.honjin = hj.honjin_name(self.root)

    def make_pane(self, role, pane_id="p1", status="idle", focused=False):
        return {
            "pane_id": pane_id,
            "label": hj.member_label(self.honjin, role),
            "cwd": str(self.root),
            "agent_status": status,
            "focused": focused,
        }

    def run_cli(self, *argv, stdin_text=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        stdin_ctx = (
            mock.patch.object(sys, "stdin", io.StringIO(stdin_text))
            if stdin_text is not None
            else contextlib.nullcontext()
        )
        with mock.patch.object(hj, "project_root", return_value=self.root), \
                mock.patch.object(sys, "argv", ["hj.py", *argv]), \
                stdin_ctx, \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            try:
                hj.main()
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
        return code, stdout.getvalue(), stderr.getvalue()

    def test_fast_path_delivery_and_cli_output(self):
        pane = self.make_pane("abc-lead", "p1", status="idle", focused=False)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append([str(c) for c in cmd])
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(hj, "labeled", return_value=pane), \
                mock.patch.object(hj, "sender_name", return_value="pm"), \
                mock.patch.object(hj, "run", side_effect=fake_run), \
                mock.patch.object(hj, "start_queue_drainer") as mock_drainer:
            code, out, err = self.run_cli("send", "abc-lead", "--body", "hello")

        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "sent to abc-lead")
        self.assertEqual(calls, [["herdr", "agent", "prompt", "p1", "from: pm\nhello"]])
        self.assertFalse(hj.has_pending_queue(self.root))
        mock_drainer.assert_not_called()

    def test_blocked_queues_and_delivers_when_idle(self):
        blocked_pane = self.make_pane("abc-lead", "p1", status="blocked", focused=False)
        idle_pane = self.make_pane("abc-lead", "p1", status="idle", focused=False)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append([str(c) for c in cmd])
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(hj, "labeled", return_value=blocked_pane), \
                mock.patch.object(hj, "sender_name", return_value="pm"), \
                mock.patch.object(hj, "run", side_effect=fake_run), \
                mock.patch.object(hj, "start_queue_drainer", return_value=True) as mock_drainer:
            code, out, err = self.run_cli("send", "abc-lead", "--body", "queued msg")

        self.assertEqual(code, 0, err)
        self.assertRegex(out.strip(), r"^queued for abc-lead \(id=[^,]+, reason=blocked\)$")
        self.assertEqual(calls, [])
        mock_drainer.assert_called_once_with(self.root)
        self.assertTrue(hj.has_pending_queue(self.root, "abc-lead"))

        with mock.patch.object(hj, "panes", return_value=[blocked_pane]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", side_effect=fake_run):
            res1 = hj.drain_queue_once(self.root)
        self.assertEqual(res1, {"delivered": 0, "deferred": 1, "failed": 0, "pending": 1})
        self.assertEqual(calls, [])

        with mock.patch.object(hj, "panes", return_value=[idle_pane]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", side_effect=fake_run):
            res2 = hj.drain_queue_once(self.root)
        self.assertEqual(res2, {"delivered": 1, "deferred": 0, "failed": 0, "pending": 0})
        self.assertEqual(calls, [["herdr", "agent", "prompt", "p1", "from: pm\nqueued msg"]])
        self.assertFalse(hj.has_pending_queue(self.root))

    def test_agent_blocked_fallback_and_no_queue_failure(self):
        pane = self.make_pane("abc-lead", "p1", status="idle", focused=False)

        def fail_agent_blocked(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, "", "error: agent_blocked waiting for user")

        with mock.patch.object(hj, "labeled", return_value=pane), \
                mock.patch.object(hj, "run", side_effect=fail_agent_blocked), \
                mock.patch.object(hj, "start_queue_drainer", return_value=True) as mock_drainer:
            res = hj.send_message(self.root, "abc-lead", "hello", "pm")

        self.assertEqual(res["status"], "queued")
        self.assertEqual(res["reason"], "agent_blocked")
        mock_drainer.assert_called_once_with(self.root)

        with mock.patch.object(hj, "labeled", return_value=pane), \
                mock.patch.object(hj, "run", side_effect=fail_agent_blocked):
            with self.assertRaisesRegex(hj.Fail, "could not send to abc-lead"):
                hj.send_message(self.root, "abc-lead", "hello", "pm", no_queue=True)

    def test_working_status_delivers_when_not_focused(self):
        working_pane = self.make_pane("abc-wk-impl", "p2", status="working", focused=False)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append([str(c) for c in cmd])
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(hj, "labeled", return_value=working_pane), \
                mock.patch.object(hj, "run", side_effect=fake_run), \
                mock.patch.object(hj, "start_queue_drainer") as mock_drainer:
            res = hj.send_message(self.root, "abc-wk-impl", "direct while working", "abc-lead")

        self.assertEqual(res, {"status": "sent", "to": "abc-wk-impl"})
        self.assertEqual(calls, [["herdr", "agent", "prompt", "p2", "from: abc-lead\ndirect while working"]])
        mock_drainer.assert_not_called()

        # Also test drain_queue_once delivers to working unfocused pane
        calls.clear()
        hj.enqueue_message(self.root, "abc-wk-impl", "queued while working", "abc-lead")
        with mock.patch.object(hj, "panes", return_value=[working_pane]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", side_effect=fake_run):
            drained = hj.drain_queue_once(self.root)
        self.assertEqual(drained, {"delivered": 1, "deferred": 0, "failed": 0, "pending": 0})
        self.assertEqual(calls, [["herdr", "agent", "prompt", "p2", "from: abc-lead\nqueued while working"]])

    def test_focused_quiet_window_typing_reset_and_delivery(self):
        focused_pane = self.make_pane("abc-lead", "p1", status="working", focused=True)
        now = [1000.0]
        screen_outputs = ["screen A", "screen B", "screen B", "screen B"]
        prompts = []

        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["herdr", "pane", "read"]:
                out = screen_outputs.pop(0) if screen_outputs else "screen B"
                if out is None:
                    return subprocess.CompletedProcess(cmd, 1, "", "read error")
                return subprocess.CompletedProcess(cmd, 0, out, "")
            if cmd[:3] == ["herdr", "agent", "prompt"]:
                prompts.append(cmd[4])
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected cmd: {cmd}")

        with mock.patch.object(hj, "labeled", return_value=focused_pane), \
                mock.patch.object(hj, "start_queue_drainer"):
            res = hj.send_message(self.root, "abc-lead", "wait for quiet", "pm")
        self.assertEqual(res["reason"], "focused")

        screen_state = {}
        with mock.patch.object(hj, "panes", return_value=[focused_pane]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", side_effect=fake_run):
            # t=1000: first sample ("screen A") -> record baseline and defer
            r1 = hj.drain_queue_once(self.root, screen_state=screen_state, quiet_seconds=4.0, now_fn=lambda: now[0])
            self.assertEqual(r1["deferred"], 1)
            # t=1002: changed ("screen B") -> reset timer, reason="typing"
            now[0] = 1002.0
            r2 = hj.drain_queue_once(self.root, screen_state=screen_state, quiet_seconds=4.0, now_fn=lambda: now[0])
            self.assertEqual(r2["deferred"], 1)
            item = hj._load_queue_items(hj.queue_dir(self.root))[0]
            self.assertEqual(item["last_reason"], "typing")
            # t=1005: unchanged for 3s (< 4.0s) -> still deferred
            now[0] = 1005.0
            r3 = hj.drain_queue_once(self.root, screen_state=screen_state, quiet_seconds=4.0, now_fn=lambda: now[0])
            self.assertEqual(r3["deferred"], 1)
            self.assertEqual(prompts, [])
            # t=1006.1: unchanged for 4.1s (>= 4.0s) -> delivered
            now[0] = 1006.1
            r4 = hj.drain_queue_once(self.root, screen_state=screen_state, quiet_seconds=4.0, now_fn=lambda: now[0])
            self.assertEqual(r4, {"delivered": 1, "deferred": 0, "failed": 0, "pending": 0})
            self.assertEqual(prompts, ["from: pm\nwait for quiet"])

        # Also test read error resets timer
        screen_state.clear()
        hj.enqueue_message(self.root, "abc-lead", "after read error", "pm", now_fn=lambda: 2000.0)
        outputs = ["ok", None, "ok", "ok"]
        prompts.clear()

        def fake_run_err(cmd, **kwargs):
            if cmd[:3] == ["herdr", "pane", "read"]:
                val = outputs.pop(0)
                if val is None:
                    return subprocess.CompletedProcess(cmd, 1, "", "err")
                return subprocess.CompletedProcess(cmd, 0, val, "")
            prompts.append(cmd[4])
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(hj, "panes", return_value=[focused_pane]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", side_effect=fake_run_err):
            hj.drain_queue_once(self.root, screen_state=screen_state, quiet_seconds=4.0, now_fn=lambda: 2000.0)
            hj.drain_queue_once(self.root, screen_state=screen_state, quiet_seconds=4.0, now_fn=lambda: 2002.0)
            self.assertNotIn("p1", screen_state)
            hj.drain_queue_once(self.root, screen_state=screen_state, quiet_seconds=4.0, now_fn=lambda: 2004.0)
            hj.drain_queue_once(self.root, screen_state=screen_state, quiet_seconds=4.0, now_fn=lambda: 2008.1)
            self.assertEqual(prompts, ["from: pm\nafter read error"])

    def test_fifo_ordering_per_recipient(self):
        lead_blocked = self.make_pane("abc-lead", "p1", status="blocked")
        lead_idle = self.make_pane("abc-lead", "p1", status="idle")
        worker_idle = self.make_pane("abc-wk-impl", "p2", status="idle")

        # Enqueue first message for abc-lead, then send_message to abc-lead even when idle -> queued_ahead
        m1 = hj.enqueue_message(self.root, "abc-lead", "first", "pm", now_fn=lambda: 100.0)
        with mock.patch.object(hj, "labeled", return_value=lead_idle), \
                mock.patch.object(hj, "start_queue_drainer"):
            res = hj.send_message(self.root, "abc-lead", "second", "pm")
        self.assertEqual(res["reason"], "queued_ahead")
        m3 = hj.enqueue_message(self.root, "abc-wk-impl", "for worker", "abc-lead", now_fn=lambda: 102.0)

        delivered = []

        def fake_run(cmd, **kwargs):
            delivered.append((cmd[3], cmd[4]))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        # Pass 1: abc-lead is blocked (both m1 and second deferred), abc-wk-impl delivers m3
        with mock.patch.object(hj, "panes", return_value=[lead_blocked, worker_idle]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", side_effect=fake_run):
            r1 = hj.drain_queue_once(self.root, now_fn=lambda: 105.0)
        self.assertEqual(r1, {"delivered": 1, "deferred": 1, "failed": 0, "pending": 2})
        self.assertEqual(delivered, [("p2", "from: abc-lead\nfor worker")])

        # Pass 2: abc-lead is idle -> only oldest message (m1) delivered in this pass
        delivered.clear()
        with mock.patch.object(hj, "panes", return_value=[lead_idle, worker_idle]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", side_effect=fake_run):
            r2 = hj.drain_queue_once(self.root, now_fn=lambda: 106.0)
        self.assertEqual(r2, {"delivered": 1, "deferred": 0, "failed": 0, "pending": 1})
        self.assertEqual(delivered, [("p1", "from: pm\nfirst")])

        # Pass 3: second message delivered
        delivered.clear()
        with mock.patch.object(hj, "panes", return_value=[lead_idle, worker_idle]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", side_effect=fake_run):
            r3 = hj.drain_queue_once(self.root, now_fn=lambda: 107.0)
        self.assertEqual(r3, {"delivered": 1, "deferred": 0, "failed": 0, "pending": 0})
        self.assertEqual(delivered, [("p1", "from: pm\nsecond")])
        self.assertNotEqual(m1["id"], m3["id"])

    def test_timeout_and_missing_pane_move_to_failed(self):
        lead_pane = self.make_pane("abc-lead", "p1", status="blocked")
        with mock.patch.object(hj, "labeled", return_value=lead_pane), \
                mock.patch.object(hj, "start_queue_drainer"), \
                mock.patch("time.time", return_value=1000.0):
            res_default = hj.send_message(self.root, "abc-lead", "ttl 1800", "pm")
            res_custom = hj.send_message(self.root, "abc-wk-impl", "missing pane", "pm", timeout=60.0)

        # Missing pane moves immediately to failed/ on drain
        with mock.patch.object(hj, "panes", return_value=[lead_pane]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root):
            r1 = hj.drain_queue_once(self.root, now_fn=lambda: 1010.0)
        self.assertEqual(r1, {"delivered": 0, "deferred": 1, "failed": 1, "pending": 1})
        failed_items = hj._load_queue_items(hj.queue_failed_dir(self.root))
        self.assertEqual(len(failed_items), 1)
        self.assertEqual(failed_items[0]["id"], res_custom["id"])
        self.assertEqual(failed_items[0]["last_reason"], "pane_gone")

        # After 1800s, default TTL expires and moves to failed/
        with mock.patch.object(hj, "panes", return_value=[lead_pane]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root):
            r2 = hj.drain_queue_once(self.root, now_fn=lambda: 2800.0)
        self.assertEqual(r2, {"delivered": 0, "deferred": 0, "failed": 1, "pending": 0})
        failed_by_id = {i["id"]: i for i in hj._load_queue_items(hj.queue_failed_dir(self.root))}
        self.assertEqual(failed_by_id[res_default["id"]]["last_reason"], "timeout")

    def test_cli_queue_list_flush_and_cancel(self):
        m1 = hj.enqueue_message(self.root, "abc-lead", "body1", "pm", reason="blocked")
        m2 = hj.enqueue_message(self.root, "abc-wk-impl", "body2", "abc-lead", reason="focused")
        failed_item = hj.enqueue_message(self.root, "abc-wk-test", "body3", "abc-lead", reason="blocked")
        hj._move_queue_item_to_failed(self.root, failed_item, "timeout", time.time())

        code, out, err = self.run_cli("queue", "list", "--json")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual([i["id"] for i in payload["pending"]], [m1["id"], m2["id"]])
        self.assertEqual([i["id"] for i in payload["failed"]], [failed_item["id"]])

        code, out, err = self.run_cli("queue", "list")
        self.assertEqual(code, 0, err)
        self.assertIn(m1["id"], out)
        self.assertIn(failed_item["id"], out)

        # Cancel pending m1
        code, out, err = self.run_cli("queue", "cancel", m1["id"])
        self.assertEqual(code, 0, err)
        self.assertIn(f"canceled {m1['id']}", out)
        self.assertFalse(hj.queue_item_path(self.root, m1["id"]).exists())

        # Cancel failed item with --failed
        code, out, err = self.run_cli("queue", "cancel", failed_item["id"], "--failed")
        self.assertEqual(code, 0, err)
        self.assertIn(f"canceled failed {failed_item['id']}", out)
        self.assertFalse(hj.queue_item_path(self.root, failed_item["id"], failed=True).exists())

        # Flush remaining pending item m2
        worker_pane = self.make_pane("abc-wk-impl", "p2", status="idle", focused=False)
        with mock.patch.object(hj, "require_herdr"), \
                mock.patch.object(hj, "panes", return_value=[worker_pane]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            code, out, err = self.run_cli("queue", "flush")
        self.assertEqual(code, 0, err)
        self.assertIn("delivered=1 deferred=0 failed=0 pending=0", out)

        code, out, err = self.run_cli("queue", "list")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "queue is empty")

    def test_single_worker_lock_prevents_duplicate_drainers(self):
        hj.enqueue_message(self.root, "abc-lead", "hello", "pm", now_fn=lambda: 100.0)
        with hj._file_lock(hj.queue_worker_lock_path(self.root), blocking=False):
            with mock.patch("subprocess.Popen") as mock_popen:
                self.assertFalse(hj.start_queue_drainer(self.root))
                mock_popen.assert_not_called()

            self.assertFalse(hj.drain_queue_daemon(self.root, interval=0.01))

            with mock.patch.object(hj, "require_herdr"):
                code, out, err = self.run_cli("queue", "drain", "--daemon")
            self.assertEqual(code, 0)
            self.assertEqual(out, "")
            self.assertEqual(err, "")

    def test_id_path_traversal_rejection(self):
        bad_ids = ["", ".", "..", "../secret", "a/b", "a\\b", ".hidden", "id.json", "bad\x00id", "a b"]
        for bad in bad_ids:
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(hj.Fail, "invalid queue id"):
                    hj.validate_queue_id(bad)
                with self.assertRaisesRegex(hj.Fail, "invalid queue id"):
                    hj.queue_item_path(self.root, bad)
                code, _out, err = self.run_cli("queue", "cancel", bad)
                self.assertEqual(code, 1)
                self.assertIn("invalid queue id", err)

    def test_dashboard_failed_queue_alert_and_watch_drain(self):
        squads = self.root / ".honjin" / "pmo" / "squads"
        squads.mkdir(parents=True)
        (squads / "abc.json").write_text(json.dumps({
            "squad": "abc",
            "mission": "que",
            "status": "working",
            "updated": "2026-12-09 12:00",
            "goals": [{"text": "g", "done": False}],
            "note": "",
            "waiting_on_user": "",
            "members": {"abc-lead": {"active": True}},
        }))
        item = hj.enqueue_message(self.root, "abc-lead", "lost", "pm", now_fn=lambda: 100.0)
        hj._move_queue_item_to_failed(self.root, item, "timeout", 1900.0)

        lead_pane = self.make_pane("abc-lead", "p1", status="idle")
        with mock.patch.object(hj, "panes", return_value=[lead_pane]), \
                mock.patch.object(hj, "pane_project_root", return_value=self.root):
            rows, alerts = hj.snapshot(self.root)

        self.assertTrue(any(s == "queue" and who == "abc-lead" and "timeout" in msg for s, who, msg in alerts))
        screen = hj.render(rows, alerts, set(), 140)
        self.assertIn("Needs attention", screen)
        self.assertIn(f"[queue] abc-lead: message {item['id']} failed (timeout)", screen)

        # watch_dashboard drains pending queue when non-empty and reuses fetched pane_list
        pending = hj.enqueue_message(self.root, "abc-lead", "wake", "pm")
        args = mock.Mock(watch=False, interval=1.0, no_ui=True)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append([str(c) for c in cmd])
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(hj, "panes", return_value=[lead_pane]) as mock_panes, \
                mock.patch.object(hj, "pane_project_root", return_value=self.root), \
                mock.patch.object(hj, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()):
            hj.watch_dashboard(args, self.root, "", None, None)

        mock_panes.assert_called_once()
        self.assertEqual(calls, [["herdr", "agent", "prompt", "p1", "from: pm\nwake"]])
        self.assertFalse(hj.queue_item_path(self.root, pending["id"]).exists())


class HonjinConventions(unittest.TestCase):
    def test_names_and_issue_ref(self):
        root = Path("/tmp/my-app")
        name = hj.honjin_name(root)
        self.assertTrue(name.startswith("hj-my-app-"))
        self.assertEqual(len(name.rsplit("-", 1)[1]), 4)
        agent = hj.herdr_agent_name(root, "abc-lead")
        self.assertEqual(agent, f"hj-{name[-4:]}-abc-lead")
        self.assertEqual(hj.herdr_agent_name(root, "!!!"), f"hj-{name[-4:]}")
        self.assertEqual(hj.issue_ref(12), "HJ-12")

    def test_boot_prompt_uses_honjin_and_role_procedures(self):
        root = Path("/tmp/my-app")
        lead_prompt = hj.boot_prompt(root, "abc-lead", "lead", "squad=abc\ntask")
        self.assertIn("then act as abc-lead of honjin-go.", lead_prompt)
        self.assertIn(f"honjin={hj.honjin_name(root)} root={root} hj=", lead_prompt)
        self.assertIn("references/lead.md", lead_prompt)
        self.assertIn("squad=abc\ntask", lead_prompt)

        wk_prompt = hj.boot_prompt(root, "abc-wk-impl", "worker", "squad=abc\ntask")
        self.assertIn("then act as abc-wk-impl of honjin-go.", wk_prompt)
        self.assertIn("references/worker.md", wk_prompt)

    def test_render_empty_and_active_squad(self):
        empty = hj.render([], [], set(), 100)
        self.assertIn("honjin-go dashboard", empty)
        self.assertIn("No active squads", empty)

        state = {
            "squad": "abc",
            "mission": "refresh",
            "status": "working",
            "updated": "2026-12-07 12:55",
            "goals": [{"text": "g1", "done": True}],
            "note": "ok",
            "waiting_on_user": "",
        }
        active = hj.render([(state, {"abc-lead": "working"})], [], set(), 100)
        self.assertIn("[abc]", active)
        self.assertIn("GOAL 1/1 refresh", active)
        self.assertIn("lead", active)

    def test_render_known_and_unknown_alerts(self):
        alerts = [
            ("abc", "abc-wk-impl", "blocked"),
            ("abc", "abc-wk-test", "gone"),
            ("abc", "user", "approve plan"),
            ("abc", "bad-role", "unrecognized member role bad-role"),
            ("abc", "abc-lead", "multiple panes named 'hj-app:abc-lead'"),
        ]
        screen = hj.render([], alerts, set(), 200)
        self.assertIn("abc-wk-impl: stopped at a permission or question prompt", screen)
        self.assertIn("abc-wk-test: pane is missing", screen)
        self.assertIn("Waiting for user decision: approve plan", screen)
        self.assertIn("bad-role: unrecognized member role bad-role", screen)
        self.assertIn("abc-lead: multiple panes named 'hj-app:abc-lead'", screen)

    def test_snapshot_unknown_alerts_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            squads = root / ".honjin" / "pmo" / "squads"
            squads.mkdir(parents=True)
            (squads / "abc.json").write_text(json.dumps({
                "squad": "abc",
                "mission": "refresh",
                "status": "working",
                "updated": "2026-12-07 12:55",
                "goals": [{"text": "g1", "done": False}],
                "note": "",
                "waiting_on_user": "",
                "members": {
                    "bad-role": {"active": True},
                    "abc-lead": {"active": True},
                },
            }))
            lead_label = f"{hj.honjin_name(root)}:abc-lead"
            dup_panes = [
                {"pane_id": "p1", "label": lead_label, "cwd": str(root)},
                {"pane_id": "p2", "label": lead_label, "cwd": str(root)},
            ]
            with mock.patch.object(hj, "panes", return_value=dup_panes), \
                    mock.patch.object(hj, "pane_project_root", return_value=root):
                rows, alerts = hj.snapshot(root)
            screen = hj.render(rows, alerts, set(), 240)
            self.assertIn("bad-role: unrecognized member role bad-role", screen)
            self.assertIn("abc-lead: multiple panes named", screen)

    def test_notify_targets_pm_and_lead(self):
        root = Path("/tmp/my-app")
        run_calls = []
        sent = []

        def fake_run(cmd, **kwargs):
            run_calls.append([str(c) for c in cmd])
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def fake_send(r, to, body, sender):
            sent.append((to, body, sender))

        with mock.patch.object(hj, "run", side_effect=fake_run), \
                mock.patch.object(hj, "labeled", return_value={"pane_id": "p-pmo"}), \
                mock.patch.object(hj, "send_message", side_effect=fake_send):
            hj.notify(root, "abc", "abc-wk-impl: blocked")

        self.assertEqual(run_calls[0][:4], ["herdr", "notification", "show", "honjin-go [abc]"])
        self.assertEqual([s[0] for s in sent], ["pm", "abc-lead"])
        self.assertTrue(all("honjin-go [abc]" in s[1] for s in sent))

        sent.clear()
        with mock.patch.object(hj, "run", side_effect=fake_run), \
                mock.patch.object(hj, "labeled", return_value={"pane_id": "p-pmo"}), \
                mock.patch.object(hj, "send_message", side_effect=fake_send):
            hj.notify(root, "abc", "abc-lead: blocked")
        self.assertEqual([s[0] for s in sent], ["pm"])


class ReportUI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.honjin_dir = self.root / ".honjin"
        (self.honjin_dir / "pmo" / "squads").mkdir(parents=True)

    def test_paths_and_doc_root(self):
        self.assertEqual(ui.DOT_ALLOWED, (".honjin", ".honjin-wt"))
        self.assertEqual(ui.data_dir(self.root), str(self.root / ".honjin"))
        with mock.patch.dict(os.environ, {"HJ_WT_HOME": str(self.root / ".custom-wt")}):
            self.assertEqual(ui.wt_home(), str((self.root / ".custom-wt").resolve()))
        doc_root = ui.DocRoot(str(self.honjin_dir), "/d/", "/r/", "Documents")
        self.assertEqual(doc_root.view, "/d/")

    def test_http_routes_and_artifact_serving(self):
        squad_file = self.honjin_dir / "pmo" / "squads" / "abc.json"
        squad_file.write_text(json.dumps({
            "squad": "abc",
            "mission": "migrate",
            "status": "working",
            "created": "2026-12-07 12:00",
            "updated": "2026-12-07 12:30",
            "goals": [{"text": "done it", "done": True}],
            "note": "in progress",
            "waiting_on_user": "",
            "reports": [],
        }))
        issues_file = self.honjin_dir / "pmo" / "issues.json"
        issues_file.write_text(json.dumps({
            "next": 2,
            "issues": [{
                "id": 1,
                "title": "Sample issue",
                "detail": "details",
                "from": "abc",
                "status": "open",
                "created": "2026-12-07 12:00",
                "updated": "2026-12-07 12:00",
                "github": None,
                "closed_reason": None,
                "closed_note": "",
            }],
        }))
        artifact_file = self.root / "notes.md"
        artifact_file.write_text("# Artifact\n")
        item = ui.add_artifact(str(self.root), str(artifact_file), "Notes", squad="abc")
        self.assertEqual(item["squad"], "abc")

        server = ui.start(str(self.root), port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(path):
            conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
            self.addCleanup(conn.close)
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{server.port}"})
            resp = conn.getresponse()
            return resp.status, resp.getheader("Server"), resp.getheader("Location"), resp.read().decode("utf-8")

        status, srv, _, body = get("/")
        self.assertEqual(status, 200)
        self.assertEqual(srv.strip(), "hj-report-ui")
        self.assertIn("honjin-go Report UI", body)
        self.assertIn("<h2>Squads</h2>", body)
        self.assertIn('href="/s/abc"', body)
        self.assertIn("HJ-1", body)

        status, _, _, body = get("/s/abc")
        self.assertEqual(status, 200)
        self.assertIn("Squad abc", body)
        self.assertIn("[abc] migrate", body)

        status, _, loc, _ = get("/a/1/")
        self.assertEqual(status, 302)
        self.assertEqual(loc, "/a/1/v/notes.md")

        status, _, _, body = get(loc)
        self.assertEqual(status, 200)
        self.assertIn("# Artifact", body)

    def test_issues_html_classifies_open_auto_closed_and_legacy_github(self):
        issues_file = self.honjin_dir / "pmo" / "issues.json"
        issues_file.write_text(json.dumps({
            "next": 5,
            "issues": [
                {
                    "id": 1,
                    "title": "Open issue",
                    "detail": "",
                    "from": "abc",
                    "status": "open",
                    "created": "2026-12-07 12:00",
                    "updated": "2026-12-07 12:00",
                    "github": None,
                    "closed_reason": None,
                    "closed_note": "",
                },
                {
                    "id": 2,
                    "title": "Auto closed issue",
                    "detail": "",
                    "from": "abc",
                    "status": "closed",
                    "created": "2026-12-07 12:00",
                    "updated": "2026-12-07 12:10",
                    "github": {"repo": "owner/repo", "number": 12, "url": "https://github.com/owner/repo/issues/12"},
                    "closed_reason": "github",
                    "closed_note": "",
                },
                {
                    "id": 3,
                    "title": "Legacy github status issue",
                    "detail": "",
                    "from": "pm",
                    "status": "github",
                    "created": "2026-12-07 12:00",
                    "updated": "2026-12-07 12:05",
                    "github": {"repo": "owner/repo", "number": 9, "url": "https://github.com/owner/repo/issues/9"},
                    "closed_reason": None,
                    "closed_note": "",
                },
                {
                    "id": 4,
                    "title": "Closed with note and github",
                    "detail": "",
                    "from": "pm",
                    "status": "closed",
                    "created": "2026-12-07 12:00",
                    "updated": "2026-12-07 12:15",
                    "github": {"repo": "owner/repo", "number": 15, "url": "https://github.com/owner/repo/issues/15"},
                    "closed_reason": "resolved",
                    "closed_note": "fixed",
                },
            ],
        }))

        server = ui.start(str(self.root), port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/", headers={"Host": f"127.0.0.1:{server.port}"})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")

        self.assertEqual(resp.status, 200)
        open_section, closed_section = body.split("<h3>Closed 3</h3>", 1)
        self.assertIn("<h3>Open 1</h3>", open_section)
        self.assertIn("HJ-1", open_section)
        self.assertNotIn("HJ-2", open_section)
        self.assertNotIn("HJ-3", open_section)
        self.assertNotIn("HJ-4", open_section)

        self.assertIn("HJ-2", closed_section)
        self.assertIn("Moved to GitHub (owner/repo#12)", closed_section)
        self.assertIn("HJ-3", closed_section)
        self.assertIn("Moved to GitHub (owner/repo#9)", closed_section)
        self.assertIn("HJ-4", closed_section)
        self.assertIn("Resolved (owner/repo#15, fixed)", closed_section)


class Issues(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / ".honjin" / "pmo").mkdir(parents=True)
        patch = mock.patch.object(hj, "project_root", return_value=self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def run_hj(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["hj.py", *argv]), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            try:
                hj.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_issue_github_auto_closes_and_rejects_duplicate(self):
        code, out, err = self.run_hj("issue", "add", "--title", "Fix bug", "--detail", "details", "--from", "ghi")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "issue=HJ-1")

        url = "https://github.com/owner/repo/issues/42"
        with mock.patch.object(hj, "gh", return_value=f"{url}\n") as gh_mock:
            code, out, err = self.run_hj("issue", "github", "1", "--repo", "owner/repo", "--yes")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), f"closed=HJ-1 reason=github github={url}")
        gh_mock.assert_called_once()

        data = hj.load_issues(self.root)
        issue = hj.find_issue(data, 1)
        self.assertEqual(issue["status"], "closed")
        self.assertEqual(issue["closed_reason"], "github")
        self.assertEqual(issue["closed_note"], "")
        self.assertEqual(issue["github"], {"repo": "owner/repo", "number": 42, "url": url})

        code, out, err = self.run_hj("issue", "list")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "no issues")
        self.assertEqual(hj.issue_section(self.root), [])

        code, out, err = self.run_hj("issue", "list", "--all")
        self.assertEqual(code, 0, err)
        self.assertIn("HJ-1 closed Fix bug", out)
        self.assertIn(url, out)
        self.assertIn("github", out)

        code, out, err = self.run_hj("issue", "github", "1", "--repo", "owner/repo", "--yes")
        self.assertEqual(code, 1)
        self.assertIn(f"issue HJ-1 is already registered: {url}", err)

    def test_issue_sync_removed(self):
        self.assertFalse(hasattr(hj, "cmd_issue_sync"))
        code, _, err = self.run_hj("issue", "sync")
        self.assertNotEqual(code, 0)
        self.assertTrue(err)

    def test_legacy_github_status_backward_compat(self):
        legacy_url = "https://github.com/owner/repo/issues/9"
        hj.save_issues(self.root, {
            "next": 3,
            "issues": [
                {
                    "id": 1,
                    "title": "Legacy issue",
                    "detail": "",
                    "from": "pm",
                    "status": "github",
                    "created": "2026-12-07 12:00",
                    "updated": "2026-12-07 12:00",
                    "github": {"repo": "owner/repo", "number": 9, "url": legacy_url},
                    "closed_reason": None,
                    "closed_note": "",
                },
                {
                    "id": 2,
                    "title": "Open issue",
                    "detail": "",
                    "from": "abc",
                    "status": "open",
                    "created": "2026-12-07 12:00",
                    "updated": "2026-12-07 12:00",
                    "github": None,
                    "closed_reason": None,
                    "closed_note": "",
                },
            ],
        })

        data = hj.load_issues(self.root)
        self.assertEqual(len(data["issues"]), 2)

        code, out, err = self.run_hj("issue", "list")
        self.assertEqual(code, 0, err)
        self.assertNotIn("HJ-1", out)
        self.assertIn("HJ-2 open Open issue", out)

        section_lines = hj.issue_section(self.root)
        self.assertEqual(section_lines, ["", "ISSUES 1", "  HJ-2   Open issue"])
        section = "\n".join(section_lines)
        self.assertNotIn("HJ-1", section)
        self.assertNotIn("open", section)
        self.assertNotIn("📝", section)

        code, out, err = self.run_hj("issue", "list", "--all")
        self.assertEqual(code, 0, err)
        self.assertIn("HJ-1 github Legacy issue", out)
        self.assertIn(legacy_url, out)
        self.assertIn("HJ-2 open Open issue", out)

        code, out, err = self.run_hj("issue", "github", "1", "--repo", "owner/repo", "--yes")
        self.assertEqual(code, 1)
        self.assertIn(f"issue HJ-1 is already registered: {legacy_url}", err)

    def test_issue_section_formatting_and_alignment(self):
        self.assertFalse(hasattr(hj, "ISSUE_ICONS"))
        self.assertEqual(hj.issue_section(self.root), [])

        def make_issue(number, title, status="open"):
            return {
                "id": number,
                "title": title,
                "detail": "",
                "from": "idf",
                "status": status,
                "created": "2026-12-07 12:00",
                "updated": "2026-12-07 12:00",
                "github": None,
                "closed_reason": "resolved" if status == "closed" else None,
                "closed_note": "",
            }

        # 1〜3 桁のみの場合のインデント確認
        hj.save_issues(self.root, {
            "next": 1000,
            "issues": [
                make_issue(1, "One digit"),
                make_issue(12, "Two digits"),
                make_issue(999, "Three digits"),
            ],
        })
        lines_1_to_3 = hj.issue_section(self.root)
        self.assertEqual(
            lines_1_to_3,
            [
                "",
                "ISSUES 3",
                "  HJ-1   One digit",
                "  HJ-12  Two digits",
                "  HJ-999 Three digits",
            ],
        )

        # 4 桁および closed / github が混在しても 1〜3 桁のインデントは変わらない
        hj.save_issues(self.root, {
            "next": 1002,
            "issues": [
                make_issue(1, "One digit"),
                make_issue(12, "Two digits"),
                make_issue(999, "Three digits"),
                make_issue(1000, "Four digits"),
                make_issue(2, "Closed issue", status="closed"),
                {
                    **make_issue(3, "Legacy github", status="github"),
                    "github": {"repo": "owner/repo", "number": 3, "url": "https://github.com/owner/repo/issues/3"},
                },
            ],
        })
        lines_mixed = hj.issue_section(self.root)
        self.assertEqual(
            lines_mixed,
            [
                "",
                "ISSUES 4",
                "  HJ-1   One digit",
                "  HJ-12  Two digits",
                "  HJ-999 Three digits",
                "  HJ-1000 Four digits",
            ],
        )
        self.assertEqual(lines_mixed[2:5], lines_1_to_3[2:5])
        joined = "\n".join(lines_mixed)
        self.assertNotIn("open", joined)
        self.assertNotIn("📝", joined)

        # 破損 JSON のエラー表示は維持される
        hj.issues_path(self.root).write_text("{broken")
        self.assertEqual(hj.issue_section(self.root), ["", "Cannot read the issue list: pmo/issues.json"])


class SecurityValidation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.container = Path(tmp.name).resolve()
        self.root = self.container / "project"
        self.root.mkdir()

    def test_project_root_accepts_valid_directory_and_symlink(self):
        link = self.container / "project-link"
        link.symlink_to(self.root)
        with mock.patch.dict(os.environ, {"HJ_ROOT": str(self.root)}):
            self.assertEqual(hj.project_root(), self.root)
        with mock.patch.dict(os.environ, {"HJ_ROOT": str(link)}):
            self.assertEqual(hj.project_root(), self.root)

    def test_project_root_falls_back_when_hj_root_unset(self):
        env = {k: v for k, v in os.environ.items() if k != "HJ_ROOT"}
        expected = self.root
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(hj, "project_root_at", return_value=expected) as mock_at:
            self.assertEqual(hj.project_root(), expected)
            mock_at.assert_called_once()

    def test_project_root_rejects_invalid_hj_root_values(self):
        regular_file = self.container / "not-a-dir.txt"
        regular_file.write_text("file\n")
        invalid_cases = [
            "",
            "   ",
            str(self.root / ".." / "project"),
            str(self.container / "missing-dir"),
            str(regular_file),
        ]
        for raw in invalid_cases:
            with self.subTest(raw=raw):
                with mock.patch.dict(os.environ, {"HJ_ROOT": raw}):
                    with self.assertRaises(hj.Fail):
                        hj.project_root()

        with self.subTest(raw="nul-byte"):
            with mock.patch.object(hj.os, "environ", {"HJ_ROOT": f"{self.root}\x00bad"}):
                with self.assertRaises(hj.Fail):
                    hj.project_root()

    def test_task_text_from_state_valid_and_traversal_rejected(self):
        inside = self.root / ".honjin" / "pmo" / "prompts" / "abc-lead.md"
        inside.parent.mkdir(parents=True, exist_ok=True)
        inside.write_text("  valid prompt  \n")

        outside = self.container / "secret.md"
        outside.write_text("secret data\n")

        state_valid = {
            "task_file": ".honjin/pmo/prompts/abc-lead.md",
            "members": {"abc-lead": {"task_file": ".honjin/pmo/prompts/abc-lead.md"}},
        }
        self.assertEqual(hj.task_text_from_state(self.root, state_valid, "abc-lead"), "valid prompt")

        # Relative traversal escaping root must be skipped.
        state_traversal = {
            "task_file": "../secret.md",
            "members": {"abc-lead": {"task_file": "../secret.md"}},
        }
        self.assertEqual(hj.task_text_from_state(self.root, state_traversal, "abc-lead"), "")

        # Member traversal must also fall back to valid state task_file or return "".
        state_member_traversal = {
            "task_file": ".honjin/pmo/prompts/abc-lead.md",
            "members": {"abc-lead": {"task_file": "../secret.md"}},
        }
        self.assertEqual(
            hj.task_text_from_state(self.root, state_member_traversal, "abc-lead"),
            "valid prompt",
        )

        # Symlink inside root pointing outside root must be rejected.
        symlink_escape = self.root / "escape.md"
        symlink_escape.symlink_to(outside)
        state_symlink = {"members": {"abc-lead": {"task_file": "escape.md"}}}
        self.assertEqual(hj.task_text_from_state(self.root, state_symlink, "abc-lead"), "")

        # NUL byte in task_file must be skipped safely.
        state_nul = {"members": {"abc-lead": {"task_file": "bad\x00path.md"}}}
        self.assertEqual(hj.task_text_from_state(self.root, state_nul, "abc-lead"), "")

        # Absolute path outside root must be rejected.
        state_abs_outside = {
            "task_file": str(outside),
            "members": {"abc-lead": {"task_file": str(outside)}},
        }
        self.assertEqual(hj.task_text_from_state(self.root, state_abs_outside, "abc-lead"), "")

        # Valid absolute path inside root must be allowed.
        state_abs_inside = {"members": {"abc-lead": {"task_file": str(inside)}}}
        self.assertEqual(hj.task_text_from_state(self.root, state_abs_inside, "abc-lead"), "valid prompt")

        # Absolute path to a symlink inside root pointing outside root must be rejected.
        state_abs_symlink = {"members": {"abc-lead": {"task_file": str(symlink_escape)}}}
        self.assertEqual(hj.task_text_from_state(self.root, state_abs_symlink, "abc-lead"), "")

    def test_project_root_relative_hj_root(self):
        prev_cwd = os.getcwd()
        self.addCleanup(os.chdir, prev_cwd)
        os.chdir(self.container)

        with mock.patch.dict(os.environ, {"HJ_ROOT": "project"}):
            self.assertEqual(hj.project_root(), self.root)

        for raw in ("missing-dir", "../project", "project/../project"):
            with self.subTest(raw=raw):
                with mock.patch.dict(os.environ, {"HJ_ROOT": raw}):
                    with self.assertRaises(hj.Fail):
                        hj.project_root()

    def test_honjin_name_and_default_port_backward_compatibility(self):
        expected_digest = hashlib.sha1(str(self.root).encode(), usedforsecurity=False).hexdigest()[:4]
        expected_name = f"hj-{hj.slug(self.root.name)[:24]}-{expected_digest}"
        self.assertEqual(hj.honjin_name(self.root), expected_name)
        self.assertEqual(hj.honjin_name(Path("/honjin-compat/example")), "hj-example-53ff")

        expected_port_digest = hashlib.sha1(
            os.path.realpath(str(self.root)).encode(), usedforsecurity=False
        ).hexdigest()
        expected_port = ui.PORT_BASE + int(expected_port_digest, 16) % ui.PORT_SPAN
        self.assertEqual(ui.default_port(self.root), expected_port)
        self.assertEqual(ui.default_port(Path("/")), 8964)


if __name__ == "__main__":
    unittest.main()
