"""V1–V8 finite-verb broadening for _orphan_issue / _is_heading_leftover.

Each independent constraint is its own isolating fixture. Base behavior is
the pre-#499 IGNORECASE `_ORPHAN_VERB` callers at develop 0888472e.

V7's static judged-sentence allowlist applies only to the frozen pre-#505
archive snapshot (develop 492446d9, cutoff 2026-12-15). Zero newly-added
flags stay global across live narrative.json, narrative_archive.json, and
every archive/*.json.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from tools.chiefs_narrative import facts

REPO = Path(__file__).resolve().parents[2]
META_OFF = os.environ.get("KAREN_META_OFF") == "1"

B1_FRAGMENTS = (
    "Two can.",
    "Three will.",
    "Key may.",
    "Big can.",
    "Late will.",
    "Key must.",
    "Many could.",
    "Two should.",
    "Blitz can.",
    "Few did.",
    "Several might.",
    "Two did not.",
    "Two can't.",
    "Three didn't.",
    "Big isn't.",
    "No can do.",
)
B2_FRAGMENTS = (
    "What changed after Monday",
    "Why did the P",
    "What went wrong",
    "Who got hurt",
    "Why did the Chiefs",
)


def _assert_killed_by_assertion(killed: subprocess.CompletedProcess, killer: str) -> None:
    blob = killed.stdout + killed.stderr
    if killed.returncode == 0:
        raise AssertionError(f"{killer} survived\n{blob}")
    if "FAIL:" not in blob or "AssertionError" not in blob:
        raise AssertionError(f"{killer} did not fail by AssertionError\n{blob}")
    if blob.startswith("ERROR:") or "\nERROR:" in blob:
        raise AssertionError(f"{killer} errored instead of asserting\n{blob}")

# Frozen base callers (facts.py at 0888472e). Not imported from HEAD.
_BASE_VERB = re.compile(
    r"\b(?:is|was|were|are|won|lost|had|has|scored|made|hit)\b",
    re.IGNORECASE,
)
_BASE_OPENER = re.compile(
    r"^(?:He|She|They|It|This|That|Those|These|His|Her|Their|the same)\b",
    re.IGNORECASE,
)
_BASE_DANGLE = re.compile(r"^[A-Z][a-z]+(?:\s+at\b|\s+took\b).{0,48}$")

IRREGULAR_FIXTURES = (
    ("threw", "Mahomes threw two interceptions."),
    ("ran", "Pacheco ran four yards."),
    ("caught", "Kelce caught three balls."),
    ("took", "KC took the lead."),
    ("beat", "Kansas City beat Cincinnati."),
    ("led", "Mahomes led the drive."),
    ("held", "Spagnuolo held the edge."),
    ("kept", "Kansas City kept possession."),
    ("fell", "Jones fell two yards."),
    ("went", "Mahomes went play action."),
    ("came", "Hunt came through traffic."),
    ("gave", "Reid gave Kelce looks."),
    ("got", "Mahomes got the first."),
    ("left", "Kelce left the game."),
    ("found", "Mahomes found Kelce deep."),
    ("broke", "KC broke the tie."),
    ("drove", "Mahomes drove the ball."),
    ("built", "Kansas City built momentum."),
)

V3_FRAGMENTS = (
    "drop replace",
    "Red zone",
    "Third down blitz",
    "Key matchup.",
    "Two throws.",
    "Big hits.",
    "Late runs.",
    "Third-down stops.",
    "Key drives.",
    "Blitz looks.",
    "Will Levis.",
    "Mark Andrews.",
    "Chase Young.",
    "Rashee Rice.",
    "Kareem Hunt.",
)

V3B_FRAGMENTS = (
    "Two forced fumbles.",
    "Three dropped passes.",
    "Two broken plays.",
    "Ten minutes left.",
    "Two timeouts left.",
    "Key injured starters.",
)

# Newly-cleared archive leftovers judged as real sentences (SVO/SVC/interrogative).
# A newly-cleared fragment is a finding, not an item to add here.
V7_CLEARED_SENTENCES = frozenset(
    {
        "Kansas City did not.",
        "Joseph sounded optimistic.",
        "The Chiefs may not.",
        "Justin Fields started.",
        "Reid downplayed it.",
        "Nussmeier earned the 53.",
        "Both can be true.",
        "Walker can run it.",
        "Payton will test both.",
        "Third down traveled.",
        "Scoring did not.",
        "Denver got 176 yards.",
        "Indianapolis will.",
        "Walker did not debut.",
        "The pass cashed.",
        "The run held up.",
        "Miami will too.",
        "Mahomes got loud.",
        "Zero turnovers beat Indianapolis.",
        "The clock does not.",
        "Takeaways covered it.",
        "Takeaways papered it over.",
        "The completion percentage traveled.",
        "Las Vegas will try.",
        "Las Vegas will not.",
        "20-of-24 beat Miami.",
        "Accuracy covered protection.",
        "The clock did not.",
        "Walker can carry it.",
        "Takeaways covered the yardage",
        "Walker ran for 177.",
        "Snapshot can move.",
        "Worthy exploded.",
        "Norman-Lott can wait",
        "Twenty-two carries worked.",
        "Mahomes finished 15-of-30.",
        "Michael Mayer caught eight.",
        "X. Nwankpa intercepted Cousins.",
        "The run column traveled",
        "Rice missed two practices.",
        "Cochrane recovered it.",
        "Walker can rip explosives.",
        "Walker carried the touches",
        "Cousins stayed at 31-of-52.",
        "422 yards cashed 22.",
        "Hart intercepted Mahomes.",
        "Cochrane intercepted Herbert.",
        "Sneed forced, Tranquill recovered.",
        "3-of-10 will not travel.",
        "The 2-yard touchdown cashed.",
        "A 2-yard touchdown cashed.",
        "Sneed forced a fumble.",
        "Crossers must actually cross.",
        "Kansas City recorded two.",
        "Kansas City can tackle.",
        "Gray runs the over.",
        "N. Williams intercepted Penix.",
        "Peter Woods returned.",
        "The deep ball traveled",
        "Johnson earned the carries.",
        "Fryar recovered that fumble.",
        "Spagnuolo can call pressure.",
        "Downs finished with one.",
        "The offense did not.",
        "Team rushing stayed 84.",
        "Cincinnati finished with three.",
    }
)


def _base_orphan_issue(sentence: str) -> str | None:
    words = sentence.split()
    if not words:
        return None
    if re.search(r"\bcomplementary football\b", sentence, re.I):
        return None
    if re.search(r"\bas noted\b", sentence, re.I):
        return f"dangling as-noted after repair ({sentence!r})"
    if _BASE_OPENER.match(sentence):
        return f"orphan opener after repair ({sentence!r})"
    if _BASE_DANGLE.match(sentence):
        return f"dangling name after repair ({sentence!r})"
    if len(words) <= 4 and not _BASE_VERB.search(sentence):
        return f"fragment after repair ({sentence!r})"
    return None


def _base_heading_leftover(sentence: str) -> bool:
    words = (sentence or "").split()
    if not words:
        return True
    return len(words) <= 4 and not _BASE_VERB.search(sentence)


def _both(sentence: str) -> tuple[str | None, bool]:
    return facts._orphan_issue(sentence), facts._is_heading_leftover(sentence)


def _clears(sentence: str) -> bool:
    note, leftover = _both(sentence)
    return note is None and leftover is False


def _flags_fragment(sentence: str) -> bool:
    note, leftover = _both(sentence)
    return note is not None and leftover is True


def _edition_sentences(data) -> list[str]:
    if isinstance(data, list):
        seen: set[str] = set()
        out: list[str] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            for sentence in _edition_sentences(item):
                if sentence not in seen:
                    seen.add(sentence)
                    out.append(sentence)
        return out
    seen = set()
    out = []
    for sentence in facts._prose_sentences(data) + facts._split_sentences(
        facts.edition_text(data)
    ):
        sentence = sentence.strip()
        if sentence and sentence not in seen:
            seen.add(sentence)
            out.append(sentence)
    return out


# Frozen pre-#505 archive cutoff on develop 492446d9 (latest edition 2026-12-15-0952).
V7_FROZEN_CUTOFF_DATE = "2026-12-15"
V7_FROZEN_FILE_FLOOR = 118
V7_ON_CUTOFF_EDITION = "2026-12-15-0952.json"
V7_PLUS_ONE_DAY_EDITION = "2026-12-16-0000.json"
V7_CI_REPLAY_EDITION = "2026-12-17-0200.json"
V7_LEFTOVER_CLEARED_COUNT = 77
V7_LIVE_CLEARED_SENTENCE = "Gray still found 25."
V7_PLANTED_NEW_FLAG = "Planted v7 new flag bait."
V7_EDITION_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})-\d{4}\.json$")
# Mutant needles (F5). Flip one at a time; killers are F3/F1 fixtures.
_V7_ALLOWLIST_LIVE = False
_V7_ALLOWLIST_UNFROZEN = False
_V7_NEW_FLAGS_INCLUDE_LIVE = True


class _V7Scan:
    def __init__(self) -> None:
        self.new_orphan: list[tuple[str, str]] = []
        self.new_heading: list[tuple[str, str]] = []
        self.cleared: set[str] = set()
        self.leftover_cleared: set[str] = set()
        self.frozen_names: list[str] = []


def _v7_paths(data_root: Path) -> tuple[Path, Path, Path]:
    live = data_root / ("narrative" + ".json")
    archive = data_root / ("narrative" + "_archive.json")
    editions = data_root / ("narrative" + "_editions")
    return live, archive, editions


def _edition_date(name: str) -> str | None:
    match = V7_EDITION_NAME.fullmatch(name)
    return match.group(1) if match else None


def _is_frozen_archive_name(name: str) -> bool:
    date = _edition_date(name)
    if date is None:
        return False
    return date <= V7_FROZEN_CUTOFF_DATE


def _v7_allowlist_applies(label: str) -> bool:
    if label == "narrative.json":
        return _V7_ALLOWLIST_LIVE
    if label == "narrative_archive.json":
        return _V7_ALLOWLIST_UNFROZEN
    prefix = "narrative_editions/"
    if not label.startswith(prefix):
        return False
    name = label[len(prefix) :]
    if _is_frozen_archive_name(name):
        return True
    return _V7_ALLOWLIST_UNFROZEN


def _v7_include_new_flags(label: str) -> bool:
    if label == "narrative.json":
        return _V7_NEW_FLAGS_INCLUDE_LIVE
    return True


def _iter_v7_docs(data_root: Path):
    live, archive, editions = _v7_paths(data_root)
    if live.is_file():
        yield "narrative.json", json.loads(live.read_text(encoding="utf-8"))
    if archive.is_file():
        yield "narrative_archive.json", json.loads(archive.read_text(encoding="utf-8"))
    if editions.is_dir():
        for path in sorted(editions.glob("*.json")):
            yield (
                f"narrative_editions/{path.name}",
                json.loads(path.read_text(encoding="utf-8")),
            )


def _v7_scan(
    data_root: Path,
    *,
    orphan_issue=None,
    heading_leftover=None,
    base_orphan=None,
    base_heading=None,
) -> _V7Scan:
    orphan_issue = orphan_issue or facts._orphan_issue
    heading_leftover = heading_leftover or facts._is_heading_leftover
    base_orphan = base_orphan or _base_orphan_issue
    base_heading = base_heading or _base_heading_leftover
    scan = _V7Scan()
    for label, data in _iter_v7_docs(data_root):
        if label.startswith("narrative_editions/"):
            name = label.split("/", 1)[1]
            if _is_frozen_archive_name(name):
                scan.frozen_names.append(name)
        include_new_flags = _v7_include_new_flags(label)
        apply_allowlist = _v7_allowlist_applies(label)
        if not include_new_flags and not apply_allowlist:
            continue
        for sentence in _edition_sentences(data):
            base_note = base_orphan(sentence)
            head_note = orphan_issue(sentence)
            base_head = base_heading(sentence)
            head_head = heading_leftover(sentence)
            if include_new_flags:
                if head_note and not base_note:
                    scan.new_orphan.append((label, sentence))
                if head_head and not base_head:
                    scan.new_heading.append((label, sentence))
            if apply_allowlist:
                if base_note and not head_note:
                    scan.cleared.add(sentence)
                if base_head and not head_head:
                    scan.leftover_cleared.add(sentence)
    return scan


def _v7_scan_base_492446d9(data_root: Path) -> _V7Scan:
    """#505 / 492446d9 logic: allowlist every archive/*.json; skip live json."""
    _live, _archive, editions = _v7_paths(data_root)
    scan = _V7Scan()
    if not editions.is_dir():
        return scan
    for path in sorted(editions.glob("*.json")):
        scan.frozen_names.append(path.name)
        data = json.loads(path.read_text(encoding="utf-8"))
        for sentence in _edition_sentences(data):
            base_note = _base_orphan_issue(sentence)
            head_note = facts._orphan_issue(sentence)
            base_head = _base_heading_leftover(sentence)
            head_head = facts._is_heading_leftover(sentence)
            if head_note and not base_note:
                scan.new_orphan.append((path.name, sentence))
            if base_note and not head_note:
                scan.cleared.add(sentence)
            if head_head and not base_head:
                scan.new_heading.append((path.name, sentence))
            if base_head and not head_head:
                scan.leftover_cleared.add(sentence)
    return scan


