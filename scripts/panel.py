"""Local panel: agents/models found on this machine, the tier priority list, and the call log.

Usage: uv run <path>/panel.py [--port N] [--no-browser] [--overview]   (run it from the project root to see its log)
--overview prints a text summary (agents, tier lists, last calls) and exits without starting the server.
Serves on 127.0.0.1 only (port 2310, or a free one if busy), behind a random token in the URL. Ctrl+C stops it.
Edits go to ~/.ai-orchestration/agents.json; the log is read from ./.handoff/log.jsonl.
"""
import argparse
import http.server
import json
import re
import secrets
import sys
import urllib.parse
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delegate  # noqa: E402
import probe  # noqa: E402

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,29}$")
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


def apply_custom(body: dict, cfg: dict) -> None:
    name = body.get("name")
    if not (isinstance(name, str) and NAME.match(name)) or name in delegate.BUILTIN or name == "auto":
        raise ValueError("name: a-z, 0-9, _ or -, at most 30 chars, not a built-in agent")
    if body.get("delete"):
        cfg["custom"].pop(name, None)
        cfg["detected"].pop(name, None)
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


def read_log(limit: int = 2000) -> list[dict]:
    try:
        lines = (delegate.ROOT / ".handoff" / "log.jsonl").read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def state() -> dict:
    cfg = delegate.load_config()
    return {**cfg, "defaults": delegate.default_tiers(cfg), "builtin": list(delegate.BUILTIN),
            "efforts": list(delegate.EFFORTS), "tier_names": list(delegate.TIERS), "log": read_log(),
            "role_tiers": {name: delegate.role_tier(f) for name, f in sorted(delegate.roles().items())},
            "config_path": str(delegate.CONFIG), "log_path": str(delegate.ROOT / ".handoff" / "log.jsonl")}


def overview(st: dict) -> str:
    """Plain-text summary of state() for the terminal (/aio overview)."""
    out = [f"Config: {st['config_path']}", "Agents:"]
    for agent, e in st["detected"].items():
        out.append(f"  {agent:10} {len(e.get('models') or [])} models" + (f"  ERROR: {e['error']}" if e.get("error") else ""))
    missing = [a for a in st["builtin"] if a not in st["detected"]]
    if missing:
        out.append(f"  not found: {', '.join(missing)}")
    out.append("Tiers (" + ("your edits" if st["tiers"] else "defaults") + "):")
    tiers = st["tiers"] or st["defaults"]
    for tier in st["tier_names"]:
        rows = [a + (f"({', '.join(x for x in (m, e) if x)})" if m or e else "") for a, m, e in tiers.get(tier, [])]
        out.append(f"  {tier:9} {' -> '.join(rows) or '(empty)'}")
    log = st["log"]
    out.append(f"Log: {len(log)} calls ({st['log_path']})")
    for r in log[-5:]:
        status = f"ERROR: {r['error'][:60]}" if r.get("error") else f"exit {r.get('exit_code')}"
        out.append(f"  {r.get('ts', '?')}  {r.get('agent', '?')}  {r.get('model') or '-'}  {r.get('seconds', '?')}s  {status}")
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
                elif path == "/api/probe":
                    probe.probe()
                else:
                    return self.send(404, {"error": "not found"})
            except ValueError as e:
                return self.send(400, {"error": str(e)})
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
  --bg: #f5f6f8; --surface: #ffffff; --surface-2: #f0f2f5; --text: #151821; --muted: #5f6675; --faint: #8a91a0;
  --line: #e3e6eb; --line-strong: #d2d6de;
  --accent: #4f46e5; --accent-hover: #4338ca; --accent-soft: #eef0ff; --accent-text: #ffffff;
  --ok: #15803d; --ok-soft: #e7f6ec; --bad: #c62828; --bad-soft: #fdecec; --warn: #a16207; --warn-soft: #fdf5e1;
  --shadow: 0 1px 2px rgba(16, 24, 40, .04), 0 1px 3px rgba(16, 24, 40, .06);
  --shadow-lg: 0 8px 24px rgba(16, 24, 40, .12);
  --radius: 12px; --radius-sm: 8px;
  --mono: ui-monospace, "Cascadia Code", Consolas, "SF Mono", monospace;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --bg: #0e1015; --surface: #161920; --surface-2: #1d2129; --text: #e7e9ee; --muted: #a0a7b5; --faint: #747c8b;
    --line: #272c36; --line-strong: #343a46;
    --accent: #8b8df9; --accent-hover: #a3a5fb; --accent-soft: #24264a; --accent-text: #0e1015;
    --ok: #4ade80; --ok-soft: #12291b; --bad: #f87171; --bad-soft: #351718; --warn: #fbbf24; --warn-soft: #33270c;
    --shadow: 0 0 0 1px rgba(255, 255, 255, .02); --shadow-lg: 0 8px 28px rgba(0, 0, 0, .5);
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --bg: #0e1015; --surface: #161920; --surface-2: #1d2129; --text: #e7e9ee; --muted: #a0a7b5; --faint: #747c8b;
  --line: #272c36; --line-strong: #343a46;
  --accent: #8b8df9; --accent-hover: #a3a5fb; --accent-soft: #24264a; --accent-text: #0e1015;
  --ok: #4ade80; --ok-soft: #12291b; --bad: #f87171; --bad-soft: #351718; --warn: #fbbf24; --warn-soft: #33270c;
  --shadow: 0 0 0 1px rgba(255, 255, 255, .02); --shadow-lg: 0 8px 28px rgba(0, 0, 0, .5);
}
* { box-sizing: border-box; }
html { background: var(--bg); }
body { margin: 0; background: var(--bg); color: var(--text); font: 14px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  -webkit-font-smoothing: antialiased; transition: background-color .2s, color .2s; }
main { max-width: 1560px; margin: 0 auto; padding: 28px clamp(16px, 3vw, 40px) 96px; }
code, .mono { font-family: var(--mono); font-size: 12px; }
h1 { font-size: 22px; letter-spacing: -.01em; margin: 0; display: flex; align-items: center; gap: 10px; }
h2 { font-size: 15px; margin: 0; }
h3 { font-size: 13px; margin: 0 0 8px; color: var(--muted); font-weight: 600; text-transform: uppercase; letter-spacing: .04em; }
p { margin: 0; }
.sub { color: var(--muted); font-size: 12.5px; }
.faint { color: var(--faint); }
.logo { width: 30px; height: 30px; border-radius: 9px; background: var(--accent); color: var(--accent-text); display: grid; place-items: center; }
.logo svg { width: 18px; height: 18px; }

