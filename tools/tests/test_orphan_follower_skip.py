"""A1–A22 orphan-follower skip for check_repair_orphans (#496 defect A).

Frozen ids are verbatim from KAREN-FROZEN-496.md. Isolating fixtures
assert on the returned issue list.
"""
from __future__ import annotations

import copy
import hashlib
import inspect
import io
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from tools.chiefs_narrative import (
    facts,
    generate,
    hero_media,
    locker_room,
    press_conferences,
    x_embeds,
)
from tools.tests import test_narrative as _tn

FIXTURES = Path(__file__).resolve().parent / "fixtures"
# Provenance (not loaded via git): c21ad7d153f0b0d77bfb7b5e1d17f91c7acaa720
# and develop 497b7b53cfce27ea2620d48afecd70c9970a8a55.
LEAK = (
    "Do not attach this call to Battle's interception or Cook's interception."
)
LEAK_SNIPPET = "Do not attach this call to Battle"
DROP_ISSUE = f"echoed writer instruction ('{LEAK_SNIPPET}')"
ANTE = "Mahomes threw the pick."
FRAG = "drop replace"
OPENER = "It remains the film."
OK = "The simulated pressure is the third-down answer on Monday night."
FOUR = "drop replace fragment here"
FIVE = "drop replace fragment here now"
# Committed copies of the A19 editions. Frozen list allows extracted
# fixtures; c21ad7d1 is not on this branch, so git-object lookup fails
# in CI. Filenames avoid the live-desk path needles.
A19_EDITIONS = (
    ("c21ad7d1_narrative", "orphan_follower_c21ad7d1.json"),
    ("develop_497b7b53_narrative", "orphan_follower_497b7b53.json"),
    ("edition_2026-10-20-1737", "orphan_follower_2026-10-20-1737.json"),
    ("edition_2026-10-25-2027", "orphan_follower_2026-10-25-2027.json"),
    ("edition_2026-09-08-1513", "orphan_follower_2026-09-08-1513.json"),
)

# Byte-identical pins of functions this PR must not touch (A19/A20).
_WALK_PROSE_SHA = "de874106f4a0188cd7ed094c340313efea40ee3be17b8230cabb9d409117d630"
_EDITION_TEXT_SHA = "0964fc83dd8493912c48872a9c2b35592198f63bb3d7b4f78a1b5d84a5591101"
_EDITION_FIELDS_SHA = "36102aa4b96b8ebbf43653134a8687e3392812a7750e9e2466c9edd3d31377fe"
_PROSE_TEXT_SHA = "195c0ebceefb5fcea0c3ce574842f7273a8d36e42e97d9df240b7705dfb29fc4"
# Updated for scorer-credit: check_review recap block now calls
# _check_unknown_scorer. Orphan-follower skip is still not in this
# function; the other A20 pins are unchanged.
_CHECK_REVIEW_SHA = "49c41482d81584f3e679422de174dfc518b801d7866fd9f8457e6e436db3f447"
_ORPHAN_ISSUE_SHA = "b1d7c52ba76115c2291284893dd31bb32e80eac8a9841db6fee80a9832c7ee7a"
_CORRECTION_SHA = "7337bff5729c9d7a99fb923c4aa070f763147d4b8d74acecae79026a0723edd3"

SKIP_PAIRS = (
    ("xsandos", "concept"),
    ("xsandos", "side"),
    ("xsandos", "diagram"),
    ("playmakers", "name"),
    ("playmakers", "role"),
    ("pressConferences", "url"),
    ("pressConferences", "speaker"),
    ("pressConferences", "videoId"),
    ("pressConferences", "channel"),
    ("pressConferences", "date"),
    ("pressConferences", "dateLabel"),
    ("nextGame", "id"),
    ("lockerRoom", "handle"),
    ("lockerRoom", "statusId"),
    ("lockerRoom", "url"),
    ("lockerRoom", "team"),
    ("injuries", "image"),
    ("injuries", "imageSource"),
    ("injuries", "source"),
    ("injuries", "status"),
    ("injuries", "player"),
    ("lastGameReview", "label"),
    ("lastGameReview", "result"),
    ("lastGameReview", "score"),
    ("runOfShow", "length"),
    ("matchups", "edge"),
    ("spotlight", "tag"),
)

