"""The agent side of a room (see room.py): the mailbox, the shared memory, and what the agent CLIs start themselves.

room_mcp.py mcp  <room.db> <room> <agent>             stdio MCP server: send_message, read_inbox, remember, recall
room_mcp.py hook <room.db> <room> <agent> busy|idle   CLI hook at the start and end of a turn (JSON on stdin)

Everything is one SQLite file, .handoff/room.db; state is derived from its events, never stored. Memory is one Markdown
file per fact in .handoff/memory/, so the user can read, edit or delete it by hand.
"""
import contextlib
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

OUTSIDE = ("orchestrator", "user")  # not in a terminal of the room: the agent that opened it (whichever CLI that is), and the human
MAX_TEXT = 8000
STATES = ("busy", "idle", "blocked", "exited")
SCHEMA = """
create table if not exists room(id integer primary key, started real, ended real, goal text, lead text, members text, writer text,
  max_msgs integer, granted integer, status text, hub_pid integer, hub_born integer, beat real, wait_cursor integer default 0,
  wait_told text default '');
create table if not exists member(room integer, name text, pid integer, born integer, session text, primary key(room, name));
create table if not exists msg(id integer primary key, room integer, ts real, src text, dst text, text text, reply integer,
  auto integer, read_ts real);
create table if not exists ev(id integer primary key, room integer, ts real, agent text, kind text, info text);
"""
SECRET = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_\w{30,}|\bsk-[\w-]{20,}|\bxox[abp]-[\w-]{10,}"
                    r"|(?i:\b(?:password|passwd|secret|api[_-]?key|token)\b\s*[:=]\s*(?=\S*\d)\S{8,})")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")