/* header */
.top { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; }
.paths { margin-top: 6px; display: flex; flex-direction: column; gap: 2px; }
.paths span { word-break: break-all; }
.seg { display: inline-flex; background: var(--surface-2); border: 1px solid var(--line); border-radius: 999px; padding: 3px; gap: 2px; }
.seg button { display: inline-flex; align-items: center; gap: 6px; border: 0; background: none; color: var(--muted); font: inherit; font-size: 13px;
  padding: 5px 12px; border-radius: 999px; cursor: pointer; transition: background-color .15s, color .15s; }
.seg button:hover { color: var(--text); }
.seg button[aria-checked="true"], .seg button[aria-selected="true"] { background: var(--surface); color: var(--text); box-shadow: var(--shadow); font-weight: 600; }
.seg svg { width: 15px; height: 15px; }

/* kpis */
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin: 24px 0 20px; }
.kpi { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); padding: 14px 16px; box-shadow: var(--shadow); }
.kpi .label { color: var(--muted); font-size: 12.5px; }
.kpi .value { font-size: 24px; font-weight: 650; letter-spacing: -.02em; font-variant-numeric: tabular-nums; margin-top: 2px; }
.kpi .hint { color: var(--faint); font-size: 12px; }

.tabs { margin-bottom: 20px; }
section[hidden] { display: none; }
.stack { display: flex; flex-direction: column; gap: 16px; }
.toolbar { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }

