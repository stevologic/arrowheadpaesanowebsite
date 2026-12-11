"""FROZEN-AM2 fail-closed automerge hold (flags + protected-text comparison)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from contextlib import contextmanager
from pathlib import Path

import importlib.util

from tools.chiefs_narrative import facts, review_gate

REPO = Path(__file__).resolve().parents[2]
FIX = Path(__file__).resolve().parent / "fixtures" / "automerge_hold"
BLOB = {
    "73d24421": "73d244210c2690b4c214771677faafa59b48e8be",
    "de42d838": "de42d83844f7f58b6d1a3ba0f48d7b73f3280c64",
    "7caf86c2": "7caf86c2e53ff10b7016819fe4805c87c44c2715",
    "baddc686": "baddc6862a43b970ae528a06e651b08d6d09e4cb",
    "bfe92735": "bfe92735c975a60976ac88d19c47e5f1057cd3a9",
    "33b1f6f8": "33b1f6f87937336bedf8de93bee1eb695e1459a2",
    "f59d1286": "f59d12865513c8e1d0c707b3c9ee7c7170cdf5be",
    "67de4650": "67de4650de5a7efec155293afaee1bf9f6812db6",
}
SHA_424_BASE = "dde6691f144ce565b3c94753cc413f1feb2b40be"
SHA_424_HEAD = "4390d5e1109b75511564732a27cc6e7ac431f467"
SHA_425_BASE = "667ae83a8c87ed1616f2f6765559e398823327f0"
SHA_425_HEAD = "8bdaac025cda45039eed31281575bceb2782666d"
SHA_470_BASE = "3dfa033cc58bf44a660bfef13cb3c74f5ba3ffea"
SHA_470_HEAD = "1796a43eff34c6287f3132073442d831f2e90018"
SHA_343_BASE = "cbea8728b9d65f4d44d35ce50e1893194ccf4560"
SHA_343_HEAD = "4e8ef6f92e3ef906ccf0e897b9dd902ba3a3f16c"
SHA_463_HEAD = "e058b4b99dd43201f123b64eae8b313127f2f9a0"
E25 = "data/narrative_editions/2026-11-25-0947.json"
E24 = "data/narrative_editions/2026-11-24-0948.json"
E26 = "data/narrative_editions/2026-11-26-0948.json"
E470 = "data/narrative_editions/2026-12-10-0951.json"
REPAIR = "data/narrative_repair.json"
NARR = "data/narrative.json"
FLAG_LINE = "headline/lede touched or holdAutomerge set: human merge required"
PROTECTED_LINE = "protected text changed: human merge required"
IDENTITY_LINE = (
    "edition identity or readability fail-closed: human merge required"
)
STEP_SHA = "f8c6c8c08c46e13b52e62ec557f4c73aacd87e6e10d92efb4196bdd09c808bcd"
C1C2_TREES = ("R1", "R2", "R7", "H1", "H8", "N-R2", "N-D2", "P2-1")
PR1_GATE_SHA = "20732ab6fbed1dfd1c891e7053030cd04f0491db"


def _load_ref_extractor():
    path = FIX / "ref_extractor.py"
    spec = importlib.util.spec_from_file_location("pr2_ref_extractor", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ref_extractor = _load_ref_extractor()


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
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


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    src: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    gate_src = src or REPO
    run_env = env or _env()
    run_env = {**run_env, "PYTHONPATH": str(gate_src)}
    return subprocess.run(
        [sys.executable, "-P", "-m", "tools.chiefs_narrative.review_gate", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=run_env,
    )


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=check,
        capture_output=True,
        text=True,
        env=_env(),
    )


def _blob(prefix: str) -> bytes:
    full = BLOB[prefix]
    path = FIX / f"{full}.json"
    data = path.read_bytes()
    digest = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    if digest != full:
        raise AssertionError(f"fixture blob {prefix} sha mismatch: {digest}")
    return data


def _load_json(prefix: str) -> dict:
    return json.loads(_blob(prefix).decode("utf-8"))


def _dumps(payload) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _write(root: Path, rel: str, data: bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _init_repo(root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "qa@example.test")
    _git(root, "config", "user.name", "QA")
    _git(root, "config", "core.quotePath", "true")


def _commit(root: Path, message: str) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def _heavy_nonprotected(payload: dict) -> dict:
    """Rewrite non-protected fields so git will not detect a rename."""
    out = json.loads(json.dumps(payload))
    pad = "completely different text " * 400
    out["storyline"] = {"lede": pad, "body": pad}
    out["theEdge"] = pad
    out["gamePlan"] = {"lede": pad, "body": pad}
    out["currentState"] = {"lede": pad, "body": pad}
    review = out.get("lastGameReview")
    if isinstance(review, dict):
        review = dict(review)
        review["analysis"] = [{"body": pad}]
        review["takeaways"] = [{"body": pad}]
        review["whatWorked"] = pad
        review["whatDidnt"] = pad
        out["lastGameReview"] = review
    return out


def _preview_payload(slug: str = "2026-11-26-0948") -> dict:
    return {
        "slug": slug,
        "edition": "2026 Week 12 · Preview",
        "phase": {"mode": "preview"},
        "headline": "Preview",
        "dek": "Dek text.",
        "lastGameReview": {"lede": "LGR lede."},
    }


def _repair_payload(
    *, hlt=None, hold=None, extra: dict | None = None
) -> dict:
    payload = {
        "droppedSentences": [],
        "correctedSentences": [],
        "leftoverIssues": [],
        "holdOnlySentinels": [],
        "wordShortfall": 0,
    }
    if hlt is not None:
        payload["headlineOrLedeTouched"] = hlt
    if hold is not None:
        payload["holdAutomerge"] = hold
    if extra:
        payload.update(extra)
    return payload


@contextmanager
def _scratch(base_files: dict[str, bytes], head_files: dict[str, bytes] | None = None):
    tmp = tempfile.mkdtemp(prefix="pr2-scratch-")
    root = Path(tmp)
    try:
        _init_repo(root)
        for rel, data in base_files.items():
            _write(root, rel, data)
        base = _commit(root, "base")
        if head_files is not None:
            for rel, data in head_files.items():
                _write(root, rel, data)
            present = {rel for rel in head_files}
            for rel in list(base_files):
                if rel not in present and (root / rel).is_file():
                    (root / rel).unlink()
                    if not any((root / rel).parent.iterdir()):
                        pass
            _commit(root, "head")
        yield root, base
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _automerge(root: Path, *, src: Path | None = None) -> subprocess.CompletedProcess:
    return _run_cli(
        ["--automerge", "--base", "HEAD~1", "--root", "."], cwd=root, src=src
    )


def _lines(proc: subprocess.CompletedProcess) -> list[str]:
    return [line for line in proc.stderr.splitlines() if line]


def _pr2_lines(proc: subprocess.CompletedProcess) -> list[str]:
    return [
        line
        for line in _lines(proc)
        if line.startswith(FLAG_LINE)
        or line.startswith(PROTECTED_LINE)
        or line.startswith(IDENTITY_LINE)
    ]


def _has_pr2(proc: subprocess.CompletedProcess) -> bool:
    return bool(_pr2_lines(proc))


def _export_tree(sha: str, dest: Path, prefixes: tuple[str, ...] = ("data/",)) -> None:
    listed = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", sha],
        cwd=REPO,
        text=True,
    )
    for rel in listed.splitlines():
        if not any(rel == prefix or rel.startswith(prefix) for prefix in prefixes):
            continue
        data = subprocess.check_output(["git", "show", f"{sha}:{rel}"], cwd=REPO)
        _write(dest, rel, data)


def _copy_gate_package(dest: Path) -> None:
    src = REPO / "tools" / "chiefs_narrative"
    target = dest / "tools" / "chiefs_narrative"
    target.mkdir(parents=True, exist_ok=True)
    for name in ("__init__.py", "config.py", "review_gate.py"):
        shutil.copy2(src / name, target / name)


def _pr1_gate_pkg(tmp: Path) -> Path:
    """Install the PR 1 review_gate.py under tmp for old-code CLI controls."""
    dest = tmp / "tools" / "chiefs_narrative"
    dest.mkdir(parents=True, exist_ok=True)
    src = REPO / "tools" / "chiefs_narrative"
    shutil.copy2(src / "__init__.py", dest / "__init__.py")
    shutil.copy2(src / "config.py", dest / "config.py")
    blob = subprocess.check_output(
        ["git", "show", f"{PR1_GATE_SHA}:tools/chiefs_narrative/review_gate.py"],
        cwd=REPO,
    )
    (dest / "review_gate.py").write_bytes(blob)
    return tmp


@contextmanager
def _worktree(sha: str):
    tmp = tempfile.mkdtemp(prefix="pr2-wt-")
    try:
        subprocess.check_call(
            ["git", "worktree", "add", "--detach", "-q", tmp, sha],
            cwd=REPO,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        yield Path(tmp)
    finally:
        subprocess.call(
            ["git", "worktree", "remove", "--force", tmp],
            cwd=REPO,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        shutil.rmtree(tmp, ignore_errors=True)


def _cli_on_commits(base: str, head: str) -> subprocess.CompletedProcess:
    with _worktree(head) as root:
        return _run_cli(["--automerge", "--base", base, "--root", str(root)], cwd=root)


def _pages_on_commit(sha: str) -> subprocess.CompletedProcess:
    with _worktree(sha) as root:
        return _run_cli(["--pages", "--root", str(root)], cwd=root)


def _edition_blob_corpus() -> dict[str, str]:
    corpus: dict[str, str] = {}
    rows = [
        line.rstrip("\n").split("\t")
        for line in (FIX / "promotes.tsv").read_text().splitlines()
        if line.strip()
    ]
    for number, _br, base, head, *_rest in rows:
        if int(number) < 401:
            continue
        for ref in (base, head):
            listed = subprocess.check_output(
                ["git", "ls-tree", "-r", ref, "data/"],
                cwd=REPO,
                text=True,
            )
            for line in listed.splitlines():
                meta, path = line.split("\t")
                if path == NARR or (
                    path.startswith("data/narrative_editions/") and path.endswith(".json")
                ):
                    corpus.setdefault(meta.split()[2], path)
    for full in BLOB.values():
        corpus.setdefault(full, "fixture")
    return corpus


def _facts_whole(payload: dict):
    texts = [text for text in facts.rendered_body_field_texts(payload) if text]
    render = texts[0] if texts else ""
    lgr = facts._primary_body_text((payload or {}).get("lastGameReview"))
    headline = (payload or {}).get("headline")
    stored = (
        headline
        if isinstance(headline, str)
        else ("" if headline is None else None)
    )
    return (stored, render, lgr)


def _synthetic_blobs(base: dict) -> dict[str, dict]:
    dek_two = json.loads(json.dumps(base))
    dek_two["dek"] = (dek_two.get("dek") or "x") + "\n\nSecond paragraph."
    lgr_two = json.loads(json.dumps(base))
    lgr_two["lastGameReview"]["lede"] += "\n\nSecond paragraph."
    head_space = json.loads(json.dumps(base))
    head_space["headline"] = "  " + head_space["headline"]
    lgr_double = json.loads(json.dumps(base))
    lgr_double["lastGameReview"]["lede"] = lgr_double["lastGameReview"]["lede"].replace(
        " ", "  ", 1
    )
    dek_ws = json.loads(json.dumps(base))
    dek_ws["dek"] = "   "
    phase_review = json.loads(json.dumps(base))
    phase_review["phase"] = {"mode": "review"}
    lgr_string = json.loads(json.dumps(base))
    lgr_string["lastGameReview"] = "string-form lede "
    pin_bl1 = json.loads(json.dumps(base))
    pin_bl1["lastGameReview"]["body"] = "UNCHANGED BODY TEXT THAT IS NOT THE LEDE"
    return {
        "dek-two-paragraphs": dek_two,
        "lgr-two-paragraphs": lgr_two,
        "headline-leading-space": head_space,
        "lgr-inner-double-space": lgr_double,
        "dek-whitespace-only": dek_ws,
        "phase-review": phase_review,
        "lgr-string": lgr_string,
        "pin-bl1-body-and-lede": pin_bl1,
    }


def _python_on_path(env: dict[str, str], bin_dir: Path) -> dict[str, str]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    python = bin_dir / "python"
    if not python.exists():
        python.symlink_to(sys.executable)
    env = dict(env)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return env


def _step_text() -> str:
    path = FIX / "steps" / "ci.yml.automerge-refuse.sh"
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != STEP_SHA:
        raise AssertionError(f"step script sha mismatch: {digest}")
    return data.decode("utf-8")


def _gate_stderr(text: str) -> str:
    """Drop git fetch/worktree progress; keep the gate's refusal lines."""
    keep: list[str] = []
    for line in text.splitlines(keepends=True):
        if line.startswith("From ") or line.startswith(" * branch"):
            continue
        if line.startswith("Preparing worktree") or line.startswith("HEAD is now at"):
            continue
        keep.append(line)
    return "".join(keep)


