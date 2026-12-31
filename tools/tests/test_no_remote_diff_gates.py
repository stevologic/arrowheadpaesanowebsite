"""Fail if a test asserts the current PR's tree against origin/develop or origin/main.

One-time checker PRs used to land ``git diff --name-only origin/develop``
allowlists and ``git rev-list --count HEAD..origin/develop`` behind-checks
in the permanent suite. Those gates break later PRs that touch ``data/``
or that were cut before a later develop merge. This scan keeps them from
coming back. The scanner skips this file so its own patterns are not a
self-hit. ``git show <ref>:<path>`` content reads stay allowed.
"""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

THIS_FILE = Path(__file__).resolve()
TESTS_ROOT = THIS_FILE.parent
REPO = THIS_FILE.parents[2]

# Split so this source does not look like a git-diff / rev-list invocation.
_GIT = "git"
_DIFF = "diff"
_SHOW = "show"
_REV_LIST = "rev-list"
_MERGE_BASE = "merge-base"
_COUNT = "--count"
_LEFT_RIGHT = "--left-right"
_IS_ANCESTOR = "--is-ancestor"
_ORIGIN = "origin/"
_DEVELOP = "develop"
_MAIN = "main"
_REMOTE_REFS = frozenset({_ORIGIN + _DEVELOP, _ORIGIN + _MAIN})
_BARE_BRANCHES = frozenset({_DEVELOP, _MAIN})
_TEST_SUFFIXES = {".py", ".cjs", ".js", ".mjs"}
_SKIP_NAMES = frozenset(
    {
        # CI publication harness, not unittest discover. N1 is a workflow
        # identity check, not a per-PR behind-gate in the discover suite.
        "run_publication_compatibility_download_harness.py",
    }
)

# Shell / list form on one physical line: git … diff … origin/develop|main
_SHELL_REMOTE_DIFF = re.compile(
    _GIT
    + r"""["',\s]+"""
    + _DIFF
    + r"""\b(?:(?![\n]).){0,240}"""
    + re.escape(_ORIGIN)
    + r"(?:"
    + _DEVELOP
    + r"|"
    + _MAIN
    + r")"
)

# git rev-list|merge-base … origin/develop|main  (behind / ahead / ancestor)
_SHELL_REMOTE_BEHIND = re.compile(
    _GIT
    + r"""["',\s]+(?:"""
    + _REV_LIST
    + r"|"
    + _MERGE_BASE
    + r")"
    + r"""\b(?:(?![\n]).){0,240}"""
    + re.escape(_ORIGIN)
    + r"(?:"
    + _DEVELOP
    + r"|"
    + _MAIN
    + r")"
)


def _is_forbidden_diff_ref(token: str) -> bool:
    token = token.strip()
    if token in _REMOTE_REFS or token in _BARE_BRANCHES:
        return True
    for piece in re.split(r"\.{2,3}", token):
        piece = piece.strip()
        if piece in _REMOTE_REFS or piece in _BARE_BRANCHES:
            return True
    return False


def _has_origin_remote(token: str) -> bool:
    token = token.strip()
    if token in _REMOTE_REFS:
        return True
    for piece in re.split(r"\.{2,3}", token):
        if piece.strip() in _REMOTE_REFS:
            return True
    return False


def _const_prefix(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        out: list[str] = []
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                out.append(part.value)
        return out
    return []


def _git_diff_hits_in_tokens(tokens: list[str]) -> bool:
    if len(tokens) < 2 or tokens[0] != _GIT or tokens[1] != _DIFF:
        return False
    past_paths = False
    for tok in tokens[2:]:
        if tok == "--":
            past_paths = True
            continue
        if past_paths or tok.startswith("-"):
            continue
        if _is_forbidden_diff_ref(tok):
            return True
    return False


def _git_behind_hits_in_tokens(tokens: list[str]) -> bool:
    if len(tokens) < 2 or tokens[0] != _GIT:
        return False
    cmd = tokens[1]
    rest = tokens[2:]
    if cmd == _SHOW or cmd == _DIFF:
        return False
    if not any(_has_origin_remote(tok) for tok in rest):
        return False
    if cmd == _MERGE_BASE:
        return True
    if cmd == _REV_LIST and (_COUNT in rest or _LEFT_RIGHT in rest):
        return True
    if _IS_ANCESTOR in rest:
        return True
    return False


def _iter_test_sources() -> list[Path]:
    files: list[Path] = []
    for path in TESTS_ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in _TEST_SUFFIXES:
            continue
        if path.resolve() == THIS_FILE:
            continue
        if path.name in _SKIP_NAMES:
            continue
        if "__pycache__" in path.parts or "mutants" in path.parts:
            continue
        files.append(path)
    files.sort()
    return files


def _ast_remote_gate_lines(source: str) -> list[int]:
    tree = ast.parse(source)
    hits: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.List, ast.Tuple)):
            continue
        tokens: list[str] = []
        for elt in node.elts:
            if isinstance(elt, ast.Starred):
                tokens = []
                break
            tokens.extend(_const_prefix(elt))
        if _git_diff_hits_in_tokens(tokens) or _git_behind_hits_in_tokens(tokens):
            hits.append(node.lineno)
    return hits


def _regex_remote_gate_lines(source: str) -> list[int]:
    hits: list[int] = []
    lines = source.splitlines()
    for index, line in enumerate(lines):
        if _SHELL_REMOTE_DIFF.search(line) or _SHELL_REMOTE_BEHIND.search(line):
            hits.append(index + 1)
            continue
        starts_diff = re.search(_GIT + r"""["',\s]+""" + _DIFF + r"\b", line)
        starts_behind = re.search(
            _GIT + r"""["',\s]+(?:""" + _REV_LIST + r"|" + _MERGE_BASE + r""")\b""",
            line,
        )
        if not starts_diff and not starts_behind:
            continue
        block = lines[index : index + 4]
        if not any(
            (_ORIGIN + _DEVELOP) in later or (_ORIGIN + _MAIN) in later
            for later in block
        ):
            continue
        for offset, later in enumerate(block):
            if (_ORIGIN + _DEVELOP) in later or (_ORIGIN + _MAIN) in later:
                hits.append(index + offset + 1)
                break
    return hits


def _hits_in_file(path: Path) -> list[int]:
    source = path.read_text(encoding="utf-8")
    found: set[int] = set()
    if path.suffix == ".py":
        try:
            found.update(_ast_remote_gate_lines(source))
        except SyntaxError:
            pass
    found.update(_regex_remote_gate_lines(source))
    return sorted(found)


class NoRemoteDiffGates(unittest.TestCase):
    def test_suite_has_no_remote_git_diff_scope_gates(self):
        offenders: list[str] = []
        for path in _iter_test_sources():
            rel = path.relative_to(REPO).as_posix()
            for lineno in _hits_in_file(path):
                offenders.append(f"{rel}:{lineno}")
        if offenders:
            raise AssertionError(
                "remote git PR-scope gate at " + "; ".join(offenders)
            )
