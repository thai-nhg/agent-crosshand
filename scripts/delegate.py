"""Run one headless agent CLI and print only its answer. Read-only unless --write.

Usage: uv run <path>/delegate.py <auto|agy|codex|kiro|copilot|custom> "<brief>" [--write] [--model <id>]
       [--effort <lvl>] [--session <id>] [--role <name>] [--diff] [--timeout <s>] [--json] [--list-roles]
`auto` picks the agent from the role's tier (deep|standard|fast) using this machine's tier list in
~/.agent-crosshand/agents.json (written by probe.py, edited in panel.py); on a quota/login error it moves on
to the next entry. Custom agents are added there too.
Runs in the current directory (the project root). The answer ends with a `session: <id>` line;
pass it back as --session to continue that conversation instead of starting a new one.
For agy without a model, a quota error is retried once on its first model that is not a Gemini one (own quota; only some
plans have one; found by probe.py) or on AGY_FALLBACK_MODEL. When that quota is used up too, the next agent takes over.
--role points the worker at a role file (installed: .claude/crosshand/; kit repo: crosshand/).
--list-roles prints the available role names and files.
--diff appends the changed files (git diff HEAD + untracked) to the brief, minus secret-looking files.
Every call appends one line {ts, agent, model, seconds, tokens, ...} to .handoff/log.jsonl (never the brief).
--write takes .handoff/write.lock so only one worker writes at a time.
--json prints {agent, model, seconds, exit_code, session, tokens, answer, error}.
--label <name> tags the call in the log and panel (a short task name, logged, so no secrets).
--dry-run prints the agents that would be tried, in order; no AI call, nothing logged.
auto moves an agent that hit a quota/login error to the end until the reset time the error named, else for
CROSSHAND_COOLDOWN minutes (default 30; 0 = off). A later success clears it.
Error kinds: quota/auth/missing move on to the next agent; so does unsent (a brief too long for a command line, or one
that cmd.exe would change on its way to a .cmd agent; codex gets its brief on stdin, so any brief fits); transient
(timeout, 5xx, empty answer) retries the same agent once (not after a timeout, nor after it changed files), then moves
on; anything else stops (exit 1). A timeout or Ctrl+C stops the worker and every process it started.
Exit 2 = nothing was run: wrong arguments, another writer holds the lock, or agents.json cannot be read.
The next agent's brief says what the failed one did and which files it changed (--on-fail keep|revert with --write).
--fallback: a named agent goes on with the role's tier list (default standard) after such an error; when another agent
answered, the answer ends with `agent: <name>`, as with auto.
Exit 5 = every agent tried is out (quota/login/missing/transient): the text names each and when it cools down.
--gate runs the command in .claude/gate.txt after a successful worker; a failure prints the last 20 lines, exit 3.
--review [agent] (with --write): a different agent (default auto) reviews the change read-only, role reviewer. If the
named one wrote the change (e.g. after --fallback), auto picks another. The reviewer does not get the writer's --allow.
Exit 6 = the worker is done, but the review did not run or did not finish, or there was no change to review; the text
after `--- review` says why.
A review that ran keeps exit 0, whatever it found.
Workers may use their own skills and MCP tools. A tool call that needs an approval headless mode cannot give, or a
question back, ends the answer with `needs: allow <server>/<tool>` / `needs: answer <question>` and exit code 4:
resume with --session <id> (and --allow <server>/<tool> once approved). Tools in agents.json "allow" (panel) are
always approved for that agent.
While a worker runs, a summary of its output (tools, text) goes to .handoff/running/<pid>.log for the panel; when it
ends the file moves to .handoff/sessions/ (newest CROSSHAND_KEEP=20 kept). The log line holds the resume command.
"""
import argparse
import contextlib
import copy
import fnmatch
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import console_win

ROOT = Path.cwd()
READ_FIRST = " Đọc AGENTS.md và .handoff/STATE.md trước nếu có."
RULES = (" Mỗi phát hiện ghi file:line, cách đã kiểm chứng và độ chắc chắn (cao/trung bình/thấp);"
         " với hành vi framework/thư viện, đọc tài liệu hoặc mã nguồn local (vd node_modules, docs) trước khi khẳng định,"
         " chưa kiểm được thì ghi rõ là giả thuyết. Không mở file .env, key hay credential. Trả lời tối đa 15 dòng."
         " Được tự dùng skill và tool MCP khi giúp ích. Nếu một tool bị chặn hoặc cần hỏi lại người giao việc thì dừng,"
         " ghi phần đã làm được và kết thúc bằng một dòng `NEEDS: allow <server>/<tool> <lý do>`"
         " hoặc `NEEDS: answer <câu hỏi>`.")
# agy runs headless: shell calls need an approval it cannot get, so steer it to file reads (MCP: see allow)
AGY_SUFFIX = " Đọc file bằng view_file, đúng các file được nêu; không chạy lệnh shell."
AGY_FALLBACK_MODEL = os.environ.get("AGY_FALLBACK_MODEL")  # default: see agy_other_quota()
# name -> executable; the order is the default tier priority
BUILTIN = {"codex": "codex", "agy": "agy", "kiro": "kiro-cli", "copilot": "copilot"}
EFFORTS = ("low", "medium", "high", "xhigh")  # used when probe.py found no list for the agent
TIERS = {"deep": "high", "standard": "medium", "fast": "low"}  # tier -> default effort
COOLDOWN_MIN = float(os.environ.get("CROSSHAND_COOLDOWN") or 30)  # 0 turns cooling off
# error kinds (classify): quota/auth cool the agent down, missing/unsent/model/transient move on, anything else stops
QUOTA = re.compile(r"quota|resource_exhausted|rate.?limit|usage limit|too many requests|\b429\b", re.I)
AUTH = re.compile(r"login|unauthori[sz]ed|authenticat|\b401\b", re.I)
# file names and line numbers in an error say nothing about its kind: src/login.py:12, "line 429"
NOT_WORDS = re.compile(r"""[^\s"'()]*\w\.(?!quota|login)[a-z]\w{0,4}\b(?::\d+)*|\bline \d+""")
TRANSIENT = re.compile(r"timeout after|overloaded|econnreset|connection reset|empty answer|\b50[0234]\b"
                       r"|^exit -?\d+:\s*$|^\s*$", re.I)  # last two: a failed exit with nothing on stderr
UNSENT = "brief not sent"  # run() refused the command line: nothing is wrong with the agent, the next one may take it
MAX_PARALLEL = int(os.environ.get("CROSSHAND_MAX_PARALLEL") or 2)  # running calls per agent before auto skips it
SNAP_MAX = 1_000_000  # bytes of a dirty file kept for --on-fail revert
# an MCP tool the user lets workers call without asking: "server/tool" (codex, kiro, copilot also take "server")
ALLOW = re.compile(r"^[A-Za-z0-9_-]{1,64}(/[A-Za-z0-9_-]{1,96})?$")
NEEDS = re.compile(r"^\s*`?NEEDS:\s*(.+?)`?\s*$", re.M)
KEEP = int(os.environ.get("CROSSHAND_KEEP") or 20)  # finished transcripts kept in .handoff/sessions (0 = none)
LIVE_MAX = 2_000_000  # bytes of activity per call
CONFIG = Path(os.environ.get("CROSSHAND_HOME") or Path.home() / ".agent-crosshand") / "agents.json"
OLD_CONFIG = Path.home() / ".ai-orchestration" / "agents.json"  # the kit's former name


class ConfigError(ValueError):
    """agents.json is there but cannot be used. Never treated as empty: the next save would wipe the user's agents and lists."""


CONFIG_LOCK = threading.Lock()  # around read-edit-save, for the panel's threads


def when_free(step):
    """Windows refuses to move or delete a file another program (the panel) is reading at that moment: try for a second."""
    for wait in (0.05, 0.1, 0.2, 0.3, 0.4):
        try:
            return step()
        except PermissionError:
            time.sleep(wait)
    return step()


