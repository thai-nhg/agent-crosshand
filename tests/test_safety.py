"""What fake calls cannot show: real processes, files and git repos around delegate.py (no real worker calls)."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_kit import KIT, args, py, with_config  # noqa: E402  (also points CROSSHAND_HOME at a temp folder)
import delegate  # noqa: E402

WIN = sys.platform == "win32"
SPAWN = "import subprocess, sys, time\n"


class Sandbox(unittest.TestCase):
    """An empty project folder with its own bin/ first on PATH."""

    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve() / "proj"
        self.bin = self.root.parent / "bin"
        self.root.mkdir()
        self.bin.mkdir()
        for p in (mock.patch.object(delegate, "ROOT", self.root),
                  mock.patch.dict(os.environ, {"PATH": str(self.bin) + os.pathsep + os.environ["PATH"]})):
            p.start()
            self.addCleanup(p.stop)
        with_config({})

    def cli(self, name: str, code: str) -> None:
        """A fake agent CLI: on Windows a .cmd that passes its arguments on with %*, as npm writes them."""
        script = self.bin / f"{name}_cli.py"
        script.write_text(code, encoding="utf-8")
        if WIN:
            (self.bin / f"{name}.cmd").write_text(f'@ECHO off\n"{sys.executable}" "%~dp0{script.name}" %*\n', encoding="utf-8")
        else:
            f = self.bin / name
            f.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
            f.chmod(0o755)

    def dispatch(self, **kw) -> dict:
        self.err = io.StringIO()
        with contextlib.redirect_stderr(self.err):
            return delegate.dispatch(args(**{"timeout": 30, **kw}))


# writes the brief it got to -o, like codex does with its last message
CODEX = """import sys
out = sys.argv[sys.argv.index("-o") + 1]
got = sys.stdin.buffer.read().decode("utf-8") if sys.argv[-1] == "-" else sys.argv[-1]
open(out, "w", encoding="utf-8", newline="").write(got)
print('{"type":"thread.started","thread_id":"t1"}')
"""
HARD = 'line one\nline two "a & echo X>pwned.txt & b > c" %USERNAME% 100% ^ | đ\nline three'


class Brief(Sandbox):
    def test_codex_gets_the_whole_brief(self):
        self.cli("codex", CODEX)
        for session in (None, "t0"):
            res = self.dispatch(agent="codex", brief=HARD, session=session)
            self.assertTrue((res["answer"] or "").startswith(HARD), res)
            self.assertIn("NEEDS: answer", self.raw(HARD, session))  # the rules after the brief arrive too
        self.assertFalse(list(self.root.parent.rglob("pwned.txt")))

    def raw(self, brief, session):
        with mock.patch("delegate.NEEDS", delegate.re.compile("(never)^")):
            return self.dispatch(agent="codex", brief=brief, session=session)["answer"]

    def test_codex_long_brief(self):
        self.cli("codex", CODEX)
        res = self.dispatch(agent="codex", brief="x" * 200_000)
        self.assertTrue((res["answer"] or "").startswith("x" * 200_000), str(res)[:300])

    def test_codex_that_does_not_read_its_input(self):
        self.cli("codex", "import sys; print('usage limit', file=sys.stderr); sys.exit(1)")
        res = self.dispatch(agent="codex", brief="x" * 200_000)
        self.assertEqual(res["failed"][0]["kind"], "quota", str(res)[:300])

    @unittest.skipUnless(WIN, "cmd.exe only")
    def test_other_cmd_agents_refuse_what_cmd_would_change(self):
        self.cli("kimi", "import sys; sys.stdout.reconfigure(encoding='utf-8'); print('RAN ' + sys.argv[-1])")
        with_config({"custom": {"kimi": {"run": ["kimi", "{brief}"], "model_args": ["{model}"]}}})
        for brief in (HARD, '"a & b"', 'one " quote', "100%", "a\nb"):
            res = self.dispatch(agent="kimi", brief=brief)
            self.assertEqual((res["answer"], res["rc"]), (None, 5), brief)
            self.assertIn("cmd", res["error"])
        self.assertIsNone(self.dispatch(agent="kimi", model="m&calc")["answer"])  # no space: cmd sees the &
        for brief in ("a & b > c", 'say "hi"'):  # cmd.exe leaves these alone
            self.assertTrue(self.dispatch(agent="kimi", brief=brief)["answer"].startswith("RAN " + brief))
        self.assertFalse(list(self.root.parent.rglob("pwned.txt")))

    def test_too_long_says_so_and_the_next_agent_runs(self):
        with_config({"custom": {"one": {"run": [sys.executable, "-c", "print('one')", "{brief}"]}},
                     "tiers": {"standard": [["one", None, None], ["codex", None, None]]}})
        self.cli("codex", CODEX)
        res = self.dispatch(agent="one", brief="x" * 200_000)
        self.assertIn("too long", res["error"])
        self.assertNotIn("not found", res["error"])
        res = self.dispatch(agent="auto", brief="x" * 200_000)
        self.assertEqual((res["agent"], res["failed"][0]["kind"]), ("codex", "unsent"), str(res)[:300])
        delegate.log(args(), {"agent": "codex", "model": None, "exit_code": 0, "session": None}, res)
        with mock.patch.object(delegate, "COOLDOWN_MIN", 30):
            self.assertEqual(delegate.cooling(), {})  # nothing is wrong with the agent


class Timeout(Sandbox):
    # the worker is a child of a shim, so killing only the first process leaves it running
    LATE = "import time, pathlib\nprint('x', flush=True)\ntime.sleep(9)\npathlib.Path('late.txt').write_text('late')\n"

    def quick(self, fn, limit=7):
        t = time.monotonic()
        r = fn()
        self.assertLess(time.monotonic() - t, limit)
        return r

    def test_kills_the_whole_tree(self):
        self.cli("codex", self.LATE)
        (self.root / "w.py").write_text(self.LATE.replace("late.txt", "late2.txt"), encoding="utf-8")
        t = time.monotonic()
        live = self.quick(lambda: delegate.run(["codex"], 1, lambda *_: None))
        plain = self.quick(lambda: delegate.run(["codex"], 1))
        ok, msg = self.quick(lambda: delegate.run_gate(f'"{sys.executable}" w.py', 1))
        self.assertEqual((live.returncode, live.stdout.strip(), plain.returncode), (124, "x", 124))
        self.assertFalse(ok)
        self.assertIn("timeout after 1s", msg)
        time.sleep(max(0, 14 - (time.monotonic() - t)))  # past the moment the last one would have written
        self.assertEqual([f.name for f in self.root.glob("late*")], [])

    def test_the_error_says_timeout(self):
        """Not the end of the JSON the CLI printed before: words in it ("login") would name another kind of error."""
        for agent, exe, line in (("agy", "agy", {"event": "init", "init": {"tools": ["login"]}}), ("kiro", "kiro-cli", {"type": "metadata", "x": "login"}),
                                 ("codex", "codex", {"type": "error", "message": "Reconnecting... 1/5"})):
            self.cli(exe, f"import time\nprint({json.dumps(line)!r}, flush=True)\ntime.sleep(9)\n")
            res = self.quick(lambda: delegate.call(agent, "x", args(agent=agent, timeout=1), None))
            self.assertIn("timeout after 1s", res["error"], agent)
            self.assertEqual(delegate.classify(res["error"]), "transient", (agent, res["error"]))

    def test_child_left_behind_does_not_hold_the_answer(self):
        child = SPAWN + "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], cwd=sys.prefix)\nprint('done', flush=True)\n"
        self.cli("kimi", child)
        with_config({"custom": {"kimi": {"run": ["kimi", "{brief}"]}}})
        # a whole delegate.py process: it must also exit, with the right code, while the child still holds the pipe
        r = self.quick(lambda: py(KIT / "scripts" / "delegate.py", "kimi", "x", "--timeout", "60", cwd=self.root), 12)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "done"), r.stderr)

    def test_interrupt_kills_the_worker(self):
        self.cli("codex", self.LATE)
        t = time.monotonic()
        real = subprocess.Popen.wait

        def wait(p, timeout=None):
            if timeout == 77:
                time.sleep(1)
                raise KeyboardInterrupt
            return real(p, timeout)
        with mock.patch.object(subprocess.Popen, "wait", wait), self.assertRaises(KeyboardInterrupt):
            delegate.run(["codex"], 77)
        time.sleep(max(0, 11 - (time.monotonic() - t)))
        self.assertFalse((self.root / "late.txt").exists())

    @unittest.skipIf(WIN, "POSIX signals")
    def test_stopping_the_script_stops_the_worker(self):
        self.cli("kimi", self.LATE)
        with_config({"custom": {"kimi": {"run": ["kimi", "{brief}"], "write_args": ["-w"]}}})
        p = subprocess.Popen([sys.executable, str(KIT / "scripts" / "delegate.py"), "kimi", "x", "--write"], cwd=self.root)
        time.sleep(3)
        self.assertTrue((self.root / ".handoff" / "write.lock").exists())
        p.terminate()
        self.assertEqual(p.wait(10), 143)
        time.sleep(9)
        self.assertFalse((self.root / "late.txt").exists())
        self.assertFalse((self.root / ".handoff" / "write.lock").exists())


class Repo(Sandbox):
    """A git project with one commit and an ignored .env, as most projects have."""

    def setUp(self):
        super().setUp()
        self.git("init", "-q")
        self.put(".gitignore", ".env\n.handoff/\n")
        self.put("a.txt", "a0")
        self.put("sub/in.txt", "s0")
        self.git("add", ".")
        self.git("commit", "-qm", "x")
        self.put(".env", "KEY=mine")
        with_config({"tiers": {"standard": [["codex", None, None], ["kiro", None, None]]}})

    def git(self, *c):
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *c], cwd=self.root, capture_output=True, check=True)

    def put(self, name, text):
        (self.root / name).parent.mkdir(exist_ok=True)
        (self.root / name).write_text(text, encoding="utf-8")

    def read(self, name):
        f = self.root / name
        return f.read_text(encoding="utf-8") if f.exists() else None

    def failed_writer(self, work, on_fail="revert"):
        """codex does work() and runs out of quota, kiro goes on; -> kiro's brief."""
        briefs = []

        def fake(agent, brief, *_a, **_k):
            briefs.append(brief)
            if agent == "codex":
                work()
                return delegate.result(error="usage limit")
            return delegate.result(answer="OK")
        with mock.patch("delegate.call", fake), mock.patch("delegate.shutil.which", lambda e: e):
            self.assertEqual(self.dispatch(agent="auto", write=True, on_fail=on_fail)["answer"], "OK")
        return briefs[1].split("dừng giữa chừng")[-1]  # the note about codex; the rules before it name .env too


