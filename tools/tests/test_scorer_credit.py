"""Karen frozen list: scorer credit (sha256 a2a22300). PR 1 only."""
from __future__ import annotations

import copy
import inspect
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock
from pathlib import Path
from unittest.mock import Mock

from tools.chiefs_narrative import (
    collect,
    facts,
    generate,
    known_errors,
    odds,
    phase,
    prompts,
    providers,
)
from tools.tests import archive_replay
from tools.tests.archive_replay import load_recap

_CAMP_PHASE = {
    "type": "training-camp",
    "label": "Training Camp",
    "mode": "camp",
    "edition": "Test Camp Edition",
}
_NEXT = [{"opponent": "Denver Broncos", "homeAway": "home", "week": 1}]

FIXTURES = Path(__file__).resolve().parent / "fixtures"
A_PLAYS = json.loads(
    (FIXTURES / "espn_scoring_plays_a_rows.json").read_text(encoding="utf-8")
)
D_SENTS = json.loads(
    (FIXTURES / "scorer_credit_d_sentences.json").read_text(encoding="utf-8")
)
CIN_SUMMARY = json.loads(
    (FIXTURES / "espn_401873119_summary_slim.json").read_text(encoding="utf-8")
)

A1_NAMES = [
    "Eddy Pineiro",
    "Justin Tucker",
    "Eddy Pineiro",
    "Justin Tucker",
    "Rashee Rice",
    "Eddy Pineiro",
    "Kenneth Walker III",
]
A2_NAMES = [
    "Eli Raridon",
    "Kenneth Walker III",
    "Andy Borregales",
    "Kenneth Walker III",
    "Andy Borregales",
    "Justin Tucker",
    "Justin Tucker",
    "Andy Borregales",
    "Hunter Henry",
]
C4_MATCHED = [
    "Tyler Warren",
    "Harrison Butker",
    "Travis Kelce",
    "Spencer Shrader",
    "Spencer Shrader",
    "Xavier Worthy",
    "Jonathan Taylor",
    "Jalen Royals",
]
C6_NAMES = [
    "Kenneth Walker III",
    "Ollie Gordon II",
    "Kenneth Walker III",
    "Riley Patterson",
    "Harrison Butker",
    "Travis Kelce",
]

LAST_SF = {
    "id": "401873153",
    "completed": True,
    "kcScore": 20,
    "oppScore": 9,
    "opponent": "San Francisco 49ers",
    "opponentAbbr": "SF",
}
LAST_NE = {
    "id": "401873139",
    "completed": True,
    "kcScore": 20,
    "oppScore": 23,
    "opponent": "New England Patriots",
    "opponentAbbr": "NE",
}
LAST_CIN = {
    "id": "401873119",
    "completed": True,
    "kcScore": 20,
    "oppScore": 30,
    "opponent": "Cincinnati Bengals",
    "opponentAbbr": "CIN",
}
LAST_IND = {
    "id": "401872945",
    "completed": True,
    "kcScore": 33,
    "oppScore": 30,
    "opponent": "Indianapolis Colts",
    "opponentAbbr": "IND",
}
LAST_LV = {
    "id": "401872976",
    "completed": True,
    "kcScore": 30,
    "oppScore": 27,
    "opponent": "Las Vegas Raiders",
    "opponentAbbr": "LV",
}
CUTOFF = datetime(2026, 12, 30, 9, 52, 24, tzinfo=timezone.utc)

F16_RANGES = (("a", 9), ("b", 11), ("c", 39), ("d", 12), ("e", 15))


def _d(row_id: str) -> str:
    return D_SENTS[row_id]["sentence"]


def _review(last: dict, *sentences: str, **fields) -> dict:
    review = {
        "opponent": last.get("opponent") or "",
        "result": "W",
        "score": f"KC {last.get('kcScore')}–{last.get('oppScore')}",
        "lede": sentences[0] if sentences else "Kansas City played.",
        "analysis": [{"body": sentence} for sentence in sentences],
    }
    review.update(fields)
    payload = {"lastGameReview": review}
    return payload


def _unknown(issues: list[str]) -> list[str]:
    return [item for item in issues if "unknown-scorer" in item]


def _enabled_review(narrative, last, recap):
    return facts.check_review(narrative, last, recap, changed=True)


def _athletes_only(play: dict) -> str:
    athletes = play.get("athletesInvolved") or []
    names = [
        (a.get("displayName") or "").strip()
        for a in athletes
        if isinstance(a, dict) and (a.get("displayName") or "").strip()
    ]
    if not names:
        return ""
    typ = collect._play_type(play).lower()
    if "pass" in typ and len(names) >= 2:
        return names[1]
    return names[0]


def _fg_pass_rush_only(text: str) -> str:
    primary = collect._primary_scoring_text(text)
    match = __import__("re").search(
        r"^(.+?)\s+(?:\d+\s+Yd\s+)?(?:Field Goal|pass\b|Rush\b)",
        primary,
        __import__("re").I,
    )
    return collect._clean_scorer_name(match.group(1)) if match else ""


def _resolve_by_index(recap: dict | None) -> dict:
    out = copy.deepcopy(recap) if isinstance(recap, dict) else {}
    plays = out.get("scoringPlays") or []
    lines = [
        collect.parse_scoring_line(line)
        for line in (out.get("scoring") or [])
        if isinstance(line, str)
    ]
    for index, play in enumerate(plays):
        if not isinstance(play, dict):
            continue
        if (play.get("player") or "").strip():
            continue
        if index < len(lines) and lines[index]:
            play["player"] = lines[index].get("player") or ""
        else:
            play["player"] = play.get("player") or ""
    return out


# New editions after this cutoff must not move the frozen e7 baseline.
# Editions whose slug date is on or before the cutoff stay in the census.
E7_CENSUS_CUTOFF = "2026-12-30"
_E7_PR563_REF = "origin/cursor/salvage-2026-12-31-1815-03d7"
_E7_PR563_PATH = "data/narrative_editions/2026-12-31-1815.json"
_REPO_ROOT = Path(__file__).resolve().parents[2]


def e7_edition_stamp(name: str) -> datetime:
    """Parse YYYY-MM-DD-HHMM from an edition filename. Fail loudly on junk."""
    stem = Path(name).stem
    try:
        return datetime.strptime(stem, "%Y-%m-%d-%H%M")
    except ValueError as exc:
        raise ValueError(f"unparseable e7 census slug: {name}") from exc


def e7_in_frozen_census(name: str) -> bool:
    cutoff = datetime.strptime(E7_CENSUS_CUTOFF, "%Y-%m-%d").date()
    return e7_edition_stamp(name).date() <= cutoff


def _e7_pr563_edition_json() -> str:
    spec = f"{_E7_PR563_REF}:{_E7_PR563_PATH}"
    try:
        return subprocess.check_output(["git", "show", spec], cwd=_REPO_ROOT, text=True)
    except subprocess.CalledProcessError:
        subprocess.check_call(
            [
                "git",
                "fetch",
                "--no-tags",
                "--depth=1",
                "origin",
                "cursor/salvage-2026-12-31-1815-03d7",
            ],
            cwd=_REPO_ROOT,
        )
        return subprocess.check_output(["git", "show", spec], cwd=_REPO_ROOT, text=True)


def _e7_donor_edition_json() -> str:
    return (_REPO_ROOT / "data/narrative_editions/2026-12-30-0952.json").read_text(
        encoding="utf-8"
    )


@contextmanager
def _e7_edition_overlay(*, tracked=None, untracked=None, deleted=None):
    """Temp copy of on-disk editions. Does not mutate the repo working tree."""
    tracked = dict(tracked or {})
    untracked = dict(untracked or {})
    deleted = set(deleted or ())
    editions_root = Path(archive_replay.EDITIONS)
    if not editions_root.is_absolute():
        editions_root = (_REPO_ROOT / editions_root).resolve()
    orig_committed = set(archive_replay.committed_edition_names())
    names = (orig_committed - deleted) | set(tracked)
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        for name in orig_committed - deleted:
            if name in tracked:
                continue
            shutil.copy2(editions_root / name, dest / name)
        for name, body in tracked.items():
            (dest / name).write_text(body, encoding="utf-8")
        for name, body in untracked.items():
            (dest / name).write_text(body, encoding="utf-8")
        with mock.patch.object(archive_replay, "EDITIONS", dest), mock.patch.object(
            archive_replay, "committed_edition_names", lambda: set(names)
        ):
            yield dest


