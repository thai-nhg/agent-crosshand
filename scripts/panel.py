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
    """Plain-text summary of state() for the terminal (/aio-overview)."""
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
  --bg: #f5f6f8; --surface: #ffffff; --surface-2: #f0f2f5; --text: #151821; --muted: #545b69; --faint: #6b7280;
  --line: #e3e6eb; --line-strong: #d2d6de;
  --accent: #4f46e5; --accent-hover: #4338ca; --accent-soft: #eef0ff; --accent-text: #ffffff;
  --ok: #15803d; --ok-soft: #e7f6ec; --bad: #c62828; --bad-soft: #fdecec; --warn: #a16207; --warn-soft: #fdf5e1;
  --shadow: 0 1px 2px rgba(16, 24, 40, .04), 0 1px 3px rgba(16, 24, 40, .06);
  --shadow-lg: 0 8px 24px rgba(16, 24, 40, .14);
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
    --ok: #4ade80; --ok-soft: #12291b; --bad: #f87171; --bad-soft: #351718; --warn: #fbbf24; --warn-soft: #33270c;
    --shadow: 0 0 0 1px rgba(255, 255, 255, .02); --shadow-lg: 0 8px 28px rgba(0, 0, 0, .55);
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --bg: #0e1015; --surface: #161920; --surface-2: #1d2129; --text: #e7e9ee; --muted: #a7adba; --faint: #8b93a1;
  --line: #272c36; --line-strong: #343a46;
  --accent: #8b8df9; --accent-hover: #a3a5fb; --accent-soft: #24264a; --accent-text: #0e1015;
  --ok: #4ade80; --ok-soft: #12291b; --bad: #f87171; --bad-soft: #351718; --warn: #fbbf24; --warn-soft: #33270c;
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
.logo { width: 26px; height: 26px; border-radius: 7px; background: var(--accent); color: var(--accent-text); display: grid; place-items: center; }
.logo svg { width: 16px; height: 16px; }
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
.theme button { padding: 5px 8px; }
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

footer.foot { margin-top: 28px; display: flex; gap: 6px 18px; flex-wrap: wrap; color: var(--faint); font-size: 12px; }
footer.foot code { color: var(--muted); }

/* toast */
#toast { position: fixed; left: 50%; bottom: 20px; transform: translate(-50%, 16px); opacity: 0; pointer-events: none; z-index: var(--z-toast);
  background: var(--text); color: var(--bg); padding: 8px 16px; border-radius: 999px; font-size: 13px; font-weight: 500; box-shadow: var(--shadow-lg);
  transition: opacity .2s, transform .2s cubic-bezier(.22, 1, .36, 1); max-width: calc(100vw - 32px); }
#toast.show { opacity: 1; transform: translate(-50%, 0); }
#toast.bad { background: var(--bad); color: #fff; }

@media (max-width: 760px) {
  .top .tabs { order: 3; width: 100%; margin-right: 0; }
  .top .tabs button { flex: 1; justify-content: center; }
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
  .two { grid-template-columns: 1fr; }
}
@media (prefers-reduced-motion: reduce) { *, *::before { transition: none !important; animation: none !important; } }
</style>
</head>
<body>
<main>
  <header class="top">
    <h1><span class="logo" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="19" r="2.5"/><circle cx="19" cy="19" r="2.5"/><path d="M12 7.5v4M12 11.5l-5.5 5.5M12 11.5l5.5 5.5"/></svg></span>Agent Panel</h1>
    <nav class="seg tabs" role="tablist" aria-label="Mục">
      <button role="tab" data-tab="agents" aria-selected="true">Agents <span class="count" id="count-agents"></span></button>
      <button role="tab" data-tab="tiers" aria-selected="false">Ưu tiên <span class="count" id="count-tiers"></span></button>
      <button role="tab" data-tab="log" aria-selected="false">Log <span class="count" id="count-log"></span></button>
    </nav>
    <div class="seg theme" role="radiogroup" aria-label="Giao diện">
      <button role="radio" data-theme-set="auto" aria-checked="true" title="Theo hệ thống" aria-label="Theo hệ thống"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg></button>
      <button role="radio" data-theme-set="light" aria-checked="false" title="Sáng" aria-label="Sáng"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg></button>
      <button role="radio" data-theme-set="dark" aria-checked="false" title="Tối" aria-label="Tối"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg></button>
    </div>
  </header>

  <section id="agents" class="stack" role="tabpanel"></section>
  <section id="tiers" class="stack" role="tabpanel" hidden></section>
  <section id="log" class="stack" role="tabpanel" hidden></section>
  <footer class="foot" id="paths"></footer>