def load_config() -> dict:
    """Per-machine agent table: detected (probe.py), custom (user-added), tiers (null = defaults),
    allow (agent -> MCP tools it may call without asking). Raises ConfigError for a file it cannot use."""
    if not CONFIG.exists() and OLD_CONFIG.exists() and not os.environ.get("CROSSHAND_HOME"):
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(OLD_CONFIG, CONFIG)  # copy, not move: an older install may still read the old path
    try:
        c = json.loads(CONFIG.read_text(encoding="utf-8-sig"))  # -sig: some Windows editors put a BOM in front
        if not isinstance(c, dict) or not all(isinstance(c.get(k) or {}, dict) for k in ("detected", "custom", "tiers", "allow")):
            raise ValueError("expected an object with detected, custom, tiers and allow")
        if not all(isinstance(x, dict) for k in ("detected", "custom") for x in (c.get(k) or {}).values()):
            raise ValueError("each agent under detected and custom must be an object")
        for tier, rows in (c.get("tiers") or {}).items():
            if not isinstance(rows, list) or not all(isinstance(r, list) and len(r) == 3 and isinstance(r[0], str)
                                                     and all(x is None or isinstance(x, str) for x in r[1:]) for r in rows):
                raise ValueError(f"tiers, {tier}: expected a list of [agent, model or null, effort or null]")
    except FileNotFoundError:
        c = {}
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot use {CONFIG}: {e}. Nothing was changed: fix the file, or delete it to start over.") from e
    return {"detected": c.get("detected") or {}, "custom": c.get("custom") or {}, "tiers": c.get("tiers"),
            "allow": c.get("allow") or {}}


def save_config(c: dict) -> None:
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(c, indent=2, ensure_ascii=False), encoding="utf-8")
    when_free(lambda: os.replace(tmp, CONFIG))


TOOL = "agent-crosshand"  # the uv tool command and the repo name
REPO = "https://github.com/thai-nhg/agent-crosshand"


def kit_version(kit: Path) -> dict:
    """{version, commit, source}: "tool" when running from the uv-installed package (agent_crosshand/kit), else "clone"."""
    if kit.name == "kit" and kit.parent.name == "agent_crosshand":
        from importlib import metadata
        try:
            d = metadata.distribution(TOOL)
            url = json.loads(d.read_text("direct_url.json") or "{}")  # commit_id is there when installed from git
            return {"version": d.version, "commit": (url.get("vcs_info") or {}).get("commit_id"), "source": "tool"}
        except (metadata.PackageNotFoundError, ValueError):
            pass
    try:
        m = re.search(r'^version\s*=\s*"([^"]+)"', (kit / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    except OSError:
        m = None
    r = run(["git", "-C", str(kit), "rev-parse", "HEAD"], 10)
    return {"version": m.group(1) if m else None, "commit": r.stdout.strip() if r.returncode == 0 else None,
            "source": "clone"}


def read_json(path: Path) -> dict:
    try:
        return read_json_text(path.read_text(encoding="utf-8"))
    except OSError:
        return {}


def refresh_kit() -> None:
    """A project installed by the uv tool gets its .claude/ copied again when the tool is newer (at most hourly).
    The run that notices keeps the code it already loaded; the next run uses the new copy."""
    stamp = read_json(ROOT / ".claude" / "crosshand-version.json")
    if stamp.get("source") != "tool" or not shutil.which(TOOL):
        return
    mark = ROOT / ".handoff" / "kit-check.json"
    if time.time() - (read_json(mark).get("checked") or 0) < 3600:
        return
    try:
        mark.parent.mkdir(exist_ok=True)
        mark.write_text(json.dumps({"checked": time.time()}), encoding="utf-8")
    except OSError:
        return
    r = run([TOOL, "version", "--json"], 10)
    tool = read_json_text(r.stdout) if r.returncode == 0 else {}
    if not tool or (tool.get("version"), tool.get("commit")) == (stamp.get("version"), stamp.get("commit")):
        return
    r = run([TOOL, "install", str(ROOT), "--quiet"], 120)
    for line in r.stdout.splitlines():
        if line.startswith("NOTE"):
            print(f"[kit] {line}", file=sys.stderr)
    print(f"[kit] .claude/ cập nhật {stamp.get('version')} -> {tool.get('version')}" if r.returncode == 0
          else f"[kit] tự cập nhật .claude/ lỗi: {(r.stderr or r.stdout).strip()[-200:]}", file=sys.stderr)


def read_json_text(text: str) -> dict:
    try:
        j = json.loads(text)
    except ValueError:
        return {}
    return j if isinstance(j, dict) else {}


def cached(key: str, fetch) -> str | None:
    """fetch() at most once a day per key, kept in ~/.agent-crosshand/update.json. After an error (offline) the last answer
    counts for another hour, so that the panel does not wait for the network each time."""
    cache = CONFIG.parent / "update.json"
    c = read_json(cache)
    hit = c.get(key) if isinstance(c.get(key), dict) else {}
    if time.time() - (hit.get("checked") or 0) < 86400:
        return hit.get("value")
    checked = time.time()
    try:
        value = fetch()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        value, checked = hit.get("value"), checked - 86400 + 3600
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({**c, key: {"checked": checked, "value": value}}), encoding="utf-8")
    except OSError:
        pass
    return value


def latest_commit() -> str | None:
    """HEAD of the kit repo on GitHub (for installs from git or a clone)."""
    def fetch():
        r = subprocess.run(["git", "ls-remote", REPO, "HEAD"], capture_output=True, text=True, timeout=5,
                           stdin=subprocess.DEVNULL, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if r.returncode:
            raise OSError(r.stderr)
        return (r.stdout.split() or [None])[0]
    return cached("commit", fetch)


def latest_release() -> str | None:
    """Newest version on PyPI (for installs from PyPI, which carry no commit)."""
    def fetch():
        import urllib.request
        with urllib.request.urlopen(f"https://pypi.org/pypi/{TOOL}/json", timeout=5) as r:
            return json.loads(r.read())["info"]["version"]
    return cached("pypi", fetch)


def newer(a: str, b: str) -> bool:
    """a > b for x.y.z versions; shortcut: pre-release suffixes count as the plain number, use packaging if they matter."""
    num = lambda v: tuple(int(x) for x in re.findall(r"\d+", v)[:3])  # noqa: E731
    return num(a) > num(b)


def update_notice() -> str | None:
    """One line when a newer kit exists than this project's .claude/: git installs compare commits with GitHub,
    PyPI installs compare versions. Projects without a stamp (local path, older installs): none."""
    stamp = read_json(ROOT / ".claude" / "crosshand-version.json")
    tool = stamp.get("source") == "tool"
    how = f"{TOOL} upgrade" if tool else "git pull trong thư mục kit, rồi chạy lại install.py"
    if stamp.get("commit"):
        latest = latest_commit()
        return f"Có bản mới của kit ({latest[:7]}): {how}" if latest and latest != stamp["commit"] else None
    if tool and stamp.get("version"):
        latest = latest_release()
        return f"Có bản mới của kit ({latest}): {how}" if latest and newer(latest, stamp["version"]) else None
    return None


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


def unsendable(cmd: list[str]) -> str:
    """Why this command line would not reach the program as it is, else ""."""
    if sys.platform != "win32":
        return "too long for one argument" if max(len(x.encode()) for x in cmd) > 131_000 else ""
    line = subprocess.list2cmdline(cmd)
    if not cmd[0].lower().endswith((".cmd", ".bat")):
        return f"too long for a Windows command line ({len(line)} characters, at most 32000)" if len(line) > 32_000 else ""
    # cmd.exe reads the line first: it ends at a line break, replaces %x%, and outside quotes acts on & | < > ^
    outside = "".join(line.split('"')[::2])
    bad = sorted({"a line break" if c in "\r\n" else c for c in re.findall(r"[%\r\n]", line) + re.findall(r"[&|<>^]", outside)})
    if bad:
        return f"{Path(cmd[0]).name} runs through cmd.exe, which would change: {' '.join(bad)}"
    return f"too long for cmd.exe ({len(line)} characters, at most 7800)" if len(line) > 7800 else ""


def kill(p: subprocess.Popen) -> None:
    """End the worker and all it started: behind a .cmd shim the real worker is a child, and it would go on writing."""
    if sys.platform == "win32":
        console_win.kill_tree(p.pid, console_win.born(p.pid))
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(p.pid, signal.SIGKILL)
    p.kill()
    p.wait()


def run(cmd, timeout: int, on_line=None, stdin: str | None = None, shell: bool = False) -> subprocess.CompletedProcess:
    """on_line(stream, line) sees each stdout/stderr line as it arrives (for the panel). stdin: text for the program."""
    if not shell:
        cmd = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]  # which() resolves Windows .cmd shims (codex.cmd) via PATHEXT
        why = unsendable(cmd)
        if why:
            return subprocess.CompletedProcess(cmd, 126, "", f"{UNSENT}: {why}")
    try:
        # its own session (POSIX), so that kill() reaches everything it starts
        p = subprocess.Popen(cmd, cwd=ROOT, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                             errors="replace", stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE, start_new_session=True)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} not found on PATH")
    out, err, over = [], [], threading.Event()

    def pump(stream, buf, name):
        for line in stream:
            if over.is_set():
                return
            buf.append(line)
            if on_line:
                try:
                    on_line(name, line.rstrip("\n"))
                except Exception:  # the live view must never break the worker call
                    pass

    def write():  # in a thread: a program that prints before it has read everything must not block both sides
        for step in (lambda: p.stdin.buffer.write(stdin.encode("utf-8")), p.stdin.close):
            with contextlib.suppress(OSError):  # the program ended without reading it all
                step()
    threads = [threading.Thread(target=pump, args=(p.stdout, out, "out"), daemon=True),
               threading.Thread(target=pump, args=(p.stderr, err, "err"), daemon=True)]
    for t in threads if stdin is None else [*threads, threading.Thread(target=write, daemon=True)]:
        t.start()
    late = False
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        late = True
        kill(p)
    except BaseException:  # Ctrl+C, or a signal turned into SystemExit by main()
        kill(p)
        raise
    # a child the worker left running (a dev server) keeps the pipes open: do not wait for it, and do not close them (that waits too)
    end = time.monotonic() + 5
    for t in threads:
        t.join(max(0, end - time.monotonic()))
    over.set()
    return subprocess.CompletedProcess(cmd, 124 if late else p.returncode, "".join(out), f"timeout after {timeout}s" if late else "".join(err))


