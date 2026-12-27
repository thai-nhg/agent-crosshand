"""Kit self-check without calling real workers: uv run python -m unittest discover tests"""
import atexit
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parent.parent
# never touch the real ~/.agent-crosshand
os.environ["CROSSHAND_HOME"] = tempfile.mkdtemp(prefix="crosshand-test-")
atexit.register(shutil.rmtree, os.environ["CROSSHAND_HOME"], True)
os.environ["CROSSHAND_COOLDOWN"] = "0"  # the kit's own .handoff/log.jsonl must not reorder auto in tests
os.environ["CROSSHAND_KEEP"] = "0"  # tests that dispatch in the kit itself must not keep transcripts there
sys.path.insert(0, str(KIT / "scripts"))
import delegate  # noqa: E402
import panel  # noqa: E402
import probe  # noqa: E402


def py(script: Path, *args: str, cwd: Path = KIT, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(script), *args], cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", env=env)


def args(**kw) -> SimpleNamespace:
    base = dict(agent="auto", brief="x", write=False, model=None, effort=None, session=None, role=None,
                diff=False, timeout=5, label=None, review=None, gate=False, dry_run=False,
                allow=None, fallback=False, on_fail="keep")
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
            self.assertEqual((j["agent"], j["exit_code"]), ("codex", 5))  # missing CLI: no worker left
            self.assertIn("codex: missing", j["error"])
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
        self.assertEqual(b("agy", "x", write=True, model="m", effort="high", session="s")[-6:],
                         ["--conversation", "s", "--effort", "high", "--model", "m"])
        c = b("codex", "x", effort="low", session="s", out="o")
        self.assertEqual(c[:4], ["codex", "exec", "resume", "s"])
        self.assertIn('sandbox_mode="read-only"', c)
        self.assertIn('model_reasoning_effort="low"', c)
        self.assertEqual(c[-1], "-")  # the brief goes in through stdin
        self.assertIn("--sandbox", b("codex", "x", write=True, out="o"))
        k = b("kiro", "x", session="s", effort="xhigh")
        self.assertIn("--resume-id", k)
        self.assertEqual(k[-1], "x")
        p = b("copilot", "x", session="s", effort="medium", model="m", out="u")
        for pair in (["--session-id", "s"], ["--reasoning-effort", "medium"], ["--model", "m"]):
            self.assertEqual(p[p.index(pair[0]) + 1], pair[1])


class Approvals(unittest.TestCase):
    """Workers keep their skills/MCP; blocked tools and questions come back as `needs:` (exit 4)."""

    def test_allow_maps_per_cli(self):
        b, allow = delegate.build_cmd, ["context7/resolve-library-id"]
        a = b("agy", "x", allow=allow)
        self.assertEqual(json.loads(a[a.index("--settings") + 1]),
                         {"permissions": {"allow": ["mcp(context7/resolve-library-id)"], "deny": ["write_file(*)", "command(*)"]}})
        ro = b("agy", "x")  # plan mode alone still writes files
        self.assertEqual(json.loads(ro[ro.index("--settings") + 1]), {"permissions": {"deny": ["write_file(*)", "command(*)"]}})
        self.assertNotIn("--settings", b("agy", "x", write=True))
        self.assertIn("--trust-tools=fs_read,fs_write,@context7/resolve-library-id", b("kiro", "x", write=True, allow=allow))
        self.assertIn('mcp_servers.context7.tools.resolve-library-id.approval_mode="approve"', b("codex", "x", out="o", allow=allow))
        self.assertIn('mcp_servers.neon.default_tools_approval_mode="approve"', b("codex", "x", out="o", allow=["neon"]))
        c = b("copilot", "x", out="u", allow=allow + ["neon"])
        self.assertEqual([c[i + 1] for i, v in enumerate(c) if v == "--allow-tool"], ["context7(resolve-library-id)", "neon"])

    def test_agy_denied_becomes_needs(self):
        # real output, 2026-12-11
        r = delegate.parse_agy('{"conversation_id":"c1","status":"SUCCESS","response":"","denied_actions":'
                               '[{"action":"mcp","display_name":"McpContext7Resolve-library-id"}]}')
        self.assertEqual(r["answer"], "")
        self.assertEqual(delegate.agy_need({"action": "mcp", "display_name": "McpContext7Resolve-library-id"},
                                           ["Neon", "context7"]), "allow context7/resolve-library-id")
        self.assertEqual(delegate.agy_need({"action": "shell", "display_name": "rm x"}, []), "blocked shell: rm x")

    def test_kiro_denied_becomes_needs(self):
        out = ('{"type":"sessionUpdate","data":{"sessionId":"k1","update":{"sessionUpdate":"tool_call","toolCallId":"t1",'
               '"title":"Running: @aws-mcp/aws___search_documentation"}}}\n'
               '{"type":"sessionUpdate","data":{"sessionId":"k1","update":{"sessionUpdate":"tool_call_update","toolCallId":"t1",'
               '"status":"failed","title":"aws___search_documentation","content":[{"type":"content","content":{"type":"text",'
               '"text":"Permission request failed: tool permission approval is not supported in non-interactive mode."}}]}}}\n'
               '{"type":"runFinished","data":{"sessionId":"k1","status":"success","finalText":"Tool bị chặn"}}')
        r = delegate.parse_kiro(out)
        self.assertEqual(r["needs"], ["allow aws-mcp/aws___search_documentation"])

    def test_needs_line_exit_4_and_resume_hint(self):
        with tempfile.TemporaryDirectory() as d:
            old, delegate.ROOT = delegate.ROOT, Path(d)
            fake = lambda *_a, **_k: delegate.result(answer="Đã đọc README.\nNEEDS: answer Dùng Postgres hay SQLite?",  # noqa: E731
                                                     session="s1")
            out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n")
            try:
                with mock.patch("delegate.call_cli", fake), mock.patch.object(sys, "stdout", out), \
                        mock.patch.object(sys, "argv", ["delegate.py", "kiro", "x", "--allow", "aws-mcp/search", "--gate"]):
                    (Path(d) / ".claude").mkdir()
                    (Path(d) / ".claude" / "gate.txt").write_text("exit 1", encoding="utf-8")
                    rc = delegate.main()
            finally:
                delegate.ROOT = old
            out.flush()
            text = out.buffer.getvalue().decode()
            self.assertEqual(rc, 4)  # not 3: the gate waits until the worker is done
            self.assertEqual(text, "Đã đọc README.\nneeds: answer Dùng Postgres hay SQLite?\nsession: s1\n")
            line = json.loads((Path(d) / ".handoff" / "log.jsonl").read_text(encoding="utf-8"))
            self.assertEqual((line["needs"], line["allow"], line["gate"]), (["answer Dùng Postgres hay SQLite?"], ["aws-mcp/search"], None))

    def test_cli_found_tool_wins_over_worker_guess(self):
        fake = lambda *_a, **_k: delegate.result(answer="x\nNEEDS: allow aws-mcp/search guess\nNEEDS: answer Vùng nào?",  # noqa: E731
                                                 needs=["allow aws-mcp/aws___search_documentation"])
        with mock.patch("delegate.call_cli", fake):
            r = delegate.call("kiro", "b", args(agent="kiro"), None)
        self.assertEqual((r["answer"], r["needs"]), ("x", ["allow aws-mcp/aws___search_documentation", "answer Vùng nào?"]))

    def test_bad_allow_is_usage_error(self):
        self.assertEqual(delegate.dispatch(args(agent="kiro", allow=["rm -rf"]))["rc"], 2)


