"""Run one headless agent CLI and print only its answer. Read-only unless --write.

Usage: uv run <path>/delegate.py <auto|agy|codex|kiro|copilot|custom> "<brief>" [--write] [--model <id>]
       [--effort <lvl>] [--session <id>] [--role <name>] [--diff] [--timeout <s>] [--json] [--list-roles]
`auto` picks the agent from the role's tier (deep|standard|fast) using this machine's tier list in
~/.ai-orchestration/agents.json (written by probe.py, edited in panel.py); on a quota/login error it moves on
to the next entry. Custom agents are added there too.
Runs in the current directory (the project root). The answer ends with a `session: <id>` line;
pass it back as --session to continue that conversation instead of starting a new one.
For agy without --model, a quota error is retried once on AGY_FALLBACK_MODEL (separate quota pool).
--role points the worker at a role file (installed: .claude/AI_ORCHESTRATION/; kit repo: AI_ORCHESTRATION/).
--list-roles prints the available role names and files.
--diff appends the changed files (git diff HEAD + untracked) to the brief, minus secret-looking files.
Every call appends one line {ts, agent, model, seconds, tokens, ...} to .handoff/log.jsonl (never the brief).
--write takes .handoff/write.lock so only one worker writes at a time.
--json prints {agent, model, seconds, exit_code, session, tokens, answer, error}.
"""
import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path.cwd()
READ_FIRST = " Đọc AGENTS.md và .handoff/STATE.md trước nếu có."
RULES = (" Mỗi phát hiện ghi file:line, cách đã kiểm chứng và độ chắc chắn (cao/trung bình/thấp);"
         " với hành vi framework/thư viện, đọc tài liệu hoặc mã nguồn local (vd node_modules, docs) trước khi khẳng định,"
         " chưa kiểm được thì ghi rõ là giả thuyết. Không mở file .env, key hay credential. Trả lời tối đa 15 dòng.")
# agy runs headless: shell/MCP calls need an approval it cannot get, so steer it to file reads
AGY_SUFFIX = " Chỉ đọc đúng các file được nêu trong yêu cầu bằng view_file; không chạy lệnh shell, không dùng MCP."
AGY_FALLBACK_MODEL = os.environ.get("AGY_FALLBACK_MODEL", "claude-sonnet-4-6")
# name -> executable; the order is the default tier priority
BUILTIN = {"codex": "codex", "agy": "agy", "kiro": "kiro-cli", "copilot": "copilot"}
EFFORTS = ("low", "medium", "high", "xhigh")  # used when probe.py found no list for the agent
TIERS = {"deep": "high", "standard": "medium", "fast": "low"}  # tier -> default effort
RETRY_ON = ("quota", "RESOURCE_EXHAUSTED", "rate limit", "429", "not found on PATH", "login", "unauthorized",
            "authenticat")
CONFIG = Path(os.environ.get("AI_ORCH_HOME") or Path.home() / ".ai-orchestration") / "agents.json"


def load_config() -> dict:
    """Per-machine agent table: detected (probe.py), custom (user-added), tiers (null = defaults)."""
    try:
        c = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        c = {}
    return {"detected": c.get("detected") or {}, "custom": c.get("custom") or {}, "tiers": c.get("tiers")}


def save_config(c: dict) -> None:
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(c, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, CONFIG)


def executable(agent: str, cfg: dict) -> str:
    return BUILTIN.get(agent) or (cfg["custom"].get(agent, {}).get("run") or [""])[0]


def can_write(agent: str, cfg: dict) -> bool:
    if agent in BUILTIN:
        return agent != "copilot"
    return bool(cfg["custom"].get(agent, {}).get("write_args"))


def default_tiers(cfg: dict) -> dict:
    """Every agent found, fixed order, CLI default model. Without a probe yet, look on PATH."""
    det = cfg["detected"]
    found = [a for a in BUILTIN if a in det or (not det and shutil.which(BUILTIN[a]))] + list(cfg["custom"])
    # copilot's default model may be "auto", which rejects an effort; custom agents may have no effort flag
    return {t: [[a, None, eff if a in ("codex", "agy", "kiro") else None] for a in found] for t, eff in TIERS.items()}