</main>
<div id="toast" role="status" aria-live="polite"></div>
<script>
let S = null, draft = null, dirty = false;
const openModels = new Set();
const $ = id => document.getElementById(id);
const SVG = {
  up: '<path d="M12 19V5M5 12l7-7 7 7"/>', down: '<path d="M12 5v14M19 12l-7 7-7-7"/>', x: '<path d="M18 6 6 18M6 6l12 12"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-2.6-6.4M21 4v5h-5"/>', plus: '<path d="M12 5v14M5 12h14"/>',
  chev: '<path d="m6 9 6 6 6-6"/>', undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>',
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
  const r = await fetch(path + location.search, body === undefined ? {} :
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
const fmt = n => Math.round(n).toLocaleString("vi-VN");
const short = n => n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(Math.round(n));
const dur = s => s < 60 ? fmt(s) + " giây" : s < 3600 ? (s / 60).toFixed(1) + " phút" : (s / 3600).toFixed(1) + " giờ";
function agentsKnown() { return [...S.builtin, ...Object.keys(S.custom)]; }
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

function render() {
  $("paths").replaceChildren(
    el("span", { title: S.config_path }, "Cấu hình ", el("code", {}, S.config_path)),
    el("span", { title: S.log_path }, "Log ", el("code", {}, S.log_path)));
  const found = Object.keys(S.detected).length, errs = S.log.filter(r => r.exit_code).length;
  $("count-agents").textContent = found + "/" + agentsKnown().length;
  $("count-log").textContent = S.log.length || "";
  $("count-log").className = "count" + (errs ? " bad" : "");
  renderAgents(); renderTiers(); renderLog();
}

/* agents */
function agentRow(a) {
  const d = S.detected[a], custom = !!S.custom[a];
  const tag = custom ? el("span", { class: "chip accent" }, "tự thêm") : null;
  const del = custom ? el("button", { class: "btn danger", title: "Xoá agent " + a, onclick: async e => {
    if (!confirm("Xoá agent " + a + "?")) return;
    await busy(e.currentTarget, async () => { openModels.delete(a); load(await api("/api/custom", { name: a, delete: true }), true); say("Đã xoá " + a + "."); });
  } }, "Xoá") : null;
  if (!d) return el("div", { class: "item" }, el("div", { class: "agent-row off" },
    el("span", { class: "dot off" }), el("span", { class: "name" }, a, tag), el("span", { class: "path" }, "không có trên máy"),
    el("span", { class: "efforts" }), el("span", { class: "row" }, del)));
  const n = d.models.length, open = openModels.has(a);
  const toggle = n ? el("button", { class: "btn quiet", "aria-expanded": String(open), onclick: () => {
    open ? openModels.delete(a) : openModels.add(a); renderAgents();
  } }, n + " model", icon("chev")) : el("span", { class: "chip warn" }, "0 model");
  return el("div", { class: "item" },
    el("div", { class: "agent-row" },
      el("span", { class: "dot" + (d.error ? " err" : "") }),
      el("span", { class: "name" }, a, tag),
      el("span", { class: "path mono", title: d.bin }, d.bin),
      el("span", { class: "chips efforts", title: d.efforts ? "Effort" : "Không rà được effort, dùng mặc định" },
        effortsFor(a).map(x => el("span", { class: "chip" + (d.efforts ? "" : " guess") }, x))),
      el("span", { class: "row", style: "flex-wrap:nowrap; gap:2px" }, toggle, del)),
    open || d.error || (d.ping && d.ping !== "ok") ? el("div", { class: "agent-extra" },
      d.error ? el("div", { class: "note bad" }, d.error) : null,
      d.ping && d.ping !== "ok" ? el("div", { class: "note bad" }, "ping: " + d.ping) : null,
      open ? el("div", { class: "chips models" }, d.models.map(m => el("span", { class: "chip mono" }, m))) : null) : null);
}

function addForm() {
  const f = {};
  const area = (k, label, ph) => el("label", { class: "field" }, label,
    f[k] = el("textarea", { spellcheck: "false", rows: 2, placeholder: ph }));
  const submit = el("button", { class: "btn", type: "submit" }, icon("plus"), "Thêm agent");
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
        el("label", { class: "field" }, el("span", {}, "Tên ", el("span", { class: "req", "aria-hidden": "true" }, "*")),
          f.name = el("input", { maxlength: 30, spellcheck: "false", autocomplete: "off", required: true, pattern: "[a-z0-9][a-z0-9_\\-]*", placeholder: "mycli",
            title: "Chữ thường, số, - hoặc _" })),
        el("label", { class: "field" }, el("span", {}, "Lệnh chạy ", el("span", { class: "req", "aria-hidden": "true" }, "*")),
          f.run = el("textarea", { spellcheck: "false", rows: 3, required: true, placeholder: "mycli\n-p\n{brief}" }))),
      el("div", { class: "add-opt" },
        el("span", { class: "group-label" }, "Tuỳ chọn"),
        el("div", { class: "form-grid" },
          area("read_only_args", "Chỉ đọc", "--read-only"),
          area("write_args", "Cho phép ghi", "--allow-write"),
          area("model_args", "Model", "--model\n{model}"),
          area("effort_args", "Effort", "--effort\n{effort}"),
          area("models_cmd", "Lệnh liệt kê model", "mycli\nmodels")))),
    el("div", { class: "add-foot" },
      el("span", { class: "sub" }, "Mỗi dòng một tham số. Kit không kiểm chứng được chế độ chỉ đọc của agent tự thêm."),
      submit));
  return el("details", { class: "add", id: "add" },
    el("summary", { class: "btn ghost" }, icon("plus"), "Thêm agent khác"), form);
}

