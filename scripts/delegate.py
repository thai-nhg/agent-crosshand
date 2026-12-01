"""Run one headless agent CLI and print only its answer. Read-only unless --write.

Usage: uv run <path>/delegate.py <agy|codex|kiro|copilot> "<brief>" [--write] [--model <id>]
       [--effort low|medium|high|xhigh] [--session <id>] [--role <name>] [--diff] [--timeout <s>] [--json]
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


def call(agent: str, brief: str, a, model: str | None) -> dict:
    cmd = lambda out="", session=a.session: build_cmd(agent, brief, a.write, model, a.effort, session, out)  # noqa: E731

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


def dispatch(a) -> dict:
    agent = a.agent
    if a.write and agent == "copilot":
        return result(error="copilot --write not supported yet (needs a verified --allow-tool rule)", rc=2)
    # a resumed session has already read the project files
    brief = a.brief + ("" if a.session else READ_FIRST) + RULES
    if a.role:
        known = roles()
        if a.role not in known:
            found = ", ".join(sorted(known)) or "(no AI_ORCHESTRATION folder found; re-run install.py)"
            return result(error=f"unknown role '{a.role}'. Available: {found}", rc=2)
        f = known[a.role]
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
    if agent == "agy":
        brief += AGY_SUFFIX

    lock = ROOT / ".handoff" / "write.lock"
    if a.write:
        lock.parent.mkdir(exist_ok=True)
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return result(error=f"another worker is writing (lock: {lock}; delete it if stale)", rc=2)
        os.write(fd, f"{agent} pid={os.getpid()} {time.ctime()}\n".encode())
        os.close(fd)
    try:
        res = call(agent, brief, a, a.model)
        if agent == "agy" and res["answer"] is None and a.model is None and not a.session \
                and ("quota reached" in res["error"] or "RESOURCE_EXHAUSTED" in res["error"]):
            print(f"[agy default model out of quota; retrying on {AGY_FALLBACK_MODEL}]", file=sys.stderr)
            res = call(agent, brief, a, AGY_FALLBACK_MODEL)
        return res
    finally:
        if a.write:
            lock.unlink(missing_ok=True)


def log(a, info: dict, error: str) -> None:
    """One line per call in .handoff/log.jsonl; the brief is left out (it may hold secrets)."""
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **info, "effort": a.effort, "role": a.role,
            "write": a.write, "diff": a.diff, "error": (error or "")[:200] or None}
    try:
        (ROOT / ".handoff").mkdir(exist_ok=True)
        with open(ROOT / ".handoff" / "log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[log] could not write .handoff/log.jsonl: {e}", file=sys.stderr)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows console default (cp1252) cannot print Vietnamese
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("agent", nargs="?", choices=("agy", "codex", "kiro", "copilot"))
    p.add_argument("brief", nargs="?")
    p.add_argument("--write", action="store_true")
    p.add_argument("--model")
    p.add_argument("--effort", choices=("low", "medium", "high", "xhigh"))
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
    info = {"agent": a.agent, "model": res["model"], "seconds": round(time.monotonic() - t0, 1),
            "exit_code": rc, "session": res["session"], "tokens": res["tokens"]}
    if rc != 2:  # usage errors never reached a worker
        log(a, info, res["error"])
    if a.json:
        print(json.dumps({**info, "answer": res["answer"], "error": res["error"] or None}, ensure_ascii=False))
    elif res["answer"] is not None:
        print(res["answer"])
        if res["session"]:
            print(f"session: {res['session']}")
    else:
        print(res["error"] if rc == 2 else f"{a.agent} failed: {res['error']}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