def activity(agent: str, stream: str, line: str) -> list[tuple[str, str]]:
    """One output line -> (kind, text) events for the panel: tool, ok, fail, say, chunk (text to join), think, err, done."""
    if stream == "err":
        return [("err", line)] if line.strip() else []
    if agent not in ("kiro", "codex", "agy"):  # copilot and custom agents print plain text
        return [("say", line)] if line.strip() else []
    try:
        e = json.loads(line)
    except ValueError:
        return []
    if not isinstance(e, dict):
        return []
    if agent == "kiro":
        u = (e.get("data") or {}).get("update") or {}
        kind = u.get("sessionUpdate")
        if kind == "agent_message_chunk":
            return [("chunk", (u.get("content") or {}).get("text", ""))]
        if kind == "tool_call":
            return [("tool", str(u.get("title") or "").removeprefix("Running: "))]
        if kind == "tool_call_update" and u.get("status") in ("completed", "failed"):
            return [("ok" if u["status"] == "completed" else "fail", str(u.get("title") or ""))]
        if e.get("type") == "runFinished":
            return [("done", (e.get("data") or {}).get("status", ""))]
        return []
    if agent == "agy":
        if e.get("event") == "result":
            return [("done", (e.get("result") or {}).get("status", ""))]
        st = e.get("step_update") or {}
        if st.get("step_type") == "agent_response" and st.get("text_delta"):
            return [("chunk", st["text_delta"])]
        if st.get("step_type") == "tool":
            info = st.get("tool_info") or {}
            args = " ".join(str(v) for v in (info.get("parameters") or {}).values())
            if st.get("state") == "ACTIVE":
                return [("tool", f"{st.get('tool_name')} {args}")]
            return [("ok" if st.get("state") == "DONE" else "fail", f"{st.get('tool_name')} {info.get('output') or ''}")]
        return []
    # codex --json; shortcut: item fields from the codex docs, not seen live yet (quota until 2026-12-26)
    t, item = e.get("type"), e.get("item") or {}
    it = item.get("type")
    if t in ("error", "turn.failed"):
        return [("err", e.get("message") or (e.get("error") or {}).get("message", ""))]
    if t == "turn.completed":
        return [("done", "")]
    if t == "item.started" and it == "command_execution":
        return [("tool", "$ " + str(item.get("command", "")))]
    if t == "item.started" and it == "mcp_tool_call":
        return [("tool", f"{item.get('server')}/{item.get('tool')}")]
    if t == "item.completed":
        if it == "agent_message":
            return [("say", item.get("text", ""))]
        if it == "reasoning":
            return [("think", item.get("text", ""))]
        if it == "file_change":
            return [("tool", "sửa " + ", ".join(str(c.get("path")) for c in item.get("changes") or []))]
        if it in ("command_execution", "mcp_tool_call"):
            bad = item.get("status") == "failed" or item.get("exit_code") not in (None, 0)
            return [("fail" if bad else "ok", str(item.get("command") or f"{item.get('server')}/{item.get('tool')}"))]
        if it == "error":
            return [("err", item.get("message", ""))]
    return []


class Live:
    """Summarized activity of the running worker in .handoff/running/<pid>.log, read by panel.py.
    Never printed, so it costs no tokens."""

    def __init__(self, path: Path):
        self.path, self.size, self.buf, self.flushed = path, 0, "", time.monotonic()
        self.lock = threading.Lock()
        with contextlib.suppress(OSError):  # left by an earlier call with this pid
            path.unlink(missing_ok=True)

    def write(self, kind: str, text: str) -> None:
        text = " ".join(str(text).split())[:300]
        if not text or self.size > LIVE_MAX:
            return
        line = json.dumps({"ts": time.strftime("%H:%M:%S"), "kind": kind, "text": text}, ensure_ascii=False) + "\n"
        if self.size + len(line.encode()) > LIVE_MAX:
            line = json.dumps({"ts": time.strftime("%H:%M:%S"), "kind": "err", "text": "…cắt bớt (quá 2 MB)"}, ensure_ascii=False) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line)
            self.size += len(line.encode())
        except OSError as e:
            self.size = LIVE_MAX + 1  # stop trying; the call itself goes on
            print(f"[live] could not write {self.path}: {e}", file=sys.stderr)

    def flush(self, partial: bool = False) -> None:
        """partial: write up to the last whitespace and keep the rest, so words are not split across lines."""
        cut = max(self.buf.rfind(" ", 0, 300), self.buf.rfind("\n", 0, 300)) if partial else -1
        head, self.buf = (self.buf[:cut], self.buf[cut + 1:]) if cut > 0 else (self.buf, "")
        if head.strip():
            self.write("say", head)
        self.flushed = time.monotonic()

    def read(self) -> list[dict]:
        """Every event written so far (for the handoff to the next agent)."""
        self.flush()
        return read_events(self.path)

    def feed(self, agent: str, stream: str, line: str) -> None:
        with self.lock:
            for kind, text in activity(agent, stream, line):
                if kind == "chunk":
                    self.buf += text
                    if len(self.buf) > 300 or time.monotonic() - self.flushed > 2:
                        self.flush(partial=True)
                else:
                    self.flush()
                    self.write(kind, text)


LIVE: Live | None = None  # set by dispatch() while a worker runs


def keep_transcript(path: Path, agent: str) -> str | None:
    """Move the finished activity file to .handoff/sessions/ and keep the KEEP newest. May raise OSError."""
    if not path.exists():
        return None
    if KEEP <= 0:
        when_free(lambda: path.unlink(missing_ok=True))
        return None
    d = ROOT / ".handoff" / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    name = f"{time.strftime('%Y%m%dT%H%M%S')}-{agent}-{os.getpid()}.log"
    when_free(lambda: os.replace(path, d / name))
    for old in sorted(d.glob("*.log"))[:-KEEP]:
        with contextlib.suppress(OSError):  # open in the panel: the next call removes it
            old.unlink(missing_ok=True)
    return name


def resume_cmd(agent: str, session: str | None) -> str | None:
    """The command that reopens this session in the CLI's own interactive UI (run it in the project root)."""
    if not session:
        return None
    return {"codex": f"codex resume {session}", "kiro": f"kiro-cli chat --resume-id {session}",
            "agy": f"agy --conversation {session}", "copilot": f"copilot --session-id {session}"}.get(agent)


def roles() -> dict[str, Path]:
    """Role name -> file. Installed kit: .claude/crosshand; kit repo: crosshand."""
    here = Path(__file__).resolve().parent
    for base in (here / "crosshand", here.parent / "crosshand"):
        if base.is_dir():
            # subfolders only: skip README/SOURCES/TASK_TEMPLATE at the top level
            return {f.stem.removesuffix("-agent"): f for f in base.rglob("*.md") if f.parent != base}
    return {}