class LiveView(unittest.TestCase):
    """Panel-only activity of a running worker, kept transcripts, resume commands. Nothing is printed."""

    def test_resume_cmd(self):
        r = delegate.resume_cmd
        self.assertEqual([r(a, "s1") for a in ("codex", "kiro", "agy", "copilot", "kimi")],
                         ["codex resume s1", "kiro-cli chat --resume-id s1", "agy --conversation s1",
                          "copilot --session-id s1", None])
        self.assertIsNone(r("codex", None))

    def test_streaming_run_same_result_and_timeout(self):
        seen = []
        child = [sys.executable, "-c", "import sys; print('a'); print('b'); print('e', file=sys.stderr)"]
        r = delegate.run(child, 30, lambda stream, line: seen.append((stream, line)))
        self.assertEqual((r.returncode, r.stdout.splitlines(), r.stderr.strip()), (0, ["a", "b"], "e"))
        self.assertEqual(sorted(seen), [("err", "e"), ("out", "a"), ("out", "b")])
        slow = [sys.executable, "-c", "import time; print('x', flush=True); time.sleep(30)"]
        self.assertEqual(delegate.run(slow, 1, lambda *_: None).returncode, 124)

    def test_activity_per_cli(self):
        act = delegate.activity
        kiro = ('{"type":"sessionUpdate","data":{"update":{"sessionUpdate":"tool_call","toolCallId":"t1",'
                '"title":"Running: @aws-mcp/aws___search_documentation"}}}')
        self.assertEqual(act("kiro", "out", kiro), [("tool", "@aws-mcp/aws___search_documentation")])
        # real agy stream-json lines, 2026-12-11
        agy_tool = json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE",
                               "tool_name": "read_file", "tool_info": {"name": "read_file", "parameters": {"Path": "README.md"}}}})
        self.assertEqual(act("agy", "out", agy_tool), [("tool", "read_file README.md")])
        self.assertEqual(act("agy", "out", '{"event":"step_update","step_update":{"step_type":"agent_response",'
                                           '"text_delta":"Tôi đã"}}'), [("chunk", "Tôi đã")])
        self.assertEqual(act("codex", "out", '{"type":"item.started","item":{"type":"command_execution","command":"ls"}}'),
                         [("tool", "$ ls")])
        self.assertEqual(act("copilot", "out", "hello"), [("say", "hello")])
        self.assertEqual(act("kiro", "err", "[denied] x"), [("err", "[denied] x")])
        self.assertEqual(act("kiro", "out", "not json"), [])

    def test_live_joins_text_and_caps_size(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "1.log"
            live = delegate.Live(f)
            for part in ("Xin ", "chào"):
                live.feed("agy", "out", json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": part}}))
            live.feed("kiro", "err", "boom")
            live.feed("agy", "out", json.dumps({"event": "step_update", "step_update": {
                "step_type": "agent_response", "text_delta": "từ " * 120}}))  # > 300 chars: cut at a space
            live.flush()
            said = [json.loads(l)["text"] for l in f.read_text(encoding="utf-8").splitlines()[2:]]
            self.assertTrue(all(x.split()[-1] == "từ" for x in said) and len(said) == 2, said)
            lines = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(l["kind"], l["text"]) for l in lines][:2], [("say", "Xin chào"), ("err", "boom")])
            with mock.patch.object(delegate, "LIVE_MAX", f.stat().st_size + 10):
                for _ in range(5):
                    live.write("say", "x" * 100)
            self.assertIn("cắt bớt", f.read_text(encoding="utf-8").splitlines()[-1])

    def test_transcript_kept_and_pruned(self):
        root = Upgrades.in_root(self)
        sessions = root / ".handoff" / "sessions"
        sessions.mkdir(parents=True)
        for i in range(3):
            (sessions / f"2026010{i}T000000-kiro-1.log").write_text("x", encoding="utf-8")
        with_config({})
        fake = lambda *_a, **_k: delegate.result(answer="ok", session="s9")  # noqa: E731
        with mock.patch("delegate.call_cli", fake), mock.patch.object(delegate, "KEEP", 2):
            res = delegate.dispatch(args(agent="kiro"))
        self.assertTrue(panel.TRANSCRIPT.match(res["transcript"]), res["transcript"])
        self.assertEqual(sorted(f.name for f in sessions.iterdir()), ["20260102T000000-kiro-1.log", res["transcript"]])
        self.assertIn("kiro", (sessions / res["transcript"]).read_text(encoding="utf-8"))  # the "start" line
        self.assertFalse(list((root / ".handoff" / "running").glob("*")))
        delegate.log(args(agent="kiro"), {"agent": "kiro", "session": "s9"}, res)
        line = delegate.read_log()[-1]
        self.assertEqual((line["resume"], line["transcript"]), ("kiro-cli chat --resume-id s9", res["transcript"]))


class Parsers(unittest.TestCase):
    # trimmed from real CLI output (2026-12)
    def test_codex(self):
        out = ('{"type":"thread.started","thread_id":"t1"}\n'
               '{"type":"item.completed","item":{"type":"error","message":"config warning"}}\n'
               '{"type":"turn.completed","usage":{"input_tokens":19330,"cached_input_tokens":9984,"output_tokens":5}}')
        self.assertEqual(delegate.parse_codex(out),
                         ("t1", {"input": 19330, "cached": 9984, "output": 5}, [], []))

    def test_agy_stream_json(self):
        out = ('{"event":"init","conversation_id":"c1"}\n'
               '{"event":"result","result":{"conversation_id":"c1","status":"SUCCESS","response":"OK",'
               '"usage":{"input_tokens":5,"output_tokens":2,"cache_read_tokens":1}}}')
        r = delegate.parse_agy(out)
        self.assertEqual((r["answer"], r["session"], r["tokens"]), ("OK", "c1", {"input": 5, "cached": 1, "output": 2}))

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