def _replay_step(workspace: Path, runner_temp: Path) -> subprocess.CompletedProcess:
    script = (
        _step_text()
        .replace("${{ github.base_ref }}", "main")
        .replace("${RUNNER_TEMP}", str(runner_temp))
        .replace("${GITHUB_WORKSPACE}", str(workspace))
    )
    env = _python_on_path(_env(), runner_temp / "bin")
    env["RUNNER_TEMP"] = str(runner_temp)
    env["GITHUB_WORKSPACE"] = str(workspace)
    return subprocess.run(
        ["bash", "-c", script],
        cwd=str(workspace),
        capture_output=True,
        text=True,
        env=env,
    )


def _build_c12_repo(
    dest: Path, base_sha: str, mutate
) -> None:
    """origin/main = scenario base + PR2 gate; HEAD = mutated tree + same gate."""
    _init_repo(dest)
    _export_tree(base_sha, dest, ("data/", "public/images/narrative/"))
    _copy_gate_package(dest)
    _commit(dest, "base-with-pr2-gate")
    _git(dest, "branch", "-M", "main")
    _git(dest, "checkout", "-q", "-b", "pr-head")
    mutate(dest)
    _commit(dest, "head")
    _git(dest, "remote", "add", "origin", str(dest))
    _git(dest, "fetch", "-q", "origin", "main")