def _fixture_json(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _source_sha(fn) -> str:
    return hashlib.sha256(inspect.getsource(fn).encode()).hexdigest()


def _remove_sentence(value, dropped: str):
    needle = dropped.strip()
    if isinstance(value, str):
        kept = [
            sent
            for sent in facts._split_sentences(value)
            if sent.strip() != needle
        ]
        if kept == facts._split_sentences(value):
            return value
        return " ".join(kept).strip()
    if isinstance(value, list):
        return [_remove_sentence(item, dropped) for item in value]
    if isinstance(value, dict):
        return {key: _remove_sentence(item, dropped) for key, item in value.items()}
    return value


def _orphans(before, dropped, *, corrections=None):
    after = _remove_sentence(before, dropped[0] if dropped else "")
    return facts.check_repair_orphans(
        after, dropped, before=before, corrections=corrections
    ), after


def _a1_before():
    head = _fixture_json("orphan_follower_c21ad7d1.json")
    before = copy.deepcopy(head)
    coaching = before["xsandos"][5]["coaching"].rstrip()
    before["xsandos"][5]["coaching"] = f"{coaching} {LEAK}".strip()
    return head, before


def _skip_fixture(parent: str, leaf: str, follower: str = FRAG) -> dict:
    """ANTE then (parent, leaf)=follower. Insertion order makes follower next."""
    if parent == "xsandos":
        return {
            "xsandos": [
                {
                    "title": "Called zone blitz on third down",
                    "coaching": ANTE,
                    leaf: follower,
                    "why": OK,
                }
            ]
        }
    if parent == "playmakers":
        row = {"name": "George Karlaftis", "role": "rush or drop"}
        row[leaf] = follower
        return {
            "xsandos": [
                {
                    "title": "Called zone blitz on third down",
                    "coaching": ANTE,
                    "playmakers": [row],
                    "why": OK,
                }
            ]
        }
    if parent == "pressConferences":
        row = {"title": ANTE, leaf: follower, "quote": OK}
        return {"pressConferences": [row]}
    if parent == "nextGame":
        return {"nextGame": {"note": ANTE, leaf: follower}}
    if parent == "lockerRoom":
        return {"lockerRoom": [{"quote": ANTE, leaf: follower}]}
    if parent == "injuries":
        return {"injuries": [{"note": ANTE, leaf: follower}]}
    if parent == "lastGameReview":
        return {"lastGameReview": {"lede": ANTE, leaf: follower}}
    if parent == "runOfShow":
        return {"runOfShow": [{"talkTrack": ANTE, leaf: follower}]}
    if parent == "matchups":
        return {"matchups": [{"note": ANTE, leaf: follower}]}
    if parent == "spotlight":
        return {"spotlight": [{"title": ANTE, leaf: follower}]}
    raise AssertionError(f"no fixture for {(parent, leaf)}")


def _load_a19_goldens():
    path = Path(__file__).resolve().parent / "fixtures" / "orphan_follower_a19_goldens.json"
    return json.loads(path.read_text(encoding="utf-8"))


class OrphanFollowerSkip(unittest.TestCase):
    """Frozen A cases for the check_repair_orphans follower lookup."""

    def test_a1_todays_real_xsandos5_drop_replace(self):
        """A1 today's real xsandos[5]: leaked line dropped as last coaching sentence → expected [] (base: fragment 'drop replace'). Via generate salvage call site :1422."""
        head, before = _a1_before()
        issues = facts.check_repair_orphans(head, [LEAK], before=before)
        self.assertEqual(issues, [])
        self.assertEqual(head["xsandos"][5]["labels"]["x"], FRAG)

    def test_a3_labels_z_and_te_as_follower(self):
        """A3 labels.z and labels.te as follower (drop the preceding label or empty x) → []."""
        head, before = _a1_before()
        before["xsandos"][5]["labels"]["x"] = ""
        issues = facts.check_repair_orphans(head, [LEAK], before=before)
        self.assertEqual(issues, [], issues)
        before["xsandos"][5]["labels"] = {"z": "quarter flat", "te": "hook"}
        issues = facts.check_repair_orphans(head, [LEAK], before=before)
        self.assertEqual(issues, [], issues)
        before["xsandos"][5]["labels"] = {"te": "hook"}
        issues = facts.check_repair_orphans(head, [LEAK], before=before)
        self.assertEqual(issues, [], issues)

    def test_a3_labels_qb_future_key_subtree(self):
        """A3/A8 pin: xsandos[].labels.qb is skipped by the labels subtree, not a leaf name."""
        before = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "labels": {"qb": FRAG, "x": "It was a drop."},
                    "why": OK,
                }
            ]
        }
        issues, _after = _orphans(before, [ANTE])
        self.assertEqual(issues, [], issues)

    def test_a4_each_other_in_set_leaf(self):
        """A4 each other in-set leaf: concept, side, diagram, playmakers name, playmakers role → [] each, one fixture per key."""
        for parent, leaf in (
            ("xsandos", "concept"),
            ("xsandos", "side"),
            ("xsandos", "diagram"),
            ("playmakers", "name"),
            ("playmakers", "role"),
        ):
            with self.subTest(parent=parent, leaf=leaf):
                issues, _after = _orphans(_skip_fixture(parent, leaf), [ANTE])
                self.assertEqual(issues, [], issues)

    def test_a5_pressconferences_and_marc_in_set_siblings(self):
        """A5 pressConferences url, speaker → [] each. Plus the undecided siblings from §1 that Marc puts in-set."""
        leaves = (
            ("pressConferences", "url"),
            ("pressConferences", "speaker"),
            ("pressConferences", "videoId"),
            ("pressConferences", "channel"),
            ("pressConferences", "date"),
            ("pressConferences", "dateLabel"),
            ("nextGame", "id"),
            ("lockerRoom", "handle"),
            ("lockerRoom", "statusId"),
            ("lockerRoom", "url"),
            ("lockerRoom", "team"),
            ("injuries", "image"),
            ("injuries", "imageSource"),
            ("injuries", "source"),
            ("injuries", "status"),
            ("injuries", "player"),
            ("lastGameReview", "label"),
            ("lastGameReview", "result"),
            ("lastGameReview", "score"),
            ("runOfShow", "length"),
            ("matchups", "edge"),
            ("spotlight", "tag"),
        )
        for parent, leaf in leaves:
            with self.subTest(parent=parent, leaf=leaf):
                issues, _after = _orphans(_skip_fixture(parent, leaf), [ANTE])
                self.assertEqual(issues, [], issues)

    def test_a6_list_of_dicts_and_nested_dict(self):
        """A6 follower inside a list of dicts (playmakers[]) and inside a nested dict (labels{}): both shapes."""
        playmakers, _ = _orphans(_skip_fixture("playmakers", "name"), [ANTE])
        self.assertEqual(playmakers, [], playmakers)
        labels = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "labels": {"x": FRAG, "z": "quarter flat"},
                    "why": OK,
                }
            ]
        }
        issues, _ = _orphans(labels, [ANTE])
        self.assertEqual(issues, [], issues)

    def test_a7_empty_or_whitespace_under_skipped_key(self):
        """A7 empty string / whitespace-only value under a skipped key: walk already skips it; next real follower decides. Assert no crash and correct follower."""
        before = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "concept": "   ",
                    "labels": {"x": "", "z": "  "},
                    "why": OK,
                }
            ]
        }
        issues, _ = _orphans(before, [ANTE])
        self.assertEqual(issues, [], issues)
        opener = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "concept": "",
                    "why": OPENER,
                }
            ]
        }
        issues, _ = _orphans(opener, [ANTE])
        self.assertTrue(
            any("orphan opener" in item and OPENER in item for item in issues),
            issues,
        )

    def test_a8_prose_looking_value_under_non_prose_key(self):
        """A8 prose-looking value under a non-prose key (labels.x = "It was a drop.") → skipped (key decides, not value) — state this as intended behavior."""
        before = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "labels": {"x": "It was a drop."},
                    "why": OK,
                }
            ]
        }
        issues, _ = _orphans(before, [ANTE])
        self.assertEqual(issues, [], issues)

    def test_a9_follower_several_structured_fields_later(self):
        """A9 follower several structured fields later: skipped fields are passed over, the next PROSE sentence is evaluated."""
        before = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "concept": "zone_blitz",
                    "side": "defense",
                    "diagram": "images/narrative/xo-zone_blitz.svg",
                    "labels": {"x": FRAG, "z": "quarter flat", "te": "hook"},
                    "playmakers": [
                        {"name": "George Karlaftis", "role": "rush or drop"}
                    ],
                    "why": OK,
                }
            ]
        }
        issues, _ = _orphans(before, [ANTE])
        self.assertEqual(issues, [], issues)
        opener = copy.deepcopy(before)
        opener["xsandos"][0]["why"] = OPENER
        issues, _ = _orphans(opener, [ANTE])
        self.assertTrue(
            any("orphan opener" in item and OPENER in item for item in issues),
            issues,
        )

    def test_a10_orphan_opener_across_analysis_paragraphs(self):
        """A10 real orphan opener across analysis paragraphs: analysis[0] last sentence dropped, analysis[1] starts "It …" → orphan opener holds. analysis as list of dicts AND as list of strings (both shapes exist in archive: 205 dict items, 124 str items)."""
        dicts = {
            "lastGameReview": {
                "analysis": [
                    {"body": f"Kansas City won the early downs. {ANTE}"},
                    {"body": "It remains the film of the week."},
                ]
            }
        }
        issues, _ = _orphans(dicts, [ANTE])
        self.assertTrue(
            any("orphan opener" in item for item in issues),
            issues,
        )
        strings = {
            "lastGameReview": {
                "analysis": [
                    f"Kansas City won the early downs. {ANTE}",
                    "It remains the film of the week.",
                ]
            }
        }
        issues, _ = _orphans(strings, [ANTE])
        self.assertTrue(
            any("orphan opener" in item for item in issues),
            issues,
        )

    def test_a11_fragment_under_prose_key_coaching(self):
        """A11 fragment under a prose key: xsandos[5].coaching next sentence "drop replace" written as prose → fragment holds."""
        head, before = _a1_before()
        before["xsandos"][5]["coaching"] = f"{ANTE} {FRAG}."
        after = _remove_sentence(before, ANTE)
        issues = facts.check_repair_orphans(after, [ANTE], before=before)
        self.assertTrue(
            any("fragment after repair" in item and FRAG in item for item in issues),
            issues,
        )

    def test_a12_each_prose_key_just_outside_the_set(self):
        """A12 each prose key just outside the set, one isolating fixture each, fragment/opener follower → holds."""
        fixtures = {
            "headline": {"headline": f"{ANTE} {FRAG}."},
            "dek": {"dek": f"{ANTE} {FRAG}."},
            "videoHook": {"videoHook": f"{ANTE} {FRAG}."},
            "theEdge": {"theEdge": f"{ANTE} {FRAG}."},
            "storyline.lede": {"storyline": {"lede": f"{ANTE} {FRAG}."}},
            "storyline.body[]": {"storyline": {"body": [ANTE, FRAG]}},
            "lastGameReview.lede": {
                "lastGameReview": {"lede": f"{ANTE} {FRAG}."}
            },
            "lastGameReview.analysis body": {
                "lastGameReview": {"analysis": [{"body": f"{ANTE} {FRAG}."}]}
            },
            "takeaways body": {
                "lastGameReview": {
                    "takeaways": [{"title": "Keep the title", "body": f"{ANTE} {FRAG}."}]
                }
            },
            "whatWorked[]": {"lastGameReview": {"whatWorked": [ANTE, FRAG]}},
            "whatDidnt[]": {"lastGameReview": {"whatDidnt": [ANTE, FRAG]}},
            "currentState.lede": {
                "currentState": {"lede": f"{ANTE} {FRAG}."}
            },
            "currentState.body": {
                "currentState": {"lede": "Kansas City is 9-4.", "body": f"{ANTE} {FRAG}."}
            },
            "gamePlan.lede": {"gamePlan": {"lede": f"{ANTE} {FRAG}."}},
            "gamePlan.howTheyMatch": {
                "gamePlan": {"howTheyMatch": f"{ANTE} {FRAG}."}
            },
            "gamePlan.script[]": {"gamePlan": {"script": [ANTE, FRAG]}},
            "spotlight.title": {
                "spotlight": [{"title": f"{ANTE} {FRAG}."}]
            },
            "spotlight.body": {
                "spotlight": [{"title": "Market read", "body": f"{ANTE} {FRAG}."}]
            },
            "xsandos title": {
                "xsandos": [{"title": f"{ANTE} {FRAG}."}]
            },
            "xsandos situation": {
                "xsandos": [{"situation": f"{ANTE} {FRAG}.", "why": OK}]
            },
            "xsandos why": {
                "xsandos": [{"why": f"{ANTE} {FRAG}."}]
            },
            "xsandos coaching": {
                "xsandos": [{"coaching": f"{ANTE} {FRAG}."}]
            },
            "coaching.topic": {
                "coaching": [{"topic": f"{ANTE} {FRAG}."}]
            },
            "coaching.detail": {
                "coaching": [{"topic": "Reid and the run", "detail": f"{ANTE} {FRAG}."}]
            },
            "personnel.move": {
                "personnel": [{"move": f"{ANTE} {FRAG}.", "detail": OK}]
            },
            "personnel.detail": {
                "personnel": [
                    {"move": "Line still unsettled", "detail": f"{ANTE} {FRAG}."}
                ]
            },
            "strategies[]": {"strategies": [ANTE, FRAG]},
            "debates[]": {"debates": [ANTE, FRAG]},
            "runOfShow.segment": {
                "runOfShow": [{"segment": f"{ANTE} {FRAG}."}]
            },
            "runOfShow.talkTrack": {
                "runOfShow": [
                    {"segment": "Open", "talkTrack": f"{ANTE} {FRAG}."}
                ]
            },
            "injuries.note": {"injuries": [{"note": f"{ANTE} {FRAG}."}]},
            "matchups.note": {"matchups": [{"note": f"{ANTE} {FRAG}."}]},
            "nextGame.note": {"nextGame": {"note": f"{ANTE} {FRAG}."}},
            "lockerRoom.quote": {
                "lockerRoom": [{"quote": f"{ANTE} {FRAG}."}]
            },
            "pressConferences.title": {
                "pressConferences": [{"title": f"{ANTE} {FRAG}."}]
            },
        }
        self.assertEqual(len(fixtures), 35)
        for name, before in fixtures.items():
            with self.subTest(prose=name):
                issues, _ = _orphans(before, [ANTE])
                self.assertTrue(
                    any(
                        "fragment after repair" in item and FRAG in item
                        for item in issues
                    ),
                    (name, issues),
                )

    def test_a13_key_name_variants_must_not_be_skipped(self):
        """A13 key-name variants must not be skipped: Labels, labels_, label, x_label, names, roles, urls, Name → treated as prose (exact, case-sensitive match only)."""
        variants = (
            "Labels",
            "labels_",
            "label",
            "x_label",
            "names",
            "roles",
            "urls",
            "Name",
        )
        for key in variants:
            with self.subTest(key=key):
                before = {
                    "xsandos": [
                        {
                            "coaching": ANTE,
                            key: FRAG,
                            "why": OK,
                        }
                    ]
                }
                issues, _ = _orphans(before, [ANTE])
                self.assertTrue(
                    any(
                        "fragment after repair" in item and FRAG in item
                        for item in issues
                    ),
                    (key, issues),
                )

    def test_a14_dropped_sentence_in_structured_key_and_empty_dropped_list(self):
        """A14 dropped sentence is itself in a structured key; dropped list empty → [] (early return unchanged)."""
        head, before = _a1_before()
        self.assertEqual(facts.check_repair_orphans(head, []), [])
        issues = facts.check_repair_orphans(
            head, [FRAG], before=before
        )
        self.assertEqual(issues, [], issues)

    def test_a15_before_none_branch_review_prose_only(self):
        """A15 before=None branch (facts.py:9078-9082, review prose only) unchanged."""
        narrative = {
            "lastGameReview": {"lede": OPENER},
            "xsandos": [
                {
                    "coaching": ANTE,
                    "labels": {"x": FRAG},
                }
            ],
        }
        issues = facts.check_repair_orphans(narrative, [ANTE], before=None)
        self.assertTrue(
            any("orphan opener" in item and OPENER in item for item in issues),
            issues,
        )
        self.assertFalse(any(FRAG in item for item in issues), issues)

    def test_a16_live_heading_break_after_structured_fields(self):
        """A16 live heading break (nxt in live_heads → break) unchanged, including headings that follow structured fields."""
        heading = "That is the call."
        before = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "concept": "zone_blitz",
                    "labels": {"x": FRAG},
                    "title": heading,
                    "why": OK,
                }
            ]
        }
        issues, _ = _orphans(before, [ANTE])
        self.assertEqual(issues, [], issues)
        no_body = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "title": heading,
                }
            ]
        }
        issues, _ = _orphans(no_body, [ANTE])
        self.assertTrue(
            any("orphan opener" in item and heading in item for item in issues),
            issues,
        )

    def test_a17_correction_antecedents_feed_the_same_lookup(self):
        """A17 correction antecedents (R4, dropped claims only) still feed the same lookup."""
        head, before = _a1_before()
        issues = facts.check_repair_orphans(
            head, [], before=before, corrections=[LEAK]
        )
        self.assertEqual(issues, [], issues)
        prose = {"xsandos": [{"coaching": f"{ANTE} {FRAG}."}]}
        after = _remove_sentence(prose, ANTE)
        issues = facts.check_repair_orphans(
            after, [], before=prose, corrections=[ANTE]
        )
        self.assertTrue(
            any("fragment after repair" in item for item in issues),
            issues,
        )
        kept = facts.check_repair_orphans(
            after,
            [],
            before=prose,
            corrections=[f"{ANTE} → Kansas City won the snap."],
        )
        self.assertEqual(kept, [], kept)

    def test_a18_fragment_cap_and_hold_repair_drops(self):
        """A18 cap boundaries: fragment rule is ≤4 words without verb → 4 words flags (N), 5 words does not (N+1), under both a prose key and (skipped) non-prose key. HOLD_REPAIR_DROPS 8 / 9 unchanged."""
        prose4 = {"xsandos": [{"coaching": f"{ANTE} {FOUR}."}]}
        issues, _ = _orphans(prose4, [ANTE])
        self.assertTrue(
            any("fragment after repair" in item and FOUR in item for item in issues),
            issues,
        )
        prose5 = {"xsandos": [{"coaching": f"{ANTE} {FIVE}."}]}
        issues, _ = _orphans(prose5, [ANTE])
        self.assertEqual(issues, [], issues)
        skip4 = {
            "xsandos": [
                {"coaching": ANTE, "labels": {"x": FOUR}, "why": OK}
            ]
        }
        issues, _ = _orphans(skip4, [ANTE])
        self.assertEqual(issues, [], issues)
        skip5 = {
            "xsandos": [
                {"coaching": ANTE, "labels": {"x": FIVE}, "why": OK}
            ]
        }
        issues, _ = _orphans(skip5, [ANTE])
        self.assertEqual(issues, [], issues)
        self.assertEqual(facts.HOLD_REPAIR_DROPS, 8)
        self.assertFalse(8 > facts.HOLD_REPAIR_DROPS)
        self.assertTrue(9 > facts.HOLD_REPAIR_DROPS)

    def test_a21_wrong_parent_same_leaf_still_flags(self):
        """A21 wrong parent: for EVERY skip leaf, add a fixture where the same leaf name sits under a parent NOT in the set, and assert it STILL flags."""
        cases = (
            ("storyline", "name"),
            ("storyline", "role"),
            ("storyline", "url"),
            ("storyline", "date"),
            ("spotlight", "score"),
            ("coaching", "result"),
            ("storyline", "status"),
            ("spotlight", "player"),
            ("coaching", "tag"),
            ("storyline", "edge"),
            ("spotlight", "id"),
            ("coaching", "concept"),
            ("storyline", "side"),
            ("spotlight", "diagram"),
            ("coaching", "speaker"),
            ("storyline", "videoId"),
            ("spotlight", "channel"),
            ("coaching", "dateLabel"),
            ("storyline", "handle"),
            ("spotlight", "statusId"),
            ("coaching", "team"),
            ("storyline", "image"),
            ("spotlight", "imageSource"),
            ("coaching", "source"),
            ("storyline", "label"),
            ("spotlight", "length"),
        )
        for parent, leaf in cases:
            with self.subTest(parent=parent, leaf=leaf):
                if parent == "storyline":
                    before = {"storyline": {"lede": ANTE, leaf: FRAG}}
                elif parent == "spotlight":
                    before = {"spotlight": [{"title": ANTE, leaf: FRAG}]}
                else:
                    before = {"coaching": [{"detail": ANTE, leaf: FRAG}]}
                issues, _ = _orphans(before, [ANTE])
                self.assertTrue(
                    any(
                        "fragment after repair" in item and FRAG in item
                        for item in issues
                    ),
                    (parent, leaf, issues),
                )

    def test_a22_labels_subtree_does_not_leak(self):
        """A22 subtree leak: a labels dict elsewhere (top level of an edition key, inside playmakers[], inside spotlight) is NOT skipped, and a fragment there still flags."""
        storyline = {"storyline": {"lede": ANTE, "labels": {"x": FRAG}}}
        issues, _ = _orphans(storyline, [ANTE])
        self.assertTrue(
            any("fragment after repair" in item and FRAG in item for item in issues),
            issues,
        )
        playmakers = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "playmakers": [
                        {
                            "name": "Patrick Mahomes",
                            "labels": {"x": FRAG},
                        }
                    ],
                    "why": OK,
                }
            ]
        }
        issues, _ = _orphans(playmakers, [ANTE])
        self.assertTrue(
            any("fragment after repair" in item and FRAG in item for item in issues),
            issues,
        )
        spotlight = {
            "spotlight": [{"title": ANTE, "labels": {"x": FRAG}}]
        }
        issues, _ = _orphans(spotlight, [ANTE])
        self.assertTrue(
            any("fragment after repair" in item and FRAG in item for item in issues),
            issues,
        )