class Rename(unittest.TestCase):
    def test_config_copied_from_old_home(self):
        with tempfile.TemporaryDirectory() as d:
            old, new = Path(d) / ".ai-orchestration" / "agents.json", Path(d) / ".agent-crosshand" / "agents.json"
            old.parent.mkdir()
            old.write_text(json.dumps({"tiers": {"deep": [["codex", None, None]]}}), encoding="utf-8")
            with mock.patch.object(delegate, "CONFIG", new), mock.patch.object(delegate, "OLD_CONFIG", old), \
                    mock.patch.dict(os.environ, {"CROSSHAND_HOME": ""}):
                self.assertEqual(delegate.load_config()["tiers"], {"deep": [["codex", None, None]]})
            self.assertTrue(new.exists() and old.exists())


class PanelLang(unittest.TestCase):
    def test_every_ui_string_has_english(self):
        page = panel.PAGE
        keys = set(re.findall(r'T\("((?:[^"\\]|\\.)*)"\)', page))
        # static header text is translated by key too (the tree walk in the page)
        keys |= {"Sơ đồ", "Đang chạy", "Ưu tiên", "Mục", "Giao diện", "Theo hệ thống", "Sáng", "Tối", "Ngôn ngữ"}
        en = set(re.findall(r'"((?:[^"\\]|\\.)*)":', page[page.index("const EN = {"):page.index("const T = ")]))
        self.assertEqual(sorted(keys - en), [])


class Install(unittest.TestCase):
    def test_install_twice_then_roles_work_in_project(self):
        # Windows can briefly lock files of the child processes; a leftover temp dir is harmless
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            proj = Path(d)
            (proj / ".claude/commands").mkdir(parents=True)
            for old in ("aio.md", "aio-overview.md"):  # older command names
                (proj / ".claude/commands" / old).write_text("old command", encoding="utf-8")
            (proj / ".agents/skills/aio").mkdir(parents=True)
            (proj / ".claude/AI_ORCHESTRATION").mkdir()  # folder name before the rename
            for _ in range(2):
                r = py(KIT / "scripts" / "install.py", str(proj), env={**os.environ, "PATH": ""})
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("not found: codex, agy", r.stdout)  # probe ran
            self.assertEqual((proj / "AGENTS.md").read_text(encoding="utf-8").count("## Dispatch"), 1)
            self.assertEqual((proj / ".gitignore").read_text(encoding="utf-8").splitlines().count(".handoff/"), 1)
            for f in (".claude/delegate.py", ".claude/probe.py", ".claude/panel.py", "CLAUDE.md", ".handoff/STATE.md",
                      ".claude/crosshand/core/reviewer-agent.md", ".claude/commands/ach-overview.md", ".claude/commands/ach-panel.md",
                      ".claude/commands/ach-probe.md", ".claude/commands/ach-room.md", ".claude/room.py", ".claude/room_mcp.py",
                      ".claude/console_win.py", ".agents/skills/ach/SKILL.md"):
                self.assertTrue((proj / f).is_file(), f)
            self.assertFalse((proj / ".claude/commands/aio.md").exists())
            self.assertFalse((proj / ".claude/commands/aio-overview.md").exists())
            self.assertFalse((proj / ".agents/skills/aio").exists())
            self.assertFalse((proj / ".claude/AI_ORCHESTRATION").exists())
            stamp = json.loads((proj / ".claude/crosshand-version.json").read_text(encoding="utf-8"))
            self.assertEqual((stamp["version"], stamp["source"]), (delegate.kit_version(KIT)["version"], "clone"))

            r = py(proj / ".claude" / "room.py", "status", cwd=proj)
            self.assertEqual((r.returncode, r.stdout[:11]), (0, "No room yet"), r.stderr)

            # re-install refreshes role files
            role = proj / ".claude/crosshand/core/reviewer-agent.md"
            role.write_text("stale", encoding="utf-8")
            py(KIT / "scripts" / "install.py", str(proj), env={**os.environ, "PATH": ""})
            self.assertNotEqual(role.read_text(encoding="utf-8"), "stale")

            # installed delegate.py finds roles under .claude/crosshand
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

        def fake_call(agent, brief, a, model, effort=None, allow=()):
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