def role_tier(path: Path) -> str:
    m = re.search(r"^tier:\s*(\w+)", path.read_text(encoding="utf-8")[:600], re.M)
    return m.group(1) if m and m.group(1) in TIERS else "standard"


def run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    # shell=False; which() resolves Windows .cmd shims (codex.cmd) via PATHEXT
    cmd = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]
    try:
        return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"timeout after {timeout}s")
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} not found on PATH")


def roles() -> dict[str, Path]:
    """Role name -> file. Installed kit: .claude/AI_ORCHESTRATION; kit repo: AI_ORCHESTRATION."""
    here = Path(__file__).resolve().parent
    for base in (here / "AI_ORCHESTRATION", here.parent / "AI_ORCHESTRATION"):
        if base.is_dir():
            # subfolders only: skip README/SOURCES/TASK_TEMPLATE at the top level
            return {f.stem.removesuffix("-agent"): f for f in base.rglob("*.md") if f.parent != base}
    return {}


def opt(flag: str, value: str | None) -> list[str]:
    return [flag, value] if value else []


def build_cmd(agent: str, brief: str, write: bool = False, model: str | None = None,
              effort: str | None = None, session: str | None = None, out: str = "") -> list[str]:
    """out = temp file for codex's last message / copilot's usage stats."""
    if agent not in BUILTIN:
        spec = load_config()["custom"][agent]
        args = (spec.get("write_args" if write else "read_only_args") or []) \
            + (spec.get("model_args") or [] if model else []) + (spec.get("effort_args") or [] if effort else [])
        # brief last, so a brief containing "{model}" is not rewritten
        fill = lambda x: x.replace("{model}", model or "").replace("{effort}", effort or "").replace("{brief}", brief)  # noqa: E731
        return [fill(x) for x in spec["run"][:1] + args + spec["run"][1:]]
    if agent == "agy":
        return ["agy", "-p", brief, "--mode", "accept-edits" if write else "plan", "--output-format", "json",
                *opt("--conversation", session), *opt("--effort", effort), *opt("--model", model)]
    if agent == "codex":
        sandbox = "workspace-write" if write else "read-only"
        # `exec resume` has no --sandbox flag; the config key does the same
        head = ["resume", session, "-c", f'sandbox_mode="{sandbox}"'] if session else ["--sandbox", sandbox]
        return ["codex", "exec", *head, "--json", "-o", out,
                *opt("-c", effort and f'model_reasoning_effort="{effort}"'), *opt("-m", model), brief]
    if agent == "kiro":
        return ["kiro-cli", "chat", "--no-interactive", "--output-format", "stream-json",
                f"--trust-tools={'fs_read,fs_write' if write else 'fs_read'}",
                *opt("--resume-id", session), *opt("--effort", effort), *opt("--model", model), brief]
    # copilot: --session-id names a new session or resumes an existing one
    return ["copilot", "-p", brief, "-s", "--session-id", session or "", "--usage-output-file", out,
            *opt("--reasoning-effort", effort), *opt("--model", model)]


def events(text: str):
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(e, dict):
            yield e


def tokens(inp, cached, out) -> dict:
    return {"input": inp, "cached": cached, "output": out}


def result(**kw) -> dict:
    return {"answer": None, "error": "", "rc": None, "session": None, "tokens": None, "model": None, **kw}


def parse_agy(stdout: str) -> dict:
    try:
        j = json.loads(stdout)
    except json.JSONDecodeError:
        return result(error=stdout.strip()[-400:])
    u = j.get("usage") or {}
    res = result(session=j.get("conversation_id"),
                 tokens=tokens(u.get("input_tokens"), u.get("cache_read_tokens"), u.get("output_tokens")) if u else None)
    if j.get("response"):
        return {**res, "answer": j["response"].strip()}
    diag = f"status={j.get('status')} error={j.get('error')} denied_actions={j.get('denied_actions')}"
    if j.get("denied_actions"):
        diag += "\nHint: agy denied a shell/MCP call in headless mode; name the exact files to read in the brief."
    return {**res, "error": diag}