function renderAgents() {
  const rescan = el("button", { class: "btn ghost", title: "Rà PATH và danh sách model. Không gọi AI.", onclick: e =>
    busy(e.currentTarget, async () => { load(await api("/api/probe", {}), true); say("Đã rà lại."); }) }, icon("refresh"), "Rà lại");
  const form = $("add") || addForm();  // keep a half-filled form across re-renders
  $("agents").replaceChildren(
    el("div", { class: "toolbar" }, el("h2", {}, Object.keys(S.detected).length + " / " + agentsKnown().length + " agent trên máy"), rescan),
    el("div", { class: "card list" }, agentsKnown().map(agentRow)),
    form);
}

/* tiers */
function modelControl(r, d) {
  const models = (d && d.models) || [];
  if (!models.length) return el("input", { value: r[1] || "", placeholder: "model mặc định", "aria-label": "Model", spellcheck: "false",
    oninput: ev => { r[1] = ev.target.value.trim() || null; dirty = true; showSaveBar(); } });
  const opts = r[1] && !models.includes(r[1]) ? [r[1], ...models] : models;
  return el("select", { "aria-label": "Model", onchange: ev => { r[1] = ev.target.value || null; markDirty(); } },
    el("option", { value: "" }, "model mặc định"), opts.map(x => el("option", { value: x, selected: x === r[1] }, x)));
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
          known.map(k => el("option", { value: k, selected: k === a }, k + (S.detected[k] ? "" : " (không có)")))),
        modelControl(r, d),
        el("select", { "aria-label": "Effort", onchange: ev => { r[2] = ev.target.value || null; markDirty(); } },
          el("option", { value: "" }, "effort mặc định"), effortsFor(a).map(x => el("option", { value: x, selected: x === e }, x))),
        el("div", { class: "moves" },
          el("button", { class: "icon-btn", "aria-label": "Lên", title: "Lên", disabled: i === 0, onclick: () => move(i, -1) }, icon("up")),
          el("button", { class: "icon-btn", "aria-label": "Xuống", title: "Xuống", disabled: i === rows.length - 1, onclick: () => move(i, 1) }, icon("down")),
          el("button", { class: "icon-btn x", "aria-label": "Bỏ dòng", title: "Bỏ dòng", onclick: () => { rows.splice(i, 1); markDirty(); } }, icon("x"))),
        d ? null : el("div", { class: "warn-text" }, "Không có trên máy, auto sẽ bỏ qua."));
    });
    return el("div", { class: "card" },
      el("div", { class: "card-head" },
        el("h2", {}, t),
        el("span", { class: "roles grow", title: roles.join(", ") }, roles.length ? roles.join(", ") : "chưa role nào dùng"),
        el("button", { class: "btn quiet", onclick: () => { rows.push([known.find(k => S.detected[k]) || known[0], null, null]); markDirty(); } }, icon("plus"), "Thêm")),
      body.length ? el("div", { class: "list" }, body) : el("p", { class: "empty" }, "Trống: auto sẽ báo lỗi với tier này."));
  });
  $("tiers").replaceChildren(
    el("div", { class: "toolbar" },
      el("p", { class: "sub" }, "auto thử từ trên xuống, gặp lỗi quota hoặc login thì sang dòng kế."),
      S.tiers ? el("button", { class: "btn quiet", title: "Bỏ danh sách đã sửa, dùng thứ tự rà được", onclick: async e => {
        if (!confirm("Bỏ danh sách đã sửa và về mặc định?")) return;
        await busy(e.currentTarget, async () => { dirty = false; load(await api("/api/tiers", { tiers: null })); say("Đã về mặc định."); });
      } }, icon("undo"), "Về mặc định") : null),
    ...blocks,
    el("div", { class: "savebar", id: "savebar", hidden: !dirty },
      el("span", { class: "sub" }, "Chưa lưu"),
      el("div", { class: "row" },
        el("button", { class: "btn quiet", onclick: () => { draft = saved(); dirty = false; renderTiers(); } }, "Huỷ"),
        el("button", { class: "btn", onclick: e => busy(e.currentTarget, async () => {
          const st = await api("/api/tiers", { tiers: draft }); dirty = false; load(st); say("Đã lưu.");
        }) }, "Lưu"))));
}

