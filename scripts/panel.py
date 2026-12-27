"""Local panel: workers running now, agents/models found on this machine, the tier priority list, and the call log.

Usage: uv run <path>/panel.py [--port N] [--no-browser] [--overview]   (run it from the project root to see its log)
--overview prints a text summary (agents, tier lists, last calls) and exits without starting the server.
Serves on 127.0.0.1 only (port 2310, or a free one if busy), behind a random token in the URL. Ctrl+C stops it.
Edits go to ~/.agent-crosshand/agents.json; the log is read from ./.handoff/log.jsonl.
The Room tab shows and steers the room room.py runs in this folder: GET /api/room, POST /api/room {action: send|resume|stop|seen|forget}.
"""
import argparse
import http.server
import json
import re
import secrets
import shutil
import sqlite3
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delegate  # noqa: E402
import probe  # noqa: E402
import room  # noqa: E402

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,29}$")
TRANSCRIPT = re.compile(r"^\d{8}T\d{6}-[a-z0-9_-]+-\d+\.log$")  # names made by delegate.keep_transcript
SPEC_KEYS = ("read_only_args", "write_args", "model_args", "effort_args", "models_cmd")
MAX_BODY = 64_000
PORT = 2310


def str_list(v, required: bool = False) -> list[str]:
    if v is None and not required:
        return []
    if not (isinstance(v, list) and len(v) <= 30 and (v or not required)
            and all(isinstance(x, str) and 0 < len(x) <= 300 and x.isprintable() for x in v)):
        raise ValueError("expected a list of non-empty strings")
    return v


def check_tiers(tiers, cfg: dict) -> dict | None:
    if tiers is None:
        return None
    if not isinstance(tiers, dict) or set(tiers) - set(delegate.TIERS):
        raise ValueError(f"tiers must only use {', '.join(delegate.TIERS)}")
    known = {*delegate.BUILTIN, *cfg["custom"]}
    out = {}
    for tier, rows in tiers.items():
        if not isinstance(rows, list) or len(rows) > 20:
            raise ValueError(f"{tier}: expected a list of at most 20 entries")
        out[tier] = []
        for row in rows:
            if not (isinstance(row, list) and len(row) == 3):
                raise ValueError("each entry is [agent, model, effort]")
            agent, model, effort = row
            if agent not in known:
                raise ValueError(f"unknown agent {agent!r}")
            if model is not None and not (isinstance(model, str) and 0 < len(model) <= 100 and model.isprintable()):
                raise ValueError(f"bad model name for {agent}")
            if effort is not None:
                allowed = cfg["detected"].get(agent, {}).get("efforts") or delegate.EFFORTS
                if effort not in allowed:
                    raise ValueError(f"effort {effort!r} not allowed for {agent}")
            out[tier].append([agent, model, effort])
    return out


def apply_allow(body: dict, cfg: dict) -> None:
    agent, allow = body.get("agent"), str_list(body.get("allow"))
    if agent not in {*delegate.BUILTIN, *cfg["custom"]}:
        raise ValueError(f"unknown agent {agent!r}")
    bad = [x for x in allow if not delegate.ALLOW.match(x)]
    if bad:
        raise ValueError("server/tool only (letters, digits, _ or -): " + ", ".join(bad))
    cfg["allow"][agent] = list(dict.fromkeys(allow))
    if not allow:
        cfg["allow"].pop(agent)


def apply_custom(body: dict, cfg: dict) -> None:
    name = body.get("name")
    if not (isinstance(name, str) and NAME.match(name)) or name in delegate.BUILTIN or name == "auto":
        raise ValueError("name: a-z, 0-9, _ or -, at most 30 chars, not a built-in agent")
    if body.get("delete"):
        cfg["custom"].pop(name, None)
        cfg["detected"].pop(name, None)
        cfg["allow"].pop(name, None)
        if cfg["tiers"]:
            cfg["tiers"] = {t: [r for r in rows if r[0] != name] for t, rows in cfg["tiers"].items()}
        return
    spec = body.get("spec")
    if not isinstance(spec, dict):
        raise ValueError("spec is required")
    run = str_list(spec.get("run"), required=True)
    if not any("{brief}" in x for x in run[1:]):
        raise ValueError("run must contain {brief} after the program name")
    cfg["custom"][name] = {"run": run, **{k: str_list(spec.get(k)) for k in SPEC_KEYS}}


def read_activity(query: dict) -> list[dict]:
    """Last 200 activity lines of a running worker (?pid=) or a kept transcript (?file=)."""
    pid, name = query.get("pid", [""])[0], query.get("file", [""])[0]
    if pid.isdigit():
        f = delegate.ROOT / ".handoff" / "running" / f"{int(pid)}.log"
    elif TRANSCRIPT.match(name):
        f = delegate.ROOT / ".handoff" / "sessions" / name
    else:
        raise ValueError("pid=<number> or file=<transcript name>")
    try:
        lines = f.read_text(encoding="utf-8").splitlines()[-200:]
    except OSError:
        return []  # finished (moved) or not started yet
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def room_action(body: dict) -> dict:
    """What the user does in the Room tab; returns the new snapshot."""
    act, r = body.get("action"), room.need_open()
    if act == "forget":
        room.box.forget(room.memory_dir(), str(body.get("name", "")))
    elif act not in ("send", "resume", "stop", "seen"):
        raise ValueError("unknown action")
    elif not r:
        raise ValueError("no open room")
    elif act == "send":
        room.box.send(room.db_path(), r["id"], "user", str(body.get("to", "")), str(body.get("text", "")), reply=True)
    elif act == "resume":
        room.resume()
    elif act == "stop":
        room.stop()
    else:
        ids = body.get("ids")
        if not isinstance(ids, list) or not all(type(i) is int for i in ids):
            raise ValueError("ids: a list of message ids")
        room.seen(ids)
    return room.snapshot()


def usage(log: list[dict], now: float) -> dict:
    """agent -> {today, week: {calls, input, output}} from the log."""
    day, out = time.strftime("%Y-%m-%d", time.localtime(now)), {}
    for r in log:
        t = delegate.epoch(r.get("ts"))
        if t is None or t < now - 7 * 86400:
            continue
        tk = r.get("tokens") or {}
        for span in ("week", "today") if r["ts"].startswith(day) else ("week",):
            x = out.setdefault(r.get("agent") or "?", {}).setdefault(span, {"calls": 0, "input": 0, "output": 0})
            x["calls"] += 1
            x["input"] += tk.get("input") or 0
            x["output"] += tk.get("output") or 0
    return out


def resumable(log: list[dict], cool: dict, now: float) -> list[dict]:
    """Unfinished sessions of the last 7 days whose agent is no longer cooling: newest 5. The panel only copies the
    resume command; it never runs a worker."""
    done = {r.get("session") for r in log if r.get("exit_code") == 0}
    out = [r for r in log if r.get("resume") and r.get("exit_code") not in (0, None) and r.get("session") not in done
           and (delegate.epoch(r.get("ts")) or 0) > now - 7 * 86400 and (r.get("agent"), r.get("model")) not in cool]
    return [{k: r.get(k) for k in ("ts", "agent", "model", "label", "resume", "cwd", "error", "session")}
            for r in out[-5:][::-1]]


def agents_here(cfg: dict, tiers: dict) -> list[str]:
    """The agents on PATH right now, in the order of the priority lists."""
    known = {*delegate.BUILTIN, *cfg["custom"]}
    order = dict.fromkeys([row[0] for rows in tiers.values() for row in rows if row[0] in known] + [*delegate.BUILTIN, *cfg["custom"]])
    return [a for a in order if shutil.which(delegate.executable(a, cfg))]


def orchestrator(running: list[dict], log: list[dict]) -> str | None:
    """Who calls the workers: the callers of the running ones, else of the last call, else who opened this panel."""
    now = dict.fromkeys(r["caller"] for r in running if r.get("caller"))
    return " + ".join(now) or (log[-1].get("caller") if log else None) or delegate.caller()


def state() -> dict:
    cfg = delegate.load_config()
    defaults, running = delegate.default_tiers(cfg), delegate.read_running()
    log, now, cool = delegate.read_log(), time.time(), delegate.cooling()
    return {**cfg, "defaults": defaults, "here": agents_here(cfg, cfg["tiers"] or defaults), "orchestrator": orchestrator(running, log), "builtin": list(delegate.BUILTIN),
            "efforts": list(delegate.EFFORTS), "tier_names": list(delegate.TIERS), "log": log,
            "running": running, "now": now, "usage": usage(log, now),
            "cooling": {f"{a}|{m or ''}": c for (a, m), c in cool.items()}, "resumable": resumable(log, cool, now),
            "health": {a: e.get("auth", "unknown") for a, e in cfg["detected"].items()}, "login_cmd": probe.LOGIN_CMD,
            "update": delegate.update_notice(),
            "role_tiers": {name: delegate.role_tier(f) for name, f in sorted(delegate.roles().items())},
            "config_path": str(delegate.CONFIG), "log_path": str(delegate.ROOT / ".handoff" / "log.jsonl")}


def overview(st: dict) -> str:
    """Plain-text summary of state() for the terminal (/ach-overview)."""
    out = ([st["update"]] if st.get("update") else []) + [f"Running: {len(st['running'])}"]
    for r in st["running"]:
        out.append(f"  {r.get('label') or '-'}  {r.get('agent')}  {r.get('role') or '-'}  {int(time.time() - r.get('started', 0))}s"
                   f"{'  WRITE' if r.get('write') else ''}  {r.get('task', '')[:70]}")
    out += [f"Config: {st['config_path']}", "Agents:"]
    for agent, e in st["detected"].items():
        today = st["usage"].get(agent, {}).get("today")
        out.append(f"  {agent:10} {len(e.get('models') or [])} models"
                   + (f"  today: {today['calls']} calls, {today['input'] + today['output']} tokens" if today else "")
                   + (f"  NOT LOGGED IN: {st['login_cmd'].get(agent, agent + ' login')}" if e.get("auth") == "missing" else "")
                   + (f"  ERROR: {e['error']}" if e.get("error") else ""))
    for key, c in st["cooling"].items():
        out.append(f"  cooling   {key.rstrip('|')} until {delegate.stamp(c['until'])}: {c['reason']}")
    missing = [a for a in st["builtin"] if a not in st["detected"]]
    if missing:
        out.append(f"  not found: {', '.join(missing)}")
    for agent, tools in st["allow"].items():
        out.append(f"  {agent:10} auto-approves: {', '.join(tools)}")
    out.append("Tiers (" + ("your edits" if st["tiers"] else "defaults") + "):")
    tiers = st["tiers"] or st["defaults"]
    for tier in st["tier_names"]:
        rows = [a + (f"({', '.join(x for x in (m, e) if x)})" if m or e else "") for a, m, e in tiers.get(tier, [])]
        out.append(f"  {tier:9} {' -> '.join(rows) or '(empty)'}")
    log = st["log"]
    out.append(f"Log: {len(log)} calls ({st['log_path']})")
    for r in log[-5:]:
        status = f"ERROR: {r['error'][:60]}" if r.get("error") else f"exit {r.get('exit_code')}"
        status = f"NEEDS: {'; '.join(r['needs'])[:60]}" if r.get("needs") else status
        out.append(f"  {r.get('ts', '?')}  {r.get('label') or '-'}  {r.get('agent', '?')}  {r.get('model') or '-'}  {r.get('seconds', '?')}s  {status}")
    if st["resumable"]:
        out.append("Can resume (run in that folder):")
        out += [f"  {r['ts']}  {r.get('label') or '-'}  {r['resume']}" for r in st["resumable"]]
    return "\n".join(out)