def opt(flag: str, value: str | None) -> list[str]:
    return [flag, value] if value else []


def build_cmd(agent: str, brief: str, write: bool = False, model: str | None = None,
              effort: str | None = None, session: str | None = None, out: str = "", allow=()) -> list[str]:
    """codex reads the brief from stdin (see call_cli): on Windows it is a .cmd shim, which would cut the brief at a line break.
    out = temp file for codex's last message / copilot's usage stats. allow = MCP tools ("server/tool")
    approved for this run; everything else still needs an approval headless mode cannot give."""
    split = [x.partition("/")[::2] for x in allow]
    if agent not in BUILTIN:
        spec = load_config()["custom"][agent]
        args = (spec.get("write_args" if write else "read_only_args") or []) \
            + (spec.get("model_args") or [] if model else []) + (spec.get("effort_args") or [] if effort else [])
        # brief last, so a brief containing "{model}" is not rewritten
        fill = lambda x: x.replace("{model}", model or "").replace("{effort}", effort or "").replace("{brief}", brief)  # noqa: E731
        return [fill(x) for x in spec["run"][:1] + args + spec["run"][1:]]
    if agent == "agy":
        # agy only matches whole names: mcp(server/tool) works, mcp(server) does not (checked 2026-12-11)
        rules = {**({"allow": [f"mcp({x})" for x in allow]} if allow else {}),
                 # plan mode alone still writes files and runs "safe" commands (checked 2026-12-25); same rules as room.py
                 **({} if write else {"deny": ["write_file(*)", "command(*)"]})}
        perms = json.dumps({"permissions": rules}) if rules else None
        return ["agy", "-p", brief, "--mode", "accept-edits" if write else "plan", "--output-format", "stream-json",
                *opt("--conversation", session), *opt("--effort", effort), *opt("--model", model), *opt("--settings", perms)]
    if agent == "codex":
        sandbox = "workspace-write" if write else "read-only"
        # `exec resume` has no --sandbox flag; the config key does the same
        head = ["resume", session, "-c", f'sandbox_mode="{sandbox}"'] if session else ["--sandbox", sandbox]
        # shortcut: per-tool approval_mode taken from the codex docs, not yet checked live (quota); verify when it resets
        approve = [x for srv, tool in split for x in
                   ("-c", f'mcp_servers.{srv}.tools.{tool}.approval_mode="approve"' if tool
                    else f'mcp_servers.{srv}.default_tools_approval_mode="approve"')]
        return ["codex", "exec", *head, "--json", "-o", out, *approve,
                *opt("-c", effort and f'model_reasoning_effort="{effort}"'), *opt("-m", model), "-"]
    if agent == "kiro":
        return ["kiro-cli", "chat", "--no-interactive", "--output-format", "stream-json",
                "--trust-tools=" + ",".join(["fs_read", *(["fs_write"] if write else []), *(f"@{x}" for x in allow)]),
                *opt("--resume-id", session), *opt("--effort", effort), *opt("--model", model), brief]
    # copilot: --session-id names a new session or resumes an existing one
    # shortcut: copilot -p showed 0 tools for user MCP servers here, so this allow is untested end to end
    rules = [x for srv, tool in split for x in ("--allow-tool", f"{srv}({tool})" if tool else srv)]
    return ["copilot", "-p", brief, "-s", "--session-id", session or "", "--usage-output-file", out, *rules,
            *opt("--reasoning-effort", effort), *opt("--model", model)]


def events(text: str):
    """The JSON objects in `text`, one per line; anything else is skipped."""
    for line in text.split("\n"):  # not splitlines(): that also cuts at U+2028 and others, which JSON strings may hold
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            yield e


def read_events(path: Path, limit: int = 0) -> list[dict]:
    """The objects in the last `limit` lines of a file (0 = all); [] when there is no such file."""
    try:
        return list(events("\n".join(path.read_text(encoding="utf-8").rstrip("\n").split("\n")[-limit:])))
    except OSError:
        return []


def tokens(inp, cached, out) -> dict:
    return {"input": inp, "cached": cached, "output": out}


def result(**kw) -> dict:
    return {"answer": None, "error": "", "rc": None, "session": None, "tokens": None, "model": None, **kw}


def parse_agy(stdout: str) -> dict:
    """stream-json: the last {"event": "result"} line; a plain --output-format json line works too."""
    j = None
    for e in events(stdout):
        if e.get("event") == "result":
            j = e.get("result") or {}
        elif "event" not in e and "conversation_id" in e:
            j = e
    if j is None:
        # plain text only: words in the JSON events ("login" in a tool list) say nothing about the error
        return result(error="\n".join(x for x in stdout.splitlines() if not x.startswith("{")).strip()[-400:])
    u = j.get("usage") or {}
    res = result(session=j.get("conversation_id"),
                 tokens=tokens(u.get("input_tokens"), u.get("cache_read_tokens"), u.get("output_tokens")) if u else None)
    denied = j.get("denied_actions") or []
    res["needs"] = [agy_need(d) for d in denied]
    if j.get("response") or denied:
        return {**res, "answer": (j.get("response") or "").strip()}
    return {**res, "error": f"status={j.get('status')} error={j.get('error')}"}


def agy_servers() -> list[str]:
    r = run(["agy", "mcp", "list"], 30)
    return [l.split()[0] for l in r.stdout.splitlines()[1:] if l.strip()] if r.returncode == 0 else []


def agy_need(d: dict, servers=None) -> str:
    """agy reports a denied MCP call as display_name "Mcp" + Server + Tool (first letters upper-cased)."""
    name = str(d.get("display_name") or "")
    if d.get("action") == "mcp" and name.lower().startswith("mcp"):
        for srv in sorted(agy_servers() if servers is None else servers, key=len, reverse=True):
            if name[3:].lower().startswith(srv.lower()) and len(name) > 3 + len(srv):
                tool = name[3 + len(srv):]
                return f"allow {srv}/{tool[0].lower() + tool[1:]}"
    return f"blocked {d.get('action')}: {name}"


def parse_codex(stdout: str) -> tuple[str | None, dict | None, list[str], list[str]]:
    session = toks = None
    errs, needs = [], []
    for e in events(stdout):
        t = e.get("type")
        item = e.get("item") or {}
        # shortcut: event shape guessed from codex source (mcp_tool_call.rs); not seen live yet
        if item.get("server") and item.get("tool") and "approval is unavailable" in json.dumps(item):
            needs.append(f"allow {item['server']}/{item['tool']}")
        if t == "thread.started":
            session = e.get("thread_id")
        elif t == "turn.completed":
            u = e.get("usage") or {}
            toks = tokens(u.get("input_tokens"), u.get("cached_input_tokens"), u.get("output_tokens"))
        elif t == "error":
            errs.append(str(e.get("message")))
        elif t == "turn.failed":
            errs.append(str((e.get("error") or {}).get("message")))
    return session, toks, errs[-2:], needs


def parse_kiro(stdout: str) -> dict:
    """kiro reports credits, not tokens."""
    res, chunks, credits, titles = result(needs=[]), [], None, {}
    for e in events(stdout):
        d = e.get("data") or {}
        res["session"] = d.get("sessionId") or res["session"]
        upd = d.get("update") or {}
        if upd.get("sessionUpdate") == "tool_call":
            titles[upd.get("toolCallId")] = str(upd.get("title") or "").removeprefix("Running: ")
        if upd.get("sessionUpdate") == "tool_call_update" and upd.get("status") == "failed" \
                and "not supported in non-interactive mode" in json.dumps(upd.get("content")):
            title = titles.get(upd.get("toolCallId")) or str(upd.get("title"))
            res["needs"].append(f"allow {title[1:]}" if title.startswith("@") else f"blocked {title}")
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
        with contextlib.suppress(OSError):  # still open in something the worker left running: not worth the answer
            out.unlink(missing_ok=True)


def call(agent: str, brief: str, a, model: str | None, effort: str | None = None, allow=()) -> dict:
    res = call_cli(agent, brief, a, model, effort, allow)
    # the worker's own NEEDS lines (a question, or a tool it was told is blocked); printed once, as `needs:`
    asked = [m.strip() for m in NEEDS.findall(res["answer"] or "")]
    if res["answer"]:
        res["answer"] = NEEDS.sub("", res["answer"]).strip()
    found = res.get("needs") or []
    if found:  # the CLI named the blocked tool exactly; the worker's guess of its name can be wrong
        asked = [x for x in asked if not x.startswith("allow ")]
    res["needs"] = list(dict.fromkeys([*found, *asked]))
    return res


