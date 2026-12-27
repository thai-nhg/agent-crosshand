"""Find the agent CLIs on this machine and list their models. Makes no AI call unless --ping.

Usage: uv run <path>/probe.py [--ping]
Step 1 looks for each known CLI (and each custom agent) on PATH; step 2 asks each one found for its models
(a local command or cache file). The result goes to "detected" in ~/.agent-crosshand/agents.json;
"custom" and "tiers" (your edits from panel.py) are kept.
--ping also sends "Reply OK" to each agent to check it is logged in (uses a little quota).
"""
import json
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delegate  # noqa: E402


def agy_models(text: str) -> list[str]:
    # "gemini-x-high<TAB>Gemini X (High)"; skips the "Fetching available models..." line
    return [line.split("\t")[0].strip() for line in text.splitlines() if "\t" in line]


def kiro_models(text: str) -> list[str]:
    return [m["model_id"] for m in json.loads(text).get("models", []) if m.get("model_id")]


def codex_models(cache: dict) -> tuple[list[str], list[str]]:
    """Listed models and the union of their reasoning efforts, from ~/.codex/models_cache.json."""
    models, efforts = [], []
    for m in cache.get("models", []):
        if m.get("visibility") == "list" and m.get("slug"):
            models.append(m["slug"])
            efforts += [e["effort"] for e in m.get("supported_reasoning_levels", []) if e.get("effort")]
    return models, list(dict.fromkeys(efforts))


def copilot_models(text: str) -> list[str]:
    """The `- "name"` lines right after the `model` entry of `copilot help config`."""
    lines, out = text.splitlines(), []
    start = next((i for i, l in enumerate(lines) if l.strip().startswith("`model`")), None)
    if start is None:
        return []
    for line in lines[start + 1:]:
        s = line.strip()
        if not (s.startswith('- "') and s.endswith('"')):
            break
        out.append(s[3:-1])
    return out


# login checks that make no AI call (from each CLI's --help, 2026-12-11); copilot has none, so its login is "unknown".
# Only the exit code is kept: the output names the account.
AUTH_CMD = {"codex": ["codex", "login", "status"], "kiro": ["kiro-cli", "whoami"], "agy": ["agy", "login", "--status"]}
LOGIN_CMD = {"codex": "codex login", "kiro": "kiro-cli login", "agy": "agy login", "copilot": "copilot login"}


def auth_status(agent: str) -> str:
    if agent not in AUTH_CMD:
        return "unknown"
    rc = delegate.run(AUTH_CMD[agent], 30).returncode
    return "ok" if rc == 0 else "unknown" if rc in (124, 127) else "missing"


def first_words(text: str) -> list[str]:
    return [line.split()[0] for line in text.splitlines() if line.strip()]


def list_models(agent: str, cfg: dict) -> tuple[list[str], list[str] | None]:
    """(models, efforts or None). Raises on failure; the caller records the error."""
    def out(cmd):
        r = delegate.run(cmd, 60)
        if r.returncode:
            raise RuntimeError(f"{' '.join(cmd)}: exit {r.returncode} {r.stderr.strip()[-200:]}")
        return r.stdout
    if agent == "agy":
        return agy_models(out(["agy", "models"])), None
    if agent == "kiro":
        return kiro_models(out(["kiro-cli", "chat", "--list-models", "--format", "json"])), None
    if agent == "codex":
        cache = Path.home() / ".codex" / "models_cache.json"
        return codex_models(json.loads(cache.read_text(encoding="utf-8")))
    if agent == "copilot":
        return copilot_models(out(["copilot", "help", "config"])), None
    cmd = cfg["custom"][agent].get("models_cmd")
    return (first_words(out(cmd)) if cmd else []), None


def probe(ping: bool = False) -> dict:
    cfg = delegate.load_config()
    detected = {}
    for agent in [*delegate.BUILTIN, *cfg["custom"]]:
        path = shutil.which(delegate.executable(agent, cfg))
        if not path:
            continue
        entry = {"bin": path, "models": [], "efforts": None, "error": None,
                 "probed_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        try:
            entry["models"], entry["efforts"] = list_models(agent, cfg)
        except Exception as e:  # one broken CLI must not stop the probe
            entry["error"] = str(e)[:300]
        entry["auth"], entry["auth_checked"] = auth_status(agent), entry["probed_at"]
        if ping:
            res = delegate.call(agent, "Reply with exactly: OK", SimpleNamespace(
                write=False, session=None, timeout=180), None)
            entry["ping"] = "ok" if res["answer"] is not None else res["error"][:300]
        detected[agent] = entry
    with delegate.CONFIG_LOCK:
        cfg = delegate.load_config()  # again: the scan takes a while, and the user may have saved in the panel meanwhile
        cfg["detected"] = {a: e for a, e in detected.items() if a in delegate.BUILTIN or a in cfg["custom"]}
        delegate.save_config(cfg)
    return cfg


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        cfg = probe(ping="--ping" in sys.argv[1:])
    except delegate.ConfigError as e:
        print(e)
        return 2
    print(f"Saved {delegate.CONFIG}")
    for agent, e in cfg["detected"].items():
        extra = f"  ERROR: {e['error']}" if e["error"] else ""
        ping = f"  ping: {e['ping']}" if "ping" in e else ""
        login = f"  NOT LOGGED IN: run {LOGIN_CMD.get(agent, agent + ' login')}" if e.get("auth") == "missing" else ""
        print(f"  {agent:10} {len(e['models'])} models{extra}{ping}{login}")
    missing = [a for a in delegate.BUILTIN if a not in cfg["detected"]]
    if missing:
        print(f"  not found: {', '.join(missing)}")
    if not cfg["detected"]:
        print("No agent CLI found. Install one, or add a custom agent in panel.py.")
    print("Tier list: " + ("your edits (panel.py)" if cfg["tiers"] else "defaults from the agents found"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