class Upgrades(unittest.TestCase):
    """--dry-run, --label, cooldown, --gate, --review."""

    def in_root(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        old = delegate.ROOT
        delegate.ROOT = Path(d.name)
        self.addCleanup(setattr, delegate, "ROOT", old)
        return Path(d.name)

    def logged(self, root):
        return [json.loads(l) for l in (root / ".handoff" / "log.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_dry_run_calls_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            r = py(KIT / "scripts" / "delegate.py", "codex", "x", "--dry-run", cwd=Path(d))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("1. codex", r.stdout)
            self.assertFalse((Path(d) / ".handoff" / "log.jsonl").exists())

    def test_label_checked_and_logged(self):
        self.assertEqual(delegate.dispatch(args(agent="codex", label="x" * 81))["rc"], 2)
        with tempfile.TemporaryDirectory() as d:
            py(KIT / "scripts" / "delegate.py", "codex", "x", "--label", "login fix", cwd=Path(d),
               env={**os.environ, "PATH": ""})
            self.assertEqual(self.logged(Path(d))[0]["label"], "login fix")

    def test_cooldown_moves_agent_last_until_it_succeeds(self):
        root = self.in_root()
        (root / ".handoff").mkdir()
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        line = {"ts": now, "agent": "kiro", "model": None, "exit_code": 0,
                "failed": [{"agent": "codex", "model": None, "error": "usage limit (quota)"}]}
        (root / ".handoff" / "log.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
        cfg = {"detected": {}, "custom": {}, "tiers": {"standard": [["codex", None, None], ["kiro", None, None]]}}
        with mock.patch.object(delegate, "COOLDOWN_MIN", 30), mock.patch("delegate.shutil.which", lambda e: e):
            self.assertEqual([t[0] for t in delegate.attempts(args(), cfg)[0]], ["kiro", "codex"])
            self.assertEqual(delegate.attempts(args(agent="codex"), cfg)[0][0][0], "codex")  # named agent: untouched
            with open(root / ".handoff" / "log.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": now, "agent": "codex", "model": None, "exit_code": 0}) + "\n")
            self.assertEqual([t[0] for t in delegate.attempts(args(), cfg)[0]], ["codex", "kiro"])

    def test_failed_tries_recorded(self):
        self.in_root()
        with_config({"tiers": {"standard": [["codex", None, None], ["kiro", None, None]]}})
        fake = lambda agent, *_a, **_k: delegate.result(answer="OK") if agent == "kiro" else \
            delegate.result(error="quota exceeded")  # noqa: E731
        with mock.patch("delegate.call", fake), mock.patch("delegate.shutil.which", lambda e: e):
            res = delegate.dispatch(args())
        self.assertEqual(res["failed"], [{"agent": "codex", "model": None, "error": "quota exceeded", "kind": "quota"}])

    def test_gate(self):
        with_config({"custom": {"echo": {"run": [sys.executable, "-c", "print('done')", "{brief}"]}}})
        with tempfile.TemporaryDirectory() as d:
            run = lambda: py(KIT / "scripts" / "delegate.py", "echo", "x", "--gate", cwd=Path(d))  # noqa: E731
            self.assertEqual(run().returncode, 2)  # no .claude/gate.txt
            (Path(d) / ".claude").mkdir()
            (Path(d) / ".claude" / "gate.txt").write_text("# check\nexit 1\n", encoding="utf-8")
            r = run()
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn("gate: FAIL exit 1", r.stdout)
            (Path(d) / ".claude" / "gate.txt").write_text("exit 0", encoding="utf-8")
            r = run()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("done", r.stdout)
            self.assertIn("gate: pass", r.stdout)
            self.assertEqual([l.get("gate") for l in self.logged(Path(d))], ["fail", "pass"])

    def test_review_by_another_agent(self):
        self.assertEqual(delegate.dispatch(args(agent="codex", review="auto"))["rc"], 2)  # needs --write
        root = self.in_root()
        with_config({"tiers": {"standard": [["codex", None, None], ["kiro", None, None]]}})
        seen = []

        def fake_call(agent, brief, a, model, effort=None, allow=()):
            seen.append((agent, a.write, a.role))
            return delegate.result(answer=f"{agent} ok")
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n")
        argv = ["delegate.py", "auto", "fix login", "--write", "--review", "--label", "demo"]
        with mock.patch("delegate.call", fake_call), mock.patch("delegate.shutil.which", lambda e: e), \
                mock.patch("delegate.changed_files", return_value=["a.py"]), mock.patch.object(sys, "argv", argv), \
                mock.patch.object(sys, "stdout", out):
            rc = delegate.main()
        out.flush()
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [("codex", True, None), ("kiro", False, "reviewer")])
        self.assertIn("--- review (kiro) ---\nkiro ok", out.buffer.getvalue().decode())
        self.assertEqual([(l["agent"], l["label"], l["review_of"]) for l in self.logged(root)],
                         [("codex", "demo", None), ("kiro", "demo", "codex")])


class Review(unittest.TestCase):
    """--review: a real, independent, read-only review, or an exit code that says there was none."""

    def setUp(self):
        self.root = Upgrades.in_root(self)
        with_config({"tiers": {"standard": [["codex", None, None], ["kiro", None, None], ["copilot", None, None]]}})

    def main(self, *argv, out_of_quota=(), reviewer=None):
        """(exit code, stdout, calls as (agent, write)) of one command line; `reviewer` = what the review call returns."""
        self.seen, self.allowed, self.err = [], [], io.TextIOWrapper(io.BytesIO(), encoding="utf-8")

        def fake(agent, brief, a, model, effort=None, allow=()):
            self.seen.append((agent, a.write))
            self.allowed.append(list(allow))
            if agent in out_of_quota:
                return delegate.result(error="usage limit reached, try again in 2h")
            return reviewer if reviewer and not a.write else delegate.result(answer=f"{agent} ok", session="s1")
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n")
        with mock.patch("delegate.call", fake), mock.patch("delegate.shutil.which", lambda e: e), \
                mock.patch("delegate.changed_files", return_value=["a.py"]), mock.patch("delegate.refresh_kit"), \
                mock.patch.object(sys, "argv", ["delegate.py", *argv]), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", self.err):
            rc = delegate.main()
        out.flush()
        self.err.flush()
        return rc, out.buffer.getvalue().decode()

    def test_runs_with_on_fail_revert(self):
        rc, out = self.main("codex", "x", "--write", "--review", "--on-fail", "revert")
        self.assertEqual((rc, self.seen), (0, [("codex", True), ("kiro", False)]), out)

    def test_no_review_is_exit_6(self):
        for reviewer in (delegate.result(error="unknown option --foo"), delegate.result(answer="", session="s2", needs=["allow db/read"])):
            rc, out = self.main("codex", "x", "--write", "--review", "kiro", reviewer=reviewer)
            self.assertEqual(rc, 6, out)
            self.assertIn("codex ok", out)
        rc, out = self.main("codex", "x", "--write", "--review", "kiro", out_of_quota=("kiro",))
        self.assertEqual(rc, 6, out)
        rc, out = self.main("codex", "x", "--write", "--review", "kiro", "--json", out_of_quota=("kiro",))
        out = json.loads(out)
        self.assertEqual((rc, out["exit_code"], out["review"]["exit_code"], out["answer"]), (6, 6, 5, "codex ok"))
        waits = delegate.result(answer="", session="s2", needs=["allow db/read"])
        out = json.loads(self.main("codex", "x", "--write", "--review", "kiro", "--json", reviewer=waits)[1])
        self.assertEqual((out["exit_code"], out["review"]["needs"]), (6, ["allow db/read"]))

    def test_failed_gate_stays_exit_3(self):
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "gate.txt").write_text("exit 1", encoding="utf-8")
        self.assertEqual(self.main("codex", "x", "--write", "--gate", "--review", "kiro", out_of_quota=("kiro",))[0], 3)

    def test_never_by_the_writer(self):
        rc, out = self.main("codex", "x", "--write", "--review", "codex")
        self.assertEqual((rc, self.seen), (0, [("codex", True), ("kiro", False)]))
        self.assertIn("--- review (kiro) ---", out)
        self.assertIn("[--review] codex", self.err.buffer.getvalue().decode())
        rc, out = self.main("codex", "x", "--write", "--fallback", "--review", "kiro", out_of_quota=("codex",))
        self.assertEqual((rc, self.seen[1], self.seen[-1]), (0, ("kiro", True), ("copilot", False)), out)

    def test_reviewer_does_not_get_the_writers_tools(self):
        cfg = delegate.load_config()
        delegate.save_config({**cfg, "allow": {"kiro": ["docs/search"]}})
        self.main("codex", "x", "--write", "--allow", "db/drop", "--review", "kiro")
        self.assertEqual(self.allowed, [["db/drop"], ["docs/search"]])

    def test_answer_names_the_agent_when_it_is_not_the_one_asked(self):
        self.assertIn("session: s1\nagent: kiro", self.main("codex", "x", "--fallback", out_of_quota=("codex",))[1])
        self.assertNotIn("agent:", self.main("codex", "x", "--fallback")[1])