/* cards */
.card { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); box-shadow: var(--shadow); }
.card-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 14px 16px; border-bottom: 1px solid var(--line); flex-wrap: wrap; }
.card-body { padding: 14px 16px; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 12px; }
.agent { padding: 16px; display: flex; flex-direction: column; gap: 10px; min-width: 0; }
.agent.missing { background: var(--surface-2); box-shadow: none; }
.agent .name { display: flex; align-items: center; gap: 8px; font-weight: 650; font-size: 15px; }
.agent .row { justify-content: space-between; }
.dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ok); box-shadow: 0 0 0 3px var(--ok-soft); flex: none; }
.dot.off { background: var(--faint); box-shadow: 0 0 0 3px var(--line); }
.dot.err { background: var(--bad); box-shadow: 0 0 0 3px var(--bad-soft); }
.path { color: var(--faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
details summary { cursor: pointer; color: var(--accent); font-size: 13px; list-style: none; user-select: none; }
details summary::-webkit-details-marker { display: none; }
details summary::before { content: "▸ "; }
details[open] summary::before { content: "▾ "; }
.chips { display: flex; flex-wrap: wrap; gap: 4px; }
details .chips { margin-top: 8px; max-height: 160px; overflow-y: auto; }
.chip { display: inline-flex; align-items: center; gap: 4px; background: var(--surface-2); border: 1px solid var(--line); color: var(--text);
  border-radius: 999px; padding: 1px 9px; font-size: 12px; white-space: nowrap; }
.chip.accent { background: var(--accent-soft); border-color: transparent; color: var(--accent); font-weight: 600; }
.chip.ok { background: var(--ok-soft); border-color: transparent; color: var(--ok); }
.chip.warn { background: var(--warn-soft); border-color: transparent; color: var(--warn); }
.chip.bad { background: var(--bad-soft); border-color: transparent; color: var(--bad); }
.note { border-radius: var(--radius-sm); padding: 8px 10px; font-size: 12.5px; }
.note.bad { background: var(--bad-soft); color: var(--bad); }
.note.warn { background: var(--warn-soft); color: var(--warn); }
.row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.empty { text-align: center; padding: 36px 16px; color: var(--muted); }

/* controls */
button { font: inherit; }
.btn { display: inline-flex; align-items: center; gap: 6px; background: var(--accent); color: var(--accent-text); border: 1px solid transparent;
  border-radius: var(--radius-sm); padding: 7px 14px; font-weight: 600; cursor: pointer; transition: background-color .15s, transform .05s; }
.btn { white-space: nowrap; }
.btn svg { width: 16px; height: 16px; flex: none; }
.btn:hover { background: var(--accent-hover); }
.btn:active { transform: translateY(1px); }
.btn.ghost { background: var(--surface); color: var(--text); border-color: var(--line-strong); font-weight: 500; }
.btn.ghost:hover { background: var(--surface-2); }
.btn.danger { background: none; color: var(--bad); border-color: var(--line-strong); font-weight: 500; }
.btn.danger:hover { background: var(--bad-soft); }
.btn:disabled { opacity: .55; cursor: default; }
.icon-btn { width: 30px; height: 30px; display: inline-grid; place-items: center; border: 1px solid var(--line); background: var(--surface);
  color: var(--muted); border-radius: var(--radius-sm); cursor: pointer; }
.icon-btn:hover:not(:disabled) { color: var(--text); background: var(--surface-2); }
.icon-btn:disabled { opacity: .35; cursor: default; }
.icon-btn svg { width: 15px; height: 15px; }
select, input, textarea { background: var(--surface); color: var(--text); border: 1px solid var(--line-strong); border-radius: var(--radius-sm);
  padding: 6px 9px; font: inherit; min-width: 0; transition: border-color .15s, box-shadow .15s; }
select:hover, input:hover, textarea:hover { border-color: var(--faint); }
select:focus, input:focus, textarea:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
textarea { width: 100%; min-height: 64px; font-family: var(--mono); font-size: 12px; resize: vertical; }
label.field { display: flex; flex-direction: column; gap: 4px; font-size: 12.5px; color: var(--muted); font-weight: 500; }
.form-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 14px; }
.field-label { display: flex; align-items: center; gap: 6px; color: var(--text); font-weight: 600; }
.req { font-size: 11px; font-weight: 500; color: var(--accent); background: var(--accent-soft); border-radius: 999px; padding: 0 7px; }
.hint { color: var(--faint); font-size: 12px; font-weight: 400; }
.add-form { display: grid; grid-template-columns: minmax(260px, 1fr) 2fr; gap: 24px; }
.add-main { display: flex; flex-direction: column; gap: 14px; }
.add-opt { border-left: 1px solid var(--line); padding-left: 24px; min-width: 0; }
.card-foot { display: flex; justify-content: flex-end; padding: 12px 16px; border-top: 1px solid var(--line); background: var(--surface-2);
  border-radius: 0 0 var(--radius) var(--radius); }
.head-icon { width: 32px; height: 32px; border-radius: var(--radius-sm); background: var(--accent-soft); color: var(--accent); display: grid; place-items: center; flex: none; }
.head-icon svg { width: 17px; height: 17px; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

/* tiers */
.tier-rows { display: flex; flex-direction: column; }
.tier-row { display: grid; grid-template-columns: 28px minmax(120px, 160px) minmax(160px, 1fr) minmax(120px, 150px) auto; gap: 10px; align-items: center;
  padding: 10px 16px; border-bottom: 1px solid var(--line); }
.tier-row:last-child { border-bottom: 0; }
.tier-row.missing { background: var(--bad-soft); }
.rank { width: 24px; height: 24px; border-radius: 50%; background: var(--surface-2); color: var(--muted); display: grid; place-items: center;
  font-size: 12px; font-weight: 600; font-variant-numeric: tabular-nums; }
.tier-row:first-child .rank { background: var(--accent-soft); color: var(--accent); }
.tier-row select, .tier-row input { width: 100%; }
.tier-row .warn-text { grid-column: 2 / -1; color: var(--bad); font-size: 12px; margin-top: -4px; }
.savebar { position: sticky; bottom: 16px; z-index: 5; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
  background: var(--surface); border: 1px solid var(--line-strong); border-radius: var(--radius); padding: 10px 14px; box-shadow: var(--shadow-lg); }

/* log */
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 9px 14px; border-bottom: 1px solid var(--line); vertical-align: top; }
tbody tr:last-child td { border-bottom: 0; }
tbody tr:hover td { background: var(--surface-2); }
th { color: var(--muted); font-weight: 500; font-size: 12px; background: var(--surface-2); white-space: nowrap; }
thead th:first-child { border-top-left-radius: var(--radius); }
thead th:last-child { border-top-right-radius: var(--radius); }
.table-wrap td:first-child { white-space: nowrap; }
td.num, th.num { text-align: right; }
tr.failed td:first-child { box-shadow: inset 3px 0 0 var(--bad); }
.table-wrap { overflow-x: auto; }
.bars { display: flex; flex-direction: column; gap: 10px; }
.bar-row { display: grid; grid-template-columns: minmax(90px, 180px) 1fr minmax(90px, auto); gap: 12px; align-items: center; font-size: 13px; }
.bar-track { height: 10px; background: var(--surface-2); border-radius: 999px; overflow: hidden; display: flex; }
.bar-in { background: var(--accent); }
.bar-out { background: var(--ok); }
.legend { display: flex; gap: 14px; font-size: 12px; color: var(--muted); }
.legend i { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 5px; vertical-align: -1px; }
.two { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 16px; }

/* toast */
#toast { position: fixed; left: 50%; bottom: 24px; transform: translate(-50%, 20px); opacity: 0; pointer-events: none; z-index: 20;
  background: var(--text); color: var(--bg); padding: 9px 16px; border-radius: 999px; font-size: 13px; font-weight: 500; box-shadow: var(--shadow-lg);
  transition: opacity .2s, transform .2s; max-width: calc(100vw - 32px); }