def make_server(token: str, port: int = 0) -> http.server.HTTPServer:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def allowed(self) -> bool:
            port = self.server.server_port
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            t = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("t", [""])[0]
            # Host check blocks DNS rebinding; Origin check blocks cross-site form posts
            host = self.headers.get("Host")
            ok = host in hosts and secrets.compare_digest(t, token)
            return ok and (self.command != "POST" or self.headers.get("Origin") == f"http://{host}")

        def send(self, code: int, body, ctype: str = "application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self.allowed():
                return self.send(403, {"error": "forbidden"})
            path = urllib.parse.urlsplit(self.path).path
            if path == "/":
                return self.send(200, PAGE.encode(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self.send(200, state())
            if path == "/api/running":
                return self.send(200, delegate.read_running())
            if path == "/api/room":
                try:
                    return self.send(200, room.snapshot())
                except sqlite3.Error as e:
                    return self.send(503, {"error": f"room.db: {e}"})
            if path == "/api/activity":
                try:
                    return self.send(200, read_activity(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)))
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
            self.send(404, {"error": "not found"})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                self.close_connection = True
                return self.send(413, {"error": "body too large"})
            raw = self.rfile.read(n)  # read before any reply: an unread body resets the socket on Windows
            if not self.allowed():
                return self.send(403, {"error": "forbidden"})
            try:
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
                path = urllib.parse.urlsplit(self.path).path
                if path == "/api/tiers":
                    cfg = delegate.load_config()
                    cfg["tiers"] = check_tiers(body.get("tiers"), cfg)
                    delegate.save_config(cfg)
                elif path == "/api/custom":
                    cfg = delegate.load_config()
                    apply_custom(body, cfg)
                    delegate.save_config(cfg)
                elif path == "/api/allow":
                    cfg = delegate.load_config()
                    apply_allow(body, cfg)
                    delegate.save_config(cfg)
                elif path == "/api/probe":
                    probe.probe()
                elif path == "/api/room":
                    return self.send(200, room_action(body))
                else:
                    return self.send(404, {"error": "not found"})
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            except sqlite3.Error as e:
                return self.send(503, {"error": f"room.db: {e}"})
            self.send(200, state())

    class Server(http.server.HTTPServer):
        # on Windows SO_REUSEADDR lets a second panel steal a port in use; elsewhere it only skips TIME_WAIT
        allow_reuse_address = sys.platform != "win32"

    return Server(("127.0.0.1", port), Handler)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, help=f"default {PORT}, or a free one if {PORT} is busy")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--overview", action="store_true", help="print a text summary and exit (no server)")
    a = p.parse_args()
    delegate.refresh_kit()
    if not delegate.CONFIG.exists():
        print("No agents.json yet: probing this machine first...")
        probe.probe()
    if a.overview:
        print(overview(state()))
        return 0
    token = secrets.token_urlsafe(16)
    try:
        server = make_server(token, PORT if a.port is None else a.port)
    except OSError:
        if a.port is not None:
            raise
        print(f"Port {PORT} is busy, using a free one.")
        server = make_server(token, 0)
    url = f"http://localhost:{server.server_port}/?t={token}"  # server still binds 127.0.0.1 only
    print(f"Panel: {url}\nCtrl+C to stop.", flush=True)
    if not a.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


PAGE = r"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agent Panel</title>
<script>
// apply the saved theme before first paint to avoid a flash
try { const t = localStorage.getItem("panel-theme"); if (t === "light" || t === "dark") document.documentElement.dataset.theme = t; } catch (e) {}
</script>
<style>
:root {
  color-scheme: light;
  --bg: #f5f6f8; --surface: #ffffff; --surface-2: #f0f2f5; --text: #151821; --muted: #545b69; --faint: #6b7280;
  --line: #e3e6eb; --line-strong: #d2d6de;
  --accent: #4f46e5; --accent-hover: #4338ca; --accent-soft: #eef0ff; --accent-text: #ffffff;
  --ok: #15803d; --ok-soft: #e7f6ec; --bad: #c62828; --bad-soft: #fdecec; --warn: #a16207; --warn-soft: #fdf5e1; --logo: #eab308;
  --shadow: 0 1px 2px rgba(16, 24, 40, .04), 0 1px 3px rgba(16, 24, 40, .06);
  --shadow-lg: 0 8px 24px rgba(16, 24, 40, .14);
  --fb: #c2410c;
  --radius: 10px; --radius-sm: 7px;
  --mono: ui-monospace, "Cascadia Code", Consolas, "SF Mono", monospace;
  --z-sticky: 10; --z-toast: 20;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --bg: #0e1015; --surface: #161920; --surface-2: #1d2129; --text: #e7e9ee; --muted: #a7adba; --faint: #8b93a1;
    --line: #272c36; --line-strong: #343a46;
    --accent: #8b8df9; --accent-hover: #a3a5fb; --accent-soft: #24264a; --accent-text: #0e1015;
    --ok: #4ade80; --ok-soft: #12291b; --bad: #f87171; --bad-soft: #351718; --warn: #fbbf24; --warn-soft: #33270c; --logo: #fbbf24; --fb: #fb923c;
    --shadow: 0 0 0 1px rgba(255, 255, 255, .02); --shadow-lg: 0 8px 28px rgba(0, 0, 0, .55);
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --bg: #0e1015; --surface: #161920; --surface-2: #1d2129; --text: #e7e9ee; --muted: #a7adba; --faint: #8b93a1;
  --line: #272c36; --line-strong: #343a46;
  --accent: #8b8df9; --accent-hover: #a3a5fb; --accent-soft: #24264a; --accent-text: #0e1015;
  --ok: #4ade80; --ok-soft: #12291b; --bad: #f87171; --bad-soft: #351718; --warn: #fbbf24; --warn-soft: #33270c; --logo: #fbbf24; --fb: #fb923c;
  --shadow: 0 0 0 1px rgba(255, 255, 255, .02); --shadow-lg: 0 8px 28px rgba(0, 0, 0, .55);
}
* { box-sizing: border-box; }
html { background: var(--bg); }
body { margin: 0; background: var(--bg); color: var(--text); font: 14px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  -webkit-font-smoothing: antialiased; }
main { max-width: 1120px; margin: 0 auto; padding: 20px clamp(14px, 3vw, 32px) 48px; }
code, .mono { font-family: var(--mono); font-size: 12px; }
h1 { font-size: 17px; margin: 0; display: flex; align-items: center; gap: 9px; white-space: nowrap; }
h2 { font-size: 14px; margin: 0; font-weight: 650; }
p { margin: 0; }
.sub { color: var(--muted); font-size: 13px; }
.faint { color: var(--faint); }
.logo { display: grid; color: var(--text); }
.logo svg { width: 26px; height: 26px; }
[hidden] { display: none !important; }

/* header: title, tabs, theme on one line */
.top { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; margin-bottom: 18px; }
.top .tabs { margin-right: auto; }
.seg { display: inline-flex; background: var(--surface-2); border: 1px solid var(--line); border-radius: 999px; padding: 3px; gap: 2px; }
.seg button { display: inline-flex; align-items: center; gap: 6px; border: 0; background: none; color: var(--muted); font: inherit; font-size: 13px;
  padding: 5px 13px; border-radius: 999px; cursor: pointer; transition: background-color .15s, color .15s; }
.seg button:hover { color: var(--text); }
.seg button[aria-checked="true"], .seg button[aria-selected="true"] { background: var(--surface); color: var(--text); box-shadow: var(--shadow); font-weight: 600; }
.seg svg { width: 15px; height: 15px; }
.theme button, .lang button { padding: 5px 9px; }
.count { font-size: 11.5px; font-weight: 600; color: var(--faint); font-variant-numeric: tabular-nums; }
.count.bad { color: var(--bad); }

.stack { display: flex; flex-direction: column; gap: 14px; }
.toolbar { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; min-height: 34px; }

/* surfaces */
.card { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); box-shadow: var(--shadow); }
.card-head { display: flex; align-items: center; gap: 10px; padding: 10px 14px; border-bottom: 1px solid var(--line); flex-wrap: wrap; }
.card-head .grow { flex: 1; min-width: 0; }
.list > .item { border-bottom: 1px solid var(--line); }
.list > .item:last-child { border-bottom: 0; }

/* agents */
.agent-row { display: grid; grid-template-columns: 10px minmax(110px, 150px) minmax(0, 1fr) auto auto; gap: 14px; align-items: center; padding: 10px 14px; }
.agent-row .name { font-weight: 650; display: flex; align-items: center; gap: 6px; min-width: 0; }
.agent-row.off .name { color: var(--muted); font-weight: 500; }
.path { color: var(--faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.agent-extra { padding: 0 14px 12px calc(14px + 10px + 14px); display: flex; flex-direction: column; gap: 8px; }
.dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ok); box-shadow: 0 0 0 3px var(--ok-soft); }
.dot.off { background: var(--faint); box-shadow: 0 0 0 3px var(--line); }
.dot.err { background: var(--bad); box-shadow: 0 0 0 3px var(--bad-soft); }
.chips { display: flex; flex-wrap: wrap; gap: 4px; }
.chip { display: inline-flex; align-items: center; gap: 4px; background: var(--surface-2); border: 1px solid var(--line); color: var(--text);
  border-radius: 999px; padding: 0 8px; font-size: 12px; line-height: 20px; white-space: nowrap; }
.chip.accent { background: var(--accent-soft); border-color: transparent; color: var(--accent); font-weight: 600; }
.chip.guess { color: var(--muted); border-style: dashed; background: none; }
.chip.ok { background: var(--ok-soft); border-color: transparent; color: var(--ok); }
.chip.warn { background: var(--warn-soft); border-color: transparent; color: var(--warn); }
.chip.bad { background: var(--bad-soft); border-color: transparent; color: var(--bad); }
.models { max-height: 168px; overflow-y: auto; }
.note { border-radius: var(--radius-sm); padding: 7px 10px; font-size: 12.5px; }
.note.bad { background: var(--bad-soft); color: var(--bad); }
.note.warn { background: var(--warn-soft); color: var(--warn); }
.row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.count.live { color: var(--ok); }
.act { max-height: 360px; overflow: auto; padding: 8px 14px 12px; font-size: 12.5px; }
.act-row { display: grid; grid-template-columns: 62px 14px 1fr; gap: 8px; padding: 2px 0; line-height: 1.45; }
.act-row .when { color: var(--faint); font-variant-numeric: tabular-nums; }
.act-row.k-tool .k { color: var(--accent); } .act-row.k-ok .k { color: var(--ok); }
.act-row.k-fail, .act-row.k-err { color: var(--bad); }
.act-row.k-think, .act-row.k-done, .act-row.k-start { color: var(--muted); }
.allow-box { display: grid; gap: 6px; margin: 6px 0; }
.allow-box textarea { width: 100%; }
.empty { text-align: center; padding: 28px 16px; color: var(--muted); }

/* add-agent form, closed by default */
.add > summary { list-style: none; width: fit-content; }
.add > summary::-webkit-details-marker { display: none; }
.add[open] > summary { margin-bottom: 10px; }
.add-body { padding: 16px; display: grid; grid-template-columns: minmax(240px, 1fr) 2fr; gap: 20px; }
.add-main, .add-opt { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.add-opt .form-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 12px; }
.add-foot { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 10px 16px; border-top: 1px solid var(--line); flex-wrap: wrap; }
label.field { display: flex; flex-direction: column; gap: 4px; font-size: 12.5px; color: var(--text); font-weight: 600; }
.req { color: var(--bad); font-weight: 600; }
.group-label { font-size: 12.5px; color: var(--muted); font-weight: 600; }

/* controls */
button { font: inherit; }
.btn { display: inline-flex; align-items: center; gap: 6px; background: var(--accent); color: var(--accent-text); border: 1px solid transparent;
  border-radius: var(--radius-sm); padding: 6px 12px; font-size: 13px; font-weight: 600; cursor: pointer; white-space: nowrap;
  transition: background-color .15s, transform .05s; }