def parse_codex(stdout: str) -> tuple[str | None, dict | None, list[str]]:
    session = toks = None
    errs = []
    for e in events(stdout):
        t = e.get("type")
        if t == "thread.started":
            session = e.get("thread_id")
        elif t == "turn.completed":
            u = e.get("usage") or {}
            toks = tokens(u.get("input_tokens"), u.get("cached_input_tokens"), u.get("output_tokens"))
        elif t == "error":
            errs.append(str(e.get("message")))
        elif t == "turn.failed":
            errs.append(str((e.get("error") or {}).get("message")))
    return session, toks, errs[-2:]


def parse_kiro(stdout: str) -> dict:
    """kiro reports credits, not tokens."""
    res, chunks, credits = result(), [], None
    for e in events(stdout):
        d = e.get("data") or {}
        res["session"] = d.get("sessionId") or res["session"]
        upd = d.get("update") or {}
        if upd.get("sessionUpdate") == "agent_message_chunk":
            chunks.append((upd.get("content") or {}).get("text", ""))
        for m in d.get("meteringUsage") or []:
            credits = (credits or 0) + m.get("value", 0)
        if e.get("type") == "runFinished":
            if d.get("status") == "success":
                res["answer"] = ("".join(chunks) if d.get("finalTextTruncated") else d.get("finalText", "")).strip()
            else:
                res["error"] = f"status={d.get('status')} stopReason={d.get('stopReason')}"
    if credits is not None:
        res["tokens"] = {"credits": round(credits, 4)}
    return res


def copilot_usage(text: str) -> tuple[dict | None, str | None]:
    try:
        j = json.loads(text)
    except json.JSONDecodeError:
        return None, None
    td = j.get("tokenDetails") or {}
    n = lambda k: (td.get(k) or {}).get("tokenCount")  # noqa: E731
    inp = None if n("input") is None else n("input") + (n("cache_read") or 0)  # "input" excludes cache reads
    return tokens(inp, n("cache_read"), n("output")), j.get("currentModel")


def with_tempfile(fn):
    fd, name = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    out = Path(name)
    try:
        r = fn(str(out))
        return r, out.read_text(encoding="utf-8", errors="replace").strip()
    finally:
        out.unlink(missing_ok=True)


def call(agent: str, brief: str, a, model: str | None, effort: str | None = None) -> dict:
    cmd = lambda out="", session=a.session: build_cmd(agent, brief, a.write, model, effort, session, out)  # noqa: E731

    if agent not in BUILTIN:  # custom: plain stdout, no tokens or session
        r = run(cmd(), a.timeout)
        if r.returncode == 0:
            return result(answer=r.stdout.strip(), model=model)
        return result(model=model, error=f"exit {r.returncode}: {r.stderr.strip()[-500:]}")

    if agent == "agy":
        r = run(cmd(), a.timeout)
        res = parse_agy(r.stdout)
        if res["answer"] is None:  # quota errors may only show up on stderr
            res["error"] = f"exit {r.returncode}: {res['error']} {r.stderr.strip()[-300:]}".strip()
        return {**res, "model": model}

    if agent == "codex":
        r, ans = with_tempfile(lambda out: run(cmd(out), a.timeout))
        session, toks, errs = parse_codex(r.stdout)
        res = result(session=session, tokens=toks, model=model)
        if r.returncode == 0 and ans:
            return {**res, "answer": ans}
        errs = errs or [l for l in r.stderr.splitlines() if "ERROR" in l][-2:] or [r.stderr.strip()[-300:]]
        return {**res, "error": "\n".join(errs)}

    if agent == "kiro":
        r = run(cmd(), a.timeout)
        res = {**parse_kiro(r.stdout), "model": model}
        if res["answer"] is None:
            res["error"] = f"exit {r.returncode}: {res['error']} {r.stderr.strip()[-500:]}".strip()
        return res

    session = a.session or str(uuid.uuid4())
    r, usage = with_tempfile(lambda out: run(cmd(out, session), a.timeout))
    toks, used_model = copilot_usage(usage)
    res = result(session=session, tokens=toks, model=used_model or model)
    if r.returncode == 0:
        return {**res, "answer": r.stdout.strip()}
    return {**res, "error": f"exit {r.returncode}: {r.stderr.strip()[-500:]}"}


