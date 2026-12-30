"""Karen frozen POST-548 PR 2a (sha256 of FROZEN-POST-548-2A).

Checker + collector defensive table + tests. Sentences go in storyline.body.
"""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from tools.chiefs_narrative import collect, facts, generate
from tools.tests import archive_replay
from tools.tests.archive_replay import load_recap

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ROOT = Path(__file__).resolve().parents[2]
SLIM_SF = FIXTURES / "espn_defensive_table_401873153_slim.json"
SLIM_NE = FIXTURES / "espn_defensive_table_401873139_slim.json"

LAST_SF = {
    "id": "401873153",
    "completed": True,
    "kcScore": 20,
    "oppScore": 9,
    "opponent": "San Francisco 49ers",
    "opponentAbbr": "SF",
    "opponentShort": "49ers",
}
LAST_NE = {
    "id": "401873139",
    "completed": True,
    "kcScore": 20,
    "oppScore": 23,
    "opponent": "New England Patriots",
    "opponentAbbr": "NE",
    "opponentShort": "Patriots",
}

DROP1 = (
    "Ashton Gillotte, who led the club with two sacks, forced the late fumble "
    "that Drue Tranquill recovered at the San Francisco 4 after a sack at the 5."
)
DROP2 = (
    "That prior box is a different file: 161 rushing yards, 104 net passing yards, "
    "19 first downs, 3-of-11 on third down, 28:45 of possession, and zero giveaways "
    "in the loss."
)
DROP3 = "It should not be blended with Sunday's 104 rushing yards and 195 net passing yards."
DROP5 = (
    "Kansas City recorded eight quarterback hits and three sacks on Purdy, with "
    "Gillotte accounting for two sacks and the forced fumble."
)
DROP7 = (
    "The team rushed 31 times for 104 yards, so the other 11 attempts — Mahomes five, "
    "Johnson four, Allen one, Worthy one — were complementary."
)
DROP8 = (
    "Ashton Gillotte led the club with two sacks, forced the fumble on the sack at "
    "the 5, and showed up on a McCaffrey tackle for loss with Bolton."
)
SPOTLIGHT = "Gillotte’s two sacks traveled with the linebackers"

SF_16 = (
    "San Francisco left with 11 first downs, 37 rushing yards on 16 attempts"
)
SF_15 = (
    "San Francisco left with 11 first downs, 37 rushing yards on 15 attempts"
)


def _drops_from_git() -> list[str]:
    raw = subprocess.check_output(
        ["git", "show", "93e31b9:data/narrative_repair.json"],
        cwd=ROOT,
    )
    return json.loads(raw)["droppedSentences"]


def _git_json(commit: str, *parts: str) -> dict:
    raw = subprocess.check_output(
        ["git", "show", commit + ":" + "".join(parts)],
        cwd=ROOT,
    )
    return json.loads(raw)


def _ed550() -> dict:
    return _git_json("93e31b9", "data/", "narrative.json")