.btn svg { width: 15px; height: 15px; flex: none; }
.btn:hover { background: var(--accent-hover); }
.btn:active { transform: translateY(1px); }
.btn.ghost { background: var(--surface); color: var(--text); border-color: var(--line-strong); font-weight: 500; }
.btn.ghost:hover { background: var(--surface-2); }
.btn.quiet { background: none; color: var(--muted); border-color: transparent; font-weight: 500; padding: 4px 8px; }
.btn.quiet:hover { background: var(--surface-2); color: var(--text); }
.btn.danger { background: none; color: var(--bad); border-color: transparent; font-weight: 500; padding: 4px 8px; }
.btn.danger:hover { background: var(--bad-soft); }
.btn:disabled { opacity: .55; cursor: default; }
.btn[aria-expanded] svg { transition: transform .2s; }
.btn[aria-expanded="true"] svg { transform: rotate(180deg); }
.btn[aria-busy="true"] svg { animation: spin .8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.icon-btn { width: 28px; height: 28px; display: inline-grid; place-items: center; border: 1px solid transparent; background: none;
  color: var(--muted); border-radius: var(--radius-sm); cursor: pointer; }
.icon-btn:hover:not(:disabled) { color: var(--text); background: var(--surface-2); border-color: var(--line); }
.icon-btn:disabled { opacity: .3; cursor: default; }
.icon-btn svg { width: 15px; height: 15px; }
.icon-btn.x:hover:not(:disabled) { color: var(--bad); background: var(--bad-soft); border-color: transparent; }
select, input, textarea { background: var(--surface); color: var(--text); border: 1px solid var(--line-strong); border-radius: var(--radius-sm);
  padding: 4px 8px; height: 30px; font: inherit; font-size: 13px; min-width: 0; transition: border-color .15s, box-shadow .15s; }
textarea { height: auto; width: 100%; min-height: 56px; font-family: var(--mono); font-size: 12px; resize: vertical; padding: 6px 8px; }
input { width: 100%; }
select:hover, input:hover, textarea:hover { border-color: var(--faint); }
select:focus, input:focus, textarea:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
::placeholder { color: var(--faint); opacity: 1; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

/* tiers */
.tier-row { display: grid; grid-template-columns: 22px minmax(110px, 150px) minmax(150px, 1fr) minmax(110px, 140px) auto; gap: 8px; align-items: center; padding: 6px 10px 6px 14px; }
.tier-row.missing { background: var(--bad-soft); }
.tier-row select { width: 100%; }
.rank { color: var(--faint); font-size: 12px; font-weight: 600; font-variant-numeric: tabular-nums; text-align: center; }
.tier-row:first-child .rank { color: var(--accent); }
.tier-row .warn-text { grid-column: 2 / -1; color: var(--bad); font-size: 12px; margin-top: -2px; }
.moves { display: flex; gap: 2px; }
.roles { color: var(--faint); font-size: 12.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.savebar { position: sticky; bottom: 14px; z-index: var(--z-sticky); display: flex; justify-content: space-between; align-items: center; gap: 12px;
  background: var(--surface); border: 1px solid var(--line-strong); border-radius: var(--radius); padding: 8px 10px 8px 14px; box-shadow: var(--shadow-lg);
  animation: rise .2s cubic-bezier(.22, 1, .36, 1); }
.savebar .sub { color: var(--warn); font-weight: 600; }
@keyframes rise { from { opacity: 0; transform: translateY(8px); } }

/* log */
.stats { display: flex; flex-wrap: wrap; gap: 6px 26px; padding: 2px 2px 0; }
.stat { display: flex; align-items: baseline; gap: 6px; }
.stat b { font-size: 18px; font-weight: 650; font-variant-numeric: tabular-nums; letter-spacing: -.01em; }
.stat span { color: var(--muted); font-size: 13px; }
.stat.bad b { color: var(--bad); }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; font-size: 13px; }
th, td { text-align: left; padding: 7px 12px; border-bottom: 1px solid var(--line); vertical-align: middle; }
tbody tr:last-child td { border-bottom: 0; }
tbody tr:hover td { background: var(--surface-2); }
th { color: var(--muted); font-weight: 500; font-size: 12px; white-space: nowrap; }
td.num, th.num { text-align: right; white-space: nowrap; }
td.when { white-space: nowrap; color: var(--muted); }
tr.err-detail td { padding-top: 0; color: var(--bad); font-size: 12.5px; }
tr.err-detail:hover td, tr.err-detail td { background: none; }
.table-wrap { overflow-x: auto; }
.tokbar { display: inline-flex; align-items: center; gap: 8px; justify-content: flex-end; }
.tokbar i { display: block; width: 64px; height: 6px; border-radius: 999px; background: var(--surface-2); overflow: hidden; }
.tokbar i::before { content: ""; display: block; height: 100%; width: var(--w); background: var(--accent); border-radius: inherit; }
.two { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: 14px; }

/* room */
.room-grid { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 14px; align-items: start; }
.room-side { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
.room-goal { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--muted); font-size: 13px; }
.msgs { height: clamp(260px, 56vh, 620px); overflow-y: auto; padding: 4px 14px 12px; }
.msg { padding: 9px 0; border-bottom: 1px solid var(--line); }
.msg:last-child { border-bottom: 0; }
.msg-head { display: flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--muted); flex-wrap: wrap; }
.msg-head strong { color: var(--text); }
.msg-head .when { margin-left: auto; color: var(--faint); font-variant-numeric: tabular-nums; }
.msg-text { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 13.5px; margin-top: 2px; }
.msg.mine { border-left: 2px solid var(--accent); padding-left: 10px; margin-left: -12px; }
.composer { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 8px; align-items: end; padding: 10px 14px; border-top: 1px solid var(--line); }
.composer textarea { min-height: 34px; height: 34px; font: inherit; font-size: 13px; max-height: 160px; }
#room-map .topo { height: 330px; }
#room-map .n { cursor: default; }
.note .row { justify-content: space-between; min-height: 30px; }
.mem { padding: 8px 8px 8px 14px; font-size: 13px; }
.mem summary { cursor: pointer; overflow-wrap: anywhere; }
.mem .msg-text { font-size: 13px; }

/* map (topology) */
.map-wrap { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; align-items: start; }
.map-wrap.has-side { grid-template-columns: minmax(0, 1fr) 300px; }
.legend { display: flex; gap: 6px 14px; flex-wrap: wrap; font-size: 12.5px; color: var(--muted); }
.legend span { display: inline-flex; align-items: center; gap: 6px; }
.legend i { width: 9px; height: 9px; border-radius: 50%; display: inline-block; }
.legend i.l-active { background: var(--ok); } .legend i.l-recent { background: var(--warn); } .legend i.l-error { background: var(--bad); }
.legend i.l-fb { width: 16px; height: 0; border-radius: 0; border-top: 2px dashed var(--fb); }
.topo { position: relative; height: clamp(360px, 62vh, 640px); overflow: hidden; touch-action: none; cursor: grab; border-radius: 0 0 var(--radius) var(--radius);
  background-color: var(--bg); background-image: radial-gradient(var(--line-strong) 1px, transparent 1px); background-size: 20px 20px; }
.topo.dragging { cursor: grabbing; }
.topo > svg { width: 100%; height: 100%; display: block; }
.topo-models { position: absolute; left: 12px; top: 12px; align-items: center; }
.topo-models .lbl { padding: 0 6px 0 8px; font-size: 12.5px; color: var(--muted); }
.topo-tools { position: absolute; left: 12px; bottom: 12px; display: flex; flex-direction: column; gap: 2px; padding: 3px;
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-sm); box-shadow: var(--shadow); }
.n { cursor: pointer; outline: none; }
.n.orch { cursor: default; }
.n rect.box { fill: var(--surface); stroke: var(--line-strong); stroke-width: 1.5; transition: stroke .2s; }
.n.orch rect.box { fill: var(--accent-soft); stroke: var(--accent); stroke-width: 2; }
.n.s-active rect.box { stroke: var(--ok); stroke-width: 2.5; }
.n.s-recent rect.box { stroke: var(--warn); stroke-width: 2; }
.n.s-error rect.box { stroke: var(--bad); stroke-width: 2; }
.n.s-healthy rect.box { stroke: var(--ok); stroke-opacity: .45; }
.n.s-idle rect.box { stroke-dasharray: 4 4; fill: none; }
.n.s-idle text { opacity: .7; }
.n.sel rect.box { stroke-width: 3.5; }
.n:hover rect.box { stroke-width: 2.5; }
.n rect.ring { fill: none; stroke: none; }
.n:focus-visible rect.ring { stroke: var(--accent); stroke-width: 2; }
.n text.t { fill: var(--text); font-weight: 650; font-size: 14px; }
.n.orch text.t { fill: var(--accent); }
.n text.s { fill: var(--muted); font-size: 11.5px; }
.n.s-error text.s { fill: var(--bad); }
.n circle.dot-s { fill: var(--faint); }
.n.s-active circle.dot-s { fill: var(--ok); animation: pulse 1.2s ease-in-out infinite; }
.n.s-recent circle.dot-s { fill: var(--warn); } .n.s-error circle.dot-s { fill: var(--bad); } .n.s-healthy circle.dot-s { fill: var(--ok); opacity: .5; }
@keyframes pulse { 50% { opacity: .25; } }
.e { fill: none; stroke: var(--line-strong); stroke-width: 1.5; }
.e.s-active { stroke: var(--ok); stroke-width: 2.5; stroke-dasharray: 7 6; animation: flow .7s linear infinite; }
.e.s-recent { stroke: var(--warn); stroke-width: 2; } .e.s-error { stroke: var(--bad); stroke-width: 2; }
.e.s-healthy { stroke: var(--ok); stroke-opacity: .4; } .e.s-idle { stroke-dasharray: 2 5; }
@keyframes flow { to { stroke-dashoffset: -13; } }
.fb { fill: none; stroke: var(--fb); stroke-width: 2; stroke-dasharray: 6 4; }
.fb-hit { fill: none; stroke: transparent; stroke-width: 12; }
.arr { fill: var(--fb); }
.m rect { fill: var(--surface-2); stroke: var(--line); }
.m text { fill: var(--muted); font-family: var(--mono); font-size: 11px; }
.m.on rect { fill: var(--ok-soft); stroke: var(--ok); } .m.on text { fill: var(--ok); }
.m.bad rect { fill: var(--bad-soft); stroke: var(--bad); } .m.bad text { fill: var(--bad); }
.stem { stroke: var(--line-strong); stroke-width: 1.5; }
.side-body { padding: 12px 14px 14px; display: flex; flex-direction: column; gap: 8px; font-size: 13px; }
.side-body h3 { font-size: 12.5px; color: var(--muted); font-weight: 600; margin: 6px 0 0; }
.kv { display: grid; grid-template-columns: 82px minmax(0, 1fr); gap: 8px; overflow-wrap: anywhere; }
.calls { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.calls li { display: flex; align-items: center; gap: 6px; min-width: 0; }
.calls .lbl { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

footer.foot { margin-top: 28px; display: flex; gap: 6px 18px; flex-wrap: wrap; color: var(--faint); font-size: 12px; }
footer.foot code { color: var(--muted); overflow-wrap: anywhere; }

/* toast */
#toast { position: fixed; left: 50%; bottom: 20px; transform: translate(-50%, 16px); opacity: 0; pointer-events: none; z-index: var(--z-toast);
  background: var(--text); color: var(--bg); padding: 8px 16px; border-radius: 999px; font-size: 13px; font-weight: 500; box-shadow: var(--shadow-lg);
  transition: opacity .2s, transform .2s cubic-bezier(.22, 1, .36, 1); max-width: calc(100vw - 32px); }
#toast.show { opacity: 1; transform: translate(-50%, 0); }
#toast.bad { background: var(--bad); color: #fff; }

@media (max-width: 760px) {
  .top .tabs { order: 3; width: 100%; margin-right: 0; overflow-x: auto; }
  .top .tabs button { flex: 1 0 auto; justify-content: center; padding: 5px 9px; }
  .agent-row { grid-template-columns: 10px 1fr auto; }
  .agent-row .path { grid-column: 2 / -1; grid-row: 2; }
  .agent-row .efforts { display: none; }
  .agent-extra { padding-left: 14px; }
  .tier-row { grid-template-columns: 22px 1fr 1fr; }
  .tier-row > :nth-child(1) { grid-area: 1 / 1; }
  .tier-row > :nth-child(2) { grid-area: 1 / 2; }
  .tier-row > :nth-child(4) { grid-area: 1 / 3; }
  .tier-row > :nth-child(3) { grid-area: 2 / 2 / 3 / 3; }
  .tier-row > :nth-child(5) { grid-area: 2 / 3; justify-self: end; }
  .tier-row > :nth-child(6) { grid-area: 3 / 2 / 4 / 4; }
  .add-body { grid-template-columns: 1fr; }
  .map-wrap.has-side { grid-template-columns: 1fr; }
  .room-grid { grid-template-columns: 1fr; }
  .two { grid-template-columns: 1fr; }
}
@media (prefers-reduced-motion: reduce) { *, *::before { transition: none !important; animation: none !important; } }
</style>
</head>
<body>
<main>
  <header class="top">
    <h1><span class="logo" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none"><rect x="2" y="2" width="6" height="6" rx="1.5" fill="currentColor"/><g stroke="currentColor" stroke-width="1.5"><rect x="16.75" y="2.75" width="4.5" height="4.5" rx="1"/><rect x="2.75" y="16.75" width="4.5" height="4.5" rx="1"/><rect x="16.75" y="16.75" width="4.5" height="4.5" rx="1"/></g><path d="M9.5 5h5M5 9.5v5" stroke="var(--logo)" stroke-width="1.8" stroke-dasharray="2 1"/><path d="m9.1 9.1 5.8 5.8" stroke="var(--logo)" stroke-width="1.8" stroke-dasharray="2.2 0.8"/></svg></span>Agent Panel</h1>
    <nav class="seg tabs" role="tablist" aria-label="Mục">
      <button role="tab" data-tab="map" aria-selected="true">Sơ đồ <span class="count" id="count-map"></span></button>
      <button role="tab" data-tab="run" aria-selected="false">Đang chạy <span class="count" id="count-run"></span></button>
      <button role="tab" data-tab="room" aria-selected="false">Phòng <span class="count" id="count-room"></span></button>
      <button role="tab" data-tab="agents" aria-selected="false">Agents <span class="count" id="count-agents"></span></button>
      <button role="tab" data-tab="tiers" aria-selected="false">Ưu tiên <span class="count" id="count-tiers"></span></button>
      <button role="tab" data-tab="log" aria-selected="false">Log <span class="count" id="count-log"></span></button>
    </nav>
    <div class="seg theme" role="radiogroup" aria-label="Giao diện">
      <button role="radio" data-theme-set="auto" aria-checked="true" title="Theo hệ thống" aria-label="Theo hệ thống"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg></button>
      <button role="radio" data-theme-set="light" aria-checked="false" title="Sáng" aria-label="Sáng"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg></button>
      <button role="radio" data-theme-set="dark" aria-checked="false" title="Tối" aria-label="Tối"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg></button>
    </div>
    <div class="seg lang" role="radiogroup" aria-label="Ngôn ngữ">
      <button role="radio" data-lang-set="vi" aria-checked="false" lang="vi">VI</button>
      <button role="radio" data-lang-set="en" aria-checked="false" lang="en">EN</button>
    </div>
  </header>

  <section id="map" class="stack" role="tabpanel"></section>
  <section id="run" class="stack" role="tabpanel" hidden></section>
  <section id="room" class="stack" role="tabpanel" hidden></section>
  <section id="agents" class="stack" role="tabpanel" hidden></section>
  <section id="tiers" class="stack" role="tabpanel" hidden></section>
  <section id="log" class="stack" role="tabpanel" hidden></section>
  <footer class="foot" id="paths"></footer>
</main>
<div id="toast" role="status" aria-live="polite"></div>
<script>
/* language: UI strings are written in Vietnamese and wrapped in T(); EN maps each one (a missing key shows the Vietnamese) */
let LANG = "vi";
try { LANG = localStorage.getItem("panel-lang") || (navigator.language.startsWith("vi") ? "vi" : "en"); } catch (e) {}
const EN = {
  "Mục": "Sections", "Sơ đồ": "Map", "Ưu tiên": "Priority", "Giao diện": "Theme", "Theo hệ thống": "System", "Sáng": "Light", "Tối": "Dark",
  "Ngôn ngữ": "Language",
  " giây": " s", " phút": " min", " giờ": " h", " ngày ": " d ", "Cấu hình ": "Config ", "Đang tải…": "Loading…",
  "Chưa có hoạt động.": "No activity yet.", "Đã chép lệnh, dán vào terminal: ": "Command copied, paste it in a terminal: ",
  "Hoạt động": "Activity", "chỉ xem, cập nhật mỗi 2 giây": "view only, updates every 2 s",
  "Không có worker nào đang chạy": "No worker is running",
  "Mỗi lần gọi delegate.py hiện ở đây đến khi xong; kết quả sang tab Log.": "Each delegate.py call shows here until it ends; the result goes to the Log tab.",
  "Đang chạy": "Running", "Việc": "Task", "Đã chạy": "Elapsed", "lần ": "try ", "mặc định": "default", "review của ": "review of ",
  "chỉ đọc": "read only", "ghi file": "writes files", "tiếp phiên": "resumed", "Ẩn": "Hide", "Xem": "View",
  "vừa xong": "just now", " phút trước": " min ago", " giờ trước": " h ago",
  "Vừa xong": "Just done", "Lỗi": "Error", "Sẵn sàng": "Ready", "Không có": "Missing",
  "lỗi liên tiếp": "repeated errors", "nguội": "cooling", ", còn ": ", ", "chưa đăng nhập": "not logged in", "đang chạy": "running",
  "sẵn sàng (probe lỗi)": "ready (probe error)", "sẵn sàng": "ready", "sẵn sàng · login chưa rõ": "ready · login unknown",
  "không có trên máy": "not on this machine", "xong ": "done ",
  "Sơ đồ: các agent được gọi": "Map: the agents that are called", "Hiện model": "Show models", "Hiện": "Show", "Tự động": "Auto",
  "Chỉ model của agent đang chạy hoặc đang chọn": "Only the models of running or selected agents",
  "Phóng to": "Zoom in", "Thu nhỏ": "Zoom out", "Vừa khung": "Fit", "Sơ đồ worker": "Worker map", "Lỗi / nguội": "Error / cooling",
  "Chuyển agent": "Agent switch", " đang chạy · ": " running · ", " lỗi": " errors", " · đang chạy": " · running",
  " · nguội tới ": " · cooling until ", " lần trong 24 giờ)": " times in 24 h)", " đang chạy": " running", " lần · ": " calls · ",
  "đã đăng nhập": "logged in", "không kiểm được (CLI không có lệnh)": "cannot check (the CLI has no command)", "Đóng": "Close",
  "Lỗi liên tiếp": "Repeated errors", "Hết quota hoặc lỗi login": "Out of quota or login error", ". Nguội tới ": ". Cooling until ",
  "Chưa đăng nhập. Chạy ": "Not logged in. Run ", " trong terminal rồi bấm Rà lại ở tab Agents.": " in a terminal, then press Rescan in the Agents tab.",
  "Trạng thái": "Status", "Đăng nhập": "Login", "Hôm nay": "Today", "7 ngày": "7 days", "5 lần gọi gần nhất": "Last 5 calls",
  "Chưa gọi lần nào.": "No calls yet.", "Có thể tiếp tục": "Can resume", "Chép lệnh": "Copy command", "Thứ tự ưu tiên": "Priority order",
  "tự thêm": "custom", "Xoá agent ": "Delete agent ", "Đã xoá ": "Deleted ", "Xoá": "Delete",
  "Tool MCP agent được gọi không cần hỏi": "MCP tools the agent may call without asking", " tool tự duyệt": " auto-approved tools",
  "Mỗi dòng một tool dạng server/tool (vd context7/resolve-library-id). Chỉ nên thêm tool chỉ đọc.": "One server/tool per line (e.g. context7/resolve-library-id). Add read-only tools only.",
  "Đã lưu quyền cho ": "Saved permissions for ", "Lưu": "Save", "Không rà được effort, dùng mặc định": "No effort list found, using defaults",
  "Thêm agent": "Add agent", "Tên ": "Name ", "Chữ thường, số, - hoặc _": "Lowercase letters, digits, - or _", "Lệnh chạy ": "Run command ",
  "Tuỳ chọn": "Optional", "Chỉ đọc": "Read only", "Cho phép ghi": "Allow writes", "Lệnh liệt kê model": "List models command",
  "Mỗi dòng một tham số. Kit không kiểm chứng được chế độ chỉ đọc của agent tự thêm.": "One argument per line. The kit cannot verify the read-only mode of a custom agent.",
  "Thêm agent khác": "Add another agent", "Rà PATH và danh sách model. Không gọi AI.": "Scan PATH and model lists. No AI call.",
  "Đã rà lại.": "Rescanned.", "Rà lại": "Rescan", " agent trên máy": " agents on this machine", "model mặc định": "default model",
  " (không có)": " (missing)", "effort mặc định": "default effort", "Lên": "Up", "Xuống": "Down", "Bỏ dòng": "Remove row",
  "Không có trên máy, auto sẽ bỏ qua.": "Not on this machine, auto skips it.", "chưa role nào dùng": "no role uses it yet", "Thêm": "Add",
  "Trống: auto sẽ báo lỗi với tier này.": "Empty: auto fails for this tier.",
  "auto thử từ trên xuống, gặp lỗi quota hoặc login thì sang dòng kế.": "auto tries from the top and moves to the next row on a quota or login error.",
  "Bỏ danh sách đã sửa, dùng thứ tự rà được": "Drop your edits and use the scanned order",
  "Bỏ danh sách đã sửa và về mặc định?": "Drop your edits and go back to the defaults?", "Đã về mặc định.": "Back to defaults.",
  "Về mặc định": "Reset to defaults", "Chưa lưu": "Unsaved", "Huỷ": "Cancel", "Đã lưu.": "Saved.",
  "Chưa có lần gọi nào": "No calls yet", "delegate.py ghi mỗi lần gọi vào ": "delegate.py logs each call to ",
  "lần gọi": "calls", "lỗi": "errors", "tổng, ": "total, ", " giây/lần": " s/call", "Lần": "Calls", "Giây TB": "Avg s",
  "chờ duyệt / hỏi lại": "waiting for approval / answer", "Agent đã hết nguội: chép lệnh Mở phiên để làm tiếp": "The agent has cooled down: copy the Open session command to go on",
  "có thể tiếp tục": "can resume",
  "Chép lệnh mở lại phiên này trong CLI gốc. Mở lại là tiếp tục cuộc trò chuyện: gõ gì worker sẽ làm tiếp.": "Copy the command that reopens this session in its own CLI. Reopening continues the conversation: whatever you type, the worker acts on.",
  "Mở phiên": "Open session", "Lọc theo việc ": "Filter by task ", "Tất cả": "All", "Phiên ": "Session ", "(không role)": "(no role)",
  "Phòng": "Room", "Phòng ": "Room ", "đang mở": "open", "đang đóng": "closing", "đã đóng": "closed", "tạm dừng": "paused",
  "Chưa có phòng nào": "No room yet", "Mở trong Claude Code: ": "Open one in Claude Code: ", " hoặc trong terminal: ": " or in a terminal: ",
  "Dừng phòng": "Stop the room", "Đóng các cửa sổ agent của phòng này?": "Close the agent windows of this room?", "Đã dừng phòng.": "Room stopped.",
  "Tin nhắn": "Messages", " tin": " messages", "Chưa có tin nào.": "No messages yet.", "tự chuyển": "auto-forwarded", "chưa đọc": "unread",
  "Gửi tới": "Send to", "Nhắn cho agent": "Message to the agent", "Gửi": "Send", "Đã xếp hàng, agent nhận khi rảnh.": "Queued, the agent gets it when idle.",
  "Agent trong phòng": "Members", "trưởng phòng": "lead", "được ghi": "may write",
  "đang mở CLI": "starting", "đang làm": "working", "rảnh": "idle", "chờ bạn duyệt": "waits for you", "đã thoát": "left", "model chưa rõ": "model not known yet",
  " tin đang chờ": " waiting messages", "Bộ nhớ chung": "Shared memory", "Trống.": "Empty.", "Căn cứ: ": "Basis: ", "Xoá mục nhớ này?": "Delete this entry?",
  " đang hỏi quyền: trả lời trong cửa sổ của nó.": " asks for a permission: answer in its window.",
  " không nhận tin mới: xem cửa sổ của nó (ô nhập phải trống).": " does not take new messages: look at its window (the input box must be empty).",
  "Đã hết số tin cho phép.": "The message limit is reached.", "Cho tiếp": "Allow more",
  "Mọi agent đều rảnh nhưng chưa ai báo kết quả: nhắn trưởng phòng hoặc dừng phòng.": "Every agent is idle and nobody reported the result: write to the lead, or stop the room.",
  "Hub đã tắt. Dừng phòng để dọn dẹp.": "The hub is not running. Stop the room to clean up.",
  " gửi tin cho bạn.": " wrote to you.", "Đã xem": "Seen",
  "Gần nhất": "Recent", " lần": " calls", "Lúc": "Time", "Giây": "Seconds", "Theo agent / model": "By agent / model", "Theo role": "By role",
};
const T = s => (LANG === "en" && EN[s]) || s;
document.documentElement.lang = LANG;
let S = null, draft = null, dirty = false;
const openModels = new Set(), openAllow = new Set();
const $ = id => document.getElementById(id);
const SVG = {
  up: '<path d="M12 19V5M5 12l7-7 7 7"/>', down: '<path d="M12 5v14M19 12l-7 7-7-7"/>', x: '<path d="M18 6 6 18M6 6l12 12"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-2.6-6.4M21 4v5h-5"/>', plus: '<path d="M12 5v14M5 12h14"/>',
  chev: '<path d="m6 9 6 6 6-6"/>', minus: '<path d="M5 12h14"/>', fit: '<path d="M4 9V5h4M20 9V5h-4M4 15v4h4M20 15v4h-4"/>', undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>',
};
function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("fill", "none"); s.setAttribute("stroke", "currentColor");
  s.setAttribute("stroke-width", "2"); s.setAttribute("stroke-linecap", "round"); s.setAttribute("stroke-linejoin", "round");
  s.setAttribute("aria-hidden", "true"); s.innerHTML = SVG[name];  // static markup from SVG above, never from data
  return s;
}
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}
let toastTimer;
function say(text, bad) {
  const t = $("toast"); t.textContent = text; t.className = "show" + (bad ? " bad" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.className = bad ? "bad" : ""; }, bad ? 6000 : 2400);
}
async function api(path, body) {
  const url = path.includes("?") ? path + "&" + location.search.slice(1) : path + location.search;
  const r = await fetch(url, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}
async function busy(btn, fn) {
  btn.disabled = true; btn.setAttribute("aria-busy", "true");
  try { await fn(); } catch (x) { say(x.message, true); }
  btn.disabled = false; btn.removeAttribute("aria-busy");
}
const LOCALE = LANG === "en" ? "en-US" : "vi-VN";
const fmt = n => Math.round(n).toLocaleString(LOCALE);
const short = n => n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(Math.round(n));
const dur = s => s < 60 ? fmt(s) + T(" giây") : s < 3600 ? (s / 60).toFixed(1) + T(" phút") : (s / 3600).toFixed(1) + T(" giờ");
function agentsKnown() { return [...new Set([...S.here, ...S.builtin, ...Object.keys(S.custom)])]; }
function effortsFor(a) { return (S.detected[a] && S.detected[a].efforts) || S.efforts; }
function saved() { return JSON.parse(JSON.stringify(S.tiers || S.defaults)); }
function load(st, keepDraft) {
  S = st;
  if (!keepDraft || !dirty) { draft = saved(); dirty = false; }
  render();
}
function markDirty() { dirty = true; renderTiers(); }
function showSaveBar() { const b = $("savebar"); if (b) b.hidden = !dirty; }

/* theme */
function setTheme(t) {
  if (t === "auto") delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
  document.querySelectorAll("[data-theme-set]").forEach(b => b.setAttribute("aria-checked", String(b.dataset.themeSet === t)));
  try { localStorage.setItem("panel-theme", t); } catch (e) {}
}
document.querySelectorAll("[data-theme-set]").forEach(b => b.addEventListener("click", () => setTheme(b.dataset.themeSet)));
setTheme(document.documentElement.dataset.theme || "auto");

/* language: the header is static HTML, translated once here; switching reloads (beforeunload still guards unsaved tiers) */
const hdr = document.querySelector(".top"), walk = document.createTreeWalker(hdr, NodeFilter.SHOW_TEXT);
for (let n; (n = walk.nextNode());) if (n.data.trim()) n.data = n.data.replace(n.data.trim(), T(n.data.trim()));
hdr.querySelectorAll("[title], [aria-label]").forEach(x => { for (const k of ["title", "aria-label"]) if (x.hasAttribute(k)) x.setAttribute(k, T(x.getAttribute(k))); });
document.querySelectorAll("[data-lang-set]").forEach(b => {
  b.setAttribute("aria-checked", String(b.dataset.langSet === LANG));
  b.addEventListener("click", () => { if (b.dataset.langSet === LANG) return; try { localStorage.setItem("panel-lang", b.dataset.langSet); } catch (e) {} location.reload(); });
});

const failedRun = r => r.exit_code && r.exit_code !== 4;  // 4 = waiting for an approval or an answer, not a failure
function render() {
  $("paths").replaceChildren(
    el("span", { title: S.config_path }, T("Cấu hình "), el("code", {}, S.config_path)),
    el("span", { title: S.log_path }, "Log ", el("code", {}, S.log_path)),
    S.update ? el("strong", { style: "color:var(--warn)" }, S.update) : "");
  const found = Object.keys(S.detected).length, errs = S.log.filter(failedRun).length;
  $("count-agents").textContent = found + "/" + agentsKnown().length;
  $("count-log").textContent = S.log.length || "";
  $("count-log").className = "count" + (errs ? " bad" : "");
  renderAgents(); renderTiers(); renderLog(); renderRun(); renderMap();
}

/* running: polled every 2s, only this list (re-rendering other tabs would reset open forms) */
/* activity of one worker (running: polled; finished: kept transcript) */
const ICON = { tool: "›", ok: "✓", fail: "✗", err: "!", say: "“", think: "…", done: "■", start: "▶" };
function actBox(id) { return el("div", { class: "act", id, role: "log", "aria-live": "polite" }, el("p", { class: "faint" }, T("Đang tải…"))); }
async function loadAct(id, q) {
  const box = $(id);
  if (!box) return;
  let lines;
  try { lines = await api("/api/activity?" + q); } catch (x) { return; }
  const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
  box.replaceChildren(...(lines.length ? lines.map(l => el("div", { class: "act-row k-" + l.kind },
    el("span", { class: "when" }, l.ts), el("span", { class: "k", "aria-hidden": "true" }, ICON[l.kind] || "·"), el("span", {}, l.text)))
    : [el("p", { class: "faint" }, T("Chưa có hoạt động."))]));
  if (atBottom) box.scrollTop = box.scrollHeight;
}
let openRun = null, logView = null;
function copyResume(r) {
  const cmd = 'cd "' + r.cwd + '"; ' + r.resume;
  navigator.clipboard.writeText(cmd).then(() => say(T("Đã chép lệnh, dán vào terminal: ") + r.resume), () => say(cmd, true));
}

function renderRun() {
  const R = S.running;
  if (openRun && !R.some(r => r.pid === openRun)) openRun = null;
  $("count-run").textContent = R.length || "";
  $("count-run").className = "count" + (R.length ? " live" : "");
  // the table re-renders every poll; the activity card stays in place so its scroll position survives
  if (!$("run-table")) $("run").replaceChildren(el("div", { id: "run-table", class: "stack" }), el("div", { id: "run-act" }));
  const act = $("run-act");
  act.hidden = !openRun;
  if (openRun && !act.firstChild) act.append(el("div", { class: "card" }, el("div", { class: "card-head" }, el("h2", {}, T("Hoạt động")),
    el("span", { class: "faint" }, T("chỉ xem, cập nhật mỗi 2 giây"))), actBox("act-run")));
  if (!R.length) {
    $("run-table").replaceChildren(el("div", { class: "card empty" }, el("h2", {}, T("Không có worker nào đang chạy")),
      el("p", { class: "sub", style: "margin-top:4px" }, T("Mỗi lần gọi delegate.py hiện ở đây đến khi xong; kết quả sang tab Log."))));
    return;
  }
  const now = Date.now() / 1000;
  $("run-table").replaceChildren(el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h2", {}, T("Đang chạy")), el("span", { class: "faint" }, R.length + " worker")),
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, ["Agent", "Model", "Role", T("Việc"), T("Đã chạy"), ""]
        .map((h, i) => el("th", { class: i === 4 ? "num" : null }, h)))),
      el("tbody", {}, R.map(r => el("tr", {},
        el("td", {}, el("strong", {}, r.agent), r.attempt > 1 ? el("span", { class: "chip warn", style: "margin-left:6px" }, T("lần ") + r.attempt) : null),
        el("td", { class: r.model ? "mono" : "faint" }, r.model || T("mặc định")),
        el("td", { class: r.role ? "" : "faint" }, r.role || "–"),
        el("td", { title: r.task }, r.label ? el("strong", {}, r.label) : null, r.label ? el("br") : null,
          r.review_of ? el("span", { class: "chip accent", style: "margin-right:6px" }, T("review của ") + r.review_of) : null, r.task),
        el("td", { class: "num" }, dur(now - r.started)),
        el("td", { class: "chips" }, r.write ? el("span", { class: "chip bad" }, T("ghi file")) : el("span", { class: "chip" }, T("chỉ đọc")),
          r.session ? el("span", { class: "chip", title: r.session }, T("tiếp phiên")) : null,
          el("button", { class: "btn quiet", "aria-expanded": String(openRun === r.pid),
            onclick: () => { openRun = openRun === r.pid ? null : r.pid; $("run-act").replaceChildren(); renderRun(); } }, openRun === r.pid ? T("Ẩn") : T("Xem"))))))))));
  if (openRun) loadAct("act-run", "pid=" + openRun);
}
async function poll() {
  if (document.hidden || !S) return;
  try {
    const R = await api("/api/running"), before = S.running.map(r => r.pid);
    S.running = R; renderRun();  // also refreshes the open activity box
    // a worker finished: its line is now in the log
    if (before.some(p => !R.some(r => r.pid === p))) {
      const st = await api("/api/state");
      for (const k of ["log", "cooling", "usage", "resumable", "health"]) S[k] = st[k];
      $("count-log").textContent = S.log.length || ""; renderLog();
    }
    renderMap();
  } catch (x) {}
}
setInterval(poll, 2000);