class OrphanFollowerDiff(unittest.TestCase):
    """A19/A20 fact-check walk unchanged."""

    def test_a19_edition_walk_outputs_byte_identical(self):
        """A19 edition_text, _edition_fields, prose_text, check_review output byte-identical before/after. Goldens from committed fixtures extracted from c21ad7d1, 497b7b53, and three archive editions (lockerRoom + pressConferences.quote, injuries.image, analysis-as-strings)."""
        goldens = _load_a19_goldens()
        for name, filename in A19_EDITIONS:
            with self.subTest(edition=name):
                edition = _fixture_json(filename)
                got = {
                    "edition_text_sha256": _sha(facts.edition_text(edition)),
                    "edition_fields_sha256": _sha(
                        json.dumps(facts._edition_fields(edition))
                    ),
                    "prose_text_sha256": _sha(facts.prose_text(edition)),
                    "check_review": facts.check_review(edition, None, None),
                    "check_review_sha256": _sha(
                        json.dumps(facts.check_review(edition, None, None))
                    ),
                }
                self.assertEqual(got, goldens[name], name)

    def test_a20_walk_prose_and_review_helpers_unchanged(self):
        """A20 _walk_prose itself unchanged (the skip lives only in the orphan follower lookup)."""
        self.assertEqual(_source_sha(facts._walk_prose), _WALK_PROSE_SHA)
        self.assertEqual(_source_sha(facts.edition_text), _EDITION_TEXT_SHA)
        self.assertEqual(_source_sha(facts._edition_fields), _EDITION_FIELDS_SHA)
        self.assertEqual(_source_sha(facts.prose_text), _PROSE_TEXT_SHA)
        self.assertEqual(_source_sha(facts.check_review), _CHECK_REVIEW_SHA)
        self.assertEqual(_source_sha(facts._orphan_issue), _ORPHAN_ISSUE_SHA)
        self.assertEqual(_source_sha(facts._correction_antecedents), _CORRECTION_SHA)
        self.assertNotIn("_ORPHAN_SKIP_PAIRS", inspect.getsource(facts._walk_prose))
        self.assertNotIn(
            "_orphan_follower_sentences", inspect.getsource(facts._walk_prose)
        )
        self.assertIn(
            "_orphan_follower_sentences",
            inspect.getsource(facts.check_repair_orphans),
        )
        self.assertIn(
            "_prose_sentences",
            inspect.getsource(facts.check_repair_orphans),
        )