@contextlib.contextmanager
def connect(db: Path):
    c = sqlite3.connect(db, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    try:
        yield c
    finally:
        c.close()


def event(db: Path, room: int, agent: str, kind: str, info: str = "") -> None:
    with connect(db) as c:
        c.execute("insert into ev(room,ts,agent,kind,info) values(?,?,?,?,?)", (room, time.time(), agent, kind, info[:MAX_TEXT]))


def last(c: sqlite3.Connection, room: int, agent: str, kind: str) -> str | None:
    r = c.execute("select info from ev where room=? and agent=? and kind=? order by id desc limit 1", (room, agent, kind)).fetchone()
    return r["info"] if r else None


def paused(c: sqlite3.Connection, room: int) -> bool:
    """The agents used up their messages: what they send each other waits until the user allows more."""
    r = c.execute("select max_msgs, granted from room where id=?", (room,)).fetchone()
    n = c.execute("select count(*) from msg where room=? and src not in ('orchestrator','user','room')", (room,)).fetchone()[0]
    return n >= r["max_msgs"] + r["granted"]


def send(db: Path, room: int, src: str, dst: str, text: str, reply: bool = False, auto: bool = False) -> int:
    text = str(text).strip()
    if not text:
        raise ValueError("text is empty")
    if len(text) > MAX_TEXT:
        raise ValueError(f"text is longer than {MAX_TEXT} characters: put it in a file and send the path, or shorten it")
    with connect(db) as c:
        r = c.execute("select members, status from room where id=?", (room,)).fetchone()
        if not r or r["status"] != "open":
            raise ValueError("the room is closed")
        names = [n for n in (*json.loads(r["members"]), *OUTSIDE) if n != src]
        if dst not in names:
            raise ValueError(f"unknown receiver {dst!r}, use one of: {', '.join(names)}")
        return c.execute("insert into msg(room,ts,src,dst,text,reply,auto) values(?,?,?,?,?,?,?)",
                         (room, time.time(), src, dst, text, int(reply), int(auto))).lastrowid


def unread(c: sqlite3.Connection, room: int, agent: str) -> list[sqlite3.Row]:
    held = " and src in ('orchestrator','user','room')" if paused(c, room) else ""
    return c.execute(f"select * from msg where room=? and dst=? and read_ts is null{held} order by id", (room, agent)).fetchall()


def read_inbox(db: Path, room: int, agent: str) -> list[dict]:
    with connect(db) as c:
        c.execute("begin immediate")  # two reads at once must not both get a message
        rows = unread(c, room, agent)
        c.executemany("update msg set read_ts=? where id=?", [(time.time(), r["id"]) for r in rows])
        c.execute("commit")
    return [{"from": r["src"], "text": r["text"], "wants_reply": bool(r["reply"])} for r in rows]


# --- memory -----------------------------------------------------------------------------------------------------------

def slug(title: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", title.lower().replace("đ", "d")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60].strip("-")


def memories(folder: Path) -> list[dict]:
    out = []
    for f in sorted(folder.glob("*.md")):
        if not NAME.match(f.stem):
            continue  # not written by remember()
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        meta, _, body = text.removeprefix("---\n").partition("\n---\n") if text.startswith("---\n") else ("", "", text)
        info = dict(line.split(": ", 1) for line in meta.splitlines() if ": " in line)
        out.append({"name": f.stem, "title": info.get("title", f.stem), "by": info.get("by", ""), "date": info.get("date", ""),
                    "basis": info.get("basis", ""), "text": body.strip()})
    return out


def remember(folder: Path, agent: str, title: str, fact: str, basis: str) -> str:
    title, fact, basis = (" ".join(str(title).split())[:120], str(fact).strip(), " ".join(str(basis).split())[:300])
    name = slug(title)
    if not name or not fact or not basis:
        raise ValueError("title, fact and basis are all required")
    if len(fact) > 2000:
        raise ValueError("one fact per entry, at most 2000 characters")
    if SECRET.search(f"{title}\n{fact}\n{basis}"):
        raise ValueError("this looks like a secret; it was not saved")
    folder.mkdir(parents=True, exist_ok=True)
    known = (folder / f"{name}.md").exists()
    (folder / f"{name}.md").write_text(f"---\ntitle: {title}\nby: {agent}\ndate: {time.strftime('%Y-%m-%d')}\nbasis: {basis}\n---\n{fact}\n",
                                       encoding="utf-8", newline="\n")
    return f"{'updated' if known else 'saved'} {name}"


def recall(folder: Path, name: str) -> str:
    found = [m for m in memories(folder) if m["name"] == name]
    if not found:
        raise ValueError("no such entry; entries: " + (", ".join(m["name"] for m in memories(folder)) or "none"))
    m = found[0]
    return f"{m['title']}\n(by {m['by']}, {m['date']}; basis: {m['basis']})\n\n{m['text']}"


def forget(folder: Path, name: str) -> None:
    if not NAME.match(name) or not (folder / f"{name}.md").is_file():
        raise ValueError(f"no memory entry named {name!r}")
    (folder / f"{name}.md").unlink()


# --- MCP server and hook ----------------------------------------------------------------------------------------------

def tool(name: str, description: str, required: list[str], /, **props) -> dict:
    return {"name": name, "description": description, "inputSchema": {"type": "object", "properties": props, "required": required}}


TEXT = {"type": "string"}
TOOLS = [
    tool("send_message", "Send a message to another member of the room, to 'orchestrator' (the agent that opened the room) or to 'user' (the human). It is "
         "delivered when they are idle. Do not wait or poll for the answer: end your turn, you are told when a message arrives.",
         ["to", "text"], to=TEXT, text=TEXT, expect_reply={"type": "boolean", "description": "true if you need an answer to go on"}),
    tool("read_inbox", "Return your unread room messages and mark them read.", []),
    tool("remember", "Save one lasting fact about this project for every agent in later rooms (a decision, a constraint, a trap). Not for "
         "bugs found or fixed here, progress notes, guesses or secrets. The same title overwrites the old entry.",
         ["title", "fact", "basis"], title=TEXT, fact=TEXT, basis={"type": "string", "description": "how you know: file:line, a command, who decided"}),
    tool("recall", "Return one entry of the shared memory by its name.", ["name"], name=TEXT),
]


def call(db: Path, room: int, me: str, name: str, a: dict) -> str:
    folder = db.parent / "memory"
    if name == "send_message":
        send(db, room, me, a.get("to", ""), a.get("text", ""), a.get("expect_reply") is True)
        return "queued; end your turn now unless you have other work"
    if name == "read_inbox":
        return json.dumps(read_inbox(db, room, me), ensure_ascii=False)
    if name == "remember":
        return remember(folder, me, a.get("title", ""), a.get("fact", ""), a.get("basis", ""))
    if name == "recall":
        return recall(folder, str(a.get("name", "")))
    raise ValueError(f"unknown tool {name!r}")


def serve(db: Path, room: int, me: str) -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        try:
            m = json.loads(line)
            method, mid = m["method"], m["id"]
        except (ValueError, KeyError, TypeError):
            continue  # a notification, or not JSON-RPC
        p, r = m.get("params") or {}, {"jsonrpc": "2.0", "id": mid}
        if method == "initialize":
            r["result"] = {"protocolVersion": p.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                           "serverInfo": {"name": "crosshand-room", "version": "1"}}
        elif method == "tools/list":
            r["result"] = {"tools": TOOLS}
            with contextlib.suppress(sqlite3.Error):  # a busy database must not end the server; the hub then reports the agent as stuck
                event(db, room, me, "tools")  # the hub writes to an agent only once it can answer
        elif method == "tools/call":
            try:
                text, bad = call(db, room, me, p.get("name"), p.get("arguments") or {}), False
            except (ValueError, OSError, sqlite3.Error) as e:
                text, bad = f"error: {e}", True
            r["result"] = {"content": [{"type": "text", "text": text}], "isError": bad}
        elif method == "ping":
            r["result"] = {}
        else:
            r["error"] = {"code": -32601, "message": "method not found"}
        print(json.dumps(r, ensure_ascii=False), flush=True)


def last_answer(d: dict) -> str:
    """The text the agent ended its turn with: kiro puts it in the hook input, agy only names its transcript file."""
    if d.get("assistant_response"):
        return str(d["assistant_response"])
    text = ""
    try:
        with open(d.get("transcriptPath") or "", encoding="utf-8") as f:
            for line in f:
                s = json.loads(line)
                if s.get("type") == "USER_INPUT":
                    text = ""
                elif s.get("type") == "PLANNER_RESPONSE" and s.get("content"):
                    text = s["content"]
    except (OSError, ValueError, AttributeError):
        pass
    return str(text)


def model_of(d: dict) -> str:
    """The model this session uses: kiro keeps it in its session file, agy notes it on every answer in the transcript. "" = unknown."""
    try:
        if d.get("transcriptPath"):
            with open(d["transcriptPath"], encoding="utf-8") as f:
                return next((str(m) for line in reversed(f.readlines()) if (m := json.loads(line).get("model"))), "")
        f = Path.home() / ".kiro" / "sessions" / "cli" / f"{d['session_id']}.json"
        return str(json.loads(f.read_text(encoding="utf-8"))["session_state"]["rts_model_state"]["model_info"]["model_id"] or "")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def hook(db: Path, room: int, me: str, kind: str) -> None:
    try:
        d = json.loads(sys.stdin.buffer.read() or b"{}")
    except ValueError:
        d = {}
    session = d.get("session_id") or d.get("conversationId")
    if session:
        with connect(db) as c:
            c.execute("update member set session=? where room=? and name=?", (str(session), room, me))
    event(db, room, me, kind, last_answer(d) if kind == "idle" else "")
    model = model_of(d)
    if model:
        with connect(db) as c:
            changed = model != last(c, room, me, "model")
        if changed:
            event(db, room, me, "model", model)
    if "hookEventName" in d:  # agy wants a JSON object back; what kiro's prompt hook prints would go into its context
        print("{}")


if __name__ == "__main__":
    what, db_path, room_id, agent = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    if what == "mcp":
        serve(db_path, room_id, agent)
    else:
        hook(db_path, room_id, agent, sys.argv[5])
