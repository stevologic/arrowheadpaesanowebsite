"""D1–D4: drop_issues stays stdlib-only; constants live on config."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# D1 loads this module in a stdlib-only tree; do not import drop_issues/facts
# at module level (those pull requests via facts → collect).

REPO = Path(__file__).resolve().parents[2]
META_OFF = os.environ.get("KAREN_META_OFF") == "1"
STDLIB = set(sys.stdlib_module_names) | {None}


def _run_drop_issues_stdlib(repo: Path) -> subprocess.CompletedProcess:
    """Exact narrative.yml argv (`python -P -m tools.chiefs_narrative.drop_issues`)
    in a clean venv with no third-party packages.
    """
    tmp = Path(tempfile.mkdtemp())
    venv = tmp / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)],
        check=True,
        capture_output=True,
        text=True,
    )
    py = venv / "bin" / "python"
    repair = tmp / "narrative_repair.json"
    narrative = tmp / "narrative.json"
    repair.write_text(
        json.dumps(
            {
                "slug": "2026-12-16-stdlib",
                "droppedSentences": [],
                "correctedSentences": [],
                "holdAutomerge": False,
                "wordShortfall": 0,
            }
        ),
        encoding="utf-8",
    )
    narrative.write_text(
        json.dumps({"slug": "2026-12-16-stdlib", "edition": "stdlib"}),
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(repo),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.pop("PYTHONHOME", None)
    return subprocess.run(
        [
            str(py),
            "-S",
            "-P",
            "-m",
            "tools.chiefs_narrative.drop_issues",
            "--repair",
            str(repair),
            "--narrative",
            str(narrative),
        ],
        cwd=str(repo),
        capture_output=True,
        text=True,
        env=env,
    )


def _relative_module(node: ast.ImportFrom) -> str | None:
    if node.module:
        return node.module.split(".", 1)[0]
    if node.names:
        return node.names[0].name.split(".", 1)[0]
    return None


def _stdlib_closure(path: Path, seen: set[Path] | None = None) -> list[str]:
    """AST import closure of a first-party module; third-party names are returned."""
    seen = seen if seen is not None else set()
    path = path.resolve()
    if path in seen:
        return []
    seen.add(path)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    third: list[str] = []
    local_dir = path.parent
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name.split(".", 1)[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                target = local_dir
                for _ in range(node.level - 1):
                    target = target.parent
                mod = _relative_module(node)
                if mod:
                    candidate = target / f"{mod}.py"
                    if candidate.is_file():
                        third.extend(_stdlib_closure(candidate, seen))
                        continue
            names = []
            if node.module:
                names.append(node.module.split(".", 1)[0])
        for name in names:
            if name in {"tools"}:
                continue
            if name in sys.stdlib_module_names:
                continue
            third.append(name)
    return third


class D1RealCaller(unittest.TestCase):
    def test_d1_narrative_yml_command_exits_0_in_stdlib_only_interpreter(self):
        ran = _run_drop_issues_stdlib(REPO)
        self.assertEqual(
            ran.returncode,
            0,
            ran.stdout + ran.stderr,
        )
        self.assertNotIn("ImportError", ran.stderr)
        self.assertNotIn("ModuleNotFoundError", ran.stderr + ran.stdout)
        self.assertTrue(
            "skipping drop issue" in ran.stdout or "drop issue:" in ran.stdout,
            ran.stdout,
        )


class D2StaticClosure(unittest.TestCase):
    def test_d2_drop_issues_and_config_import_closure_is_stdlib_only(self):
        drop_path = REPO / "tools" / "chiefs_narrative" / "drop_issues.py"
        config_path = REPO / "tools" / "chiefs_narrative" / "config.py"
        third = _stdlib_closure(drop_path) + _stdlib_closure(config_path)
        self.assertEqual(third, [], third)
        src = drop_path.read_text(encoding="utf-8")
        self.assertNotIn("from . import facts", src)
        self.assertNotIn("from tools.chiefs_narrative import facts", src)
        self.assertNotIn("import facts", src.split("ISSUE_LABEL", 1)[0])


class D3Constants(unittest.TestCase):
    def test_d3_values_unchanged_and_facts_is_config(self):
        from tools.chiefs_narrative import config, facts

        self.assertEqual(config.DROPS_ISSUE_LABEL, "narrative-drops")
        self.assertEqual(
            config.DROPS_ISSUE_TITLE_PREFIX, "Chiefs Narrative dropped lines:"
        )
        self.assertEqual(config.PUBLISH_WORD_FLOOR, 3900)
        self.assertIs(facts.DROPS_ISSUE_LABEL, config.DROPS_ISSUE_LABEL)
        self.assertIs(facts.DROPS_ISSUE_TITLE_PREFIX, config.DROPS_ISSUE_TITLE_PREFIX)
        self.assertIs(facts.PUBLISH_WORD_FLOOR, config.PUBLISH_WORD_FLOOR)

    def test_d3_existing_importers_still_work(self):
        from tools.chiefs_narrative import config, drop_issues, facts

        # Production importers of the three constants (receipt):
        #   config.py — source of truth
        #   facts.py — identity re-export (facts.X is config.X)
        #   drop_issues.py — ISSUE_LABEL / TITLE_PREFIX / config.PUBLISH_WORD_FLOOR
        # Test importers still reading facts.X:
        #   test_narrative.py, test_archive_replay_qa.py, test_frozen7_drops_only.py
        importers = {
            "facts": facts.DROPS_ISSUE_LABEL,
            "drop_issues": drop_issues.ISSUE_LABEL,
            "config": config.DROPS_ISSUE_LABEL,
        }
        for name, value in importers.items():
            with self.subTest(importer=name):
                self.assertEqual(value, "narrative-drops")
        self.assertEqual(drop_issues.TITLE_PREFIX, config.DROPS_ISSUE_TITLE_PREFIX)
        body = drop_issues.build_issue_body(
            slug="x", drops=["line"], shortfall=1
        )
        self.assertIn(str(config.PUBLISH_WORD_FLOOR), body)
        tests = REPO / "tools" / "tests"
        listed = {
            "test_narrative.py": "facts.PUBLISH_WORD_FLOOR",
            "test_archive_replay_qa.py": "facts.PUBLISH_WORD_FLOOR",
            "test_frozen7_drops_only.py": "facts.DROPS_ISSUE_LABEL",
        }
        for name, needle in listed.items():
            with self.subTest(importer=name):
                src = (tests / name).read_text(encoding="utf-8")
                self.assertIn(needle, src)


@unittest.skipIf(META_OFF, "meta tests off")
class D4FactsImportMutant(unittest.TestCase):
    def test_d4_readding_facts_import_kills_d1(self):
        import shutil

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            shutil.copytree(
                REPO / "tools",
                dest / "tools",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".mypy_cache"),
            )
            target = dest / "tools" / "chiefs_narrative" / "drop_issues.py"
            src = target.read_text(encoding="utf-8")
            mutated = src.replace(
                "from tools.chiefs_narrative import config\n",
                "from tools.chiefs_narrative import config, facts\n",
                1,
            )
            self.assertNotEqual(mutated, src)
            target.write_text(mutated, encoding="utf-8")
            killed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "unittest",
                    "tools.tests.test_drop_issues_stdlib.D1RealCaller.test_d1_narrative_yml_command_exits_0_in_stdlib_only_interpreter",
                    "-q",
                ],
                cwd=dest,
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PYTHONPATH": str(dest),
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "KAREN_META_OFF": "1",
                },
            )
            blob = killed.stdout + killed.stderr
            self.assertNotEqual(
                killed.returncode,
                0,
                f"D1 survived facts import\n{blob}",
            )
            self.assertIn("FAIL:", blob)
            self.assertIn("AssertionError", blob)
            self.assertNotIn("\nERROR:", blob)
            self.assertFalse(
                blob.startswith("ERROR:"),
                blob,
            )


if __name__ == "__main__":
    unittest.main()