class Revert(Repo):
    def test_keeps_ignored_files_when_the_worker_changed_gitignore(self):
        def work():
            self.put(".gitignore", ".handoff/\n")
            self.put("a.txt", "a1")
            self.put("new.txt", "n")
        brief = self.failed_writer(work)
        self.assertEqual([self.read(f) for f in (".env", "a.txt", "new.txt", ".gitignore")], ["KEY=mine", "a0", None, ".env\n.handoff/\n"])
        self.assertNotIn(".env", brief)
        self.assertIn("a.txt", brief)

    def test_keeps_ignored_files_when_gitignore_is_deleted_or_was_already_edited(self):
        self.put(".gitignore", ".env\n.handoff/\nlocal.db\n")  # the user's own uncommitted line
        self.put("local.db", "data")
        self.failed_writer(lambda: (self.root / ".gitignore").unlink())
        self.assertEqual([self.read(f) for f in (".env", "local.db", ".gitignore")], ["KEY=mine", "data", ".env\n.handoff/\nlocal.db\n"])

    def test_keep_does_not_point_the_next_agent_at_secrets(self):
        brief = self.failed_writer(lambda: (self.put(".gitignore", ".handoff/\n"), self.put("a.txt", "a1")), "keep")
        self.assertIn("a.txt", brief)
        self.assertNotIn(".env", brief)
        self.assertEqual(self.read("a.txt"), "a1")

    def test_nothing_is_reverted_when_git_could_not_say_what_was_there(self):
        self.put("mine.txt", "not committed")
        self.put("a.txt", "my edit")
        real, calls = delegate.run, []

        def flaky(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 124, "", "timeout after 60s") if len(calls) == 1 else real(cmd, *a, **k)
        with mock.patch("delegate.run", flaky):
            self.failed_writer(lambda: self.put("new.txt", "n"))
        self.assertEqual([self.read(f) for f in ("mine.txt", "a.txt")], ["not committed", "my edit"])

    def test_one_file_that_cannot_be_restored_does_not_stop_the_rest(self):
        def work():
            (self.root / "inner").mkdir()
            subprocess.run(["git", "init", "-q"], cwd=self.root / "inner", check=True)  # git lists it as "inner/"
            self.put("inner/x.txt", "x")
            self.put("new.txt", "n")
            self.put("a.txt", "a1")
        self.failed_writer(work)
        self.assertEqual([self.read(f) for f in ("a.txt", "new.txt")], ["a0", None])


