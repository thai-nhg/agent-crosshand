"""Read the screen of another process's Windows console and type into it (used by room.py; no tmux, no WSL).

A process can be attached to one console only, so the work is done by a small helper process per window:
Console(pid) starts `python console_win.py <pid>`, which attaches to that window and answers JSON lines on stdin.
"""
import ctypes as C
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

ENTER = ("\r", 13, 28)  # char, virtual key, scan code
ESC = ("\x1b", 27, 1)
TIMEOUT = 5


class Console:
    """The window of process `pid`. Every method raises OSError when the window cannot be reached."""

    def __init__(self, pid: int):
        self.pid, self.p = pid, None

    def _start(self) -> None:
        self.p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(self.pid)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, encoding="utf-8", creationflags=subprocess.DETACHED_PROCESS)
        self.replies: queue.Queue = queue.Queue()

        def pump(out, replies):
            for line in out:
                replies.put(line)
            replies.put("")  # helper ended
            out.close()
        threading.Thread(target=pump, args=(self.p.stdout, self.replies), daemon=True).start()

    def _ask(self, op: str, text: str = "") -> str:
        if self.p is None or self.p.poll() is not None:  # first use, or the helper died: a new one
            self.close()
            self._start()
        try:
            self.p.stdin.write(json.dumps({"op": op, "text": text}) + "\n")
            self.p.stdin.flush()
            r = json.loads(self.replies.get(timeout=TIMEOUT) or '{"error": "console closed"}')
        except (OSError, ValueError, queue.Empty) as e:
            self.close()  # a late reply must not be taken for the answer to the next question
            raise OSError(f"console did not answer: {e!r}") from e
        if "error" in r:
            raise OSError(r["error"])
        return r["ok"]

    def screen(self) -> str:
        return self._ask("screen")

    def type(self, text: str) -> None:
        self._ask("type", text)

    def enter(self) -> None:
        self._ask("enter")

    def esc(self) -> None:
        self._ask("esc")

    def close(self) -> None:
        p, self.p = self.p, None
        if p:
            p.kill()
            p.wait()
            try:
                p.stdin.close()
            except OSError:  # the unsent rest of a broken pipe
                pass


def kernel():
    from ctypes import wintypes as W
    k = C.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = W.HANDLE
    k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    k.GetProcessTimes.argtypes = [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4
    k.GetExitCodeProcess.argtypes = [W.HANDLE, C.POINTER(W.DWORD)]
    k.CloseHandle.argtypes = [W.HANDLE]
    return k, W


def born(pid: int) -> int | None:
    """Creation time of a running process, else None. pid + born names one process even after the pid is reused."""
    if sys.platform != "win32" or not pid:
        return None
    k, W = kernel()
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t, code = [W.FILETIME() for _ in range(4)], W.DWORD()
        if not k.GetProcessTimes(h, *[C.byref(x) for x in t]) or not k.GetExitCodeProcess(h, C.byref(code)):
            return None
        return (t[0].dwHighDateTime << 32 | t[0].dwLowDateTime) if code.value == 259 else None  # 259 = STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def kill_tree(pid: int, created: int | None) -> None:
    """End the process and its children, only if it is still the process we started."""
    if created and born(pid) == created:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)


def helper(pid: int) -> None:
    k, W = kernel()

    class Key(C.Structure):
        _fields_ = [("down", W.BOOL), ("repeat", W.WORD), ("vk", W.WORD), ("scan", W.WORD), ("ch", W.WCHAR), ("ctrl", W.DWORD)]

    class Record(C.Structure):  # INPUT_RECORD; the key event is the largest member of its union
        _fields_ = [("type", W.WORD), ("key", Key)]

    class Info(C.Structure):
        _fields_ = [("size", W._COORD), ("cursor", W._COORD), ("attr", W.WORD), ("win", W.SMALL_RECT), ("max", W._COORD)]
    k.CreateFileW.restype = W.HANDLE
    k.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    k.WriteConsoleInputW.argtypes = [W.HANDLE, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
    k.ReadConsoleOutputCharacterW.argtypes = [W.HANDLE, W.LPWSTR, W.DWORD, W._COORD, C.POINTER(W.DWORD)]
    k.GetConsoleScreenBufferInfo.argtypes = [W.HANDLE, C.POINTER(Info)]

    def check(ok) -> None:
        if not ok:
            raise C.WinError(C.get_last_error())

    def with_handle(name: str, fn):
        # opened per call: a full-screen program switches the active screen buffer
        h = k.CreateFileW(name, 0xC0000000, 3, None, 3, 0, None)
        check(h and h != W.HANDLE(-1).value)
        try:
            return fn(h)
        finally:
            k.CloseHandle(h)

    def press(keys: list) -> str:
        recs = (Record * (2 * len(keys)))()
        for i, (ch, vk, scan) in enumerate(keys):
            for j, down in enumerate((1, 0)):
                recs[2 * i + j] = Record(1, Key(down, 1, vk, scan, ch, 0))

        def write(h):
            n = W.DWORD()
            check(k.WriteConsoleInputW(h, recs, len(recs), C.byref(n)) and n.value == len(recs))
        with_handle("CONIN$", write)
        return ""

    def screen() -> str:
        def read(h):
            i = Info()
            check(k.GetConsoleScreenBufferInfo(h, C.byref(i)))
            lines = []
            for y in range(i.win.Top, i.win.Bottom + 1):
                buf, n = C.create_unicode_buffer(i.size.X + 1), W.DWORD()
                check(k.ReadConsoleOutputCharacterW(h, buf, i.size.X, W._COORD(0, y), C.byref(n)))
                lines.append(buf[:n.value].rstrip())
            return "\n".join(lines)
        return with_handle("CONOUT$", read)
    ops = {"screen": lambda t: screen(), "type": lambda t: press([(ch, 0, 0) for ch in t]),
           "enter": lambda t: press([ENTER]), "esc": lambda t: press([ESC])}
    k.FreeConsole()
    attached = False
    for line in sys.stdin:
        m = json.loads(line)
        try:
            for _ in range(20):  # the window may still be opening
                attached = attached or bool(k.AttachConsole(pid))
                if attached:
                    break
                time.sleep(0.1)
            check(attached)
            k.SetConsoleCtrlHandler(None, True)  # Ctrl+C in that window is for the agent, not for this helper
            r = {"ok": ops[m["op"]](m["text"])}
        except OSError as e:
            r = {"error": str(e)}
        print(json.dumps(r), flush=True)


if __name__ == "__main__":
    helper(int(sys.argv[1]))