_V7_CHECK = unittest.TestCase()


def _assert_v7_scan(scan: _V7Scan) -> None:
    _V7_CHECK.assertGreaterEqual(
        len(scan.frozen_names),
        V7_FROZEN_FILE_FLOOR,
        f"frozen archive cutoff matched {len(scan.frozen_names)} files; "
        f"floor is {V7_FROZEN_FILE_FLOOR}",
    )
    _V7_CHECK.assertIn(V7_ON_CUTOFF_EDITION, scan.frozen_names)
    frozen_dates = [_edition_date(name) for name in scan.frozen_names]
    _V7_CHECK.assertTrue(all(frozen_dates), scan.frozen_names)
    _V7_CHECK.assertEqual(max(frozen_dates), V7_FROZEN_CUTOFF_DATE)
    _V7_CHECK.assertEqual(scan.new_orphan, [], scan.new_orphan)
    _V7_CHECK.assertEqual(scan.new_heading, [], scan.new_heading)
    unexpected = sorted(scan.cleared - V7_CLEARED_SENTENCES)
    _V7_CHECK.assertEqual(
        unexpected,
        [],
        "newly-cleared leftovers not on the judged-sentence list: "
        + repr(unexpected),
    )
    missing = sorted(V7_CLEARED_SENTENCES - scan.cleared)
    _V7_CHECK.assertEqual(missing, [], missing)
    _V7_CHECK.assertEqual(
        len(scan.leftover_cleared),
        V7_LEFTOVER_CLEARED_COUNT,
        scan.leftover_cleared,
    )
    _V7_CHECK.assertNotIn("What changed after Monday", scan.leftover_cleared)
    _V7_CHECK.assertNotIn("Why did the P", scan.leftover_cleared)
    _V7_CHECK.assertNotIn("What changed after Monday", scan.cleared)
    _V7_CHECK.assertNotIn("Why did the P", scan.cleared)
    _V7_CHECK.assertTrue(_flags_fragment("What changed after Monday"))
    _V7_CHECK.assertTrue(_flags_fragment("Why did the P"))