class Diff(Repo):
    def files(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            return sorted(delegate.changed_files()), err.getvalue()

    def test_names_that_are_not_ascii(self):
        self.put("mật-khẩu.pem", "k")
        self.put("tài-khoản.json", '{"private_key": "k"}')
        self.put("ghi chú.txt", "x")
        files, err = self.files()
        self.assertEqual(files, ["ghi chú.txt"])
        self.assertIn("mật-khẩu.pem", err)

    def test_paths_from_a_subfolder(self):
        self.put("sub/in.txt", "s1")
        self.put("sub/key.json", '{"private_key": "k"}')
        self.git("add", "sub/key.json")
        with mock.patch.object(delegate, "ROOT", self.root / "sub"):
            self.assertEqual(self.files()[0], ["in.txt"])


class Config(Sandbox):
    GOOD = {"detected": {}, "custom": {"kimi": {"run": ["kimi", "{brief}"]}}, "tiers": None, "allow": {"kiro": ["context7/x"]}}

    def test_bom_is_fine(self):
        delegate.CONFIG.write_text(json.dumps(self.GOOD), encoding="utf-8-sig")
        self.assertEqual(delegate.load_config()["allow"], self.GOOD["allow"])

    def test_missing_is_empty(self):
        delegate.CONFIG.unlink()
        self.assertEqual(delegate.load_config()["custom"], {})

    def test_a_broken_file_is_reported_and_never_overwritten(self):
        good = json.dumps(self.GOOD)
        for raw in ((good[:-1] + ",}").encode(), good.encode("utf-16"), b"[]", b"", b'{"custom": ["x"]}', b'{"tiers": "x"}', b'{"custom": {"kimi": "x"}}',
                    b'{"tiers": {"standard": [{"agent": "kiro"}]}}', b'{"tiers": {"standard": [["kiro", null]]}}',
                    b'{"tiers": {"standard": [["kiro", ["m1"], null]]}}', b'{"tiers": {"standard": null}}'):
            delegate.CONFIG.write_bytes(raw)
            for script, argv in (("delegate.py", ("kiro", "x")), ("delegate.py", ("kiro", "x", "--dry-run")), ("probe.py", ()), ("panel.py", ("--overview",))):
                r = py(KIT / "scripts" / script, *argv, cwd=self.root, env={**os.environ, "PATH": ""})
                self.assertEqual(r.returncode, 2, (raw, script, r.stdout, r.stderr))
                self.assertIn("agents.json", r.stdout + r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertEqual(delegate.CONFIG.read_bytes(), raw)

    def test_panel_shows_the_problem(self):
        import http.client
        import threading
        import panel
        delegate.CONFIG.write_text("{,}", encoding="utf-8")
        server = panel.make_server("tok")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host = f"127.0.0.1:{server.server_port}"
        for method, path, body in (("GET", "/api/state", None), ("POST", "/api/tiers", '{"tiers": null}'), ("POST", "/api/probe", "{}")):
            c = http.client.HTTPConnection(host, timeout=20)
            c.request(method, path + "?t=tok", body=body, headers={"Host": host, "Origin": f"http://{host}"})
            r = c.getresponse()
            self.assertIn("agents.json", json.loads(r.read())["error"], path)
            self.assertGreaterEqual(r.status, 400)
            c.close()
        self.assertEqual(delegate.CONFIG.read_text(encoding="utf-8"), "{,}")

    def test_probe_keeps_what_was_saved_while_it_ran(self):
        import probe

        def slow(agent, cfg):  # the user saves in the panel while the CLIs are being asked
            delegate.save_config({**delegate.load_config(), "tiers": {"deep": [["codex", None, None]]}})
            return ["m1"], None
        with mock.patch("probe.list_models", slow), mock.patch("probe.auth_status", lambda a: "ok"), \
                mock.patch("probe.shutil.which", lambda e: e if e == "codex" else None):
            probe.probe()
        c = delegate.load_config()
        self.assertEqual((c["tiers"], list(c["detected"])), ({"deep": [["codex", None, None]]}, ["codex"]))


class OpenFiles(Sandbox):
    """Windows refuses to move or delete a file another program (the panel) has open."""

    def run_with_reader(self, seconds):
        import threading
        opened = []

        def fake(*_a, **_k):
            running = self.root / ".handoff" / "running"
            opened.extend(open(f, encoding="utf-8") for f in running.iterdir())
            self.assertEqual(len(opened), 2)  # <pid>.json and <pid>.log
            close = threading.Timer(seconds, lambda: [f.close() for f in opened])
            close.start()
            self.addCleanup(close.join)
            return delegate.result(answer="THE ANSWER")
        with mock.patch("delegate.call", fake), mock.patch.object(delegate, "KEEP", 20):
            return self.dispatch(agent="codex", write=True)

    def test_answer_survives_and_lock_goes(self):
        for seconds in (0.2, 4):  # the panel reads for a moment; and something that holds on
            res = self.run_with_reader(seconds)
            self.assertEqual(res["answer"], "THE ANSWER")
            self.assertFalse((self.root / ".handoff" / "write.lock").exists())
            if seconds < 1:
                self.assertTrue(res["transcript"])
                self.assertEqual(list((self.root / ".handoff" / "running").iterdir()), [])
            elif WIN:
                self.assertIn("running", self.err.getvalue())  # says what it could not clean up

    def test_answer_survives_an_open_lock_or_temp_file(self):
        held = []
        self.addCleanup(lambda: [f.close() for f in held])

        def fake(*_a, **_k):
            held.append(open(self.root / ".handoff" / "write.lock", encoding="utf-8"))
            return delegate.result(answer="THE ANSWER")
        with mock.patch("delegate.call", fake):
            self.assertEqual(self.dispatch(agent="codex", write=True)["answer"], "THE ANSWER")
        if WIN:
            self.assertIn("write.lock", self.err.getvalue())  # the user is told which file to delete

        def codex(out):  # something the worker left running still has its -o file open
            Path(out).write_text("ANSWER", encoding="utf-8")
            f = open(out, encoding="utf-8")
            self.addCleanup(Path(out).unlink, missing_ok=True)
            self.addCleanup(f.close)  # runs first
            return 0
        self.assertEqual(delegate.with_tempfile(codex), (0, "ANSWER"))

    def test_config_saved_while_someone_reads_it(self):
        import threading
        f = open(delegate.CONFIG, encoding="utf-8")
        threading.Timer(0.2, f.close).start()
        delegate.save_config({"detected": {}, "custom": {}, "tiers": {"deep": []}})
        self.assertEqual(delegate.load_config()["tiers"], {"deep": []})


class Choice(Sandbox):
    """Which agent auto takes next, read back from the log."""

    def log(self, *lines):
        (self.root / ".handoff").mkdir(exist_ok=True)
        (self.root / ".handoff" / "log.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines), encoding="utf-8")

    def test_a_success_ends_the_cooldown_whatever_model_the_cli_names(self):
        # copilot is asked for its default model and then says which one it used
        script = ("import json, sys\nopen(sys.argv[sys.argv.index('--usage-output-file') + 1], 'w').write(json.dumps({'currentModel': 'gpt-5'}))\n"
                  "print('OK')\n")
        self.cli("copilot", script)
        old = {"ts": delegate.stamp(time.time() - 600), "agent": "copilot", "model": None, "exit_code": 1, "error": "quota"}
        self.log(old)
        with mock.patch.object(delegate, "COOLDOWN_MIN", 30):
            self.assertIn(("copilot", None), delegate.cooling())
            r = py(KIT / "scripts" / "delegate.py", "copilot", "x", "--json", cwd=self.root)
            self.assertEqual((r.returncode, json.loads(r.stdout)["model"]), (0, "gpt-5"), r.stdout + r.stderr)
            self.assertEqual(delegate.cooling(), {})
            self.log(old, {**old, "ts": delegate.stamp(time.time()), "exit_code": 0, "error": None})  # a line from before 1.1
            self.assertEqual(delegate.cooling(), {})

    def test_resumable_uses_the_model_that_was_asked_for(self):
        import panel
        now = time.time()
        r = {"ts": delegate.stamp(now), "agent": "copilot", "model": "gpt-5", "asked": None, "exit_code": 1, "session": "s", "resume": "x"}
        self.assertEqual(panel.resumable([r], {("copilot", None): {}}, now), [])
        self.assertEqual(len(panel.resumable([r], {}, now)), 1)

    def test_classify(self):
        for want, errors in {
            "fatal": ("exit 1: TypeError in src/login.py", "exit 1: assertion failed at app.py line 429", "exit 1: src\\quota\\rate_limit.ts:429:12 error",
                      "exit 1: File \"D:/x/authenticate.py\", line 401, in run", "exit 1: SyntaxError"),
            "quota": ("You’ve hit your usage limit. Upgrade to Plus to continue using Codex (https://chatgpt.com/explore/plus), or try again at Dec 26th, 2026 1:20 PM.",
                      "exit 1: status=ERROR error=RESOURCE_EXHAUSTED (code 429): quota", "HTTP 429", "429 Too Many Requests", "Error: 429", "rate_limit_exceeded",
                      "exit 1: config.toml: usage limit reached"),
            "auth": ("Please run /login", "401 Unauthorized", "Not logged in. Run `codex login`.", "exit 1: kiro-cli login required", "authentication failed",
                     "https://api.openai.com/v1/responses: 401"),
            "transient": ("timeout after 5s", "exit 1: ", "503 overloaded", "empty answer"),
            "missing": ("kiro-cli not found on PATH",),
        }.items():
            for e in errors:
                self.assertEqual(delegate.classify(e), want, e)


class Lines(Sandbox):
    """JSON lines: an answer may hold characters that str.splitlines takes for a line end; a log may hold anything."""
    ODD = "a\u2028b\x85c"

    def test_answers_are_not_cut(self):
        kiro = json.dumps({"type": "runFinished", "data": {"status": "success", "finalText": self.ODD}}, ensure_ascii=False)
        agy = json.dumps({"event": "result", "result": {"conversation_id": "c", "response": self.ODD}}, ensure_ascii=False)
        self.assertEqual(delegate.parse_kiro(kiro + "\n")["answer"], self.ODD)
        self.assertEqual(delegate.parse_agy(agy + "\n")["answer"], self.ODD)

    def test_readers_skip_what_is_not_an_object(self):
        import panel
        h = self.root / ".handoff"
        (h / "running").mkdir(parents=True)
        (h / "sessions").mkdir()
        text = '1\nnull\nnot json\n\n{"kind": "say", "agent": "kiro", "text": "' + self.ODD + '"}\n'
        name = "20260101T000000-kiro-1.log"
        for f in (h / "log.jsonl", h / "running" / "7.log", h / "sessions" / name):
            f.write_text(text, encoding="utf-8")
        want = [{"kind": "say", "agent": "kiro", "text": self.ODD}]
        self.assertEqual(delegate.read_log(), want)
        self.assertEqual(panel.read_activity({"pid": ["7"]}), want)
        self.assertEqual(panel.read_activity({"file": [name]}), want)
        self.assertEqual(delegate.Live(h / "none.log").read(), [])
        panel.state()  # does not raise


class PanelAtWork(Sandbox):
    def test_saving_does_not_wait_for_a_rescan(self):
        import http.client
        import threading
        import panel
        started = threading.Event()

        def slow(agent, cfg):
            started.set()
            time.sleep(3)
            return ["m1"], None
        server = panel.make_server("tok")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host = f"127.0.0.1:{server.server_port}"

        def post(path, body):
            c = http.client.HTTPConnection(host, timeout=20)
            c.request("POST", path + "?t=tok", body=json.dumps(body), headers={"Host": host, "Origin": f"http://{host}"})
            r = c.getresponse()
            r.read()
            c.close()
            return r.status
        with mock.patch("probe.list_models", slow), mock.patch("probe.auth_status", lambda a: "ok"), \
                mock.patch("probe.shutil.which", lambda e: e if e == "codex" else None):
            scan = threading.Thread(target=post, args=("/api/probe", {}))
            scan.start()
            started.wait(5)
            t = time.monotonic()
            self.assertEqual(post("/api/allow", {"agent": "kiro", "allow": ["context7/x"]}), 200)
            self.assertLess(time.monotonic() - t, 2)
            scan.join()
        c = delegate.load_config()
        self.assertEqual((c["allow"], list(c["detected"])), ({"kiro": ["context7/x"]}, ["codex"]))

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_map_shows_only_what_runs(self):
        import panel
        line = next(x for x in panel.PAGE.splitlines() if x.startswith("const onMap = "))
        runs = [[], [{"agent": "zz", "caller": "b"}, {"agent": "aa"}, {"agent": "zz", "caller": "a"}]]
        r = subprocess.run(["node", "-e", f"{line} console.log(JSON.stringify({json.dumps(runs)}.map(onMap)))"], capture_output=True, text=True)
        self.assertEqual(json.loads(r.stdout), [{"agents": [], "caller": ""}, {"agents": ["zz", "aa"], "caller": "b + a"}])  # start order

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_page_scripts_parse(self):
        import panel
        scripts = delegate.re.findall(r"<script>(.*?)</script>", panel.PAGE, delegate.re.S)
        self.assertEqual(len(scripts), 2)
        for i, s in enumerate(scripts):
            f = self.root / f"{i}.js"
            f.write_text(s, encoding="utf-8")
            r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)


class Dispatch(Sandbox):
    """install keeps the Dispatch section of AGENTS.md up to date, unless the user edited it."""
    OLD = "## Dispatch\nold text\n\nRules:\n- old rule\n"

    def setUp(self):
        super().setUp()
        self.agents = self.root / "AGENTS.md"
        self.new = section((KIT / "templates" / "AGENTS.md").read_text(encoding="utf-8"))

    def install(self):
        r = py(KIT / "scripts" / "install.py", str(self.root), "--quiet")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def as_installed_before(self, text):
        """The project as an older kit left it: that kit's section, and its hash in the version file."""
        self.install()
        self.agents.write_bytes(text)
        v = self.root / ".claude" / "crosshand-version.json"
        old = delegate.hashlib.sha256(self.OLD.strip().encode()).hexdigest()[:16]
        v.write_text(json.dumps({**json.loads(v.read_text(encoding="utf-8")), "dispatch": old}), encoding="utf-8")

    def test_untouched_section_is_replaced_and_the_rest_stays(self):
        for nl in ("\n", "\r\n"):
            before, after = "# Mine đ\nmixed\r\nline ends\n\n", "\n## After\nmine too \n"
            self.as_installed_before((before + self.OLD.replace("\n", nl) + after).encode())
            self.assertIn("AGENTS.md", self.install())
            got = self.agents.read_bytes().decode()
            self.assertTrue(got.startswith(before) and got.endswith(after), got[-80:])
            self.assertEqual(section(got.replace("\r\n", "\n")), self.new)
            self.assertEqual(("\r\n" in got[len(before):-len(after)]), nl == "\r\n")
            self.assertNotIn("NOTE", self.install())  # nothing left to do

    def test_edited_section_is_kept_and_reported(self):
        text = ("# Mine\n" + self.OLD + "- my own rule\n").encode()
        self.as_installed_before(text)
        for _ in range(2):
            self.assertIn("NOTE", self.install())
            self.assertEqual(self.agents.read_bytes(), text)
        self.agents.write_bytes(("# Mine\n" + self.OLD).encode())  # the edit is undone: it is the kit's again
        self.install()
        self.assertEqual(section(self.agents.read_text(encoding="utf-8")), self.new)

    def test_section_of_the_released_kit(self):
        r = subprocess.run(["git", "show", "v1.0.1:templates/AGENTS.md"], cwd=KIT, capture_output=True)
        if r.returncode:
            self.skipTest("no v1.0.1 tag here")
        self.agents.write_bytes(r.stdout)  # 1.0.x wrote no hash
        self.install()
        self.assertEqual(section(self.agents.read_text(encoding="utf-8")), self.new)

    def test_refresh_passes_the_note_on(self):
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "crosshand-version.json").write_text('{"version": "0.1", "source": "tool"}', encoding="utf-8")

        def fake_run(cmd, timeout):
            return subprocess.CompletedProcess(cmd, 0, '{"version": "0.2"}' if cmd[1] == "version" else "NOTE: section\nagent-crosshand 0.2 installed", "")
        err = io.StringIO()
        with mock.patch("delegate.run", fake_run), mock.patch("delegate.shutil.which", lambda e: e), contextlib.redirect_stderr(err):
            delegate.refresh_kit()
        self.assertIn("NOTE: section", err.getvalue())


def section(text):
    return text[text.index("## Dispatch"):].split("\n## ")[0].strip()


class Upgrade(Sandbox):
    @unittest.skipUnless(WIN, "the detached upgrade is Windows only")
    def test_project_path_with_characters_cmd_acts_on(self):
        proj = self.root / "R&D_%OS%"  # no space: list2cmdline puts no quotes around it
        proj.mkdir()
        got = self.root / "got.json"
        self.cli("uv", "print('upgraded')")
        self.cli("agent-crosshand", f"import json, sys; open({str(got)!r}, 'w').write(json.dumps(sys.argv[1:]))")
        r = py(KIT / "agent_crosshand" / "cli.py", "upgrade", str(proj))
        self.assertEqual(r.returncode, 0, r.stderr)
        for _ in range(100):
            if got.exists() and got.read_text():
                break
            time.sleep(0.1)
        self.assertEqual(json.loads(got.read_text()), ["install", str(proj)])


class UpdateCheck(Sandbox):
    def test_a_failed_check_waits_an_hour_and_keeps_the_last_answer(self):
        cache, calls = delegate.CONFIG.parent / "update.json", []
        self.addCleanup(cache.unlink, True)

        def offline():
            calls.append(1)
            raise OSError("offline")
        day_old = time.time() - 90_000
        cache.write_text(json.dumps({"pypi": {"checked": day_old, "value": "9.9.9"}}), encoding="utf-8")
        self.assertEqual([delegate.cached("pypi", offline) for _ in range(3)], ["9.9.9"] * 3)
        self.assertEqual([delegate.cached("commit", offline) for _ in range(3)], [None] * 3)
        self.assertEqual(len(calls), 2)
        with mock.patch("delegate.time.time", lambda t=time.time(): t + 3700):
            self.assertEqual(delegate.cached("pypi", lambda: "10.0.0"), "10.0.0")


if __name__ == "__main__":
    unittest.main()
