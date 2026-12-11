#!/usr/bin/env python3
"""Apply FROZEN-AM2 behavioral mutants one at a time to a copy of review_gate.py."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.tests.test_review_gate_automerge_hold import (  # noqa: E402
    E25,
    E26,
    E470,
    FLAG_LINE,
    IDENTITY_LINE,
    NARR,
    PROTECTED_LINE,
    REPAIR,
    SHA_424_BASE,
    SHA_424_HEAD,
    SHA_425_BASE,
    SHA_425_HEAD,
    SHA_470_BASE,
    SHA_470_HEAD,
    FIX,
    _automerge,
    _blob,
    _cli_on_commits,
    _dumps,
    _heavy_nonprotected,
    _load_json,
    _preview_payload,
    _repair_payload,
    _scratch,
)

REPO = Path(__file__).resolve().parents[2]
SRC = (REPO / "tools/chiefs_narrative/review_gate.py").read_text(encoding="utf-8")


def _pkg(mutated: str, tmp: Path) -> Path:
    dest = tmp / "tools" / "chiefs_narrative"
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO / "tools/chiefs_narrative/__init__.py", dest / "__init__.py")
    shutil.copy2(REPO / "tools/chiefs_narrative/config.py", dest / "config.py")
    (dest / "review_gate.py").write_text(mutated, encoding="utf-8")
    return tmp


def _cli(mutated: str, builder):
    with tempfile.TemporaryDirectory(prefix="pr2-mut-") as tmp:
        src = _pkg(mutated, Path(tmp) / "pkg")
        return builder(src)


def _scratch_cli(mutated, base_files, head_files):
    def builder(src: Path):
        with _scratch(base_files, head_files) as (root, _base):
            return _automerge(root, src=src)

    return _cli(mutated, builder)


def _commits(mutated, base, head):
    def builder(src: Path):
        from tools.tests.test_review_gate_automerge_hold import _run_cli, _worktree

        with _worktree(head) as root:
            return _run_cli(
                ["--automerge", "--base", base, "--root", str(root)],
                cwd=root,
                src=src,
            )

    return _cli(mutated, builder)


def replace_once(src: str, old: str, new: str, label: str) -> str:
    if old not in src:
        raise SystemExit(f"{label}: needle not found")
    if src.count(old) != 1:
        raise SystemExit(f"{label}: needle count={src.count(old)}")
    return src.replace(old, new)


MUTANTS: dict[str, str] = {}

MUTANTS["M-DEL"] = replace_once(
    SRC,
    "        names = _automerge_flag_details(payload)\n        if names:\n            flags.append((label, \"+\".join(names)))",
    "        names = []\n        if names:\n            flags.append((label, \"+\".join(names)))",
    "M-DEL",
)
MUTANTS["M-INV"] = replace_once(
    SRC,
    "        if value is True or value is not False:\n            found.append(key)",
    "        if value is False:\n            found.append(key)",
    "M-INV",
)
MUTANTS["M-HLT-ONLY"] = replace_once(
    SRC,
    '_AUTOMERGE_HOLD_FLAGS = ("headlineOrLedeTouched", "holdAutomerge")',
    '_AUTOMERGE_HOLD_FLAGS = ("headlineOrLedeTouched",)',
    "M-HLT-ONLY",
)
MUTANTS["M-HOLD-ONLY"] = replace_once(
    SRC,
    '_AUTOMERGE_HOLD_FLAGS = ("headlineOrLedeTouched", "holdAutomerge")',
    '_AUTOMERGE_HOLD_FLAGS = ("holdAutomerge",)',
    "M-HOLD-ONLY",
)
MUTANTS["M-EDITION-ONLY"] = replace_once(
    SRC,
    "    return _automerge_edition_rel(rel) or rel == _AUTOMERGE_REPAIR_REL",
    "    return _automerge_edition_rel(rel)",
    "M-EDITION-ONLY",
)
MUTANTS["M-REPAIR-ONLY"] = replace_once(
    SRC,
    "    return _automerge_edition_rel(rel) or rel == _AUTOMERGE_REPAIR_REL",
    "    return rel == _AUTOMERGE_REPAIR_REL",
    "M-REPAIR-ONLY",
)
MUTANTS["M-PARSE-PASS"] = replace_once(
    SRC,
    '            reason = "nonobject" if status == "nonobject" else "unparseable"\n            identity.append((label, reason))\n            continue',
    "            continue",
    "M-PARSE-PASS",
)
MUTANTS["M-MISSING-PASS"] = replace_once(
    SRC,
    '            identity.append((src, "deleted"))\n            continue',
    "            continue",
    "M-MISSING-PASS",
)
MUTANTS["M-TRUTHY"] = replace_once(
    SRC,
    "        if value is True or value is not False:\n            found.append(key)",
    "        if value is True:\n            found.append(key)",
    "M-TRUTHY",
)
MUTANTS["M-UNCHANGED"] = replace_once(
    SRC,
    "    watched = [\n"
    "        item\n"
    "        for item in records\n"
    "        if _automerge_hold_rel(item[1]) or _automerge_hold_rel(item[2])\n"
    "    ]\n",
    "    watched = [\n"
    "        item\n"
    "        for item in records\n"
    "        if _automerge_hold_rel(item[1]) or _automerge_hold_rel(item[2])\n"
    "    ]\n"
    "    if _AUTOMERGE_REPAIR_REL not in [x[2] for x in watched] and "
    "_AUTOMERGE_REPAIR_REL not in [x[1] for x in watched]:\n"
    "        watched.append((\"M\", _AUTOMERGE_REPAIR_REL, _AUTOMERGE_REPAIR_REL))\n",
    "M-UNCHANGED",
)
MUTANTS["M-MISSING-TRUE"] = replace_once(
    SRC,
    "        if key not in payload:\n            continue\n        value = payload[key]\n        if value is True or value is not False:\n            found.append(key)",
    "        value = payload.get(key, True)\n        if value is True or value is not False:\n            found.append(key)",
    "M-MISSING-TRUE",
)
MUTANTS["MC-DEL"] = replace_once(
    SRC,
    "        if diff:\n            protected.append((label, \"+\".join(diff)))",
    "        if False and diff:\n            protected.append((label, \"+\".join(diff)))",
    "MC-DEL",
)
MUTANTS["MC-HEAD-ONLY"] = replace_once(
    SRC,
    '_PROTECTED_FIELD_ORDER = ("headline", "lede", "lastGameReview.lede")',
    '_PROTECTED_FIELD_ORDER = ("headline",)',
    "MC-HEAD-ONLY",
)
MUTANTS["MC-DEK-ONLY"] = replace_once(
    SRC,
    '_PROTECTED_FIELD_ORDER = ("headline", "lede", "lastGameReview.lede")',
    '_PROTECTED_FIELD_ORDER = ("lede",)',
    "MC-DEK-ONLY",
)
MUTANTS["MC-SKIP-LGR"] = replace_once(
    SRC,
    '_PROTECTED_FIELD_ORDER = ("headline", "lede", "lastGameReview.lede")',
    '_PROTECTED_FIELD_ORDER = ("headline", "lede")',
    "MC-SKIP-LGR",
)
MUTANTS["MC-NOBASE-PASS"] = replace_once(
    SRC,
    '        if base_status == "absent":\n            identity.append((label, "base-unreadable"))\n            continue',
    '        if base_status == "absent":\n            continue',
    "MC-NOBASE-PASS",
)
MUTANTS["MC-NORM"] = replace_once(
    SRC,
    "        diff = [\n            field\n            for field in _PROTECTED_FIELD_ORDER\n            if base_regions[field] != head_regions[field]\n        ]",
    "        import re as _re_norm\n"
    "        def _n(t):\n"
    "            return _re_norm.sub(r'\\s+', ' ', (t or '').strip()).casefold()\n"
    "        diff = [\n            field\n            for field in _PROTECTED_FIELD_ORDER\n            if _n(base_regions[field]) != _n(head_regions[field])\n        ]",
    "MC-NORM",
)
MUTANTS["MC-DEL-PASS"] = MUTANTS["M-MISSING-PASS"]
MUTANTS["MC-PARSE-PASS"] = MUTANTS["M-PARSE-PASS"]
MUTANTS["MC-ADDED-HOLD"] = replace_once(
    SRC,
    "            if dst != \"data/narrative.json\" and head_narr_slug != head_slug:\n                identity.append((label, \"slug-mismatch\"))\n            continue",
    "            identity.append((label, \"added-slug-exists-on-base\"))\n            continue",
    "MC-ADDED-HOLD",
)
MUTANTS["MC-SLUG-IGNORE"] = replace_once(
    SRC,
    "        if base_slug != head_slug:\n            if dst == \"data/narrative.json\":\n                if head_slug in base_index and any(\n                    other != \"data/narrative.json\" for other in base_index[head_slug]\n                ):\n                    identity.append((label, \"reused-slug\"))\n                continue\n            identity.append((label, \"slug-changed-same-path\"))\n            continue",
    "        if False and base_slug != head_slug:\n            continue",
    "MC-SLUG-IGNORE",
)
MUTANTS["MK-RENAME-NEW"] = replace_once(
    SRC,
    "    for kind, src, dst in watched:\n        label = dst\n        if kind == \"D\":",
    "    for kind, src, dst in watched:\n        label = dst\n        if kind in {\"R\", \"C\"}:\n            kind = \"A\"\n        if kind == \"D\":",
    "MK-RENAME-NEW",
)
MUTANTS["MK-DELADD-NEW"] = replace_once(
    SRC,
    "            if dst in paired_added:\n                src = paired_added[dst]",
    "            if False and dst in paired_added:\n                src = paired_added[dst]",
    "MK-DELADD-NEW",
)
MUTANTS["MK-DELADD-HOLD"] = replace_once(
    SRC,
    "                compare_pair(base_payload, payload, label)\n                continue\n            if dst != \"data/narrative.json\" and head_slug in base_index:",
    "                identity.append((label, \"deleted\"))\n                continue\n            if dst != \"data/narrative.json\" and head_slug in base_index:",
    "MK-DELADD-HOLD",
)
MUTANTS["MK-DUP-SLUG-PASS"] = replace_once(
    SRC,
    "            if dst != \"data/narrative.json\" and head_slug in base_index:\n                identity.append((label, \"added-slug-exists-on-base\"))\n                continue",
    "            if False and dst != \"data/narrative.json\" and head_slug in base_index:\n                identity.append((label, \"added-slug-exists-on-base\"))\n                continue",
    "MK-DUP-SLUG-PASS",
)
MUTANTS["MK-MISMATCH-PASS"] = replace_once(
    SRC,
    "            if dst != \"data/narrative.json\" and head_narr_slug != head_slug:\n                identity.append((label, \"slug-mismatch\"))",
    "            if False and dst != \"data/narrative.json\" and head_narr_slug != head_slug:\n                identity.append((label, \"slug-mismatch\"))",
    "MK-MISMATCH-PASS",
)
MUTANTS["MK-REUSE-PASS"] = replace_once(
    SRC,
    '                    identity.append((label, "reused-slug"))',
    "                    pass",
    "MK-REUSE-PASS",
)
MUTANTS["MK-PARA1"] = replace_once(
    SRC,
    "    render_lede_whole = next((text for text in ordered if text), \"\")\n    return (stored, render_lede_whole, review)",
    "    render_lede_whole = next((text for text in ordered if text), \"\")\n"
    "    render_lede_whole = render_lede_whole.split(\"\\n\\n\", 1)[0].strip()\n"
    "    review = review.split(\"\\n\\n\", 1)[0].strip()\n"
    "    return (stored, render_lede_whole, review)",
    "MK-PARA1",
)
MUTANTS["MK-HEADSTRIP"] = replace_once(
    SRC,
    "    elif isinstance(headline, str):\n        stored = headline",
    "    elif isinstance(headline, str):\n        stored = headline.strip()",
    "MK-HEADSTRIP",
)
MUTANTS["MX-SPLIT"] = MUTANTS["MK-PARA1"]
MUTANTS["MX-STRIP"] = replace_once(
    SRC,
    "    if isinstance(value, str):\n        return value.strip()\n    if isinstance(value, dict):\n        return str(value.get(\"lede\") or \"\").strip()",
    "    import re as _re_ws\n    if isinstance(value, str):\n        return _re_ws.sub(r'\\s+', ' ', value).strip()\n    if isinstance(value, dict):\n        return _re_ws.sub(r'\\s+', ' ', str(value.get(\"lede\") or \"\")).strip()",
    "MX-STRIP",
)
MUTANTS["MX-KEY"] = replace_once(
    SRC,
    '        return str(value.get("lede") or "").strip()',
    '        return str(value.get("body") or "").strip()',
    "MX-KEY",
)
MUTANTS["PIN-BL1"] = replace_once(
    SRC,
    '        return str(value.get("lede") or "").strip()',
    '        return str(value.get("body") or value.get("lede") or "").strip()',
    "PIN-BL1",
)
MUTANTS["M-B1-DROP-PARSE"] = replace_once(
    SRC,
    "        if rel == \"data/narrative.json\" or _editions_json_path(rel):\n"
    "            payload = load_payload(tree / rel)\n"
    "            if payload_is_review(payload):\n"
    "                return True\n",
    "        if rel == \"data/narrative.json\" or _editions_json_path(rel):\n"
    "            try:\n"
    "                payload = load_payload(tree / rel)\n"
    "            except GateError:\n"
    "                return True\n"
    "            if payload_is_review(payload):\n"
    "                return True\n",
    "M-B1-DROP-PARSE",
)
MUTANTS["M-B1-DROP-PRINT"] = replace_once(
    SRC,
    "                if parse_error is not None:\n"
    "                    print(\n"
    "                        f\"review gate failed closed: {parse_error}\",\n"
    "                        file=sys.stderr,\n"
    "                    )\n",
    "",
    "M-B1-DROP-PRINT",
)
MUTANTS["MC-REGIONS-PASS"] = replace_once(
    SRC,
    "        if base_regions is None or head_regions is None:\n"
    "            identity.append((label, \"unparseable\"))\n"
    "            return\n",
    "        if base_regions is None or head_regions is None:\n"
    "            return\n",
    "MC-REGIONS-PASS",
)
PARSE_LINE = "review gate failed closed: cannot parse"
REVIEW_EDITION_REL = "data/narrative_editions/2026-11-27-0949.json"
REVIEW_EDITION_SHA = "7e2d0a993537386e322f31fe7e0bad3a8a8d2de5"


def _truncated_review_blob() -> tuple[bytes, bytes]:
    """HEAD_428 Review edition with only the closing brace removed."""
    intact = subprocess.check_output(
        ["git", "show", f"{REVIEW_EDITION_SHA}:{REVIEW_EDITION_REL}"],
        cwd=REPO,
    )
    stripped = intact.decode("utf-8").rstrip()
    if not stripped.endswith("}"):
        raise SystemExit("review edition blob does not end with }")
    broken = (stripped[:-1] + "\n").encode("utf-8")
    return intact, broken


def _parse_line_survived(proc) -> bool:
    """True when the PR1 parse line remains, or the mutant crashed.

    Crash kills do not count: a traceback / unexpected exit is survived.
    """
    text = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode not in (0, 1) or "Traceback (most recent call last)" in text:
        return True
    return PARSE_LINE in proc.stderr


def expect_flag_h1(proc, mutant):
    return proc.returncode == 1 and FLAG_LINE in proc.stderr and REPAIR in proc.stderr


def killed_if(pred_false_on_mutant) -> bool:
    return pred_false_on_mutant


def run() -> int:
    rows = []

    def rec(mid, diff, killer, assertion, good_still_passes):
        # survived == the killing assertion still holds on the mutant.
        rows.append((mid, diff, killer, assertion, good_still_passes))

    # M-DEL killed by H1
    proc = _scratch_cli(
        MUTANTS["M-DEL"],
        {NARR: _blob("f59d1286"), REPAIR: (FIX / "repair-470.json").read_bytes()},
        {
            NARR: _blob("67de4650"),
            E470: _blob("67de4650"),
            REPAIR: (FIX / "repair-463.json").read_bytes(),
        },
    )
    rec(
        "M-DEL",
        "drop flag hold (empty names)",
        "H1",
        "exit 1 and flag line names repair",
        proc.returncode == 1 and FLAG_LINE in proc.stderr and REPAIR in proc.stderr,
    )

    proc = _commits(MUTANTS["M-INV"], SHA_470_BASE, SHA_470_HEAD)
    rec("M-INV", "hold when flag is false", "H9", "no PR2 flag line", FLAG_LINE not in proc.stderr)

    proc = _scratch_cli(
        MUTANTS["M-HLT-ONLY"],
        {REPAIR: _dumps(_repair_payload()), E26: _blob("bfe92735")},
        {
            REPAIR: _dumps(_repair_payload(hlt=False, hold=True)),
            E26: _blob("bfe92735"),
        },
    )
    rec(
        "M-HLT-ONLY",
        "check only headlineOrLedeTouched",
        "H2",
        "flag line names holdAutomerge",
        FLAG_LINE in proc.stderr and "holdAutomerge" in proc.stderr,
    )

    proc = _scratch_cli(
        MUTANTS["M-HOLD-ONLY"],
        {E26: _blob("bfe92735")},
        {E26: _dumps({**_load_json("bfe92735"), "headlineOrLedeTouched": True})},
    )
    rec(
        "M-HOLD-ONLY",
        "check only holdAutomerge",
        "H3b",
        "flag line names headlineOrLedeTouched",
        FLAG_LINE in proc.stderr,
    )

    proc = _scratch_cli(
        MUTANTS["M-EDITION-ONLY"],
        {NARR: _blob("f59d1286"), REPAIR: (FIX / "repair-470.json").read_bytes()},
        {
            NARR: _blob("67de4650"),
            E470: _blob("67de4650"),
            REPAIR: (FIX / "repair-463.json").read_bytes(),
        },
    )
    rec(
        "M-EDITION-ONLY",
        "skip repair",
        "H1",
        "flag line names repair",
        FLAG_LINE in proc.stderr and REPAIR in proc.stderr,
    )

    proc = _scratch_cli(
        MUTANTS["M-REPAIR-ONLY"],
        {E26: _blob("bfe92735")},
        {E26: _dumps({**_load_json("bfe92735"), "holdAutomerge": True})},
    )
    rec(
        "M-REPAIR-ONLY",
        "skip edition files",
        "H3",
        "flag hold on edition",
        FLAG_LINE in proc.stderr,
    )

    proc = _scratch_cli(
        MUTANTS["M-PARSE-PASS"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {E25: b"[]\n", NARR: _dumps(_preview_payload())},
    )
    rec(
        "M-PARSE-PASS",
        "non-object / parse error passes",
        "N-A6/H5",
        "identity nonobject",
        IDENTITY_LINE in proc.stderr,
    )

    proc = _scratch_cli(
        MUTANTS["M-MISSING-PASS"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {NARR: _dumps(_preview_payload())},
    )
    rec(
        "M-MISSING-PASS",
        "deleted changed file passes",
        "R10",
        "identity deleted",
        "deleted" in proc.stderr,
    )

    proc = _scratch_cli(
        MUTANTS["M-TRUTHY"],
        {REPAIR: _dumps(_repair_payload()), E26: _blob("bfe92735")},
        {REPAIR: _dumps({"holdAutomerge": "false"}), E26: _blob("bfe92735")},
    )
    rec(
        "M-TRUTHY",
        'Python truthiness so string "false" passes',
        "H5 non-bool false",
        "non-bool hold",
        FLAG_LINE in proc.stderr,
    )

    proc = _commits(MUTANTS["M-UNCHANGED"], SHA_425_BASE, SHA_425_HEAD)
    rec(
        "M-UNCHANGED",
        "inspect unchanged repair",
        "H8",
        "exit 0 no flag line",
        proc.returncode == 0 and FLAG_LINE not in proc.stderr,
    )

    proc = _commits(MUTANTS["M-MISSING-TRUE"], SHA_425_BASE, SHA_425_HEAD)
    rec(
        "M-MISSING-TRUE",
        "missing flag counted as true",
        "R2/H8",
        "exit 0",
        proc.returncode == 0,
    )

    proc = _commits(MUTANTS["MC-DEL"], SHA_424_BASE, SHA_424_HEAD)
    rec(
        "MC-DEL",
        "comparison deleted",
        "R1",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )
    proc = _commits(MUTANTS["MC-HEAD-ONLY"], SHA_424_BASE, SHA_424_HEAD)
    rec(
        "MC-HEAD-ONLY",
        "compare only headline",
        "R1",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )
    proc = _commits(MUTANTS["MC-DEK-ONLY"], SHA_424_BASE, SHA_424_HEAD)
    rec(
        "MC-DEK-ONLY",
        "compare only render lede",
        "R1",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )
    proc = _commits(MUTANTS["MC-SKIP-LGR"], SHA_424_BASE, SHA_424_HEAD)
    rec(
        "MC-SKIP-LGR",
        "skip lastGameReview.lede",
        "R1",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )

    payload_r9_head = _blob("de42d838")
    with tempfile.TemporaryDirectory(prefix="pr2-r9-") as tmp:
        src = _pkg(MUTANTS["MC-NOBASE-PASS"], Path(tmp) / "pkg")
        with _scratch(
            {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
            {E25: payload_r9_head, NARR: _dumps(_preview_payload())},
        ) as (root, _base):
            sha = __import__("subprocess").check_output(
                ["git", "rev-parse", f"HEAD~1:{E25}"], cwd=root, text=True
            ).strip()
            obj = root / ".git" / "objects" / sha[:2] / sha[2:]
            obj.unlink()
            proc = _automerge(root, src=src)
    rec(
        "MC-NOBASE-PASS",
        "missing base for modified file passes",
        "R9",
        "base-unreadable",
        "base-unreadable" in proc.stderr,
    )

    payload = _load_json("73d24421")
    payload["lastGameReview"]["lede"] = payload["lastGameReview"]["lede"].replace(
        " ", "  ", 1
    )
    proc = _scratch_cli(
        MUTANTS["MC-NORM"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
    )
    rec(
        "MC-NORM",
        "normalize whitespace/case/Unicode before compare",
        "W-1/R6",
        "protected hold",
        PROTECTED_LINE in proc.stderr,
    )

    proc = _scratch_cli(
        MUTANTS["MC-DEL-PASS"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {NARR: _dumps(_preview_payload())},
    )
    rec(
        "MC-DEL-PASS",
        "deleted edition passes",
        "R10",
        "identity deleted",
        "deleted" in proc.stderr,
    )

    proc = _scratch_cli(
        MUTANTS["MC-PARSE-PASS"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {E25: b'{"slug": ', NARR: _dumps(_preview_payload())},
    )
    rec(
        "MC-PARSE-PASS",
        "unparsable side passes",
        "R11/N-A4",
        "identity unparseable",
        "unparseable" in proc.stderr,
    )

    proc = _commits(MUTANTS["MC-ADDED-HOLD"], SHA_470_BASE, SHA_470_HEAD)
    rec(
        "MC-ADDED-HOLD",
        "added new-edition file always held",
        "R7",
        "no PR2 line",
        IDENTITY_LINE not in proc.stderr and PROTECTED_LINE not in proc.stderr,
    )

    live = _load_json("bfe92735")
    live["slug"] = "2026-11-25-0947"
    proc = _scratch_cli(
        MUTANTS["MC-SLUG-IGNORE"],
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
    )
    rec(
        "MC-SLUG-IGNORE",
        "slug change ignored",
        "N-A3",
        "reused-slug",
        "reused-slug" in proc.stderr,
    )

    dest = "data/narrative_editions/2026-11-25-0947-b.json"
    payload = _load_json("73d24421")
    payload["lastGameReview"]["lede"] += " Hand edit."
    proc = _scratch_cli(
        MUTANTS["MK-RENAME-NEW"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {dest: _dumps(payload), NARR: _dumps(_preview_payload())},
    )
    rec(
        "MK-RENAME-NEW",
        "treat git rename destination as added (N-A)",
        "N-R2",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )

    payload = _heavy_nonprotected(_load_json("73d24421"))
    payload["lastGameReview"]["lede"] += " Hand edit."
    heavy = json.dumps(payload, ensure_ascii=False, indent=1).encode() + b"\n"
    proc = _scratch_cli(
        MUTANTS["MK-DELADD-NEW"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {
            "data/narrative_editions/zz-copy.json": heavy,
            NARR: _dumps(_preview_payload()),
        },
    )
    rec(
        "MK-DELADD-NEW",
        "treat delete+add as added + ignore the deletion",
        "N-D2",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )

    payload = _heavy_nonprotected(_load_json("73d24421"))
    heavy = json.dumps(payload, ensure_ascii=False, indent=1).encode() + b"\n"
    proc = _scratch_cli(
        MUTANTS["MK-DELADD-HOLD"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {
            "data/narrative_editions/zz-copy.json": heavy,
            NARR: _dumps(_preview_payload()),
        },
    )
    rec(
        "MK-DELADD-HOLD",
        "hold every delete+add even when protected text is identical",
        "N-D1",
        "exit 0",
        proc.returncode == 0,
    )

    proc = _scratch_cli(
        MUTANTS["MK-DUP-SLUG-PASS"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {
            E25: _blob("73d24421"),
            NARR: _dumps(_preview_payload()),
            "data/narrative_editions/dup-1125.json": _blob("73d24421"),
        },
    )
    rec(
        "MK-DUP-SLUG-PASS",
        "added slug already on base passes",
        "N-A1",
        "added-slug-exists-on-base",
        "added-slug-exists-on-base" in proc.stderr,
    )

    payload = _load_json("67de4650")
    payload["slug"] = "2026-12-10-0952"
    proc = _scratch_cli(
        MUTANTS["MK-MISMATCH-PASS"],
        {NARR: _blob("f59d1286")},
        {NARR: _blob("67de4650"), E470: _dumps(payload)},
    )
    rec(
        "MK-MISMATCH-PASS",
        "added slug != narrative.json slug passes",
        "N-A2",
        "slug-mismatch",
        "slug-mismatch" in proc.stderr,
    )

    live = _load_json("bfe92735")
    live["slug"] = "2026-11-25-0947"
    proc = _scratch_cli(
        MUTANTS["MK-REUSE-PASS"],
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
    )
    rec(
        "MK-REUSE-PASS",
        "narrative.json reused slug passes",
        "N-A3",
        "reused-slug",
        "reused-slug" in proc.stderr,
    )

    payload = _load_json("73d24421")
    payload["lastGameReview"]["lede"] += "\n\nParagraph two added."
    proc = _scratch_cli(
        MUTANTS["MK-PARA1"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
    )
    rec(
        "MK-PARA1",
        "compare first paragraph only (split on \\n\\n)",
        "P2-1",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )

    payload = _load_json("73d24421")
    payload["headline"] = " " + payload["headline"]
    proc = _scratch_cli(
        MUTANTS["MK-HEADSTRIP"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
    )
    rec(
        "MK-HEADSTRIP",
        "strip headline",
        "W-3",
        "protected headline",
        PROTECTED_LINE in proc.stderr and "headline" in proc.stderr,
    )

    payload = _load_json("73d24421")
    payload["lastGameReview"]["lede"] += "\n\nParagraph two added."
    proc = _scratch_cli(
        MUTANTS["MX-SPLIT"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
    )
    rec(
        "MX-SPLIT",
        "copy adds the \\n\\n split",
        "P2-1/pin X",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )

    payload = _load_json("73d24421")
    payload["lastGameReview"]["lede"] = payload["lastGameReview"]["lede"].replace(
        " ", "  ", 1
    )
    proc = _scratch_cli(
        MUTANTS["MX-STRIP"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {E25: _dumps(payload), NARR: _dumps(_preview_payload())},
    )
    rec(
        "MX-STRIP",
        "copy collapses whitespace",
        "W-1",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )

    proc = _commits(MUTANTS["MX-KEY"], SHA_424_BASE, SHA_424_HEAD)
    rec(
        "MX-KEY",
        'copy uses .body instead of .lede',
        "R1/pin X",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )

    base = _load_json("73d24421")
    base["lastGameReview"]["body"] = "UNCHANGED BODY TEXT THAT IS NOT THE LEDE"
    head = json.loads(json.dumps(base))
    head["lastGameReview"]["lede"] = base["lastGameReview"]["lede"] + " edited."
    proc = _scratch_cli(
        MUTANTS["PIN-BL1"],
        {E25: _dumps(base), NARR: _dumps(_preview_payload())},
        {E25: _dumps(head), NARR: _dumps(_preview_payload())},
    )
    rec(
        "PIN-BL1",
        'copy uses get("body") or get("lede")',
        "PIN-BL1-CLI",
        "protected lastGameReview.lede",
        PROTECTED_LINE in proc.stderr,
    )

    # MX-TEXTPIN is an audit of the pin test, not a gate mutant.
    pin_src = (REPO / "tools/tests/test_review_gate_automerge_hold.py").read_text(
        encoding="utf-8"
    )
    textpin = (
        "automerge_protected_text(payload)" in pin_src
        and "ref_extractor.extract" in pin_src
        and "_facts_whole" in pin_src
        and "assertIn" in pin_src
        and "def automerge_protected_text" not in pin_src
    )
    rec(
        "MX-TEXTPIN",
        "pin implemented as a source/text assertion",
        "audit of PinExtractor125",
        "pin executes copy vs facts vs ref_extractor",
        not textpin,
    )

    proc = _scratch_cli(
        MUTANTS["M-B1-DROP-PARSE"],
        {E25: _blob("73d24421"), NARR: _dumps(_preview_payload())},
        {E25: b"{bad", NARR: _dumps(_preview_payload())},
    )
    rec(
        "M-B1-EDITION",
        "drop PR1 cannot-parse line (modified edition)",
        "AM19",
        "PR1 cannot-parse prefix",
        PARSE_LINE in proc.stderr,
    )
    proc = _scratch_cli(
        MUTANTS["M-B1-DROP-PARSE"],
        {NARR: _dumps(_preview_payload())},
        {NARR: b"{bad"},
    )
    rec(
        "M-B1-NARR",
        "drop PR1 cannot-parse line (narrative.json)",
        "AM19b",
        "PR1 cannot-parse prefix",
        PARSE_LINE in proc.stderr,
    )
    intact, broken = _truncated_review_blob()
    proc = _scratch_cli(
        MUTANTS["M-B1-DROP-PARSE"],
        {REVIEW_EDITION_REL: intact},
        {REVIEW_EDITION_REL: broken},
    )
    rec(
        "M-B1-REVIEW",
        "restore try/except GateError swallow (Review-phase edition)",
        "AM19c",
        "PR1 cannot-parse prefix",
        _parse_line_survived(proc),
    )
    proc = _scratch_cli(
        MUTANTS["M-B1-DROP-PRINT"],
        {REVIEW_EDITION_REL: intact},
        {REVIEW_EDITION_REL: broken},
    )
    rec(
        "M-B1-DROP-PRINT",
        "delete PR1 cannot-parse print (Review-phase edition)",
        "AM19c",
        "PR1 cannot-parse prefix",
        _parse_line_survived(proc),
    )

    payload = _load_json("bfe92735")
    payload["headline"] = 123
    proc = _scratch_cli(
        MUTANTS["MC-REGIONS-PASS"],
        {E26: _blob("bfe92735")},
        {E26: _dumps(payload)},
    )
    rec(
        "MC-REGIONS-PASS-int",
        "non-string headline stops holding",
        "T1-int",
        "identity unparseable",
        IDENTITY_LINE in proc.stderr and "unparseable" in proc.stderr,
    )
    payload = _load_json("bfe92735")
    payload["headline"] = ["x"]
    proc = _scratch_cli(
        MUTANTS["MC-REGIONS-PASS"],
        {E26: _blob("bfe92735")},
        {E26: _dumps(payload)},
    )
    rec(
        "MC-REGIONS-PASS-list",
        "non-string headline stops holding",
        "T1-list",
        "identity unparseable",
        IDENTITY_LINE in proc.stderr and "unparseable" in proc.stderr,
    )
    payload = _load_json("bfe92735")
    payload["headline"] = {"t": "x"}
    proc = _scratch_cli(
        MUTANTS["MC-REGIONS-PASS"],
        {E26: _blob("bfe92735")},
        {E26: _dumps(payload)},
    )
    rec(
        "MC-REGIONS-PASS-object",
        "non-string headline stops holding",
        "T1-object",
        "identity unparseable",
        IDENTITY_LINE in proc.stderr and "unparseable" in proc.stderr,
    )

    survivors = [row for row in rows if row[4]]
    print("MUTANT_KILL_TABLE")
    for mid, diff, killer, assertion, survived in rows:
        status = "SURVIVED" if survived else "KILLED"
        print(f"{status}\t{mid}\t{diff}\t{killer}\t{assertion}")
    print(f"SUMMARY killed={sum(1 for r in rows if not r[4])}/{len(rows)} survivors={[r[0] for r in survivors]}")
    if "--receipts" in sys.argv:
        print_kill_receipts()
    return 1 if survivors else 0


def print_kill_receipts() -> None:
    """Swap review_gate.py for each required mutant and paste unittest FAIL output."""
    pairs = [
        (
            "M-B1-DROP-PRINT",
            [
                "tools.tests.test_review_gate_automerge_refusal.ReviewGateAutomergeRefusal.test_am19c_malformed_review_edition_failclosed",
            ],
        ),
        (
            "M-B1-DROP-PARSE",
            [
                "tools.tests.test_review_gate_automerge_refusal.ReviewGateAutomergeRefusal.test_am19c_malformed_review_edition_failclosed",
            ],
        ),
        (
            "MC-REGIONS-PASS",
            [
                "tools.tests.test_review_gate_automerge_hold.RowsT1HeadlineType.test_t1_headline_int",
                "tools.tests.test_review_gate_automerge_hold.RowsT1HeadlineType.test_t1_headline_list",
                "tools.tests.test_review_gate_automerge_hold.RowsT1HeadlineType.test_t1_headline_object",
            ],
        ),
    ]
    gate = REPO / "tools/chiefs_narrative/review_gate.py"
    orig = gate.read_text(encoding="utf-8")
    print("KILL_RECEIPTS")
    try:
        for mid, tests in pairs:
            gate.write_text(MUTANTS[mid], encoding="utf-8")
            for test_id in tests:
                env = dict(os.environ)
                env["PYTHONPATH"] = str(REPO)
                proc = subprocess.run(
                    [sys.executable, "-P", "-m", "unittest", test_id, "-v"],
                    cwd=str(REPO),
                    capture_output=True,
                    text=True,
                    env=env,
                )
                print(f"----- {mid} vs {test_id} exit={proc.returncode} -----")
                print(proc.stderr)
                if proc.stdout.strip():
                    print(proc.stdout)
    finally:
        gate.write_text(orig, encoding="utf-8")


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except Exception:
        traceback.print_exc()
        raise SystemExit(2)
