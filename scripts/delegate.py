"""Run one headless agent CLI and print only its answer. Read-only unless --write.

Usage: uv run <path>/delegate.py <agy|codex|kiro|copilot> "<brief>" [--write] [--model <id>] [--role <name>]
Runs in the current directory (the project root). For agy, --model overrides its default;
without it, a quota error is retried once on AGY_FALLBACK_MODEL (separate quota pool).
--role points the worker at a role file in AI_ORCHESTRATION/ (e.g. reviewer, testing, workflow-bugfix).
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path.cwd()
SUFFIX = " Đọc AGENTS.md và .handoff/STATE.md trước nếu có. Trả lời tối đa 15 dòng."
# agy runs headless: shell/MCP calls need an approval it cannot get, so steer it to file reads
AGY_SUFFIX = " Chỉ đọc đúng các file được nêu trong yêu cầu bằng view_file; không chạy lệnh shell, không dùng MCP."
AGY_FALLBACK_MODEL = os.environ.get("AGY_FALLBACK_MODEL", "claude-sonnet-4-6")


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    # shell=False; .cmd shims (codex.cmd) must be named explicitly
    try:
        return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=900)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timeout after 900s")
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


def run_agy(brief: str, write: bool, model: str | None) -> tuple[str | None, str]:
    """Return (answer, diagnostic). answer is None on failure."""
    cmd = ["agy", "-p", brief, "--mode", "accept-edits" if write else "plan", "--output-format", "json"]
    if model:
        cmd += ["--model", model]
    r = run(cmd)
    try:
        j = json.loads(r.stdout)
    except json.JSONDecodeError:
        return None, f"exit {r.returncode}: {(r.stdout + r.stderr).strip()[-400:]}"
    if j.get("response"):
        return f"{j['response']}\nconversation_id: {j['conversation_id']}", ""
    diag = f"status={j.get('status')} error={j.get('error')} denied_actions={j.get('denied_actions')} {r.stderr.strip()[-200:]}"
    if j.get("denied_actions"):
        diag += "\nHint: agy denied a shell/MCP call in headless mode; name the exact files to read in the brief."
    return None, diag


def is_quota(diag: str) -> bool:
    return "quota reached" in diag or "RESOURCE_EXHAUSTED" in diag


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows console default (cp1252) cannot print Vietnamese
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("agent", choices=("agy", "codex", "kiro", "copilot"))
    p.add_argument("brief")
    p.add_argument("--write", action="store_true")
    p.add_argument("--model")
    p.add_argument("--role")
    a = p.parse_args()  # bad args -> usage + exit 2
    agent, write, model, brief = a.agent, a.write, a.model, a.brief + SUFFIX
    if a.role:
        known = roles()
        if a.role not in known:
            print(f"unknown role '{a.role}'. Available: {', '.join(sorted(known)) or '(no AI_ORCHESTRATION folder found)'}")
            return 2
        f = known[a.role]
        try:
            f = f.relative_to(ROOT)
        except ValueError:
            pass  # kit outside the project: keep the absolute path
        brief = f"Đóng vai và làm theo {f.as_posix()}. " + brief

    if agent == "agy":
        brief += AGY_SUFFIX
        ans, diag = run_agy(brief, write, model)
        if ans is None and model is None and is_quota(diag):
            print(f"[agy default model out of quota; retrying on {AGY_FALLBACK_MODEL}]", file=sys.stderr)
            ans, diag = run_agy(brief, write, AGY_FALLBACK_MODEL)
        print(ans if ans is not None else f"agy failed: {diag}")
        return 0 if ans is not None else 1

    if agent == "codex":
        fd, name = tempfile.mkstemp(suffix=".txt")
        os.close(fd)
        out = Path(name)
        r = run(["codex.cmd", "exec", "--sandbox", "workspace-write" if write else "read-only",
                 "--output-last-message", str(out), brief])
        ans = out.read_text(encoding="utf-8").strip() if out.exists() else ""
        out.unlink(missing_ok=True)
        if r.returncode == 0 and ans:
            print(ans)
            return 0
        errs = [l for l in r.stderr.splitlines() if "ERROR" in l][-2:] or [r.stderr.strip()[-300:]]
        print("codex failed:", *errs, sep="\n")
        return 1

    if agent == "kiro":
        r = run(["kiro-cli", "chat", "--no-interactive",
                 f"--trust-tools={'fs_read,fs_write' if write else 'fs_read'}", brief])
    else:
        if write:
            print("copilot --write not supported yet (needs a verified --allow-tool rule)")
            return 2
        r = run(["copilot", "-p", brief, "-s"])

    if r.returncode == 0:
        print(r.stdout.strip())
        return 0
    print(f"{agent} failed (exit {r.returncode}): {r.stderr.strip()[-500:]}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