def _load_and_edit(root: Path, rel: str, editor) -> None:
    payload = json.loads((root / rel).read_text(encoding="utf-8"))
    editor(payload)
    (root / rel).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


class PinExtractor125(unittest.TestCase):
    def test_pin_125_copy_vs_facts_vs_ref(self):
        corpus = _edition_blob_corpus()
        objs: dict[str, dict] = {}
        mismatches: list[str] = []
        for sha in sorted(corpus):
            raw = subprocess.check_output(
                ["git", "cat-file", "blob", sha], cwd=REPO
            )
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            objs[sha] = payload
            fw = _facts_whole(payload)
            try:
                kw = ref_extractor.extract(payload)[:3]
            except ref_extractor.NonStringHeadline as exc:
                kw = ("ERR", type(exc).__name__, str(exc)[:80])
            got = review_gate.automerge_protected_text(payload)
            if tuple(fw) != tuple(kw):
                mismatches.append(f"karen-facts:{sha[:12]}")
            if tuple(got) != tuple(fw):
                mismatches.append(f"copy-facts:{sha[:12]}")
        self.assertGreaterEqual(len(objs), 117, f"real blobs={len(objs)}")
        base = json.loads(json.dumps(objs[BLOB["bfe92735"]]))
        synth = _synthetic_blobs(base)
        self.assertEqual(len(synth), 8)
        for name, payload in synth.items():
            fw = _facts_whole(payload)
            kw = ref_extractor.extract(payload)[:3]
            got = review_gate.automerge_protected_text(payload)
            if tuple(fw) != tuple(kw) or tuple(got) != tuple(fw):
                mismatches.append(f"synth:{name}")
        total = len(objs) + len(synth)
        self.assertEqual(total, 125, f"pin inputs={total} real={len(objs)}")
        self.assertEqual(mismatches, [])