/* map: the orchestrator -> agents -> models as inline SVG. Node state precedence error > active > recent > healthy > idle
   (as OmniRoute's edgeStyles). Rebuilt only when its data changes; countdowns tick in place. View only. */
const NS = "http://www.w3.org/2000/svg";
function sv(tag, attrs, ...kids) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}
const NW = 184, NH = 60, GAP = 36, ROW = 200, CHIP = 24;
let mapCanvas = null, mapSig = "", mapSel = null, mapDragged = false;
let modelsMode = "auto";
try { modelsMode = localStorage.getItem("panel-models") || "auto"; } catch (e) {}
const epoch = ts => ts ? new Date(ts).getTime() / 1000 : null;  // log ts is local time without a zone
const clock = s => { s = Math.max(0, Math.round(s));
  if (s >= 86400) return Math.floor(s / 86400) + T(" ngày ") + Math.floor(s % 86400 / 3600) + T(" giờ");
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); };
const hhmm = t => new Date(t * 1000).toLocaleString(LOCALE, { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit" });
const ago = s => s < 60 ? T("vừa xong") : s < 3600 ? Math.floor(s / 60) + T(" phút trước") : Math.floor(s / 3600) + T(" giờ trước");
const cut = (t, n) => t.length > n ? t.slice(0, n - 1) + "…" : t;
const STATE_LABEL = { active: T("Đang chạy"), recent: T("Vừa xong"), error: T("Lỗi"), healthy: T("Sẵn sàng"), idle: T("Không có") };
const STATE_CHIP = { active: "ok", recent: "warn", error: "bad", healthy: "", idle: "" };
function coolOf(a) {  // the cooldown of this agent's models that ends last
  let best = null;
  for (const [k, c] of Object.entries(S.cooling || {})) {
    const [ag, m] = k.split("|");
    if (ag === a && c.until > Date.now() / 1000 && (!best || c.until > best.until)) best = { ...c, model: m || null };
  }
  return best;
}
function agentState(a) {
  const now = Date.now() / 1000, d = S.detected[a], run = S.running.filter(r => r.agent === a), cool = coolOf(a);
  if (cool) return { s: "error", text: (cool.reason === "lỗi liên tiếp" ? T("lỗi liên tiếp") : T("nguội")) + T(", còn "), until: cool.until, cool };
  if (d && d.auth === "missing") return { s: "error", text: T("chưa đăng nhập") };
  if (run.length) return { s: "active", text: T("đang chạy") + (run.length > 1 ? " ×" + run.length : "") + (run[0].label ? " · " + run[0].label : "") };
  const last = S.log.filter(r => r.agent === a && r.exit_code === 0).pop(), t = last && epoch(last.ts);
  if (t && now - t < 1800) return { s: "recent", text: T("xong ") + ago(now - t) };
  if (d || S.here.includes(a)) return { s: "healthy", text: !d ? T("sẵn sàng · login chưa rõ") : d.error ? T("sẵn sàng (probe lỗi)") : d.auth === "ok" ? T("sẵn sàng") : T("sẵn sàng · login chưa rõ") };
  return { s: "idle", text: T("không có trên máy") };
}
function modelsOf(a) {
  const set = new Set();
  for (const r of S.running) if (r.agent === a) set.add(r.model || T("mặc định"));
  for (const rows of Object.values(S.tiers || S.defaults)) for (const [ag, m] of rows) if (ag === a) set.add(m || T("mặc định"));
  return [...set];
}
function fallbacks() {  // agent a failed, agent b took over: from failed[] of the last 24 h
  const now = Date.now() / 1000, out = {};
  for (const r of S.log) {
    const t = epoch(r.ts);
    if (!r.failed || !t || now - t > 86400) continue;
    const chain = [...r.failed, { agent: r.agent }];
    for (let i = 0; i + 1 < chain.length; i++) {
      const a = chain[i].agent, b = chain[i + 1].agent;
      if (a === b) continue;
      const x = (out[a + ">" + b] = out[a + ">" + b] || { a, b, tips: [] });
      x.tips.push((r.ts || "").slice(11, 16) + " " + a + " → " + b + ": " + (chain[i].kind ? chain[i].kind + ", " : "") + (chain[i].error || "").slice(0, 90));
    }
  }
  return Object.values(out);
}
function canvas(svg, ...over) {  // an SVG that can be dragged and zoomed; size(w, h) after each drawing
  let view = null, box = null, moved = false;
  const applyView = () => svg.setAttribute("viewBox", [view.x, view.y, view.w, view.h].join(" "));
  const fitView = () => { if (box) { view = { x: -40, y: -30, w: box.w + 80, h: box.h + 60 }; moved = false; applyView(); } };
  const zoom = f => {
    if (!view) return;
    view = { w: view.w * f, h: view.h * f, x: view.x + view.w * (1 - f) / 2, y: view.y + view.h * (1 - f) / 2 }; moved = true; applyView();
  };
  const topo = el("div", { class: "topo" }, svg, ...over,
    el("div", { class: "topo-tools" },
      el("button", { class: "icon-btn", "aria-label": T("Phóng to"), title: T("Phóng to"), onclick: () => zoom(0.8) }, icon("plus")),
      el("button", { class: "icon-btn", "aria-label": T("Thu nhỏ"), title: T("Thu nhỏ"), onclick: () => zoom(1.25) }, icon("minus")),
      el("button", { class: "icon-btn", "aria-label": T("Vừa khung"), title: T("Vừa khung"), onclick: fitView }, icon("fit"))));
  // drag to pan; a drag that started on a node does not also select it
  let drag = null;
  topo.addEventListener("pointerdown", e => {
    if (e.button !== 0 || e.target.closest("button") || !view) return;
    drag = { x: e.clientX, y: e.clientY, v: { ...view }, moved: false };
  });
  topo.addEventListener("pointermove", e => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    if (!drag.moved) { drag.moved = true; topo.setPointerCapture(e.pointerId); topo.classList.add("dragging"); }
    const k = Math.max(drag.v.w / topo.clientWidth, drag.v.h / topo.clientHeight);
    view = { ...drag.v, x: drag.v.x - dx * k, y: drag.v.y - dy * k }; moved = true; applyView();
  });
  const end = () => {
    if (drag && drag.moved) { mapDragged = true; setTimeout(() => { mapDragged = false; }, 0); }
    drag = null; topo.classList.remove("dragging");
  };
  topo.addEventListener("pointerup", end); topo.addEventListener("pointercancel", end);
  new ResizeObserver(() => { if (!moved) fitView(); }).observe(topo);
  return { topo, size(w, h) {
    const grew = !box || box.w !== w || box.h !== h;
    box = { w, h };
    if (!view || (grew && !moved)) fitView();
  } };
}
/* the pieces both maps draw: the orchestrator on top, one row of agents at y = row, small labels under an agent */
const mapX = i => i * (NW + GAP), mapW = n => Math.max(1, n) * (NW + GAP) - GAP;
const mapEdge = (W, x, row, s) => sv("path", { class: "e s-" + s,
  d: `M${W / 2} ${NH} C${W / 2} ${(NH + row) / 2} ${x + NW / 2} ${(NH + row) / 2} ${x + NW / 2} ${row}` });
const mapOrch = (W, name, running) => sv("g", { class: "n orch" },
  sv("rect", { class: "box", x: (W - NW) / 2, y: 0, width: NW, height: NH, rx: 12 }),
  sv("text", { class: "t", x: (W - NW) / 2 + 16, y: 25 }, cut(name || "orchestrator", 18)),
  sv("text", { class: "s", x: (W - NW) / 2 + 16, y: 44 }, (name ? "orchestrator · " : "") + running + T(" đang chạy")));
const mapNode = (x, row, s, name, title, attrs, ...sub) => sv("g", { class: "n s-" + s, ...attrs }, sv("title", {}, title),
  sv("rect", { class: "ring", x: x - 4, y: row - 4, width: NW + 8, height: NH + 8, rx: 15 }),
  sv("rect", { class: "box", x, y: row, width: NW, height: NH, rx: 12 }),
  sv("text", { class: "t", x: x + 16, y: row + 25 }, cut(name, 18)),
  sv("circle", { class: "dot-s", cx: x + NW - 18, cy: row + 20, r: 5 }), sv("text", { class: "s", x: x + 16, y: row + 44 }, ...sub));
function mapLabels(x, row, list) {  // [text, class, tooltip]
  return list.length ? [sv("line", { class: "stem", x1: x + NW / 2, y1: row + NH, x2: x + NW / 2, y2: row + NH + 14 }),
    ...list.map(([text, cls, tip], j) => sv("g", { class: "m " + cls }, sv("title", {}, tip),
      sv("rect", { x: x + 14, y: row + NH + 14 + j * CHIP, width: NW - 28, height: 20, rx: 10 }),
      sv("text", { x: x + NW / 2, y: row + NH + 28 + j * CHIP, "text-anchor": "middle" }, text)))] : [];
}
const mapBottom = (row, labels) => row + NH + (labels ? 14 + (labels - 1) * CHIP + 20 : 0);
function selectAgent(a) { if (mapDragged) return; mapSel = mapSel === a ? null : a; mapSig = ""; renderMap(); }
function mapShell() {
  const svg = sv("svg", { id: "topo-svg", role: "group", "aria-label": T("Sơ đồ: các agent được gọi") });
  mapCanvas = canvas(svg,
    el("div", { class: "seg topo-models", role: "radiogroup", "aria-label": T("Hiện model") }, el("span", { class: "lbl" }, "Model"),
      [["on", T("Hiện")], ["auto", T("Tự động")], ["off", T("Ẩn")]].map(([m, t]) => el("button", { role: "radio", "aria-checked": String(modelsMode === m),
        title: m === "auto" ? T("Chỉ model của agent đang chạy hoặc đang chọn") : null,
        onclick: e => { modelsMode = m; try { localStorage.setItem("panel-models", m); } catch (x) {}
          e.currentTarget.parentNode.querySelectorAll("[role=radio]").forEach(b => b.setAttribute("aria-checked", String(b === e.currentTarget)));
          mapSig = ""; renderMap(); } }, t))));
  $("map").replaceChildren(el("div", { class: "map-wrap", id: "map-wrap" },
    el("div", { class: "card" },
      el("div", { class: "card-head" },
        el("div", { class: "grow" }, el("h2", {}, T("Sơ đồ worker")), el("p", { class: "sub", id: "map-sum" })),
        el("div", { class: "legend" }, [["active", T("Đang chạy")], ["recent", T("Vừa xong")], ["error", T("Lỗi / nguội")], ["fb", T("Chuyển agent")]]
          .map(([k, t]) => el("span", {}, el("i", { class: "l-" + k, "aria-hidden": "true" }), t)))),
      mapCanvas.topo),
    el("div", { id: "map-side", hidden: true })));
}
function tick() {  // countdowns, every poll, without rebuilding the map
  const now = Date.now() / 1000;
  document.querySelectorAll("#map [data-until]").forEach(x => { x.textContent = clock(+x.dataset.until - now); });
}
function renderMap() {
  if (!S || $("map").hidden) return;
  if (!mapCanvas) { mapShell(); mapSig = ""; }
  const agents = [...new Set([...S.here, ...S.running.map(r => r.agent)])], states = Object.fromEntries(agents.map(a => [a, agentState(a)]));
  const fb = fallbacks();
  const nErr = agents.filter(a => states[a].s === "error").length;
  $("count-map").textContent = nErr || ""; $("count-map").className = "count" + (nErr ? " bad" : "");
  const sig = JSON.stringify([states, fb.map(x => x.a + x.b + x.tips.length), modelsMode, mapSel, S.orchestrator, S.running.map(r => r.agent + r.model), S.usage, S.resumable]);
  if (sig === mapSig) return tick();
  mapSig = sig;
  $("map-sum").textContent = S.running.length + T(" đang chạy · ") + nErr + T(" lỗi");
  const W = mapW(agents.length), x0 = a => mapX(agents.indexOf(a));
  const show = a => modelsMode === "on" || (modelsMode === "auto" && (states[a].s === "active" || a === mapSel));
  const edges = [], nodes = [], chips = [], arcs = [];
  let bottom = ROW + NH;
  for (const a of agents) {
    const x = x0(a), st = states[a];
    edges.push(mapEdge(W, x, ROW, st.s));
    nodes.push(mapNode(x, ROW, st.s, a, a + " · " + STATE_LABEL[st.s], { class: "n s-" + st.s + (a === mapSel ? " sel" : ""), tabindex: 0, role: "button",
      "data-agent": a, "aria-label": a + ": " + STATE_LABEL[st.s] + ", " + st.text + (st.until ? clock(st.until - Date.now() / 1000) : ""),
      "aria-pressed": String(a === mapSel),
      onclick: () => selectAgent(a), onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectAgent(a); } } },
      cut(st.text, st.until ? 18 : 26), st.until ? sv("tspan", { "data-until": st.until }, clock(st.until - Date.now() / 1000)) : null));
    if (!show(a)) continue;
    const ms = modelsOf(a), runM = S.running.filter(r => r.agent === a).map(r => r.model || T("mặc định"));
    const list = ms.length > 6 ? [...ms.slice(0, 5), "+" + (ms.length - 5) + " model"] : ms;
    chips.push(...mapLabels(x, ROW, list.map(m => {
      const cool = (S.cooling || {})[a + "|" + (m === T("mặc định") ? "" : m)], on = runM.includes(m), bad = cool && cool.until > Date.now() / 1000;
      return [(on ? "▶ " : bad ? "✗ " : "") + cut(m, 22), on ? "on" : bad ? "bad" : "",
        m + (on ? T(" · đang chạy") : bad ? T(" · nguội tới ") + hhmm(cool.until) : "")];
    })));
    bottom = Math.max(bottom, mapBottom(ROW, list.length));
  }
  for (const f of fb) {  // above the agent row, from the agent that failed to the one that took over
    if (!agents.includes(f.a) || !agents.includes(f.b)) continue;
    const xa = x0(f.a) + NW * (x0(f.a) < x0(f.b) ? 0.75 : 0.25), xb = x0(f.b) + NW * (x0(f.a) < x0(f.b) ? 0.25 : 0.75);
    const cy = Math.max(NH + 14, ROW - 36 - Math.abs(xb - xa) * 0.12), d = `M${xa} ${ROW} C${xa} ${cy} ${xb} ${cy} ${xb} ${ROW - 2}`;
    arcs.push(sv("g", {}, sv("title", {}, f.tips.slice(-5).join("\n") + (f.tips.length > 5 ? "\n(" + f.tips.length + T(" lần trong 24 giờ)") : "")),
      sv("path", { class: "fb", d, "marker-end": "url(#arr)" }), sv("path", { class: "fb-hit", d })));
  }
  const focused = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.agent;
  $("topo-svg").replaceChildren(
    sv("defs", {}, sv("marker", { id: "arr", viewBox: "0 0 10 10", refX: 8, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" },
      sv("path", { class: "arr", d: "M0 0L10 5L0 10z" }))),
    ...edges, ...arcs, mapOrch(W, S.orchestrator, S.running.length), ...nodes, ...chips);
  if (focused) { const n = document.querySelector('#topo-svg [data-agent="' + CSS.escape(focused) + '"]'); if (n) n.focus(); }
  mapCanvas.size(W, bottom);
  renderSide();
}
function renderSide() {
  const side = $("map-side");
  $("map-wrap").classList.toggle("has-side", !!mapSel);
  side.hidden = !mapSel;
  if (!mapSel) return side.replaceChildren();
  const a = mapSel, st = agentState(a), d = S.detected[a], u = (S.usage || {})[a] || {};
  const calls = S.log.filter(r => r.agent === a).slice(-5).reverse(), res = (S.resumable || []).filter(r => r.agent === a);
  const kv = (k, ...v) => el("div", { class: "kv" }, el("span", { class: "faint" }, k), el("span", {}, ...v));
  const use = x => x ? x.calls + T(" lần · ") + short(x.input) + " in / " + short(x.output) + " out" : "–";
  const login = d ? { ok: T("đã đăng nhập"), missing: T("chưa đăng nhập"), unknown: T("không kiểm được (CLI không có lệnh)") }[(S.health || {})[a] || d.auth || "unknown"] : "–";
  side.replaceChildren(el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h2", { class: "grow" }, a), el("span", { class: "chip " + STATE_CHIP[st.s] }, STATE_LABEL[st.s]),
      el("button", { class: "icon-btn x", "aria-label": T("Đóng"), title: T("Đóng"), onclick: () => { mapSel = null; mapSig = ""; renderMap(); } }, icon("x"))),
    el("div", { class: "side-body" },
      st.cool ? el("div", { class: "note bad" }, (st.cool.reason === "lỗi liên tiếp" ? T("Lỗi liên tiếp") : T("Hết quota hoặc lỗi login"))
        + (st.cool.model ? " (" + st.cool.model + ")" : "") + T(". Nguội tới ") + hhmm(st.cool.until) + T(", còn "),
        el("span", { "data-until": st.cool.until }, clock(st.cool.until - Date.now() / 1000)),
        st.cool.reason !== "lỗi liên tiếp" ? el("div", { class: "faint", style: "margin-top:4px" }, st.cool.reason) : null) : null,
      d && d.auth === "missing" ? el("div", { class: "note bad" }, T("Chưa đăng nhập. Chạy "), el("code", {}, S.login_cmd[a] || a + " login"),
        T(" trong terminal rồi bấm Rà lại ở tab Agents.")) : null,
      kv(T("Trạng thái"), st.text, st.until ? el("span", { "data-until": st.until }, clock(st.until - Date.now() / 1000)) : null),
      kv(T("Đăng nhập"), login),
      kv("Model", modelsOf(a).join(", ") || "–"),
      kv(T("Hôm nay"), use(u.today)), kv(T("7 ngày"), use(u.week)),
      el("h3", {}, T("5 lần gọi gần nhất")),
      calls.length ? el("ul", { class: "calls" }, calls.map(r => el("li", {},
        el("span", { class: "faint" }, (r.ts || "").slice(5, 16).replace("T", " ")),
        el("span", { class: "lbl", title: r.error || "" }, r.label || "–"),
        el("span", { class: "chip " + (r.exit_code === 0 ? "ok" : r.exit_code === 4 ? "warn" : "bad") }, r.exit_code === 0 ? "ok" : "exit " + r.exit_code))))
        : el("p", { class: "faint" }, T("Chưa gọi lần nào.")),
      res.length ? el("h3", {}, T("Có thể tiếp tục")) : null,
      res.map(r => el("div", { class: "row" }, el("span", { class: "lbl grow", title: r.error || "" }, r.label || (r.ts || "").slice(5, 16).replace("T", " ")),
        el("button", { class: "btn quiet", title: r.resume, onclick: () => copyResume(r) }, T("Chép lệnh")))),
      el("div", { class: "row", style: "margin-top:6px" },
        el("button", { class: "btn ghost", onclick: () => showTab("agents") }, "Tab Agents"),
        el("button", { class: "btn ghost", onclick: () => showTab("tiers") }, T("Thứ tự ưu tiên"))))));
}
document.addEventListener("keydown", e => { if (e.key === "Escape" && mapSel && !$("map").hidden) { mapSel = null; mapSig = ""; renderMap(); } });

