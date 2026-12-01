"""Kit self-check without calling real workers: uv run python -m unittest discover tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT / "scripts"))
import delegate  # noqa: E402


def py(script: Path, *args: str, cwd: Path = KIT, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(script), *args], cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", env=env)


class DelegateRuntime(unittest.TestCase):
    def test_write_lock_blocks_second_writer(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".handoff").mkdir()
            (Path(d) / ".handoff" / "write.lock").write_text("busy", encoding="utf-8")
            r = py(KIT / "scripts" / "delegate.py", "kiro", "hi", "--write", cwd=Path(d))
            self.assertEqual(r.returncode, 2)
            self.assertIn("lock", r.stdout)
            self.assertTrue((Path(d) / ".handoff" / "write.lock").exists())  # someone else's lock stays

    def test_json_reports_missing_cli_and_logs_one_line(self):
        with tempfile.TemporaryDirectory() as d:
            r = py(KIT / "scripts" / "delegate.py", "codex", "secret brief", "--json", cwd=Path(d),
                   env={**os.environ, "PATH": ""})
            j = json.loads(r.stdout)
            self.assertEqual((j["agent"], j["exit_code"]), ("codex", 1))
            self.assertIn("not found", j["error"])
            lines = (Path(d) / ".handoff" / "log.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            entry = json.loads(lines[0])
            for k in ("ts", "agent", "model", "effort", "role", "write", "diff", "seconds", "exit_code", "tokens"):
                self.assertIn(k, entry)
            self.assertNotIn("secret brief", lines[0])

    def test_diff_skips_secret_files(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            git = lambda *c: subprocess.run(["git", *c], cwd=root, capture_output=True, check=True)  # noqa: E731
            git("init", "-q")
            git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "x")
            (root / ".env").write_text("K=1", encoding="utf-8")
            (root / "svc-123.json").write_text('{"private_key": "x"}', encoding="utf-8")
            (root / "data.json").write_text('{"a": 1}', encoding="utf-8")
            (root / "a.py").write_text("x = 1", encoding="utf-8")
            old = delegate.ROOT
            delegate.ROOT = root
            try:
                with mock.patch("delegate.run", wraps=lambda cmd, t: subprocess.run(
                        cmd, cwd=root, capture_output=True, text=True)):
                    files = delegate.changed_files()
            finally:
                delegate.ROOT = old
            self.assertEqual(sorted(files), ["a.py", "data.json"])

    def test_diff_outside_git_is_usage_error(self):
        with tempfile.TemporaryDirectory() as d:
            r = py(KIT / "scripts" / "delegate.py", "kiro", "hi", "--diff", cwd=Path(d))
            self.assertEqual(r.returncode, 2)
            self.assertIn("--diff", r.stdout)


class BuildCmd(unittest.TestCase):
    def test_flags_map_per_cli(self):
        b = delegate.build_cmd
        self.assertEqual(b("agy", "x", model="m", effort="high", session="s")[-6:],
                         ["--conversation", "s", "--effort", "high", "--model", "m"])
        c = b("codex", "x", effort="low", session="s", out="o")
        self.assertEqual(c[:4], ["codex", "exec", "resume", "s"])
        self.assertIn('sandbox_mode="read-only"', c)
        self.assertIn('model_reasoning_effort="low"', c)
        self.assertEqual(c[-1], "x")
        self.assertIn("--sandbox", b("codex", "x", write=True, out="o"))
        k = b("kiro", "x", session="s", effort="xhigh")
        self.assertIn("--resume-id", k)
        self.assertEqual(k[-1], "x")
        p = b("copilot", "x", session="s", effort="medium", model="m", out="u")
        for pair in (["--session-id", "s"], ["--reasoning-effort", "medium"], ["--model", "m"]):
            self.assertEqual(p[p.index(pair[0]) + 1], pair[1])


class Parsers(unittest.TestCase):
    # trimmed from real CLI output (2026-12)
    def test_codex(self):
        out = ('{"type":"thread.started","thread_id":"t1"}\n'
               '{"type":"item.completed","item":{"type":"error","message":"config warning"}}\n'
               '{"type":"turn.completed","usage":{"input_tokens":19330,"cached_input_tokens":9984,"output_tokens":5}}')
        self.assertEqual(delegate.parse_codex(out),
                         ("t1", {"input": 19330, "cached": 9984, "output": 5}, []))

    def test_agy(self):
        r = delegate.parse_agy('{"conversation_id":"c1","status":"SUCCESS","response":"OK\\n",'
                               '"usage":{"input_tokens":22879,"output_tokens":1353,"cache_read_tokens":0}}')
        self.assertEqual((r["answer"], r["session"], r["tokens"]),
                         ("OK", "c1", {"input": 22879, "cached": 0, "output": 1353}))

    def test_kiro(self):
        out = ('{"type":"metadata","data":{"sessionId":"k1"}}\n'
               '{"type":"sessionUpdate","data":{"sessionId":"k1","update":{"sessionUpdate":"agent_message_chunk",'
               '"content":{"type":"text","text":"OK"}}}}\n'
               '{"type":"metadata","data":{"sessionId":"k1","meteringUsage":[{"value":0.0571,"unit":"credit"}]}}\n'
               '{"type":"runFinished","data":{"sessionId":"k1","status":"success","finalText":"OK"}}')
        r = delegate.parse_kiro(out)
        self.assertEqual((r["answer"], r["session"], r["tokens"]), ("OK", "k1", {"credits": 0.0571}))

    def test_copilot_usage(self):
        u = json.dumps({"currentModel": "m1", "tokenDetails": {"input": {"tokenCount": 11588},
                        "cache_read": {"tokenCount": 9728}, "output": {"tokenCount": 5}}})
        self.assertEqual(delegate.copilot_usage(u), ({"input": 21316, "cached": 9728, "output": 5}, "m1"))
        self.assertEqual(delegate.copilot_usage(""), (None, None))


class DelegateArgs(unittest.TestCase):
    def test_model_without_value_is_usage_error(self):
        r = py(KIT / "scripts" / "delegate.py", "agy", "hi", "--model")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_unknown_role_lists_roles_from_kit(self):
        r = py(KIT / "scripts" / "delegate.py", "agy", "hi", "--role", "nope")
        self.assertEqual(r.returncode, 2)
        self.assertIn("reviewer", r.stdout)
        self.assertIn("workflow-bugfix", r.stdout)
        self.assertNotIn("README", r.stdout)  # top-level docs are not roles

    def test_list_roles(self):
        r = py(KIT / "scripts" / "delegate.py", "--list-roles")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("reviewer", r.stdout)
        self.assertIn("reviewer-agent.md", r.stdout)

    def test_missing_brief_is_usage_error(self):
        r = py(KIT / "scripts" / "delegate.py", "agy")
        self.assertEqual(r.returncode, 2)


class Install(unittest.TestCase):
    def test_install_twice_then_roles_work_in_project(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d)
            for _ in range(2):
                r = py(KIT / "scripts" / "install.py", str(proj))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((proj / "AGENTS.md").read_text(encoding="utf-8").count("## Dispatch"), 1)
            self.assertEqual((proj / ".gitignore").read_text(encoding="utf-8").splitlines().count(".handoff/"), 1)
            for f in (".claude/delegate.py", "CLAUDE.md", ".handoff/STATE.md",
                      ".claude/AI_ORCHESTRATION/core/reviewer-agent.md"):
                self.assertTrue((proj / f).is_file(), f)

            # re-install refreshes role files
            role = proj / ".claude/AI_ORCHESTRATION/core/reviewer-agent.md"
            role.write_text("stale", encoding="utf-8")
            py(KIT / "scripts" / "install.py", str(proj))
            self.assertNotEqual(role.read_text(encoding="utf-8"), "stale")

            # installed delegate.py finds roles under .claude/AI_ORCHESTRATION
            r = py(proj / ".claude" / "delegate.py", "agy", "hi", "--role", "nope", cwd=proj)
            self.assertEqual(r.returncode, 2)
            self.assertIn("reviewer", r.stdout)


if __name__ == "__main__":
    unittest.main()
