"""Kit self-check without calling real workers: uv run python -m unittest discover tests"""
import atexit
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parent.parent
# never touch the real ~/.ai-orchestration
os.environ["AI_ORCH_HOME"] = tempfile.mkdtemp(prefix="ai-orch-test-")
atexit.register(shutil.rmtree, os.environ["AI_ORCH_HOME"], True)
sys.path.insert(0, str(KIT / "scripts"))
import delegate  # noqa: E402
import panel  # noqa: E402
import probe  # noqa: E402


def py(script: Path, *args: str, cwd: Path = KIT, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(script), *args], cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", env=env)


def args(**kw) -> SimpleNamespace:
    base = dict(agent="auto", brief="x", write=False, model=None, effort=None, session=None, role=None,
                diff=False, timeout=5)
    return SimpleNamespace(**{**base, **kw})


def with_config(cfg: dict):
    delegate.save_config({"detected": {}, "custom": {}, "tiers": None, **cfg})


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
        # Windows can briefly lock files of the child processes; a leftover temp dir is harmless
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            proj = Path(d)
            (proj / ".claude/commands").mkdir(parents=True)
            (proj / ".claude/commands/aio.md").write_text("old single command", encoding="utf-8")
            for _ in range(2):
                r = py(KIT / "scripts" / "install.py", str(proj), env={**os.environ, "PATH": ""})
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("not found: codex, agy", r.stdout)  # probe ran
            self.assertEqual((proj / "AGENTS.md").read_text(encoding="utf-8").count("## Dispatch"), 1)
            self.assertEqual((proj / ".gitignore").read_text(encoding="utf-8").splitlines().count(".handoff/"), 1)
            for f in (".claude/delegate.py", ".claude/probe.py", ".claude/panel.py", "CLAUDE.md", ".handoff/STATE.md",
                      ".claude/AI_ORCHESTRATION/core/reviewer-agent.md", ".claude/commands/aio-overview.md", ".claude/commands/aio-panel.md",
                      ".claude/commands/aio-probe.md", ".agents/skills/aio/SKILL.md"):
                self.assertTrue((proj / f).is_file(), f)
            self.assertFalse((proj / ".claude/commands/aio.md").exists())

            # re-install refreshes role files
            role = proj / ".claude/AI_ORCHESTRATION/core/reviewer-agent.md"
            role.write_text("stale", encoding="utf-8")
            py(KIT / "scripts" / "install.py", str(proj))
            self.assertNotEqual(role.read_text(encoding="utf-8"), "stale")

            # installed delegate.py finds roles under .claude/AI_ORCHESTRATION
            r = py(proj / ".claude" / "delegate.py", "agy", "hi", "--role", "nope", cwd=proj)
            self.assertEqual(r.returncode, 2)
            self.assertIn("reviewer", r.stdout)


class Probe(unittest.TestCase):
    # trimmed from real CLI output (2026-12)
    def test_parsers(self):
        self.assertEqual(probe.agy_models("Fetching available models...\ng-high\tG (High)\ng-low\tG (Low)\n"),
                         ["g-high", "g-low"])
        self.assertEqual(probe.kiro_models('{"models":[{"model_id":"auto"},{"model_id":"glm-5"}]}'), ["auto", "glm-5"])
        cache = {"models": [{"slug": "hidden", "visibility": "hide"},
                            {"slug": "gpt-a", "visibility": "list",
                             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "max"}]},
                            {"slug": "gpt-b", "visibility": "list", "supported_reasoning_levels": [{"effort": "low"}]}]}
        self.assertEqual(probe.codex_models(cache), (["gpt-a", "gpt-b"], ["low", "max"]))
        help_text = '  `stay`: x\n  `model`: AI model to use\n    - "claude-sonnet-5.5"\n    - "gpt-5.6"\n\n  `other`: y'
        self.assertEqual(probe.copilot_models(help_text), ["claude-sonnet-5.5", "gpt-5.6"])
        self.assertEqual(probe.copilot_models("nothing here"), [])

    def test_probe_keeps_user_edits(self):
        with_config({"custom": {"kimi": {"run": ["kimi-nope", "{brief}"]}}, "tiers": {"deep": []}})
        with mock.patch("probe.shutil.which", return_value=None):
            cfg = probe.probe()
        self.assertEqual((cfg["detected"], cfg["tiers"], list(cfg["custom"])), ({}, {"deep": []}, ["kimi"]))