/* agents */
function agentRow(a) {
  const d = S.detected[a], custom = !!S.custom[a];
  const tag = custom ? el("span", { class: "chip accent" }, T("tự thêm")) : null;
  const del = custom ? el("button", { class: "btn danger", title: T("Xoá agent ") + a, onclick: async e => {
    if (!confirm(T("Xoá agent ") + a + "?")) return;
    await busy(e.currentTarget, async () => { openModels.delete(a); load(await api("/api/custom", { name: a, delete: true }), true); say(T("Đã xoá ") + a + "."); });
  } }, T("Xoá")) : null;
  if (!d) return el("div", { class: "item" }, el("div", { class: "agent-row off" },
    el("span", { class: "dot off" }), el("span", { class: "name" }, a, tag), el("span", { class: "path" }, T("không có trên máy")),
    el("span", { class: "efforts" }), el("span", { class: "row" }, del)));
  const n = d.models.length, open = openModels.has(a), allow = S.allow[a] || [], openA = openAllow.has(a);
  const allowBtn = el("button", { class: "btn quiet", "aria-expanded": String(openA), title: T("Tool MCP agent được gọi không cần hỏi"),
    onclick: () => { openA ? openAllow.delete(a) : openAllow.add(a); renderAgents(); } }, allow.length + T(" tool tự duyệt"), icon("chev"));
  const allowBox = openA ? el("div", { class: "allow-box" },
    el("label", { class: "sub", for: "allow-" + a }, T("Mỗi dòng một tool dạng server/tool (vd context7/resolve-library-id). Chỉ nên thêm tool chỉ đọc.")),
    el("textarea", { id: "allow-" + a, rows: 3, spellcheck: "false", class: "mono" }, allow.join("\n")),
    el("div", { class: "row" }, el("button", { class: "btn", onclick: e => busy(e.currentTarget, async () => {
      const lines = $("allow-" + a).value.split("\n").map(x => x.trim()).filter(Boolean);
      load(await api("/api/allow", { agent: a, allow: lines }), true); say(T("Đã lưu quyền cho ") + a + ".");
    }) }, T("Lưu")))) : null;
  const toggle = n ? el("button", { class: "btn quiet", "aria-expanded": String(open), onclick: () => {
    open ? openModels.delete(a) : openModels.add(a); renderAgents();
  } }, n + " model", icon("chev")) : el("span", { class: "chip warn" }, "0 model");
  return el("div", { class: "item" },
    el("div", { class: "agent-row" },
      el("span", { class: "dot" + (d.error ? " err" : "") }),
      el("span", { class: "name" }, a, tag),
      el("span", { class: "path mono", title: d.bin }, d.bin),
      el("span", { class: "chips efforts", title: d.efforts ? "Effort" : T("Không rà được effort, dùng mặc định") },
        effortsFor(a).map(x => el("span", { class: "chip" + (d.efforts ? "" : " guess") }, x))),
      el("span", { class: "row", style: "flex-wrap:nowrap; gap:2px" }, allowBtn, toggle, del)),
    open || openA || d.error || (d.ping && d.ping !== "ok") ? el("div", { class: "agent-extra" },
      allowBox,
      d.error ? el("div", { class: "note bad" }, d.error) : null,
      d.ping && d.ping !== "ok" ? el("div", { class: "note bad" }, "ping: " + d.ping) : null,
      open ? el("div", { class: "chips models" }, d.models.map(m => el("span", { class: "chip mono" }, m))) : null) : null);
}