#toast.show { opacity: 1; transform: translate(-50%, 0); }
#toast.bad { background: var(--bad); color: #fff; }

@media (max-width: 720px) {
  /* row 1: rank, agent, effort; row 2: model; row 3: buttons; row 4: warning */
  .tier-row { grid-template-columns: 28px 1fr 1fr; }
  .tier-row > :nth-child(1) { grid-area: 1 / 1; }
  .tier-row > :nth-child(2) { grid-area: 1 / 2; }
  .tier-row > :nth-child(4) { grid-area: 1 / 3; }
  .tier-row > :nth-child(3) { grid-area: 2 / 2 / 3 / 4; }
  .tier-row > :nth-child(5) { grid-area: 3 / 2 / 4 / 4; }
  .tier-row > :nth-child(6) { grid-area: 4 / 2 / 5 / 4; margin-top: 0; }
  .two { grid-template-columns: 1fr; }
  .grid { grid-template-columns: 1fr; }
  .add-form { grid-template-columns: 1fr; }
  .add-opt { border-left: 0; padding-left: 0; border-top: 1px solid var(--line); padding-top: 16px; }
  [role=radiogroup] button span { display: none; }
}
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
</style>
</head>
<body>
<main>
  <header class="top">
    <div>
      <h1><span class="logo" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="19" r="2.5"/><circle cx="19" cy="19" r="2.5"/><path d="M12 7.5v4M12 11.5l-5.5 5.5M12 11.5l5.5 5.5"/></svg></span>Agent Panel</h1>
      <div class="paths sub" id="paths"></div>
    </div>
    <div class="seg" role="radiogroup" aria-label="Giao diện">
      <button role="radio" data-theme-set="auto" aria-checked="true" title="Theo hệ thống"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg><span>Tự động</span></button>
      <button role="radio" data-theme-set="light" aria-checked="false" title="Sáng"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg><span>Sáng</span></button>
      <button role="radio" data-theme-set="dark" aria-checked="false" title="Tối"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg><span>Tối</span></button>
    </div>
  </header>

  <div class="kpis" id="kpis"></div>

  <nav class="seg tabs" role="tablist" aria-label="Mục">
    <button role="tab" data-tab="agents" aria-selected="true"><span>Agents</span></button>
    <button role="tab" data-tab="tiers" aria-selected="false"><span>Ưu tiên</span></button>
    <button role="tab" data-tab="log" aria-selected="false"><span>Log</span></button>
  </nav>

  <section id="agents" class="stack" role="tabpanel"></section>
  <section id="tiers" class="stack" role="tabpanel" hidden></section>
  <section id="log" class="stack" role="tabpanel" hidden></section>
