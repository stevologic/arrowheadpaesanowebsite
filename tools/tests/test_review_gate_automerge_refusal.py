"""Frozen AM-01..AM-29 / EQ / WF-1 pins for the automerge refusal split.

Message-only: exit codes, stdout, allowlist, automerge_blocked,
requires_human_merge, extra_publish_surface, fail-closed text, and
--pages output stay byte-identical to develop b23dde49.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from tools.chiefs_narrative import review_gate

REPO = Path(__file__).resolve().parents[2]
BASE_SHA = "b23dde49cb99e59db272a13abf84d1258c7e621d"
HEAD_428 = "7e2d0a993537386e322f31fe7e0bad3a8a8d2de5"
HEAD_424 = "4390d5e1109b75511564732a27cc6e7ac431f467"
HEAD_305 = "f152751e01bf31d2d09c86dd3242e18da1f2f1ec"
BASE_305 = "f941cda9c43a1c3bc0cd85bdb9c97a32ed2efefb"
SLUG_428 = "2026-11-27-0949"
SLUG_OTHER = "2026-11-23-1855"
AUTOMERGE_STEP = (
    "Refuse automerge: off the allowlist or Review edition changed"
)
PAGES_STEP = "Refuse unsigned Review editions"
OLD_COMBINED = (
    "Review edition requires Karen's ed25519 sign-off "
    "(signoff/review/<slug>.json + <slug>.sig), "
    "or this PR is off the automerge allowlist"
)
PAGES_REFUSAL = "skip: unsigned Review edition; not deploying to gh-pages\n"
MISSING_DIST = "review gate failed closed: build output missing: dist\n"

AM01_PATHS = [
    "data/narrative.json",
    "data/narrative_archive.json",
    f"data/narrative_editions/{SLUG_428}.json",
    "data/narrative_repair.json",
    "data/schedule_2026.json",
    "data/wire.json",
    f"public/images/narrative/{SLUG_428}/xo-cover_two.svg",
    f"public/images/narrative/{SLUG_428}/xo-inside_zone.svg",
    f"public/images/narrative/{SLUG_428}/xo-mesh.svg",
    f"public/images/narrative/{SLUG_428}/xo-play_action_boot.svg",
    f"public/images/narrative/{SLUG_428}/xo-spacing_screen.svg",
    f"public/images/narrative/{SLUG_428}/xo-zone_blitz.svg",
    f"signoff/review/{SLUG_428}.json",
    f"signoff/review/{SLUG_428}.sig",
]
AM01_OFFLIST = (
    "off the automerge allowlist: data/narrative_archive.json, "
    "data/narrative_repair.json, data/schedule_2026.json, data/wire.json, "
    f"public/images/narrative/{SLUG_428}/xo-cover_two.svg, "
    f"public/images/narrative/{SLUG_428}/xo-inside_zone.svg, "
    f"public/images/narrative/{SLUG_428}/xo-mesh.svg, "
    f"public/images/narrative/{SLUG_428}/xo-play_action_boot.svg, "
    f"public/images/narrative/{SLUG_428}/xo-spacing_screen.svg, "
    f"public/images/narrative/{SLUG_428}/xo-zone_blitz.svg, "
    f"signoff/review/{SLUG_428}.json, signoff/review/{SLUG_428}.sig"
)
AM01_SIGNED = "Review edition changed: human merge required (Karen-signed)"
AM01_UNSIGNED = "Review edition changed: human merge required (unsigned)"

AM08_OFFLIST = (
    "off the automerge allowlist: data/narrative_archive.json, "
    "data/narrative_repair.json, data/wire.json, "
    "public/images/narrative/2026-12-10-0951/xo-cover_two.svg, "
    "public/images/narrative/2026-12-10-0951/xo-inside_zone.svg, "
    "public/images/narrative/2026-12-10-0951/xo-mesh.svg, "
    "public/images/narrative/2026-12-10-0951/xo-play_action_boot.svg, "
    "public/images/narrative/2026-12-10-0951/xo-spacing_screen.svg, "
    "public/images/narrative/2026-12-10-0951/xo-zone_blitz.svg"
)
AM08_PATHS = [
    "data/narrative.json",
    "data/narrative_archive.json",
    "data/narrative_editions/2026-12-10-0951.json",
    "data/narrative_repair.json",
    "data/wire.json",
    "public/images/narrative/2026-12-10-0951/xo-cover_two.svg",
    "public/images/narrative/2026-12-10-0951/xo-inside_zone.svg",
    "public/images/narrative/2026-12-10-0951/xo-mesh.svg",
    "public/images/narrative/2026-12-10-0951/xo-play_action_boot.svg",
    "public/images/narrative/2026-12-10-0951/xo-spacing_screen.svg",
    "public/images/narrative/2026-12-10-0951/xo-zone_blitz.svg",
]
AM09_OFFLIST = (
    "off the automerge allowlist: data/narrative_archive.json, "
    "data/narrative_repair.json, data/schedule_2026.json, data/wire.json, "
    "public/images/narrative/2026-12-07-0948/xo-cover_two.svg, "
    "public/images/narrative/2026-12-07-0948/xo-four_verts.svg, "
    "public/images/narrative/2026-12-07-0948/xo-inside_zone.svg, "
    "public/images/narrative/2026-12-07-0948/xo-mesh.svg, "
    "public/images/narrative/2026-12-07-0948/xo-spacing_screen.svg, "
    "public/images/narrative/2026-12-07-0948/xo-zone_blitz.svg, "
    "tools/tests/archive_replay.py, "
    "tools/tests/fixtures/espn_401873082_recap.json, "
    "tools/tests/fixtures/espn_401873096_recap.json"
)
AM09_PATHS = [
    "data/narrative.json",
    "data/narrative_archive.json",
    "data/narrative_editions/2026-12-07-0948.json",
    "data/narrative_repair.json",
    "data/schedule_2026.json",
    "data/wire.json",
    "public/images/narrative/2026-12-07-0948/xo-cover_two.svg",
    "public/images/narrative/2026-12-07-0948/xo-four_verts.svg",
    "public/images/narrative/2026-12-07-0948/xo-inside_zone.svg",
    "public/images/narrative/2026-12-07-0948/xo-mesh.svg",
    "public/images/narrative/2026-12-07-0948/xo-spacing_screen.svg",
    "public/images/narrative/2026-12-07-0948/xo-zone_blitz.svg",
    "tools/tests/archive_replay.py",
    "tools/tests/fixtures/espn_401873082_recap.json",
    "tools/tests/fixtures/espn_401873096_recap.json",
]
AM10_OFFLIST = (
    "off the automerge allowlist: data/narrative_archive.json, "
    "data/narrative_repair.json, data/wire.json, "
    "public/images/narrative/2026-12-02-0953/xo-cover_two.svg, "
    "public/images/narrative/2026-12-02-0953/xo-four_verts.svg, "
    "public/images/narrative/2026-12-02-0953/xo-inside_zone.svg, "
    "public/images/narrative/2026-12-02-0953/xo-mesh.svg, "
    "public/images/narrative/2026-12-02-0953/xo-spacing_screen.svg, "
    "public/images/narrative/2026-12-02-0953/xo-zone_blitz.svg"
)
AM10_PATHS = [
    "data/narrative.json",
    "data/narrative_archive.json",
    "data/narrative_editions/2026-12-02-0953.json",
    "data/narrative_repair.json",
    "data/wire.json",
    "public/images/narrative/2026-12-02-0953/xo-cover_two.svg",
    "public/images/narrative/2026-12-02-0953/xo-four_verts.svg",
    "public/images/narrative/2026-12-02-0953/xo-inside_zone.svg",
    "public/images/narrative/2026-12-02-0953/xo-mesh.svg",
    "public/images/narrative/2026-12-02-0953/xo-spacing_screen.svg",
    "public/images/narrative/2026-12-02-0953/xo-zone_blitz.svg",
]
AM11_OFFLIST = (
    "off the automerge allowlist: data/narrative_archive.json, "
    "data/narrative_repair.json, data/wire.json, package-lock.json, "
    "public/images/narrative/2026-12-01-0953/xo-cover_two.svg, "
    "public/images/narrative/2026-12-01-0953/xo-four_verts.svg, "
    "public/images/narrative/2026-12-01-0953/xo-inside_zone.svg, "
    "public/images/narrative/2026-12-01-0953/xo-mesh.svg, "
    "public/images/narrative/2026-12-01-0953/xo-spacing_screen.svg, "
    "public/images/narrative/2026-12-01-0953/xo-zone_blitz.svg"
)
AM11_PATHS = [
    "data/narrative.json",
    "data/narrative_archive.json",
    "data/narrative_editions/2026-12-01-0953.json",
    "data/narrative_repair.json",
    "data/wire.json",
    "package-lock.json",
    "public/images/narrative/2026-12-01-0953/xo-cover_two.svg",
    "public/images/narrative/2026-12-01-0953/xo-four_verts.svg",
    "public/images/narrative/2026-12-01-0953/xo-inside_zone.svg",
    "public/images/narrative/2026-12-01-0953/xo-mesh.svg",
    "public/images/narrative/2026-12-01-0953/xo-spacing_screen.svg",
    "public/images/narrative/2026-12-01-0953/xo-zone_blitz.svg",
]
AM12_OFFLIST = (
    "off the automerge allowlist: data/narrative_archive.json, "
    "data/narrative_repair.json, data/wire.json, "
    "public/images/narrative/2026-11-22-0946/xo-cover_two.svg, "
    "public/images/narrative/2026-11-22-0946/xo-four_verts.svg, "
    "public/images/narrative/2026-11-22-0946/xo-inside_zone.svg, "
    "public/images/narrative/2026-11-22-0946/xo-mesh.svg, "
    "public/images/narrative/2026-11-22-0946/xo-spacing_screen.svg, "
    "public/images/narrative/2026-11-22-0946/xo-zone_blitz.svg, "
    "signoff/review/2026-11-22-0946.json, signoff/review/2026-11-22-0946.sig"
)
AM12_PATHS = [
    "data/narrative.json",
    "data/narrative_archive.json",
    "data/narrative_editions/2026-11-22-0946.json",
    "data/narrative_repair.json",
    "data/wire.json",
    "public/images/narrative/2026-11-22-0946/xo-cover_two.svg",
    "public/images/narrative/2026-11-22-0946/xo-four_verts.svg",
    "public/images/narrative/2026-11-22-0946/xo-inside_zone.svg",
    "public/images/narrative/2026-11-22-0946/xo-mesh.svg",
    "public/images/narrative/2026-11-22-0946/xo-spacing_screen.svg",
    "public/images/narrative/2026-11-22-0946/xo-zone_blitz.svg",
    "signoff/review/2026-11-22-0946.json",
    "signoff/review/2026-11-22-0946.sig",
]

_BASE_GATE = None
_PREVIEW = {
    "slug": "2026-12-10-0951",
    "edition": "2026 Week 14 · Preview",
    "phase": {"mode": "preview"},
    "headline": "Preview",
}


def _gate_env(extra: dict | None = None) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "REVIEW_SIGNOFF_PUBKEY" and not key.startswith("GIT_CONFIG")
    }
    env["PYTHONPATH"] = str(REPO)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["LC_ALL"] = "C"
    if extra:
        env.update(extra)
    return env


def _run(args: list[str], *, src: Path | None = None, cwd: Path | None = None,
         env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    gate_src = src or REPO
    run_env = env or _gate_env()
    run_env = {**run_env, "PYTHONPATH": str(gate_src)}
    return subprocess.run(
        [sys.executable, "-P", "-m", "tools.chiefs_narrative.review_gate", *args],
        cwd=str(cwd or REPO),
        capture_output=True,
        text=True,
        env=run_env,
    )


def _run_new(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return _run(args, src=REPO, **kwargs)


def _run_base(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    if _BASE_GATE is None:
        raise RuntimeError("base gate worktree missing")
    return _run(args, src=Path(_BASE_GATE), **kwargs)


def _git_show(sha: str, rel: str) -> bytes:
    return subprocess.check_output(["git", "show", f"{sha}:{rel}"], cwd=REPO)


def _write_bytes(root: Path, rel: str, data: bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _write_text(root: Path, rel: str, text: str) -> None:
    _write_bytes(root, rel, text.encode("utf-8"))


def _write_preview(root: Path, rel: str, slug: str = "2026-12-10-0951") -> None:
    payload = dict(_PREVIEW)
    payload["slug"] = slug
    _write_text(root, rel, json.dumps(payload) + "\n")


def _copy_428_review_tree(root: Path) -> None:
    for rel in (
        "data/narrative.json",
        f"data/narrative_editions/{SLUG_428}.json",
        f"signoff/review/{SLUG_428}.json",
        f"signoff/review/{SLUG_428}.sig",
    ):
        _write_bytes(root, rel, _git_show(HEAD_428, rel))


def _git_cmd(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        env=_gate_env(),
    )


def _init_git(root: Path) -> None:
    _git_cmd(root, "init", "-q")
    _git_cmd(root, "config", "user.email", "qa@example.test")
    _git_cmd(root, "config", "user.name", "QA")
    _git_cmd(root, "config", "core.quotePath", "true")


def _commit_all(root: Path, message: str = "commit") -> None:
    _git_cmd(root, "add", "-A")
    _git_cmd(root, "commit", "-q", "-m", message)


def _paths_305() -> list[str]:
    try:
        subprocess.check_output(
            ["git", "cat-file", "-e", f"{BASE_305}^{{commit}}"],
            cwd=REPO,
            stderr=subprocess.DEVNULL,
        )
        subprocess.check_output(
            ["git", "cat-file", "-e", f"{HEAD_305}^{{commit}}"],
            cwd=REPO,
            stderr=subprocess.DEVNULL,
        )
        out = subprocess.check_output(
            ["git", "diff", "--name-only", f"{BASE_305}...{HEAD_305}"],
            cwd=REPO,
            text=True,
        )
        paths = [line for line in out.splitlines() if line.strip()]
        if len(paths) == 137:
            return paths
    except (OSError, subprocess.CalledProcessError):
        pass
    return [f"off/{index:03d}.md" for index in range(137)]


def setUpModule() -> None:
    global _BASE_GATE
    _BASE_GATE = tempfile.mkdtemp(prefix="am-base-gate-")
    subprocess.check_call(
        ["git", "worktree", "add", "--detach", "-q", _BASE_GATE, BASE_SHA],
        cwd=REPO,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def tearDownModule() -> None:
    if _BASE_GATE:
        subprocess.call(
            ["git", "worktree", "remove", "--force", _BASE_GATE],
            cwd=REPO,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        shutil.rmtree(_BASE_GATE, ignore_errors=True)


class ReviewGateAutomergeRefusal(unittest.TestCase):
    def test_allowlist_and_predicates_unchanged(self):
        self.assertEqual(review_gate.AUTOMERGE_ALLOWED_PREFIXES, ())
        self.assertFalse(hasattr(review_gate, "AUTOMERGE_REFUSAL_PATH_CAP"))
        self.assertTrue(review_gate.automerge_allowlisted("data/narrative.json"))

    def test_am01_signed_review_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_428_review_tree(root)
            proc = _run_new(["--automerge", "--root", str(root), *AM01_PATHS])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, AM01_OFFLIST + "\n" + AM01_SIGNED + "\n")
        self.assertNotIn(OLD_COMBINED, proc.stderr)

    def test_am02_sig_deleted_path_still_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_428_review_tree(root)
            (root / "signoff" / "review" / f"{SLUG_428}.sig").unlink()
            proc = _run_new(["--automerge", "--root", str(root), *AM01_PATHS])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, AM01_OFFLIST + "\n" + AM01_UNSIGNED + "\n")

    def test_am03_forged_sig_byte_flip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_428_review_tree(root)
            sig = root / "signoff" / "review" / f"{SLUG_428}.sig"
            raw = bytearray(sig.read_bytes())
            raw[0] = raw[0] ^ 0x01
            sig.write_bytes(bytes(raw))
            proc = _run_new(["--automerge", "--root", str(root), *AM01_PATHS])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, AM01_OFFLIST + "\n" + AM01_UNSIGNED + "\n")

    def test_am04_signoff_copied_from_other_edition(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_428_review_tree(root)
            for ext in (".json", ".sig"):
                data = _git_show(HEAD_428, f"signoff/review/{SLUG_OTHER}{ext}")
                (root / "signoff" / "review" / f"{SLUG_428}{ext}").write_bytes(data)
            proc = _run_new(["--automerge", "--root", str(root), *AM01_PATHS])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, AM01_OFFLIST + "\n" + AM01_UNSIGNED + "\n")

    def test_am05_stale_sha_zeros(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_428_review_tree(root)
            payload = {
                "slug": SLUG_428,
                "verdict": "PASS",
                "sha": "0" * 64,
            }
            (root / "signoff" / "review" / f"{SLUG_428}.json").write_text(
                json.dumps(payload, separators=(",", ":")), encoding="utf-8"
            )
            proc = _run_new(["--automerge", "--root", str(root), *AM01_PATHS])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, AM01_OFFLIST + "\n" + AM01_UNSIGNED + "\n")

    def test_am06_signed_review_allowlisted_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_428_review_tree(root)
            paths = [
                "data/narrative.json",
                f"data/narrative_editions/{SLUG_428}.json",
            ]
            proc = _run_new(["--automerge", "--root", str(root), *paths])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, AM01_SIGNED + "\n")
        self.assertNotIn("off the automerge allowlist", proc.stderr)

    def test_am07_unsigned_review_allowlisted_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_428_review_tree(root)
            (root / "signoff" / "review" / f"{SLUG_428}.sig").unlink()
            paths = [
                "data/narrative.json",
                f"data/narrative_editions/{SLUG_428}.json",
            ]
            proc = _run_new(["--automerge", "--root", str(root), *paths])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, AM01_UNSIGNED + "\n")
        self.assertNotIn("off the automerge allowlist", proc.stderr)

    def _preview_bundle(self, paths: list[str], offlist: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            slug = None
            for rel in paths:
                if rel.startswith("data/narrative_editions/") and rel.endswith(".json"):
                    slug = Path(rel).stem
                    break
            _write_preview(root, "data/narrative.json", slug or "2026-12-10-0951")
            if slug:
                _write_preview(
                    root, f"data/narrative_editions/{slug}.json", slug
                )
            proc = _run_new(["--automerge", "--root", str(root), *paths])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, offlist + "\n")
        self.assertNotIn("Review edition changed", proc.stderr)
        self.assertNotIn(OLD_COMBINED, proc.stderr)

    def test_am08_preview_bundle(self):
        self._preview_bundle(AM08_PATHS, AM08_OFFLIST)

    def test_am09_lede_plus_tests(self):
        self._preview_bundle(AM09_PATHS, AM09_OFFLIST)

    def test_am10_lede_preview(self):
        self._preview_bundle(AM10_PATHS, AM10_OFFLIST)

    def test_am11_package_lock(self):
        self._preview_bundle(AM11_PATHS, AM11_OFFLIST)

    def test_am12_preview_with_signoff_files(self):
        self._preview_bundle(AM12_PATHS, AM12_OFFLIST)

    def test_am13_edition_only_two_editions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in (
                "data/narrative_editions/2026-11-24-0948.json",
                "data/narrative_editions/2026-11-25-0947.json",
            ):
                _write_bytes(root, rel, _git_show(HEAD_424, rel))
            _write_preview(root, "data/narrative.json")
            paths = [
                "data/narrative_editions/2026-11-24-0948.json",
                "data/narrative_editions/2026-11-25-0947.json",
            ]
            proc = _run_new(["--automerge", "--root", str(root), *paths])
            blocked = review_gate.automerge_blocked(paths, root=root)
            human = review_gate.requires_human_merge(paths, root=root)
        self.assertFalse(blocked)
        self.assertFalse(human)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, "")

    def test_am14_edition_only_live_plus_edition(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json", "2026-11-26-0948")
            _write_preview(
                root, "data/narrative_editions/2026-11-26-0948.json", "2026-11-26-0948"
            )
            paths = [
                "data/narrative.json",
                "data/narrative_editions/2026-11-26-0948.json",
            ]
            proc = _run_new(["--automerge", "--root", str(root), *paths])
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout + proc.stderr, "")

    def test_am15_edition_only_bot_merged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json", "2026-11-10-1726")
            _write_preview(
                root, "data/narrative_editions/2026-11-10-1726.json", "2026-11-10-1726"
            )
            paths = [
                "data/narrative.json",
                "data/narrative_editions/2026-11-10-1726.json",
            ]
            proc = _run_new(["--automerge", "--root", str(root), *paths])
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout + proc.stderr, "")

    def test_am16_empty_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            _init_git(root)
            _commit_all(root, "base")
            proc = _run_new(
                ["--automerge", "--base", "HEAD", "--root", str(root)],
                cwd=root,
            )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, "")

    def test_am17_unchanged_extra_surface(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in (
                "data/narrative_editions/2026-11-24-0948.json",
                "data/narrative_editions/2026-11-25-0947.json",
            ):
                _write_bytes(root, rel, _git_show(HEAD_424, rel))
            _write_text(root, "data/extra.yaml", "surface: 1\n")
            paths = [
                "data/narrative_editions/2026-11-24-0948.json",
                "data/narrative_editions/2026-11-25-0947.json",
            ]
            self.assertFalse(review_gate.requires_human_merge(paths, root=root))
            self.assertTrue(review_gate.extra_publish_surface(root))
            self.assertTrue(review_gate.automerge_blocked(paths, root=root))
            proc = _run_new(["--automerge", "--root", str(root), *paths])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(
            proc.stderr, "off the automerge allowlist: data/extra.yaml\n"
        )

    def test_am18_deleted_allowlisted_edition(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "data/narrative_editions/2026-11-24-0948.json"
            _write_preview(root, rel, "2026-11-24-0948")
            _write_preview(root, "data/narrative.json")
            _init_git(root)
            _commit_all(root, "have edition")
            _git_cmd(root, "rm", "-q", rel)
            _commit_all(root, "delete edition")
            proc = _run_new(
                ["--automerge", "--base", "HEAD~1", "--root", str(root)],
                cwd=root,
            )
            argv = _run_new(["--automerge", "--root", str(root), rel])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(
            proc.stderr,
            "edition identity or readability fail-closed: human merge required "
            f"({rel}: deleted)\n",
        )
        self.assertEqual(argv.returncode, 0)
        self.assertEqual(argv.stdout + argv.stderr, "")

    def _assert_pr1_parse_line_prefix(self, new, old, rel: str) -> None:
        self.assertEqual(old.returncode, 1, old.stderr)
        self.assertEqual(new.returncode, 1, new.stderr)
        self.assertEqual(new.stdout, "")
        self.assertEqual(old.stdout, "")
        self.assertTrue(
            old.stderr.startswith("review gate failed closed: cannot parse "),
            old.stderr,
        )
        self.assertTrue(
            new.stderr.startswith(old.stderr),
            f"old={old.stderr!r}\nnew={new.stderr!r}",
        )
        self.assertIn(rel, new.stderr)
        self.assertNotIn("off the automerge allowlist", new.stderr)

    def test_am19_malformed_allowlisted_edition_failclosed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "data/narrative_editions/2026-11-24-0948.json"
            _write_text(root, rel, "{bad")
            args = ["--automerge", "--root", ".", rel]
            new = _run_new(args, cwd=root)
            old = _run_base(args, cwd=root)
        self._assert_pr1_parse_line_prefix(new, old, rel)
        self.assertIn("Expecting property name enclosed in double quotes", new.stderr)

    def test_am19b_malformed_narrative_json_failclosed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "data/narrative.json"
            _write_text(root, rel, "{bad")
            args = ["--automerge", "--root", ".", rel]
            new = _run_new(args, cwd=root)
            old = _run_base(args, cwd=root)
        self._assert_pr1_parse_line_prefix(new, old, rel)

    def test_am19c_malformed_review_edition_failclosed(self):
        """Review-phase parse: real HEAD_428 Review blob, last brace dropped.

        Intact bytes are payload_is_review (phase.mode == review). Only the
        closing ``}`` is removed so JSON fails; the file is not overwritten
        with ``{bad``.

        Proof this is the Review-scan catch in main (not PR2 holds, which
        never raise GateError): patch automerge_blocked to record the
        GateError it raises, and patch load_payload to record the path.
        main's ``except GateError`` around automerge_blocked is that same
        exception, and load_payload was called on this Review edition.
        """
        rel = f"data/narrative_editions/{SLUG_428}.json"
        intact = _git_show(HEAD_428, rel)
        payload = json.loads(intact)
        self.assertTrue(
            review_gate.payload_is_review(payload),
            payload.get("phase"),
        )
        stripped = intact.decode("utf-8").rstrip()
        self.assertTrue(stripped.endswith("}"))
        broken = stripped[:-1] + "\n"
        self.assertIn('"mode": "review"', broken)
        self.assertNotEqual(broken.strip(), "{bad")
        with self.assertRaises(json.JSONDecodeError):
            json.loads(broken)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "tree"
            root.mkdir()
            _write_text(root, rel, broken)
            load_paths: list[str] = []
            caught: list[review_gate.GateError] = []
            orig_load = review_gate.load_payload
            orig_blocked = review_gate.automerge_blocked

            def tracing_load(path):
                load_paths.append(os.fspath(path))
                return orig_load(path)

            def tracing_blocked(*args, **kwargs):
                try:
                    return orig_blocked(*args, **kwargs)
                except review_gate.GateError as exc:
                    caught.append(exc)
                    raise

            with patch.object(
                review_gate, "load_payload", side_effect=tracing_load
            ), patch.object(
                review_gate, "automerge_blocked", side_effect=tracing_blocked
            ):
                inproc = review_gate.main(
                    ["--automerge", "--root", str(root), rel]
                )
            self.assertEqual(inproc, 1)
            self.assertEqual(len(caught), 1, caught)
            self.assertTrue(
                str(caught[0]).startswith("cannot parse "),
                caught[0],
            )
            self.assertTrue(
                any(rel in path for path in load_paths),
                load_paths,
            )
            self.assertIn(rel, str(caught[0]))
            args = ["--automerge", "--root", ".", rel]
            new = _run_new(args, cwd=root)
            dest = tmp_path / "develop-gate" / "tools" / "chiefs_narrative"
            dest.mkdir(parents=True)
            shutil.copy2(
                REPO / "tools" / "chiefs_narrative" / "__init__.py",
                dest / "__init__.py",
            )
            shutil.copy2(
                REPO / "tools" / "chiefs_narrative" / "config.py",
                dest / "config.py",
            )
            (dest / "review_gate.py").write_bytes(
                subprocess.check_output(
                    [
                        "git",
                        "show",
                        "origin/develop:tools/chiefs_narrative/review_gate.py",
                    ],
                    cwd=REPO,
                )
            )
            old = _run(args, src=dest.parents[1], cwd=root)
        self._assert_pr1_parse_line_prefix(new, old, rel)

    def test_am20_bad_base_ref_failclosed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            _init_git(root)
            _commit_all(root, "base")
            args = ["--automerge", "--base", "this-ref-does-not-exist", "--root", "."]
            new = _run_new(args, cwd=root)
            old = _run_base(args, cwd=root)
        self.assertEqual(new.returncode, 1)
        self.assertEqual(new.returncode, old.returncode)
        self.assertEqual(new.stdout, old.stdout)
        self.assertEqual(new.stderr, old.stderr)
        self.assertTrue(
            new.stderr.startswith("review gate failed closed: git diff failed (")
        )

    def test_am21_rename_offlist_to_allowlisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = "data/narrative_editions/zz-renamed.json"
            _write_preview(root, "data/narrative.json")
            _write_preview(root, "data/wire.json", "zz-renamed")
            _init_git(root)
            _commit_all(root, "wire")
            (root / dest).parent.mkdir(parents=True, exist_ok=True)
            _git_cmd(root, "mv", "data/wire.json", dest)
            _commit_all(root, "rename")
            listed = _git_cmd(root, "diff", "--name-only", "HEAD~1...HEAD")
            new = _run_new(
                ["--automerge", "--base", "HEAD~1", "--root", "."], cwd=root
            )
            old = _run_base(
                ["--automerge", "--base", "HEAD~1", "--root", "."], cwd=root
            )
        self.assertEqual(listed.stdout.strip().splitlines(), [dest])
        self.assertEqual(old.returncode, 0)
        self.assertEqual(new.returncode, 1)
        self.assertEqual(new.stdout, "")
        self.assertEqual(
            new.stderr,
            "edition identity or readability fail-closed: human merge required "
            f"({dest}: rename-from-non-edition)\n",
        )

    def test_am22_path_with_space(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            proc = _run_new(
                ["--automerge", "--root", str(root), "docs/space name.md"]
            )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(
            proc.stderr, "off the automerge allowlist: docs/space name.md\n"
        )

    def test_am23_git_quoted_unicode_quote_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            _init_git(root)
            _commit_all(root, "base")
            names = [
                "docs/unicodé.md",
                'docs/quo"te.md',
                "docs/tab\tname.md",
            ]
            for name in names:
                _write_text(root, name, "x\n")
            _commit_all(root, "special")
            listed = _git_cmd(root, "diff", "--name-only", "HEAD~1...HEAD")
            git_paths = [line for line in listed.stdout.splitlines() if line.strip()]
            self.assertEqual(len(git_paths), 3)
            proc = _run_new(
                ["--automerge", "--base", "HEAD~1", "--root", "."], cwd=root
            )
            after_posix = [review_gate._posix_rel(path) for path in git_paths]
            expected_list = ", ".join(
                sorted(set(after_posix), key=lambda item: item.encode("utf-8"))
            )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(
            proc.stderr, f"off the automerge allowlist: {expected_list}\n"
        )
        for raw in git_paths:
            self.assertTrue(raw.startswith('"') and raw.endswith('"'), raw)

    def test_am24_mode_only_allowlisted_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            _init_git(root)
            _commit_all(root, "preview")
            narrative = root / "data" / "narrative.json"
            narrative.chmod(narrative.stat().st_mode | 0o111)
            _commit_all(root, "mode")
            new = _run_new(
                ["--automerge", "--base", "HEAD~1", "--root", "."], cwd=root
            )
            old = _run_base(
                ["--automerge", "--base", "HEAD~1", "--root", "."], cwd=root
            )
        self.assertEqual(new.returncode, old.returncode)
        self.assertEqual(new.stdout, old.stdout)
        self.assertEqual(new.stderr, old.stderr)
        self.assertEqual(new.returncode, 0)
        self.assertEqual(new.stderr, "")

    def test_am25_137_offlist_paths_no_cap(self):
        paths = _paths_305()
        self.assertEqual(len(paths), 137)
        ordered = sorted(paths, key=lambda item: item.encode("utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            proc = _run_new(["--automerge", "--root", str(root), *paths])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(
            proc.stderr,
            "off the automerge allowlist: " + ", ".join(ordered) + "\n",
        )
        self.assertNotIn("more)", proc.stderr)
        self.assertNotIn("(+", proc.stderr)

    def test_am26_138_offlist_paths_no_truncation(self):
        paths = _paths_305() + ["docs/am26-extra.md"]
        self.assertEqual(len(paths), 138)
        ordered = sorted(paths, key=lambda item: item.encode("utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            proc = _run_new(["--automerge", "--root", str(root), *paths])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(
            proc.stderr,
            "off the automerge allowlist: " + ", ".join(ordered) + "\n",
        )
        self.assertIn("docs/am26-extra.md", proc.stderr)
        self.assertNotIn("more)", proc.stderr)

    def test_am27_pages_identical_and_missing_dist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            _write_preview(
                root, "data/narrative_editions/2026-12-10-0951.json", "2026-12-10-0951"
            )
            args = ["--pages", "--root", "."]
            new = _run_new(args, cwd=root)
            old = _run_base(args, cwd=root)
            missing_new = _run_new(["--pages", "--root", ".", "--dist", "dist"], cwd=root)
            missing_old = _run_base(
                ["--pages", "--root", ".", "--dist", "dist"], cwd=root
            )
            review = {
                "slug": "2026-10-05-0937",
                "edition": "2026 Week 6 · Week 4 Review",
                "phase": {"mode": "review"},
            }
            _write_text(root, "data/narrative.json", json.dumps(review) + "\n")
            blocked_new = _run_new(args, cwd=root)
            blocked_old = _run_base(args, cwd=root)
        self.assertEqual(new.returncode, 0)
        self.assertEqual((new.returncode, new.stdout, new.stderr),
                         (old.returncode, old.stdout, old.stderr))
        self.assertEqual(missing_new.returncode, 1)
        self.assertEqual(missing_new.stderr, MISSING_DIST)
        self.assertEqual(missing_new.stderr, missing_old.stderr)
        self.assertEqual(missing_new.returncode, missing_old.returncode)
        self.assertEqual(blocked_new.returncode, 2)
        self.assertEqual(blocked_new.stderr, PAGES_REFUSAL)
        self.assertEqual(blocked_new.stderr, blocked_old.stderr)
        self.assertEqual(blocked_new.returncode, blocked_old.returncode)

    def test_am28_no_mode_argparse(self):
        new = _run_new([])
        old = _run_base([])
        self.assertEqual(new.returncode, 2)
        self.assertEqual(new.returncode, old.returncode)
        self.assertEqual(new.stdout, old.stdout)
        self.assertEqual(new.stderr, old.stderr)
        self.assertIn("choose --automerge or --pages", new.stderr)

    def test_am29_archive_only_still_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            _write_text(root, "data/narrative_archive.json", "[]\n")
            paths = ["data/narrative_archive.json"]
            new = _run_new(["--automerge", "--root", str(root), *paths])
            old = _run_base(["--automerge", "--root", str(root), *paths])
        self.assertEqual(old.returncode, 1)
        self.assertEqual(new.returncode, 1)
        self.assertFalse(review_gate.automerge_allowlisted(paths[0]))
        self.assertEqual(new.stdout, "")
        self.assertEqual(
            new.stderr, "off the automerge allowlist: data/narrative_archive.json\n"
        )
        self.assertNotIn("Review edition changed", new.stderr)

    def test_mm6_duplicates_and_reverse_order_sorted_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            paths = ["z.md", "a.md", "z.md", "m.md", "a.md"]
            proc = _run_new(["--automerge", "--root", str(root), *paths])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(
            proc.stderr, "off the automerge allowlist: a.md, m.md, z.md\n"
        )

class ReviewGateWorkflowNames(unittest.TestCase):
    def test_wf1_automerge_steps_renamed_pages_untouched(self):
        ci = yaml.safe_load(
            (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        )
        qa = yaml.safe_load(
            (REPO / ".github/workflows/edition-qa.yml").read_text(encoding="utf-8")
        )
        narrative = yaml.safe_load(
            (REPO / ".github/workflows/narrative.yml").read_text(encoding="utf-8")
        )
        for parsed, job in ((ci, "automerge"), (qa, "automerge")):
            names = [
                step.get("name")
                for step in ((parsed.get("jobs") or {}).get(job) or {}).get("steps")
                or []
                if isinstance(step, dict)
            ]
            self.assertIn(AUTOMERGE_STEP, names, job)
            self.assertNotIn(PAGES_STEP, names, job)
        narr_names = [
            step.get("name")
            for step in ((narrative.get("jobs") or {}).get("update") or {}).get(
                "steps"
            )
            or []
            if isinstance(step, dict)
        ]
        self.assertIn(PAGES_STEP, narr_names)
        self.assertNotIn(AUTOMERGE_STEP, narr_names)
        narr_text = (REPO / ".github/workflows/narrative.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("review_gate --pages", narr_text)
        ci_run = next(
            step.get("run")
            for step in ci["jobs"]["automerge"]["steps"]
            if step.get("name") == AUTOMERGE_STEP
        )
        qa_run = next(
            step.get("run")
            for step in qa["jobs"]["automerge"]["steps"]
            if step.get("name") == AUTOMERGE_STEP
        )
        self.assertEqual(ci_run, qa_run)


class ReviewGateEquivalence(unittest.TestCase):
    def test_eq3_failclosed_bad_base_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            _init_git(root)
            _commit_all(root, "base")
            args = ["--automerge", "--base", "not-a-real-ref", "--root", "."]
            new = _run_new(args, cwd=root)
            old = _run_base(args, cwd=root)
        self.assertEqual(
            (new.returncode, new.stdout, new.stderr),
            (old.returncode, old.stdout, old.stderr),
        )

    def test_eq_predicates_match_base_on_synthetic_matrix(self):
        cases = [
            (["data/narrative.json"], False, False),
            (["data/narrative_archive.json"], True, True),
            (["README.md", "data/narrative.json"], True, True),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_preview(root, "data/narrative.json")
            _write_text(root, "data/narrative_archive.json", "[]\n")
            for paths, expect_block, expect_human in cases:
                self.assertEqual(
                    review_gate.automerge_blocked(paths, root=root), expect_block, paths
                )
                self.assertEqual(
                    review_gate.requires_human_merge(paths, root=root),
                    expect_human,
                    paths,
                )
                new = _run_new(["--automerge", "--root", str(root), *paths])
                old = _run_base(["--automerge", "--root", str(root), *paths])
                self.assertEqual(new.returncode, old.returncode, paths)
                self.assertEqual(new.stdout, old.stdout, paths)
                if old.returncode == 0:
                    self.assertEqual(new.stderr, old.stderr, paths)
                else:
                    self.assertNotEqual(new.stderr, old.stderr, paths)
                    self.assertNotIn(OLD_COMBINED, new.stderr)


if __name__ == "__main__":
    unittest.main()