SECRET_GLOBS = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
                "*credential*", "*secret*")


def sensitive(path: str) -> bool:
    name = Path(path).name.lower()
    if name == ".env.example":
        return False
    if any(fnmatch.fnmatch(name, g) for g in SECRET_GLOBS):
        return True
    if name.endswith(".json"):  # service-account keys have arbitrary names
        try:
            with open(ROOT / path, "rb") as f:
                return b'"private_key"' in f.read(65536)
        except OSError:
            return False
    return False


def changed_files() -> list[str] | None:
    files = []
    for cmd in (["git", "diff", "--name-only", "HEAD"], ["git", "ls-files", "--others", "--exclude-standard"]):
        r = run(cmd, 60)
        if r.returncode:
            return None
        files += r.stdout.splitlines()
    files = list(dict.fromkeys(f for f in files if f))
    skipped = [f for f in files if sensitive(f)]
    if skipped:
        print(f"[--diff] skipped {len(skipped)} sensitive file(s): {', '.join(skipped)}. Add them to .gitignore.",
              file=sys.stderr)
    return [f for f in files if f not in skipped]


def attempts(a, cfg: dict) -> tuple[list, str | None]:
    """(agent, model, effort) to try in order, and the tier when the agent is auto."""
    if a.agent != "auto":
        tries = [(a.agent, a.model, a.effort)]
        if a.agent == "agy" and a.model is None and not a.session:
            tries.append(("agy", AGY_FALLBACK_MODEL, a.effort))  # separate quota pool
        return tries, None
    tier = role_tier(roles()[a.role]) if a.role else "standard"
    tries = [(ag, a.model or m, a.effort or e) for ag, m, e in (cfg["tiers"] or default_tiers(cfg)).get(tier, [])
             if (ag in BUILTIN or ag in cfg["custom"]) and shutil.which(executable(ag, cfg))]
    if a.write:
        tries = [t for t in tries if can_write(t[0], cfg)]
    return tries, tier