def _orphan_issue_planted_new_flag(sentence: str) -> str | None:
    if sentence.strip() == V7_PLANTED_NEW_FLAG:
        return f"fragment after repair ({sentence!r})"
    return facts._orphan_issue(sentence)


def _heading_leftover_planted_new_flag(sentence: str) -> bool:
    if sentence.strip() == V7_PLANTED_NEW_FLAG:
        return True
    return facts._is_heading_leftover(sentence)


def _v7_scan_planted_new_flag(data_root: Path) -> _V7Scan:
    return _v7_scan(
        data_root,
        orphan_issue=_orphan_issue_planted_new_flag,
        heading_leftover=_heading_leftover_planted_new_flag,
    )


@contextmanager
def _temp_data_root():
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        shutil.copytree(REPO / "data", dest / "data")
        yield dest / "data"


def _inject_dek_sentence(path: Path, sentence: str) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        if not payload or not isinstance(payload[0], dict):
            raise AssertionError(f"cannot inject into {path}")
        payload[0]["dek"] = f"{sentence} {payload[0].get('dek') or ''}".strip()
    elif isinstance(payload, dict):
        payload["dek"] = f"{sentence} {payload.get('dek') or ''}".strip()
    else:
        raise AssertionError(f"cannot inject into {path}")
    path.write_text(json.dumps(payload), encoding="utf-8")


def _copy_edition_with_sentence(
    data_root: Path, dest_name: str, sentence: str
) -> Path:
    src = data_root / ("narrative" + "_editions") / V7_ON_CUTOFF_EDITION
    dest = data_root / ("narrative" + "_editions") / dest_name
    dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    _inject_dek_sentence(dest, sentence)
    return dest


