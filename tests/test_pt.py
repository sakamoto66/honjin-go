"""Agent type selection in pt.py. Runs without herdr or agmsg."""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "skills/project-team/scripts/pt.py"
spec = importlib.util.spec_from_file_location("pt", SCRIPT)
pt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pt)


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
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(pt, "run", processes(*comms)):
            return pt.caller_type()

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

    def test_pt_agent_type_overrides_detection(self):
        self.assertEqual(self.detect({"PT_AGENT_TYPE": "antigravity", "OPENCODE": "1"}), "antigravity")

    def test_unknown_caller(self):
        self.assertEqual(self.detect({}, "python3", "bash"), "claude-code")


class Launch(unittest.TestCase):
    """pt commands with herdr and agmsg faked."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = self.root / "task.md"
        self.task.write_text("do it\n")
        self.spawned = []
        self.commands = []
        patches = [
            mock.patch.dict(os.environ, {"OPENCODE": "1", "HERDR_PANE_ID": "p0"}, clear=True),
            mock.patch.object(pt, "project_root", return_value=self.root),
            mock.patch.object(pt, "require_all"),
            mock.patch.object(pt, "require_herdr"),
            mock.patch.object(pt, "is_git", return_value=False),
            mock.patch.object(pt, "ensure_delivery"),
            mock.patch.object(pt, "herdr", return_value={
                "workspace": {"workspace_id": "w1"}, "root_pane": {"pane_id": "p1"},
            }),
            mock.patch.object(pt, "run", side_effect=self.fake_run),
            mock.patch.object(pt, "spawn", side_effect=lambda root, name, agent_type, *a: self.spawned.append(
                (name, agent_type))),
            mock.patch.object(pt, "labeled", return_value=None),
            mock.patch.object(pt, "pm_pane", return_value={"pane_id": "p0"}),
            mock.patch.object(pt, "worker_anchor", return_value=("p1", "v")),
            mock.patch.object(pt, "equalize_columns"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def fake_run(self, cmd, **kwargs):
        self.commands.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def pt(self, *argv):
        with mock.patch.object(sys, "argv", ["pt.py", *argv]), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            pt.main()

    def check_group_and_worker(self, expected, *options):
        self.pt("group-create", "abc", "--mission", "m", "--goal", "g", "--task-file", str(self.task), *options)
        self.pt("worker", "abc", "impl", "--task-file", str(self.task), *options)
        self.assertEqual(self.spawned, [("abc-leader", expected), ("abc-wk-impl", expected)])
        members = pt.load_group(self.root, "abc")["members"]
        self.assertEqual({n: m["type"] for n, m in members.items()}, dict(self.spawned))


class LaunchedType(Launch):
    """Under an OpenCode parent, what is spawned or joined is what is recorded."""

    def test_default_is_opencode(self):
        self.check_group_and_worker("opencode")

    def test_explicit_type_wins(self):
        for agent_type in ("claude-code", "antigravity"):
            with self.subTest(agent_type):
                self.setUp()
                self.check_group_and_worker(agent_type, "--type", agent_type)

    def test_explicit_opencode_under_another_parent(self):
        os.environ.pop("OPENCODE")
        os.environ["CLAUDECODE"] = "1"
        self.check_group_and_worker("opencode", "--type", "opencode")

    def test_explicit_type_wins_over_pt_agent_type(self):
        os.environ["PT_AGENT_TYPE"] = "antigravity"
        self.check_group_and_worker("claude-code", "--type", "claude-code")

    def test_init_and_pmo(self):
        for options, expected in (((), "opencode"), (("--type", "claude-code"), "claude-code")):
            with self.subTest(expected):
                self.commands.clear()
                self.spawned.clear()
                self.pt("init", *options)
                join = next(c for c in self.commands if c[0].endswith("join.sh"))
                self.assertEqual(join[2:4], ["pm", expected])
                with mock.patch.object(pt, "labeled", side_effect=lambda label: (
                        {"pane_id": "d"} if label.endswith(":dashboard") else None)):
                    self.pt("pmo", *options)
                self.assertEqual(self.spawned, [("pmo", expected)])


class OtherType(Launch):
    """Types outside TYPES are started only when agmsg has a definition for them."""

    known = False

    def fake_run(self, cmd, **kwargs):
        done = super().fake_run(cmd, **kwargs)
        if str(cmd[0]) == "bash" and not self.known:
            done.returncode = 1
        return done

    def test_defined_by_agmsg(self):
        self.known = True
        self.check_group_and_worker("pi", "--type", "pi")

    def test_without_definition_nothing_is_created(self):
        for argv in (
            ("init",),
            ("pmo",),
            ("group-create", "abc", "--mission", "m", "--goal", "g", "--task-file", str(self.task)),
        ):
            for name in ("pi", "../x"):
                with self.subTest(command=argv[0], type=name), self.assertRaises(SystemExit):
                    self.pt(*argv, "--type", name)
        self.assertEqual(self.spawned, [])
        self.assertFalse(pt.group_path(self.root, "abc").exists())
        self.assertFalse((self.root / ".project-team").exists())
        self.assertFalse([c for c in self.commands if c[0] != "bash"])


class UnsavedWork(unittest.TestCase):
    def test_agmsg_opencode_rule_is_not_unsaved_work(self):
        state = {"members": {"abc-leader": {"dir": str(SCRIPT.parent)}}}

        def dirty(status):
            with mock.patch.object(pt, "is_git", return_value=True), mock.patch.object(
                    pt, "git", return_value=subprocess.CompletedProcess([], 0, status, "")):
                return pt.dirty_dirs(state)

        self.assertEqual(dirty("?? .opencode/rules/agmsg.md\n"), [])
        self.assertTrue(dirty("?? .opencode/rules/mine.md\n"))


if __name__ == "__main__":
    unittest.main()
