"""Rooms without real agent CLIs: uv run python -m unittest discover tests"""
import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

KIT = Path(__file__).resolve().parent.parent
os.environ.setdefault("CROSSHAND_HOME", tempfile.mkdtemp(prefix="crosshand-test-"))  # never the real config
sys.path.insert(0, str(KIT / "scripts"))
import console_win  # noqa: E402
import panel  # noqa: E402
import room  # noqa: E402
import room_mcp as box  # noqa: E402

# bottom of the real screens, recorded 2026-12-25 (kiro-cli 2.27.1, agy 1.6.4)
LINE = "─" * 60
KIRO_FREE = f"• .\n▸ Credits: turn 0.05\n{LINE}\nroom · auto · ◔ 0%\n›  ask a question or describe a task ↵\n      /copy to clipboard"
KIRO_DRAFT = f"• .\n{LINE}\nroom · auto · ◔ 0%\n› my half typed text"
KIRO_ASK = f"↓ Write note.txt\n{LINE}\n write requires approval\n ❯ Yes, single permission\n   No (Tab to edit)\n{LINE}\n esc to close · ↑↓ to navigate · ↵ to select · Tab to edit"
AGY_FREE = f"> an older question\n  Done.\n{LINE}\n>\n{LINE}\n? for shortcuts          auto · Gemini"
AGY_AUTO = f"> an older question\n  Done.\n{LINE}\n> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\n{LINE}\n? for shortcuts    auto"
AGY_WORK = f"> an older question\n○ Thought for 3s\n{LINE}\n>\n{LINE}\nesc to cancel          auto · Gemini"
AGY_ASK = "> an older question\nAllow calling this tool?\n> 1. Yes, allow tool call\n  4. No\n  ↑/↓ Navigate · tab Amend\nesc to cancel     auto"
AGY_DRAFT = f"> an older question\n{LINE}\n> my half typed text\n{LINE}\n? for shortcuts    auto"


class Window:
    """A kiro window: typed text shows in the input box, Enter submits it."""

    def __init__(self):
        self.text, self.fixed, self.entered, self.enter_works = "", "", [], True

    def screen(self):
        return self.fixed or (KIRO_DRAFT.replace("my half typed text", self.text) if self.text else KIRO_FREE)

    def type(self, text):
        self.text += text

    def enter(self):
        self.entered.append(self.text)
        if self.enter_works:
            self.text = ""