class Fallback(unittest.TestCase):
    """Mid-run fallback: error kinds, handoff to the next agent, --on-fail, reset times, --fallback, exit 5."""

    def setUp(self):
        self.root = Upgrades.in_root(self)
        with_config({"tiers": {"standard": [["codex", None, None], ["kiro", None, None]]}})

    def go(self, fake, **kw):
        with mock.patch("delegate.call", fake), mock.patch("delegate.shutil.which", lambda e: e):
            return delegate.dispatch(args(**kw))

    def git_repo(self):
        git = lambda *c: subprocess.run(["git", *c], cwd=self.root, capture_output=True, check=True)  # noqa: E731
        git("init", "-q")
        (self.root / "a.txt").write_text("a0", encoding="utf-8")
        (self.root / "b.txt").write_text("b0", encoding="utf-8")
        git("add", ".")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "x")
        (self.root / "b.txt").write_text("b-dirty", encoding="utf-8")  # dirty before the worker starts

    def test_handoff_carries_activity_to_next_agent(self):
        briefs = []

        def fake(agent, brief, a, model, effort=None, allow=()):
            briefs.append(brief)
            if agent == "codex":
                delegate.LIVE.write("tool", "read src/app.py")
                delegate.LIVE.write("say", "found the bug at line 3")
                return delegate.result(error="You've hit your usage limit. Try again at 3:05 PM.")
            return delegate.result(answer="OK")
        res = self.go(fake)
        self.assertEqual((res["answer"], res["agent"]), ("OK", "kiro"))
        self.assertNotIn("dừng giữa chừng", briefs[0])
        self.assertIn("Agent codex (model mặc định) dừng giữa chừng: You've hit your usage limit", briefs[1])
        self.assertIn("read src/app.py; found the bug at line 3", briefs[1])
        self.assertEqual(res["failed"][0]["kind"], "quota")
        self.assertIn("cool_until", res["failed"][0])

    def write_try(self, on_fail):
        self.git_repo()
        briefs = []

        def fake(agent, brief, a, model, effort=None, allow=()):
            briefs.append(brief)
            if agent == "codex":
                (self.root / "a.txt").write_text("a1", encoding="utf-8")
                (self.root / "b.txt").write_text("b1", encoding="utf-8")
                (self.root / "new.txt").write_text("n", encoding="utf-8")
                return delegate.result(error="RESOURCE_EXHAUSTED")
            return delegate.result(answer="OK")
        res = self.go(fake, write=True, on_fail=on_fail)
        self.assertEqual(res["failed"][0]["touched"], 3)
        return briefs[1], {f: (self.root / f).read_text(encoding="utf-8") if (self.root / f).exists() else None
                           for f in ("a.txt", "b.txt", "new.txt")}

    def test_write_keep_lists_changed_files(self):
        brief, files = self.write_try("keep")
        self.assertIn("File nó đã sửa: a.txt, b.txt, new.txt. Kiểm tra lại", brief)
        self.assertEqual(files, {"a.txt": "a1", "b.txt": "b1", "new.txt": "n"})

    def test_write_revert_restores_files(self):
        brief, files = self.write_try("revert")
        self.assertIn("đã được trả về như cũ: a.txt, b.txt, new.txt", brief)
        self.assertEqual(files, {"a.txt": "a0", "b.txt": "b-dirty", "new.txt": None})

    def test_on_fail_revert_needs_write(self):
        self.assertEqual(delegate.dispatch(args(agent="codex", on_fail="revert"))["rc"], 2)

    def test_reset_at(self):
        now = time.mktime((2026, 12, 11, 14, 0, 0, 0, 0, -1))
        at = lambda *t: time.mktime((*t, 0, 0, 0, -1))  # noqa: E731
        cases = {
            "Rate limited, try again in 3h 20m": now + 12000,
            "please retry in 45 minutes": now + 2700,
            "429 Too Many Requests retry-after: 120": now + 120,
            "quota resets at 2026-12-11T18:30:00": at(2026, 12, 11, 18, 30),
            "usage limit. Try again at 3:05 PM.": at(2026, 12, 11, 15, 5),
            "usage limit. Try again at 1:00 PM": at(2026, 12, 12, 13, 0),  # already past today
            "You've hit your usage limit. Upgrade to Plus to continue using Codex (https://chatgpt.com/explore/plus),"
            " or try again at Dec 12th, 2026 1:20 PM.\nYou've hit": at(2026, 12, 12, 13, 20),
            "try again at Dec 26th, 2026 1:20 PM.": now + 7 * 86400,  # kept within 7 days
            "try again in 5s": now + 60,
            "syntax error in 2 files": None,
            "quota exceeded": None,
        }
        for err, want in cases.items():
            self.assertEqual(delegate.reset_at(err, now), want, err)

    def test_cooling_until_reset_time_then_released(self):
        (self.root / ".handoff").mkdir()
        now = time.time()
        line = lambda ago, until: {"ts": delegate.stamp(now - ago), "agent": "kiro", "model": None, "exit_code": 0,  # noqa: E731
                                   "failed": [{"agent": "codex", "model": None, "error": "usage limit",
                                               "cool_until": delegate.stamp(now + until)}]}
        log = self.root / ".handoff" / "log.jsonl"
        with mock.patch.object(delegate, "COOLDOWN_MIN", 30):
            log.write_text(json.dumps(line(3600, 7200)) + "\n", encoding="utf-8")  # past 30 min, before the reset
            c = delegate.cooling()
            self.assertEqual(list(c), [("codex", None)])
            self.assertAlmostEqual(c[("codex", None)]["until"], now + 7200, delta=2)
            log.write_text(json.dumps(line(3 * 3600, -3600)) + "\n", encoding="utf-8")  # reset time passed
            self.assertEqual(delegate.cooling(), {})

    def test_empty_answer_is_not_success(self):
        with_config({"tiers": {"standard": [["copilot", None, None], ["kiro", None, None]]}})
        seen = []
        done = json.dumps({"type": "runFinished", "data": {"status": "success", "finalText": "OK"}})

        def fake_run(cmd, timeout, on_line=None, stdin=None):
            seen.append(cmd[0])
            out = done if cmd[0] == "kiro-cli" else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")
        with mock.patch("delegate.run", fake_run), mock.patch("delegate.shutil.which", lambda e: e):
            res = delegate.dispatch(args())
        self.assertEqual((res["answer"], seen), ("OK", ["copilot", "copilot", "kiro-cli"]))
        self.assertEqual(res["failed"][0]["kind"], "transient")

    def test_transient_retries_same_agent_once_but_not_after_timeout(self):
        for err, want in (("exit 1: ", ["codex", "codex", "kiro"]), ("timeout after 5s", ["codex", "kiro"]),
                          ("503 overloaded", ["codex", "codex", "kiro"])):
            seen = []

            def fake(agent, *_a, **_k):
                seen.append(agent)
                return delegate.result(answer="OK") if agent == "kiro" else delegate.result(error=err)
            self.go(fake)
            self.assertEqual(seen, want, err)
        seen = []
        self.go(lambda agent, *_a, **_k: seen.append(agent) or delegate.result(error="syntax error"))
        self.assertEqual(seen, ["codex"])  # fatal: stop

    def test_fallback_for_named_agent(self):
        cfg = {"detected": {}, "custom": {}, "tiers": {"standard": [["kiro", None, None], ["codex", None, None],
                                                                    ["copilot", None, None]]}}
        with mock.patch("delegate.shutil.which", lambda e: e):
            names = lambda **kw: [t[0] for t in delegate.attempts(args(agent="codex", **kw), cfg)[0]]  # noqa: E731
            self.assertEqual(names(), ["codex"])
            self.assertEqual(names(fallback=True), ["codex", "kiro", "copilot"])
            self.assertEqual(names(fallback=True, write=True), ["codex", "kiro"])
        out = io.StringIO()
        with mock.patch("delegate.shutil.which", lambda e: e), mock.patch.object(sys, "stdout", out):
            self.assertEqual(delegate.dry_run(args(agent="codex", fallback=True)), 0)
        self.assertIn("2. kiro", out.getvalue())

    GEMINI = ["gemini-helium-high", "gemini-helium-low"]
    OUT = "Individual quota reached. Resets in 118h14m19s."

    def test_agy_tries_its_other_quota_before_the_next_agent(self):
        """Plans differ: with models of another family in agy's list, those have their own quota."""
        rows = {"standard": [["agy", None, "medium"], ["kiro", None, None]]}

        def tries(models, agent="agy", tiers=rows, **kw):
            cfg = {"detected": {"agy": {"models": models}}, "custom": {}, "tiers": tiers}
            with mock.patch("delegate.shutil.which", lambda e: e):
                return [t[:2] for t in delegate.attempts(args(agent=agent, **kw), cfg)[0]]
        agy, claude, kiro = ("agy", None), ("agy", "claude-x"), ("kiro", None)
        plan = [*self.GEMINI, "claude-x", "gpt-y"]
        self.assertEqual(tries(plan), [agy, claude])
        self.assertEqual(tries(plan, fallback=True), [agy, claude, kiro])
        self.assertEqual(tries(plan, agent="auto"), [agy, claude, kiro])
        self.assertEqual(tries(self.GEMINI, fallback=True), [agy, kiro])  # one quota: a second try would be wasted
        self.assertEqual(tries(plan, model="gemini-helium-low"), [("agy", "gemini-helium-low")])  # the user chose
        self.assertEqual(tries(plan, session="s1"), [agy])
        listed = {"standard": [["agy", None, None], ["kiro", None, None], ["agy", "claude-x", None]]}
        self.assertEqual(tries(plan, agent="auto", tiers=listed), [agy, kiro, claude])  # the user's own order wins
        with mock.patch.object(delegate, "AGY_FALLBACK_MODEL", "mine"):
            self.assertEqual(tries(plan), [agy, ("agy", "mine")])

    def agy_run(self, errors, **kw):
        """dispatch() with an agy that has a Claude model; errors: model -> its error. Returns the result and what was called."""
        with_config({"detected": {"agy": {"models": [*self.GEMINI, "claude-x"]}, "kiro": {}}, "tiers": {"standard": [["agy", None, "high"], ["kiro", None, None]]}})
        seen = []

        def fake(agent, brief, a, model=None, *_a, **_k):
            seen.append((agent, model))
            return delegate.result(error=errors[model]) if agent == "agy" and model in errors else delegate.result(answer="OK")
        return self.go(fake, **kw), seen

    def test_agy_one_or_both_quotas_used_up(self):
        both = {None: self.OUT, "claude-x": self.OUT.replace("118h", "3h")}
        for kw in ({"agent": "auto"}, {"agent": "agy", "fallback": True}):
            res, seen = self.agy_run({None: self.OUT}, **kw)
            self.assertEqual((res["answer"], seen), ("OK", [("agy", None), ("agy", "claude-x")]))
            res, seen = self.agy_run(both, **kw)
            self.assertEqual((res["answer"], seen), ("OK", [("agy", None), ("agy", "claude-x"), ("kiro", None)]))
        res, seen = self.agy_run(both, agent="agy")
        self.assertEqual((res["rc"], len(seen)), (5, 2))
        self.assertEqual(res["error"].count("hết nguội lúc"), 2)  # each quota with its own time

    def test_only_a_used_up_quota_leads_to_agys_other_model(self):
        for error in ("exit 124: timeout after 900s", "please login", "agy not found on PATH"):  # would fail, or wait, once more
            res, seen = self.agy_run({None: error}, agent="auto")
            self.assertEqual((res["answer"], seen), ("OK", [("agy", None), ("kiro", None)]), error)

    def test_a_model_the_plan_lost_moves_on(self):
        gone = 'exit 1: status=ERROR error=invalid model selection (--model "claude-x" --effort ""): model claude-x is not recognized as a known model'
        res, seen = self.agy_run({None: self.OUT, "claude-x": gone}, agent="agy", fallback=True)
        self.assertEqual((res["answer"], seen[-1]), ("OK", ("kiro", None)))
        res, _ = self.agy_run({"typo": gone}, agent="agy", model="typo")
        self.assertEqual(res["error"], gone)  # the user's own typo: agy's full message, with its list of models

    def test_session_only_for_first_agent(self):
        sessions, briefs = [], []

        def fake(agent, brief, a, *_a, **_k):
            sessions.append(a.session)
            briefs.append(brief)
            return delegate.result(answer="OK") if agent == "kiro" else delegate.result(error="quota")
        self.go(fake, agent="codex", fallback=True, session="s1")
        self.assertEqual(sessions, ["s1", None])
        self.assertNotIn("AGENTS.md", briefs[0])
        self.assertIn("AGENTS.md", briefs[1])

    def test_all_out_is_exit_5(self):
        def fake(agent, *_a, **_k):
            return delegate.result(error="usage limit, try again in 2h" if agent == "codex" else "not authenticated")
        a = args()
        res = self.go(fake)
        rc, _ = delegate.finish(a, res, time.monotonic())
        self.assertEqual(rc, 5)
        self.assertIn("codex: quota, hết nguội lúc", res["error"])
        self.assertIn("kiro: auth", res["error"])
        self.assertTrue(delegate.text(a, res, rc).startswith("không còn worker"))
        logged = json.loads((self.root / ".handoff" / "log.jsonl").read_text(encoding="utf-8"))
        self.assertEqual([f["agent"] for f in logged["failed"]], ["codex", "kiro"])