function addForm() {
  const f = {};
  const area = (k, label, ph) => el("label", { class: "field" }, label,
    f[k] = el("textarea", { spellcheck: "false", rows: 2, placeholder: ph }));
  const submit = el("button", { class: "btn", type: "submit" }, icon("plus"), T("Thêm agent"));
  const form = el("form", { class: "card", onsubmit: async ev => {
    ev.preventDefault();
    const lines = k => f[k].value.split("\n").map(s => s.trim()).filter(Boolean);
    const spec = {}; for (const k of ["run", "read_only_args", "write_args", "model_args", "effort_args", "models_cmd"]) spec[k] = lines(k);
    const name = f.name.value.trim();
    await busy(submit, async () => {
      await api("/api/custom", { name, spec }); $("add").remove();  // next render starts a fresh, closed form
    });
  } },
    el("div", { class: "add-body" },
      el("div", { class: "add-main" },
        el("label", { class: "field" }, el("span", {}, T("Tên "), el("span", { class: "req", "aria-hidden": "true" }, "*")),
          f.name = el("input", { maxlength: 30, spellcheck: "false", autocomplete: "off", required: true, pattern: "[a-z0-9][a-z0-9_\\-]*", placeholder: "mycli",
            title: T("Chữ thường, số, - hoặc _") })),
        el("label", { class: "field" }, el("span", {}, T("Lệnh chạy "), el("span", { class: "req", "aria-hidden": "true" }, "*")),
          f.run = el("textarea", { spellcheck: "false", rows: 3, required: true, placeholder: "mycli\n-p\n{brief}" }))),
      el("div", { class: "add-opt" },
        el("span", { class: "group-label" }, T("Tuỳ chọn")),
        el("div", { class: "form-grid" },
          area("read_only_args", T("Chỉ đọc"), "--read-only"),
          area("write_args", T("Cho phép ghi"), "--allow-write"),
          area("model_args", "Model", "--model\n{model}"),
          area("effort_args", "Effort", "--effort\n{effort}"),
          area("models_cmd", T("Lệnh liệt kê model"), "mycli\nmodels")))),
    el("div", { class: "add-foot" },
      el("span", { class: "sub" }, T("Mỗi dòng một tham số. Kit không kiểm chứng được chế độ chỉ đọc của agent tự thêm.")),
      submit));
  return el("details", { class: "add", id: "add" },
    el("summary", { class: "btn ghost" }, icon("plus"), T("Thêm agent khác")), form);
}