def call_cli(agent: str, brief: str, a, model: str | None, effort: str | None, allow) -> dict:
    cmd = lambda out="", session=a.session: build_cmd(agent, brief, a.write, model, effort, session, out, allow)  # noqa: E731
    live = LIVE
    feed = (lambda stream, line: live.feed(agent, stream, line)) if live else None
    go = lambda c, stdin=None: run(c, a.timeout, feed, stdin)  # noqa: E731

    if agent not in BUILTIN:  # custom: plain stdout, no tokens or session
        r = go(cmd())
        if r.returncode == 0 and r.stdout.strip():
            return result(answer=r.stdout.strip(), model=model)
        return result(model=model, error=failure(r))

    if agent == "agy":
        r = go(cmd())
        res = parse_agy(r.stdout)
        if res["answer"] is None:  # quota errors may only show up on stderr
            res["error"] = f"exit {r.returncode}: {res['error']} {r.stderr.strip()[-300:]}".strip()
        return {**res, "model": model}

    if agent == "codex":
        r, ans = with_tempfile(lambda out: go(cmd(out), brief))
        session, toks, errs, needs = parse_codex(r.stdout)
        res = result(session=session, tokens=toks, model=model, needs=needs)
        if needs and not ans:
            return {**res, "answer": ""}
        if r.returncode == 0 and ans:
            return {**res, "answer": ans}
        errs = errs or [l for l in r.stderr.splitlines() if "ERROR" in l][-2:] or [r.stderr.strip()[-300:]]
        if r.returncode == 124 and r.stderr not in errs:  # what codex said before the timeout is not the whole story
            errs.append(r.stderr)
        return {**res, "error": "\n".join(errs).strip() or failure(r)}

    if agent == "kiro":
        r = go(cmd())
        res = {**parse_kiro(r.stdout), "model": model}
        if res["answer"] is None and res["needs"]:
            res["answer"] = ""
        if res["answer"] == "" and not res["needs"]:
            return {**res, "answer": None, "error": failure(r)}
        if res["answer"] is None:
            res["error"] = f"exit {r.returncode}: {res['error']} {r.stderr.strip()[-500:]}".strip()
        return res

    session = a.session or str(uuid.uuid4())
    r, usage = with_tempfile(lambda out: go(cmd(out, session)))
    toks, used_model = copilot_usage(usage)
    res = result(session=session, tokens=toks, model=used_model or model)
    if r.returncode == 0 and r.stdout.strip():
        return {**res, "answer": r.stdout.strip()}
    return {**res, "error": failure(r)}


def failure(r: subprocess.CompletedProcess) -> str:
    """Exit 0 with no answer is not a success: a CLI may print its quota message on stderr and still exit 0."""
    tail = r.stderr.strip()[-500:]
    return f"empty answer {tail}".strip() if r.returncode == 0 else f"exit {r.returncode}: {tail}"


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


def git_files() -> list[str] | None:
    """Files under the current folder that differ from HEAD or are untracked; None when git cannot say (no repo, no commit, timeout)."""
    files = []
    for cmd in (["git", "diff", "--name-only", "-z", "--relative", "HEAD"],  # -z: names as they are, else git quotes "mật-khẩu"
                ["git", "ls-files", "-z", "--others", "--exclude-standard"]):
        r = run(cmd, 60)
        if r.returncode:
            return None
        files += r.stdout.split("\0")
    return list(dict.fromkeys(f for f in files if f))


def changed_files() -> list[str] | None:
    files = git_files()
    if files is None:
        return None
    skipped = [f for f in files if sensitive(f)]
    if skipped:
        print(f"[--diff] skipped {len(skipped)} sensitive file(s): {', '.join(skipped)}. Add them to .gitignore.",
              file=sys.stderr)
    return [f for f in files if f not in skipped]


def read_log() -> list[dict]:
    return read_events(ROOT / ".handoff" / "log.jsonl", 2000)


def asked_model(r: dict) -> str | None:
    """The model a logged call asked for (None = the CLI's default). "model" may be the one the CLI says it used (copilot)."""
    return r.get("asked", r.get("model"))


def classify(error: str) -> str:
    """unsent | model | quota | auth | missing | transient | fatal. All but fatal move on to the next agent; fatal stops."""
    if UNSENT in error:
        return "unsent"
    if "not recognized as a known model" in error:  # agy: the plan no longer has it
        return "model"
    words = NOT_WORDS.sub("", error)
    if QUOTA.search(words):
        return "quota"
    if AUTH.search(words):
        return "auth"
    if "not found on PATH" in error:
        return "missing"
    return "transient" if TRANSIENT.search(error.strip()) else "fatal"