class RowsR1ToR11(unittest.TestCase):
    def test_r1_424_lgr_lede_hold(self):
        proc = _cli_on_commits(SHA_424_BASE, SHA_424_HEAD)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(PROTECTED_LINE, proc.stderr)
        self.assertIn(f"{E25}: lastGameReview.lede", proc.stderr)
        self.assertNotIn(FLAG_LINE, proc.stderr)

    def test_r2_425_takeaway_only_no_hold(self):
        proc = _cli_on_commits(SHA_425_BASE, SHA_425_HEAD)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")

    def test_r3_1124_analysis_only(self):
        base_files = {
            E24: _blob("7caf86c2"),
            NARR: _dumps(_preview_payload()),
        }
        head_files = {
            E24: _blob("baddc686"),
            NARR: base_files[NARR],
        }
        with _scratch(base_files, head_files) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")

    def test_r4_headline_one_word(self):
        payload = _load_json("33b1f6f8")
        payload["headline"] = payload["headline"] + " X"
        with _scratch(
            {E26: _blob("bfe92735"), NARR: _blob("bfe92735")},
            {E26: _dumps(payload), NARR: _blob("bfe92735")},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{E26}: headline", proc.stderr)

    def test_r5_dek_first_paragraph(self):
        payload = _load_json("33b1f6f8")
        payload["dek"] = payload["dek"] + " edited."
        with _scratch(
            {E26: _blob("bfe92735"), NARR: _blob("bfe92735")},
            {E26: _dumps(payload), NARR: _blob("bfe92735")},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{E26}: lede", proc.stderr)

    def test_r6_inner_space_and_case(self):
        payload = _load_json("33b1f6f8")
        payload["lastGameReview"]["lede"] = payload["lastGameReview"]["lede"].replace(
            " ", "  ", 1
        )
        with _scratch(
            {E26: _blob("bfe92735"), NARR: _blob("bfe92735")},
            {E26: _dumps(payload), NARR: _blob("bfe92735")},
        ) as (root, _base):
            space = _automerge(root)
        payload = _load_json("33b1f6f8")
        lede = payload["lastGameReview"]["lede"]
        payload["lastGameReview"]["lede"] = lede[0].swapcase() + lede[1:]
        with _scratch(
            {E26: _blob("bfe92735"), NARR: _blob("bfe92735")},
            {E26: _dumps(payload), NARR: _blob("bfe92735")},
        ) as (root, _base):
            case = _automerge(root)
        self.assertEqual(space.returncode, 1, space.stderr)
        self.assertEqual(case.returncode, 1, case.stderr)
        self.assertIn("lastGameReview.lede", space.stderr)
        self.assertIn("lastGameReview.lede", case.stderr)

    def test_r7_470_new_edition_no_pr2_line(self):
        proc = _cli_on_commits(SHA_470_BASE, SHA_470_HEAD)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertFalse(_has_pr2(proc), proc.stderr)
        self.assertIn("off the automerge allowlist:", proc.stderr)

    def test_r8_added_slug_exists_or_mismatch(self):
        src = _load_json("73d24421")
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {
                E25: _blob("73d24421"),
                NARR: _dumps(_preview_payload()),
                "data/narrative_editions/dup-1125.json": _dumps(src),
            },
        ) as (root, _base):
            exists = _automerge(root)
        with _scratch(
            {NARR: _blob("f59d1286")},
            {
                NARR: _blob("67de4650"),
                E470: _dumps({**_load_json("67de4650"), "slug": "2026-12-10-0952"}),
            },
        ) as (root, _base):
            mismatch = _automerge(root)
        self.assertEqual(exists.returncode, 1, exists.stderr)
        self.assertIn("added-slug-exists-on-base", exists.stderr)
        self.assertEqual(mismatch.returncode, 1, mismatch.stderr)
        self.assertIn("slug-mismatch", mismatch.stderr)

    def test_r9_base_blob_unreadable(self):
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: _blob("de42d838"), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            sha = _git(root, "rev-parse", f"HEAD~1:{E25}").stdout.strip()
            obj = root / ".git" / "objects" / sha[:2] / sha[2:]
            self.assertTrue(obj.is_file(), sha)
            obj.unlink()
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("base-unreadable", proc.stderr)

    def test_r10_deleted_edition(self):
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{E25}: deleted", proc.stderr)

    def test_r11_unparsable_head_or_base(self):
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: b'{"slug": ', NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            head = _automerge(root)
        with _scratch(
            {E25: b'{"slug": ', NARR: _dumps(_preview_payload())},
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            base = _automerge(root)
        self.assertEqual(head.returncode, 1, head.stderr)
        self.assertIn("unparseable", head.stderr)
        self.assertEqual(base.returncode, 1, base.stderr)
        self.assertTrue(
            "base-unreadable" in base.stderr or "unparseable" in base.stderr,
            base.stderr,
        )


class RowsNA(unittest.TestCase):
    def test_n_r1_rename_identical(self):
        dest = "data/narrative_editions/2026-11-25-0947-b.json"
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {dest: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            # force git rename detection: identical blob, -M
            proc = _automerge(root)
            status = _git(root, "diff", "--name-status", "-M", "HEAD~1...HEAD")
        self.assertIn("R100", status.stdout, status.stdout)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")

    def test_n_r2_rename_plus_lgr(self):
        dest = "data/narrative_editions/2026-11-25-0947-b.json"
        payload = _load_json("73d24421")
        payload["lastGameReview"]["lede"] += " Hand edit."
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {dest: _dumps(payload), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("lastGameReview.lede", proc.stderr)
        self.assertIn("2026-11-25-0947-b.json", proc.stderr)

    def test_n_d1_delete_add_same_slug_no_protected(self):
        payload = _heavy_nonprotected(_load_json("73d24421"))
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {
                "data/narrative_editions/zz-copy.json": json.dumps(
                    payload, ensure_ascii=False, indent=1
                ).encode("utf-8")
                + b"\n",
                NARR: _dumps(_preview_payload()),
            },
        ) as (root, _base):
            proc = _automerge(root)
            status = _git(root, "diff", "--name-status", "-M", "HEAD~1...HEAD")
        self.assertIn("D\t" + E25, status.stdout, status.stdout)
        self.assertIn("A\tdata/narrative_editions/zz-copy.json", status.stdout)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_n_d2_delete_add_plus_lgr(self):
        payload = _heavy_nonprotected(_load_json("73d24421"))
        payload["lastGameReview"]["lede"] += " Hand edit."
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {
                "data/narrative_editions/zz-copy.json": json.dumps(
                    payload, ensure_ascii=False, indent=1
                ).encode("utf-8")
                + b"\n",
                NARR: _dumps(_preview_payload()),
            },
        ) as (root, _base):
            proc = _automerge(root)
            status = _git(root, "diff", "--name-status", "-M", "HEAD~1...HEAD")
        self.assertIn("D\t" + E25, status.stdout, status.stdout)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("zz-copy.json: lastGameReview.lede", proc.stderr)

    def test_n_d3_unpaired_delete_and_slug_mismatch(self):
        payload = _heavy_nonprotected(_load_json("73d24421"))
        payload["slug"] = "2099-01-01-0000"
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {
                "data/narrative_editions/2099-01-01-0000.json": json.dumps(
                    payload, ensure_ascii=False, indent=1
                ).encode("utf-8")
                + b"\n",
                NARR: _dumps(_preview_payload()),
            },
        ) as (root, _base):
            proc = _automerge(root)
            status = _git(root, "diff", "--name-status", "-M", "HEAD~1...HEAD")
        self.assertIn("D\t" + E25, status.stdout, status.stdout)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{E25}: deleted", proc.stderr)
        self.assertIn("slug-mismatch", proc.stderr)

    def test_n_a1_added_slug_exists(self):
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {
                E25: _blob("73d24421"),
                NARR: _dumps(_preview_payload()),
                "data/narrative_editions/dup-1125.json": _blob("73d24421"),
            },
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("added-slug-exists-on-base", proc.stderr)

    def test_n_a2_470_slug_mismatch(self):
        payload = _load_json("67de4650")
        payload["slug"] = "2026-12-10-0952"
        with _scratch(
            {NARR: _blob("f59d1286")},
            {NARR: _blob("67de4650"), E470: _dumps(payload)},
        ) as (root, _base):
            edited = _automerge(root)
        self.assertEqual(edited.returncode, 1, edited.stderr)
        self.assertIn("slug-mismatch", edited.stderr)

    def test_n_a3_reused_slug(self):
        live = _load_json("bfe92735")
        live["slug"] = "2026-11-25-0947"
        with _scratch(
            {
                E25: _blob("73d24421"),
                E26: _blob("bfe92735"),
                NARR: _blob("bfe92735"),
            },
            {
                E25: _blob("73d24421"),
                E26: _blob("bfe92735"),
                NARR: _dumps(live),
            },
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("reused-slug", proc.stderr)
        self.assertIn(NARR, proc.stderr)

    def test_n_a4_parse_error_modified(self):
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: b'{"slug": ', NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("unparseable", proc.stderr)

    def test_n_a5_parse_error_added(self):
        with _scratch(
            {NARR: _blob("f59d1286")},
            {NARR: _blob("67de4650"), E470: b"[1,2"},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("unparseable", proc.stderr)

    def test_n_a6_nonobject(self):
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: b"[]\n", NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("nonobject", proc.stderr)

    def test_n_a7_slug_removed(self):
        payload = _load_json("73d24421")
        payload.pop("slug", None)
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("slug-missing", proc.stderr)

    def test_n_a8_slug_int(self):
        payload = _load_json("73d24421")
        payload["slug"] = 20261125
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("slug-missing", proc.stderr)

    def test_n_a9_added_carrying_live_slug(self):
        with _scratch(
            {E26: _blob("bfe92735"), NARR: _blob("bfe92735")},
            {
                E26: _blob("bfe92735"),
                NARR: _blob("bfe92735"),
                "data/narrative_editions/zz-new.json": _blob("bfe92735"),
            },
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("added-slug-exists-on-base", proc.stderr)

    def test_n_cost_new_edition_lede_edit_no_comparison(self):
        payload = _load_json("67de4650")
        payload["headline"] = payload["headline"] + " hand edit"
        with _scratch(
            {NARR: _blob("f59d1286")},
            {NARR: _dumps(payload), E470: _dumps(payload)},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertNotIn(PROTECTED_LINE, proc.stderr)


class RowsParagraphWhitespace(unittest.TestCase):
    def test_p2_1_lgr_paragraph_two(self):
        payload = _load_json("73d24421")
        payload["lastGameReview"]["lede"] += "\n\nParagraph two added."
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{E25}: lastGameReview.lede", proc.stderr)

    def test_p2_2_dek_paragraph_two(self):
        payload = _load_json("73d24421")
        payload["dek"] = payload["dek"] + "\n\nParagraph two added."
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{E25}: lede", proc.stderr)

    def test_w1_inner_double_space(self):
        payload = _load_json("73d24421")
        payload["lastGameReview"]["lede"] = payload["lastGameReview"]["lede"].replace(
            " ", "  ", 1
        )
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("lastGameReview.lede", proc.stderr)

    def test_w2_leading_trailing_stripped(self):
        payload = _load_json("73d24421")
        payload["lastGameReview"]["lede"] = " " + payload["lastGameReview"]["lede"] + "  "
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_w3_headline_leading_space(self):
        payload = _load_json("73d24421")
        payload["headline"] = " " + payload["headline"]
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{E25}: headline", proc.stderr)

    def test_w4_nfc_to_nfd(self):
        payload = _load_json("73d24421")
        payload["lastGameReview"]["lede"] = payload["lastGameReview"]["lede"] + " Café."
        nfc = _dumps(payload)
        nfd_payload = json.loads(nfc.decode("utf-8"))
        nfd_payload["lastGameReview"]["lede"] = unicodedata.normalize(
            "NFD", nfd_payload["lastGameReview"]["lede"]
        )
        self.assertNotEqual(
            nfd_payload["lastGameReview"]["lede"].encode("utf-8"),
            payload["lastGameReview"]["lede"].encode("utf-8"),
        )
        with _scratch(
            {E25: nfc, NARR: _dumps(_preview_payload())},
            {E25: _dumps(nfd_payload), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("lastGameReview.lede", proc.stderr)

    def test_pin_bl1_cli_body_unchanged_lede_edited(self):
        base = _load_json("73d24421")
        base["lastGameReview"]["body"] = "UNCHANGED BODY TEXT THAT IS NOT THE LEDE"
        head = json.loads(json.dumps(base))
        head["lastGameReview"]["lede"] = base["lastGameReview"]["lede"] + " edited."
        with _scratch(
            {E25: _dumps(base), NARR: _dumps(_preview_payload())},
            {E25: _dumps(head), NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{E25}: lastGameReview.lede", proc.stderr)


class RowsHFlags(unittest.TestCase):
    def test_h1_kenny_bundle_repair_line(self):
        repair = (FIX / "repair-463.json").read_bytes()
        allow = {
            NARR: _blob("67de4650"),
            E470: _blob("67de4650"),
            REPAIR: repair,
        }
        with _scratch(
            {
                NARR: _blob("f59d1286"),
                REPAIR: (FIX / "repair-470.json").read_bytes(),
            },
            allow,
        ) as (root, _base):
            proc = _automerge(root)
            restricted = _run_cli(
                ["--automerge", "--root", str(root), NARR, E470, REPAIR],
                cwd=root,
            )
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(FLAG_LINE, proc.stderr)
        self.assertIn(f"{REPAIR}: headlineOrLedeTouched+holdAutomerge", proc.stderr)
        self.assertIn(FLAG_LINE, restricted.stderr)
        self.assertIn(REPAIR, restricted.stderr)

    def test_h2_hold_only(self):
        with _scratch(
            {E26: _blob("bfe92735"), REPAIR: _dumps(_repair_payload())},
            {
                E26: _blob("bfe92735"),
                REPAIR: _dumps(_repair_payload(hlt=False, hold=True)),
            },
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{REPAIR}: holdAutomerge", proc.stderr)
        self.assertNotIn("headlineOrLedeTouched", proc.stderr.split(REPAIR, 1)[-1])

    def test_h3_edition_hold_only(self):
        payload = _load_json("bfe92735")
        payload["holdAutomerge"] = True
        with _scratch(
            {E26: _blob("bfe92735")},
            {E26: _dumps(payload)},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(FLAG_LINE, proc.stderr)
        self.assertIn("holdAutomerge", proc.stderr)

    def test_h3b_edition_hlt_only(self):
        payload = _load_json("bfe92735")
        payload["headlineOrLedeTouched"] = True
        with _scratch(
            {E26: _blob("bfe92735")},
            {E26: _dumps(payload)},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{E26}: headlineOrLedeTouched)", proc.stderr)
        self.assertNotIn("headlineOrLedeTouched+holdAutomerge", proc.stderr)

    def test_h4_malformed(self):
        with _scratch(
            {REPAIR: _dumps(_repair_payload())},
            {REPAIR: b'{"holdAutomerge": tru'},
        ) as (root, _base):
            repair = _automerge(root)
        with _scratch(
            {E26: _blob("bfe92735")},
            {E26: b'{"holdAutomerge": tru'},
        ) as (root, _base):
            edition = _automerge(root)
        self.assertEqual(repair.returncode, 1, repair.stderr)
        self.assertIn(IDENTITY_LINE, repair.stderr)
        self.assertEqual(edition.returncode, 1, edition.stderr)
        self.assertIn(IDENTITY_LINE, edition.stderr)

    def test_h5_nonobject_and_string_true(self):
        with _scratch(
            {REPAIR: _dumps(_repair_payload())},
            {REPAIR: b"[]\n"},
        ) as (root, _base):
            empty = _automerge(root)
        with _scratch(
            {REPAIR: _dumps(_repair_payload())},
            {REPAIR: _dumps({"holdAutomerge": "true"})},
        ) as (root, _base):
            strue = _automerge(root)
        self.assertEqual(empty.returncode, 1, empty.stderr)
        self.assertIn("nonobject", empty.stderr)
        self.assertEqual(strue.returncode, 1, strue.stderr)
        self.assertIn(FLAG_LINE, strue.stderr)

    def test_h6_deleted_repair(self):
        with _scratch(
            {REPAIR: _dumps(_repair_payload(hlt=False, hold=False)), NARR: _dumps(_preview_payload())},
            {NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(f"{REPAIR}: deleted", proc.stderr)

    def test_h7_missing_keys_no_flag_hold(self):
        with _scratch(
            {REPAIR: _dumps(_repair_payload()), E26: _blob("bfe92735")},
            {REPAIR: _dumps(_repair_payload()), E26: _blob("33b1f6f8")},
        ) as (root, _base):
            proc = _automerge(root)
        self.assertNotIn(FLAG_LINE, proc.stderr)

    def test_h8_425_and_343_exit_0(self):
        p425 = _cli_on_commits(SHA_425_BASE, SHA_425_HEAD)
        p343 = _cli_on_commits(SHA_343_BASE, SHA_343_HEAD)
        self.assertEqual(p425.returncode, 0, p425.stderr)
        self.assertEqual(p343.returncode, 0, p343.stderr)

    def test_h9_470_no_pr2_line(self):
        proc = _cli_on_commits(SHA_470_BASE, SHA_470_HEAD)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertFalse(_has_pr2(proc), proc.stderr)


class RowsFlagClass(unittest.TestCase):
    COMBOS = (
        (True, True),
        (True, False),
        (True, None),
        (False, True),
        (False, False),
        (False, None),
        (None, True),
        (None, False),
        (None, None),
    )
    NONBOOL = ("true", "false", 1, 0, None, [], {})

    def _apply_flags(self, payload: dict, hlt, hold) -> dict:
        out = json.loads(json.dumps(payload))
        if hlt is None:
            out.pop("headlineOrLedeTouched", None)
        else:
            out["headlineOrLedeTouched"] = hlt
        if hold is None:
            out.pop("holdAutomerge", None)
        else:
            out["holdAutomerge"] = hold
        return out

    def test_file_kind_flag_combinations(self):
        edition = _load_json("bfe92735")
        for hlt, hold in self.COMBOS:
            expect_flag = hlt is True or hold is True
            head_ed = self._apply_flags(edition, hlt, hold)
            with _scratch({E26: _blob("bfe92735")}, {E26: _dumps(head_ed)}) as (
                root,
                _base,
            ):
                a_proc = _automerge(root)
            if expect_flag:
                self.assertEqual(a_proc.returncode, 1, (hlt, hold, a_proc.stderr))
                self.assertIn(FLAG_LINE, a_proc.stderr)
            else:
                self.assertEqual(a_proc.returncode, 0, (hlt, hold, a_proc.stderr))

            with _scratch(
                {REPAIR: _dumps(_repair_payload()), E26: _blob("bfe92735")},
                {
                    REPAIR: _dumps(
                        _repair_payload(hlt=hlt, hold=hold, extra={"wordShortfall": 1})
                    ),
                    E26: _blob("bfe92735"),
                },
            ) as (root, _base):
                b_proc = _automerge(root)
            self.assertEqual(b_proc.returncode, 1, (hlt, hold, b_proc.stderr))
            if expect_flag:
                self.assertIn(FLAG_LINE, b_proc.stderr)
            else:
                self.assertNotIn(FLAG_LINE, b_proc.stderr)

            head_n = self._apply_flags(edition, hlt, hold)
            with _scratch({NARR: _blob("bfe92735")}, {NARR: _dumps(head_n)}) as (
                root,
                _base,
            ):
                c_proc = _automerge(root)
            if expect_flag:
                self.assertEqual(c_proc.returncode, 1, (hlt, hold, c_proc.stderr))
                self.assertIn(FLAG_LINE, c_proc.stderr)

    def test_nonbool_14(self):
        for value in self.NONBOOL:
            for rel, base_blob in (
                (E26, _blob("bfe92735")),
                (REPAIR, _dumps(_repair_payload())),
            ):
                if rel == E26:
                    payload = _load_json("bfe92735")
                    payload["holdAutomerge"] = value
                    head = _dumps(payload)
                    base = {E26: base_blob}
                    head_files = {E26: head}
                else:
                    payload = _repair_payload()
                    payload["holdAutomerge"] = value
                    base = {REPAIR: base_blob, E26: _blob("bfe92735")}
                    head_files = {REPAIR: _dumps(payload), E26: _blob("bfe92735")}
                with _scratch(base, head_files) as (root, _base):
                    proc = _automerge(root)
                self.assertEqual(proc.returncode, 1, (rel, value, proc.stderr))
                self.assertTrue(
                    FLAG_LINE in proc.stderr or IDENTITY_LINE in proc.stderr,
                    (rel, value, proc.stderr),
                )

    def test_unchanged_repair_flags_ignored(self):
        with _scratch(
            {
                E26: _blob("bfe92735"),
                REPAIR: _dumps(_repair_payload(hlt=True, hold=True)),
            },
            {
                E26: _blob("33b1f6f8"),
                REPAIR: _dumps(_repair_payload(hlt=True, hold=True)),
            },
        ) as (root, _base):
            proc = _automerge(root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(FLAG_LINE, proc.stderr)


class RowsC1C2(unittest.TestCase):
    def _direct_and_steps(self, builder):
        with tempfile.TemporaryDirectory(prefix="pr2-c12-") as tmp:
            workspace = Path(tmp) / "ws"
            workspace.mkdir()
            builder(workspace)
            direct = _run_cli(
                ["--automerge", "--base", "origin/main", "--root", str(workspace)],
                cwd=workspace,
                src=workspace,
            )
            results = {"direct": direct}
            for name in ("C1", "C2"):
                runner = Path(tmp) / f"runner-{name}"
                runner.mkdir()
                results[name] = _replay_step(workspace, runner)
            return results

    def test_c1_c2_trees(self):
        def r1(dest: Path) -> None:
            _build_c12_repo(
                dest,
                SHA_424_BASE,
                lambda root: _export_tree(
                    SHA_424_HEAD, root, ("data/", "public/images/narrative/")
                ),
            )

        def r2(dest: Path) -> None:
            _build_c12_repo(
                dest,
                SHA_425_BASE,
                lambda root: _export_tree(
                    SHA_425_HEAD, root, ("data/", "public/images/narrative/")
                ),
            )

        def r7(dest: Path) -> None:
            _build_c12_repo(
                dest,
                SHA_470_BASE,
                lambda root: _export_tree(
                    SHA_470_HEAD, root, ("data/", "public/images/narrative/")
                ),
            )

        def h1(dest: Path) -> None:
            _init_repo(dest)
            _write(dest, NARR, _blob("f59d1286"))
            _write(dest, REPAIR, (FIX / "repair-470.json").read_bytes())
            _copy_gate_package(dest)
            _commit(dest, "base-with-pr2-gate")
            _git(dest, "branch", "-M", "main")
            _git(dest, "checkout", "-q", "-b", "pr-head")
            _write(dest, REPAIR, (FIX / "repair-463.json").read_bytes())
            _write(dest, NARR, _blob("67de4650"))
            _write(dest, E470, _blob("67de4650"))
            _commit(dest, "head")
            _git(dest, "remote", "add", "origin", str(dest))
            _git(dest, "fetch", "-q", "origin", "main")

        def h8(dest: Path) -> None:
            _build_c12_repo(
                dest,
                SHA_425_BASE,
                lambda root: _export_tree(
                    SHA_425_HEAD, root, ("data/", "public/images/narrative/")
                ),
            )

        def n_r2(dest: Path) -> None:
            def mutate(root: Path) -> None:
                src = root / E25
                dest_path = root / "data/narrative_editions/2026-11-25-0947-b.json"
                payload = json.loads(src.read_text(encoding="utf-8"))
                payload["lastGameReview"]["lede"] += " Hand edit."
                src.unlink()
                dest_path.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )

            _build_c12_repo(dest, SHA_424_BASE, mutate)

        def n_d2(dest: Path) -> None:
            def mutate(root: Path) -> None:
                src = root / E25
                payload = _heavy_nonprotected(
                    json.loads(src.read_text(encoding="utf-8"))
                )
                payload["lastGameReview"]["lede"] += " Hand edit."
                src.unlink()
                (root / "data/narrative_editions/zz-copy.json").write_text(
                    json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                    encoding="utf-8",
                )

            _build_c12_repo(dest, SHA_424_BASE, mutate)

        def p2_1(dest: Path) -> None:
            def mutate(root: Path) -> None:
                _load_and_edit(
                    root,
                    E25,
                    lambda d: d["lastGameReview"].__setitem__(
                        "lede", d["lastGameReview"]["lede"] + "\n\nParagraph two added."
                    ),
                )

            _build_c12_repo(dest, SHA_424_BASE, mutate)

        builders = {
            "R1": r1,
            "R2": r2,
            "R7": r7,
            "H1": h1,
            "H8": h8,
            "N-R2": n_r2,
            "N-D2": n_d2,
            "P2-1": p2_1,
        }
        self.assertEqual(tuple(builders), C1C2_TREES)
        for tree, builder in builders.items():
            with self.subTest(tree=tree):
                results = self._direct_and_steps(builder)
                direct = results["direct"]
                for name in ("C1", "C2"):
                    step = results[name]
                    step_gate = _gate_stderr(step.stderr)
                    self.assertEqual(
                        step.returncode,
                        direct.returncode,
                        f"{tree} {name} rc={step.returncode} stderr={step.stderr!r} "
                        f"direct={direct.stderr!r}",
                    )
                    self.assertEqual(
                        step_gate,
                        direct.stderr,
                        f"{tree} {name}\nstep={step_gate!r}\ndirect={direct.stderr!r}",
                    )


class RowsHistoricalAndPages(unittest.TestCase):
    def test_flip_table_58(self):
        frozen = {}
        for line in (FIX / "pr2-flip-table.tsv").read_text().splitlines():
            cols = line.split("\t")
            frozen[cols[0].lstrip("#")] = cols[3]
        rows = [
            line.rstrip("\n").split("\t")
            for line in (FIX / "promotes.tsv").read_text().splitlines()
            if line.strip()
        ]
        diffs = []
        for number, _br, base, head, *_rest in rows:
            proc = _cli_on_commits(base, head)
            hold = _has_pr2(proc)
            be = 0 if proc.returncode == 0 and not hold else None
            # base exit is from frozen table, not this CLI (this CLI is PR2)
            expected = frozen[number]
            if expected.startswith("FLIP") or expected == "stays 0":
                if expected == "stays 0":
                    if proc.returncode != 0 or hold:
                        diffs.append((number, "stays 0", proc.returncode, proc.stderr))
                else:
                    if proc.returncode != 1 or not hold:
                        diffs.append((number, expected, proc.returncode, proc.stderr))
            elif expected.startswith("already 1; adds hold line"):
                if proc.returncode != 1 or not hold:
                    diffs.append((number, expected, proc.returncode, proc.stderr))
            elif expected.startswith("already 1; no hold line"):
                if proc.returncode != 1 or hold:
                    diffs.append((number, expected, proc.returncode, proc.stderr))
            del be
        self.assertEqual(diffs, [])
        self.assertEqual(len(rows), 58)

    def test_pages_byte_identical_on_58(self):
        rows = [
            line.rstrip("\n").split("\t")
            for line in (FIX / "promotes.tsv").read_text().splitlines()
            if line.strip()
        ]
        mismatches = []
        with _worktree(PR1_GATE_SHA) as base_gate:
            for number, _br, _base, head, *_rest in rows:
                with _worktree(head) as tree:
                    new = _run_cli(
                        ["--pages", "--root", str(tree)], cwd=tree, src=REPO
                    )
                    old = _run_cli(
                        ["--pages", "--root", str(tree)], cwd=tree, src=base_gate
                    )
                if (new.returncode, new.stdout, new.stderr) != (
                    old.returncode,
                    old.stdout,
                    old.stderr,
                ):
                    mismatches.append(
                        (
                            number,
                            new.returncode,
                            old.returncode,
                            new.stderr,
                            old.stderr,
                        )
                    )
        self.assertEqual(mismatches, [])


class RowsT1HeadlineType(unittest.TestCase):
    """FROZEN-AM2 §2: present non-string headline → hold, fail closed."""

    def _only_headline(self, value):
        payload = _load_json("bfe92735")
        payload["headline"] = value
        return payload

    def _run_new_and_old(self, payload: dict):
        with _scratch({E26: _blob("bfe92735")}, {E26: _dumps(payload)}) as (
            root,
            _base,
        ):
            new = _automerge(root)
            with tempfile.TemporaryDirectory(prefix="pr1-gate-") as tmp:
                old = _automerge(root, src=_pr1_gate_pkg(Path(tmp)))
        return new, old

    def test_t1_headline_int(self):
        new, old = self._run_new_and_old(self._only_headline(123))
        self.assertEqual(old.returncode, 0, old.stderr)
        self.assertEqual(old.stderr, "")
        self.assertEqual(new.returncode, 1, new.stderr)
        self.assertIn(IDENTITY_LINE, new.stderr)
        self.assertIn(f"{E26}: unparseable", new.stderr)

    def test_t1_headline_list(self):
        new, old = self._run_new_and_old(self._only_headline(["x"]))
        self.assertEqual(old.returncode, 0, old.stderr)
        self.assertEqual(old.stderr, "")
        self.assertEqual(new.returncode, 1, new.stderr)
        self.assertIn(IDENTITY_LINE, new.stderr)
        self.assertIn(f"{E26}: unparseable", new.stderr)

    def test_t1_headline_object(self):
        new, old = self._run_new_and_old(self._only_headline({"t": "x"}))
        self.assertEqual(old.returncode, 0, old.stderr)
        self.assertEqual(old.stderr, "")
        self.assertEqual(new.returncode, 1, new.stderr)
        self.assertIn(IDENTITY_LINE, new.stderr)
        self.assertIn(f"{E26}: unparseable", new.stderr)


if __name__ == "__main__":
    unittest.main()
