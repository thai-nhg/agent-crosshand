"""Install the delegation kit into a project.

Usage: uv run scripts/install.py <project-dir> [--quiet]   (or, installed with uv tool: agent-crosshand install <project-dir>)
Copies the scripts (SCRIPTS below), crosshand/ (role docs) and the /ach-overview|panel|probe|room commands (commands/) into
<project>/.claude/, and the ach skill for Codex/agy into <project>/.agents/skills/ach/ (all overwritten on re-run), probes this machine's agent CLIs into ~/.agent-crosshand/agents.json, and creates AGENTS.md, CLAUDE.md and
.handoff/STATE.md only if missing (an existing AGENTS.md just gets the Dispatch section appended),
and adds `.handoff/` to the project's .gitignore.
Never touches settings.json: it prints the permission rule for you to add.
Writes .claude/crosshand-version.json (version, commit, tool|clone) so a newer agent-crosshand can refresh .claude/.
--quiet (used by that refresh): no probe, no hints, one line of output.
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT / "scripts"))
import delegate  # noqa: E402

SCRIPTS = ("delegate.py", "probe.py", "panel.py", "room.py", "room_mcp.py", "console_win.py")


def main() -> int:
    argv = [x for x in sys.argv[1:] if x != "--quiet"]
    quiet = len(argv) < len(sys.argv) - 1
    say = (lambda *a, **k: None) if quiet else print  # noqa: E731
    if len(argv) != 1 or not Path(argv[0]).is_dir():
        print(__doc__)
        return 2
    target = Path(argv[0]).resolve()
    if target == KIT:
        print("Refusing to install into the kit itself.")
        return 2

    (target / ".claude").mkdir(exist_ok=True)
    for script in SCRIPTS:
        shutil.copy2(KIT / "scripts" / script, target / ".claude" / script)
        say(f"updated  .claude/{script}")
    shutil.rmtree(target / ".claude" / "AI_ORCHESTRATION", ignore_errors=True)  # the kit's former folder name
    shutil.copytree(KIT / "crosshand", target / ".claude" / "crosshand", dirs_exist_ok=True)
    say("updated  .claude/crosshand/ (roles for --role)")
    commands = target / ".claude" / "commands"
    commands.mkdir(exist_ok=True)
    # older names of these commands: /aio, then /aio-overview|panel|probe and the aio skill
    for old in ("aio.md", "aio-overview.md", "aio-panel.md", "aio-probe.md"):
        (commands / old).unlink(missing_ok=True)
    shutil.rmtree(target / ".agents" / "skills" / "aio", ignore_errors=True)
    for cmd in sorted((KIT / "templates" / "commands").glob("*.md")):
        shutil.copy2(cmd, commands / cmd.name)
        say(f"updated  .claude/commands/{cmd.name} (/{cmd.stem})")
    # Codex ($ach) and agy (/ach) both load repo skills from .agents/skills/<name>/SKILL.md
    (target / ".agents" / "skills" / "ach").mkdir(parents=True, exist_ok=True)
    shutil.copy2(KIT / ".agents" / "skills" / "ach" / "SKILL.md", target / ".agents" / "skills" / "ach" / "SKILL.md")
    say("updated  .agents/skills/ach/SKILL.md (Codex: $ach overview, agy: /ach overview)")

    template = (KIT / "templates" / "AGENTS.md").read_text(encoding="utf-8")
    agents = target / "AGENTS.md"
    if not agents.exists():
        agents.write_text(template, encoding="utf-8")
        say("created  AGENTS.md")
    elif "## Dispatch" not in agents.read_text(encoding="utf-8"):
        with agents.open("a", encoding="utf-8") as f:
            f.write("\n" + template[template.index("## Dispatch"):])
        say("appended Dispatch section to existing AGENTS.md")
    else:
        say("kept     AGENTS.md (already has a Dispatch section)")

    state = target / ".handoff" / "STATE.md"
    if not state.exists():
        state.parent.mkdir(exist_ok=True)
        shutil.copy2(KIT / "templates" / "STATE.md", state)
        say("created  .handoff/STATE.md")

    # .handoff/ is per-machine state (STATE.md, write.lock): keep it out of the project's git
    ignore = target / ".gitignore"
    text = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
    if not {".handoff/", ".handoff", "/.handoff/"} & {l.strip() for l in text.splitlines()}:
        with ignore.open("a", encoding="utf-8") as f:
            f.write(("\n" if text and not text.endswith("\n") else "") + ".handoff/\n")
        say("updated  .gitignore (.handoff/)")

    claude_md = target / "CLAUDE.md"
    if not claude_md.exists():
        claude_md.write_text("@AGENTS.md\n", encoding="utf-8")
        say("created  CLAUDE.md")
    elif "@AGENTS.md" not in claude_md.read_text(encoding="utf-8"):
        say("NOTE: add the line `@AGENTS.md` to your CLAUDE.md so Claude Code loads it")

    info = {**delegate.kit_version(KIT), "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (target / ".claude" / "crosshand-version.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    if quiet:
        print(f"agent-crosshand {info['version']} installed in {target / '.claude'}")
        return 0
    say(f"updated  .claude/crosshand-version.json ({info['version']}, {info['source']})")
    print("\nProbing agent CLIs on this machine (no AI call):", flush=True)
    subprocess.run([sys.executable, str(target / ".claude" / "probe.py")], cwd=target)
    print("In Claude Code: /ach-overview (summary), /ach-panel (edit the priority list, add an agent), /ach-probe, /ach-room <goal>"
          "\n(agy: /ach overview, Codex: $ach overview)")

    print("\nOptional: put your check command (e.g. npm test) on one line in .claude/gate.txt for delegate.py --gate.")
    print('\nAdd to .claude/settings.json (permissions.allow):\n  "Bash(uv run .claude/delegate.py:*)"\n'
          '  "Bash(uv run .claude/probe.py:*)"\n  "Bash(uv run .claude/room.py:*)"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