</main>
<div id="toast" role="status" aria-live="polite"></div>
<script>
let S = null, draft = null, dirty = false;
const $ = id => document.getElementById(id);
const SVG = {
  up: '<path d="M12 19V5M5 12l7-7 7 7"/>', down: '<path d="M12 5v14M19 12l-7 7-7-7"/>', x: '<path d="M18 6 6 18M6 6l12 12"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-2.6-6.4M21 4v5h-5"/>', plus: '<path d="M12 5v14M5 12h14"/>',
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
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.className = bad ? "bad" : ""; }, bad ? 6000 : 2600);
}
async function api(path, body) {
  const r = await fetch(path + location.search, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}
const fmt = n => Math.round(n).toLocaleString("vi-VN");
const short = n => n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(Math.round(n));
function agentsKnown() { return [...S.builtin, ...Object.keys(S.custom)]; }
function effortsFor(a) { return (S.detected[a] && S.detected[a].efforts) || S.efforts; }
function load(st, keepDraft) {
  S = st;
  if (!keepDraft || !dirty) { draft = JSON.parse(JSON.stringify(S.tiers || S.defaults)); dirty = false; }
  render();
}
function markDirty() { dirty = true; renderTiers(); }
// typing must not re-render (focus would be lost): only update the save bar
function refreshSaveBar() { const b = $("savebtn"); if (b) b.disabled = !dirty; const s = $("savestatus"); if (s) s.replaceChildren(statusChip()); }
function statusChip() {
  return dirty ? el("span", { class: "chip warn" }, "Có thay đổi chưa lưu")
    : S.tiers ? el("span", { class: "chip accent" }, "Đang dùng danh sách bạn đã sửa")
    : el("span");
}

/* theme */
function setTheme(t) {
  if (t === "auto") delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
  document.querySelectorAll("[data-theme-set]").forEach(b => b.setAttribute("aria-checked", String(b.dataset.themeSet === t)));
  try { localStorage.setItem("panel-theme", t); } catch (e) {}
}
document.querySelectorAll("[data-theme-set]").forEach(b => b.addEventListener("click", () => setTheme(b.dataset.themeSet)));
setTheme(document.documentElement.dataset.theme || "auto");

function render() {
  $("paths").replaceChildren(el("span", {}, "Cấu hình: ", el("code", {}, S.config_path)),
    el("span", {}, "Log: ", el("code", {}, S.log_path)));
  renderKpis(); renderAgents(); renderTiers(); renderLog();
}

function renderKpis() {
  const found = Object.keys(S.detected).length, total = agentsKnown().length;
  const L = S.log, errs = L.filter(r => r.exit_code).length;
  let tin = 0, tout = 0, secs = 0;
  for (const r of L) { const t = r.tokens || {}; tin += t.input || 0; tout += t.output || 0; secs += r.seconds || 0; }
  const kpi = (label, value, hint) => el("div", { class: "kpi" }, el("div", { class: "label" }, label),
    el("div", { class: "value" }, value), el("div", { class: "hint" }, hint));
  $("kpis").replaceChildren(
    kpi("Agent trên máy", found + " / " + total, Object.keys(S.detected).join(", ") || "chưa rà"),
    kpi("Lần gọi", fmt(L.length), errs ? errs + " lỗi" : "không có lỗi"),
    kpi("Tokens", short(tin + tout), short(tin) + " vào · " + short(tout) + " ra"),
    kpi("Thời gian chạy", secs < 60 ? fmt(secs) + " giây" : secs < 3600 ? (secs / 60).toFixed(1) + " phút" : (secs / 3600).toFixed(1) + " giờ", L.length ? "trung bình " + (secs / L.length).toFixed(1) + " giây/lần" : "chưa có lần gọi"));
}

function renderAgents() {
  const cards = agentsKnown().map(a => {
    const d = S.detected[a], custom = !!S.custom[a];
    const tag = custom ? el("span", { class: "chip accent" }, "tự thêm") : null;
    if (!d) return el("div", { class: "card agent missing" },
      el("div", { class: "row" }, el("span", { class: "name" }, el("span", { class: "dot off" }), a, tag), el("span", { class: "chip" }, "không có")),
      el("p", { class: "sub" }, custom ? "Chưa thấy trên PATH. Bấm Rà lại sau khi cài." : "Không tìm thấy trên máy này."));
    const status = d.error ? "err" : "";
    return el("div", { class: "card agent" },
      el("div", { class: "row" }, el("span", { class: "name" }, el("span", { class: "dot " + status }), a, tag),
        el("span", { class: "chip " + (d.models.length ? "ok" : "warn") }, d.models.length + " model")),
      el("div", { class: "path mono", title: d.bin }, d.bin),
      el("div", {}, el("h3", {}, "Effort"), el("div", { class: "chips" },
        d.efforts ? d.efforts.map(x => el("span", { class: "chip" }, x))
          : [el("span", { class: "sub" }, "Không rà được, dùng " + S.efforts.join(", "))])),
      d.models.length ? el("details", {}, el("summary", {}, "Xem " + d.models.length + " model"),
        el("div", { class: "chips" }, d.models.map(m => el("span", { class: "chip mono" }, m)))) : null,
      d.error ? el("div", { class: "note bad" }, d.error) : null,
      d.ping ? el("div", { class: "note " + (d.ping === "ok" ? "" : "bad") }, el("span", { class: "chip " + (d.ping === "ok" ? "ok" : "bad") }, "ping: " + d.ping)) : null);
  });

  const rescan = el("button", { class: "btn", onclick: async e => {
    const b = e.currentTarget; b.disabled = true; b.lastChild.textContent = "Đang rà...";
    try { load(await api("/api/probe", {}), true); say("Đã rà lại máy."); } catch (x) { say(x.message, true); }
    b.disabled = false; b.lastChild.textContent = "Rà lại";
  } }, icon("refresh"), el("span", {}, "Rà lại"));

  const f = {};
  const field = (k, label, hint, tag) => el("label", { class: "field" },
    el("span", { class: "field-label" }, label, tag ? el("span", { class: "req" }, tag) : null),
    f[k] = el("textarea", { spellcheck: "false", rows: 3 }), el("span", { class: "hint" }, hint));
  const form = el("div", { class: "card" },
    el("div", { class: "card-head" }, el("div", { class: "row", style: "flex-wrap:nowrap; gap:12px" },
      el("span", { class: "head-icon" }, icon("plus")),
      el("div", {}, el("h2", {}, "Thêm agent mà máy không tự rà ra"),
        el("p", { class: "sub" }, "Mỗi dòng là một tham số. {brief}, {model}, {effort} được thay khi chạy.")))),
    el("div", { class: "card-body add-form" },
      el("div", { class: "add-main" },
        el("label", { class: "field" }, el("span", { class: "field-label" }, "Tên agent", el("span", { class: "req" }, "bắt buộc")),
          f.name = el("input", { maxlength: 30, spellcheck: "false", autocomplete: "off" }),
          el("span", { class: "hint" }, "Chữ thường, số, - hoặc _.")),
        field("run", "Lệnh chạy", "Dòng đầu là tên chương trình; phải có {brief}.", "bắt buộc"),
        el("div", { class: "note warn" }, "Kit không kiểm chứng được chế độ chỉ đọc của agent tự thêm. Hãy chắc rằng tham số chỉ đọc là đúng.")),
      el("div", { class: "add-opt" },
        el("h3", {}, "Tham số tuỳ chọn"),
        el("div", { class: "form-grid" },
          field("read_only_args", "Chỉ đọc", "Thêm khi chạy không có --write."),
          field("write_args", "Cho phép ghi", "Để trống: agent không nhận --write."),
          field("model_args", "Model", "Dùng {model}."),
          field("effort_args", "Effort", "Dùng {effort}."),
          field("models_cmd", "Lệnh liệt kê model", "Probe lấy từ đầu mỗi dòng output.")))),
    el("div", { class: "card-foot" }, el("button", { class: "btn", onclick: async () => {
      const lines = k => f[k].value.split("\n").map(s => s.trim()).filter(Boolean);
      const spec = {}; for (const k of ["run", "read_only_args", "write_args", "model_args", "effort_args", "models_cmd"]) spec[k] = lines(k);
      const name = f.name.value.trim();
      try { await api("/api/custom", { name, spec }); load(await api("/api/probe", {}), true); say("Đã thêm " + name + "."); }
      catch (x) { say(x.message, true); }
    } }, icon("plus"), el("span", {}, "Thêm agent"))));

  const customs = Object.keys(S.custom);
  const customList = el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h2", {}, "Agent tự thêm"), el("span", { class: "chip" }, customs.length)),
    customs.length ? el("div", {}, customs.map(n => el("div", { class: "tier-row", style: "grid-template-columns: 1fr auto" },
      el("div", {}, el("strong", {}, n), el("div", { class: "mono faint" }, S.custom[n].run.join(" "))),
      el("button", { class: "btn danger", onclick: async () => {
        if (!confirm("Xoá agent " + n + "?")) return;
        try { load(await api("/api/custom", { name: n, delete: true }), true); say("Đã xoá " + n + "."); } catch (x) { say(x.message, true); }
      } }, "Xoá"))))
      : el("p", { class: "empty" }, "Chưa có agent tự thêm."));

  $("agents").replaceChildren(
    el("div", { class: "toolbar" }, el("p", { class: "sub" }, "Rà PATH và hỏi từng CLI danh sách model. Không gọi AI, không tốn token."), rescan),
    el("div", { class: "grid" }, cards), customList, form);
}