/* log */
function tok(t) {
  if (!t) return el("span", { class: "faint" }, "–");
  if (t.credits !== undefined) return t.credits + " credits";
  return short(t.input || 0) + " / " + short(t.output || 0);
}
function renderLog() {
  const L = S.log;
  if (!L.length) {
    $("log").replaceChildren(el("div", { class: "card empty" }, el("h2", {}, "Chưa có lần gọi nào"),
      el("p", { class: "sub", style: "margin-top:4px" }, "delegate.py ghi mỗi lần gọi vào ", el("code", {}, ".handoff/log.jsonl"), ".")));
    return;
  }
  let tin = 0, tout = 0, secs = 0, credits = 0;
  for (const r of L) { const t = r.tokens || {}; tin += t.input || 0; tout += t.output || 0; credits += t.credits || 0; secs += r.seconds || 0; }
  const errs = L.filter(r => r.exit_code).length;
  const stat = (v, label, cls) => el("div", { class: "stat" + (cls ? " " + cls : "") }, el("b", {}, v), el("span", {}, label));
  const stats = el("div", { class: "stats" },
    stat(fmt(L.length), "lần gọi"),
    errs ? stat(fmt(errs), "lỗi", "bad") : null,
    el("div", { class: "stat", title: fmt(tin) + " input, " + fmt(tout) + " output" }, el("b", {}, short(tin + tout)),
      el("span", {}, "tokens (" + short(tin) + " input / " + short(tout) + " output)")),
    credits ? stat(credits.toFixed(2), "credits") : null,
    stat(dur(secs), "tổng, " + (secs / L.length).toFixed(1) + " giây/lần"));

  const groupBy = key => {
    const g = {};
    for (const r of L) {
      const k = key(r), x = (g[k] = g[k] || { n: 0, err: 0, s: 0, t: 0, cr: 0 });
      x.n++; if (r.exit_code) x.err++; x.s += r.seconds || 0;
      const t = r.tokens || {}; x.t += (t.input || 0) + (t.output || 0); x.cr += t.credits || 0;
    }
    return Object.entries(g).sort((a, b) => b[1].n - a[1].n);
  };
  const table = (title, rows) => {
    const max = Math.max(1, ...rows.map(([, x]) => x.t));
    return el("div", { class: "card" }, el("div", { class: "card-head" }, el("h2", {}, title)),
      el("div", { class: "table-wrap" }, el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, ""), el("th", { class: "num" }, "Lần"), el("th", { class: "num" }, "Giây TB"), el("th", { class: "num" }, "Tokens"))),
        el("tbody", {}, rows.map(([k, x]) => el("tr", {},
          el("td", {}, k, x.err ? el("span", { class: "chip bad", style: "margin-left:6px" }, x.err + " lỗi") : null),
          el("td", { class: "num" }, x.n),
          el("td", { class: "num" }, (x.s / x.n).toFixed(1)),
          el("td", { class: "num" }, x.cr ? x.cr.toFixed(2) + " credits" :
            el("span", { class: "tokbar", title: fmt(x.t) }, short(x.t), el("i", { style: "--w:" + (x.t / max * 100) + "%" })))))))));
  };

  const recent = L.slice(-50).reverse().flatMap(r => {
    const row = el("tr", {},
      el("td", { class: "when", title: r.ts || "" }, (r.ts || "").replace("T", " ").slice(0, 16)),
      el("td", {}, el("strong", {}, r.agent), r.tries > 1 ? el("span", { class: "chip warn", style: "margin-left:6px" }, "lần " + r.tries) : null),
      el("td", { class: r.model ? "mono" : "faint" }, r.model || "mặc định"),
      el("td", { class: r.effort ? "" : "faint" }, r.effort || "–"),
      el("td", { class: r.role ? "" : "faint" }, r.role || "–"),
      el("td", { class: "num" }, r.seconds),
      el("td", { class: "num" }, tok(r.tokens)),
      el("td", {}, r.exit_code ? el("span", { class: "chip bad" }, "exit " + r.exit_code) : el("span", { class: "chip ok" }, "ok")));
    return r.error ? [row, el("tr", { class: "err-detail" }, el("td", { colspan: 8 }, r.error))] : [row];
  });
  $("log").replaceChildren(stats,
    el("div", { class: "two" }, table("Theo agent / model", groupBy(r => r.agent + " · " + (r.model || "mặc định"))),
      table("Theo role", groupBy(r => r.role || "(không role)"))),
    el("div", { class: "card" }, el("div", { class: "card-head" }, el("h2", {}, "Gần nhất"), el("span", { class: "faint" }, Math.min(50, L.length) + " lần")),
      el("div", { class: "table-wrap" }, el("table", {},
        el("thead", {}, el("tr", {}, ["Lúc", "Agent", "Model", "Effort", "Role", "Giây", "Input / output", ""]
          .map((h, i) => el("th", { class: i === 5 || i === 6 ? "num" : null }, h)))),
        el("tbody", {}, recent)))));
}

/* tabs: remembered in the URL hash (the token stays in the query string) */
function showTab(id) {
  if (!["agents", "tiers", "log"].includes(id)) id = "agents";
  document.querySelectorAll("[data-tab]").forEach(x => x.setAttribute("aria-selected", String(x.dataset.tab === id)));
  for (const s of ["agents", "tiers", "log"]) $(s).hidden = s !== id;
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
