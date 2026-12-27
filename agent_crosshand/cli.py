"""agent-crosshand: install the kit into a project, upgrade it, print its version.

  agent-crosshand install [project] [--quiet]   copy the kit into <project>/.claude (default: this folder)
  agent-crosshand upgrade [project]             uv tool upgrade agent-crosshand, then install again
  agent-crosshand version [--json]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE / "kit" if (HERE / "kit").is_dir() else HERE.parent  # installed wheel, or run from a clone
sys.path.insert(0, str(KIT / "scripts"))
import delegate  # noqa: E402


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog=delegate.TOOL, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install", help="copy the kit into <project>/.claude")
    i.add_argument("project", nargs="?", default=".")
    i.add_argument("--quiet", action="store_true", help="one line of output, no probe")
    u = sub.add_parser("upgrade", help="uv tool upgrade agent-crosshand, then install into the project again")
    u.add_argument("project", nargs="?", default=".")
    v = sub.add_parser("version")
    v.add_argument("--json", action="store_true")
    a = p.parse_args()

    if a.cmd == "version":
        info = delegate.kit_version(KIT)
        print(json.dumps(info) if a.json else f"{delegate.TOOL} {info['version']} "
              f"({(info['commit'] or '-')[:7]}, {info['source']})")
        return 0
    if a.cmd == "install":
        return subprocess.call([sys.executable, str(KIT / "scripts" / "install.py"), a.project,
                                *(["--quiet"] if a.quiet else [])])
    uv = shutil.which("uv")
    if not uv:
        print("uv not found on PATH: https://docs.astral.sh/uv/", file=sys.stderr)
        return 1
    project = str(Path(a.project).resolve())
    if sys.platform == "win32":
        # Windows locks the running agent-crosshand.exe, so uv cannot replace it: upgrade once this process has exited
        # the paths go through variables: cmd.exe would act on & or % in a folder name
        subprocess.Popen(f'ping -n 3 127.0.0.1 >nul & "%CROSSHAND_UV%" tool upgrade {delegate.TOOL} && {delegate.TOOL} install "%CROSSHAND_PROJECT%"',
                         shell=True, env={**os.environ, "CROSSHAND_UV": uv, "CROSSHAND_PROJECT": project})
        print("Upgrading in a moment, after this command exits (Windows locks the running program).")
        return 0
    rc = subprocess.call([uv, "tool", "upgrade", delegate.TOOL])
    if rc:
        print(f"Upgrade failed. Run `uv tool upgrade {delegate.TOOL}` yourself, then `{delegate.TOOL} install`.",
              file=sys.stderr)
        return rc
    # the new version is a new program: let it do the install
    return subprocess.call([shutil.which(delegate.TOOL) or delegate.TOOL, "install", project])


if __name__ == "__main__":
    sys.exit(main())