function renderAgents() {
  const rescan = el("button", { class: "btn ghost", title: T("Rà PATH và danh sách model. Không gọi AI."), onclick: e =>
    busy(e.currentTarget, async () => { load(await api("/api/probe", {}), true); say(T("Đã rà lại.")); }) }, icon("refresh"), T("Rà lại"));
  const form = $("add") || addForm();  // keep a half-filled form across re-renders
  $("agents").replaceChildren(
    el("div", { class: "toolbar" }, el("h2", {}, Object.keys(S.detected).length + " / " + agentsKnown().length + T(" agent trên máy")), rescan),
    el("div", { class: "card list" }, agentsKnown().map(agentRow)),
    form);
}

/* tiers */
function modelControl(r, d) {
  const models = (d && d.models) || [];
  if (!models.length) return el("input", { value: r[1] || "", placeholder: T("model mặc định"), "aria-label": "Model", spellcheck: "false",
    oninput: ev => { r[1] = ev.target.value.trim() || null; dirty = true; showSaveBar(); } });
  const opts = r[1] && !models.includes(r[1]) ? [r[1], ...models] : models;
  return el("select", { "aria-label": "Model", onchange: ev => { r[1] = ev.target.value || null; markDirty(); } },
    el("option", { value: "" }, T("model mặc định")), opts.map(x => el("option", { value: x, selected: x === r[1] }, x)));
}
function renderTiers() {
  const known = agentsKnown();
  const rolesOf = t => Object.entries(S.role_tiers || {}).filter(([, v]) => v === t).map(([k]) => k);
  $("count-tiers").textContent = dirty ? "•" : "";
  const blocks = S.tier_names.map(t => {
    const rows = (draft[t] = draft[t] || []);
    const move = (i, d) => { const j = i + d; [rows[i], rows[j]] = [rows[j], rows[i]]; markDirty(); };
    const roles = rolesOf(t);
    const body = rows.map((r, i) => {
      const [a, , e] = r, d = S.detected[a];
      return el("div", { class: "item tier-row" + (d ? "" : " missing") },
        el("span", { class: "rank" }, i + 1),
        el("select", { "aria-label": "Agent", onchange: ev => { r[0] = ev.target.value; r[1] = null; r[2] = null; markDirty(); } },
          known.map(k => el("option", { value: k, selected: k === a }, k + (S.detected[k] ? "" : T(" (không có)"))))),
        modelControl(r, d),
        el("select", { "aria-label": "Effort", onchange: ev => { r[2] = ev.target.value || null; markDirty(); } },
          el("option", { value: "" }, T("effort mặc định")), effortsFor(a).map(x => el("option", { value: x, selected: x === e }, x))),
        el("div", { class: "moves" },
          el("button", { class: "icon-btn", "aria-label": T("Lên"), title: T("Lên"), disabled: i === 0, onclick: () => move(i, -1) }, icon("up")),
          el("button", { class: "icon-btn", "aria-label": T("Xuống"), title: T("Xuống"), disabled: i === rows.length - 1, onclick: () => move(i, 1) }, icon("down")),
          el("button", { class: "icon-btn x", "aria-label": T("Bỏ dòng"), title: T("Bỏ dòng"), onclick: () => { rows.splice(i, 1); markDirty(); } }, icon("x"))),
        d ? null : el("div", { class: "warn-text" }, T("Không có trên máy, auto sẽ bỏ qua.")));
    });
    return el("div", { class: "card" },
      el("div", { class: "card-head" },
        el("h2", {}, t),
        el("span", { class: "roles grow", title: roles.join(", ") }, roles.length ? roles.join(", ") : T("chưa role nào dùng")),
        el("button", { class: "btn quiet", onclick: () => { rows.push([known.find(k => S.detected[k]) || known[0], null, null]); markDirty(); } }, icon("plus"), T("Thêm"))),
      body.length ? el("div", { class: "list" }, body) : el("p", { class: "empty" }, T("Trống: auto sẽ báo lỗi với tier này.")));
  });
  $("tiers").replaceChildren(
    el("div", { class: "toolbar" },
      el("p", { class: "sub" }, T("auto thử từ trên xuống, gặp lỗi quota hoặc login thì sang dòng kế.")),
      S.tiers ? el("button", { class: "btn quiet", title: T("Bỏ danh sách đã sửa, dùng thứ tự rà được"), onclick: async e => {
        if (!confirm(T("Bỏ danh sách đã sửa và về mặc định?"))) return;
        await busy(e.currentTarget, async () => { dirty = false; load(await api("/api/tiers", { tiers: null })); say(T("Đã về mặc định.")); });
      } }, icon("undo"), T("Về mặc định")) : null),
    ...blocks,
    el("div", { class: "savebar", id: "savebar", hidden: !dirty },
      el("span", { class: "sub" }, T("Chưa lưu")),
      el("div", { class: "row" },
        el("button", { class: "btn quiet", onclick: () => { draft = saved(); dirty = false; renderTiers(); } }, T("Huỷ")),
        el("button", { class: "btn", onclick: e => busy(e.currentTarget, async () => {
          const st = await api("/api/tiers", { tiers: draft }); dirty = false; load(st); say(T("Đã lưu."));
        }) }, T("Lưu")))));
}

/* room: the snapshot of room.py, polled. The chat box and the composer stay in place; only their content is replaced */
let RM = null, roomSig = "";
const STATE = { starting: ["idle", T("đang mở CLI")], busy: ["active", T("đang làm")], idle: ["healthy", T("rảnh")], blocked: ["recent", T("chờ bạn duyệt")],
  exited: ["error", T("đã thoát")], closed: ["idle", T("đã đóng")] };