class V1FalseFlags(unittest.TestCase):
    def test_v1_mahomes_threw_two_interceptions_clears_both_callers(self):
        sentence = "Mahomes threw two interceptions."
        self.assertIsNotNone(_base_orphan_issue(sentence))
        self.assertTrue(_base_heading_leftover(sentence))
        self.assertTrue(_clears(sentence), _both(sentence))


class V2VerbClasses(unittest.TestCase):
    def test_v2_irregular_past_every_listed_verb_clears(self):
        for verb, sentence in IRREGULAR_FIXTURES:
            with self.subTest(verb=verb, sentence=sentence):
                self.assertIn(verb, sentence.lower())
                self.assertTrue(_clears(sentence), (verb, _both(sentence)))

    def test_v2_irregular_threw(self):
        self.assertTrue(_clears("Mahomes threw two interceptions."))

    def test_v2_irregular_ran(self):
        self.assertTrue(_clears("Pacheco ran four yards."))

    def test_v2_irregular_caught(self):
        self.assertTrue(_clears("Kelce caught three balls."))

    def test_v2_irregular_took(self):
        self.assertTrue(_clears("KC took the lead."))

    def test_v2_irregular_beat(self):
        self.assertTrue(_clears("Kansas City beat Cincinnati."))

    def test_v2_irregular_led(self):
        self.assertTrue(_clears("Mahomes led the drive."))

    def test_v2_irregular_held(self):
        self.assertTrue(_clears("Spagnuolo held the edge."))

    def test_v2_irregular_kept(self):
        self.assertTrue(_clears("Kansas City kept possession."))

    def test_v2_irregular_fell(self):
        self.assertTrue(_clears("Jones fell two yards."))

    def test_v2_irregular_went(self):
        self.assertTrue(_clears("Mahomes went play action."))

    def test_v2_irregular_came(self):
        self.assertTrue(_clears("Hunt came through traffic."))

    def test_v2_irregular_gave(self):
        self.assertTrue(_clears("Reid gave Kelce looks."))

    def test_v2_irregular_got(self):
        self.assertTrue(_clears("Mahomes got the first."))

    def test_v2_irregular_left(self):
        self.assertTrue(_clears("Kelce left the game."))

    def test_v2_irregular_found(self):
        self.assertTrue(_clears("Mahomes found Kelce deep."))

    def test_v2_irregular_broke(self):
        self.assertTrue(_clears("KC broke the tie."))

    def test_v2_irregular_drove(self):
        self.assertTrue(_clears("Mahomes drove the ball."))

    def test_v2_irregular_built(self):
        self.assertTrue(_clears("Kansas City built momentum."))

    def test_v2_regular_ed_forced_clears(self):
        self.assertTrue(_clears("The defense forced fumbles."))

    def test_v2_regular_ed_after_subject_adverb_clears(self):
        sentence = "Mahomes quickly adjusted coverage."
        self.assertEqual(len(sentence.split()), 4)
        self.assertTrue(_clears(sentence), _both(sentence))

    def test_v2_present_s_throws_clears(self):
        self.assertTrue(_clears("Mahomes throws two interceptions."))

    def test_v2_auxiliary_will_clears(self):
        self.assertTrue(_clears("Kansas City will answer."))

    def test_v2_negated_didnt_ascii_clears(self):
        self.assertTrue(_clears("Mahomes didn't throw."))

    def test_v2_negated_didnt_curly_apostrophe_clears(self):
        self.assertTrue(_clears("Mahomes didn\u2019t throw."))

    def test_v2_negated_wasnt_clears(self):
        self.assertTrue(_clears("Mahomes wasn't ready."))

    def test_v2_negated_cant_ascii_clears(self):
        self.assertTrue(_clears("Mahomes can't throw."))

    def test_v2_negated_cant_curly_apostrophe_clears(self):
        self.assertTrue(_clears("Mahomes can\u2019t throw."))


class V3TrueFragments(unittest.TestCase):
    def test_v3_drop_replace_flags_both_callers(self):
        self.assertTrue(_flags_fragment("drop replace"))

    def test_v3_red_zone_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Red zone"))

    def test_v3_third_down_blitz_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Third down blitz"))

    def test_v3_key_matchup_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Key matchup."))

    def test_v3_two_throws_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Two throws."))

    def test_v3_big_hits_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Big hits."))

    def test_v3_late_runs_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Late runs."))

    def test_v3_third_down_stops_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Third-down stops."))

    def test_v3_key_drives_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Key drives."))

    def test_v3_blitz_looks_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Blitz looks."))

    def test_v3_will_levis_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Will Levis."))

    def test_v3_mark_andrews_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Mark Andrews."))

    def test_v3_chase_young_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Chase Young."))

    def test_v3_rashee_rice_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Rashee Rice."))

    def test_v3_kareem_hunt_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Kareem Hunt."))


class V3bParticipleHomographs(unittest.TestCase):
    def test_v3b_two_forced_fumbles_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Two forced fumbles."))

    def test_v3b_three_dropped_passes_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Three dropped passes."))

    def test_v3b_two_broken_plays_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Two broken plays."))

    def test_v3b_ten_minutes_left_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Ten minutes left."))

    def test_v3b_two_timeouts_left_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Two timeouts left."))

    def test_v3b_key_injured_starters_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Key injured starters."))

    def test_v3b_newly_drafted_rookie_flags_both_callers(self):
        self.assertTrue(_flags_fragment("The newly drafted rookie."))

    def test_v3b_heavily_blitzed_quarterback_flags_both_callers(self):
        self.assertTrue(_flags_fragment("A heavily blitzed quarterback."))