function renderTiers() {
  const known = agentsKnown();
  const rolesOf = t => Object.entries(S.role_tiers || {}).filter(([, v]) => v === t).map(([k]) => k);
  const blocks = S.tier_names.map(t => {
    const rows = (draft[t] = draft[t] || []);
    const move = (i, d) => { const j = i + d; [rows[i], rows[j]] = [rows[j], rows[i]]; markDirty(); };
    const roles = rolesOf(t);
    const body = rows.map((r, i) => {
      const [a, m, e] = r, d = S.detected[a];
      const listId = "models-" + t + "-" + i;
      return el("div", { class: "tier-row" + (d ? "" : " missing") },
        el("span", { class: "rank" }, i + 1),
        el("select", { "aria-label": "Agent", onchange: ev => { r[0] = ev.target.value; r[1] = null; r[2] = null; markDirty(); } },
          known.map(k => el("option", { value: k, selected: k === a }, k + (S.detected[k] ? "" : " (không có)")))),
        el("div", {}, el("input", { list: listId, value: m || "", placeholder: "Model mặc định của CLI", "aria-label": "Model", spellcheck: "false",
          oninput: ev => { r[1] = ev.target.value.trim() || null; dirty = true; refreshSaveBar(); } }),
          el("datalist", { id: listId }, ((d && d.models) || []).map(x => el("option", { value: x })))),
        el("select", { "aria-label": "Effort", onchange: ev => { r[2] = ev.target.value || null; markDirty(); } },
          el("option", { value: "" }, "Effort mặc định"), effortsFor(a).map(x => el("option", { value: x, selected: x === e }, x))),
        el("div", { class: "row", style: "flex-wrap:nowrap" },
          el("button", { class: "icon-btn", "aria-label": "Lên", title: "Lên", disabled: i === 0, onclick: () => move(i, -1) }, icon("up")),
          el("button", { class: "icon-btn", "aria-label": "Xuống", title: "Xuống", disabled: i === rows.length - 1, onclick: () => move(i, 1) }, icon("down")),
          el("button", { class: "icon-btn", "aria-label": "Xoá", title: "Xoá", onclick: () => { rows.splice(i, 1); markDirty(); } }, icon("x"))),
        d ? null : el("div", { class: "warn-text" }, "Agent này không có trên máy, auto sẽ bỏ qua."));
    });
    return el("div", { class: "card" },
      el("div", { class: "card-head" },
        el("div", {}, el("h2", {}, t), el("p", { class: "sub" },
          roles.length ? "Role dùng tier này: " : "Chưa role nào dùng tier này (đặt tier: " + t + " trong frontmatter của role).")),
        el("div", { class: "chips" }, roles.map(x => el("span", { class: "chip" }, x)))),
      body.length ? el("div", { class: "tier-rows" }, body) : el("p", { class: "empty" }, "Danh sách trống: auto sẽ báo lỗi với tier này."),
      el("div", { class: "card-body", style: "border-top:1px solid var(--line)" },
        el("button", { class: "btn ghost", onclick: () => { rows.push([known[0], null, null]); markDirty(); } }, icon("plus"), el("span", {}, "Thêm dòng"))));
  });
  $("tiers").replaceChildren(
    el("p", { class: "sub" }, "delegate.py auto --role X thử từ trên xuống. Gặp lỗi quota hoặc login thì chuyển sang dòng kế tiếp; lỗi khác thì dừng và báo."),
    ...blocks,
    el("div", { class: "savebar" }, el("span", { id: "savestatus" }, statusChip()), el("div", { class: "row" },
      el("button", { class: "btn ghost", onclick: async () => {
        try { load(await api("/api/tiers", { tiers: null })); say("Đã về mặc định."); } catch (x) { say(x.message, true); }
      } }, "Về mặc định"),
      el("button", { class: "btn", id: "savebtn", disabled: !dirty, onclick: async () => {
        try { dirty = false; load(await api("/api/tiers", { tiers: draft })); say("Đã lưu thứ tự ưu tiên."); } catch (x) { dirty = true; renderTiers(); say(x.message, true); }
      } }, "Lưu"))));
}

