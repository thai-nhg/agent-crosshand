"""Install the delegation kit into a project.

Usage: uv run scripts/install.py <project-dir>
Copies delegate.py, probe.py, panel.py, AI_ORCHESTRATION/ (role docs) and the /aio-overview|panel|probe commands (commands/) into
<project>/.claude/, and the aio skill for Codex/agy into <project>/.agents/skills/aio/ (all overwritten on re-run), probes this machine's agent CLIs into ~/.ai-orchestration/agents.json, and creates AGENTS.md, CLAUDE.md and
.handoff/STATE.md only if missing (an existing AGENTS.md just gets the Dispatch section appended),
and adds `.handoff/` to the project's .gitignore.
Never touches settings.json: it prints the permission rule for you to add.
"""
import shutil
import subprocess
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent


def main() -> int:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        print(__doc__)
        return 2
    target = Path(sys.argv[1]).resolve()
    if target == KIT:
        print("Refusing to install into the kit itself.")
        return 2

    (target / ".claude").mkdir(exist_ok=True)
    for script in ("delegate.py", "probe.py", "panel.py"):
        shutil.copy2(KIT / "scripts" / script, target / ".claude" / script)
        print(f"updated  .claude/{script}")
    shutil.copytree(KIT / "AI_ORCHESTRATION", target / ".claude" / "AI_ORCHESTRATION", dirs_exist_ok=True)
    print("updated  .claude/AI_ORCHESTRATION/ (roles for --role)")
    commands = target / ".claude" / "commands"
    commands.mkdir(exist_ok=True)
    (commands / "aio.md").unlink(missing_ok=True)  # replaced by the three aio-*.md below
    for cmd in sorted((KIT / "templates" / "commands").glob("*.md")):
        shutil.copy2(cmd, commands / cmd.name)
        print(f"updated  .claude/commands/{cmd.name} (/{cmd.stem})")
    # Codex ($aio) and agy (/aio) both load repo skills from .agents/skills/<name>/SKILL.md
    (target / ".agents" / "skills" / "aio").mkdir(parents=True, exist_ok=True)
    shutil.copy2(KIT / ".agents" / "skills" / "aio" / "SKILL.md", target / ".agents" / "skills" / "aio" / "SKILL.md")
    print("updated  .agents/skills/aio/SKILL.md (Codex: $aio overview, agy: /aio overview)")

    template = (KIT / "templates" / "AGENTS.md").read_text(encoding="utf-8")
    agents = target / "AGENTS.md"
    if not agents.exists():
        agents.write_text(template, encoding="utf-8")
        print("created  AGENTS.md")
    elif "## Dispatch" not in agents.read_text(encoding="utf-8"):
        with agents.open("a", encoding="utf-8") as f:
            f.write("\n" + template[template.index("## Dispatch"):])
        print("appended Dispatch section to existing AGENTS.md")
    else:
        print("kept     AGENTS.md (already has a Dispatch section)")

    state = target / ".handoff" / "STATE.md"
    if not state.exists():
        state.parent.mkdir(exist_ok=True)
        shutil.copy2(KIT / "templates" / "STATE.md", state)
        print("created  .handoff/STATE.md")

    # .handoff/ is per-machine state (STATE.md, write.lock): keep it out of the project's git
    ignore = target / ".gitignore"
    text = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
    if not {".handoff/", ".handoff", "/.handoff/"} & {l.strip() for l in text.splitlines()}:
        with ignore.open("a", encoding="utf-8") as f:
            f.write(("\n" if text and not text.endswith("\n") else "") + ".handoff/\n")
        print("updated  .gitignore (.handoff/)")

    claude_md = target / "CLAUDE.md"
    if not claude_md.exists():
        claude_md.write_text("@AGENTS.md\n", encoding="utf-8")
        print("created  CLAUDE.md")
    elif "@AGENTS.md" not in claude_md.read_text(encoding="utf-8"):
        print("NOTE: add the line `@AGENTS.md` to your CLAUDE.md so Claude Code loads it")

    print("\nProbing agent CLIs on this machine (no AI call):", flush=True)
    subprocess.run([sys.executable, str(target / ".claude" / "probe.py")], cwd=target)
    print("In Claude Code: /aio-overview (summary), /aio-panel (edit the priority list, add an agent), /aio-probe"
          "\n(agy: /aio overview, Codex: $aio overview)")

    print('\nAdd to .claude/settings.json (permissions.allow):\n  "Bash(uv run .claude/delegate.py:*)"\n'
          '  "Bash(uv run .claude/probe.py:*)"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
