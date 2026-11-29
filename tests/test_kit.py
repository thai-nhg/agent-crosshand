"""Kit self-check without calling real workers: uv run python -m unittest discover tests"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent


def py(script: Path, *args: str, cwd: Path = KIT) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(script), *args], cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8")


class DelegateArgs(unittest.TestCase):
    def test_model_without_value_is_usage_error(self):
        r = py(KIT / "scripts" / "delegate.py", "agy", "hi", "--model")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_unknown_role_lists_roles_from_kit(self):
        r = py(KIT / "scripts" / "delegate.py", "agy", "hi", "--role", "nope")
        self.assertEqual(r.returncode, 2)
        self.assertIn("reviewer", r.stdout)
        self.assertIn("workflow-bugfix", r.stdout)
        self.assertNotIn("README", r.stdout)  # top-level docs are not roles


class Install(unittest.TestCase):
    def test_install_twice_then_roles_work_in_project(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d)
            for _ in range(2):
                r = py(KIT / "scripts" / "install.py", str(proj))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((proj / "AGENTS.md").read_text(encoding="utf-8").count("## Dispatch"), 1)
            for f in (".claude/delegate.py", "CLAUDE.md", ".handoff/STATE.md",
                      ".claude/AI_ORCHESTRATION/core/reviewer-agent.md"):
                self.assertTrue((proj / f).is_file(), f)

            # re-install refreshes role files
            role = proj / ".claude/AI_ORCHESTRATION/core/reviewer-agent.md"
            role.write_text("stale", encoding="utf-8")
            py(KIT / "scripts" / "install.py", str(proj))
            self.assertNotEqual(role.read_text(encoding="utf-8"), "stale")

            # installed delegate.py finds roles under .claude/AI_ORCHESTRATION
            r = py(proj / ".claude" / "delegate.py", "agy", "hi", "--role", "nope", cwd=proj)
            self.assertEqual(r.returncode, 2)
            self.assertIn("reviewer", r.stdout)


if __name__ == "__main__":
    unittest.main()