def stamp(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


def epoch(ts) -> float | None:
    try:
        return time.mktime(time.strptime(ts or "", "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError, OverflowError):
        return None


UNIT = {"d": 86400, "h": 3600, "m": 60, "s": 1}
DUR = re.compile(r"(\d+(?:\.\d+)?)\s*(d|days?|h|hrs?|hours?|m|mins?|minutes?|s|secs?|seconds?)(?![a-z])", re.I)


def clock(text: str, now: float) -> float | None:
    """'Dec 26th, 2026 1:20 PM' or '3:05 PM' (local time; a bare time already past means tomorrow) -> seconds from now."""
    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text).replace(",", " ")
    t = " ".join(t.split())
    for fmt in ("%b %d %Y %I:%M %p", "%B %d %Y %I:%M %p", "%b %d %I:%M %p", "%B %d %I:%M %p", "%I:%M %p", "%H:%M"):
        try:
            d = datetime.strptime(t, fmt)
        except ValueError:
            continue
        base = datetime.fromtimestamp(now)
        d = d.replace(year=base.year) if "%Y" not in fmt else d
        d = d.replace(month=base.month, day=base.day) if "%d" not in fmt else d
        secs = d.timestamp() - now
        return secs + 86400 if secs <= 0 and "%d" not in fmt else secs
    return None


def reset_at(error: str, now: float) -> float | None:
    """When a quota error says the limit resets (epoch), kept within [1 minute, 7 days] from now; None if it does not."""
    e = " ".join(error.split())
    secs = None
    if m := re.search(r"retry-after:?\s*(\d+)", e, re.I):
        secs = float(m.group(1))
    if secs is None and (m := re.search(r"\b(?:in|after)\s+((?:\d+(?:\.\d+)?\s*[a-z]+[\s,]*(?:and\s+)?)+)", e, re.I)):
        parts = DUR.findall(m.group(1))
        secs = sum(float(n) * UNIT[u[0].lower()] for n, u in parts) if parts else None
    if secs is None and (m := re.search(r"resets? at:?\s*(\d{4}-\d\d-\d\d[T ][\d:.]+(?:Z|[+-]\d\d:?\d\d)?)", e, re.I)):
        try:
            d = datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
            secs = d.timestamp() - now  # naive = local time
        except ValueError:
            pass
    if secs is None and (m := re.search(r"(?:try again|resets?|retry) at\s+([A-Za-z0-9 ,:]+?)\s*(?:[.)]|$)", e, re.I)):
        secs = clock(m.group(1), now)
    return None if secs is None else now + min(max(secs, 60), 7 * 86400)


def cooling() -> dict[tuple, dict]:
    """(agent, model) -> {reason, until} for agents to try last: quota/login errors until the reset time the error
    named (cool_until), else COOLDOWN_MIN after it; and a circuit breaker: 3 other errors in a row within 15 min
    -> 10 min, each failure right after that doubles it (max 60). A later success clears both."""
    if COOLDOWN_MIN <= 0:
        return {}
    now, out, brk = time.time(), {}, {}
    for r in read_log():
        t = epoch(r.get("ts"))
        if t is None:
            continue
        for e in [*(r.get("failed") or []), r]:
            key, err = (e.get("agent"), asked_model(e)), e.get("error") or ""
            if e is r and r.get("exit_code") == 0:
                out.pop(key, None)
                brk.pop(key, None)
                continue
            if e is r and r.get("exit_code") != 1:
                continue  # 5: its error is the summary (each try is in failed[]); 3/4: the worker did answer
            kind = e.get("kind") or classify(err)
            if kind in ("quota", "auth"):
                until = epoch(e.get("cool_until")) or t + COOLDOWN_MIN * 60
                if until > max(now, out.get(key, {}).get("until", 0)):
                    out[key] = {"reason": " ".join(err.split())[:60], "until": until}
            elif kind in ("transient", "fatal"):
                b = brk.setdefault(key, {"times": [], "trips": 0, "until": 0})
                if b["until"] and t >= b["until"]:  # half-open: it failed again right after cooling down
                    b["trips"] += 1
                    b["until"] = t + min(10 * 2 ** b["trips"], 60) * 60
                elif not b["until"]:
                    b["times"] = [x for x in b["times"] if x > t - 900] + [t]
                    if len(b["times"]) >= 3:
                        b["until"] = t + 600
    for key, b in brk.items():
        if b["until"] > max(now, out.get(key, {}).get("until", 0)):
            out[key] = {"reason": "lỗi liên tiếp", "until": b["until"]}
    return out


# set by each CLI for the commands it runs. Its own variable goes before AI_AGENT, which a CLI started inside another one inherits.
# codex and kiro checked live 2026-12-27; agy's name is only known from its binary (no quota); copilot has none we know of
CALLER_VARS = {"codex": "CODEX_THREAD_ID", "kiro": "KIRO_SESSION_ID", "agy": "ANTIGRAVITY_CONVERSATION_ID"}


def caller() -> str | None:
    """The agent CLI that runs this script (the orchestrator), None from a plain terminal or a CLI that does not say so."""
    own = next((name for name, var in CALLER_VARS.items() if os.environ.get(var)), None)
    return own or os.environ.get("AI_AGENT", "").split("_")[0][:40] or None  # claude-code_2-1-358_agent -> claude-code


def read_running() -> list[dict]:
    """Workers delegate.py is running now (.handoff/running/<pid>.json); files past their deadline are skipped."""
    out = []
    for f in (ROOT / ".handoff" / "running").glob("*.json"):
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # being written or removed right now
        if isinstance(r, dict) and r.get("deadline", 0) > time.time():
            out.append(r)
    return sorted(out, key=lambda r: r.get("started", 0))


def agy_other_quota(rows: list, cfg: dict) -> list:
    """The rows, with agy's second try behind agy's default model: Gemini and the other models (Claude, ...) have separate
    quotas, and the plan decides whether agy lists any others. The user's own order wins if it names that model."""
    # shortcut: takes agy's default model to be a Gemini one; ask `agy usage` if a plan's default is another
    models = (cfg["detected"].get("agy") or {}).get("models") or []
    other = AGY_FALLBACK_MODEL or next((m for m in models if not m.startswith("gemini")), None)
    if not other or ("agy", other) in [tuple(r[:2]) for r in rows]:
        return rows
    # no effort: that model may not take one
    return [x for r in rows for x in ([r, ("agy", other, None)] if tuple(r[:2]) == ("agy", None) else [r])]


def attempts(a, cfg: dict) -> tuple[list, str | None]:
    """(agent, model, effort) to try in order, and the tier when the agent is auto or --fallback is set."""
    named = a.agent != "auto"
    head = [(a.agent, a.model, a.effort)] if named else []
    if not a.session:
        head = agy_other_quota(head, cfg)
    if named and not a.fallback:
        return head, None
    tier = role_tier(roles()[a.role]) if a.role else "standard"
    tries = [(ag, m, e) if named else (ag, a.model or m, a.effort or e)
             for ag, m, e in (cfg["tiers"] or default_tiers(cfg)).get(tier, [])
             if (ag in BUILTIN or ag in cfg["custom"]) and shutil.which(executable(ag, cfg))
             and (ag, m) not in [h[:2] for h in head]]
    tries = agy_other_quota(tries, cfg)
    if a.write:
        tries = [t for t in tries if can_write(t[0], cfg)]
    if getattr(a, "review_of", None):  # a review by the agent that wrote the change is not independent
        tries = [t for t in tries if t[0] != a.review_of]
    cool = cooling()
    running = [r.get("agent") for r in read_running()]
    for ag in dict.fromkeys(h[0] for h in head):
        if running.count(ag) >= MAX_PARALLEL:
            print(f"[busy] {ag} đang chạy {running.count(ag)} lần (CROSSHAND_MAX_PARALLEL={MAX_PARALLEL})", file=sys.stderr)
    last = []
    for t in tries:
        ag, m = t[0], t[1]
        if (ag, m) in cool:
            c = cool[(ag, m)]
            print(f"[cooldown] {ag} {m or ''} xuống cuối tới {stamp(c['until'])}: {c['reason']}", file=sys.stderr)
        elif (cfg["detected"].get(ag) or {}).get("auth") == "missing":
            print(f"[login] {ag} xuống cuối: chưa đăng nhập (probe.py)", file=sys.stderr)
        elif running.count(ag) >= MAX_PARALLEL:
            print(f"[busy] {ag} xuống cuối: đang chạy {running.count(ag)} lần", file=sys.stderr)
        else:
            continue
        last.append(t)
    return head + [t for t in tries if t not in last] + last, tier


WARNED = set()


def snapshot(keep: bool = False) -> dict[str, tuple] | None:
    """Files that differ from HEAD (and untracked ones) -> (sha1, or None if deleted; bytes when keep and <= SNAP_MAX).
    None when git cannot say: that is not "no files", or --on-fail revert would delete the user's uncommitted work.
    Secret-looking files are hashed too, but their content never goes into a brief or the log."""
    files = git_files()
    if files is None:
        if "snapshot" not in WARNED:
            WARNED.add("snapshot")
            print("[--write] git cannot list the changed files (no repo, or no commit yet): what a failed worker changed is neither "
                  "tracked nor reverted", file=sys.stderr)
        return None
    out = {}
    for f in files:
        if f.startswith(".handoff/"):
            continue
        try:
            data = (ROOT / f).read_bytes()
        except OSError:
            out[f] = (None, None)
            continue
        out[f] = (hashlib.sha1(data).hexdigest(), data if keep and len(data) <= SNAP_MAX else None)
    return out


def touched(before: dict, after: dict) -> list[str]:
    """Changed, created or deleted since `before` (a file missing from a snapshot is as in HEAD)."""
    clean = ("clean", None)
    return sorted(f for f in before.keys() | after.keys() if before.get(f, clean)[0] != after.get(f, clean)[0])


def revert(files: list[str], before: dict) -> list[str]:
    """Put the files a failed worker touched back as they were when `before` was taken; returns the ones that are."""
    done = []
    # .gitignore first: if the worker changed it, files that were ignored all along (.env) look new, and must not be deleted
    for f in sorted(files, key=lambda f: Path(f).name != ".gitignore"):
        try:
            why = restore(f, before)
        except OSError as e:
            why = str(e)
        if why:
            print(f"[--on-fail revert] {f} not restored ({why})", file=sys.stderr)
        else:
            done.append(f)
    return sorted(done)


def restore(f: str, before: dict) -> str:
    """One file back to its state in `before`; returns why not, or "". Deletes only what git says is new and not ignored."""
    p = ROOT / f
    if f in before:
        sha, data = before[f]
        if sha is None:
            p.unlink(missing_ok=True)
        elif data is None:
            # shortcut: only dirty files <= 1 MB are kept in memory; use `git stash create` if bigger ones matter
            return "over 1 MB when the try started"
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        return ""
    tracked = run(["git", "ls-tree", "--name-only", "HEAD", "--", f], 30)
    if tracked.returncode:
        return "git did not answer"
    if tracked.stdout.strip():
        return "" if run(["git", "checkout", "HEAD", "--", f], 60).returncode == 0 else "git checkout failed"
    if run(["git", "check-ignore", "-q", "--", f], 30).returncode != 1:
        return "ignored by .gitignore, so it may be yours"
    p.unlink(missing_ok=True)
    return ""


def handoff(agent: str, model: str | None, error: str, events: list[dict], files: list[str], reverted: bool) -> str:
    """What a failed try did, for the next agent's brief; "" when it did nothing."""
    did = [e.get("text", "") for e in events if e.get("kind") in ("tool", "say")][-40:]
    summary = "; ".join(did)[-1200:]  # keeps the brief under the cmd.exe 8191-char limit of .cmd shims
    if not did and not files:
        return ""
    s = f" Agent {agent} ({model or 'model mặc định'}) dừng giữa chừng: {' '.join(error.split())[:120]}."
    if did:
        s += f" Việc nó đã làm: {summary}."
    if files and reverted:
        return s + " Các file nó sửa đã được trả về như cũ: " + ", ".join(files) + "."
    if files:
        return s + " File nó đã sửa: " + ", ".join(files) + ". Kiểm tra lại các file đó rồi làm tiếp, đừng làm lại từ đầu."
    return s + " Làm tiếp từ đó, đừng làm lại từ đầu."


def cleanup(what: str, step) -> str | None:
    """After a worker: a file that cannot be cleaned up is reported, it must not cost the answer."""
    try:
        return step()
    except OSError as e:
        print(f"[{what}] could not clean up: {e}", file=sys.stderr)
        return None


def exhausted(failed: list[dict]) -> str:
    why = "; ".join(f"{f['agent']}{' ' + f['model'] if f.get('model') else ''}: {f['error'] if f['kind'] in ('unsent', 'model') else f['kind']}"
                    + (f", hết nguội lúc {f['cool_until']}" if f.get("cool_until") else "") for f in failed)
    return f"không còn worker dùng được ({why}). Orchestrator tự làm task này."


class Usage(Exception):
    """Bad arguments: exit code 2, nothing logged, no worker called."""


def gate_command() -> str:
    """From the project file, never from argv: a --gate argument would let the delegate.py allow rule run any command."""
    f = ROOT / ".claude" / "gate.txt"
    try:
        lines = [l.strip() for l in f.read_text(encoding="utf-8").splitlines()]
    except OSError:
        lines = []
    cmd = next((l for l in lines if l and not l.startswith("#")), None)
    if not cmd:
        raise Usage(f"--gate: write the check command (e.g. npm test) on one line in {f}")
    return cmd


def run_gate(cmd: str, timeout: int) -> tuple[bool, str]:
    t0 = time.monotonic()
    r = run(cmd, timeout, shell=True)
    if r.returncode == 124 and r.stderr == f"timeout after {timeout}s":
        return False, f"gate: FAIL {r.stderr} ({cmd})"
    secs = round(time.monotonic() - t0, 1)
    if r.returncode == 0:
        return True, f"gate: pass ({secs}s, {cmd})"
    tail = "\n".join((r.stdout + "\n" + r.stderr).strip().splitlines()[-20:])
    return False, f"gate: FAIL exit {r.returncode} ({secs}s, {cmd})\n{tail}"


def prepare(a, cfg: dict) -> tuple[str, list, str | None]:
    """Check the arguments and build (brief, tries, tier); raises Usage. Shared by dispatch and --dry-run."""
    known = [*BUILTIN, *cfg["custom"]]
    if a.agent != "auto" and a.agent not in known:
        raise Usage(f"unknown agent '{a.agent}'. Available: auto, {', '.join(known)}")
    if a.agent == "auto" and a.session:
        raise Usage("--session needs the agent printed with the first answer, not auto")
    if a.write and a.agent != "auto" and not can_write(a.agent, cfg):
        why = "needs a verified --allow-tool rule" if a.agent == "copilot" else "no write_args in its config"
        raise Usage(f"{a.agent} --write not supported ({why})")
    if a.effort and a.agent in BUILTIN:
        allowed = cfg["detected"].get(a.agent, {}).get("efforts") or EFFORTS
        if a.effort not in allowed:
            raise Usage(f"--effort {a.effort} not supported by {a.agent}. Use: {', '.join(allowed)}")
    if a.label is not None and not (0 < len(a.label) <= 80 and a.label.isprintable()):
        raise Usage("--label: 1-80 printable characters (a short task name, no secrets)")
    if a.review and not a.write:
        raise Usage("--review reviews what a --write worker changed: add --write")
    if a.review and a.review != "auto" and a.review not in known:
        raise Usage(f"--review: unknown agent '{a.review}'. Available: auto, {', '.join(known)}")
    bad = [x for x in a.allow or [] if not ALLOW.match(x)]
    if bad:
        raise Usage(f"--allow takes server/tool (letters, digits, _ or -): {', '.join(bad)}")
    if a.on_fail != "keep" and not a.write:
        raise Usage("--on-fail revert undoes what a failed --write worker changed: add --write")
    if a.gate:
        gate_command()
    # a resumed session has already read the project files
    brief = a.brief + ("" if a.session else READ_FIRST) + RULES
    if a.role:
        known_roles = roles()
        if a.role not in known_roles:
            found = ", ".join(sorted(known_roles)) or "(no crosshand folder found; re-run install.py)"
            raise Usage(f"unknown role '{a.role}'. Available: {found}")
        f = known_roles[a.role]
        try:
            f = f.relative_to(ROOT)
        except ValueError:
            pass  # kit outside the project: keep the absolute path
        brief = f"Đóng vai và làm theo {f.as_posix()}. " + brief
    if a.diff:
        files = changed_files()
        if not files:
            raise Usage("--diff: no changed files (or not a git repo with a HEAD commit)")
        brief += " Các file thay đổi: " + ", ".join(files) + "."
    tries, tier = attempts(a, cfg)
    if not tries:
        raise Usage(f"no usable agent for tier '{tier}'{' with --write' if a.write else ''}"
                    " (run probe.py, or edit the tier list in panel.py)")
    return brief, tries, tier


def dispatch(a) -> dict:
    try:
        cfg = load_config()
        brief, tries, tier = prepare(a, cfg)
    except (Usage, ConfigError) as e:
        return result(error=str(e), rc=2)

    lock = ROOT / ".handoff" / "write.lock"
    if a.write:
        lock.parent.mkdir(exist_ok=True)
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return result(error=f"another worker is writing (lock: {lock}; delete it if stale)", rc=2)
        os.write(fd, f"{a.agent} pid={os.getpid()} {time.ctime()}\n".encode())
        os.close(fd)
    global LIVE
    status = ROOT / ".handoff" / "running" / f"{os.getpid()}.json"
    LIVE = live = Live(status.with_suffix(".log"))
    failed, notes, retried, res, i = [], [], set(), None, 0  # failed: logged so later calls can cool them down
    # agents after the first start a new session, so they still have to read the project
    fresh = brief.replace(a.brief + RULES, a.brief + READ_FIRST + RULES, 1) if a.session else brief
    try:
        while True:
            agent, model, effort = tries[i]
            n = len(failed) + 1
            mark_running(status, a, agent, model, effort, n)
            live.write("start", f"{agent} {model or ''} {effort or ''}" + (f" (lần {n})" if n > 1 else ""))
            seen = len(live.read())
            before = snapshot(a.on_fail == "revert") if a.write else None
            ta = a
            if i and a.session:
                ta = copy.copy(a)
                ta.session = None
                print(f"[fallback] {agent} chạy phiên mới (--session chỉ dùng cho {tries[0][0]})", file=sys.stderr)
            allow = list(dict.fromkeys([*cfg["allow"].get(agent, []), *(a.allow or [])]))
            # shortcut: only the last two handoffs go in, to stay under cmd.exe's 8191 chars; summarize more if needed
            res = call(agent, (fresh if i else brief) + "".join(notes[-2:]) + (AGY_SUFFIX if agent == "agy" else ""),
                       ta, model, effort, allow)
            res.update(agent=agent, asked=model, effort=effort, tier=tier, tries=n, failed=failed)
            if res["answer"] is not None:
                break
            kind = classify(res["error"])
            if kind == "fatal" or (kind == "model" and len(tries) == 1):  # one try: the full error says which models there are
                break
            after = snapshot() if before is not None else None
            files = touched(before, after) if after is not None else []
            entry = {"agent": agent, "model": model, "error": res["error"][:120], "kind": kind}
            until = reset_at(res["error"], time.time()) if kind == "quota" else None
            if until:
                entry["cool_until"] = stamp(until)
            if files:
                entry["touched"] = len(files)
            failed.append(entry)
            again = kind == "transient" and i not in retried and "timeout after" not in res["error"] and not files
            if agent == "agy" and model is None and kind != "quota" and not again and i + 1 < len(tries) and tries[i + 1][0] == "agy":
                tries.pop(i + 1)  # its other model is there for a used up quota; now it would fail, or wait for a timeout, once more
            last = i + 1 == len(tries) and not again
            if last:
                res.update(rc=5, error=exhausted(failed))
                break
            undo = a.on_fail == "revert"
            if undo and files:
                files = revert(files, before)
            # not the secret-looking ones: the note asks the next agent to look at these files
            note = handoff(agent, model, res["error"], live.read()[seen:], [f for f in files if not sensitive(f)], undo)
            if note:
                notes.append(note)
            if again:
                retried.add(i)
                print(f"[{agent} {model or ''} lỗi tạm: {res['error'][:120]}; thử lại 1 lần]", file=sys.stderr)
                continue
            i += 1
            print(f"[{agent} {model or ''} failed ({kind}): {res['error'][:120]}; retrying on {tries[i][0]} "
                  f"{tries[i][1] or ''}]", file=sys.stderr)
    finally:
        LIVE = None
        if a.write:  # first: nothing below may leave it behind
            cleanup("lock", lambda: when_free(lambda: lock.unlink(missing_ok=True)))
        live.flush()
        transcript = cleanup("transcript", lambda: keep_transcript(live.path, (res or {}).get("agent") or a.agent))
        cleanup("status", lambda: when_free(lambda: status.unlink(missing_ok=True)))
    res["transcript"] = transcript
    return res


def mark_running(path: Path, a, agent: str, model: str | None, effort: str | None, attempt: int) -> None:
    """.handoff/running/<pid>.json while a worker runs, for panel.py; never printed, so it costs no tokens.
    task = start of the caller's brief: the file is local, gitignored and deleted when the call ends."""
    now = time.time()
    info = {"pid": os.getpid(), "agent": agent, "model": model, "effort": effort, "role": a.role, "write": a.write,
            "label": a.label, "review_of": getattr(a, "review_of", None), "attempt": attempt, "session": a.session, "caller": caller(), "task": " ".join(a.brief.split())[:200],
            "started": now, "deadline": now + a.timeout + 60}  # a hard kill skips `finally`: readers drop it then
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if attempt > 1:
            info["started"] = json.loads(path.read_text(encoding="utf-8")).get("started", now)
        path.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    except (OSError, ValueError) as e:
        print(f"[status] could not write {path}: {e}", file=sys.stderr)


def log(a, info: dict, res: dict) -> None:
    """One line per call in .handoff/log.jsonl; the brief is left out (it may hold secrets)."""
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **info, "asked": res.get("asked", a.model), "effort": res.get("effort", a.effort),
            "role": a.role, "tier": res.get("tier"), "tries": res.get("tries"), "write": a.write, "diff": a.diff,
            "error": (res["error"] or "")[:200] or None, "label": a.label, "failed": res.get("failed") or None,
            "gate": res.get("gate"), "review_of": getattr(a, "review_of", None), "needs": res.get("needs") or None,
            "allow": a.allow or None, "caller": caller(), "transcript": res.get("transcript"),
            "resume": resume_cmd(info["agent"], info["session"]), "cwd": str(ROOT)}
    try:
        (ROOT / ".handoff").mkdir(exist_ok=True)
        with open(ROOT / ".handoff" / "log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[log] could not write .handoff/log.jsonl: {e}", file=sys.stderr)


def finish(a, res: dict, t0: float) -> tuple[int, dict]:
    """Exit code and the summary of one call; logs it unless it was a usage error."""
    rc = res["rc"] if res["rc"] is not None else (0 if res["answer"] is not None else 1)
    if rc in (0, 3) and res.get("needs"):
        rc = 4  # the worker stopped for an approval or an answer: resume it with --session
    info = {"agent": res.get("agent") or a.agent, "model": res["model"], "seconds": round(time.monotonic() - t0, 1),
            "exit_code": rc, "session": res["session"], "tokens": res["tokens"]}
    if rc != 2:  # usage errors never reached a worker
        log(a, info, res)
    return rc, info


def text(a, res: dict, rc: int) -> str:
    if res["answer"] is None:
        return res["error"] if rc in (2, 5) else f"{res.get('agent') or a.agent} failed: {res['error']}"
    out = [res["answer"]] if res["answer"] else []
    out += [f"needs: {n}" for n in res.get("needs") or []]
    if res["session"]:
        out.append(f"session: {res['session']}")
    if res["agent"] != a.agent:  # auto or --fallback: the session belongs to this one
        out.append(f"agent: {res['agent']}")
    return "\n".join(out)


def review(a, writer: str) -> argparse.Namespace:
    """Read-only reviewer call on the change the writer just made, by another agent."""
    agent = a.review
    if agent == writer:
        print(f"[--review] {writer} wrote this change, so auto picks another reviewer", file=sys.stderr)
        agent = "auto"
    # every flag is spelled out, not copied: the writer's rights (--allow) and --on-fail are not the reviewer's
    # shortcut: --diff lists every changed file, not only the writer's; use a clean tree if that matters
    return argparse.Namespace(agent=agent, brief="Review thay đổi worker trước vừa làm cho việc: " + " ".join(a.brief.split())[:300],
                              role="reviewer", diff=True, review_of=writer, write=False, on_fail="keep", allow=None,
                              session=None, model=None, effort=None, review=None, gate=False,
                              timeout=a.timeout, label=a.label, fallback=a.fallback)


def dry_run(a) -> int:
    try:
        brief, tries, tier = prepare(a, load_config())
    except (Usage, ConfigError) as e:
        print(e)
        return 2
    print(f"tier: {tier or '-'}  role: {a.role or '-'}  brief: {len(brief)} ký tự  (không gọi AI)")
    for i, (ag, m, e) in enumerate(tries, 1):
        print(f"  {i}. {ag}  {m or 'mặc định'}  {e or '-'}")
    if a.gate:
        print(f"gate: {gate_command()}")
    if a.review:
        print(f"review: {a.review}, role reviewer, chỉ đọc; nếu trùng agent vừa ghi thì auto chọn agent khác")
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # Windows console default (cp1252) cannot print Vietnamese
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
    p.add_argument("--label", help="short task name shown in the log and panel (no secrets)")
    p.add_argument("--gate", action="store_true", help="after the worker, run the command in .claude/gate.txt")
    p.add_argument("--review", nargs="?", const="auto", metavar="AGENT",
                   help="with --write: a different agent reviews the change (default auto)")
    p.add_argument("--dry-run", action="store_true", help="print which agents would be tried; no AI call")
    p.add_argument("--fallback", action="store_true",
                   help="named agent: on a quota/login/transient error go on with the role's tier list")
    p.add_argument("--on-fail", choices=("keep", "revert"), default="keep",
                   help="with --write: files a failed worker changed are kept for the next agent (default) or reverted")
    p.add_argument("--allow", action="append", metavar="SERVER/TOOL",
                   help="let the worker call this MCP tool in this run (repeatable); after a `needs: allow` answer")
    a = p.parse_args()  # bad args -> usage + exit 2
    for name in ("SIGTERM", "SIGHUP"):  # whoever stops this script means the worker too: run() then kills it and the lock goes
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda n, _: sys.exit(128 + n))
    refresh_kit()
    if a.list_roles:
        for name, f in sorted(roles().items()):
            print(f"{name:22} {f}")
        return 0
    if not (a.agent and a.brief):
        p.error("agent and brief are required")
    if a.dry_run:
        return dry_run(a)

    t0 = time.monotonic()
    res = dispatch(a)
    gate_msg = None
    done = res["answer"] is not None and not res.get("needs")
    if a.gate and done:
        ok, gate_msg = run_gate(gate_command(), a.timeout)
        res.update(gate="pass" if ok else "fail", rc=None if ok else 3)
    rc, info = finish(a, res, t0)
    out = {**info, "answer": res["answer"], "error": res["error"] or None, "needs": res.get("needs") or None}
    lines = [text(a, res, rc)] + ([gate_msg] if gate_msg else [])

    if a.review and done:
        r, t1 = review(a, res["agent"]), time.monotonic()
        rres = dispatch(r)
        rrc, rinfo = finish(r, rres, t1)
        out["gate"], out["review"] = res.get("gate"), {**rinfo, "answer": rres["answer"], "error": rres["error"] or None,
                                                      "needs": rres.get("needs") or None}
        lines.append(f"--- review ({rres.get('agent') or r.agent}) ---\n" + text(r, rres, rrc))
        if rc == 0 and rrc != 0:
            rc = out["exit_code"] = 6  # the change is there, its review is not; a failed gate (3) says more
    elif gate_msg:
        out["gate"] = res["gate"]

    print(json.dumps(out, ensure_ascii=False) if a.json else "\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