class Auto(unittest.TestCase):
    def test_default_tiers_from_detected(self):
        cfg = {"detected": {"copilot": {}, "agy": {}, "codex": {}}, "custom": {"kimi": {"run": ["kimi", "{brief}"]}},
               "tiers": None}
        t = delegate.default_tiers(cfg)
        self.assertEqual(t["deep"], [["codex", None, "high"], ["agy", None, "high"], ["copilot", None, None],
                                     ["kimi", None, None]])
        self.assertEqual(t["fast"][0], ["codex", None, "low"])

    def test_role_tier(self):
        r = delegate.roles()
        self.assertEqual(delegate.role_tier(r["architecture"]), "deep")
        self.assertEqual(delegate.role_tier(r["reviewer"]), "standard")

    def test_auto_skips_missing_and_falls_back_on_quota(self):
        with_config({"detected": {"codex": {}, "agy": {}, "kiro": {}},
                     "tiers": {"deep": [["copilot", None, None], ["codex", "m1", "high"], ["kiro", None, None]]}})
        seen = []

        def fake_call(agent, brief, a, model, effort=None):
            seen.append((agent, model, effort))
            if agent == "codex":
                return delegate.result(error="ERROR: usage limit reached (quota)", model=model)
            return delegate.result(answer="OK", model=model)
        which = lambda exe: None if exe == "copilot" else exe  # noqa: E731
        with mock.patch("delegate.call", fake_call), mock.patch("delegate.shutil.which", which):
            res = delegate.dispatch(args(role="architecture"))
        self.assertEqual(seen, [("codex", "m1", "high"), ("kiro", None, None)])
        self.assertEqual((res["answer"], res["agent"], res["tier"], res["tries"]), ("OK", "kiro", "deep", 2))

    def test_auto_does_not_retry_other_errors(self):
        with_config({"tiers": {"standard": [["codex", None, None], ["kiro", None, None]]}})
        with mock.patch("delegate.call", return_value=delegate.result(error="syntax error in brief")) as c, \
                mock.patch("delegate.shutil.which", lambda exe: exe):
            res = delegate.dispatch(args())
        self.assertEqual((c.call_count, res["agent"]), (1, "codex"))

    def test_auto_with_session_is_usage_error(self):
        with_config({})
        self.assertEqual(delegate.dispatch(args(session="s"))["rc"], 2)

    def test_effort_checked_against_probe(self):
        with_config({"detected": {"codex": {"efforts": ["low", "ultra"]}}})
        self.assertEqual(delegate.dispatch(args(agent="codex", effort="medium"))["rc"], 2)


class Custom(unittest.TestCase):
    def setUp(self):
        with_config({"custom": {"kimi": {"run": ["kimi", "-p", "{brief}"], "read_only_args": ["--plan"],
                                         "write_args": [], "model_args": ["--model", "{model}"]}}})

    def test_build_cmd(self):
        self.assertEqual(delegate.build_cmd("kimi", "use {model}", model="k2"),
                         ["kimi", "--plan", "--model", "k2", "-p", "use {model}"])

    def test_write_refused_without_write_args(self):
        res = delegate.dispatch(args(agent="kimi", write=True))
        self.assertEqual(res["rc"], 2)
        self.assertIn("write", res["error"])


class Panel(unittest.TestCase):
    def setUp(self):
        with_config({"detected": {"codex": {"models": ["m1"], "efforts": ["low", "high"]}}})
        self.server = panel.make_server("tok")
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def req(self, method, path, body=None, token="tok", host=None, origin=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        host = host or f"127.0.0.1:{self.port}"
        h = {"Host": host, "Content-Type": "application/json"}
        if origin:
            h["Origin"] = f"http://{host}"
        c.request(method, f"{path}?t={token}", body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        return r.status, (json.loads(data) if "json" in (r.getheader("Content-Type") or "") else None)

    def test_guards(self):
        self.assertEqual(self.req("GET", "/api/state", token="bad")[0], 403)
        self.assertEqual(self.req("GET", "/api/state", host="evil.example")[0], 403)
        self.assertEqual(self.req("POST", "/api/tiers", {"tiers": None}, origin=False)[0], 403)
        self.assertEqual(self.req("GET", "/")[0], 200)
        self.assertEqual(self.req("GET", "/api/state", host=f"localhost:{self.port}")[0], 200)

    def test_overview(self):
        text = panel.overview(panel.state())
        for s in ("codex      1 models", "not found: agy, kiro, copilot", "Tiers (defaults)", "deep      codex(high)",
                  "fast      codex(low)", "Log:"):
            self.assertIn(s, text)

    def test_tiers_validated_and_saved(self):
        self.assertEqual(self.req("POST", "/api/tiers", {"tiers": {"deep": [["rm -rf", None, None]]}})[0], 400)
        self.assertEqual(self.req("POST", "/api/tiers", {"tiers": {"deep": [["codex", None, "medium"]]}})[0], 400)
        self.assertEqual(self.req("POST", "/api/tiers", {"tiers": {"deep": [["codex", "m1", "high"]]}})[0], 200)
        self.assertEqual(delegate.load_config()["tiers"], {"deep": [["codex", "m1", "high"]]})
        self.assertIsNone(self.req("POST", "/api/tiers", {"tiers": None})[1]["tiers"])

    def test_custom_add_and_delete(self):
        self.assertEqual(self.req("POST", "/api/custom", {"name": "kimi", "spec": {"run": ["kimi", "-p"]}})[0], 400)
        self.assertEqual(self.req("POST", "/api/custom", {"name": "codex", "spec": {"run": ["x", "{brief}"]}})[0], 400)
        ok = {"name": "kimi", "spec": {"run": ["kimi", "-p", "{brief}"], "read_only_args": ["--plan"]}}
        self.assertEqual(self.req("POST", "/api/custom", ok)[0], 200)
        self.assertEqual(delegate.load_config()["custom"]["kimi"]["read_only_args"], ["--plan"])
        self.assertEqual(self.req("POST", "/api/custom", {"name": "kimi", "delete": True})[0], 200)
        self.assertEqual(delegate.load_config()["custom"], {})


if __name__ == "__main__":
    unittest.main()