class Health(unittest.TestCase):
    """Circuit breaker, per-agent parallel limit, login check, panel usage/cooling/resumable."""

    def setUp(self):
        self.root = Upgrades.in_root(self)
        (self.root / ".handoff" / "running").mkdir(parents=True)
        self.now = time.time()
        self.cfg = {"detected": {}, "custom": {}, "tiers": {"standard": [["codex", None, None], ["kiro", None, None]]}}

    def write_log(self, *lines):
        (self.root / ".handoff" / "log.jsonl").write_text(
            "".join(json.dumps({"agent": "codex", "model": None, **l}) + "\n" for l in lines), encoding="utf-8")

    def at(self, minutes, **kw):
        return {"ts": delegate.stamp(self.now + minutes * 60), **kw}

    def cool(self):
        with mock.patch.object(delegate, "COOLDOWN_MIN", 30):
            return delegate.cooling()

    def test_circuit_breaker(self):
        fail = lambda m: self.at(m, exit_code=1, error="boom")  # noqa: E731
        self.write_log(fail(-3), fail(-2))
        self.assertEqual(self.cool(), {})  # two in a row: not yet
        self.write_log(fail(-3), fail(-2), fail(-1))
        c = self.cool()[("codex", None)]
        self.assertEqual(c["reason"], "lỗi liên tiếp")
        self.assertAlmostEqual(c["until"], self.now + 9 * 60, delta=2)
        self.write_log(fail(-40), fail(-39), fail(-38), fail(-5))  # failed again right after cooling: 20 min
        self.assertAlmostEqual(self.cool()[("codex", None)]["until"], self.now + 15 * 60, delta=2)
        self.write_log(fail(-3), fail(-2), fail(-1), self.at(0, exit_code=0))
        self.assertEqual(self.cool(), {})
        self.write_log(fail(-30), fail(-20), fail(-1))  # not within 15 minutes
        self.assertEqual(self.cool(), {})

    def test_parallel_limit_and_missing_login(self):
        for pid in (1, 2):
            (self.root / ".handoff" / "running" / f"{pid}.json").write_text(
                json.dumps({"agent": "codex", "deadline": self.now + 600}), encoding="utf-8")
        with mock.patch("delegate.shutil.which", lambda e: e), mock.patch.object(delegate, "MAX_PARALLEL", 2):
            names = lambda **kw: [t[0] for t in delegate.attempts(args(**kw), self.cfg)[0]]  # noqa: E731
            self.assertEqual(names(), ["kiro", "codex"])
            self.assertEqual(names(agent="codex"), ["codex"])  # named: only a warning
            for f in (self.root / ".handoff" / "running").glob("*.json"):
                f.unlink()
            self.assertEqual(names(), ["codex", "kiro"])
            self.cfg["detected"] = {"codex": {"auth": "missing"}, "kiro": {"auth": "ok"}}
            self.assertEqual(names(), ["kiro", "codex"])

    def test_probe_login_status(self):
        rcs = {"codex": 0, "kiro-cli": 1, "agy": 127}
        with mock.patch("delegate.run", lambda cmd, t: subprocess.CompletedProcess(cmd, rcs[cmd[0]], "", "")):
            self.assertEqual([probe.auth_status(a) for a in ("codex", "kiro", "agy", "copilot")],
                             ["ok", "missing", "unknown", "unknown"])

    def test_panel_usage_cooling_resumable(self):
        self.write_log(self.at(-5, agent="kiro", exit_code=1, error="boom", session="s1", resume="kiro-cli chat --resume-id s1",
                               tokens={"input": 10, "output": 2}),
                       self.at(-4, agent="kiro", exit_code=0, tokens={"input": 5, "output": 1}),
                       self.at(-3, exit_code=0, failed=[{"agent": "agy", "model": None, "error": "quota",
                                                          "cool_until": delegate.stamp(self.now + 3600)}]),
                       self.at(-60 * 24 * 3, agent="kiro", exit_code=0, tokens={"input": 100, "output": 0}))
        with mock.patch.object(delegate, "COOLDOWN_MIN", 30):
            st = panel.state()
        if time.strftime("%Y-%m-%d", time.localtime(self.now - 300)) == time.strftime("%Y-%m-%d"):  # not just past midnight
            self.assertEqual(st["usage"]["kiro"]["today"], {"calls": 2, "input": 15, "output": 3})
        self.assertEqual(st["usage"]["kiro"]["week"]["calls"], 3)
        self.assertEqual(list(st["cooling"]), ["agy|"])
        self.assertEqual([r["session"] for r in st["resumable"]], ["s1"])
        self.assertIn("cooling   agy until", panel.overview(st))
        self.assertIn("Can resume", panel.overview(st))

    def test_agents_follow_this_machine(self):
        on_path = {"kiro-cli", "codex", "mine"}
        cfg = {**self.cfg, "custom": {"mine": {"run": ["mine", "{brief}"]}}}
        with mock.patch("panel.shutil.which", lambda e: e if e in on_path else None):
            tiers = {"deep": [["mine", None, None], ["gone", None, None]], "standard": [["agy", None, None], ["kiro", None, None]]}
            self.assertEqual(panel.agents_here(cfg, tiers), ["mine", "kiro", "codex"])  # priority order; agy is not on PATH
            self.assertEqual(panel.agents_here(cfg, {}), ["codex", "kiro", "mine"])

    def test_orchestrator_is_whoever_calls(self):
        def who(**env):
            with mock.patch.dict(os.environ, env, clear=True):
                return delegate.caller()
        self.assertEqual(who(), None)
        self.assertEqual(who(AI_AGENT="claude-code_2-1-358_agent"), "claude-code")
        self.assertEqual(who(AI_AGENT="claude-code_2-1-358_agent", CODEX_THREAD_ID="x"), "codex")  # codex started inside Claude Code


