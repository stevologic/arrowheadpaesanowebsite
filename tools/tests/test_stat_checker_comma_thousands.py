"""Karen frozen list: checker thousands grouping (sha d0c0f0c8).

Checker + tests only. Every extracted count accepts valid thousands
grouping (1-3 leading digits, then one or more ',ddd' groups) and
rejects invalid comma groups.
"""
from __future__ import annotations

import copy
import re
import unittest

from tools.chiefs_narrative import facts
from tools.tests.archive_replay import load_recap
from tools.tests.test_stat_checker_team_side_actor import LAST_SF, _sf_review

# A1: token -> expected int/float, or None for rejection.
A1_TABLE = (
    ("1,169", 1169),
    ("12,345", 12345),
    ("1,000,000", 1000000),
    ("999", 999),
    ("1,169.", 1169),
    ("(1,169)", 1169),
    ("1,169-yard", 1169),
    ("-1,169", -1169),
    ("1.5", 1.5),
    ("1,5", None),
    ("1,16", None),
    ("12,3456", None),
)


def _rush_issues(issues: list[str]) -> list[str]:
    return [item for item in issues if "rushing" in item]


class FrozenCheckerCommaThousands(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sf = load_recap("401873153")
        cls.truth_1169 = copy.deepcopy(cls.sf)
        cls.truth_1169["kc"] = dict(cls.sf.get("kc") or {})
        cls.truth_1169["kc"]["rushingYards"] = "1,169"

    def _check(self, sentence: str, recap=None):
        return facts.check_review(
            _sf_review(sentence), LAST_SF, recap if recap is not None else self.sf
        )

    # --- A1 -----------------------------------------------------------------

    def test_a1_extract_number_table(self):
        for token, expected in A1_TABLE:
            with self.subTest(token=token):
                got = facts._extract_number(token)
                self.assertEqual(got, expected, (token, got, expected))
                if expected is None:
                    self.assertIsNone(facts._parse_count(token), token)
                    self.assertNotEqual(got, 15, token)
                    self.assertNotEqual(facts._parse_count(token), 15, token)

    def test_a1_invalid_groups_do_not_become_stripped_ints(self):
        self.assertIsNone(facts._extract_number("1,5"))
        self.assertIsNone(facts._parse_count("1,5"))
        self.assertNotEqual(facts._extract_number("1,5"), 15)
        self.assertIsNone(facts._extract_number("1,16"))
        self.assertNotEqual(facts._extract_number("1,16"), 116)
        self.assertIsNone(facts._extract_number("12,3456"))
        self.assertNotEqual(facts._extract_number("12,3456"), 123456)
        self.assertEqual(facts._TEAM_RUSH_YARDS.findall("1,5 rush yards"), [])
        self.assertEqual(facts._TEAM_RUSH_YARDS.findall("1,16 rush yards"), [])
        self.assertEqual(facts._TEAM_RUSH_YARDS.findall("12,3456 rush yards"), [])

    # --- A2 callers of _extract_number --------------------------------------

    def test_a2_leader_stat_yards(self):
        recap = {
            "leaders": [
                {"category": "rushing", "player": "Kareem Hunt", "value": "1,169 YDS"}
            ],
            "touches": [{"player": "Isiah Pacheco", "rushingYards": "1,000"}],
        }
        rows = facts._leader_stat_yards(recap, "rushing")
        self.assertEqual(rows.get("kareem hunt"), 1169)
        self.assertEqual(rows.get("hunt"), 1169)
        self.assertEqual(rows.get("isiah pacheco"), 1000)
        empty = facts._leader_stat_yards(
            {"leaders": [{"category": "rushing", "player": "Hunt", "value": "1,5 YDS"}]},
            "rushing",
        )
        self.assertFalse(empty)

    def test_a2_kick_yards_from_fg_text(self):
        self.assertEqual(
            facts._kick_yards_from_fg_text("a 1,169-yard field goal"),
            1169,
        )
        self.assertEqual(facts._kick_yards_from_fg_text("33-yard field goal"), 33)
        self.assertIsNone(facts._kick_yards_from_fg_text("a 1,5-yard field goal"))

    def test_a2_parse_count_word(self):
        self.assertEqual(facts._parse_count_word("1,169"), 1169)
        self.assertEqual(facts._parse_count_word("two"), 2)
        self.assertIsNone(facts._parse_count_word("1,5"))

    def test_a2_box_yards_int(self):
        self.assertEqual(facts._box_yards_int("1,169"), 1169)
        self.assertEqual(facts._box_yards_int("104"), 104)
        self.assertIsNone(facts._box_yards_int("1,5"))
        self.assertIsNone(facts._box_yards_int("12,3456"))

    def test_a2_check_td_yards(self):
        recap = copy.deepcopy(self.sf)
        recap["scoringPlays"] = list(recap.get("scoringPlays") or []) + [
            {
                "type": "TD",
                "yards": 1169,
                "team": "KC",
                "player": "Hunt",
                "kcScore": 20,
                "oppScore": 9,
            }
        ]
        clean = facts._check_td_yards("Hunt scored on a 1,169-yard run.", recap, LAST_SF)
        self.assertFalse(
            any("yardage" in item and "1169" in item for item in clean), clean
        )
        flagged = facts._check_td_yards("Hunt scored on a 1,196-yard run.", recap, LAST_SF)
        self.assertTrue(any("1196" in item for item in flagged), flagged)

    def test_a2_check_entire_score_claim(self):
        sentence = "Those 1,169 scores were the entire 20."
        match = facts._ENTIRE_SCORES.search(sentence)
        self.assertIsNotNone(match)
        self.assertEqual(facts._extract_number(match.group("count")), 1169)
        # Claimed 1 (too low) still flags; grouped 1,169 is not read as 1.
        low = facts._check_entire_score_claim(
            "Those 1 scores were the entire 20.", LAST_SF, self.sf
        )
        self.assertTrue(any("those 1 scores" in item for item in low), low)
        grouped = facts._check_entire_score_claim(sentence, LAST_SF, self.sf)
        self.assertFalse(any("those 1 scores" in item for item in grouped), grouped)

    def test_a2_check_fg_claims(self):
        issues = facts._check_fg_claims(
            "Tucker hit a 1,169-yard field goal.", self.sf, LAST_SF
        )
        self.assertTrue(any("1169" in item for item in issues), issues)

    def test_a2_claim_yardages(self):
        self.assertIn(1169, facts._claim_yardages("the 1,169-yard catch"))
        self.assertNotIn(15, facts._claim_yardages("the 1,5-yard catch"))
        self.assertNotIn(5, facts._claim_yardages("the 1,5-yard catch"))

    def test_a2_parse_pass_line(self):
        self.assertEqual(
            facts._parse_pass_line("20-of-24, 1,169 yards"),
            (20, 24, 1169),
        )
        self.assertEqual(
            facts._parse_pass_line("20-of-24, 246 yards"),
            (20, 24, 246),
        )
        none_yds = facts._parse_pass_line("20-of-24, 1,5 yards")
        self.assertTrue(none_yds is None or none_yds[2] is None, none_yds)

    def test_a2_resolve_timeline_event(self):
        events = [
            {"kind": "td", "yards": 1169, "player": "Hunt", "pair": (6, 0), "blob": "hunt"}
        ]
        hit = facts._resolve_timeline_event("Hunt's 1,169-yard touchdown", events)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.get("yards"), 1169)

    def test_a2_parse_count(self):
        self.assertEqual(facts._parse_count("1,169"), 1169)
        self.assertEqual(facts._parse_count("twenty-two"), 22)
        self.assertEqual(facts._parse_count("1.5"), 1.5)
        self.assertIsNone(facts._parse_count("1,5"))
        self.assertIsNone(facts._parse_count("1,16"))
        self.assertIsNone(facts._parse_count("12,3456"))

    def test_a2_check_team_yards(self):
        issues = facts._check_team_yards(
            "Kansas City had 1,169 rush yards.", self.truth_1169, LAST_SF
        )
        self.assertEqual(_rush_issues(issues), [], issues)
        mismatch = facts._check_team_yards(
            "Kansas City had 1,196 rush yards.", self.truth_1169, LAST_SF
        )
        self.assertTrue(
            any("1196" in item and "1169" in item for item in _rush_issues(mismatch)),
            mismatch,
        )
        self.assertEqual(
            facts._TEAM_RUSH_YARDS.findall("Kansas City had 1,169 rush yards."),
            ["1,169"],
        )

    def test_a2_player_carry_line(self):
        recap = copy.deepcopy(self.sf)
        recap["touches"] = [
            {
                "player": "Kareem Hunt",
                "rushes": 12,
                "rushingYards": 1169,
            }
        ]
        recap["leaders"] = [
            {"category": "rushing", "player": "Kareem Hunt", "value": "1,169 YDS"}
        ]
        clean = facts._check_team_yards(
            "Hunt carried 12 times for 1,169 yards.", recap, LAST_SF
        )
        self.assertFalse(any("player rushing" in item for item in clean), clean)
        flagged = facts._check_team_yards(
            "Hunt carried 12 times for 1,196 yards.", recap, LAST_SF
        )
        self.assertTrue(any("1196" in item for item in flagged), flagged)

    def test_a2_box_int(self):
        self.assertEqual(facts._box_int({"rushingYards": "1,169"}, "rushingYards"), 1169)
        self.assertEqual(facts._box_int({"firstDowns": "21"}, "firstDowns"), 21)
        self.assertIsNone(facts._box_int({"rushingYards": "1,5"}, "rushingYards"))
        self.assertEqual(facts._box_int({"kcScore": 20}, "kcScore"), 20)

    def test_a2_check_box_clocks_first_downs_and_game_yards(self):
        recap = copy.deepcopy(self.sf)
        recap["kc"] = dict(recap.get("kc") or {})
        recap["kc"]["firstDowns"] = "1,169"
        recap["kc"]["totalYards"] = "1,000"
        fd_clean = facts._check_box_clocks(
            "Kansas City had 1,169 first downs.", recap, LAST_SF
        )
        self.assertFalse(any("first downs 1169" in item for item in fd_clean), fd_clean)
        fd_bad = facts._check_box_clocks(
            "Kansas City had 1,196 first downs.", recap, LAST_SF
        )
        self.assertTrue(any("1196" in item for item in fd_bad), fd_bad)
        yards_clean = facts._check_box_clocks(
            "Kansas City's 1,000-yard night stayed on the ground.", recap, LAST_SF
        )
        self.assertFalse(
            any("game yards 1000 disagrees" in item for item in yards_clean),
            yards_clean,
        )

    def test_a2_sack_leader_entry(self):
        recap = {
            "leaders": [
                {"category": "sacks", "player": "Chris Jones", "value": "1,169 SACKS"}
            ]
        }
        player, value = facts._sack_leader_entry(recap)
        self.assertEqual(player, "Chris Jones")
        self.assertEqual(value, 1169.0)
        half = {
            "leaders": [
                {"category": "sacks", "player": "Chris Jones", "value": "2.5 SACKS"}
            ]
        }
        _, half_value = facts._sack_leader_entry(half)
        self.assertEqual(half_value, 2.5)

    def test_a2_claimed_box_stats(self):
        stats = dict(facts._claimed_box_stats("1,169 rush yards, 21 first downs"))
        self.assertEqual(stats.get("rushingYards"), 1169)
        self.assertEqual(stats.get("firstDowns"), 21)
        invalid = dict(facts._claimed_box_stats("1,5 rush yards"))
        self.assertNotIn("rushingYards", invalid)

    def test_a2_parse_count_callers_real_inputs(self):
        self.assertEqual(facts._claimed_play_yards("a 1,169-yard burst"), 1169)
        self.assertEqual(facts._claimed_play_yards("ran for 1,169 yards"), 1169)
        self.assertIsNone(facts._claimed_play_yards("a 1,5-yard burst"))
        leads = facts._claimed_lead_values("1,169 receiving yards")
        self.assertEqual(leads.get("receiving_yards"), 1169)
        hits = facts._claimed_hit_total("eight quarterback hits")
        self.assertEqual(hits, 8)
        self.assertEqual(facts._claimed_hit_total("1,169 quarterback hits"), 1169)
        self.assertEqual(
            facts._claimed_miss_count("one miss from 33", 33),
            1,
        )

    # --- A3 -----------------------------------------------------------------

    def test_a3_comma_rush_yards_matches_1169_truth(self):
        issues = self._check("Kansas City had 1,169 rush yards.", self.truth_1169)
        self.assertEqual(_rush_issues(issues), [], issues)

    def test_a3_wrong_1196_is_mismatch(self):
        issues = self._check("Kansas City had 1,196 rush yards.", self.truth_1169)
        self.assertTrue(
            any(
                "team rushing 1196 disagrees with ESPN 1169" in item
                for item in issues
            ),
            issues,
        )

    def test_a3_bare_169_is_mismatch(self):
        issues = self._check("Kansas City had 169 rush yards.", self.truth_1169)
        self.assertTrue(
            any(
                "team rushing 169 disagrees with ESPN 1169" in item
                for item in issues
            ),
            issues,
        )

    def test_a3_does_not_read_1169_as_169(self):
        self.assertEqual(
            facts._TEAM_RUSH_YARDS.findall("1,169 rush yards"),
            ["1,169"],
        )
        issues = facts._check_team_yards(
            "1,169 rush yards", self.truth_1169, LAST_SF
        )
        self.assertEqual(_rush_issues(issues), [], issues)

    # --- A4 non-regression --------------------------------------------------

    def test_a4_scores_date_list_clock_unchanged(self):
        self.assertEqual(self._check("Kansas City won 20-9."), [])
        final_2417 = self._check("The final was 24-17.")
        self.assertTrue(
            any("score 24-17 is not the official final" in item for item in final_2417),
            final_2417,
        )
        self.assertEqual(self._check("Jan. 2, 2027"), [])
        self.assertEqual(self._check("The list is 1, 2, 3."), [])
        self.assertEqual(self._check("Kickoff is at 6:00."), [])
        self.assertEqual(self._check("Kansas City had 104 rush yards."), [])

    def test_a4_date_and_list_commas_do_not_merge(self):
        found = [
            facts._extract_number(match.group(1))
            for match in re.finditer(
                rf"{facts._THOUSANDS_BOUND}({facts._ANY_INT}){facts._THOUSANDS_TAIL}",
                "Jan. 2, 2027",
            )
        ]
        self.assertEqual(found, [2, 2027])
        self.assertNotIn(22027, found)
        listed = [
            facts._extract_number(match.group(1))
            for match in re.finditer(
                rf"{facts._THOUSANDS_BOUND}({facts._ANY_INT}){facts._THOUSANDS_TAIL}",
                "1, 2, 3",
            )
        ]
        self.assertEqual(listed, [1, 2, 3])
        self.assertIsNone(facts._extract_number("6:00"))
        self.assertIsNone(facts._parse_count("20-9"))
        self.assertIsNone(facts._parse_count("24-17"))

    def test_a4_correct_game_rush_still_clean(self):
        self.assertEqual(
            _rush_issues(self._check("Kansas City had 104 rush yards.")),
            [],
        )

    def test_a2_swap_count_keeps_word_boundaries(self):
        # `\b` around `_COUNT_NUM` so "four" inside "fourth" is not a second
        # count, while grouped `1,169` still swaps as one token.
        sentence = (
            "Kansas City had 4 first downs against the fourth-ranked defense."
        )
        self.assertEqual(
            facts._swap_count_in_sentence(sentence, 4, 21),
            "Kansas City had 21 first downs against the fourth-ranked defense.",
        )
        self.assertEqual(
            facts._swap_count_in_sentence(
                "Kansas City had 1,169 rush yards.", 1169, 1170
            ),
            "Kansas City had 1170 rush yards.",
        )
        self.assertIsNone(
            facts._swap_count_in_sentence("Kansas City had 1,5 rush yards.", 15, 104)
        )


if __name__ == "__main__":
    unittest.main()
