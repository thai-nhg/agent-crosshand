"""Local panel: agents/models found on this machine, the tier priority list, and the call log.

Usage: uv run <path>/panel.py [--port N] [--no-browser]   (run it from the project root to see its log)
Serves on 127.0.0.1 only, behind a random token in the URL. Ctrl+C stops it.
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
            "config_path": str(delegate.CONFIG), "log_path": str(delegate.ROOT / ".handoff" / "log.jsonl")}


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
            if not self.allowed():
                return self.send(403, {"error": "forbidden"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self.send(413, {"error": "body too large"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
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

    return http.server.HTTPServer(("127.0.0.1", port), Handler)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--no-browser", action="store_true")
    a = p.parse_args()
    if not delegate.CONFIG.exists():
        print("No agents.json yet: probing this machine first...")
        probe.probe()
    token = secrets.token_urlsafe(16)
    server = make_server(token, a.port)
    url = f"http://127.0.0.1:{server.server_port}/?t={token}"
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
<style>
:root {
  --bg: #f7f7f5; --surface: #ffffff; --text: #1d1d1b; --muted: #6b6b66; --line: #e3e3de;
  --accent: #2f5fd0; --accent-text: #ffffff; --bad: #b42318; --bad-bg: #fdecea; --ok: #1f7a3a; --chip: #eef0f4;
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #161615; --surface: #1f1f1d; --text: #ececea; --muted: #a3a39d; --line: #33332f;
    --accent: #7aa2ff; --accent-text: #0d1424; --bad: #ff8a80; --bad-bg: #3a1d1b; --ok: #6fd08c; --chip: #2a2c31; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text); font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 1100px; margin: 0 auto; padding: 20px 16px 48px; }
h1 { font-size: 20px; margin: 0 0 4px; }
h2 { font-size: 16px; margin: 24px 0 8px; }
.sub { color: var(--muted); font-size: 12px; word-break: break-all; }
nav { display: flex; gap: 4px; margin: 16px 0; border-bottom: 1px solid var(--line); }
nav button { background: none; border: 0; border-bottom: 2px solid transparent; padding: 8px 12px; color: var(--muted); font: inherit; cursor: pointer; }
nav button[aria-selected="true"] { color: var(--text); border-bottom-color: var(--accent); font-weight: 600; }
.card { background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 12px; overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }
th { color: var(--muted); font-weight: 500; font-size: 12px; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
button.btn { background: var(--accent); color: var(--accent-text); border: 0; border-radius: 6px; padding: 6px 12px; font: inherit; cursor: pointer; }
button.ghost { background: none; color: var(--text); border: 1px solid var(--line); border-radius: 6px; padding: 4px 8px; font: inherit; cursor: pointer; }
button:disabled { opacity: .5; cursor: default; }
select, input, textarea { background: var(--surface); color: var(--text); border: 1px solid var(--line); border-radius: 6px; padding: 4px 6px; font: inherit; max-width: 100%; }
textarea { width: 100%; min-height: 56px; font-family: ui-monospace, Consolas, monospace; font-size: 12px; }
.chip { display: inline-block; background: var(--chip); border-radius: 999px; padding: 1px 8px; font-size: 12px; margin: 1px; }
.bad { color: var(--bad); }
.badrow { background: var(--bad-bg); }
.ok { color: var(--ok); }
.row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 8px; }
.msg { margin: 8px 0; min-height: 20px; }
details summary { cursor: pointer; color: var(--muted); }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
</style>
</head>
<body>
<main>
  <h1>Agent Panel</h1>
  <div class="sub" id="paths"></div>
  <nav role="tablist">
    <button role="tab" data-tab="agents" aria-selected="true">Agents</button>
    <button role="tab" data-tab="tiers" aria-selected="false">Ưu tiên</button>
    <button role="tab" data-tab="log" aria-selected="false">Log</button>
  </nav>
  <div class="msg" id="msg" role="status"></div>
  <section id="agents"></section>
  <section id="tiers" hidden></section>
  <section id="log" hidden></section>
</main>
<script>
let S = null, draft = null;
const $ = id => document.getElementById(id);
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined) e.append(k instanceof Node ? k : String(k));
  return e;
}
function say(text, bad) { const m = $("msg"); m.textContent = text; m.className = "msg " + (bad ? "bad" : "ok"); }
async function api(path, body) {
  const r = await fetch(path + location.search, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}
function agentsKnown() { return [...S.builtin, ...Object.keys(S.custom)]; }
function effortsFor(a) { return (S.detected[a] && S.detected[a].efforts) || S.efforts; }
function load(st) { S = st; draft = JSON.parse(JSON.stringify(S.tiers || S.defaults)); render(); }

function render() {
  $("paths").textContent = "Cấu hình: " + S.config_path + "  ·  Log: " + S.log_path;
  renderAgents(); renderTiers(); renderLog();
}

function renderAgents() {
  const rows = agentsKnown().map(a => {
    const d = S.detected[a];
    if (!d) return el("tr", {}, el("td", {}, a), el("td", { colspan: 4, class: "bad" },
      S.custom[a] ? "chưa tìm thấy trên PATH (bấm Rà lại)" : "không tìm thấy trên máy"));
    const models = d.models.length ? el("details", {}, el("summary", {}, d.models.length + " model"),
      d.models.map(m => el("span", { class: "chip" }, m))) : el("span", { class: "bad" }, "không lấy được model");
    const note = d.error ? el("span", { class: "bad" }, d.error) :
      d.ping ? el("span", { class: d.ping === "ok" ? "ok" : "bad" }, "ping: " + d.ping) : "";
    return el("tr", {}, el("td", {}, el("strong", {}, a), S.custom[a] ? el("span", { class: "chip" }, "custom") : ""),
      el("td", {}, models), el("td", {}, d.efforts ? d.efforts.join(", ") : el("span", { class: "sub" }, "không rà được, dùng " + S.efforts.join(", "))),
      el("td", { class: "sub" }, d.bin), el("td", {}, note));
  });
  const rescan = el("button", { class: "btn", onclick: async e => {
    e.target.disabled = true; say("Đang rà máy...");
    try { load(await api("/api/probe", {})); say("Đã rà lại."); } catch (x) { say(x.message, true); }
    e.target.disabled = false;
  } }, "Rà lại");

  const f = {};
  const field = (k, label, ph) => el("label", {}, label, el("br"), f[k] = el("textarea", { placeholder: ph }));
  const form = el("div", { class: "card" },
    el("p", { class: "bad" }, "Kit không kiểm chứng được chế độ chỉ-đọc của agent tự thêm. Hãy chắc rằng tham số read-only là đúng."),
    el("div", { class: "row" }, el("label", {}, "Tên ", f.name = el("input", { placeholder: "kimi", maxlength: 30 }))),
    el("div", { class: "grid" },
      field("run", "Lệnh chạy (mỗi dòng 1 tham số, có {brief})", "kimi\n-p\n{brief}"),
      field("read_only_args", "Tham số chỉ đọc", "--read-only"),
      field("write_args", "Tham số cho phép ghi (trống = không hỗ trợ --write)", ""),
      field("model_args", "Tham số model ({model})", "--model\n{model}"),
      field("effort_args", "Tham số effort ({effort})", ""),
      field("models_cmd", "Lệnh liệt kê model (tuỳ chọn)", "kimi\nmodels")),
    el("p", {}, el("button", { class: "btn", onclick: async () => {
      const lines = k => f[k].value.split("\n").map(s => s.trim()).filter(Boolean);
      const spec = {}; for (const k of ["run", "read_only_args", "write_args", "model_args", "effort_args", "models_cmd"]) spec[k] = lines(k);
      try { load(await api("/api/custom", { name: f.name.value.trim(), spec })); await api("/api/probe", {}).then(load); say("Đã thêm " + f.name.value + "."); }
      catch (x) { say(x.message, true); }
    } }, "Thêm agent")));
  const customList = Object.keys(S.custom).map(n => el("div", { class: "row" }, el("code", {}, n + ": " + S.custom[n].run.join(" ")),
    el("button", { class: "ghost", onclick: async () => {
      if (!confirm("Xoá agent " + n + "?")) return;
      try { load(await api("/api/custom", { name: n, delete: true })); say("Đã xoá " + n + "."); } catch (x) { say(x.message, true); }
    } }, "Xoá")));
  $("agents").replaceChildren(
    el("div", { class: "row" }, rescan, el("span", { class: "sub" }, "Rà PATH và hỏi từng CLI danh sách model; không gọi AI.")),
    el("div", { class: "card", style: "margin-top:8px" }, el("table", {},
      el("thead", {}, el("tr", {}, ["Agent", "Model", "Effort", "Đường dẫn", "Ghi chú"].map(h => el("th", {}, h)))),
      el("tbody", {}, rows))),
    el("h2", {}, "Agent tự thêm"), ...(customList.length ? customList : [el("p", { class: "sub" }, "Chưa có.")]),
    el("h2", {}, "Thêm agent mà máy không tự rà ra"), form);
}

function renderTiers() {
  const known = agentsKnown();
  const blocks = S.tier_names.map(t => {
    const rows = (draft[t] = draft[t] || []);
    const move = (i, d) => { const j = i + d; if (j < 0 || j >= rows.length) return; [rows[i], rows[j]] = [rows[j], rows[i]]; renderTiers(); };
    const body = rows.map((r, i) => {
      const [a, m, e] = r, d = S.detected[a];
      const listId = "models-" + t + "-" + i;
      const agentSel = el("select", { "aria-label": "agent", onchange: ev => { r[0] = ev.target.value; r[1] = null; r[2] = null; renderTiers(); } },
        known.map(k => el("option", { value: k, selected: k === a }, k)));
      const modelIn = el("input", { list: listId, value: m || "", placeholder: "mặc định của CLI", "aria-label": "model",
        oninput: ev => { r[1] = ev.target.value.trim() || null; } });
      const effSel = el("select", { "aria-label": "effort", onchange: ev => { r[2] = ev.target.value || null; } },
        el("option", { value: "" }, "(mặc định)"), effortsFor(a).map(x => el("option", { value: x, selected: x === e }, x)));
      return el("tr", { class: d ? "" : "badrow" }, el("td", { class: "num" }, i + 1),
        el("td", {}, agentSel, d ? "" : el("div", { class: "bad" }, "không có trên máy, sẽ bị bỏ qua")),
        el("td", {}, modelIn, el("datalist", { id: listId }, ((d && d.models) || []).map(x => el("option", { value: x })))),
        el("td", {}, effSel),
        el("td", {}, el("div", { class: "row" },
          el("button", { class: "ghost", "aria-label": "lên", onclick: () => move(i, -1) }, "↑"),
          el("button", { class: "ghost", "aria-label": "xuống", onclick: () => move(i, 1) }, "↓"),
          el("button", { class: "ghost", "aria-label": "xoá", onclick: () => { rows.splice(i, 1); renderTiers(); } }, "✕"))));
    });
    return el("div", {}, el("h2", {}, t),
      el("div", { class: "card" }, el("table", {},
        el("thead", {}, el("tr", {}, ["#", "Agent", "Model", "Effort", ""].map(h => el("th", {}, h)))), el("tbody", {}, body)),
        el("p", {}, el("button", { class: "ghost", onclick: () => { rows.push([known[0], null, null]); renderTiers(); } }, "+ Thêm"))));
  });
  $("tiers").replaceChildren(
    el("p", {}, S.tiers ? el("span", { class: "chip" }, "Đang dùng danh sách bạn đã sửa")
      : el("span", { class: "chip" }, "Đang dùng mặc định (từ các agent rà được)")),
    el("p", { class: "sub" }, "delegate.py auto --role X thử từ trên xuống; gặp lỗi quota/login thì sang dòng kế tiếp. requirement/architecture dùng tier deep, các role khác dùng standard."),
    ...blocks,
    el("p", { class: "row" },
      el("button", { class: "btn", onclick: async () => {
        try { load(await api("/api/tiers", { tiers: draft })); say("Đã lưu."); } catch (x) { say(x.message, true); }
      } }, "Lưu"),
      el("button", { class: "ghost", onclick: async () => {
        try { load(await api("/api/tiers", { tiers: null })); say("Đã về mặc định."); } catch (x) { say(x.message, true); }
      } }, "Về mặc định")));
}

function tok(t) {
  if (!t) return "";
  if (t.credits !== undefined) return t.credits + " credits";
  return (t.input || 0).toLocaleString() + " in / " + (t.output || 0).toLocaleString() + " out";
}
function renderLog() {
  const L = S.log;
  if (!L.length) { $("log").replaceChildren(el("p", { class: "sub" }, "Chưa có lần gọi nào trong dự án này.")); return; }
  const group = key => {
    const g = {};
    for (const r of L) {
      const k = key(r), x = (g[k] = g[k] || { n: 0, err: 0, s: 0, inp: 0, out: 0, cr: 0 });
      x.n++; if (r.exit_code) x.err++; x.s += r.seconds || 0;
      const t = r.tokens || {}; x.inp += t.input || 0; x.out += t.output || 0; x.cr += t.credits || 0;
    }
    return el("div", { class: "card" }, el("table", {},
      el("thead", {}, el("tr", {}, ["", "Lần gọi", "Lỗi", "Giây", "Tokens in", "Tokens out", "Credits"].map((h, i) => el("th", { class: i ? "num" : null }, h)))),
      el("tbody", {}, Object.entries(g).sort((a, b) => b[1].n - a[1].n).map(([k, x]) => el("tr", {},
        el("td", {}, k), el("td", { class: "num" }, x.n), el("td", { class: "num" + (x.err ? " bad" : "") }, x.err),
        el("td", { class: "num" }, Math.round(x.s)), el("td", { class: "num" }, x.inp.toLocaleString()),
        el("td", { class: "num" }, x.out.toLocaleString()), el("td", { class: "num" }, x.cr ? x.cr.toFixed(2) : ""))))));
  };
  const recent = L.slice(-50).reverse().map(r => el("tr", { class: r.exit_code ? "badrow" : "" },
    el("td", {}, (r.ts || "").replace("T", " ")), el("td", {}, r.agent), el("td", {}, r.model || ""), el("td", {}, r.effort || ""),
    el("td", {}, r.role || ""), el("td", { class: "num" }, r.seconds), el("td", { class: "num" }, r.exit_code),
    el("td", {}, tok(r.tokens)), el("td", { class: "bad" }, r.error || "")));
  $("log").replaceChildren(
    el("h2", {}, "Theo agent / model"), group(r => r.agent + " · " + (r.model || "mặc định")),
    el("h2", {}, "Theo role"), group(r => r.role || "(không role)"),
    el("h2", {}, "50 lần gọi gần nhất"),
    el("div", { class: "card" }, el("table", {},
      el("thead", {}, el("tr", {}, ["Thời điểm", "Agent", "Model", "Effort", "Role", "Giây", "Exit", "Tokens", "Lỗi"].map((h, i) => el("th", { class: i === 5 || i === 6 ? "num" : null }, h)))),
      el("tbody", {}, recent))));
}

document.querySelectorAll("nav button").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll("nav button").forEach(x => x.setAttribute("aria-selected", x === b));
  for (const id of ["agents", "tiers", "log"]) $(id).hidden = id !== b.dataset.tab;
}));
api("/api/state").then(load).catch(x => say(x.message, true));
</script>
</body>
</html>
"""

if __name__ == "__main__":
    sys.exit(main())