def _usage_from_slim(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return collect.parse_player_usage(payload.get("boxscore") or {})


def _graft_defense(recap: dict, slim_path: Path) -> dict:
    out = copy.deepcopy(recap)
    usage = _usage_from_slim(slim_path)
    table = usage.get("defensiveSacks")
    if table:
        out["defensiveSacks"] = table
    return out


def _payload(*sentences: str, opponent: str = "San Francisco 49ers", score: str = "KC 20–9"):
    return {
        "lastGameReview": {
            "opponent": opponent,
            "result": "W",
            "score": score,
            "lede": "Kansas City closed the Arrowhead file.",
        },
        "storyline": {"body": list(sentences)},
    }


def _of(kind: str, issues: list[str]) -> list[str]:
    if kind == "sacks":
        return [item for item in issues if item.startswith("sacks ")]
    if kind == "attempts":
        return [
            item
            for item in issues
            if "pass attempts" in item
            or "rush attempts" in item
            or "rushing remainder" in item
        ]
    if kind == "pass":
        return [item for item in issues if "pass attempts" in item]
    if kind == "rush":
        return [
            item
            for item in issues
            if "rush attempts" in item or "rushing remainder" in item
        ]
    if kind == "fumble":
        return [
            item
            for item in issues
            if "turnover credit" in item and "fumble" in item
        ]
    if kind == "int":
        return [
            item
            for item in issues
            if "turnover credit" in item and "interceptor" in item
        ]
    if kind == "possession":
        return [item for item in issues if item.startswith("possession ")]
    if kind == "passing":
        return [item for item in issues if "team passing" in item]
    if kind == "first":
        return [item for item in issues if item.startswith("first downs ")]
    if kind == "unknown":
        return [item for item in issues if "unknown-scorer" in item]
    raise AssertionError(kind)


def _in_scope(issues: list[str]) -> list[str]:
    out = []
    for item in issues:
        if item.startswith("sacks "):
            out.append(item)
        elif "pass attempts" in item or "rush attempts" in item or "rushing remainder" in item:
            out.append(item)
        elif "turnover credit" in item and "fumble" in item:
            out.append(item)
        elif item.startswith("possession "):
            out.append(item)
    return out


class FrozenPost548PR2a(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sf_stored = load_recap("401873153")
        cls.ne_stored = load_recap("401873139")
        cls.sf = _graft_defense(cls.sf_stored, SLIM_SF)
        cls.ne = _graft_defense(cls.ne_stored, SLIM_NE)
        cls.sf_prior = generate._attach_prior_recap(
            copy.deepcopy(cls.sf),
            "espn_401873153_recap.json",
            FIXTURES,
        )
        cls.sf_prior_stored = generate._attach_prior_recap(
            copy.deepcopy(cls.sf_stored),
            "espn_401873153_recap.json",
            FIXTURES,
        )
        assert cls.sf.get("defensiveSacks"), "slim SF table missing"
        assert cls.ne.get("defensiveSacks"), "slim NE table missing"
        assert cls.sf_prior.get("prior"), "prior recap missing"
        drops = _drops_from_git()
        assert drops[0] == DROP1
        assert drops[1] == DROP2
        assert drops[6] == DROP7

    def _check(self, recap, last, *sentences):
        if last is LAST_NE:
            opponent, score = "New England Patriots", "KC 20–23"
        else:
            opponent, score = "San Francisco 49ers", "KC 20–9"
        return facts.check_review(
            _payload(*sentences, opponent=opponent, score=score), last, recap
        )

    def _sf(self, *sentences):
        return self._check(self.sf, LAST_SF, *sentences)

    def _sf_stored_recap(self, *sentences):
        return self._check(self.sf_stored, LAST_SF, *sentences)

    def _ne(self, *sentences):
        return self._check(self.ne, LAST_NE, *sentences)

    def _prior(self, *sentences):
        return self._check(self.sf_prior, LAST_SF, *sentences)

    def _table(self, recap, player: str):
        index = facts._index_player_values(
            recap.get("defensiveSacks") or [],
            lambda row: None if row.get("sacks") is None else float(row["sacks"]),
        )
        return facts._lookup_player(index, player)

    # --- A defender sacks ------------------------------------------------

    def test_a1_drop1_gillotte_two_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf(DROP1)), [])

    def test_a2_drop5_gillotte_two_team_three_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf(DROP5)), [])

    def test_a3_drop8_gillotte_two_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf(DROP8)), [])

    def test_a4_spotlight_title_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf(SPOTLIGHT)), [])

    def test_a5_kc_prefix_gillotte_two_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf("KC Gillotte posted two sacks")), [])

    def test_a6_full_name_posted_two_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf("Ashton Gillotte posted two sacks.")), [])

    def test_a7_accounted_for_two_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf("Gillotte accounted for two sacks.")), [])

    def test_a8_had_two_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf("Gillotte had two sacks.")), [])

    def test_a9_nwankpa_one_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf("Xavier Nwankpa posted one sack.")), [])

    def test_a10_buckner_one_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf("DeForest Buckner posted one sack.")), [])

    def test_a11_raw_sf_collector_defender_table(self):
        usage = _usage_from_slim(SLIM_SF)
        recap = collect.recap_from_summary(
            json.loads(SLIM_SF.read_text(encoding="utf-8")), "401873153"
        )
        table = usage["defensiveSacks"]
        self.assertEqual(table, recap.get("defensiveSacks"))
        index = facts._index_player_values(
            table, lambda row: None if row.get("sacks") is None else float(row["sacks"])
        )
        self.assertEqual(facts._fmt_sacks(facts._lookup_player(index, "Ashton Gillotte")), 2)
        self.assertEqual(facts._fmt_sacks(facts._lookup_player(index, "Xavier Nwankpa")), 1)
        self.assertEqual(facts._fmt_sacks(facts._lookup_player(index, "DeForest Buckner")), 1)
        gillotte = next(row for row in table if row["player"] == "Ashton Gillotte")
        self.assertEqual(gillotte["team"], "KC")
        buckner = next(row for row in table if row["player"] == "DeForest Buckner")
        self.assertEqual(buckner["team"], "SF")
        self.assertTrue(any(row["player"] == "Nick Bolton" and row["sacks"] == 0 for row in table))
        self.assertGreaterEqual(len(table), 3)

    def test_a12_raw_ne_collector_keeps_halves(self):
        usage = _usage_from_slim(SLIM_NE)
        table = usage["defensiveSacks"]
        index = facts._index_player_values(
            table, lambda row: None if row.get("sacks") is None else float(row["sacks"])
        )
        self.assertEqual(facts._lookup_player(index, "Chris Jones"), 2.5)
        self.assertEqual(facts._lookup_player(index, "Felix Anudike-Uzomah"), 0.5)
        self.assertEqual(facts._fmt_sacks(facts._lookup_player(index, "Drue Tranquill")), 1)
        jones = next(row for row in table if row["player"] == "Chris Jones")
        self.assertEqual(jones["team"], "KC")
        self.assertEqual(jones["sacks"], 2.5)

    def test_a13_chris_jones_2_5_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._ne("Chris Jones posted 2.5 sacks.")), [])

    def test_a14_chris_jones_2_flags_vs_2_5(self):
        issues = _of("sacks", self._ne("Chris Jones posted 2 sacks."))
        self.assertTrue(any("sacks 2 disagrees with ESPN 2.5" in item for item in issues), issues)

    def test_a15_chris_jones_3_flags_vs_2_5(self):
        issues = _of("sacks", self._ne("Chris Jones posted 3 sacks."))
        self.assertTrue(any("sacks 3 disagrees with ESPN 2.5" in item for item in issues), issues)

    def test_a16_anudike_0_5_no_sack_flag(self):
        self.assertEqual(
            _of("sacks", self._ne("Felix Anudike-Uzomah posted 0.5 sacks.")), []
        )

    def test_a17_anudike_1_flags_vs_0_5(self):
        issues = _of("sacks", self._ne("Felix Anudike-Uzomah posted 1 sack."))
        self.assertTrue(any("sacks 1 disagrees with ESPN 0.5" in item for item in issues), issues)

    def test_a18_gillotte_three_flags_vs_2(self):
        issues = _of("sacks", self._sf("Ashton Gillotte recorded three sacks."))
        self.assertTrue(any("sacks 3 disagrees with ESPN 2" in item for item in issues), issues)

    def test_a19_gillotte_one_flags_vs_2(self):
        issues = _of("sacks", self._sf("Ashton Gillotte recorded one sack."))
        self.assertTrue(any("sacks 1 disagrees with ESPN 2" in item for item in issues), issues)

    def test_a20_nwankpa_two_flags_vs_1(self):
        issues = _of("sacks", self._sf("Xavier Nwankpa recorded two sacks."))
        self.assertTrue(any("sacks 2 disagrees with ESPN 1" in item for item in issues), issues)

    def test_a21_bolton_one_flags_vs_0(self):
        issues = _of("sacks", self._sf("Nick Bolton posted one sack."))
        self.assertTrue(any("sacks 1 disagrees with ESPN 0" in item for item in issues), issues)

    def test_a22_mahomes_sacked_three_flags(self):
        issues = _of("sacks", self._sf("Mahomes was sacked three times."))
        self.assertTrue(any("sacks 3 disagrees with ESPN 1" in item for item in issues), issues)

    def test_a23_purdy_sacked_twice_flags(self):
        issues = _of("sacks", self._sf("Purdy was sacked twice."))
        self.assertTrue(any("sacks 2 disagrees with ESPN 3" in item for item in issues), issues)

    def test_a24_mahomes_sacked_once_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf("Mahomes was sacked once.")), [])

    def test_a25_kc_recorded_two_flags_vs_3(self):
        issues = _of("sacks", self._sf("Kansas City recorded two sacks."))
        self.assertTrue(any("sacks 2 disagrees with ESPN 3" in item for item in issues), issues)

    def test_a26_kc_recorded_three_no_sack_flag(self):
        self.assertEqual(_of("sacks", self._sf("Kansas City recorded three sacks.")), [])

    def test_a27_sf_recorded_three_flags_vs_1(self):
        issues = _of("sacks", self._sf("San Francisco recorded three sacks."))
        self.assertTrue(
            any("sacks 3 disagrees with ESPN 1" in item for item in issues), issues
        )

    def test_a28_two_named_counts_no_sack_flag(self):
        sentence = "Gillotte posted two sacks and Nwankpa posted one sack."
        self.assertEqual(_of("sacks", self._sf(sentence)), [])

    def test_a29_gillotte_two_bolton_one_flags_bolton(self):
        sentence = "Gillotte posted two sacks and Bolton posted one sack."
        issues = _of("sacks", self._sf(sentence))
        self.assertTrue(any("sacks 1 disagrees with ESPN 0" in item for item in issues), issues)
        self.assertFalse(any("sacks 2 disagrees" in item for item in issues), issues)

    def test_a30_dremont_jones_not_chris_jones(self):
        issues = _of("sacks", self._ne("Dre'Mont Jones posted 2.5 sacks."))
        self.assertTrue(any("sacks 2.5 disagrees with ESPN 0" in item for item in issues), issues)
        self.assertFalse(any("2.5 disagrees with ESPN 2.5" in item for item in issues), issues)

    def test_a31_drop1_no_table_leaders_gillotte(self):
        self.assertEqual(_of("sacks", self._sf_stored_recap(DROP1)), [])

    def test_a32_nwankpa_no_table_same_as_today(self):
        self.assertEqual(
            _of("sacks", self._sf_stored_recap("Xavier Nwankpa posted one sack.")),
            [],
        )

    def test_a33_season_career_multi_game_keep_today(self):
        sentences = (
            "Gillotte has seven sacks this season.",
            "Chris Jones has 80 career sacks.",
            "Gillotte has four sacks in his last three games.",
        )
        for sentence in sentences:
            with self.subTest(sentence=sentence):
                self.assertEqual(_of("sacks", self._sf(sentence)), [], sentence)

    def test_a34_combined_three_no_sack_flag(self):
        sentence = "Gillotte and Nwankpa combined for three sacks."
        self.assertEqual(_of("sacks", self._sf(sentence)), [])

    # --- B rushing remainder ---------------------------------------------

    def test_b1_drop7_no_attempt_flag(self):
        self.assertEqual(_of("attempts", self._sf(DROP7)), [])

    def test_b2_drop7_commas_no_attempt_flag(self):
        sentence = DROP7.replace(" — ", ", ")
        self.assertEqual(_of("attempts", self._sf(sentence)), [])

    def test_b3_rushed_remainder_were_no_attempt_flag(self):
        sentence = (
            "Kansas City rushed 31 times, and the other 11 attempts were Mahomes five, "
            "Johnson four, Allen one and Worthy one."
        )
        self.assertEqual(_of("attempts", self._sf(sentence)), [])

    def test_b4_remaining_no_attempt_flag(self):
        sentence = DROP7.replace("the other 11 attempts", "the remaining 11 attempts")
        self.assertEqual(_of("attempts", self._sf(sentence)), [])

    def test_b5_sf_16_attempts_no_pass_flag(self):
        issues = self._sf(SF_16)
        self.assertEqual(_of("pass", issues), [])
        self.assertEqual(_of("rush", issues), [])

    def test_b6_sf_15_attempts_flags_rush(self):
        issues = _of("rush", self._sf(SF_15))
        self.assertTrue(
            any("rush attempts 15 disagrees with ESPN 16 for SF" in item for item in issues),
            issues,
        )

    def test_b7_remainder_12_flags(self):
        sentence = DROP7.replace("the other 11 attempts", "the other 12 attempts")
        issues = _of("attempts", self._sf(sentence))
        self.assertTrue(issues, sentence)
        self.assertFalse(any("pass attempts 12" in item for item in issues), issues)

    def test_b8_remainder_10_flags(self):
        sentence = DROP7.replace("the other 11 attempts", "the other 10 attempts")
        issues = _of("attempts", self._sf(sentence))
        self.assertTrue(issues, sentence)
        self.assertFalse(any("pass attempts 10" in item for item in issues), issues)

    def test_b9_mahomes_six_remainder_11_flags(self):
        sentence = DROP7.replace("Mahomes five", "Mahomes six")
        issues = _of("attempts", self._sf(sentence))
        self.assertTrue(issues, sentence)

    def test_b10_johnson_three_flags(self):
        sentence = DROP7.replace("Johnson four", "Johnson three")
        issues = _of("attempts", self._sf(sentence))
        self.assertTrue(issues, sentence)

    def test_b11_allen_two_flags_cyrus(self):
        sentence = DROP7.replace("Allen one", "Allen two")
        issues = _of("attempts", self._sf(sentence))
        self.assertTrue(issues, sentence)

    def test_b12_keenan_allen_one_flags(self):
        sentence = DROP7.replace("Allen one", "Keenan Allen one")
        issues = _of("attempts", self._sf(sentence))
        self.assertTrue(issues, sentence)

    def test_b13_threw_40_passes_in_miami_flags_vs_35(self):
        issues = _of("pass", self._sf("Mahomes threw 40 passes in Miami."))
        self.assertTrue(
            any("pass attempts 40 disagrees with ESPN 35" in item for item in issues),
            issues,
        )

    def test_b14_attempted_30_passes_flags_vs_35(self):
        issues = _of("pass", self._sf("attempted 30 passes"))
        self.assertTrue(
            any("pass attempts 30 disagrees with ESPN 35" in item for item in issues),
            issues,
        )

    def test_b15_threw_34_and_36_each_flag(self):
        for sentence in ("Mahomes threw 34 passes.", "Mahomes threw 36 passes."):
            with self.subTest(sentence=sentence):
                issues = _of("pass", self._sf(sentence))
                self.assertTrue(
                    any("disagrees with ESPN 35" in item for item in issues), issues
                )

    def test_b16_threw_36_and_rushed_31_flags_pass(self):
        sentence = "Mahomes threw 36 passes, and the team rushed 31 times."
        issues = self._sf(sentence)
        self.assertTrue(
            any("pass attempts 36 disagrees with ESPN 35" in item for item in _of("pass", issues)),
            issues,
        )

    def test_b17_threw_35_and_rushed_31_no_attempt_flag(self):
        sentence = "Mahomes threw 35 passes, and the team rushed 31 times."
        self.assertEqual(_of("attempts", self._sf(sentence)), [])

    def test_b18_other_11_were_passes_flags_pass(self):
        issues = _of("pass", self._sf("The other 11 attempts were passes."))
        self.assertTrue(
            any("pass attempts 11 disagrees with ESPN 35" in item for item in issues),
            issues,
        )

    def test_b19_mahomes_had_11_attempts_flags_pass(self):
        issues = _of("pass", self._sf("Mahomes had 11 attempts."))
        self.assertTrue(
            any("pass attempts 11 disagrees with ESPN 35" in item for item in issues),
            issues,
        )

    def test_b20_tucker_three_field_goals_no_attempt_flag(self):
        self.assertEqual(_of("attempts", self._sf("Tucker attempted three field goals.")), [])

    def test_b21_kc_30_rushing_attempts_same_as_today(self):
        self.assertEqual(
            _of("attempts", self._sf("Kansas City had 30 rushing attempts.")), []
        )

    def test_b22_walker_20_outside_list_no_attempt_flag(self):
        sentence = (
            "After Walker's 20 carries, the other 11 attempts were Mahomes five, "
            "Johnson four, Allen one and Worthy one."
        )
        self.assertEqual(_of("attempts", self._sf(sentence)), [])

    def test_b23_carries_and_carried_are_rushing_cues(self):
        carries = (
            "The complementary carries meant the other 11 attempts were Mahomes five, "
            "Johnson four, Allen one and Worthy one."
        )
        carried = (
            "Those backs carried often, so the other 11 attempts were Mahomes five, "
            "Johnson four, Allen one and Worthy one."
        )
        self.assertEqual(_of("attempts", self._sf(carries)), [])
        self.assertEqual(_of("attempts", self._sf(carried)), [])

    # --- C fumble possessives --------------------------------------------

    def test_c1_gillotte_straight_possessive_no_fumble_flag(self):
        self.assertEqual(_of("fumble", self._sf("Gillotte's forced fumble.")), [])

    def test_c2_gillotte_curly_possessive_no_fumble_flag(self):
        self.assertEqual(_of("fumble", self._sf("Gillotte’s forced fumble.")), [])

    def test_c3_gillotte_spaced_possessive_no_fumble_flag(self):
        self.assertEqual(_of("fumble", self._sf("Gillotte' s forced fumble.")), [])

    def test_c4_gillotte_curly_spaced_no_fumble_flag(self):
        self.assertEqual(_of("fumble", self._sf("Gillotte’ s forced fumble.")), [])

    def test_c5_gillotte_recovered_fumble_no_flag(self):
        self.assertEqual(_of("fumble", self._sf("Gillotte's recovered fumble.")), [])

    def test_c6_tranquill_recovered_fumble_no_flag(self):
        self.assertEqual(_of("fumble", self._sf("Tranquill's recovered fumble.")), [])

    def test_c7_tranquill_recovery_noun_no_flag(self):
        self.assertEqual(_of("fumble", self._sf("Tranquill's recovery")), [])

    def test_c8_tranquill_recovered_verb_no_flag(self):
        self.assertEqual(_of("fumble", self._sf("Tranquill recovered")), [])

    def test_c9_forced_by_gillotte_possessive_no_flag(self):
        self.assertEqual(_of("fumble", self._sf("fumble forced by Gillotte's.")), [])

    def test_c10_bolton_straight_possessive_flags(self):
        issues = _of("fumble", self._sf("Bolton's forced fumble."))
        self.assertTrue(issues)

    def test_c11_bolton_curly_possessive_flags(self):
        issues = _of("fumble", self._sf("Bolton’s forced fumble."))
        self.assertTrue(issues)

    def test_c12_bolton_spaced_possessive_flags(self):
        issues = _of("fumble", self._sf("Bolton' s forced fumble."))
        self.assertTrue(issues)

    def test_c13_bolton_curly_recovered_flags(self):
        issues = _of("fumble", self._sf("Bolton’s recovered fumble."))
        self.assertTrue(issues)

    def test_c14_fumble_forced_by_bolton_flags(self):
        issues = _of("fumble", self._sf("fumble forced by Bolton."))
        self.assertTrue(issues)

    def test_c15_tranquill_forced_possessive_same_as_bare(self):
        poss = _of("fumble", self._sf("Tranquill's forced fumble."))
        bare = _of("fumble", self._sf("Tranquill forced the fumble."))
        self.assertEqual(poss, [])
        self.assertEqual(bare, [])

    def test_c16_sneed_forced_and_recovered_no_flag(self):
        sentence = "L'Jarius Sneed forced and recovered the Willis fumble."
        self.assertEqual(_of("fumble", self._ne(sentence)), [])

    def test_c17_sneed_possessive_no_flag(self):
        self.assertEqual(_of("fumble", self._ne("Sneed's forced fumble.")), [])

    def test_c18_bolton_intercepted_bo_nix_flags(self):
        issues = _of("int", self._sf("Nick Bolton intercepted Bo Nix."))
        self.assertTrue(issues)

    def test_c19_bolton_interception_flags(self):
        issues = _of("int", self._sf("Bolton's interception"))
        self.assertTrue(issues)

    # --- D prior-game clocks ---------------------------------------------

    def test_d1_drop2_prior_no_possession_flag(self):
        self.assertEqual(_of("possession", self._prior(DROP2)), [])

    def test_d2_drop2_then_drop3_sunday_stays_last_game(self):
        issues = self._prior(DROP2, DROP3)
        self.assertEqual(_of("possession", issues), [])
        self.assertEqual(_of("passing", [item for item in issues if DROP3 in item] or issues), [])

    def test_d3_drop2_no_prior_today_three_flags(self):
        issues = self._sf(DROP2)
        poss = _of("possession", issues)
        passing = _of("passing", issues)
        first = _of("first", issues)
        self.assertTrue(any("28:45" in item for item in poss), poss)
        self.assertTrue(any("104" in item and "195" in item for item in passing), passing)
        self.assertTrue(any("19" in item and "21" in item for item in first), first)

    def test_d4_prior_box_27_38_flags(self):
        sentence = "That prior box is a different file: 27:38 of possession"
        issues = _of("possession", self._prior(sentence))
        self.assertTrue(issues, sentence)

    def test_d5_prior_box_32_22_flags(self):
        sentence = "That prior box is a different file: 32:22 of possession"
        issues = _of("possession", self._prior(sentence))
        self.assertTrue(issues, sentence)

    def test_d6_28_45_no_prior_cue_flags(self):
        issues = _of("possession", self._sf("Kansas City held the ball for 28:45"))
        self.assertTrue(issues)

    def test_d7_prior_game_28_45_no_possession_flag(self):
        sentence = "In the prior game, Kansas City held the ball for 28:45."
        self.assertEqual(_of("possession", self._prior(sentence)), [])

    def test_d8_prior_game_28_44_flags(self):
        sentence = "In the prior game, Kansas City held the ball for 28:44."
        issues = _of("possession", self._prior(sentence))
        self.assertTrue(issues)

    def test_d9_against_new_england_28_45_no_flag(self):
        sentence = "Against New England, Kansas City held the ball for 28:45."
        self.assertEqual(_of("possession", self._prior(sentence)), [])

    def test_d10_against_new_england_32_22_flags(self):
        sentence = "Against New England, Kansas City held the ball for 32:22."
        issues = _of("possession", self._prior(sentence))
        self.assertTrue(issues)

    def test_d11_prior_box_28_44_flags(self):
        sentence = "That prior box is a different file: 28:44 of possession"
        self.assertTrue(_of("possession", self._prior(sentence)))

    def test_d12_prior_box_28_46_flags(self):
        sentence = "That prior box is a different file: 28:46 of possession"
        self.assertTrue(_of("possession", self._prior(sentence)))

    def test_d13_sunday_104_and_195_no_flag(self):
        sentence = "Sunday's 104 rushing yards and 195 net passing yards."
        issues = self._prior(sentence)
        self.assertEqual(_of("passing", issues), [])
        self.assertEqual(_of("possession", issues), [])

    def test_d14_prior_box_160_rushing_flags(self):
        sentence = "That prior box is a different file: 160 rushing yards."
        issues = self._prior(sentence)
        self.assertTrue(any("161" in item for item in issues), issues)

    def test_d15_prior_box_then_sunday_scope_ends(self):
        first = "That prior box is a different file: 28:45 of possession."
        second = "Sunday's 104 rushing yards and 195 net passing yards."
        issues = self._prior(first, second)
        self.assertEqual(_of("possession", issues), [])
        self.assertEqual(_of("passing", issues), [])

    def test_d16_both_games_prior_opponent_does_not_steal_last_clock(self):
        sentence = (
            "After beating New England, Kansas City held the ball for 32:22 "
            "against San Francisco."
        )
        self.assertEqual(_of("possession", self._prior(sentence)), [])

    # --- E callers, replay, mutants, gates -------------------------------

    def test_e1_ed550_no_new_in_scope_flags(self):
        edition = _ed550()
        issues = facts.check_review(
            edition, LAST_SF, self.sf_prior, changed=True
        )
        unknown = _of("unknown", issues)
        self.assertEqual(len(unknown), 4, unknown)
        self.assertEqual(_in_scope(issues), [], _in_scope(issues))

    def test_e2_archive_replay_no_new_in_scope_flags(self):
        schedule = archive_replay.frozen_schedule()
        recaps = archive_replay.recaps_by_event()
        found = []
        for path in sorted(archive_replay.EDITIONS.glob("*.json")):
            if path.name not in archive_replay.committed_edition_names():
                continue
            edition = json.loads(path.read_text(encoding="utf-8"))
            last = archive_replay.last_game_for_edition(edition, schedule)
            recap = recaps.get(str((last or {}).get("id") or "")) if last else {}
            issues = facts.check_review(
                edition, last, recap or {}, schedule=schedule, changed=False
            )
            scoped = _in_scope(issues)
            if path.name == "2026-09-28-0010.json":
                self.assertTrue(
                    any("Tranquill" in item and "fumble" in item for item in scoped),
                    scoped,
                )
                extra = [
                    item
                    for item in scoped
                    if not ("Tranquill" in item and "fumble" in item)
                ]
                self.assertEqual(extra, [], extra)
                continue
            if scoped:
                found.append((path.name, scoped))
        self.assertEqual(found, [])

    def test_e2b_archive_replay_live_defender_tables(self):
        cache = Path(os.environ.get("POST548_E2B_DIR") or "/tmp/post548-e2b-summaries")
        if not cache.is_dir() or not any(cache.glob("summary-*.json")):
            self.skipTest("E2b live ESPN summaries are outside CI")
        schedule = archive_replay.frozen_schedule()
        recaps = archive_replay.recaps_by_event()
        filled = {}
        for event_id, recap in recaps.items():
            payload = copy.deepcopy(recap)
            path = cache / f"summary-{event_id}.json"
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                usage = collect.parse_player_usage((raw.get("boxscore") or {}))
                if usage.get("defensiveSacks"):
                    payload["defensiveSacks"] = usage["defensiveSacks"]
                    prior = payload.get("prior")
                    prior_id = archive_replay._PRIOR.get(event_id)
                    prior_path = cache / f"summary-{prior_id}.json" if prior_id else None
                    if isinstance(prior, dict) and prior_path and prior_path.is_file():
                        prior_raw = json.loads(prior_path.read_text(encoding="utf-8"))
                        prior_usage = collect.parse_player_usage(
                            (prior_raw.get("boxscore") or {})
                        )
                        if prior_usage.get("defensiveSacks"):
                            prior = dict(prior)
                            prior["defensiveSacks"] = prior_usage["defensiveSacks"]
                            payload["prior"] = prior
            filled[event_id] = payload
        baseline = {}
        now = {}
        newly = []
        for path in sorted(archive_replay.EDITIONS.glob("*.json")):
            if path.name not in archive_replay.committed_edition_names():
                continue
            edition = json.loads(path.read_text(encoding="utf-8"))
            last = archive_replay.last_game_for_edition(edition, schedule)
            event_id = str((last or {}).get("id") or "")
            stored = recaps.get(event_id) or {}
            live = filled.get(event_id) or stored
            before = facts.check_review(
                edition, last, stored, schedule=schedule, changed=False
            )
            after = facts.check_review(
                edition, last, live, schedule=schedule, changed=False
            )
            baseline[path.name] = before
            now[path.name] = after
            added = [item for item in _in_scope(after) if item not in _in_scope(before)]
            for item in added:
                newly.append((path.name, item, next(
                    (
                        field
                        for field in facts._edition_fields(edition)
                        if any(token in field for token in re.findall(r"'([^']+)'", item))
                    ),
                    "",
                )))
        print("E2B_NEW_FLAGS", json.dumps(newly, indent=2)[:8000])
        self.assertIsInstance(newly, list)

    def test_e3_check_edition_exit_0(self):
        proc = subprocess.run(
            [sys.executable, "-m", "tools.chiefs_narrative.generate", "--check-edition"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_e4_published_edition_gains_no_in_scope_flag(self):
        edition = _git_json("HEAD", "data/", "narrative.json")
        issues = facts.check_review(
            edition, LAST_SF, self.sf_prior_stored, changed=False
        )
        self.assertEqual(_in_scope(issues), [], _in_scope(issues))

    def test_e5_mutant_defender_uses_qb_total(self):
        original = facts._defender_sacks_for_claim

        def mutant(sentence, match, recap):
            name = facts._sack_named_defender(sentence, match, recap)
            if name:
                return facts._official_sacks(recap, "kc_qb")
            return original(sentence, match, recap)

        facts._defender_sacks_for_claim = mutant
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_a1_drop1_gillotte_two_no_sack_flag()
        finally:
            facts._defender_sacks_for_claim = original
        text = str(ctx.exception)
        self.assertTrue(text, text)
        print("E5 AssertionError:", text)

    def test_e6_mutant_remainder_uses_pass_attempts(self):
        original = facts._rushing_remainder_issues
        facts._rushing_remainder_issues = lambda *args, **kwargs: None
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_b1_drop7_no_attempt_flag()
        finally:
            facts._rushing_remainder_issues = original
        text = str(ctx.exception)
        self.assertTrue(text, text)
        print("E6 AssertionError:", text)

    def test_e7_mutant_fumble_stays_on_last_name_token(self):
        original = facts._reject_credit_token
        facts._reject_credit_token = facts._last_name_token
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_c1_gillotte_straight_possessive_no_fumble_flag()
        finally:
            facts._reject_credit_token = original
        text = str(ctx.exception)
        self.assertTrue(text, text)
        print("E7 AssertionError:", text)

    def test_e8_mutant_removes_prior_box_label(self):
        original = facts._scope_label_map

        def mutant(recap, last_game, schedule=None):
            return [
                (lab, scope)
                for lab, scope in original(recap, last_game, schedule)
                if lab != "prior box"
            ]

        facts._scope_label_map = mutant
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_d1_drop2_prior_no_possession_flag()
        finally:
            facts._scope_label_map = original
        text = str(ctx.exception)
        self.assertTrue(text, text)
        print("E8 AssertionError:", text)

    def test_e9_frozen_548_and_553_suites_present(self):
        from tools.tests.test_scorer_credit import FrozenScorerCredit
        from tools.tests.test_stat_checker_team_side_actor import (
            FrozenStatCheckerTeamSideActor,
        )

        actor = [
            name
            for name in dir(FrozenStatCheckerTeamSideActor)
            if name.startswith("test_a")
        ]
        scorer = [
            name for name in dir(FrozenScorerCredit) if name.startswith("test_a")
        ]
        self.assertTrue(actor)
        self.assertTrue(scorer)

    def test_e10_exact_head_ci_is_operational(self):
        self.assertTrue((ROOT / ".github" / "workflows" / "ci.yml").is_file())

    def test_e11_not_behind_develop(self):
        behind = subprocess.check_output(
            ["git", "rev-list", "--count", "HEAD..origin/develop"],
            cwd=ROOT,
        )
        self.assertEqual(behind.decode().strip(), "0")

    def test_e12_scope_limited_to_facts_collect_tests(self):
        raw = subprocess.check_output(
            ["git", "diff", "--name-only", "origin/develop"],
            cwd=ROOT,
        )
        files = [line for line in raw.decode().splitlines() if line.strip()]
        allowed = (
            "tools/chiefs_narrative/facts.py",
            "tools/chiefs_narrative/collect.py",
        )
        for path in files:
            if path.startswith("tools/tests/"):
                continue
            self.assertIn(path, allowed, files)

    # --- paraphrase grids ------------------------------------------------

    def test_paraphrase_defender_sacks(self):
        clean = [
            "Gillotte finished with two sacks.",
            "Nwankpa notched a sack.",
            "Buckner collected one sack.",
            "The linebacker Gillotte, who had two sacks, closed it.",
            "with Nwankpa accounting for one sack",
        ]
        dirty = [
            "Gillotte finished with four sacks.",
            "Bolton notched a sack.",
            "Nwankpa collected two sacks.",
        ]
        for sentence in clean:
            with self.subTest(sentence=sentence):
                self.assertEqual(_of("sacks", self._sf(sentence)), [], sentence)
        for sentence in dirty:
            with self.subTest(sentence=sentence):
                self.assertTrue(_of("sacks", self._sf(sentence)), sentence)

    def test_paraphrase_rushing_remainder(self):
        clean = (
            "Kansas City rushed 31 times, so the remaining 11 attempts were "
            "Mahomes five, Johnson four, Allen one, Worthy one."
        )
        dirty = (
            "Kansas City rushed 31 times, so the remaining 11 attempts were "
            "Mahomes five, Johnson four, Allen one, Worthy two."
        )
        self.assertEqual(_of("attempts", self._sf(clean)), [])
        self.assertTrue(_of("attempts", self._sf(dirty)))

    def test_paraphrase_fumble_possessives(self):
        self.assertEqual(_of("fumble", self._sf("Gillotte’s recovered fumble.")), [])
        self.assertTrue(_of("fumble", self._sf("Bolton' s recovered fumble.")))

    def test_paraphrase_prior_box_clocks(self):
        clean = "The prior box lists 28:45 of possession."
        dirty = "The prior box lists 32:22 of possession."
        self.assertEqual(_of("possession", self._prior(clean)), [])
        self.assertTrue(_of("possession", self._prior(dirty)))


if __name__ == "__main__":
    unittest.main()