def dispatch(a) -> dict:
    cfg = load_config()
    known = [*BUILTIN, *cfg["custom"]]
    if a.agent != "auto" and a.agent not in known:
        return result(error=f"unknown agent '{a.agent}'. Available: auto, {', '.join(known)}", rc=2)
    if a.agent == "auto" and a.session:
        return result(error="--session needs the agent printed with the first answer, not auto", rc=2)
    if a.write and a.agent != "auto" and not can_write(a.agent, cfg):
        why = "needs a verified --allow-tool rule" if a.agent == "copilot" else "no write_args in its config"
        return result(error=f"{a.agent} --write not supported ({why})", rc=2)
    if a.effort and a.agent in BUILTIN:
        allowed = cfg["detected"].get(a.agent, {}).get("efforts") or EFFORTS
        if a.effort not in allowed:
            return result(error=f"--effort {a.effort} not supported by {a.agent}. Use: {', '.join(allowed)}", rc=2)
    # a resumed session has already read the project files
    brief = a.brief + ("" if a.session else READ_FIRST) + RULES
    if a.role:
        known_roles = roles()
        if a.role not in known_roles:
            found = ", ".join(sorted(known_roles)) or "(no AI_ORCHESTRATION folder found; re-run install.py)"
            return result(error=f"unknown role '{a.role}'. Available: {found}", rc=2)
        f = known_roles[a.role]
        try:
            f = f.relative_to(ROOT)
        except ValueError:
            pass  # kit outside the project: keep the absolute path
        brief = f"Đóng vai và làm theo {f.as_posix()}. " + brief
    if a.diff:
        files = changed_files()
        if not files:
            return result(error="--diff: no changed files (or not a git repo with a HEAD commit)", rc=2)
        brief += " Các file thay đổi: " + ", ".join(files) + "."
    tries, tier = attempts(a, cfg)
    if not tries:
        return result(error=f"no usable agent for tier '{tier}'{' with --write' if a.write else ''}"
                            " (run probe.py, or edit the tier list in panel.py)", rc=2)

    lock = ROOT / ".handoff" / "write.lock"
    if a.write:
        lock.parent.mkdir(exist_ok=True)
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return result(error=f"another worker is writing (lock: {lock}; delete it if stale)", rc=2)
        os.write(fd, f"{a.agent} pid={os.getpid()} {time.ctime()}\n".encode())
        os.close(fd)
    try:
        for i, (agent, model, effort) in enumerate(tries):
            res = call(agent, brief + (AGY_SUFFIX if agent == "agy" else ""), a, model, effort)
            res.update(agent=agent, effort=effort, tier=tier, tries=i + 1)
            if res["answer"] is not None or i + 1 == len(tries) or not any(m in res["error"] for m in RETRY_ON):
                return res
            nxt = tries[i + 1]
            print(f"[{agent} {model or ''} failed: {res['error'][:120]}; retrying on {nxt[0]} {nxt[1] or ''}]",
                  file=sys.stderr)
    finally:
        if a.write:
            lock.unlink(missing_ok=True)


def log(a, info: dict, res: dict) -> None:
    """One line per call in .handoff/log.jsonl; the brief is left out (it may hold secrets)."""
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **info, "effort": res.get("effort", a.effort),
            "role": a.role, "tier": res.get("tier"), "tries": res.get("tries"), "write": a.write, "diff": a.diff,
            "error": (res["error"] or "")[:200] or None}
    try:
        (ROOT / ".handoff").mkdir(exist_ok=True)
        with open(ROOT / ".handoff" / "log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[log] could not write .handoff/log.jsonl: {e}", file=sys.stderr)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows console default (cp1252) cannot print Vietnamese
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("agent", nargs="?", help="auto, agy, codex, kiro, copilot or a custom agent")
    p.add_argument("brief", nargs="?")
    p.add_argument("--write", action="store_true")
    p.add_argument("--model")
    p.add_argument("--effort")
    p.add_argument("--session")
    p.add_argument("--role")
    p.add_argument("--diff", action="store_true")
    p.add_argument("--timeout", type=int, default=900)
    p.add_argument("--json", action="store_true")
    p.add_argument("--list-roles", action="store_true")
    a = p.parse_args()  # bad args -> usage + exit 2
    if a.list_roles:
        for name, f in sorted(roles().items()):
            print(f"{name:22} {f}")
        return 0
    if not (a.agent and a.brief):
        p.error("agent and brief are required")

    t0 = time.monotonic()
    res = dispatch(a)
    rc = res["rc"] if res["rc"] is not None else (0 if res["answer"] is not None else 1)
    info = {"agent": res.get("agent") or a.agent, "model": res["model"], "seconds": round(time.monotonic() - t0, 1),
            "exit_code": rc, "session": res["session"], "tokens": res["tokens"]}
    if rc != 2:  # usage errors never reached a worker
        log(a, info, res)
    if a.json:
        print(json.dumps({**info, "answer": res["answer"], "error": res["error"] or None}, ensure_ascii=False))
    elif res["answer"] is not None:
        print(res["answer"])
        if res["session"]:
            print(f"session: {res['session']}")
        if a.agent == "auto":
            print(f"agent: {res['agent']}")
    else:
        print(res["error"] if rc == 2 else f"{res.get('agent') or a.agent} failed: {res['error']}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