class V4LengthCap(unittest.TestCase):
    def test_v4_four_word_sentence_with_verb_passes(self):
        sentence = "Mahomes threw two interceptions."
        self.assertEqual(len(sentence.split()), 4)
        self.assertTrue(_clears(sentence))

    def test_v4_four_word_fragment_flags(self):
        sentence = "drop replace fragment here"
        self.assertEqual(len(sentence.split()), 4)
        self.assertTrue(_flags_fragment(sentence))

    def test_v4_five_word_sentence_identical_base_vs_head(self):
        sentence = "Mahomes threw two interceptions today."
        self.assertEqual(len(sentence.split()), 5)
        self.assertIsNone(_base_orphan_issue(sentence))
        self.assertFalse(_base_heading_leftover(sentence))
        self.assertTrue(_clears(sentence))

    def test_v4_five_word_fragment_identical_base_vs_head(self):
        sentence = "drop replace fragment here now"
        self.assertEqual(len(sentence.split()), 5)
        self.assertIsNone(_base_orphan_issue(sentence))
        self.assertFalse(_base_heading_leftover(sentence))
        note, leftover = _both(sentence)
        self.assertIsNone(note)
        self.assertFalse(leftover)


class V5DanglingNameUntouched(unittest.TestCase):
    def test_v5_dangling_name_pattern_byte_unchanged(self):
        self.assertEqual(
            facts._DANGLING_NAME.pattern,
            r"^[A-Z][a-z]+(?:\s+at\b|\s+took\b).{0,48}$",
        )

    def test_v5_kc_took_the_lead_passes(self):
        self.assertTrue(_clears("KC took the lead."))

    def test_v5_the_chiefs_took_control_passes(self):
        self.assertTrue(_clears("The Chiefs took control."))

    def test_v5_mahomes_took_two_sacks_known_false_positive_issue_504(self):
        sentence = "Mahomes took two sacks."
        note, leftover = _both(sentence)
        self.assertIsNotNone(note)
        self.assertIn("dangling name after repair", note)
        self.assertFalse(leftover)
        self.assertEqual(_base_orphan_issue(sentence), note)

    def test_v5_bare_mahomes_took_still_flags(self):
        note, leftover = _both("Mahomes took")
        self.assertIsNotNone(note)
        self.assertIn("dangling name after repair", note)

    def test_v5_bare_kelce_at_still_flags(self):
        note, leftover = _both("Kelce at")
        self.assertIsNotNone(note)
        self.assertIn("dangling name after repair", note)


class V6HeadingLeftover(unittest.TestCase):
    def test_v6_live_heading_leftover_still_flags(self):
        self.assertTrue(facts._is_heading_leftover("Key matchup."))
        self.assertTrue(_flags_fragment("Key matchup."))

    def test_v6_full_sentence_starting_like_a_heading_does_not_flag(self):
        sentence = "Key matchup is live."
        self.assertFalse(facts._is_heading_leftover(sentence))
        self.assertIsNone(facts._orphan_issue(sentence))


class V7ArchiveReplay(unittest.TestCase):
    def test_v7_archive_zero_new_flags_cleared_are_real_sentences(self):
        _assert_v7_scan(_v7_scan(REPO / "data"))


class V7ArchiveCutoffF1FrozenSnapshot(unittest.TestCase):
    def test_f1_cutoff_date_matches_latest_pre_505_archive_and_floor(self):
        scan = _v7_scan(REPO / "data")
        self.assertGreaterEqual(len(scan.frozen_names), V7_FROZEN_FILE_FLOOR)
        self.assertEqual(len(scan.frozen_names), 118)
        self.assertEqual(V7_FROZEN_CUTOFF_DATE, "2026-12-15")
        self.assertIn(V7_ON_CUTOFF_EDITION, scan.frozen_names)
        self.assertEqual(
            max(_edition_date(name) for name in scan.frozen_names),
            V7_FROZEN_CUTOFF_DATE,
        )
        self.assertTrue(_is_frozen_archive_name(V7_ON_CUTOFF_EDITION))
        self.assertFalse(_is_frozen_archive_name(V7_PLUS_ONE_DAY_EDITION))
        self.assertFalse(_is_frozen_archive_name(V7_CI_REPLAY_EDITION))
        self.assertTrue(_v7_allowlist_applies(f"narrative_editions/{V7_ON_CUTOFF_EDITION}"))
        self.assertFalse(
            _v7_allowlist_applies(f"narrative_editions/{V7_PLUS_ONE_DAY_EDITION}")
        )
        self.assertFalse(
            _v7_allowlist_applies(f"narrative_editions/{V7_CI_REPLAY_EDITION}")
        )
        self.assertFalse(_v7_allowlist_applies("narrative.json"))
        self.assertFalse(_v7_allowlist_applies("narrative_archive.json"))

    def test_f1_on_cutoff_file_is_checked_against_static_allowlist(self):
        with _temp_data_root() as data_root:
            live, _archive, editions = _v7_paths(data_root)
            _inject_dek_sentence(
                editions / V7_ON_CUTOFF_EDITION, V7_LIVE_CLEARED_SENTENCE
            )
            with self.assertRaises(AssertionError) as ctx:
                _assert_v7_scan(_v7_scan(data_root))
            self.assertIn(V7_LIVE_CLEARED_SENTENCE, str(ctx.exception))
            self.assertIn("judged-sentence list", str(ctx.exception))