let roomCanvas = null;
function roomMap(members, caller) {
  const svg = $("room-svg"), row = 140, W = mapW(members.length);
  const labels = members.map(m => [[(m.state === "busy" ? "▶ " : "") + cut(m.model || T("model chưa rõ"), 22), m.state === "busy" ? "on" : "", m.model || T("model chưa rõ")],
    ...[m.lead && T("trưởng phòng"), m.writer && T("được ghi"), m.waiting && m.waiting + T(" tin đang chờ")].filter(Boolean).map(x => [x, "", x])]);
  svg.setAttribute("aria-label", (caller || "orchestrator") + " → " + members.map((m, i) => [m.name, STATE[m.state][1], ...labels[i].map(l => l[2])].join(", ")).join("; "));
  svg.replaceChildren(...members.map((m, i) => mapEdge(W, mapX(i), row, STATE[m.state][0])), mapOrch(W, caller, members.filter(m => m.state === "busy").length),
    ...members.map((m, i) => mapNode(mapX(i), row, STATE[m.state][0], m.name, m.name + " · " + STATE[m.state][1], {}, STATE[m.state][1])),
    ...members.flatMap((m, i) => mapLabels(mapX(i), row, labels[i])));
  roomCanvas.size(W, mapBottom(row, Math.max(...labels.map(l => l.length))));
}
const hm = ts => new Date(ts * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
async function roomDo(body) { RM = await api("/api/room", body); renderRoom(); }
async function pollRoom() {
  if (document.hidden) return;
  try { RM = await api("/api/room"); } catch (x) { return; }
  renderRoom();
}
function roomNeed(n) {
  const act = (label, fn) => el("button", { class: "btn quiet", onclick: e => busy(e.currentTarget, fn) }, label);
  const line = (text, btn) => el("div", { class: "row" }, el("span", {}, text), btn);
  if (n.kind === "permission") return line([el("strong", {}, n.agent), T(" đang hỏi quyền: trả lời trong cửa sổ của nó.")]);
  if (n.kind === "stuck") return line([el("strong", {}, n.agent), T(" không nhận tin mới: xem cửa sổ của nó (ô nhập phải trống).")]);
  if (n.kind === "limit") return line(T("Đã hết số tin cho phép."), act(T("Cho tiếp"), () => roomDo({ action: "resume" })));
  if (n.kind === "stalled") return line(T("Mọi agent đều rảnh nhưng chưa ai báo kết quả: nhắn trưởng phòng hoặc dừng phòng."));
  if (n.kind === "hub") return line(T("Hub đã tắt. Dừng phòng để dọn dẹp."));
  return line([el("strong", {}, n.agent), T(" gửi tin cho bạn.")], act(T("Đã xem"), () => roomDo({ action: "seen", ids: [n.id] })));
}
function roomSend(e) {
  e.preventDefault();
  const t = $("room-text"), btn = $("room-send");
  if (!t.value.trim()) return t.focus();
  busy(btn, async () => { await roomDo({ action: "send", to: $("room-to").value, text: t.value }); t.value = ""; say(T("Đã xếp hàng, agent nhận khi rảnh.")); });
}
function renderRoom() {
  const { room: r, members, messages, needs, memory } = RM, open = r && r.status === "open";
  $("count-room").textContent = needs.length || (open ? members.length : "");
  $("count-room").className = "count" + (needs.length ? " bad" : open ? " live" : "");
  const sig = JSON.stringify(RM);
  if (sig === roomSig) return;
  roomSig = sig;
  if (!roomCanvas) { roomCanvas = canvas(sv("svg", { id: "room-svg", role: "img" }));
    $("room").replaceChildren(el("div", { id: "room-top", class: "stack" }),
    el("div", { class: "card", id: "room-map" }, el("div", { class: "card-head" }, el("h2", { class: "grow" }, T("Agent trong phòng")),
      el("div", { class: "legend" }, ["busy", "blocked", "exited"].map(k => el("span", {}, el("i", { class: "l-" + STATE[k][0], "aria-hidden": "true" }), STATE[k][1])))),
      roomCanvas.topo),
    el("div", { class: "room-grid" },
    el("div", { class: "card", id: "room-main" }, el("div", { class: "card-head" }, el("h2", {}, T("Tin nhắn")), el("span", { class: "faint", id: "room-used" })),
      el("div", { class: "msgs", id: "room-msgs", role: "log", "aria-live": "polite", tabindex: "0", "aria-label": T("Tin nhắn") }),
      el("form", { class: "composer", id: "room-form", onsubmit: roomSend },
        el("select", { id: "room-to", "aria-label": T("Gửi tới") }),
        el("textarea", { id: "room-text", maxlength: "8000", "aria-label": T("Nhắn cho agent"), placeholder: T("Nhắn cho agent"),
          onkeydown: e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) roomSend(e); } }),
        el("button", { class: "btn", id: "room-send", type: "submit" }, T("Gửi")))),
    el("div", { class: "room-side", id: "room-side" }))); }
  $("room").lastChild.hidden = !r && !memory.length;
  $("room-main").hidden = $("room-map").hidden = !r;
  if (r) roomMap(members, r.caller);
  const status = !r ? "" : r.status === "closed" ? T("đã đóng") : r.status === "closing" ? T("đang đóng") : r.paused ? T("tạm dừng") : T("đang mở");
  $("room-top").replaceChildren(...(r ? [el("div", { class: "toolbar" },
    el("div", { class: "row", style: "flex:1;min-width:0;flex-wrap:nowrap" }, el("h2", { style: "white-space:nowrap" }, T("Phòng ") + r.id),
      el("span", { class: "chip " + (r.paused && open ? "warn" : open ? "ok" : "") }, status), el("span", { class: "room-goal", title: r.goal }, r.goal)),
    r.status !== "closed" ? el("button", { class: "btn danger", onclick: e => { if (confirm(T("Đóng các cửa sổ agent của phòng này?")))
      busy(e.currentTarget, async () => { await roomDo({ action: "stop" }); say(T("Đã dừng phòng.")); }); } }, T("Dừng phòng")) : null), needs.length ? el("div", { class: "note warn", role: "status" }, needs.map(roomNeed)) : ""]
    : [el("div", { class: "card empty" }, el("h2", {}, T("Chưa có phòng nào")), el("p", { class: "sub", style: "margin-top:4px" }, T("Mở trong Claude Code: "),
      el("code", {}, "/ach-room"), T(" hoặc trong terminal: "), el("code", {}, "room.py start")))]));
  const openMem = new Set([...document.querySelectorAll(".mem details[open]")].map(d => d.dataset.name));
  $("room-side").replaceChildren(el("div", { class: "card" }, el("div", { class: "card-head" }, el("h2", {}, T("Bộ nhớ chung")), el("span", { class: "faint" }, memory.length || "")),
      memory.length ? el("div", { class: "list" }, memory.map(m => el("div", { class: "item mem row", style: "flex-wrap:nowrap;align-items:start" },
        el("details", { "data-name": m.name, open: openMem.has(m.name), style: "flex:1;min-width:0" }, el("summary", {}, m.title),
          el("p", { class: "msg-text" }, m.text), el("p", { class: "sub" }, T("Căn cứ: "), m.basis), el("p", { class: "faint" }, m.by + " · " + m.date)),
        el("button", { class: "icon-btn x", title: T("Xoá"), "aria-label": T("Xoá") + " " + m.title,
          onclick: e => { if (confirm(T("Xoá mục nhớ này?"))) busy(e.currentTarget, () => roomDo({ action: "forget", name: m.name })); } }, icon("x")))))
        : el("p", { class: "sub", style: "padding:10px 14px" }, T("Trống."))));
  if (!r) return;
  $("room-used").textContent = r.used + "/" + r.limit + T(" tin");
  $("room-form").hidden = !open;
  const to = $("room-to"), names = members.filter(m => m.state !== "exited").map(m => m.name);
  if ([...to.options].map(o => o.value).join() !== names.join()) to.replaceChildren(...names.map(n => el("option", { value: n }, n)));
  const box = $("room-msgs"), atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
  const who = n => n === "orchestrator" && r.caller || n;
  box.replaceChildren(...(messages.length ? messages.map(m => el("div", { class: "msg" + (m.src === "user" ? " mine" : "") },
    el("div", { class: "msg-head" }, el("strong", {}, who(m.src)), "→ " + who(m.dst), m.auto ? el("span", { class: "chip" }, T("tự chuyển")) : null,
      m.read_ts ? null : el("span", { class: "chip warn" }, T("chưa đọc")), el("span", { class: "when" }, hm(m.ts))),
    el("div", { class: "msg-text" }, m.text))) : [el("p", { class: "empty" }, T("Chưa có tin nào."))]));
  if (atEnd) box.scrollTop = box.scrollHeight;
}
setInterval(pollRoom, 2000);
pollRoom();

/* log */
function tok(t) {
  if (!t) return el("span", { class: "faint" }, "–");
  if (t.credits !== undefined) return t.credits + " credits";
  return short(t.input || 0) + " / " + short(t.output || 0);
}
let logFilter = "";
function renderLog() {
  const labels = [...new Set(S.log.map(r => r.label).filter(Boolean))];
  if (!labels.includes(logFilter)) logFilter = "";
  const L = logFilter ? S.log.filter(r => r.label === logFilter) : S.log;
  if (!L.length) {
    $("log").replaceChildren(el("div", { class: "card empty" }, el("h2", {}, T("Chưa có lần gọi nào")),
      el("p", { class: "sub", style: "margin-top:4px" }, T("delegate.py ghi mỗi lần gọi vào "), el("code", {}, ".handoff/log.jsonl"), ".")));
    return;
  }
  let tin = 0, tout = 0, secs = 0, credits = 0;
  for (const r of L) { const t = r.tokens || {}; tin += t.input || 0; tout += t.output || 0; credits += t.credits || 0; secs += r.seconds || 0; }
  const errs = L.filter(failedRun).length;
  const stat = (v, label, cls) => el("div", { class: "stat" + (cls ? " " + cls : "") }, el("b", {}, v), el("span", {}, label));
  const stats = el("div", { class: "stats" },
    stat(fmt(L.length), T("lần gọi")),
    errs ? stat(fmt(errs), T("lỗi"), "bad") : null,
    el("div", { class: "stat", title: fmt(tin) + " input, " + fmt(tout) + " output" }, el("b", {}, short(tin + tout)),
      el("span", {}, "tokens (" + short(tin) + " input / " + short(tout) + " output)")),
    credits ? stat(credits.toFixed(2), "credits") : null,
    stat(dur(secs), T("tổng, ") + (secs / L.length).toFixed(1) + T(" giây/lần")));

  const groupBy = key => {
    const g = {};
    for (const r of L) {
      const k = key(r), x = (g[k] = g[k] || { n: 0, err: 0, s: 0, t: 0, cr: 0 });
      x.n++; if (failedRun(r)) x.err++; x.s += r.seconds || 0;
      const t = r.tokens || {}; x.t += (t.input || 0) + (t.output || 0); x.cr += t.credits || 0;
    }
    return Object.entries(g).sort((a, b) => b[1].n - a[1].n);
  };
  const table = (title, rows) => {
    const max = Math.max(1, ...rows.map(([, x]) => x.t));
    return el("div", { class: "card" }, el("div", { class: "card-head" }, el("h2", {}, title)),
      el("div", { class: "table-wrap" }, el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, ""), el("th", { class: "num" }, T("Lần")), el("th", { class: "num" }, T("Giây TB")), el("th", { class: "num" }, "Tokens"))),
        el("tbody", {}, rows.map(([k, x]) => el("tr", {},
          el("td", {}, k, x.err ? el("span", { class: "chip bad", style: "margin-left:6px" }, x.err + T(" lỗi")) : null),
          el("td", { class: "num" }, x.n),
          el("td", { class: "num" }, (x.s / x.n).toFixed(1)),
          el("td", { class: "num" }, x.cr ? x.cr.toFixed(2) + " credits" :
            el("span", { class: "tokbar", title: fmt(x.t) }, short(x.t), el("i", { style: "--w:" + (x.t / max * 100) + "%" })))))))));
  };

  const recent = L.slice(-50).reverse().flatMap(r => {
    const row = el("tr", {},
      el("td", { class: "when", title: r.ts || "" }, (r.ts || "").replace("T", " ").slice(0, 16)),
      el("td", { class: r.label ? "" : "faint" }, r.label || "–",
        r.review_of ? el("span", { class: "chip accent", style: "margin-left:6px" }, T("review của ") + r.review_of) : null),
      el("td", {}, el("strong", {}, r.agent), r.tries > 1 ? el("span", { class: "chip warn", style: "margin-left:6px",
        title: (r.failed || []).map(f => f.agent + " " + (f.model || "") + ": " + f.error).join("\n") }, T("lần ") + r.tries) : null),
      el("td", { class: r.model ? "mono" : "faint" }, r.model || T("mặc định")),
      el("td", { class: r.effort ? "" : "faint" }, r.effort || "–"),
      el("td", { class: r.role ? "" : "faint" }, r.role || "–"),
      el("td", { class: "num" }, r.seconds),
      el("td", { class: "num" }, tok(r.tokens)),
      el("td", { class: "chips" }, failedRun(r) ? el("span", { class: "chip bad" }, "exit " + r.exit_code) : r.exit_code ? null : el("span", { class: "chip ok" }, "ok"),
        r.gate ? el("span", { class: "chip " + (r.gate === "pass" ? "ok" : "bad") }, "gate " + r.gate) : null,
        r.needs ? el("span", { class: "chip warn", title: r.needs.join("\n") }, T("chờ duyệt / hỏi lại")) : null,
        r.session && (S.resumable || []).some(x => x.session === r.session) ? el("span", { class: "chip warn", title: T("Agent đã hết nguội: chép lệnh Mở phiên để làm tiếp") }, T("có thể tiếp tục")) : null,
        r.transcript ? el("button", { class: "btn quiet", onclick: () => { logView = r; renderLog(); scrollTo(0, 0); } }, T("Xem")) : null,
        r.resume ? el("button", { class: "btn quiet", title: T("Chép lệnh mở lại phiên này trong CLI gốc. Mở lại là tiếp tục cuộc trò chuyện: gõ gì worker sẽ làm tiếp."),
          onclick: () => copyResume(r) }, T("Mở phiên")) : null));
    return r.error ? [row, el("tr", { class: "err-detail" }, el("td", { colspan: 9 }, r.error))] : [row];
  });
  const filter = labels.length ? el("label", { class: "sub" }, T("Lọc theo việc "),
    el("select", { onchange: e => { logFilter = e.target.value; renderLog(); } },
      el("option", { value: "" }, T("Tất cả")), labels.map(l => el("option", { value: l, selected: l === logFilter }, l)))) : null;
  const view = logView ? el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h2", {}, T("Phiên ") + logView.agent + (logView.label ? " · " + logView.label : "")),
      el("span", { class: "faint grow" }, (logView.ts || "").replace("T", " ")),
      logView.resume ? el("button", { class: "btn quiet", onclick: () => copyResume(logView) }, T("Mở phiên")) : null,
      el("button", { class: "icon-btn x", "aria-label": T("Đóng"), title: T("Đóng"), onclick: () => { logView = null; renderLog(); } }, icon("x"))),
    actBox("act-log")) : null;
  $("log").replaceChildren(view || "", filter || "", stats,
    el("div", { class: "two" }, table(T("Theo agent / model"), groupBy(r => r.agent + " · " + (r.model || T("mặc định")))),
      table(T("Theo role"), groupBy(r => r.role || T("(không role)")))),
    el("div", { class: "card" }, el("div", { class: "card-head" }, el("h2", {}, T("Gần nhất")), el("span", { class: "faint" }, Math.min(50, L.length) + T(" lần"))),
      el("div", { class: "table-wrap" }, el("table", {},
        el("thead", {}, el("tr", {}, [T("Lúc"), T("Việc"), "Agent", "Model", "Effort", "Role", T("Giây"), "Input / output", ""]
          .map((h, i) => el("th", { class: i === 6 || i === 7 ? "num" : null }, h)))),
        el("tbody", {}, recent)))));
  if (logView) loadAct("act-log", "file=" + encodeURIComponent(logView.transcript));
}

/* tabs: remembered in the URL hash (the token stays in the query string) */
function showTab(id) {
  const tabs = ["map", "run", "room", "agents", "tiers", "log"];
  if (!tabs.includes(id)) id = "map";
  document.querySelectorAll("[data-tab]").forEach(x => x.setAttribute("aria-selected", String(x.dataset.tab === id)));
  for (const s of tabs) $(s).hidden = s !== id;
  if (id === "map") { mapSig = ""; renderMap(); }
  if (id === "room" && $("room-msgs")) $("room-msgs").scrollTop = $("room-msgs").scrollHeight;
  history.replaceState(null, "", location.search + "#" + id);
}
document.querySelectorAll("[data-tab]").forEach(b => b.addEventListener("click", () => showTab(b.dataset.tab)));
showTab(location.hash.slice(1));
window.addEventListener("beforeunload", e => { if (dirty) { e.preventDefault(); e.returnValue = ""; } });
api("/api/state").then(s => load(s)).catch(x => say(x.message, true));
</script>
</body>
</html>
"""

if __name__ == "__main__":
    sys.exit(main())