class Packaging(unittest.TestCase):
    """uv tool package: version stamp, auto refresh of .claude/, new-version notice."""

    def setUp(self):
        self.root = Upgrades.in_root(self)
        (self.root / ".claude").mkdir()

    def stamp(self, **kw):
        (self.root / ".claude" / "crosshand-version.json").write_text(
            json.dumps({"version": "0.1.0", "commit": "aaa", "source": "tool", **kw}), encoding="utf-8")

    def test_cli_version_and_quiet_install(self):
        r = py(KIT / "agent_crosshand" / "cli.py", "version", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["source"], "clone")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            r = py(KIT / "agent_crosshand" / "cli.py", "install", d, "--quiet")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(len(r.stdout.strip().splitlines()), 1, r.stdout)  # no probe, no hints
            self.assertTrue((Path(d) / ".claude" / "crosshand-version.json").is_file())

    def refresh(self, tool_version):
        calls = []

        def fake_run(cmd, timeout, on_line=None):
            calls.append(cmd[1])
            out = json.dumps({"version": tool_version, "commit": "aaa", "source": "tool"}) if cmd[1] == "version" else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")
        with mock.patch("delegate.run", fake_run), mock.patch("delegate.shutil.which", lambda e: e):
            delegate.refresh_kit()
        return calls

    def test_refresh_when_tool_is_newer(self):
        self.stamp()
        self.assertEqual(self.refresh("0.2.0"), ["version", "install"])
        self.assertEqual(self.refresh("0.3.0"), [])  # checked less than an hour ago
        (self.root / ".handoff" / "kit-check.json").unlink()
        self.stamp(version="0.2.0")
        self.assertEqual(self.refresh("0.2.0"), ["version"])  # same version: nothing to copy
        (self.root / ".handoff" / "kit-check.json").unlink()
        self.stamp(source="clone")
        self.assertEqual(self.refresh("9.9.9"), [])  # installed from a clone: git pull is the user's call

    def test_update_notice_cached_a_day(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        runs = []

        def fake(cmd, **kw):
            runs.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "bbbbbbbbbb\tHEAD\n", "")
        with mock.patch.object(delegate, "CONFIG", home / "agents.json"), mock.patch("delegate.subprocess.run", fake):
            self.assertIsNone(delegate.update_notice())  # no stamp: nothing to compare
            self.stamp()
            self.assertEqual(delegate.update_notice(), "Có bản mới của kit (bbbbbbb): agent-crosshand upgrade")
            self.stamp(commit="bbbbbbbbbb")
            self.assertIsNone(delegate.update_notice())
        self.assertEqual(len(runs), 1)  # cached

    def test_update_notice_for_pypi_install(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        self.stamp(commit=None, version="0.2.0")  # PyPI installs have no commit
        with mock.patch.object(delegate, "CONFIG", home / "agents.json"), \
                mock.patch("delegate.latest_release", return_value="0.10.0"):
            self.assertEqual(delegate.update_notice(), "Có bản mới của kit (0.10.0): agent-crosshand upgrade")
        with mock.patch.object(delegate, "CONFIG", home / "agents.json"), \
                mock.patch("delegate.latest_release", return_value="0.2.0"):
            self.assertIsNone(delegate.update_notice())
        self.assertFalse(delegate.newer("0.9.9", "0.10.0"))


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
        c.request(method, f"{path}{'&' if '?' in path else '?'}t={token}", body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        return r.status, (json.loads(data) if "json" in (r.getheader("Content-Type") or "") else None)

    def test_guards(self):
        self.assertEqual(self.req("GET", "/api/state", token="bad")[0], 403)
        self.assertEqual(self.req("GET", "/api/state", host="evil.example")[0], 403)
        self.assertEqual(self.req("POST", "/api/tiers", {"tiers": None}, origin=False)[0], 403)
        self.assertEqual(self.req("GET", "/")[0], 200)
        self.assertEqual(self.req("GET", "/api/state", host=f"localhost:{self.port}")[0], 200)

    def test_running_status_file(self):
        with tempfile.TemporaryDirectory() as d:
            old, delegate.ROOT = delegate.ROOT, Path(d)
            seen = []

            def fake_call(*_a, **_k):
                seen.extend(delegate.read_running())
                return delegate.result(answer="ok")
            try:
                (Path(d) / ".handoff" / "running").mkdir(parents=True)
                stale = {"pid": 1, "agent": "kiro", "started": 0, "deadline": 1}
                (Path(d) / ".handoff" / "running" / "1.json").write_text(json.dumps(stale), encoding="utf-8")
                with mock.patch.object(delegate, "call", fake_call):
                    delegate.dispatch(args(agent="codex", brief="review   the\nlogin flow", timeout=60))
                self.assertEqual([(r["agent"], r["task"]) for r in seen], [("codex", "review the login flow")])
                self.assertEqual([f.name for f in (Path(d) / ".handoff" / "running").iterdir()], ["1.json"])
                self.assertEqual(self.req("GET", "/api/running"), (200, []))  # stale one skipped
            finally:
                delegate.ROOT = old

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

    def test_activity_endpoint_rejects_bad_names(self):
        for q in ("file=../log.jsonl", "file=x.log", "pid=1a", ""):
            self.assertEqual(self.req("GET", "/api/activity?" + q if q else "/api/activity")[0], 400, q)

    def test_allow_saved_and_validated(self):
        self.assertEqual(self.req("POST", "/api/allow", {"agent": "kiro", "allow": ["bad tool"]})[0], 400)
        self.assertEqual(self.req("POST", "/api/allow", {"agent": "nope", "allow": []})[0], 400)
        st = self.req("POST", "/api/allow", {"agent": "kiro", "allow": ["aws-mcp/search", "aws-mcp/search"]})[1]
        self.assertEqual(st["allow"], {"kiro": ["aws-mcp/search"]})
        self.assertEqual(delegate.load_config()["allow"], {"kiro": ["aws-mcp/search"]})
        self.assertEqual(self.req("POST", "/api/allow", {"agent": "kiro", "allow": []})[1]["allow"], {})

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