class InTemp(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        p = mock.patch.object(room, "ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)

    def open(self, limit=20, writer=None, names=("kiro", "agy")):
        room.db_path().parent.mkdir(exist_ok=True)
        with box.connect(room.db_path()) as c:
            c.executescript(box.SCHEMA)
            self.rid = c.execute("insert into room(started,goal,lead,members,writer,max_msgs,granted,status,beat) values(?,?,?,?,?,?,0,'open',?)",
                                 (time.time(), "goal", names[0], json.dumps(names), writer, limit, time.time())).lastrowid
            for n in names:
                c.execute("insert into member(room,name,pid,born) values(?,?,0,null)", (self.rid, n))
        return self.rid

    def send(self, src, dst, text="hi", **kw):
        return box.send(room.db_path(), self.rid, src, dst, text, **kw)

    def read(self, who):
        return [m["text"] for m in box.read_inbox(room.db_path(), self.rid, who)]

    def ev(self, who, kind, info="", ago=0.0):
        with box.connect(room.db_path()) as c:
            c.execute("insert into ev(room,ts,agent,kind,info) values(?,?,?,?,?)", (self.rid, time.time() - ago, who, kind, info))

    def sql(self, q, *p):
        with box.connect(room.db_path()) as c:
            return [tuple(r) for r in c.execute(q, p).fetchall()]


class Mailbox(InTemp):
    def test_send_and_read_once(self):
        self.open()
        self.send("kiro", "agy", "thử tiếng Việt")
        self.assertEqual(self.read("kiro"), [])
        self.assertEqual(self.read("agy"), ["thử tiếng Việt"])
        self.assertEqual(self.read("agy"), [])

    def test_bad_messages(self):
        self.open()
        for src, dst, text in (("kiro", "kiro", "x"), ("kiro", "codex", "x"), ("kiro", "agy", "  "), ("kiro", "agy", "x" * 8001), ("kiro", "room", "x")):
            with self.assertRaises(ValueError):
                self.send(src, dst, text)
        with box.connect(room.db_path()) as c:
            c.execute("update room set status='closed'")
        with self.assertRaisesRegex(ValueError, "closed"):
            self.send("kiro", "agy")

    def test_limit_holds_agents_but_not_the_user(self):
        self.open(limit=2)
        self.send("kiro", "agy", "1")
        self.assertEqual(self.read("agy"), ["1"])
        self.send("kiro", "agy", "2")
        self.send("user", "agy", "stop please")
        self.assertEqual(self.read("agy"), ["stop please"])
        self.assertEqual([n["kind"] for n in room.snapshot()["needs"]], ["limit"])
        self.assertTrue(room.resume())
        self.assertEqual(self.read("agy"), ["2"])
        self.assertEqual(room.snapshot()["room"]["limit"], 4)
        for _ in range(5):  # answers to the user while it is paused go far past the limit
            self.send("kiro", "user", "more")
        self.assertTrue(room.resume())
        self.assertEqual((room.snapshot()["room"]["limit"], room.snapshot()["room"]["paused"]), (9, False))

    def test_tools_are_listed_even_if_the_database_fails(self):
        out = io.StringIO()
        out.reconfigure = lambda **k: None
        ask = io.TextIOWrapper(io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'))
        with mock.patch.object(sys, "stdin", ask), mock.patch.object(sys, "stdout", out):
            box.serve(self.root / "no-tables.db", 1, "kiro")
        self.assertEqual(len(json.loads(out.getvalue())["result"]["tools"]), 4)

    def test_mcp_server_and_hook_processes(self):
        self.open()
        db = str(room.db_path())

        def rpc(who, *msgs):
            r = subprocess.run([sys.executable, str(KIT / "scripts/room_mcp.py"), "mcp", db, str(self.rid), who], capture_output=True,
                               input="\n".join(json.dumps(m) for m in msgs).encode())
            return [json.loads(x) for x in r.stdout.decode("utf-8").splitlines()]

        def use(i, name, **a):
            return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": a}}
        out = rpc("kiro", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                  {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                  use(3, "send_message", to="agy", text="chào", expect_reply=True), use(4, "send_message", to="nobody", text="x"),
                  use(5, "nope"), {"jsonrpc": "2.0", "id": 6, "method": "resources/list"})
        self.assertEqual([m["id"] for m in out], [1, 2, 3, 4, 5, 6])
        self.assertEqual({t["name"] for t in out[1]["result"]["tools"]}, {"send_message", "read_inbox", "remember", "recall"})
        self.assertEqual([m["result"]["isError"] for m in out[2:5]], [False, True, True])
        self.assertIn("error", out[5])
        got = json.loads(rpc("agy", use(1, "read_inbox"))[0]["result"]["content"][0]["text"])
        self.assertEqual(got, [{"from": "kiro", "text": "chào", "wants_reply": True}])

        def hook(who, kind, d):
            return subprocess.run([sys.executable, str(KIT / "scripts/room_mcp.py"), "hook", db, str(self.rid), who, kind], capture_output=True,
                                  input=json.dumps(d).encode()).stdout.decode().strip()
        log = self.root / "t.jsonl"
        log.write_text("\n".join(json.dumps(x) for x in ({"type": "USER_INPUT", "content": "q"}, {"type": "PLANNER_RESPONSE", "content": "old"},
                       {"type": "USER_INPUT", "content": "q2"}, {"type": "PLANNER_RESPONSE", "content": "câu cuối"}, {"type": "PLANNER_RESPONSE"})), encoding="utf-8")
        self.assertEqual(hook("agy", "idle", {"hookEventName": "Stop", "conversationId": "c1", "transcriptPath": str(log)}), "{}")
        self.assertEqual(hook("kiro", "busy", {"hook_event_name": "userPromptSubmit", "session_id": "s1"}), "")
        self.assertEqual(hook("kiro", "idle", {"hook_event_name": "stop", "assistant_response": "xong"}), "")
        self.assertEqual(self.sql("select agent, kind, info from ev order by id"), [("kiro", "tools", ""), ("agy", "idle", "câu cuối"), ("kiro", "busy", ""), ("kiro", "idle", "xong")])
        self.assertEqual(self.sql("select name, session from member order by name"), [("agy", "c1"), ("kiro", "s1")])

    def test_model_comes_from_the_files_of_the_cli(self):
        self.open()
        kiro, agy = self.root / ".kiro/sessions/cli/s1.json", self.root / "t.jsonl"
        kiro.parent.mkdir(parents=True)

        def hook(who, **d):
            with mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(json.dumps(d).encode()))), \
                    mock.patch.object(box.Path, "home", return_value=self.root), contextlib.redirect_stdout(io.StringIO()):
                box.hook(room.db_path(), self.rid, who, "idle")
            return [m["model"] for m in room.snapshot()["members"]]
        self.assertEqual(hook("kiro", session_id="s1"), [None, None])  # no session file yet
        for bad in ("{", "[]", '{"session_state": {"rts_model_state": null}}'):
            kiro.write_text(bad, encoding="utf-8")
            self.assertEqual(hook("kiro", session_id="s1"), [None, None], bad)
        for model in ("auto", "auto", "m2"):  # m2: the user switched in the window
            kiro.write_text(json.dumps({"session_state": {"rts_model_state": {"model_info": {"model_id": model}}}}), encoding="utf-8")
            self.assertEqual(hook("kiro", session_id="s1"), [model, None])
        self.assertEqual(self.sql("select info from ev where kind='model'"), [("auto",), ("m2",)])  # only changes are kept
        agy.write_text('{"type": "PLANNER_RESPONSE", "model": "g1"}\n{"type": "PLANNER_RESPONSE", "model": "g2"}\n{"type": "GENERIC"}\n', encoding="utf-8")
        self.assertEqual(hook("agy", conversationId="c1", transcriptPath=str(agy)), ["m2", "g2"])


class Memory(InTemp):
    def test_remember_recall_forget(self):
        d = room.memory_dir()
        self.assertEqual(box.remember(d, "kiro", "Cổng của panel là 2310", "Panel dùng cổng 2310.", "scripts/panel.py:28"), "saved cong-cua-panel-la-2310")
        self.assertIn("updated", box.remember(d, "agy", "Cổng của panel là 2310", "Panel: 2310, bận thì cổng khác.", "đã chạy"))
        m, = box.memories(d)
        self.assertEqual((m["by"], m["basis"], m["text"]), ("agy", "đã chạy", "Panel: 2310, bận thì cổng khác."))
        self.assertIn("bận thì cổng khác", box.recall(d, m["name"]))
        self.assertIn(m["name"], room.prompt_for("kiro", ["kiro", "agy"], "kiro", None, "g"))
        for bad in ("../STATE", "nope", ""):
            with self.assertRaises(ValueError):
                box.forget(d, bad)
        box.forget(d, m["name"])
        self.assertEqual(box.memories(d), [])

    def test_refuses_secrets_and_empty_fields(self):
        d = room.memory_dir()
        for title, fact, basis in (("t", "api_key = abcd1234efgh", "x"), ("t", "-----BEGIN RSA PRIVATE KEY-----", "x"), ("t", "f", ""), ("", "f", "b"), ("t", "x" * 2001, "b")):
            with self.assertRaises(ValueError):
                box.remember(d, "kiro", title, fact, basis)
        self.assertEqual(box.memories(d), [])
        box.remember(d, "kiro", "Token", "The token: refreshed hourly", "docs")  # a word, not a secret


class Screens(unittest.TestCase):
    def test_free_and_ask(self):
        for name, screen, free, ask in (
                ("kiro", KIRO_FREE, True, False), ("kiro", KIRO_DRAFT, False, False), ("kiro", KIRO_ASK, False, True), ("kiro", "", False, False),
                ("agy", AGY_FREE, True, False), ("agy", AGY_AUTO, True, False), ("agy", AGY_WORK, False, False), ("agy", AGY_ASK, False, True),
                ("agy", AGY_DRAFT, False, False), ("agy", "", False, False)):
            a = room.Agent(name, None, mock.Mock(screen=lambda s=screen: s))
            self.assertEqual(room.Hub(1, [a]).look(a)[:2], (free, ask), (name, screen[-60:]))


class HubRules(InTemp):
    def setUp(self):
        super().setUp()
        self.open()
        self.win = Window()
        self.proc = mock.Mock()
        self.proc.poll.return_value = None
        self.kiro = room.Agent("kiro", self.proc, self.win)
        self.ev("kiro", "tools", ago=9)
        self.hub = room.Hub(self.rid, [self.kiro], sleep=lambda s: None)

    def test_typed_only_when_idle_and_box_empty(self):
        self.ev("kiro", "busy")
        self.send("agy", "kiro")
        self.hub.tick()
        self.assertEqual(self.win.entered, [])  # still working
        self.ev("kiro", "idle", ago=2)
        self.win.fixed = KIRO_ASK
        self.hub.tick()
        self.win.fixed = KIRO_DRAFT
        self.hub.tick()
        self.assertEqual((self.win.entered, self.win.text), ([], ""))  # a menu, then a draft of the human
        self.win.fixed = ""
        self.hub.tick()
        self.assertEqual(self.win.entered, [room.NUDGE])
        self.hub.tick()
        self.assertEqual(self.win.entered, [room.NUDGE])  # not twice while the turn starts

    def test_no_enter_when_human_types_at_the_same_moment(self):
        self.ev("kiro", "idle", ago=2)
        self.send("agy", "kiro")
        self.win.type = lambda t: setattr(self.win, "text", "abc" + t)
        self.hub.tick()
        self.assertEqual(self.win.entered, [])
        self.assertEqual(self.sql("select kind from ev order by id desc limit 1"), [("stuck",)])
        self.assertIn("stuck", [n["kind"] for n in room.snapshot()["needs"]])

    def test_not_told_before_the_tools_are_loaded(self):
        with box.connect(room.db_path()) as c:
            c.execute("delete from ev")
        self.ev("kiro", "idle", ago=2)
        self.send("agy", "kiro")
        self.hub.tick()
        self.assertEqual(self.win.entered, [])
        with mock.patch.object(room, "START", 1), mock.patch.object(room, "HELD", -1):
            self.hub.tick()
        self.assertIn("stuck", [n["kind"] for n in room.snapshot()["needs"]])
        self.ev("kiro", "tools", ago=0)
        self.hub.tick()
        self.assertEqual(self.win.entered, [room.NUDGE])

    def test_long_draft_is_reported_and_the_message_still_arrives(self):
        self.ev("kiro", "idle", ago=100)
        self.send("agy", "kiro")
        self.win.fixed, self.kiro.held = KIRO_DRAFT, time.time() - 100
        self.hub.tick()
        self.assertEqual([n["kind"] for n in room.snapshot()["needs"]], ["stuck"])
        self.win.fixed = ""
        self.hub.tick()
        self.assertEqual(self.win.entered, [room.NUDGE])

    def test_told_at_most_twice(self):
        self.ev("kiro", "idle", ago=2)
        self.send("agy", "kiro")
        with mock.patch.object(room, "REACT", 0):
            for _ in range(5):
                self.hub.tick()
        self.assertEqual(self.win.entered, [room.NUDGE] * 2)
        self.assertIn("stuck", [n["kind"] for n in room.snapshot()["needs"]])

    def test_enter_that_was_lost_is_pressed_again(self):
        self.ev("kiro", "idle", ago=2)
        self.send("agy", "kiro")
        self.win.enter_works = False
        self.hub.tick()
        self.win.enter_works = True
        with mock.patch.object(room, "REACT", 0):
            self.hub.tick()
        self.assertEqual((self.win.entered, self.win.text), ([room.NUDGE] * 2, ""))

    def test_esc_without_stop_hook(self):
        self.ev("kiro", "busy", ago=2)
        self.hub.tick()
        self.hub.tick()
        self.assertEqual(room.snapshot()["members"][0]["state"], "busy")  # too early to trust the screen
        self.ev("kiro", "busy", ago=0)
        with mock.patch.object(room, "QUIET", -1):
            self.hub.tick()
            self.hub.tick()
        self.assertEqual(room.snapshot()["members"][0]["state"], "idle")

    def test_permission_is_reported_and_cleared(self):
        self.ev("kiro", "busy", ago=2)
        self.win.fixed = KIRO_ASK
        self.hub.tick()
        self.hub.tick()
        s = room.snapshot()
        self.assertEqual((s["members"][0]["state"], [n["kind"] for n in s["needs"]]), ("blocked", ["permission"]))
        self.assertEqual(len(self.sql("select 1 from ev where kind='blocked'")), 1)
        self.win.fixed = "working"
        self.hub.tick()
        self.assertEqual(room.snapshot()["members"][0]["state"], "busy")
        self.assertEqual(self.win.entered, [])

    def test_silent_answer_is_forwarded_once(self):
        self.send("user", "kiro", "q?", reply=True)
        self.assertEqual(self.read("kiro"), ["q?"])
        time.sleep(0.02)
        self.ev("kiro", "idle", "PONG")
        self.hub.tick()
        self.hub.tick()
        self.assertEqual(self.sql("select src, dst, auto from msg where id>1"), [("kiro", "user", 1)])
        self.assertIn("PONG", self.sql("select text from msg where id=2")[0][0])

    def test_no_forward_while_waiting_for_another_member_or_without_a_question(self):
        self.send("agy", "kiro", "fyi")  # no answer wanted
        self.send("orchestrator", "kiro", "review it", reply=True)
        self.read("kiro")
        self.send("kiro", "agy", "please check")
        time.sleep(0.02)
        self.ev("kiro", "idle", "asked agy")
        self.hub.tick()
        self.assertEqual(len(self.sql("select 1 from msg where auto=1")), 0)
        self.send("agy", "kiro", "looks fine")
        self.hub.tick()  # agy's answer is not read yet: the old text must not go out
        self.assertEqual(len(self.sql("select 1 from msg where auto=1")), 0)
        self.read("kiro")
        time.sleep(0.02)
        self.ev("kiro", "idle", "all good")
        self.hub.tick()
        self.assertEqual(self.sql("select dst from msg where auto=1"), [("orchestrator",)])

    def test_window_closed(self):
        self.proc.poll.return_value = 0
        self.assertFalse(self.hub.tick())
        self.assertEqual(self.sql("select src, dst from msg"), [("room", "orchestrator")])
        self.assertEqual(room.snapshot()["members"][0]["state"], "exited")

    def test_the_others_are_told_that_an_agent_left(self):
        self.ev("kiro", "busy")
        self.hub.agents.append(room.Agent("agy", SimpleNamespace(poll=lambda: 1), Window()))
        self.assertTrue(self.hub.tick())
        self.assertIn("agy left the room", self.read("kiro")[0])

    def test_unreachable_window_does_not_end_the_hub(self):
        self.ev("kiro", "idle", ago=2)
        self.send("agy", "kiro")
        self.win.type = mock.Mock(side_effect=OSError("gone"))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertTrue(self.hub.tick())
        self.assertIn("gone", err.getvalue())

    def test_stalled(self):
        self.send("orchestrator", "kiro", "goal", reply=True)
        self.read("kiro")
        self.send("kiro", "agy", "do it")
        self.read("agy")
        for n in ("kiro", "agy"):
            self.ev(n, "idle", ago=5)
        self.assertEqual(room.snapshot()["needs"], [])
        with mock.patch.object(room, "STALL", 1):
            self.assertEqual([n["kind"] for n in room.snapshot()["needs"]], ["stalled"])
            self.send("kiro", "orchestrator", "result")
            self.assertEqual(room.snapshot()["needs"], [])

    def test_stalled_room_reminds_once_then_reports(self):
        q = self.send("orchestrator", "kiro", "goal", reply=True)
        self.read("kiro")
        self.send("kiro", "agy", "do it")
        self.read("agy")
        for n in ("kiro", "agy"):
            self.ev(n, "idle", ago=5)
        self.hub.agents.append(room.Agent("agy", SimpleNamespace(poll=lambda: None), Window()))
        with mock.patch.object(room, "STALL", 1):
            self.assertTrue(self.hub.tick())
            self.assertEqual((self.hub.reminded, room.snapshot()["needs"]), (q, []))  # nothing to report yet
            self.assertIn("orchestrator still has no answer", self.read("kiro")[0])
            self.ev("kiro", "idle", ago=2)
            self.hub.tick()
            self.assertEqual(self.read("kiro"), [])
            self.assertEqual([n["kind"] for n in room.snapshot()["needs"]], ["stalled"])

    def test_room_closed_while_the_reminder_is_written(self):
        self.send("orchestrator", "kiro", "goal", reply=True)
        self.read("kiro")
        for n in ("kiro", "agy"):
            self.ev(n, "idle", ago=5)
        real = room.stalled

        def closing(c, r):  # room.py stop, in another process, at this very moment
            owed = real(c, r)
            c.execute("update room set status='closing'")
            return owed
        with mock.patch.object(room, "STALL", 1), mock.patch.object(room, "stalled", closing):
            self.hub.tick()
        self.assertFalse(self.hub.tick())

    def test_unread_message_to_a_gone_agent_does_not_hide_a_stall(self):
        self.send("orchestrator", "kiro", "goal", reply=True)
        self.read("kiro")
        self.send("kiro", "agy", "do it")
        self.ev("agy", "exited")
        self.ev("kiro", "idle", ago=5)
        with mock.patch.object(room, "STALL", 1):
            self.assertEqual([n["kind"] for n in room.snapshot()["needs"]], ["stalled"])


class Commands(InTemp):
    def out(self, fn, *a):
        with contextlib.redirect_stdout(io.StringIO()) as o, mock.patch.object(room.time, "sleep"):
            rc = fn(*a)
        return rc, o.getvalue()

    def test_wait(self):
        self.assertEqual(self.out(room.wait, 0)[0], 1)
        self.open()
        self.assertEqual(self.out(room.wait, 0)[0], 3)
        self.send("kiro", "orchestrator", "DONE")
        self.assertEqual(self.out(room.wait, 5), (0, "[kiro -> orchestrator] DONE\n"))
        self.assertEqual(self.out(room.wait, 0)[0], 3)  # told once
        self.ev("agy", "blocked")
        rc, text = self.out(room.wait, 5)
        self.assertEqual((rc, "agy asks for a permission" in text), (0, True))
        self.assertEqual(self.out(room.wait, 0)[0], 3)  # the same question is not told again
        with box.connect(room.db_path()) as c:
            c.execute("update room set beat=0")  # no hub: stop closes the room itself
        self.assertTrue(room.stop())
        self.assertIn("closed", self.out(room.wait, 5)[1])

    def test_stop_after_a_killed_hub_cleans_up(self):
        (self.root / ".agents" / "skills").mkdir(parents=True)  # the user's own: must stay
        self.open(writer="kiro")
        for n in ("kiro", "agy"):
            room.write_config(self.rid, n, n == "kiro")
        lock = self.root / ".handoff" / "write.lock"
        lock.write_text(f"room={self.rid} kiro pid=1\n", encoding="utf-8")
        with box.connect(room.db_path()) as c:
            c.execute("update room set beat=beat-60")
        self.assertIn("hub", [n["kind"] for n in room.snapshot()["needs"]])
        self.assertTrue(room.stop())
        self.assertFalse(room.stop())
        self.assertFalse(lock.exists() or (self.root / ".kiro").exists() or (self.root / ".agents" / "plugins").exists())
        self.assertTrue((self.root / ".agents" / "skills").is_dir())
        self.assertEqual(room.snapshot()["room"]["status"], "closed")

    def test_config_keeps_readers_read_only(self):
        d = json.loads(room.command("agy", False, "p")[3])["permissions"]
        self.assertEqual(set(d["deny"]), {"write_file(*)", "command(*)"})
        w = json.loads(room.command("agy", True, "p")[3])["permissions"]
        self.assertEqual((set(w["ask"]), "deny" in w), (set(d["deny"]), False))
        for write in (False, True):
            k, = room.config_files(1, "kiro", write).values()
            self.assertEqual("write" in k["tools"], write)
            self.assertNotIn("write", k["allowedTools"])
            self.assertNotIn("shell", k["allowedTools"])

    def test_start_refuses_bad_input(self):
        ok = {"goal": "g", "agents": "kiro,agy", "lead": None, "writer": None, "max": 20}
        for bad in ({"agents": "kiro"}, {"agents": "kiro,codex"}, {"lead": "codex"}, {"writer": "codex"}, {"goal": " "}, {"max": 1}):
            with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(room.sys, "platform", "win32"), \
                    mock.patch.object(room.shutil, "which", lambda x: x), mock.patch.object(room.subprocess, "Popen", side_effect=AssertionError("must not start")):
                self.assertEqual(room.start(SimpleNamespace(**{**ok, **bad})), 2, bad)
        self.assertFalse(room.db_path().exists())


class PanelRoom(InTemp):
    def req(self, body=None, origin=True):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        host = f"127.0.0.1:{self.server.server_port}"
        c.request("POST" if body is not None else "GET", "/api/room?t=tok", body=json.dumps(body) if body is not None else None,
                  headers={"Host": host, **({"Origin": f"http://{host}"} if origin else {})})
        r = c.getresponse()
        data = json.loads(r.read())
        c.close()
        return r.status, data

    def test_spare_browser_connection_does_not_block_the_panel(self):
        self.server = panel.make_server("tok")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        with socket.create_connection(("127.0.0.1", self.server.server_port)):  # open, nothing sent
            time.sleep(0.2)
            self.assertEqual(self.req()[0], 200)

    def test_room_api(self):
        self.server = panel.make_server("tok")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.assertEqual(self.req()[1]["room"], None)
        self.assertEqual(self.req({"action": "send", "to": "kiro", "text": "x"})[0], 400)  # no room
        self.open(limit=1)
        self.assertEqual(self.req({"action": "send", "to": "kiro", "text": "x"}, origin=False)[0], 403)
        for bad in ({"action": "send", "to": "nobody", "text": "x"}, {"action": "send", "to": "kiro", "text": " "}, {"action": "nope"}, {},
                    {"action": "seen", "ids": ["1"]}, {"action": "forget", "name": "../STATE"}):
            self.assertEqual(self.req(bad)[0], 400, bad)
        s = self.req({"action": "send", "to": "kiro", "text": "chào"})[1]
        self.assertEqual([(m["src"], m["dst"], m["text"]) for m in s["messages"]], [("user", "kiro", "chào")])
        self.assertEqual(self.read("kiro"), ["chào"])
        self.send("kiro", "user", "xong")
        s = self.req()[1]
        self.assertEqual((s["room"]["paused"], [n["kind"] for n in s["needs"]]), (True, ["limit", "message"]))
        s = self.req({"action": "resume"})[1]
        self.assertEqual(s["room"]["caller"], None)
        self.ev("orchestrator", "caller", "codex")
        self.assertEqual(self.req()[1]["room"]["caller"], "codex")
        self.assertEqual(self.req({"action": "seen", "ids": [s["needs"][0]["id"]]})[1]["needs"], [])
        box.remember(room.memory_dir(), "kiro", "A fact", "text", "basis")
        self.assertEqual(self.req({"action": "forget", "name": "a-fact"})[1]["memory"], [])
        with box.connect(room.db_path()) as c:
            c.execute("update room set beat=0")
        self.assertEqual(self.req({"action": "stop"})[1]["room"]["status"], "closed")


@unittest.skipUnless(sys.platform == "win32", "Windows consoles")
class RealConsole(unittest.TestCase):
    def test_type_and_read_another_window(self):
        code = "s=input('READY>'); print('GOT:'+s, flush=True); input()"
        hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
        p = subprocess.Popen([sys.executable, "-c", code], creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=hidden)
        c, created = console_win.Console(p.pid), console_win.born(p.pid)

        def see(text):
            until = time.time() + 15
            while time.time() < until:
                if text in c.screen():
                    return True
                time.sleep(0.1)
            return False
        try:
            self.assertTrue(see("READY>"))
            c.type("chào bạn")
            c.enter()
            self.assertTrue(see("GOT:chào bạn"))
            c.p.kill()  # a helper that died is replaced
            c.p.wait()
            self.assertIn("GOT:", c.screen())
            console_win.kill_tree(p.pid, (created or 0) + 1)  # not the process we started: left alone
            self.assertIsNone(p.poll())
        finally:
            c.close()
            console_win.kill_tree(p.pid, created)
        self.assertIsNotNone(p.wait(10))
        self.assertIsNone(console_win.born(p.pid))


if __name__ == "__main__":
    unittest.main()