function tok(t) {
  if (!t) return "";
  if (t.credits !== undefined) return t.credits + " credits";
  return short(t.input || 0) + " / " + short(t.output || 0);
}
function renderLog() {
  const L = S.log;
  if (!L.length) {
    $("log").replaceChildren(el("div", { class: "card empty" }, el("h2", {}, "Chưa có lần gọi nào"),
      el("p", { class: "sub", style: "margin-top:6px" }, "Mỗi lần delegate.py chạy trong dự án này sẽ ghi một dòng vào .handoff/log.jsonl.")));
    return;
  }
  const groupBy = key => {
    const g = {};
    for (const r of L) {
      const k = key(r), x = (g[k] = g[k] || { n: 0, err: 0, s: 0, inp: 0, out: 0, cr: 0 });
      x.n++; if (r.exit_code) x.err++; x.s += r.seconds || 0;
      const t = r.tokens || {}; x.inp += t.input || 0; x.out += t.output || 0; x.cr += t.credits || 0;
    }
    return Object.entries(g).sort((a, b) => b[1].n - a[1].n);
  };
  const table = (title, rows) => el("div", { class: "card" }, el("div", { class: "card-head" }, el("h2", {}, title)),
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, ["", "Lần gọi", "Lỗi", "Giây", "Tokens vào", "Tokens ra", "Credits"].map((h, i) => el("th", { class: i ? "num" : null }, h)))),
      el("tbody", {}, rows.map(([k, x]) => el("tr", {},
        el("td", {}, k), el("td", { class: "num" }, x.n),
        el("td", { class: "num" }, x.err ? el("span", { class: "chip bad" }, x.err) : "0"),
        el("td", { class: "num" }, fmt(x.s)), el("td", { class: "num" }, fmt(x.inp)),
        el("td", { class: "num" }, fmt(x.out)), el("td", { class: "num" }, x.cr ? x.cr.toFixed(2) : "–")))))));

  const byAgent = groupBy(r => r.agent);
  const max = Math.max(1, ...byAgent.map(([, x]) => x.inp + x.out));
  const bars = el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h2", {}, "Tokens theo agent"),
      el("div", { class: "legend" }, el("span", {}, el("i", { style: "background:var(--accent)" }), "vào"),
        el("span", {}, el("i", { style: "background:var(--ok)" }), "ra"))),
    el("div", { class: "card-body bars" }, byAgent.map(([k, x]) => el("div", { class: "bar-row" },
      el("strong", {}, k),
      el("div", { class: "bar-track", title: fmt(x.inp) + " vào, " + fmt(x.out) + " ra" },
        el("div", { class: "bar-in", style: "width:" + (x.inp / max * 100) + "%" }),
        el("div", { class: "bar-out", style: "width:" + (x.out / max * 100) + "%" })),
      el("span", { class: "sub", style: "text-align:right" }, x.cr ? x.cr.toFixed(2) + " credits" : short(x.inp + x.out) + " · " + x.n + " lần")))));

  const recent = L.slice(-50).reverse().map(r => el("tr", { class: r.exit_code ? "failed" : "" },
    el("td", { class: "faint", style: "white-space:nowrap" }, (r.ts || "").replace("T", " ")),
    el("td", {}, el("strong", {}, r.agent), r.tries > 1 ? el("span", { class: "chip warn", style: "margin-left:6px" }, "lần " + r.tries) : null),
    el("td", { class: "mono" }, r.model || el("span", { class: "faint" }, "mặc định")),
    el("td", {}, r.effort || el("span", { class: "faint" }, "–")),
    el("td", {}, r.role ? el("span", { class: "chip" }, r.role) : el("span", { class: "faint" }, "–")),
    el("td", { class: "num" }, r.seconds),
    el("td", {}, r.exit_code ? el("span", { class: "chip bad" }, "exit " + r.exit_code) : el("span", { class: "chip ok" }, "ok")),
    el("td", { class: "num" }, tok(r.tokens)),
    el("td", { class: "sub", style: "max-width:280px" }, r.error || "")));
  $("log").replaceChildren(bars,
    el("div", { class: "two" }, table("Theo agent / model", groupBy(r => r.agent + " · " + (r.model || "mặc định"))),
      table("Theo role", groupBy(r => r.role || "(không role)"))),
    el("div", { class: "card" }, el("div", { class: "card-head" }, el("h2", {}, "50 lần gọi gần nhất")),
      el("div", { class: "table-wrap" }, el("table", {},
        el("thead", {}, el("tr", {}, ["Thời điểm", "Agent", "Model", "Effort", "Role", "Giây", "Kết quả", "Tokens vào/ra", "Lỗi"]
          .map((h, i) => el("th", { class: i === 5 || i === 7 ? "num" : null }, h)))),
        el("tbody", {}, recent)))));
}

document.querySelectorAll("[data-tab]").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll("[data-tab]").forEach(x => x.setAttribute("aria-selected", String(x === b)));
  for (const id of ["agents", "tiers", "log"]) $(id).hidden = id !== b.dataset.tab;
}));
window.addEventListener("beforeunload", e => { if (dirty) { e.preventDefault(); e.returnValue = ""; } });
api("/api/state").then(s => load(s)).catch(x => say(x.message, true));
</script>
</body>
</html>
"""

if __name__ == "__main__":
    sys.exit(main())