class V7ArchiveCutoffF3LiveBypass(unittest.TestCase):
    def test_f3_gray_in_live_narrative_json_passes_v7(self):
        with _temp_data_root() as data_root:
            live, _archive, _editions = _v7_paths(data_root)
            _inject_dek_sentence(live, V7_LIVE_CLEARED_SENTENCE)
            _assert_v7_scan(_v7_scan(data_root))

    def test_f3_gray_in_narrative_archive_and_post_cutoff_editions_passes_v7(self):
        with _temp_data_root() as data_root:
            _live, archive, _editions = _v7_paths(data_root)
            _inject_dek_sentence(archive, V7_LIVE_CLEARED_SENTENCE)
            _copy_edition_with_sentence(
                data_root, V7_PLUS_ONE_DAY_EDITION, V7_LIVE_CLEARED_SENTENCE
            )
            _copy_edition_with_sentence(
                data_root, V7_CI_REPLAY_EDITION, V7_LIVE_CLEARED_SENTENCE
            )
            scan = _v7_scan(data_root)
            self.assertNotIn(V7_PLUS_ONE_DAY_EDITION, scan.frozen_names)
            self.assertNotIn(V7_CI_REPLAY_EDITION, scan.frozen_names)
            _assert_v7_scan(scan)


class V7ArchiveCutoffF3NewFlagsGlobal(unittest.TestCase):
    def test_f3_planted_new_flag_in_live_narrative_json_fails_v7(self):
        with _temp_data_root() as data_root:
            live, _archive, _editions = _v7_paths(data_root)
            _inject_dek_sentence(live, V7_PLANTED_NEW_FLAG)
            self.assertIsNone(_base_orphan_issue(V7_PLANTED_NEW_FLAG))
            self.assertFalse(_base_heading_leftover(V7_PLANTED_NEW_FLAG))
            self.assertIsNotNone(_orphan_issue_planted_new_flag(V7_PLANTED_NEW_FLAG))
            self.assertTrue(_heading_leftover_planted_new_flag(V7_PLANTED_NEW_FLAG))
            with self.assertRaises(AssertionError) as ctx:
                _assert_v7_scan(_v7_scan_planted_new_flag(data_root))
            blob = str(ctx.exception)
            self.assertIn(V7_PLANTED_NEW_FLAG, blob)
            self.assertNotIn("judged-sentence list", blob)

    def test_f3_planted_new_flag_in_archive_json_and_post_cutoff_fails_v7(self):
        with _temp_data_root() as data_root:
            _live, archive, _editions = _v7_paths(data_root)
            _inject_dek_sentence(archive, V7_PLANTED_NEW_FLAG)
            _copy_edition_with_sentence(
                data_root, V7_PLUS_ONE_DAY_EDITION, V7_PLANTED_NEW_FLAG
            )
            _copy_edition_with_sentence(
                data_root, V7_CI_REPLAY_EDITION, V7_PLANTED_NEW_FLAG
            )
            with self.assertRaises(AssertionError) as ctx:
                _assert_v7_scan(_v7_scan_planted_new_flag(data_root))
            self.assertIn(V7_PLANTED_NEW_FLAG, str(ctx.exception))

    def test_f3_unapproved_clear_in_pre_cutoff_archive_fails_v7(self):
        with _temp_data_root() as data_root:
            _live, _archive, editions = _v7_paths(data_root)
            _inject_dek_sentence(
                editions / V7_ON_CUTOFF_EDITION, V7_LIVE_CLEARED_SENTENCE
            )
            with self.assertRaises(AssertionError) as ctx:
                _assert_v7_scan(_v7_scan(data_root))
            self.assertIn(V7_LIVE_CLEARED_SENTENCE, str(ctx.exception))
            self.assertIn("judged-sentence list", str(ctx.exception))


class V7ArchiveCutoffF2ZeroNewFlagsGlobal(unittest.TestCase):
    def test_f2_planted_new_flag_in_pre_cutoff_archive_fails_v7(self):
        with _temp_data_root() as data_root:
            _live, _archive, editions = _v7_paths(data_root)
            _inject_dek_sentence(
                editions / V7_ON_CUTOFF_EDITION, V7_PLANTED_NEW_FLAG
            )
            with self.assertRaises(AssertionError) as ctx:
                _assert_v7_scan(_v7_scan_planted_new_flag(data_root))
            self.assertIn(V7_PLANTED_NEW_FLAG, str(ctx.exception))
            self.assertNotIn("judged-sentence list", str(ctx.exception))


class V7ArchiveCutoffF4CallerReplay(unittest.TestCase):
    def test_f4_gray_narrative_json_and_2026_12_17_0200_fails_base_passes_head(self):
        with _temp_data_root() as data_root:
            live, _archive, _editions = _v7_paths(data_root)
            _inject_dek_sentence(live, V7_LIVE_CLEARED_SENTENCE)
            _copy_edition_with_sentence(
                data_root, V7_CI_REPLAY_EDITION, V7_LIVE_CLEARED_SENTENCE
            )
            base = _v7_scan_base_492446d9(data_root)
            unexpected = sorted(base.cleared - V7_CLEARED_SENTENCES)
            with self.assertRaises(AssertionError) as ctx:
                _V7_CHECK.assertEqual(
                    unexpected,
                    [],
                    "newly-cleared leftovers not on the judged-sentence list: "
                    + repr(unexpected),
                )
            self.assertIn(V7_LIVE_CLEARED_SENTENCE, str(ctx.exception))
            self.assertIn("judged-sentence list", str(ctx.exception))
            _assert_v7_scan(_v7_scan(data_root))