class OrphanFollowerSalvageCallers(unittest.TestCase):
    """A1/A2: _salvage_until_clean through generate.py :1422, :1520, :1600."""

    def _leak_raw(self):
        raw = _fixture_json("orphan_follower_c21ad7d1.json")
        raw["xsandos"][5]["coaching"] = (
            raw["xsandos"][5]["coaching"].rstrip() + " " + LEAK
        ).strip()
        raw["headline"] = "Orphan gate salvage unique headline for week 15"
        raw["dek"] = "A unique dek so camp uniqueness does not retry the draft."
        raw["theEdge"] = (
            "A unique edge so camp uniqueness does not retry the draft."
        )
        return raw

    def _check_review_for_site(self, site: str):
        def wrapped(narrative, *args, **kwargs):
            blob = facts.edition_text(narrative)
            if LEAK not in blob:
                return []
            leak_issue = [DROP_ISSUE]
            caller = sys._getframe(1).f_code.co_name
            if caller == "_review_issues":
                return leak_issue
            if site == "1221":
                return leak_issue
            if caller in ("sentence_fails_review", "_salvage"):
                return leak_issue
            if site == "1319":
                if caller == "build" and kwargs.get("changed") is True:
                    return leak_issue
                return []
            if site == "1399":
                if caller == "archive_replay_issues":
                    return leak_issue
                return []
            return []

        return wrapped

    def _run_build(self, site: str):
        raw = self._leak_raw()
        llm = Mock(return_value=(raw, "grok"))
        salvage = generate._salvage_until_clean
        linenos: list[int] = []

        def spy(*args, **kwargs):
            linenos.append(sys._getframe(1).f_lineno)
            return salvage(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = _tn.HeadlineUniqueness()._seed_archive(Path(tmp))
            extra = [
                patch.object(generate, "FACT_CHECK_RETRIES", 0),
                patch.object(
                    facts, "check_review", self._check_review_for_site(site)
                ),
                patch.object(facts, "check_diagram_captions", return_value=[]),
                patch.object(generate, "_salvage_until_clean", spy),
                patch.object(generate, "replay_fixture_missing", return_value=False),
                patch.object(press_conferences, "attach_verified", lambda *a, **k: a[0]),
                patch.object(locker_room, "attach_verified", lambda *a, **k: a[0]),
                patch.object(hero_media, "attach", lambda narrative, **k: narrative),
                patch.object(
                    x_embeds, "strip_unverified_embeds", lambda narrative: None
                ),
            ]
            buf = io.StringIO()
            with _tn.HeadlineUniqueness()._generation_stack(
                llm=llm, archive=archive, editions=editions, extra=extra
            ), redirect_stdout(buf):
                result = generate.build("grok", persist_schedule=False)
        return result, linenos, buf.getvalue()

    def test_a1_via_generate_salvage_1221(self):
        """A1 today's real xsandos[5] via generate salvage call site :1422."""
        result, linenos, logs = self._run_build("1221")
        self.assertIn(1422, linenos, (linenos, logs))
        card = next(
            item
            for item in result["narrative"]["xsandos"]
            if item.get("concept") == "zone_blitz"
        )
        self.assertNotIn(LEAK, card["coaching"])
        self.assertEqual(card["labels"]["x"], FRAG)
        self.assertFalse(
            any("drop replace" in item for item in (result.get("leftoverIssues") or [])),
            result.get("leftoverIssues"),
        )
        self.assertIn(LEAK, result.get("droppedSentences") or [])

    def test_a2_via_published_edition_gate_salvage_1319(self):
        """A2 same fixture through the published-edition gate salvage :1520."""
        result, linenos, logs = self._run_build("1319")
        self.assertIn(1520, linenos, (linenos, logs))
        card = next(
            item
            for item in result["narrative"]["xsandos"]
            if item.get("concept") == "zone_blitz"
        )
        self.assertNotIn(LEAK, card["coaching"])
        self.assertEqual(card["labels"]["x"], FRAG)
        self.assertFalse(
            any("drop replace" in item for item in (result.get("leftoverIssues") or [])),
            result.get("leftoverIssues"),
        )

    def test_a2_via_archive_replay_salvage_1399(self):
        """A2 same fixture through archive replay salvage :1600."""
        result, linenos, logs = self._run_build("1399")
        self.assertIn(1600, linenos, (linenos, logs))
        card = next(
            item
            for item in result["narrative"]["xsandos"]
            if item.get("concept") == "zone_blitz"
        )
        self.assertNotIn(LEAK, card["coaching"])
        self.assertEqual(card["labels"]["x"], FRAG)
        self.assertFalse(
            any("drop replace" in item for item in (result.get("leftoverIssues") or [])),
            result.get("leftoverIssues"),
        )

    def test_a2_routing_proof_all_three_sites_call_salvage(self):
        """A2 routing proof: generate.py :1422, :1520, :1600 call _salvage_until_clean with the same function."""
        src = inspect.getsource(generate.build)
        self.assertIn("_salvage_until_clean(", src)
        lines = Path(inspect.getsourcefile(generate.build)).read_text(
            encoding="utf-8"
        ).splitlines()
        for lineno in (1422, 1520, 1600):
            self.assertIn(
                "_salvage_until_clean(",
                lines[lineno - 1],
                f"line {lineno}: {lines[lineno - 1]!r}",
            )


class OrphanFollowerMutants(unittest.TestCase):
    """Behavioral mutant kills on the returned issue list."""

    def _with_pairs(self, pairs, subtree=True):
        ctx = ExitStack()
        ctx.enter_context(patch.object(facts, "_ORPHAN_SKIP_PAIRS", frozenset(pairs)))
        if not subtree:
            def walk(
                value,
                parts,
                *,
                top_key,
                parent_key,
                in_xsandos_labels=False,
            ):
                if value is None or isinstance(value, (int, float, bool)):
                    return
                if isinstance(value, str):
                    if value.strip():
                        parts.append(value)
                    return
                if isinstance(value, dict):
                    for key, item in value.items():
                        if isinstance(item, str):
                            if not item.strip():
                                continue
                            if (parent_key, key) in facts._ORPHAN_SKIP_PAIRS:
                                continue
                            parts.append(item)
                            continue
                        walk(
                            item,
                            parts,
                            top_key=top_key,
                            parent_key=key,
                            in_xsandos_labels=False,
                        )
                    return
                if isinstance(value, list):
                    for item in value:
                        walk(
                            item,
                            parts,
                            top_key=top_key,
                            parent_key=parent_key,
                            in_xsandos_labels=False,
                        )
            ctx.enter_context(
                patch.object(facts, "_walk_orphan_followers", walk)
            )
        return ctx

    def test_each_skip_pair_is_required(self):
        """Mutation: remove each skip-set member alone; isolating fixture must flag."""
        for parent, leaf in SKIP_PAIRS:
            reduced = frozenset(
                pair for pair in SKIP_PAIRS if pair != (parent, leaf)
            )
            with self.subTest(mutant=f"{parent}.{leaf}"):
                with patch.object(facts, "_ORPHAN_SKIP_PAIRS", reduced):
                    issues, _ = _orphans(_skip_fixture(parent, leaf), [ANTE])
                    self.assertTrue(
                        any(
                            "fragment after repair" in item and FRAG in item
                            for item in issues
                        ),
                        (parent, leaf, issues),
                    )

    def test_subtree_rule_is_required(self):
        """Mutation: remove the xsandos[].labels subtree rule; labels.qb must flag."""
        before = {
            "xsandos": [
                {
                    "coaching": ANTE,
                    "labels": {"qb": FRAG},
                    "why": OK,
                }
            ]
        }
        with self._with_pairs(SKIP_PAIRS, subtree=False):
            issues, _ = _orphans(before, [ANTE])
        self.assertTrue(
            any("fragment after repair" in item and FRAG in item for item in issues),
            issues,
        )



if __name__ == "__main__":
    unittest.main()