class FrozenScorerCredit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sf = load_recap("401873153")
        cls.ne = load_recap("401873139")
        cls.ind = load_recap("401872945")
        cls.lv = load_recap("401872976")
        cls.mia = load_recap("401872952")
        cls.lv5 = json.loads(
            (FIXTURES / "espn_lv5_synthetic_recap.json").read_text(encoding="utf-8")
        )
        cls.cin = collect.recap_from_summary(CIN_SUMMARY, "401873119")
        cls.raw_sf = A_PLAYS["A1"]["plays"]
        cls.raw_ne = A_PLAYS["A2"]["plays"]
        assert cls.sf.get("scoringPlays")
        assert cls.cin.get("scoringPlays")
        assert cls.cin.get("oppAbbr") == "CIN"
        names = [name for name in dir(cls) if name.startswith("test_")]
        missing = []
        for prefix, last in (
            ("a", 47),
            ("b", 5),
            ("c", 12),
            ("d", 32),
            ("e", 11),
            ("f", 16),
        ):
            for number in range(1, last + 1):
                if prefix == "f" and number in (14, 15):
                    continue  # deleted PR-scope behind/allowlist gates
                pat = re.compile(rf"^test_{prefix}{number}(?:_|$)")
                if not any(pat.match(name) for name in names):
                    missing.append(f"{prefix.upper()}{number}")
        for number in range(1, 6):
            pat = re.compile(rf"^test_g{number}(?:_|$)")
            if not any(pat.match(name) for name in names):
                missing.append(f"G-{number}")
        if missing:
            raise AssertionError(f"frozen rows missing named tests: {missing}")

    def _players(self, plays) -> list[str]:
        return [collect._play_player(play) for play in plays]

    def _row_play(self, row_id: str) -> dict:
        return A_PLAYS[row_id]["play"]

    # --- A live collector -------------------------------------------------

    def test_a1_raw_sf_seven_scorers(self):
        rows = collect.parse_scoring_plays(self.raw_sf, kc_home=True)
        self.assertEqual([row["player"] for row in rows], A1_NAMES)

    def test_a2_raw_ne_nine_scorers(self):
        rows = collect.parse_scoring_plays(self.raw_ne, kc_home=True)
        self.assertEqual([row["player"] for row in rows], A2_NAMES)

    def test_a3_passing_td_receiver_not_passer_or_kicker(self):
        name = collect._play_player(self._row_play("A3"))
        self.assertEqual(name, "Rashee Rice")
        self.assertNotEqual(name, "Patrick Mahomes")
        self.assertNotEqual(name, "Justin Tucker")

    def test_a4_rushing_td(self):
        self.assertEqual(collect._play_player(self._row_play("A4")), "Kenneth Walker III")

    def test_a5_field_goal(self):
        self.assertEqual(collect._play_player(self._row_play("A5")), "Justin Tucker")

    def test_a6_trailing_space_not_in_name(self):
        name = collect._play_player(self._row_play("A6"))
        self.assertEqual(name, "Andy Borregales")
        self.assertFalse(name.endswith(" "))

    def test_a7_suffix_iii(self):
        self.assertEqual(collect._play_player(self._row_play("A7")), "Kenneth Walker III")

    def test_a8_suffix_jr(self):
        self.assertEqual(collect._play_player(self._row_play("A8")), "Brian Thomas Jr.")

    def test_a9_suffix_ii(self):
        self.assertEqual(collect._play_player(self._row_play("A9")), "Ollie Gordon II")

    def test_a10_suffix_sr(self):
        self.assertEqual(
            collect._play_player(self._row_play("A10")), "Anthony Richardson Sr."
        )

    def test_a11_hyphen(self):
        self.assertEqual(
            collect._play_player(self._row_play("A11")), "Jaxon Smith-Njigba"
        )

    def test_a12_apostrophe_kaimi(self):
        self.assertEqual(collect._play_player(self._row_play("A12")), "Ka'imi Fairbairn")

    def test_a13_apostrophe_wandale(self):
        self.assertEqual(
            collect._play_player(self._row_play("A13")), "Wan'Dale Robinson"
        )

    def test_a14_multi_word_st_brown(self):
        self.assertEqual(collect._play_player(self._row_play("A14")), "Amon-Ra St. Brown")

    def test_a15_initial_plus_multi_word(self):
        self.assertEqual(
            collect._play_player(self._row_play("A15")), "J. Michael Sturdivant"
        )

    def test_a16_initials(self):
        self.assertEqual(collect._play_player(self._row_play("A16")), "B.T. Potter")

    def test_a17_initials_on_return(self):
        self.assertEqual(collect._play_player(self._row_play("A17")), "D.J. Reed")

    def test_a18_run_wording(self):
        self.assertEqual(collect._play_player(self._row_play("A18")), "Ollie Gordon II")

    def test_a19_interception_return(self):
        self.assertEqual(collect._play_player(self._row_play("A19")), "Rayuan Lane III")

    def test_a20_type_label_ignored(self):
        play = self._row_play("A20")
        self.assertIn("Fumble Recovery", (play.get("type") or {}).get("text") or "")
        self.assertEqual(collect._play_player(play), "Jaden Dugger")

    def test_a21_fumble_return(self):
        self.assertEqual(collect._play_player(self._row_play("A21")), "Denzel Ward")

    def test_a22_type_says_kickoff_text_fumble_return(self):
        play = self._row_play("A22")
        self.assertEqual((play.get("type") or {}).get("text"), "Kickoff")
        self.assertEqual(collect._play_player(play), "Jordan Magee")

    def test_a23_fumble_recovery_end_zone_no_yards(self):
        self.assertEqual(
            collect._play_player(self._row_play("A23")), "Dexter Lawrence II"
        )

    def test_a24_tj_watt_recovery(self):
        self.assertEqual(collect._play_player(self._row_play("A24")), "T.J. Watt")

    def test_a25_zero_yd_fumble_recovery(self):
        self.assertEqual(collect._play_player(self._row_play("A25")), "James Mitchell")

    def test_a26_kickoff_return(self):
        self.assertEqual(collect._play_player(self._row_play("A26")), "Myles Price")

    def test_a27_punt_return(self):
        self.assertEqual(collect._play_player(self._row_play("A27")), "Xavier Gipson")

    def test_a28_blocked_punt_return(self):
        self.assertEqual(collect._play_player(self._row_play("A28")), "Oluwafemi Oladejo")

    def test_a29_blocked_fg_return(self):
        self.assertEqual(collect._play_player(self._row_play("A29")), "Donte Jackson")

    def test_a30_player_safety(self):
        self.assertEqual(collect._play_player(self._row_play("A30")), "Alex Singleton")

    def test_a31_player_safety_suffix(self):
        self.assertEqual(
            collect._play_player(self._row_play("A31")), "Demetrius Knight Jr."
        )

    def test_a32_sack_safety_defender(self):
        name = collect._play_player(self._row_play("A32"))
        self.assertEqual(name, "Will Anderson Jr.")
        self.assertNotEqual(name, "Daniel Jones")

    def test_a33_sack_safety_zadarius(self):
        name = collect._play_player(self._row_play("A33"))
        self.assertEqual(name, "Za'Darius Smith")
        self.assertNotEqual(name, "Jared Goff")

    def test_a34_team_safety_empty(self):
        self.assertEqual(collect._play_player(self._row_play("A34")), "")

    def test_a35_team_safety_wrong_type_empty(self):
        play = self._row_play("A35")
        self.assertEqual((play.get("type") or {}).get("text"), "Pass Incompletion")
        self.assertEqual(collect._play_player(play), "")

    def test_a36_lateral_credits_player_after_lateral_to(self):
        name = collect._play_player(self._row_play("A36"))
        self.assertEqual(name, "Deebo Samuel")
        self.assertNotEqual(name, "Brock Purdy")
        self.assertNotEqual(name, "Mike Evans")

    def test_a37_abbreviated_pbp_not_kicker(self):
        name = collect._play_player(self._row_play("A37"))
        self.assertIn(name, ("", "J.Gibbs"))
        self.assertNotEqual(name, "J.Bates")

    def test_a38_two_point_pass_good_credits_td_scorer(self):
        name = collect._play_player(self._row_play("A38"))
        self.assertEqual(name, "Brock Bowers")
        self.assertNotEqual(name, "Cody White")
        self.assertNotEqual(name, "Kirk Cousins")

    def test_a39_two_point_run_good(self):
        self.assertEqual(collect._play_player(self._row_play("A39")), "Rome Odunze")

    def test_a40_failed_two_point(self):
        self.assertEqual(collect._play_player(self._row_play("A40")), "Kenneth Walker III")

    def test_a41_failed_pat_not_kicker(self):
        name = collect._play_player(self._row_play("A41"))
        self.assertEqual(name, "Emmett Johnson")
        self.assertNotEqual(name, "Harrison Butker")

    def test_a42_blocked_pat(self):
        self.assertEqual(collect._play_player(self._row_play("A42")), "Drake London")

    def test_a43_later_defensive_conversion_lateral_ignored(self):
        self.assertEqual(collect._play_player(self._row_play("A43")), "Ted Hurst III")

    def test_a44_defensive_conversion_row(self):
        name = collect._play_player(self._row_play("A44"))
        self.assertIn(name, ("Zyon McCollum", ""))
        self.assertNotEqual(name, "Baker Mayfield")

    def test_a45_missing_text_synthetic(self):
        self.assertEqual(collect._play_player({"text": ""}), "")
        self.assertEqual(collect._play_player({}), "")

    def test_a46_malformed_no_name_synthetic(self):
        self.assertEqual(collect.parse_scorer_from_text("43 Yd Field Goal"), "")

    def test_a47_malformed_no_scoring_phrase_synthetic(self):
        self.assertEqual(collect.parse_scorer_from_text("Justin Tucker 43 Yd"), "")

    # --- B athletesInvolved -----------------------------------------------

    def test_b1_absent_athletes_uses_text(self):
        play = self._row_play("A5")
        self.assertNotIn("athletesInvolved", play)
        self.assertEqual(collect._play_player(play), "Justin Tucker")

    def test_b2_athletes_pass_receiver_synthetic(self):
        play = {
            "type": {"text": "Passing Touchdown"},
            "athletesInvolved": [
                {"displayName": "Patrick Mahomes"},
                {"displayName": "Rashee Rice"},
            ],
        }
        self.assertEqual(collect._play_player(play), "Rashee Rice")

    def test_b3_athletes_non_pass_one_name_synthetic(self):
        play = {
            "type": {"text": "Rushing Touchdown"},
            "athletesInvolved": [{"displayName": "Kenneth Walker III"}],
            "text": "Someone Else 1 Yd Rush",
        }
        self.assertEqual(collect._play_player(play), "Kenneth Walker III")

    def test_b4_athletes_win_over_conflicting_text_synthetic(self):
        play = {
            "type": {"text": "Field Goal Good"},
            "athletesInvolved": [{"displayName": "Eddy Pineiro"}],
            "text": "Justin Tucker 43 Yd Field Goal",
        }
        self.assertEqual(collect._play_player(play), "Eddy Pineiro")

    def test_b5_empty_athletes_falls_back_to_text_synthetic(self):
        play = {
            "athletesInvolved": [],
            "text": "Justin Tucker 43 Yd Field Goal",
        }
        self.assertEqual(collect._play_player(play), "Justin Tucker")

    # --- C stored recaps / prompts ----------------------------------------

    def _format_names(self, recap) -> tuple[list[str], list[str]]:
        resolved = collect.resolve_recap_scorers(recap)
        plays = resolved.get("scoringPlays") or []
        listed = [prompts._format_scoring_play(play) for play in plays]
        table = prompts._format_scoring_table(plays)
        return listed, table

    def test_c1_f_sf_formatters_use_a1_names(self):
        listed, table = self._format_names(self.sf)
        blob = "\n".join(listed + table)
        for name in A1_NAMES:
            self.assertIn(name, blob)
        self.assertNotIn("unknown", blob.lower())
        self.assertIn("Justin Tucker", listed[1])
        self.assertIn("Justin Tucker", listed[3])
        self.assertIn("Rashee Rice", listed[4])
        self.assertIn("Kenneth Walker III", listed[6])

    def test_c2_f_ne_formatters_use_a2_names(self):
        listed, table = self._format_names(self.ne)
        blob = "\n".join(listed + table)
        for name in A2_NAMES:
            self.assertIn(name, blob)
        self.assertNotIn("unknown", blob.lower())

    def test_c3_prefix_team_excluded(self):
        resolved = collect.resolve_recap_scorers(self.sf)
        play = resolved["scoringPlays"][1]
        self.assertEqual(play["player"], "Justin Tucker")
        self.assertNotIn("KC", play["player"])
        line = (self.sf.get("scoring") or [])[1]
        self.assertIn("Q2 11:13", line)
        self.assertIn("KC", line)

    def test_c4_ind_truncated_scoring_unmatched_stay_empty(self):
        resolved = collect.resolve_recap_scorers(self.ind)
        names = [play.get("player") or "" for play in resolved["scoringPlays"]]
        self.assertEqual(names[:8], C4_MATCHED)
        self.assertEqual(names[8:], ["", "", "", "", ""])
        clocks = [play.get("clock") for play in resolved["scoringPlays"][8:]]
        self.assertEqual(clocks, ["14:15", "5:37", "5:09", "3:11", "0:00"])

    def test_c5_lv_truncated_scoring(self):
        resolved = collect.resolve_recap_scorers(self.lv)
        names = [play.get("player") or "" for play in resolved["scoringPlays"]]
        self.assertEqual(len(names), 11)
        self.assertTrue(all(names[:8]))
        self.assertEqual(names[8:], ["", "", ""])
        clocks = [play.get("clock") for play in resolved["scoringPlays"][8:]]
        self.assertEqual(clocks, ["3:21", "3:02", "1:46"])

    def test_c6_mia_keeps_stored_names(self):
        self.assertNotIn("scoring", self.mia)
        resolved = collect.resolve_recap_scorers(self.mia)
        names = [play.get("player") for play in resolved["scoringPlays"]]
        self.assertEqual(names, C6_NAMES)

    def test_c7_lv5_synthetic_stays_empty(self):
        resolved = collect.resolve_recap_scorers(self.lv5)
        names = [play.get("player") or "" for play in resolved["scoringPlays"]]
        self.assertTrue(all(name == "" for name in names))
        listed, table = self._format_names(self.lv5)
        self.assertTrue(any("unknown" in line for line in listed + table))

    def test_c8_nonempty_player_wins_over_scoring_synthetic(self):
        recap = {
            "scoringPlays": [
                {
                    "quarter": 2,
                    "clock": "11:13",
                    "type": "FG",
                    "player": "Harrison Butker",
                    "yards": 43,
                    "team": "KC",
                }
            ],
            "scoring": ["Q2 11:13 — KC Justin Tucker 43 Yd Field Goal"],
        }
        resolved = collect.resolve_recap_scorers(recap)
        self.assertEqual(resolved["scoringPlays"][0]["player"], "Harrison Butker")
        self.assertEqual(recap["scoringPlays"][0]["player"], "Harrison Butker")

    def test_c9_team_mismatch_does_not_fill(self):
        recap = {
            "scoringPlays": [
                {
                    "quarter": 2,
                    "clock": "11:13",
                    "type": "FG",
                    "player": "",
                    "yards": 43,
                    "team": "KC",
                }
            ],
            "scoring": ["Q2 11:13 — SF Eddy Pineiro 21 Yd Field Goal"],
        }
        resolved = collect.resolve_recap_scorers(recap)
        self.assertEqual(resolved["scoringPlays"][0]["player"], "")

    def test_c9_reordered_scoring_lines_still_match_quarter_clock_team(self):
        recap = {
            "scoringPlays": [
                {
                    "quarter": 1,
                    "clock": "8:13",
                    "type": "FG",
                    "player": "",
                    "yards": 21,
                    "team": "SF",
                },
                {
                    "quarter": 2,
                    "clock": "11:13",
                    "type": "FG",
                    "player": "",
                    "yards": 43,
                    "team": "KC",
                },
            ],
            "scoring": [
                "Q2 11:13 — KC Justin Tucker 43 Yd Field Goal",
                "Q1 8:13 — SF Eddy Pineiro 21 Yd Field Goal",
            ],
        }
        resolved = collect.resolve_recap_scorers(recap)
        self.assertEqual(
            [play["player"] for play in resolved["scoringPlays"]],
            ["Eddy Pineiro", "Justin Tucker"],
        )

    def test_c10_duplicate_quarter_clock_team_conflict_stays_empty(self):
        recap = {
            "scoringPlays": [
                {
                    "quarter": 2,
                    "clock": "11:13",
                    "type": "FG",
                    "player": "",
                    "yards": 43,
                    "team": "KC",
                }
            ],
            "scoring": [
                "Q2 11:13 — KC Justin Tucker 43 Yd Field Goal",
                "Q2 11:13 — KC Harrison Butker 43 Yd Field Goal",
            ],
        }
        resolved = collect.resolve_recap_scorers(recap)
        self.assertEqual(resolved["scoringPlays"][0]["player"], "")

    def test_c10_duplicate_same_name_fills(self):
        recap = {
            "scoringPlays": [
                {
                    "quarter": 2,
                    "clock": "11:13",
                    "type": "FG",
                    "player": "",
                    "yards": 43,
                    "team": "KC",
                }
            ],
            "scoring": [
                "Q2 11:13 — KC Justin Tucker 43 Yd Field Goal",
                "Q2 11:13 — KC Justin Tucker 43 Yd Field Goal",
            ],
        }
        resolved = collect.resolve_recap_scorers(recap)
        self.assertEqual(resolved["scoringPlays"][0]["player"], "Justin Tucker")

    def test_c11_allowed_facts_via_last_game_brief_f_sf(self):
        text = prompts._last_game_brief(
            {"lastGameRecap": self.sf, "roster": []},
            {"lastGame": LAST_SF, "type": "regular"},
        )
        self.assertIn("SCORING PLAYS IN ORDER", text)
        for name in A1_NAMES:
            self.assertIn(name, text)

    def test_c12_last_game_brief_list_and_table_f_sf(self):
        text = prompts._last_game_brief(
            {"lastGameRecap": self.sf, "roster": []},
            {"lastGame": LAST_SF, "type": "regular"},
        )
        self.assertIn("SCORING PLAYS (ESPN", text)
        self.assertIn("SCORING TABLE", text)
        for name in A1_NAMES:
            self.assertIn(name, text)
        self.assertNotIn("unknown", text.lower())

    # --- D unknown-scorer check -------------------------------------------

    def _flag(self, sentence: str, recap, last, **fields) -> list[str]:
        return _unknown(
            _enabled_review(_review(last, sentence, **fields), last, recap)
        )

    def test_d1_ed550_analysis_unknown_kickers(self):
        issues = self._flag(_d("D1"), self.sf, LAST_SF)
        self.assertTrue(issues, issues)
        self.assertTrue(any(_d("D1") in item for item in issues), issues)

    def test_d2_ed550_gameplan_uncredited(self):
        self.assertTrue(self._flag(_d("D2"), self.sf, LAST_SF))

    def test_d3_ed550_matchups_unknown_kickers(self):
        self.assertTrue(self._flag(_d("D3"), self.sf, LAST_SF))

    def test_d4_ed550_coaching_unknown_kickers(self):
        self.assertTrue(self._flag(_d("D4"), self.sf, LAST_SF))

    def test_d5_544_storyline_unassigned(self):
        self.assertTrue(self._flag(_d("D5"), self.sf, LAST_SF))

    def test_d6_544_matchups_unassigned_table(self):
        self.assertTrue(self._flag(_d("D6"), self.sf, LAST_SF))

    def test_d7_544_debates_table_does_not_name(self):
        self.assertTrue(self._flag(_d("D7"), self.sf, LAST_SF))

    def test_d8_546_takeaways_unnamed(self):
        self.assertTrue(self._flag(_d("D8"), self.sf, LAST_SF))

    def test_d9_546_workon_unknown_credit(self):
        self.assertTrue(self._flag(_d("D9"), self.sf, LAST_SF))

    def test_d10_546_matchups_without_kicker(self):
        self.assertTrue(self._flag(_d("D10"), self.sf, LAST_SF))

    def test_d11_531_thinkabout_unnamed_ne(self):
        self.assertTrue(self._flag(_d("D11"), self.ne, LAST_NE))

    def test_d12_531_gameplan_not_confirmed_by_name(self):
        self.assertTrue(self._flag(_d("D12"), self.ne, LAST_NE))

    def test_d13_531_matchups_does_not_name(self):
        self.assertTrue(self._flag(_d("D13"), self.ne, LAST_NE))

    def test_d14_518_storyline_wire_cin(self):
        self.assertTrue(self._flag(_d("D14"), self.cin, LAST_CIN))

    def test_d15_518_analysis_21_yards_unknown(self):
        self.assertTrue(self._flag(_d("D15"), self.cin, LAST_CIN))

    def test_d16_518_workon_unknown_kicker_rows(self):
        self.assertTrue(self._flag(_d("D16"), self.cin, LAST_CIN))

    def test_d17_518_matchups_without_naming(self):
        self.assertTrue(self._flag(_d("D17"), self.cin, LAST_CIN))

    def test_d18_518_personnel_unnamed_paycor(self):
        self.assertTrue(self._flag(_d("D18"), self.cin, LAST_CIN))

    def test_d19_518_debates_unnamed_in_wire(self):
        self.assertTrue(self._flag(_d("D19"), self.cin, LAST_CIN))

    def test_d20_published_0955_unnamed_field_goals(self):
        self.assertTrue(self._flag(_d("D20"), self.cin, LAST_CIN))

    def test_d21_named_make_no_flag(self):
        self.assertEqual(
            self._flag("Justin Tucker made the 43-yard field goal.", self.sf, LAST_SF),
            [],
        )

    def test_d22_future_paycor_kicker_no_flag(self):
        self.assertEqual(self._flag(_d("D22"), self.cin, LAST_CIN), [])

    def test_d23_future_dec_13_kicker_no_flag(self):
        self.assertEqual(self._flag(_d("D23"), self.cin, LAST_CIN), [])

    def test_d24_unnamed_injury_players_no_flag(self):
        payload = _review(LAST_SF, "Kansas City beat San Francisco.")
        payload["injuries"] = [{"player": _d("D24"), "status": "PUP"}]
        issues = _unknown(_enabled_review(payload, LAST_SF, self.sf))
        self.assertEqual(issues, [])

    def test_d25_unnamed_defenders_no_flag(self):
        self.assertEqual(self._flag(_d("D25"), self.sf, LAST_SF), [])

    def test_d26_unknown_packet_not_scorer(self):
        self.assertEqual(self._flag(_d("D26"), self.cin, LAST_CIN), [])
        self.assertTrue(self._flag(_d("D20"), self.cin, LAST_CIN))

    def test_d27_editor_notes_out_of_scope(self):
        payload = _review(LAST_SF, "Kansas City beat San Francisco.")
        payload["editorNotes"] = [_d("D27")]
        issues = _unknown(_enabled_review(payload, LAST_SF, self.sf))
        self.assertEqual(issues, [])

    def test_d28_unresolved_play_no_flag(self):
        self.assertEqual(
            self._flag(
                "The Q4 14:15 score is listed with an unknown scorer.",
                self.ind,
                LAST_IND,
            ),
            [],
        )
        self.assertEqual(
            self._flag(
                "The scoring table lists unknown scorers.",
                self.lv5,
                LAST_LV,
            ),
            [],
        )
        safety = {
            "scoringPlays": [
                {
                    "quarter": 2,
                    "clock": "1:13",
                    "type": "Safety",
                    "player": "",
                    "team": "DET",
                    "yards": None,
                }
            ],
            "scoring": ["Q2 1:13 — DET Team Safety"],
        }
        self.assertEqual(
            self._flag(
                "The Team Safety is listed with an unknown scorer.",
                safety,
                LAST_SF,
            ),
            [],
        )

    def test_d29_mixed_resolved_unknown_flags(self):
        sentence = (
            "Rashee Rice scored the 4-yard touchdown, and the made "
            "43-yard field goal has an unknown kicker."
        )
        issues = self._flag(sentence, self.sf, LAST_SF)
        self.assertTrue(issues)
        self.assertTrue(any(sentence in item for item in issues), issues)

    def test_d30_mixed_unresolved_only_no_flag(self):
        sentence = (
            "Tyler Warren scored the 1-yard touchdown, and the score at "
            "Q4 14:15 has an unknown scorer."
        )
        self.assertEqual(self._flag(sentence, self.ind, LAST_IND), [])

    def test_d31_current_develop_no_unknown_scorer_flag(self):
        rel = "/".join(("data", "narrative.json"))
        raw = subprocess.check_output(
            ["git", "show", f"origin/develop:{rel}"],
            cwd=Path(__file__).resolve().parents[2],
        )
        current = json.loads(raw)
        issues = _unknown(_enabled_review(current, LAST_SF, self.sf))
        self.assertEqual(issues, [])

    def test_d32_whole_ed550_at_least_d1_d4(self):
        rel = "/".join(("data", "narrative.json"))
        raw = subprocess.check_output(
            ["git", "show", f"93e31b9:{rel}"],
            cwd=Path(__file__).resolve().parents[2],
        )
        edition = json.loads(raw)
        issues = _unknown(_enabled_review(edition, LAST_SF, self.sf))
        blob = "\n".join(issues)
        for row_id in ("D1", "D2", "D3", "D4"):
            self.assertTrue(
                any(_d(row_id) in item or _d(row_id)[:48] in item for item in issues),
                f"{row_id} missing from {issues}",
            )
        extras = [
            item
            for item in issues
            if not any(_d(row)[:40] in item for row in ("D1", "D2", "D3", "D4"))
        ]
        self.assertGreaterEqual(len(issues), 4, issues)
        print("D32 unknown-scorer flags:", len(issues), "extras:", extras)

    def test_d_salvage_drops_unknown_scorer_sentence(self):
        sentence = _d("D4")
        edition = _review(LAST_SF, sentence)
        issues = _enabled_review(edition, LAST_SF, self.sf)
        unknown = _unknown(issues)
        self.assertTrue(unknown, issues)
        self.assertFalse(
            any(known_errors.is_hold_only_issue(item) for item in unknown),
            unknown,
        )
        self.assertTrue(facts.sentence_fails_review(sentence, LAST_SF, self.sf))
        fixed = facts.repair_offending_copy(edition, issues, LAST_SF, self.sf)
        self.assertNotIn(sentence, facts.edition_text(fixed))

    def test_class_paraphrases_flag_on_f_sf(self):
        sentences = [
            "The kicker on the made 43-yard field goal is not identified.",
            "The scorer of the 33-yard kick remains a mystery.",
            "Nobody is credited with the made field goals.",
            "The field-goal kicker is left blank on the scoring table.",
            "Kickers for those makes are not listed.",
            "No name is given for the made Kansas City field goals.",
            "The made field goals are unattributed.",
            "Kansas City's made field goals have anonymous kickers.",
            "It is unclear who kicked the made 43-yard field goal.",
            "The made 43-yard field goal is not credited to anyone.",
            "No credit is given for the made 43-yard field goal.",
            "The touchdown scorer is unnamed.",
        ]
        for sentence in sentences:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, sentence)
            self.assertTrue(any(sentence in item for item in issues), issues)

    def test_class_binding_negatives_stay_clean(self):
        sentences = [
            "The kicker finished the game without a miss.",
            "Kansas City won without a turnover and added two field goals.",
            "The kicker's health is unknown after he made two field goals.",
            "An unnamed source said the kicker practiced fully.",
            "Whether the kicker can handle the wind is unknown.",
            "Tucker is not credited with a miss in that quarter.",
            "Justin Tucker made the 43-yard field goal.",
            "Two unnamed Chiefs players are on the injury report.",
            "The opponent's injury status is unknown in this packet.",
            "Kickoff weather is unknown.",
            "Travis Kelce's season-line in the box is seven catches, 100 yards, and a touchdown, which stands as his receiving line without rewriting the unknown row.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                sentence,
            )

    def test_class_future_kicker_paraphrases_stay_clean(self):
        sentences = [
            "This preview does not name Sunday's kicker.",
            "This edition does not name Sunday's kicker.",
            "This edition does not name the upcoming kicker.",
            "The Chargers' kicker for next week is unknown.",
            "The next game's kicker is not named in this edition.",
            "This edition does not name a January 4 kicker.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.cin, LAST_CIN),
                [],
                sentence,
            )
        self.assertTrue(
            self._flag(
                "The Dec 21 made field goals have unknown kickers.",
                self.cin,
                LAST_CIN,
            )
        )

    def test_class_mixed_team_unresolved_vs_resolved(self):
        recap = {
            "oppAbbr": "SF",
            "scoringPlays": [
                {
                    "quarter": 1,
                    "clock": "8:12",
                    "type": "FG",
                    "player": "Eddy Pineiro",
                    "yards": 21,
                    "team": "SF",
                },
                {
                    "quarter": 2,
                    "clock": "11:13",
                    "type": "FG",
                    "player": "",
                    "yards": 43,
                    "team": "KC",
                },
            ],
            "scoring": [
                "Q1 8:12 — SF Eddy Pineiro 21 Yd Field Goal",
                "Q2 11:13 — KC 43 Yd Field Goal",
            ],
        }
        self.assertTrue(
            self._flag(
                "San Francisco's made field goals have unknown kickers.",
                recap,
                LAST_SF,
            )
        )
        self.assertEqual(
            self._flag(
                "Kansas City's made field goals have unknown kickers.",
                recap,
                LAST_SF,
            ),
            [],
        )

    def test_class_held_out_paraphrases(self):
        flags = [
            "Credit for the made 33-yard kick was never assigned.",
            "The box score fails to identify who kicked the made field goals.",
            "Whoever scored the 4-yard touchdown is not specified.",
        ]
        for sentence in flags:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, sentence)
        self.assertEqual(
            self._flag(
                "The unnamed injury report did not mention the kicker's miss.",
                self.sf,
                LAST_SF,
            ),
            [],
        )

    def test_structural_must_flag_on_f_sf(self):
        sentences = [
            "The made field goal at Q2 11:13 has no named kicker.",
            "No kicker is attached to the made 33-yard field goal.",
            "Kansas City's made kicks are missing a kicker credit.",
            "The identity of the kicker on those makes is still missing.",
            "The scoring table has no kicker for the made 43-yard field goal.",
            "Readers are not told who made the 33-yard field goal.",
            "It is not clear who kicked the made field goals.",
            "The kicker of the made 33-yard field goal is not given.",
        ]
        for sentence in sentences:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, sentence)
            self.assertTrue(any(sentence in item for item in issues), issues)

    def test_structural_must_stay_clean(self):
        sentences = [
            "The kicker missed a 33-yard attempt, and the reason is unknown.",
            "Tucker made both field goals, and his range beyond 50 is unknown.",
            "The kicker made the 43-yard field goal, but the snap was unknown.",
            "The made 43-yard field goal came after an unknown penalty.",
            "Kansas City did not score a touchdown in the first half.",
            "The Chiefs have no touchdowns in the red zone.",
            "Tucker did not miss a field goal.",
            "No field goal was missed in the second quarter.",
            "The defense did not allow a touchdown.",
            "Kansas City went the second half without a field goal.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                sentence,
            )

    def test_structural_form_grid(self):
        """Cross structural forms with verbs/orders; benign football with no/not/without/unknown."""
        anons = (
            "unknown",
            "unnamed",
            "uncredited",
            "unassigned",
            "unidentified",
            "unattributed",
        )
        roles = ("kicker", "kickers", "scorer", "name", "identity", "credit")
        scores = ("field goals", "kicks", "makes", "touchdowns")
        credit_past = (
            "named",
            "credited",
            "identified",
            "given",
            "listed",
            "attached",
            "provided",
            "shown",
            "included",
        )
        negs = ("not", "never", "isn't", "aren't", "wasn't", "didn't", "can't")
        scoring_who = ("kicked", "made", "scored")
        must_flag: list[str] = []
        for anon in anons:
            for role in ("kicker", "scorer", "credit"):
                must_flag.append(
                    f"The {anon} {role} on the made 43-yard field goal "
                    "should not be invented."
                )
            must_flag.append(
                f"The {anon} field goals at Q2 11:13 should not be assigned."
            )
            must_flag.append(
                f"The kicker of the made 33-yard field goal is {anon}."
            )
            must_flag.append(
                f"The made 43-yard field goal is {anon}."
            )
        for role in roles:
            must_flag.append(
                f"The made field goal at Q2 11:13 has no named {role}."
            )
            must_flag.append(
                f"No {role} is attached to the made 33-yard field goal."
            )
            must_flag.append(
                f"Kansas City's made kicks are missing a {role}."
            )
            must_flag.append(
                f"The scoring table has no {role} for the made 43-yard field goal."
            )
        for neg in negs:
            for verb in credit_past:
                must_flag.append(
                    f"The kicker of the made 33-yard field goal is {neg} {verb}."
                )
                must_flag.append(
                    f"The scoring table {neg} {verb} the kicker on the made kicks."
                )
                must_flag.append(
                    f"The kicker on the made field goals {neg} {verb}."
                )
        for verb in scoring_who:
            must_flag.append(
                f"It is not clear who {verb} the made field goals."
            )
            must_flag.append(
                f"Readers are not told who {verb} the 33-yard field goal."
            )
            must_flag.append(
                f"The box score fails to identify who {verb} the made kicks."
            )
        for verb in ("credited", "named", "listed"):
            must_flag.append(
                f"Nobody is {verb} with the made field goals."
            )
            must_flag.append(
                f"No one is {verb} with the made 43-yard field goal."
            )
        must_flag.extend(
            [
                "The identity of the kicker on those makes is still missing.",
                "The scoring wire lists that scorer as unknown.",
                "Made field goals whose scorers the table leaves unnamed.",
            ]
        )
        for sentence in must_flag:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, f"FLAG expected: {sentence}")

        must_clean: list[str] = []
        for unknown_head in (
            "reason",
            "snap",
            "range",
            "penalty",
            "weather",
            "health",
            "wind",
            "packet",
            "injury",
        ):
            must_clean.append(
                f"The kicker made the 43-yard field goal, but the {unknown_head} is unknown."
            )
            must_clean.append(
                f"The made 43-yard field goal came after an unknown {unknown_head}."
            )
        for score in scores:
            must_clean.append(
                f"Kansas City did not score a {score.rstrip('s')} in the first half."
            )
            must_clean.append(
                f"The Chiefs have no {score} in the red zone."
            )
            must_clean.append(
                f"Kansas City went the second half without a {score.rstrip('s')}."
            )
            must_clean.append(
                f"No {score.rstrip('s')} was missed in the second quarter."
            )
        must_clean.extend(
            [
                "The kicker missed a 33-yard attempt, and the reason is unknown.",
                "Tucker made both field goals, and his range beyond 50 is unknown.",
                "Tucker did not miss a field goal.",
                "The defense did not allow a touchdown.",
                "The kicker finished the game without a miss.",
                "Kansas City won without a turnover and added two field goals.",
                "The kicker's health is unknown after he made two field goals.",
                "An unnamed source said the kicker practiced fully.",
                "Whether the kicker can handle the wind is unknown.",
                "Tucker is not credited with a miss in that quarter.",
                "Two unnamed Chiefs players are on the injury report.",
                "Kickoff weather is unknown.",
                "Unnamed emerging defenders get respect without invented stat lines.",
                "The unnamed injury report did not mention the kicker's miss.",
                "Covering requires either a defensive repeat of the three-takeaway, three-field-goal clamp or an extra touchdown the San Francisco game did not provide.",
            ]
        )
        for sentence in must_clean:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                f"CLEAN expected: {sentence}",
            )

    def test_b1_no_kicker_missed_stays_clean(self):
        sentences = [
            "No kicker missed a field goal in the second half.",
            "No kicker missed a field goal.",
            "No kickers missed a field goal in the second half.",
            "No kicker has missed a field goal this season.",
            "No kicker failed to convert a field goal.",
            "Kansas City had no kicker miss a field goal.",
            "No kicker missed a field goal in the second half, and Tucker made both.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                sentence,
            )

    def test_b1_on_field_absence_and_record_stay_clean(self):
        sentences = [
            "No kicker made a field goal in the fourth quarter.",
            "No receiver caught a touchdown in the second half.",
            "No player scored a touchdown in the second half.",
            "No kicker attempted a field goal from 50 yards.",
            "No kicker on either team missed a field goal.",
            "Kansas City played without a kicker after the made field goal.",
            "The Chiefs were missing a kicker when they scored a touchdown.",
            "No kicker recorded a field goal in the fourth quarter.",
            "Nobody recorded a touchdown in the second half.",
            "No one recorded a touchdown in the second half.",
            "The Chiefs did not record a touchdown in the second half.",
            "No touchdown was recorded in the second half.",
            "No kicker was given a chance at a field goal.",
            "According to the box score, no kicker missed a field goal in the second half.",
            "The box score shows no kicker missed a field goal.",
            "The kicker did not provide a spark after the made field goal.",
            "No kicker showed nerves on a field goal.",
            "Tucker is not known for long field goals.",
            "The Chiefs did not confirm the touchdown until replay.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                sentence,
            )

    def test_b1_identity_absence_still_flags(self):
        sentences = [
            "No kicker is named on the made field goals.",
            "No kicker is listed for the made 43-yard field goal.",
            "The scoring table does not record a kicker for the made 43-yard field goal.",
            "The scoring table gives no name for the kicker on the made 43-yard field goal.",
        ]
        for sentence in sentences:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, sentence)
            self.assertTrue(any(sentence in item for item in issues), issues)

    def test_b1_absence_grid(self):
        """Cross every absence trigger and person noun with on-field verbs."""
        persons = (
            "kicker",
            "kickers",
            "scorer",
            "scorers",
            "player",
            "players",
        )
        verbs = (
            "missed",
            "made",
            "attempted",
            "recorded",
            "showed",
            "failed",
        )
        must_clean: list[str] = []
        for person in persons:
            for verb in verbs:
                must_clean.append(
                    f"No {person} {verb} a field goal in the second half."
                )
            must_clean.append(
                f"Kansas City played without a {person} after the made field goal."
            )
            must_clean.append(
                f"The Chiefs were missing a {person} when they scored a touchdown."
            )
            must_clean.append(
                f"The Chiefs lack a {person} after the made field goal."
            )
            must_clean.append(
                f"The Chiefs lacks a {person} after the made field goal."
            )
            must_clean.append(
                f"Kansas City went the second half lacking a {person} after the made field goal."
            )
        for sentence in must_clean:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                f"CLEAN expected: {sentence}",
            )

    def test_b1_salvage_keeps_on_field_miss_sentence(self):
        clean = "No kicker missed a field goal in the second half."
        bad = _d("D4")
        self.assertFalse(facts.sentence_fails_review(clean, LAST_SF, self.sf), clean)
        self.assertTrue(facts.sentence_fails_review(bad, LAST_SF, self.sf), bad)
        edition = _review(LAST_SF, clean, bad)
        issues = _enabled_review(edition, LAST_SF, self.sf)
        self.assertTrue(_unknown(issues), issues)
        fixed = facts.repair_offending_copy(edition, issues, LAST_SF, self.sf)
        text = facts.edition_text(fixed)
        self.assertIn(clean, text)
        self.assertNotIn(bad, text)

    def test_r2d1_reduced_passive_after_person_flags(self):
        participles = (
            "attached",
            "listed",
            "named",
            "identified",
            "credited",
            "assigned",
            "given",
            "specified",
            "provided",
        )
        sentences = [
            f"The made field goals went into the book with no kicker {verb}."
            for verb in participles
        ]
        sentences.extend(
            [
                "Kansas City scored with no kicker listed on the made field goals.",
                "The scoring summary went out with no kicker named on the made kicks.",
                "The book has no kicker attached to the made field goals.",
                "No kicker attached to the made field goals is named.",
            ]
        )
        for sentence in sentences:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, sentence)
            self.assertTrue(any(sentence in item for item in issues), issues)

    def test_r2d1_active_on_field_record_give_stay_clean(self):
        sentences = [
            "No kicker recorded a field goal in the fourth quarter.",
            "No kicker has recorded a field goal.",
            "No kicker gave up on a field goal attempt.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                sentence,
            )

    def test_r2d2_who_scored_passive_credit_flags(self):
        who_shapes = (
            "Who kicked the made 43-yard field goal is not {verb}.",
            "Who kicked the made field goals is not {verb}.",
            "Who scored the 4-yard touchdown is not {verb}.",
        )
        verbs = ("recorded", "known", "shown", "given", "confirmed")
        for verb in verbs:
            for shape in who_shapes:
                sentence = shape.format(verb=verb)
                issues = self._flag(sentence, self.sf, LAST_SF)
                self.assertTrue(issues, sentence)
                self.assertTrue(any(sentence in item for item in issues), issues)

    def test_r2d1_d2_copula_reduced_who_grid(self):
        """Each narrowed participle × copula / reduced / who × person / identity."""
        participles = (
            "attached",
            "listed",
            "named",
            "identified",
            "credited",
            "assigned",
            "given",
            "specified",
            "provided",
            "recorded",
            "shown",
            "known",
            "confirmed",
        )
        must_flag: list[str] = []
        for verb in participles:
            must_flag.append(
                f"No kicker is {verb} on the made field goals."
            )
            must_flag.append(
                f"The made field goals went into the book with no kicker {verb}."
            )
            must_flag.append(
                f"Who kicked the made 43-yard field goal is not {verb}."
            )
            must_flag.append(
                f"The kicker on the made 43-yard field goal is not {verb}."
            )
            must_flag.append(
                f"The name of the kicker on the made 43-yard field goal is not {verb}."
            )
        for sentence in must_flag:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, f"FLAG expected: {sentence}")
        self.assertEqual(
            self._flag(
                "No touchdown was recorded in the second half.",
                self.sf,
                LAST_SF,
            ),
            [],
        )

    def test_reduced_passive_then_on_field_verb_stays_clean(self):
        sentences = [
            "No player listed on the injury report scored a touchdown.",
            "No kicker listed on the roster missed a field goal.",
            "No kicker known for long kicks missed the field goal.",
            "No kicker shown on the broadcast missed the field goal.",
            "No player named in the lineup caught a touchdown.",
            "No kicker was credited with a miss on a field goal.",
            "No kicker is credited with a miss on a field goal.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                sentence,
            )
        issues = self._flag(
            "No kicker attached to the made field goals is named.",
            self.sf,
            LAST_SF,
        )
        self.assertTrue(issues)

    def test_reduced_passive_then_on_field_grid(self):
        """Participle modifier + later finite on-field verb stays clean."""
        persons = ("kicker", "player")
        participles = ("listed", "named", "shown", "known")
        verbs = ("scored", "missed", "caught")
        must_clean: list[str] = []
        for person in persons:
            for part in participles:
                for verb in verbs:
                    must_clean.append(
                        f"No {person} {part} on the roster {verb} a touchdown."
                    )
        must_clean.extend(
            [
                "No kicker was credited with a miss on a field goal.",
                "No kicker is credited with a miss on a field goal.",
                "No kicker was credited with a sack on a field goal.",
            ]
        )
        for sentence in must_clean:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                f"CLEAN expected: {sentence}",
            )
        must_flag = [
            "No kicker attached to the made field goals is named.",
            "The made field goals went into the book with no kicker listed.",
            "No kicker is named on the made field goals.",
        ]
        for sentence in must_flag:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, f"FLAG expected: {sentence}")

    def test_reduced_passive_complement_nouns_flag(self):
        sentences = [
            "The made field goals went into the book with no kicker named for the play.",
            "The made field goals were logged with no kicker credited on that play.",
            "The made field goals went into the book with no kicker listed for that attempt.",
            "The made field goals went into the book with no kicker attached to the score.",
            "The touchdown went into the book with no player credited on the scoring play.",
            "The touchdown went into the book with no player listed for the run.",
            "The touchdown went into the book with no player attached to the catch.",
            "The made field goals went into the book with no kicker listed on the record.",
            "The made field goals went into the book with no kicker named on those makes.",
            "The made field goals went into the book with no kicker named in the scoring plays.",
            "The made field goals went into the book with no kicker listed for either of the kicks made.",
            "The made field goals went into the book with no kicker listed after Tucker missed one.",
            "The made field goals went into the book with no kicker named for the field goal Tucker made.",
            "The made field goals went into the book with no kicker listed after an early miss.",
            "The made field goals went into the book with no kicker credited with the score.",
            "The book has no kicker attached to the scoring play on the made field goal.",
            "No kicker listed for the scoring play on the touchdown.",
            "No kicker attached to the scoring play on the touchdown is named.",
            "No kicker attached to the made field goals has been identified.",
        ]
        for sentence in sentences:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, sentence)
            self.assertTrue(any(sentence in item for item in issues), issues)

    def test_reduced_passive_subject_varied_predicates_stay_clean(self):
        sentences = [
            "No player listed on the injury report has scored a touchdown.",
            "No player listed on the injury report had a touchdown.",
            "No player listed on the injury report found the end zone for a touchdown.",
            "No player listed on the injury report reached the end zone for a touchdown.",
            "No player listed on the injury report returned a kickoff for a touchdown.",
            "No player listed on the injury report entered the game before the touchdown.",
            "No kicker listed on the roster hit a field goal.",
            "No kicker listed on the roster connected on a field goal.",
            "No kicker listed on the roster booted a field goal.",
            "No kicker listed on the roster was used on a field goal.",
            "No kicker shown on the broadcast was beaten to the spot on a field goal.",
            "According to the box score, no kicker listed on the roster hit a field goal.",
            "In the second half no kicker listed on the roster missed a field goal.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                sentence,
            )

    def test_reduced_passive_noun_complement_grid(self):
        """Governed and subject-fragment forms with noun complements must flag."""
        participles = (
            "named",
            "listed",
            "credited",
            "attached",
            "identified",
            "shown",
            "known",
            "recorded",
        )
        nouns = (
            "play",
            "score",
            "run",
            "catch",
            "attempt",
            "record",
            "makes",
            "throw",
            "rush",
        )
        must_flag: list[str] = []
        for part in participles:
            for noun in nouns:
                must_flag.append(
                    "The made field goals went into the book with no kicker "
                    f"{part} for the {noun}."
                )
                must_flag.append(
                    f"No kicker {part} for the {noun} on the made field goals."
                )
        for sentence in must_flag:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, f"FLAG expected: {sentence}")

    def test_reduced_passive_subject_predicate_grid(self):
        """Subject-position reduced passive plus a non-credit predicate stays clean."""
        persons = ("kicker", "player")
        participles = ("listed", "named", "shown", "known", "attached")
        predicates = (
            "has scored a touchdown",
            "had a touchdown",
            "found the end zone for a touchdown",
            "reached the end zone for a touchdown",
            "returned a kickoff for a touchdown",
            "entered the game before the touchdown",
            "hit a field goal",
            "connected on a field goal",
            "booted a field goal",
            "was used on a field goal",
        )
        must_clean: list[str] = []
        for person in persons:
            for part in participles:
                for pred in predicates:
                    must_clean.append(
                        f"No {person} {part} on the roster {pred}."
                    )
        for sentence in must_clean:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                f"CLEAN expected: {sentence}",
            )

    def test_source_has_no_kicker_ordinary_modifiers_flag(self):
        sentences = [
            "The scoring table has no kicker for the first field goal.",
            "The scoring table has no kicker for the late field goal.",
            "The scoring table has no kicker for the final field goal.",
            "The scoring table has no kicker for the opening field goal.",
            "The scoring table has no kicker for the longest field goal.",
            "The scoring table has no kicker for the overtime field goal.",
            "The scoring table has no kicker for the game-winning field goal.",
            "The scoring table has no kicker for the second-half field goal.",
            "The scoring table has no kicker for the field goal attempt.",
            "The scoring table has no scorer for the touchdown run.",
            "The box score has no kicker for the field goal in the fourth quarter.",
            "The scoring table has no kicker for the field goal made in the fourth quarter.",
            "The scoring table lists no kicker for the late field goal.",
            "The made field goal has no kicker on the official record.",
            "No kicker on the late field goal is named.",
            "No kicker on the first field goal is listed.",
            "No kicker for the overtime field goal was named.",
            "No kicker named on the made field goals or the extra points.",
            "No kicker named on the made field goals and the extra points.",
            "No kicker listed for the first half field goals, second half field goals or overtime.",
            "No kicker attached to the made field goals and the extra points is named.",
            "No kicker attached to the touchdown scored in the second half is named.",
            "No kicker attached to the made field goals could have been named.",
        ]
        for sentence in sentences:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, sentence)
            self.assertTrue(any(sentence in item for item in issues), issues)

    def test_source_has_no_kicker_action_predicates_stay_clean(self):
        sentences = [
            "No kicker on the roster in the second half missed a field goal.",
            "No kicker in the NFL misses a field goal from there.",
            "The box score shows no kicker on the roster missed a field goal.",
            "The box score shows no kicker in the game missed a field goal.",
            "No kicker listed on the roster and the depth chart missed a field goal.",
            "No kicker on the home team has missed a field goal.",
            "No kicker in the fourth quarter could make a field goal.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                sentence,
            )

    def test_ordinary_modifier_source_and_action_grid(self):
        """Ordinary PP modifiers flag on identity forms and stay clean with an action verb."""
        modifiers = (
            "first",
            "late",
            "final",
            "opening",
            "longest",
            "overtime",
            "second-half",
        )
        must_flag: list[str] = []
        must_clean: list[str] = []
        for mod in modifiers:
            must_flag.append(
                f"The scoring table has no kicker for the {mod} field goal."
            )
            must_flag.append(
                f"No kicker on the {mod} field goal is named."
            )
            must_clean.append(
                f"No kicker on the {mod} roster missed a field goal."
            )
        for sentence in must_flag:
            issues = self._flag(sentence, self.sf, LAST_SF)
            self.assertTrue(issues, f"FLAG expected: {sentence}")
        for sentence in must_clean:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                f"CLEAN expected: {sentence}",
            )

    def test_b1_bare_and_adverbial_action_verbs_stay_clean(self):
        sentences = [
            "The box score shows no player scored more than one touchdown.",
            "The box score shows no kicker missed field goals.",
            "The box score shows no kicker missed twice on field goals.",
            "The box score shows no kicker converted from 50 yards on a field goal.",
            "The box score shows no kicker missed from inside 40 yards on a field goal.",
            "According to the box score, no player scored twice.",
            "According to the box score, no kicker missed from inside 40 on a field goal.",
            "After the touchdown, no player celebrated.",
            "After the made field goal, no kicker celebrated with teammates.",
            "The scoring table shows no kicker hesitated before the final field goal.",
            "The box score shows no kicker after halftime missed a field goal.",
            "The scoring table shows no kicker from either team struggled.",
            "The box score shows no player on offense scored more than one touchdown.",
            "The box score shows no kicker nor punter injured on the field goal.",
        ]
        for sentence in sentences:
            self.assertEqual(
                self._flag(sentence, self.sf, LAST_SF),
                [],
                sentence,
            )

    def test_b1_shows_and_according_verb_shape_grid(self):
        """Verb shapes without a determiner object stay clean after source frames."""
        prefixes = (
            "The box score shows no kicker",
            "The box score shows no player",
            "According to the box score, no kicker",
            "According to the box score, no player",
        )
        shapes = (
            "scored twice.",
            "scored more than one touchdown.",
            "missed field goals.",
            "missed twice on field goals.",
            "converted from 50 yards on a field goal.",
            "missed from inside 40 yards on a field goal.",
            "hesitated before the final field goal.",
        )
        for prefix in prefixes:
            for shape in shapes:
                sentence = f"{prefix} {shape}"
                self.assertEqual(
                    self._flag(sentence, self.sf, LAST_SF),
                    [],
                    f"CLEAN expected: {sentence}",
                )

    # --- E readers --------------------------------------------------------

    def test_e1_player_teams_filled_adds_kickers(self):
        stored = facts._player_teams(self.sf)
        self.assertNotIn("eddy pineiro", stored)
        self.assertNotIn("pineiro", stored)
        self.assertNotIn("justin tucker", stored)
        self.assertNotIn("tucker", stored)
        filled = facts._player_teams(collect.resolve_recap_scorers(self.sf))
        for key in ("eddy pineiro", "pineiro", "justin tucker", "tucker"):
            self.assertIn(key, filled, filled)

    def test_e2_player_aliases_filled_adds_kicker_keys(self):
        stored = facts._player_aliases(self.sf)
        filled = facts._player_aliases(collect.resolve_recap_scorers(self.sf))
        added = set(filled) - set(stored)
        for key in ("eddy pineiro", "pineiro", "justin tucker", "tucker"):
            self.assertIn(key, added, filled)

    def test_e3_timeline_seven_scoring_events_change(self):
        stored = [
            event
            for event in facts._timeline(self.sf)
            if event.get("kind") in {"fg", "td"}
        ]
        filled = [
            event
            for event in facts._timeline(collect.resolve_recap_scorers(self.sf))
            if event.get("kind") in {"fg", "td"}
        ]
        self.assertEqual(len(stored), 7)
        self.assertEqual(len(filled), 7)
        changed = 0
        for before, after in zip(stored, filled):
            if (
                before.get("player") != after.get("player")
                or before.get("blob") != after.get("blob")
                or before.get("label") != after.get("label")
            ):
                changed += 1
        self.assertEqual(changed, 7)

    def test_e4_format_scoring_play_is_c1(self):
        self.test_c1_f_sf_formatters_use_a1_names()

    def test_e5_format_scoring_table_is_c1(self):
        self.test_c1_f_sf_formatters_use_a1_names()

    def test_e6_empty_player_does_not_drop_row(self):
        empty = collect.parse_scoring_plays(self.raw_sf, kc_home=True)
        self.assertEqual(len(empty), 7)
        self.assertEqual(len(self.raw_sf), 7)

    def _replay_issues(self, recaps=None):
        schedule = archive_replay.frozen_schedule()
        loaded = recaps if recaps is not None else archive_replay.recaps_by_event()
        rows = []
        committed = archive_replay.committed_edition_names()
        for path in sorted(archive_replay.EDITIONS.glob("*.json")):
            if path.name not in committed:
                continue
            if not e7_in_frozen_census(path.name):
                continue
            edition = json.loads(path.read_text(encoding="utf-8"))
            last = archive_replay.last_game_for_edition(edition, schedule)
            recap = loaded.get(str((last or {}).get("id") or "")) if last else {}
            recap = recap or {}
            issues = facts.check_review(
                edition, last, recap, schedule=schedule, changed=False
            )
            rows.append((path.name, issues))
        return rows

    def test_e7_archive_replay_baseline(self):
        rows = self._replay_issues()
        with_issues = [(name, issues) for name, issues in rows if issues]
        total = sum(len(issues) for _, issues in rows)
        self.assertEqual(len(rows), 130, len(rows))
        self.assertEqual(len(with_issues), 15, [name for name, _ in with_issues])
        self.assertEqual(total, 29, total)

    def test_e7_c3_post_cutoff_tracked_salvage_and_synthetic(self):
        salvage = _e7_pr563_edition_json()
        self.assertEqual(json.loads(salvage).get("slug"), "2026-12-31-1815")
        with _e7_edition_overlay(tracked={"2026-12-31-1815.json": salvage}):
            self.test_e7_archive_replay_baseline()
        with _e7_edition_overlay(tracked={"2027-01-01-0000.json": _e7_donor_edition_json()}):
            self.test_e7_archive_replay_baseline()

    def test_e7_c4_untracked_daily_overlay_stays_frozen(self):
        salvage = _e7_pr563_edition_json()
        with _e7_edition_overlay(untracked={"2026-12-31-1815.json": salvage}):
            rows = self._replay_issues()
            self.assertEqual(len(rows), 130, len(rows))
            self.test_e7_archive_replay_baseline()

    def test_e7_c5_deleting_frozen_edition_fails(self):
        with _e7_edition_overlay(deleted={"2026-12-30-0952.json"}):
            with self.assertRaises(AssertionError):
                self.test_e7_archive_replay_baseline()

    def test_e7_c6_injected_issue_in_frozen_review_fails(self):
        path = _REPO_ROOT / "data/narrative_editions/2026-10-05-0747.json"
        edition = json.loads(path.read_text(encoding="utf-8"))
        edition["videoHook"] = "Kansas City had 28 first downs."
        with _e7_edition_overlay(
            tracked={"2026-10-05-0747.json": json.dumps(edition)}
        ):
            with self.assertRaises(AssertionError):
                self.test_e7_archive_replay_baseline()

    def test_e7_c7_new_in_window_tracked_file_fails(self):
        with _e7_edition_overlay(
            tracked={"2026-12-30-2358.json": _e7_donor_edition_json()}
        ):
            with self.assertRaises(AssertionError) as ctx:
                self.test_e7_archive_replay_baseline()
            self.assertIn("131", str(ctx.exception))

    def test_e7_c8_cutoff_boundary_slugs(self):
        self.assertTrue(e7_in_frozen_census("2026-12-30-2359.json"))
        self.assertFalse(e7_in_frozen_census("2026-12-31-0000.json"))
        donor = _e7_donor_edition_json()
        with _e7_edition_overlay(tracked={"2026-12-30-2359.json": donor}):
            with self.assertRaises(AssertionError) as inside:
                self.test_e7_archive_replay_baseline()
            self.assertIn("131", str(inside.exception))
        with _e7_edition_overlay(tracked={"2026-12-31-0000.json": donor}):
            self.test_e7_archive_replay_baseline()

    def test_e7_c9_malformed_slug_fails_loudly(self):
        with _e7_edition_overlay(tracked={"not-a-date.json": "{}"}):
            with self.assertRaises((AssertionError, ValueError)) as ctx:
                self._replay_issues()
            self.assertIn("not-a-date.json", str(ctx.exception))

    def test_e8_filled_from_scoring_zero_diff_check_off(self):
        baseline = dict(self._replay_issues())
        filled = {
            event_id: collect.resolve_recap_scorers(recap)
            for event_id, recap in archive_replay.recaps_by_event().items()
        }
        with mock.patch.object(
            facts, "_unknown_scorer_check_enabled", return_value=False
        ):
            now = dict(self._replay_issues(filled))
        differed = [
            name
            for name in baseline
            if baseline[name] != now.get(name)
        ]
        self.assertEqual(differed, [])

    def test_e9_filled_from_raw_text_zero_diff_check_off(self):
        baseline = dict(self._replay_issues())
        recaps = archive_replay.recaps_by_event()
        filled = {}
        raw_by_event = {
            "401873153": A_PLAYS["A1"]["plays"],
            "401873139": A_PLAYS["A2"]["plays"],
            "401872945": A_PLAYS["IND"]["plays"],
            "401872976": A_PLAYS["LV"]["plays"],
        }
        for event_id, recap in recaps.items():
            payload = copy.deepcopy(recap)
            raw = raw_by_event.get(event_id)
            if raw:
                parsed = collect.parse_scoring_plays(raw)
                by_key = {
                    collect._scoring_play_key(
                        play.get("quarter"), play.get("clock"), play.get("team")
                    ): play.get("player") or ""
                    for play in parsed
                }
                for play in payload.get("scoringPlays") or []:
                    key = collect._scoring_play_key(
                        play.get("quarter"), play.get("clock"), play.get("team")
                    )
                    if not (play.get("player") or "").strip():
                        play["player"] = by_key.get(key) or ""
            else:
                payload = collect.resolve_recap_scorers(payload)
            filled[event_id] = payload
        with mock.patch.object(
            facts, "_unknown_scorer_check_enabled", return_value=False
        ):
            now = dict(self._replay_issues(filled))
        differed = [name for name in baseline if baseline[name] != now.get(name)]
        self.assertEqual(differed, [])

    def _recap_fixture_paths(self) -> list[Path]:
        return sorted(FIXTURES.glob("espn_*_recap.json"))

    def _fill_recap_from_raw(self, recap: dict, event_id: str) -> dict:
        payload = copy.deepcopy(recap)
        raw_by_event = {
            "401873153": A_PLAYS["A1"]["plays"],
            "401873139": A_PLAYS["A2"]["plays"],
            "401872945": A_PLAYS["IND"]["plays"],
            "401872976": A_PLAYS["LV"]["plays"],
        }
        raw = raw_by_event.get(event_id)
        if not raw:
            return collect.resolve_recap_scorers(payload)
        parsed = collect.parse_scoring_plays(raw)
        by_key = {
            collect._scoring_play_key(
                play.get("quarter"), play.get("clock"), play.get("team")
            ): play.get("player") or ""
            for play in parsed
        }
        for play in payload.get("scoringPlays") or []:
            key = collect._scoring_play_key(
                play.get("quarter"), play.get("clock"), play.get("team")
            )
            if not (play.get("player") or "").strip():
                play["player"] = by_key.get(key) or ""
        return payload

    def test_e10_check_edition_and_gate_replay_exit_0(self):
        paths = self._recap_fixture_paths()
        originals = {path: path.read_bytes() for path in paths}

        def _pair():
            self.assertEqual(generate.main(["--check-edition"]), 0)
            self.assertEqual(generate.main(["--gate-replay"]), 0)

        try:
            _pair()
            for path in paths:
                recap = json.loads(originals[path])
                path.write_text(
                    json.dumps(collect.resolve_recap_scorers(recap), indent=2)
                    + "\n",
                    encoding="utf-8",
                )
            _pair()
            for path in paths:
                recap = json.loads(originals[path])
                event_id = path.stem.replace("espn_", "").replace("_recap", "")
                path.write_text(
                    json.dumps(self._fill_recap_from_raw(recap, event_id), indent=2)
                    + "\n",
                    encoding="utf-8",
                )
            _pair()
        finally:
            for path, blob in originals.items():
                path.write_bytes(blob)

    def test_e11_unchanged_archives_stay_at_today_lists(self):
        baseline = dict(self._replay_issues())
        newly = []
        for name, issues in baseline.items():
            if any("unknown-scorer" in item for item in issues):
                newly.append(name)
        self.assertEqual(newly, [], newly)
        edition = json.loads(
            (archive_replay.EDITIONS / "2026-12-21-0955.json").read_text(
                encoding="utf-8"
            )
        )
        gated = _unknown(
            facts.check_review(edition, LAST_CIN, self.cin, changed=False)
        )
        self.assertEqual(gated, [])
        # Frozen pre-salvage copy from develop 9df8739c. Live 12-21-0955 is
        # the salvage; it must not be D20's forced must-flag fixture.
        canary = json.loads(
            (FIXTURES / "scorer_credit_d20_canary_2026-12-21-0955.json").read_text(
                encoding="utf-8"
            )
        )
        # Cutoff still hides the frozen canary when unchanged. G-5 always-on
        # gating must make this assertion fail.
        canary_gated = _unknown(
            facts.check_review(canary, LAST_CIN, self.cin, changed=False)
        )
        self.assertEqual(canary_gated, [])
        forced = _unknown(
            facts.check_review(canary, LAST_CIN, self.cin, changed=True)
        )
        self.assertTrue(forced, "D20 must flag when the check is on")

    # --- F boundaries / mutants / gates -----------------------------------

    def test_f1_suffix_kept_whole(self):
        self.test_a7_suffix_iii()
        self.test_a8_suffix_jr()
        self.test_a9_suffix_ii()
        self.test_a10_suffix_sr()

    def test_f2_prefix_team_excluded(self):
        self.test_c3_prefix_team_excluded()

    def test_f3_parentheses_kicker_not_scorer(self):
        self.test_a3_passing_td_receiver_not_passer_or_kicker()
        self.test_a41_failed_pat_not_kicker()

    def test_f4_passer_not_scorer(self):
        self.test_a3_passing_td_receiver_not_passer_or_kicker()

    def test_f5_team_safety_vs_named(self):
        self.test_a30_player_safety()
        self.test_a34_team_safety_empty()

    def test_f6_sack_safety_defender(self):
        self.test_a32_sack_safety_defender()

    def test_f7_adversarial_only_paren_kicker_synthetic(self):
        self.assertEqual(collect.parse_scorer_from_text("(Justin Tucker Kick)"), "")
        self.assertEqual(
            collect.parse_scorer_from_text("(Justin Tucker Kick) Field Goal"),
            "",
        )

    def test_f8_curly_apostrophe_kept_synthetic(self):
        name = collect.parse_scorer_from_text("Ka\u2019imi Fairbairn 24 Yd Field Goal")
        self.assertEqual(name, "Ka\u2019imi Fairbairn")
        self.assertIn("\u2019", name)

    def test_f9_m1_no_text_fallback_killed_by_a1(self):
        original = collect._play_player
        collect._play_player = _athletes_only
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_a1_raw_sf_seven_scorers()
        finally:
            collect._play_player = original
        text = str(ctx.exception)
        self.assertTrue(text, text)
        print("F9 M1 AssertionError:", text)

    def test_f10_m2_disable_unknown_scorer_killed_by_d1(self):
        original = facts._check_unknown_scorer
        facts._check_unknown_scorer = lambda *args, **kwargs: []
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_d1_ed550_analysis_unknown_kickers()
        finally:
            facts._check_unknown_scorer = original
        print("F10 M2 AssertionError:", ctx.exception)

    def test_f11_m3_drop_return_recovery_run_safety_killed(self):
        original = collect.parse_scorer_from_text

        def mutant(text: str) -> str:
            return _fg_pass_rush_only(text)

        collect.parse_scorer_from_text = mutant
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_a19_interception_return()
            err_a19 = str(ctx.exception)
            with self.assertRaises(AssertionError) as ctx:
                self.test_a23_fumble_recovery_end_zone_no_yards()
            err_a23 = str(ctx.exception)
            with self.assertRaises(AssertionError) as ctx:
                self.test_a30_player_safety()
            err_a30 = str(ctx.exception)
        finally:
            collect.parse_scorer_from_text = original
        print("F11 M3 AssertionError A19:", err_a19)
        print("F11 M3 AssertionError A23:", err_a23)
        print("F11 M3 AssertionError A30:", err_a30)

    def test_f12_m4_index_matching_killed_by_c9_and_reorder(self):
        original = collect.resolve_recap_scorers
        collect.resolve_recap_scorers = _resolve_by_index
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_c9_team_mismatch_does_not_fill()
            err_c9 = str(ctx.exception)
            with self.assertRaises(AssertionError) as ctx:
                self.test_c9_reordered_scoring_lines_still_match_quarter_clock_team()
            err_reorder = str(ctx.exception)
            # C4 is not the killer: truncated same-order lines still pass.
            self.test_c4_ind_truncated_scoring_unmatched_stay_empty()
        finally:
            collect.resolve_recap_scorers = original
        print("F12 M4 AssertionError C9:", err_c9)
        print("F12 M4 AssertionError reorder:", err_reorder)

    def test_f13_exact_head_ci_is_operational(self):
        self.assertTrue(Path(".github/workflows/ci.yml").is_file())

    def test_f16_frozen_548_rows_keep_expected_results(self):
        from tools.tests.test_stat_checker_team_side_actor import (
            FrozenStatCheckerTeamSideActor,
        )

        methods = [
            name
            for name in dir(FrozenStatCheckerTeamSideActor)
            if name.startswith("test_")
        ]
        missing = []
        for prefix, last in F16_RANGES:
            for number in range(1, last + 1):
                pat = re.compile(rf"^test_{prefix}{number}(?:_|$)")
                if not any(pat.match(name) for name in methods):
                    missing.append(f"{prefix.upper()}{number}")
        self.assertEqual(missing, [])

    # --- G gating ---------------------------------------------------------

    def test_g1_real_callers_changed_and_generated_at(self):
        claim = "The kicker on the made 43-yard field goal is not identified."
        raw = {
            "headline": "G-1 unique scorer-credit generate-path headline",
            "dek": "A unique dek that does not clone any archived edition copy.",
            "theEdge": "A unique edge about camp jobs, not last week's score.",
            "lastGameReview": {
                "lede": claim,
                "opponent": LAST_SF["opponent"],
                "result": "W",
                "score": "KC 20–9",
                "analysis": [{"body": claim}],
            },
            "currentState": {
                "lede": "Camp jobs are still open along the offensive line."
            },
            "gamePlan": {
                "lede": "Win the slot and keep the run game honest on early downs."
            },
        }
        ph = dict(_CAMP_PHASE)
        ph["lastGame"] = LAST_SF
        captured: list[dict] = []
        real_check = facts.check_review

        def spy(narrative, last_game, recap, *args, **kwargs):
            lineno = None
            for frame in inspect.stack():
                if frame.filename.endswith("chiefs_narrative/generate.py"):
                    lineno = frame.lineno
                    break
            issues = real_check(narrative, last_game, recap, *args, **kwargs)
            captured.append(
                {
                    "lineno": lineno,
                    "changed": kwargs.get("changed", "OMITTED"),
                    "generatedAt": (narrative or {}).get("generatedAt"),
                    "unknown": _unknown(issues),
                }
            )
            return issues

        llm = Mock(side_effect=[(raw, "grok"), (raw, "grok"), (raw, "grok")])
        facts.check_review = spy
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                editions = root / "editions"
                editions.mkdir()
                archive = root / "archive.json"
                archive.write_text("[]\n", encoding="utf-8")
                with mock.patch.object(
                    collect,
                    "collect_all",
                    return_value={"schedule": [], "news": [], "markets": {}},
                ), mock.patch.object(
                    collect, "fetch_game_recap", return_value=self.sf
                ), mock.patch.object(
                    collect, "prior_completed_game", return_value=None
                ), mock.patch.object(
                    phase, "detect", return_value=ph
                ), mock.patch.object(
                    phase, "next_games", return_value=_NEXT
                ), mock.patch.object(
                    phase, "any_live", return_value=False
                ), mock.patch.object(
                    odds, "collect_markets", return_value={}
                ), mock.patch.object(
                    providers, "generate_via_llm", llm
                ), mock.patch.object(
                    generate, "_render_diagrams"
                ), mock.patch.object(
                    generate, "_write_schedule"
                ), mock.patch.object(
                    generate, "_load_live_narrative", return_value={}
                ), mock.patch.object(
                    generate.config, "ARCHIVE_JSON", archive
                ), mock.patch.object(
                    generate.config, "EDITIONS_DIR", editions
                ), mock.patch.object(
                    generate.config, "NARRATIVE_JSON", root / "narrative.json"
                ), mock.patch.object(
                    generate.config, "WIRE_JSON", root / "wire.json"
                ), mock.patch.object(
                    generate.config, "REPAIR_JSON", root / "repair.json"
                ):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        generate.build("grok", persist_schedule=False)
        finally:
            facts.check_review = real_check

        first = [row for row in captured if row["lineno"] == 1314]
        retry = [row for row in captured if row["lineno"] == 1404]
        self.assertTrue(first, captured)
        self.assertTrue(retry, captured)
        for row in first + retry:
            self.assertEqual(row["changed"], "OMITTED", row)
            stamp = facts._parse_generated_at(row["generatedAt"])
            self.assertIsNotNone(stamp, row)
            self.assertGreater(stamp, CUTOFF, row)
            self.assertTrue(row["unknown"], row)
            self.assertTrue(
                any(claim in item for item in row["unknown"]),
                row["unknown"],
            )
        self.assertTrue(
            facts.sentence_fails_review(claim, LAST_SF, self.sf),
            "salvage probe must call check_review without generatedAt",
        )
        print(
            "G-1 generate.py:1314/1404 reached; changed omitted; "
            f"generatedAt={first[0]['generatedAt']!r}; unknown-scorer produced; "
            "salvage probe sentence_fails_review True."
        )

    def test_g2_cutoff_equality_and_changed_true(self):
        narrative = _review(LAST_SF, _d("D1"))
        narrative["generatedAt"] = "2026-12-30T09:52:24Z"
        self.assertEqual(
            _unknown(facts.check_review(narrative, LAST_SF, self.sf, changed=False)),
            [],
        )
        self.assertEqual(
            _unknown(facts.check_review(narrative, LAST_SF, self.sf, changed=None)),
            [],
        )
        narrative["generatedAt"] = "2026-12-30T09:52:25Z"
        self.assertTrue(
            _unknown(facts.check_review(narrative, LAST_SF, self.sf, changed=False))
        )
        narrative["generatedAt"] = "2026-12-29T09:52:24Z"
        self.assertTrue(
            _unknown(facts.check_review(narrative, LAST_SF, self.sf, changed=True))
        )

    def test_g3_missing_and_unparseable_generated_at_checked(self):
        narrative = _review(LAST_SF, _d("D1"))
        self.assertTrue(
            _unknown(facts.check_review(narrative, LAST_SF, self.sf, changed=False))
        )
        narrative["generatedAt"] = "not-a-timestamp"
        self.assertTrue(
            _unknown(facts.check_review(narrative, LAST_SF, self.sf, changed=False))
        )

    def test_g4_historical_d_rows_run_enabled(self):
        self.assertTrue(self._flag(_d("D1"), self.sf, LAST_SF))
        self.assertEqual(
            self._flag("Justin Tucker made the 43-yard field goal.", self.sf, LAST_SF),
            [],
        )

    def test_g5_mutant_disable_gating_fails_e11(self):
        original = facts._unknown_scorer_check_enabled
        facts._unknown_scorer_check_enabled = lambda *args, **kwargs: True
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_e11_unchanged_archives_stay_at_today_lists()
        finally:
            facts._unknown_scorer_check_enabled = original
        print("G-5 disable-gating AssertionError:", ctx.exception)

    def test_g5_mutant_always_skip_fails_d1(self):
        original = facts._unknown_scorer_check_enabled
        facts._unknown_scorer_check_enabled = lambda *args, **kwargs: False
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_d1_ed550_analysis_unknown_kickers()
        finally:
            facts._unknown_scorer_check_enabled = original
        print("G-5 always-skip AssertionError:", ctx.exception)

    def test_qa2_m_absence_revert_killed(self):
        original = facts._form_absence

        def mutant(tokens):
            naming = {"naming", "identifying", "crediting", "listing"}
            for i, tok in enumerate(tokens):
                if tok == "without" and i + 1 < len(tokens) and tokens[i + 1] in naming:
                    if facts._usc_starts_with_role(tokens[i + 2 : i + 8]):
                        return True
                if tok in {"missing", "lacks", "lack", "lacking"}:
                    if facts._usc_starts_with_role(tokens[i + 1 : i + 8]):
                        return True
                if tok == "no":
                    if facts._usc_starts_with_role(tokens[i + 1 : i + 8]):
                        return True
                if tok == "without":
                    if facts._usc_starts_with_role(tokens[i + 1 : i + 8]):
                        return True
            return False

        facts._form_absence = mutant
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_b1_no_kicker_missed_stays_clean()
        finally:
            facts._form_absence = original
        print("QA2 M-absence AssertionError:", ctx.exception)

    def test_qa2_m_credit_negation_revert_killed(self):
        original = facts._form_credit_negation

        def mutant(tokens):
            has_role = facts._usc_has_role(tokens)
            has_score = facts._usc_has_score(tokens)
            if not has_role and not has_score:
                return False
            verbs = facts._ALL_CREDIT_VERBS if has_role else facts._CREDIT_VERBS
            if not facts._usc_has_negated_credit(tokens, verbs):
                return False
            if facts._usc_credit_object_is_stat(tokens):
                return False
            return True

        facts._form_credit_negation = mutant
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_b1_on_field_absence_and_record_stay_clean()
        finally:
            facts._form_credit_negation = original
        print("QA2 M-credit-negation AssertionError:", ctx.exception)


if __name__ == "__main__":
    unittest.main()