@unittest.skipIf(META_OFF, "meta tests off")
class V7ArchiveCutoffF5Mutants(unittest.TestCase):
    def _kill(self, needle: str, replacement: str, killer: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            shutil.copytree(
                REPO / "tools",
                dest / "tools",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".mypy_cache"),
            )
            shutil.copytree(REPO / "data", dest / "data")
            target = dest / "tools" / "tests" / "test_finite_verb_orphan.py"
            original = target.read_text(encoding="utf-8")
            self.assertIn(needle, original)
            mutated = original.replace(needle, replacement, 1)
            self.assertNotEqual(mutated, original, "mutant was a no-op")
            target.write_text(mutated, encoding="utf-8")
            killed = subprocess.run(
                [sys.executable, "-m", "unittest", killer, "-q"],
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
            _assert_killed_by_assertion(killed, killer)

    def test_m1_reinclude_live_narrative_json_in_allowlist_killed_by_f3_positive(self):
        self._kill(
            "_V7_ALLOWLIST_LIVE = False",
            "_V7_ALLOWLIST_LIVE = True",
            "tools.tests.test_finite_verb_orphan."
            "V7ArchiveCutoffF3LiveBypass.test_f3_gray_in_live_narrative_json_passes_v7",
        )

    def test_m2_reinclude_unfrozen_allowlist_killed_by_f3_positive(self):
        self._kill(
            "_V7_ALLOWLIST_UNFROZEN = False",
            "_V7_ALLOWLIST_UNFROZEN = True",
            "tools.tests.test_finite_verb_orphan.V7ArchiveCutoffF3LiveBypass."
            "test_f3_gray_in_narrative_archive_and_post_cutoff_editions_passes_v7",
        )

    def test_m3_drop_live_narrative_json_from_new_flags_killed_by_f3_negative(self):
        self._kill(
            "_V7_NEW_FLAGS_INCLUDE_LIVE = True",
            "_V7_NEW_FLAGS_INCLUDE_LIVE = False",
            "tools.tests.test_finite_verb_orphan.V7ArchiveCutoffF3NewFlagsGlobal."
            "test_f3_planted_new_flag_in_live_narrative_json_fails_v7",
        )

    def test_m4_cutoff_matches_zero_frozen_files_killed_by_f1_floor(self):
        self._kill(
            'V7_FROZEN_CUTOFF_DATE = "2026-12-15"',
            'V7_FROZEN_CUTOFF_DATE = "1900-01-01"',
            "tools.tests.test_finite_verb_orphan.V7ArchiveCutoffF1FrozenSnapshot."
            "test_f1_cutoff_date_matches_latest_pre_505_archive_and_floor",
        )


@unittest.skipIf(META_OFF, "meta tests off")
class V8VerbClassMutants(unittest.TestCase):
    def _kill(self, mutate, killer: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            shutil.copytree(
                REPO / "tools",
                dest / "tools",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".mypy_cache"),
            )
            target = dest / "tools" / "chiefs_narrative" / "facts.py"
            original = target.read_text(encoding="utf-8")
            mutated = mutate(original)
            self.assertNotEqual(mutated, original, "mutant was a no-op")
            target.write_text(mutated, encoding="utf-8")
            killed = subprocess.run(
                [sys.executable, "-m", "unittest", killer, "-q"],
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
            _assert_killed_by_assertion(killed, killer)

    def test_v8_remove_irregular_past_kills_threw_fixture(self):
        def mutate(src: str) -> str:
            return src.replace(
                "threw|ran|caught|took|beat|led|held|kept|fell|",
                "zzzznever|",
                1,
            )

        self._kill(
            mutate,
            "tools.tests.test_finite_verb_orphan.V1FalseFlags.test_v1_mahomes_threw_two_interceptions_clears_both_callers",
        )

    def test_v8_remove_regular_ed_kills_forced_fixture(self):
        def mutate(src: str) -> str:
            return src.replace(
                '_FINITE_REGULAR_ED = re.compile(r"^[a-z]{4,}ed$")',
                '_FINITE_REGULAR_ED = re.compile(r"^(?:)$")',
                1,
            )

        self._kill(
            mutate,
            "tools.tests.test_finite_verb_orphan.V2VerbClasses.test_v2_regular_ed_forced_clears",
        )

    def test_v8_remove_present_s_kills_throws_fixture(self):
        def mutate(src: str) -> str:
            return src.replace(
                r"^(?:throws|hits|runs|stops|drives|looks)$",
                r"^(?:)$",
                1,
            )

        self._kill(
            mutate,
            "tools.tests.test_finite_verb_orphan.V2VerbClasses.test_v2_present_s_throws_clears",
        )

    def test_v8_remove_auxiliary_kills_will_fixture(self):
        def mutate(src: str) -> str:
            return src.replace(
                r"will|would|can|could|should|must|may|might",
                r"zzzznever",
                1,
            )

        self._kill(
            mutate,
            "tools.tests.test_finite_verb_orphan.V2VerbClasses.test_v2_auxiliary_will_clears",
        )

    def test_v8_remove_negated_kills_didnt_fixture(self):
        def mutate(src: str) -> str:
            return src.replace(
                "didn|wasn|weren|isn|aren|hasn|haven|hadn|",
                "zzzznever|",
                1,
            )

        self._kill(
            mutate,
            "tools.tests.test_finite_verb_orphan.V2VerbClasses.test_v2_negated_didnt_ascii_clears",
        )

    def test_v8_widen_throws_without_subject_logic_kills_v3_fixture(self):
        def mutate(src: str) -> str:
            needle = "    tagged = _finite_tokens(sentence)\n"
            self.assertIn(needle, src)
            return src.replace(
                needle,
                "    if re.search(r'\\bthrows\\b', sentence, re.I):\n"
                "        return True\n" + needle,
                1,
            )

        self._kill(
            mutate,
            "tools.tests.test_finite_verb_orphan.V3TrueFragments.test_v3_two_throws_flags_both_callers",
        )

    def test_v8_widen_blitz_as_irregular_kills_v3_fixture(self):
        def mutate(src: str) -> str:
            return src.replace(
                "threw|ran|caught|took|beat|led|held|kept|fell|",
                "threw|ran|caught|took|beat|led|held|kept|fell|blitz|",
                1,
            )

        self._kill(
            mutate,
            "tools.tests.test_finite_verb_orphan.V3TrueFragments.test_v3_third_down_blitz_flags_both_callers",
        )


class B1QuantifierAuxFragments(unittest.TestCase):
    def test_b1_two_can_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Two can."))

    def test_b1_three_will_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Three will."))

    def test_b1_key_may_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Key may."))

    def test_b1_big_can_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Big can."))

    def test_b1_late_will_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Late will."))

    def test_b1_key_must_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Key must."))

    def test_b1_many_could_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Many could."))

    def test_b1_two_should_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Two should."))

    def test_b1_blitz_can_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Blitz can."))

    def test_b1_few_did_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Few did."))

    def test_b1_several_might_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Several might."))

    def test_b1_two_did_not_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Two did not."))

    def test_b1_two_cant_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Two can't."))

    def test_b1_three_didnt_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Three didn't."))

    def test_b1_big_isnt_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Big isn't."))

    def test_b1_no_can_do_flags_both_callers(self):
        self.assertTrue(_flags_fragment("No can do."))

    def test_b1_both_can_be_true_clears(self):
        self.assertTrue(_clears("Both can be true."))

    def test_b1_indianapolis_will_clears(self):
        self.assertTrue(_clears("Indianapolis will."))

    def test_b1_he_didnt_clears(self):
        self.assertTrue(_clears("He didn't."))

    def test_b1_they_cant_clears(self):
        self.assertTrue(_clears("They can't."))


@unittest.skipIf(META_OFF, "meta tests off")
class B1QuantifierAuxMutants(unittest.TestCase):
    def test_b1_restore_aux_quantifier_bypass_kills_two_can(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            shutil.copytree(
                REPO / "tools",
                dest / "tools",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".mypy_cache"),
            )
            target = dest / "tools" / "chiefs_narrative" / "facts.py"
            original = target.read_text(encoding="utf-8")
            needle = (
                "        # QUANTIFIER_GUARD: all classes including aux/neg\n"
                "        if _quantifier_blocks_verb(tokens, idx):\n"
                "            continue\n"
            )
            replacement = (
                "        # QUANTIFIER_GUARD: all classes including aux/neg\n"
                "        if not is_aux and not is_neg and _quantifier_blocks_verb("
                "tokens, idx):\n"
                "            continue\n"
            )
            self.assertIn(needle, original)
            target.write_text(original.replace(needle, replacement, 1), encoding="utf-8")
            killer = (
                "tools.tests.test_finite_verb_orphan."
                "B1QuantifierAuxFragments.test_b1_two_can_flags_both_callers"
            )
            killed = subprocess.run(
                [sys.executable, "-m", "unittest", killer, "-q"],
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
            _assert_killed_by_assertion(killed, killer)


class B2UnpunctuatedWh(unittest.TestCase):
    def test_b2_what_changed_after_monday_flags_both_callers(self):
        self.assertTrue(_flags_fragment("What changed after Monday"))

    def test_b2_why_did_the_p_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Why did the P"))

    def test_b2_what_went_wrong_flags_both_callers(self):
        self.assertTrue(_flags_fragment("What went wrong"))

    def test_b2_who_got_hurt_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Who got hurt"))

    def test_b2_why_did_the_chiefs_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Why did the Chiefs"))

    def test_b2_what_changed_after_monday_question_clears(self):
        self.assertTrue(_clears("What changed after Monday?"))

    def test_b2_why_did_the_chiefs_blitz_question_clears(self):
        self.assertTrue(_clears("Why did the Chiefs blitz?"))


@unittest.skipIf(META_OFF, "meta tests off")
class B2UnpunctuatedWhMutants(unittest.TestCase):
    def test_b2_remove_unpunctuated_wh_guard_kills_what_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            shutil.copytree(
                REPO / "tools",
                dest / "tools",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".mypy_cache"),
            )
            target = dest / "tools" / "chiefs_narrative" / "facts.py"
            original = target.read_text(encoding="utf-8")
            needle = (
                "    if _is_unpunctuated_wh(sentence):\n"
                "        return bool(_ORPHAN_VERB.search(sentence))\n"
            )
            self.assertIn(needle, original)
            target.write_text(original.replace(needle, "", 1), encoding="utf-8")
            killer = (
                "tools.tests.test_finite_verb_orphan."
                "B2UnpunctuatedWh.test_b2_what_changed_after_monday_flags_both_callers"
            )
            killed = subprocess.run(
                [sys.executable, "-m", "unittest", killer, "-q"],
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
            _assert_killed_by_assertion(killed, killer)


class N2TerminalLeft(unittest.TestCase):
    def test_n2_time_left_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Time left."))

    def test_n2_seconds_left_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Seconds left."))

    def test_n2_mahomes_left_flags_both_callers(self):
        self.assertTrue(_flags_fragment("Mahomes left."))


@unittest.skipIf(META_OFF, "meta tests off")
class N2TerminalLeftMutants(unittest.TestCase):
    def test_n2_allow_terminal_left_kills_time_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            shutil.copytree(
                REPO / "tools",
                dest / "tools",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".mypy_cache"),
            )
            target = dest / "tools" / "chiefs_narrative" / "facts.py"
            original = target.read_text(encoding="utf-8")
            needle = (
                "    # TERMINAL_LEFT: never a finite verb\n"
                "    if idx >= len(tokens) - 1:\n"
                "        return False\n"
            )
            replacement = (
                "    # TERMINAL_LEFT: never a finite verb\n"
                "    if idx >= len(tokens) - 1:\n"
                "        return True\n"
            )
            self.assertIn(needle, original)
            target.write_text(original.replace(needle, replacement, 1), encoding="utf-8")
            killer = "tools.tests.test_finite_verb_orphan.N2TerminalLeft"
            killed = subprocess.run(
                [sys.executable, "-m", "unittest", killer, "-q"],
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
            _assert_killed_by_assertion(killed, killer)


if __name__ == "__main__":
    unittest.main()
