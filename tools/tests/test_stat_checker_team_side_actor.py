"""Karen frozen list: stat-checker team / side / actor (sha256 dc64f63c).

Checker + tests only. Fix 1 (TD path / official_count_by_team / _count_issue)
is not changed; A1 and Fix-1 C/D rows are regression tests at frozen expected
outcomes.
"""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from tools.chiefs_narrative import facts, generate
from tools.tests import archive_replay
from tools.tests.archive_replay import load_recap

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REJECTED = json.loads(
    (FIXTURES / "rejected_sentences.json").read_text(encoding="utf-8")
)
REJECTED_BY_ID = {item["id"]: item for item in REJECTED["items"]}

LAST_SF = {
    "id": "401873153",
    "completed": True,
    "kcScore": 20,
    "oppScore": 9,
    "opponent": "San Francisco 49ers",
    "opponentAbbr": "SF",
    "opponentShort": "49ers",
}
LAST_MIA = {
    "id": "401872952",
    "completed": True,
    "kcScore": 24,
    "oppScore": 10,
    "opponent": "Miami Dolphins",
    "opponentAbbr": "MIA",
    "date": "2026-09-27T17:00:00Z",
}
LAST_LV = {
    "id": "401872976",
    "completed": True,
    "kcScore": 30,
    "oppScore": 27,
    "opponent": "Las Vegas Raiders",
    "opponentAbbr": "LV",
    "date": "2026-10-04T20:25:00Z",
}
LAST_JETS = {
    "id": "401873045",
    "completed": True,
    "kcScore": 35,
    "oppScore": 12,
    "opponent": "New York Jets",
    "opponentAbbr": "NYJ",
}

A1_SENTENCES = (
    "Eleven drives produced two touchdowns and two made field goals, plus a Justin Tucker 33-yard miss wide right at Q4 3:32 and an earlier turnover on downs when Mahomes missed Kelce short middle.",
    "Possession of 32:22 should have produced more than two touchdowns.",
    "Two touchdowns from the 4 and the 3, two made field goals of unknown credit, and Tucker's wide-right 33.",
    "The two touchdowns came from the 4 and the 3.",
    "Field position, hidden yards, and two touchdowns will cover a seven-point spread if the defense travels.",
    "Mahomes was 23-of-35 for 196 yards, two touchdowns, one interception, one sack, and six hits, rating 87.3.",
    "Kansas City scored two touchdowns.",
)
A2 = "Drue Tranquill's interception and his recovery of the Gillotte forced fumble closed the game without a San Francisco touchdown."
A3 = "Karlaftis was in the picture on Tranquill's interception play text."
A4 = "The Kelce interception gave San Francisco a short field story it otherwise could not build."
A5 = "Three San Francisco giveaways covered a Kansas City interception and a missed kick."
A6 = "The call sheet should be shorter than the San Francisco one, because 35 attempts and two touchdowns is not the SoFi target."
A7 = "Cover-2 shells and a zone blitz are Spagnuolo signatures, and they fit a quarterback who just went 20-of-33 with three sacks."
A8 = "San Francisco allowed three sacks and eight quarterback hits to Kansas City."
A9_SENTENCES = (
    "Brock Purdy was 20-of-33 with three sacks, a 53.3 rating, and six complementary hits from a pass rush that also put eight quarterback hits on the sheet from the Kansas City side.",
    "Purdy's 20 completions came with three sacks and a 53.3 rating.",
    "a pass rush that just put three sacks on the opposing quarterback.",
    "coverage that turned deep shots into Williams' interception and incompletions.",
    "Nohl Williams intercepted Purdy's deep middle throw intended for Demarcus Robinson at the Kansas City 5. At Q4 4:02, Drue Tranquill intercepted a short middle throw intended for McCaffrey, with George Karlaftis in the tackle picture on the play text. Kansas City recorded one giveaway of its own: Fred Warner intercepted Mahomes on a short left throw intended for Travis Kelce at Q3 3:17.",
)

B2 = (
    "Led Chiefs wideouts in receiving yards and had two touchdowns on the "
    "season ledger cited by Arrowhead Pride."
)
B5 = "Mahomes finished a 40-attempt afternoon, not a 30-attempt fantasy."
B10 = "It is a call for this Sunday, not a story about the Allegiant interception."
B11 = (
    "Call a simulated pressure with a rusher dropping; do not tell the room "
    "the Las Vegas interception was a blitz."
)


def _rejected(item_id: str) -> str:
    return REJECTED_BY_ID[item_id]["sentence"]


def _review(opponent: str, score: str, *sentences: str, **fields) -> dict:
    review = {
        "opponent": opponent,
        "result": "W",
        "score": score,
        "lede": sentences[0] if sentences else f"Kansas City beat {opponent} {score}.",
        "analysis": [{"body": sentence} for sentence in sentences],
    }
    review.update(fields)
    return {"lastGameReview": review}


def _sf_review(*sentences: str, **fields) -> dict:
    return _review("San Francisco 49ers", "KC 20–9", *sentences, **fields)


def _mia_review(*sentences: str, **fields) -> dict:
    return _review("Miami Dolphins", "KC 24–10", *sentences, **fields)


def _lv_review(*sentences: str, **fields) -> dict:
    return _review("Las Vegas Raiders", "KC 30–27", *sentences, **fields)


def _of(kind: str, issues: list[str]) -> list[str]:
    if kind == "td":
        return [item for item in issues if "touchdown count" in item]
    if kind == "fg":
        return [item for item in issues if "field-goal count" in item]
    if kind == "attempts":
        return [item for item in issues if "pass attempts" in item]
    if kind == "sacks":
        return [item for item in issues if item.startswith("sacks ")]
    if kind == "int":
        return [item for item in issues if "turnover credit" in item]
    if kind == "hits":
        return [item for item in issues if "quarterback hits" in item or "QB hits" in item]
    raise AssertionError(kind)


def _add_scoring_play(recap: dict, play: dict) -> dict:
    out = copy.deepcopy(recap)
    plays = list(out.get("scoringPlays") or [])
    plays.append(play)
    out["scoringPlays"] = plays
    return out


class FrozenStatCheckerTeamSideActor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sf = load_recap("401873153")
        cls.mia = load_recap("401872952")
        cls.lv = load_recap("401872976")
        cls.jets = load_recap("401873045")
        assert cls.sf.get("passing"), "49ers recap fixture missing passing"
        assert cls.sf.get("oppAbbr") == "SF"
        assert facts.official_count_by_team(cls.sf, "td") == {"KC": 2}

    def _sf(self, *sentences, **fields):
        return facts.check_review(
            _sf_review(*sentences, **fields), LAST_SF, self.sf
        )

    def _mia(self, *sentences, **fields):
        return facts.check_review(
            _mia_review(*sentences, **fields), LAST_MIA, self.mia
        )

    def _lv(self, *sentences, **fields):
        return facts.check_review(
            _lv_review(*sentences, **fields), LAST_LV, self.lv
        )

    def _sf_on(self, recap, *sentences):
        return facts.check_review(_sf_review(*sentences), LAST_SF, recap)

    # --- A must-pass -------------------------------------------------

    def test_a1_two_touchdowns_do_not_flag(self):
        for sentence in A1_SENTENCES:
            with self.subTest(sentence=sentence):
                self.assertEqual(_of("td", self._sf(sentence)), [], sentence)

    def test_a1_q4_play_clock_does_not_window_bind(self):
        # Published Week 16 Review recap sentence: play-clock "Q4 4:07"
        # is not a count window. Whole-game KC 2 TD / 2 FG, SF 3 FG.
        sentence = (
            "Walker's 3-yard touchdown catch from Mahomes at Q4 4:07, "
            "with Tucker's extra point, to make the final 20-9. "
            "Two Kansas City touchdowns, two Kansas City field goals, "
            "three San Francisco field goals."
        )
        issues = self._sf(sentence)
        self.assertEqual(_of("td", issues), [], issues)
        self.assertEqual(_of("fg", issues), [], issues)

    def test_count_scope_published_week16_clock_stays_clean(self):
        self.test_a1_q4_play_clock_does_not_window_bind()

    def test_count_scope_q4_clock_timestamp_true(self):
        sentence = "Kansas City scored two touchdowns at Q4 4:07."
        issues = _of("td", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_count_scope_q4_clock_timestamp_one_off(self):
        sentence = "Kansas City scored one touchdown at Q4 4:07."
        issues = _of("td", self._sf(sentence))
        self.assertTrue(
            any("KC touchdown count 1 disagrees with ESPN 2" in item for item in issues),
            issues,
        )

    def test_count_scope_split_sentence_true(self):
        sentence = "Q4 4:07. Kansas City scored two touchdowns."
        issues = _of("td", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_count_scope_split_sentence_one_off(self):
        sentence = "Q4 4:07. Kansas City scored one touchdown."
        issues = _of("td", self._sf(sentence))
        self.assertTrue(
            any("KC touchdown count 1 disagrees with ESPN 2" in item for item in issues),
            issues,
        )

    def test_count_scope_in_q4_true(self):
        sentence = "Kansas City scored one touchdown in Q4."
        issues = _of("td", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_count_scope_in_q4_one_off(self):
        sentence = "Kansas City scored two touchdowns in Q4."
        issues = _of("td", self._sf(sentence))
        self.assertTrue(
            any("KC touchdown count 2 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_count_scope_bare_q4_true(self):
        sentence = "Kansas City scored one touchdown Q4."
        issues = _of("td", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_count_scope_bare_q4_one_off(self):
        sentence = "Kansas City scored two touchdowns Q4."
        issues = _of("td", self._sf(sentence))
        self.assertTrue(
            any("KC touchdown count 2 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_a2_tranquills_interception_what_worked(self):
        issues = self._sf(A2)
        self.assertEqual(_of("int", issues), [], issues)

    def test_a3_tranquills_interception_matchup_note(self):
        issues = self._sf(A3)
        self.assertEqual(_of("int", issues), [], issues)

    def test_a4_kelce_target_is_not_interceptor(self):
        issues = self._sf(A4)
        self.assertEqual(_of("int", issues), [], issues)

    def test_a5_kansas_city_interception_is_team_credit(self):
        issues = self._sf(A5)
        self.assertEqual(_of("int", issues), [], issues)

    def test_a6_thirty_five_attempts_bind_kc_not_sf(self):
        issues = self._sf(A6)
        self.assertEqual(_of("attempts", issues), [], issues)

    def test_a7_twenty_of_thirty_three_is_purdy_sacks(self):
        issues = self._sf(A7)
        self.assertEqual(_of("sacks", issues), [], issues)

    def test_a8_san_francisco_allowed_three_sacks(self):
        issues = self._sf(A8)
        self.assertEqual(_of("sacks", issues), [], issues)
        match = list(facts._SACK_COUNT.finditer(A8))
        self.assertTrue(match, A8)
        self.assertEqual(facts._pressure_side(A8, match[0], self.sf), "opp_qb")

    def test_a9_existing_true_rows_stay_clean(self):
        for sentence in A9_SENTENCES:
            with self.subTest(sentence=sentence):
                issues = self._sf(sentence)
                self.assertEqual(_of("int", issues), [], issues)
                self.assertEqual(_of("sacks", issues), [], issues)
                self.assertEqual(_of("attempts", issues), [], issues)
                self.assertEqual(_of("td", issues), [], issues)

    # --- B must-still-flag -------------------------------------------

    def test_b1_two_kc_tds_vs_miami_three(self):
        sentence = _rejected("real-unqualified-two-kc-tds")
        issues = _of("td", self._mia(sentence))
        self.assertTrue(issues, sentence)
        self.assertTrue(
            any("KC touchdown count 2 disagrees with ESPN 3" in item for item in issues),
            issues,
        )

    def test_b2_season_ledger_two_tds_still_flag(self):
        issues = _of("td", self._lv(B2))
        self.assertTrue(issues, B2)
        self.assertTrue(
            any(
                "KC touchdown count 2 disagrees with ESPN 4" in item
                and "two touchdowns" in item
                for item in issues
            ),
            issues,
        )

    def test_b3_mahomes_threw_40_in_miami(self):
        sentence = _rejected("v8-threw-40-passes")
        issues = _of("attempts", self._mia(sentence))
        self.assertTrue(
            any(
                "pass attempts 40 disagrees with ESPN 24 for Patrick Mahomes" in item
                for item in issues
            ),
            issues,
        )

    def test_b4_attempted_30_passes_kc_default(self):
        sentence = _rejected("v10-attempted-30-passes")
        issues = _of("attempts", self._mia(sentence))
        self.assertTrue(
            any(
                "pass attempts 30 disagrees with ESPN 24 for Patrick Mahomes" in item
                for item in issues
            ),
            issues,
        )

    def test_b5_mahomes_40_attempt_vs_lv_30(self):
        issues = _of("attempts", self._lv(B5))
        self.assertTrue(
            any("pass attempts 40 disagrees with ESPN 30" in item for item in issues),
            issues,
        )

    def test_b6_mahomes_sacked_three_in_miami(self):
        sentence = _rejected("v8-sacked-three-times")
        issues = _of("sacks", self._mia(sentence))
        self.assertTrue(
            any("sacks 3 disagrees with ESPN 0" in item for item in issues),
            issues,
        )

    def test_b7_miami_defense_recorded_two_sacks(self):
        sentence = _rejected("v12-miami-defense-two-sacks")
        issues = _of("sacks", self._mia(sentence))
        self.assertTrue(
            any("sacks 2 disagrees with ESPN 0" in item for item in issues),
            issues,
        )

    def test_b8_miami_sacked_mahomes_twice(self):
        sentence = _rejected("v10-miami-sacked-mahomes-twice")
        issues = _of("sacks", self._mia(sentence))
        self.assertTrue(
            any("sacks 2 disagrees with ESPN 0" in item for item in issues),
            issues,
        )

    def test_b9_bolton_intercepted_bo_nix(self):
        issues = _of("int", self._mia("Nick Bolton intercepted Bo Nix."))
        self.assertTrue(
            any(
                "turnover credit: Bolton is not who ESPN lists as the interceptor"
                in item
                and "Bolton intercepted" in item
                for item in issues
            ),
            issues,
        )

    def test_b10_allegiant_venue_credit(self):
        issues = _of("int", self._lv(B10))
        self.assertTrue(
            any(
                "turnover credit: Allegiant is not who ESPN lists as the interceptor"
                in item
                for item in issues
            ),
            issues,
        )

    def test_b11_vegas_team_did_not_intercept(self):
        issues = _of("int", self._lv(B11))
        self.assertTrue(
            any("Vegas" in item and "interceptor" in item for item in issues)
            or any("Vegas is not the team that intercepted" in item for item in issues),
            issues,
        )

    # --- C escape-hatch rows -----------------------------------------

    def _inconsistent_points(self):
        recap = copy.deepcopy(self.sf)
        plays = list(recap.get("scoringPlays") or [])
        last = dict(plays[-1])
        last["kcScore"] = 27
        plays[-1] = last
        recap["scoringPlays"] = plays
        return recap

    def _with_kc_safety(self):
        recap = copy.deepcopy(self.sf)
        last = (recap.get("scoringPlays") or [])[-1]
        return _add_scoring_play(
            recap,
            {
                "quarter": 4,
                "clock": "0:45",
                "type": "safety",
                "player": "",
                "yards": 0,
                "team": "KC",
                "kcScore": 22,
                "oppScore": last.get("oppScore"),
            },
        )

    def _with_two_point(self):
        recap = copy.deepcopy(self.sf)
        last = dict((recap.get("scoringPlays") or [])[-1])
        last["kcScore"] = 21
        recap["scoringPlays"][-1] = last
        recap["scoringPlays"] = list(recap["scoringPlays"]) + [
            {
                "quarter": 4,
                "clock": "4:07",
                "type": "two-point conversion",
                "player": "",
                "yards": 0,
                "team": "KC",
                "kcScore": 21,
                "oppScore": last.get("oppScore"),
            }
        ]
        return recap

    def _missed_xp(self):
        recap = copy.deepcopy(self.sf)
        last = dict((recap.get("scoringPlays") or [])[-1])
        last["kcScore"] = 19
        recap["scoringPlays"][-1] = last
        return recap

    def _sf_return_td(self):
        recap = copy.deepcopy(self.sf)
        last = (recap.get("scoringPlays") or [])[-1]
        return _add_scoring_play(
            recap,
            {
                "quarter": 4,
                "clock": "0:20",
                "type": "interception touchdown",
                "player": "Fred Warner",
                "yards": 42,
                "team": "SF",
                "kcScore": last.get("kcScore"),
                "oppScore": 16,
            },
        )

    def test_c1_inconsistent_table_three_tds_flags(self):
        recap = self._inconsistent_points()
        issues = _of("td", self._sf_on(recap, "Kansas City scored three touchdowns."))
        self.assertTrue(
            any("KC touchdown count 3 disagrees with ESPN 2" in item for item in issues),
            issues,
        )

    def test_c2_inconsistent_table_true_two_tds_pass(self):
        recap = self._inconsistent_points()
        issues = _of("td", self._sf_on(recap, "Kansas City scored two touchdowns."))
        self.assertEqual(issues, [], issues)

    def test_c3_safety_does_not_become_a_td(self):
        recap = self._with_kc_safety()
        issues = _of("td", self._sf_on(recap, "Kansas City scored two touchdowns."))
        self.assertEqual(issues, [], issues)

    def test_c4_safety_wrong_claim_flags(self):
        recap = self._with_kc_safety()
        issues = _of("td", self._sf_on(recap, "Kansas City scored three touchdowns."))
        self.assertTrue(
            any("KC touchdown count 3 disagrees with ESPN 2" in item for item in issues),
            issues,
        )

    def test_c5_two_point_does_not_become_a_td(self):
        recap = self._with_two_point()
        issues = _of("td", self._sf_on(recap, "Kansas City scored two touchdowns."))
        self.assertEqual(issues, [], issues)

    def test_c6_two_point_n_minus_one_flags(self):
        recap = self._with_two_point()
        issues = _of("td", self._sf_on(recap, "Kansas City scored one touchdown."))
        self.assertTrue(
            any("KC touchdown count 1 disagrees with ESPN 2" in item for item in issues),
            issues,
        )

    def test_c7_missed_xp_does_not_remove_a_td(self):
        recap = self._missed_xp()
        issues = _of("td", self._sf_on(recap, "Kansas City scored two touchdowns."))
        self.assertEqual(issues, [], issues)

    def test_c8_missed_xp_n_plus_one_flags(self):
        recap = self._missed_xp()
        issues = _of("td", self._sf_on(recap, "Kansas City scored three touchdowns."))
        self.assertTrue(
            any("KC touchdown count 3 disagrees with ESPN 2" in item for item in issues),
            issues,
        )

    def test_c9_return_td_counts_for_sf(self):
        recap = self._sf_return_td()
        issues = _of("td", self._sf_on(recap, "San Francisco scored one touchdown."))
        self.assertEqual(issues, [], issues)

    def test_c10_return_td_wrong_claim_flags(self):
        recap = self._sf_return_td()
        issues = _of("td", self._sf_on(recap, "San Francisco scored two touchdowns."))
        self.assertTrue(
            any("SF touchdown count 2 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_c11_quarterback_sacked_three_flags_kc_side(self):
        sentence = "The quarterback was sacked three times."
        issues = _of("sacks", self._sf(sentence))
        self.assertTrue(
            any("sacks 3 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_c12_defense_recorded_three_sacks_pass(self):
        sentence = "The defense recorded three sacks."
        issues = _of("sacks", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_c13_defense_recorded_two_stays_skipclaim(self):
        sentence = "The defense recorded two sacks."
        issues = _of("sacks", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_c14_mahomes_sacked_three_flags(self):
        sentence = "Mahomes was sacked three times."
        issues = _of("sacks", self._sf(sentence))
        self.assertTrue(
            any("sacks 3 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_c15_sf_recorded_three_flags(self):
        sentence = "San Francisco recorded three sacks."
        issues = _of("sacks", self._sf(sentence))
        self.assertTrue(
            any("sacks 3 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_c15_sf_recorded_one_sack_is_true(self):
        sentence = "San Francisco recorded one sack."
        issues = _of("sacks", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_c15_sf_recorded_two_sacks_flags(self):
        sentence = "San Francisco recorded two sacks."
        issues = _of("sacks", self._sf(sentence))
        self.assertTrue(
            any("sacks 2 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_c15_the_49ers_recorded_three_sacks_flags(self):
        sentence = "The 49ers recorded three sacks."
        issues = _of("sacks", self._sf(sentence))
        self.assertTrue(
            any("sacks 3 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_c15_sf_possessive_defense_recorded_three_flags(self):
        sentence = "San Francisco's defense recorded three sacks."
        issues = _of("sacks", self._sf(sentence))
        self.assertTrue(
            any("sacks 3 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_c15_kansas_city_recorded_three_sacks_is_true(self):
        sentence = "Kansas City recorded three sacks."
        issues = _of("sacks", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_c16_named_defender_beside_team_credit_flags_bolton(self):
        for sentence in (
            "Bolton's Kansas City interception closed the half.",
            "Kansas City's Bolton interception closed the half.",
        ):
            with self.subTest(sentence=sentence):
                issues = _of("int", self._sf(sentence))
                self.assertTrue(
                    any("Bolton" in item and "interceptor" in item for item in issues),
                    issues,
                )

    def test_c17_francisco_maps_to_sf_team_credit(self):
        issues = _of("int", self._sf("The San Francisco interception flipped the field."))
        self.assertEqual(issues, [], issues)

    def test_c18_las_vegas_interception_still_flags(self):
        issues = _of("int", self._lv("The Las Vegas interception was a blitz."))
        self.assertTrue(issues, issues)

    def test_c19_venue_tokens(self):
        for sentence, needle in (
            ("The SoFi interception closed it.", "SoFi"),
            ("The Levi's interception closed it.", "Levi"),
            ("The Allegiant interception closed it.", "Allegiant"),
        ):
            with self.subTest(sentence=sentence):
                issues = _of("int", self._sf(sentence))
                self.assertTrue(
                    any(needle in item and "interceptor" in item for item in issues),
                    issues,
                )
        arrowhead = _of("int", self._sf("The Arrowhead interception closed it."))
        self.assertEqual(arrowhead, [], arrowhead)

    def test_c20_chiefs_possessive_team_credit(self):
        issues = _of(
            "int",
            self._sf("The Chiefs' interception came from Tranquill."),
        )
        self.assertEqual(issues, [], issues)

    def test_c21_chiefs_plus_wrong_defender(self):
        issues = _of("int", self._sf("The Chiefs' Bolton interception."))
        self.assertTrue(
            any("Bolton" in item and "interceptor" in item for item in issues),
            issues,
        )

    def test_c22_passer_skip_does_not_cover_bolton_clause(self):
        self.assertEqual(
            _of("int", self._sf("Mahomes interception.")),
            [],
        )
        self.assertEqual(
            _of("int", self._sf("Purdy's interception.")),
            [],
        )
        issues = _of(
            "int",
            self._sf("Purdy's interception, and the Bolton interception."),
        )
        self.assertTrue(
            any("Bolton" in item and "interceptor" in item for item in issues),
            issues,
        )

    def test_c23_intended_for_kelce_intercepted_by_bolton(self):
        sentence = "The throw intended for Kelce was intercepted by Bolton."
        issues = _of("int", self._sf(sentence))
        self.assertTrue(
            any("Bolton" in item and "interceptor" in item for item in issues),
            issues,
        )
        self.assertFalse(any("Kelce" in item for item in issues), issues)

    def test_c24_intended_for_kelce_intercepted_by_warner(self):
        sentence = "The throw intended for Kelce was intercepted by Warner."
        issues = _of("int", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_c25_play_targets_are_not_actors(self):
        self.assertEqual(_of("int", self._sf("The Kelce interception.")), [])
        self.assertEqual(_of("int", self._sf("The Robinson interception.")), [])
        self.assertEqual(_of("int", self._sf("The McCaffrey interception.")), [])
        issues = _of("int", self._sf("The Bolton interception."))
        self.assertTrue(
            any("Bolton" in item and "interceptor" in item for item in issues),
            issues,
        )

    def test_c26_tranquill_straight_apostrophe(self):
        issues = _of("int", self._sf("Tranquill's interception sealed it."))
        self.assertEqual(issues, [], issues)

    def test_c27_tranquill_curly_apostrophe(self):
        issues = _of("int", self._sf("Tranquill’s interception sealed it."))
        self.assertEqual(issues, [], issues)

    def test_c28_tranquill_spaced_apostrophe(self):
        issues = _of("int", self._sf("Tranquill' s interception sealed it."))
        self.assertEqual(issues, [], issues)

    def test_c29_williams_keeps_trailing_s(self):
        self.assertEqual(
            _of("int", self._sf("Williams' interception sealed it.")),
            [],
        )
        self.assertEqual(
            _of("int", self._sf("Williams’s interception sealed it.")),
            [],
        )

    def test_c30_boltons_wrong_defender_still_flags(self):
        issues = _of("int", self._mia("Bolton's interception."))
        self.assertTrue(
            any("Bolton" in item and "interceptor" in item for item in issues),
            issues,
        )

    def test_c31_a6_opponent_mention_is_not_the_subject(self):
        issues = _of("attempts", self._sf(A6))
        self.assertEqual(issues, [], issues)

    def test_c32_against_san_francisco_offense_threw_35(self):
        sentence = "Against San Francisco, the offense threw 35 passes."
        issues = _of("attempts", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_c33_named_mahomes_beats_team_sf(self):
        sentence = "With San Francisco ahead early, Mahomes threw 35 passes."
        issues = _of("attempts", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_c34_both_passers_flag_only_purdy(self):
        sentence = "Mahomes threw 35 passes, and Purdy threw 35 passes."
        issues = _of("attempts", self._sf(sentence))
        self.assertTrue(
            any(
                "pass attempts 35 disagrees with ESPN 33 for Brock Purdy" in item
                for item in issues
            ),
            issues,
        )
        self.assertFalse(
            any("Patrick Mahomes" in item for item in issues),
            issues,
        )

    def test_c35_both_named_true_counts(self):
        sentence = "Mahomes threw 35 passes while Purdy threw 33 passes."
        issues = _of("attempts", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_c36_named_backup_binds_own_row(self):
        recap = copy.deepcopy(self.sf)
        recap["passing"] = list(recap.get("passing") or []) + [
            {
                "player": "Mac Jones",
                "team": "SF",
                "completions": 0,
                "attempts": 5,
                "sacks": 0,
            }
        ]
        issues = _of(
            "attempts",
            self._sf_on(recap, "Jones threw 35 passes."),
        )
        self.assertTrue(
            any(
                "pass attempts 35 disagrees with ESPN 5 for Mac Jones" in item
                for item in issues
            ),
            issues,
        )
        self.assertFalse(any("Mahomes" in item for item in issues), issues)

    def test_c37_backup_unnamed_defaults_kc(self):
        sentence = "The backup threw 35 passes."
        issues = _of("attempts", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_c38_of_for_forms_are_not_new_attempt_claims(self):
        for sentence in (
            "Mahomes finished 23-of-35.",
            "Mahomes finished 23 of 35.",
            "Mahomes finished 23-for-35.",
        ):
            with self.subTest(sentence=sentence):
                issues = _of("attempts", self._sf(sentence))
                self.assertEqual(issues, [], issues)

    def test_c39_of_forms_not_added_so_wrong_line_is_out_of_scope(self):
        sentence = "Mahomes finished 23-of-33."
        issues = _of("attempts", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    # --- D boundaries ------------------------------------------------

    def test_d1_td_n_plus_minus_one(self):
        three = _of("td", self._sf("Kansas City scored three touchdowns."))
        one = _of("td", self._sf("Kansas City scored one touchdown."))
        self.assertTrue(
            any("KC touchdown count 3 disagrees with ESPN 2" in item for item in three),
            three,
        )
        self.assertTrue(
            any("KC touchdown count 1 disagrees with ESPN 2" in item for item in one),
            one,
        )

    def test_d2_sf_scored_one_td(self):
        issues = _of("td", self._sf("San Francisco scored one touchdown."))
        self.assertTrue(
            any("SF touchdown count 1 disagrees with ESPN 0" in item for item in issues),
            issues,
        )

    def test_d3_two_team_sentence_keeps_today_bind(self):
        sentence = (
            "Kansas City scored two touchdowns and San Francisco scored one "
            "touchdown."
        )
        issues = _of("td", self._sf(sentence))
        self.assertTrue(
            any(
                "KC touchdown count 1 disagrees with ESPN 2" in item
                and "one touchdown" in item
                for item in issues
            ),
            issues,
        )
        self.assertFalse(
            any("two touchdowns" in item for item in issues),
            issues,
        )

    def test_d4_attempt_n_plus_minus_kc(self):
        low = _of("attempts", self._sf("Mahomes threw 34 passes."))
        high = _of("attempts", self._sf("Mahomes threw 36 passes."))
        self.assertTrue(
            any("pass attempts 34 disagrees with ESPN 35" in item for item in low),
            low,
        )
        self.assertTrue(
            any("pass attempts 36 disagrees with ESPN 35" in item for item in high),
            high,
        )

    def test_d5_purdy_attempts_vs_33(self):
        for n in (32, 34, 35):
            sentence = f"Purdy threw {n} passes."
            with self.subTest(n=n):
                issues = _of("attempts", self._sf(sentence))
                self.assertTrue(
                    any(
                        f"pass attempts {n} disagrees with ESPN 33 for Brock Purdy"
                        in item
                        for item in issues
                    ),
                    issues,
                )

    def test_d6_mahomes_given_purdy_true_number(self):
        issues = _of("attempts", self._sf("Mahomes threw 33 passes."))
        self.assertTrue(
            any("pass attempts 33 disagrees with ESPN 35" in item for item in issues),
            issues,
        )

    def test_d7_kc_recorded_sacks_vs_3(self):
        for n, word in ((2, "two sacks"), (4, "four sacks"), (1, "one sack")):
            sentence = f"Kansas City recorded {word}."
            with self.subTest(sentence=sentence):
                issues = _of("sacks", self._sf(sentence))
                self.assertTrue(
                    any(f"sacks {n} disagrees with ESPN 3" in item for item in issues),
                    issues,
                )

    def test_d8_mahomes_sacked_twice_or_three(self):
        twice = _of("sacks", self._sf("Mahomes was sacked twice."))
        three = _of("sacks", self._sf("Mahomes was sacked three times."))
        self.assertTrue(
            any("sacks 2 disagrees with ESPN 1" in item for item in twice),
            twice,
        )
        self.assertTrue(
            any("sacks 3 disagrees with ESPN 1" in item for item in three),
            three,
        )

    def test_d9_purdy_sacked_once(self):
        issues = _of("sacks", self._sf("Purdy was sacked once."))
        self.assertTrue(
            any("sacks 1 disagrees with ESPN 3" in item for item in issues),
            issues,
        )

    def test_d10_allowed_one_sack_singular_out_of_regex(self):
        sentence = "San Francisco allowed one sack."
        issues = _of("sacks", self._sf(sentence))
        self.assertEqual(issues, [], issues)

    def test_d11_target_vs_interceptor(self):
        self.assertEqual(_of("int", self._sf(A4)), [])
        self.assertEqual(
            _of(
                "int",
                self._sf("The Warner interception gave San Francisco a short field."),
            ),
            [],
        )
        issues = _of("int", self._sf("The Bolton interception."))
        self.assertTrue(
            any("Bolton" in item and "interceptor" in item for item in issues),
            issues,
        )

    def test_d12_city_team_venue_classes(self):
        self.assertEqual(_of("int", self._sf(A5)), [])
        self.test_c17_francisco_maps_to_sf_team_credit()
        self.test_c18_las_vegas_interception_still_flags()
        self.test_c19_venue_tokens()

    # --- E real callers ----------------------------------------------

    def test_e1_check_fg_claims_td_loop(self):
        blob = "\n".join(A1_SENTENCES + ("Kansas City scored three touchdowns.",))
        issues = facts._check_fg_claims(blob, self.sf, LAST_SF)
        self.assertFalse(
            any("two touchdowns" in item and "touchdown count" in item for item in issues),
            issues,
        )
        self.assertTrue(
            any("KC touchdown count 3 disagrees with ESPN 2" in item for item in issues),
            issues,
        )

    def test_e2_check_fg_claims_fg_loop(self):
        sentence = _rejected("4f6add1-two-miami-field-goals")
        issues = facts._check_fg_claims(sentence, self.mia, LAST_MIA)
        self.assertTrue(
            any(
                "MIA field-goal count 2 disagrees with ESPN 1" in item for item in issues
            ),
            issues,
        )

    def test_e3_count_issue_uses_official_count(self):
        self.test_d1_td_n_plus_minus_one()

    def test_e4_window_official_count_unchanged(self):
        q34 = frozenset({3, 4})
        self.assertEqual(
            facts._window_official_count(self.jets, "td", "KC", q34),
            3,
        )
        self.assertEqual(
            facts._window_official_count(self.jets, "td", "NYJ", q34),
            0,
        )

    def test_e5_never_found_end_zone_sees_kc_2(self):
        sentence = "Kansas City never found the end zone."
        issues = facts._check_absolute_claims(sentence, self.sf, LAST_SF)
        self.assertTrue(
            any(
                "never-claim is false: KC scored 2 touchdowns in the bound game"
                in item
                for item in issues
            ),
            issues,
        )

    def test_e6_check_review_a2_a5(self):
        edition = _sf_review(
            A2,
            whatWorked=[A2],
            whatDidnt=[A4],
        )
        edition["gamePlan"] = {"keys": [{"body": A5}]}
        edition["matchups"] = [{"note": A3}]
        issues = facts.check_review(edition, LAST_SF, self.sf)
        self.assertEqual(_of("int", issues), [], issues)

    def test_e7_unique_official_interceptor(self):
        self.assertEqual(facts._unique_official_interceptor(self.sf), "")
        self.assertEqual(facts._unique_official_interceptor(self.mia), "")
        sentence = A2
        violation = "turnover credit: Tranquill is not who ESPN lists as the interceptor ('Tranquill interception')"
        self.assertIsNone(
            facts._correct_sentence(sentence, violation, self.sf, LAST_SF)
        )

    def test_e8_check_review_attempts_a6(self):
        edition = {
            "lastGameReview": {
                "opponent": "San Francisco 49ers",
                "result": "W",
                "score": "KC 20–9",
                "lede": "Kansas City beat San Francisco 20-9.",
            },
            "coaching": [{"detail": A6}],
        }
        issues = facts.check_review(edition, LAST_SF, self.sf)
        self.assertEqual(_of("attempts", issues), [], issues)

    def test_e9_attempt_passer_row_named_mahomes_beats_sf(self):
        sentence = "With San Francisco ahead early, Mahomes threw 35 passes."
        issues = facts._check_attempt_counts(sentence, self.sf, LAST_SF)
        self.assertEqual(_of("attempts", issues), [], issues)

    def test_e10_check_review_sacks_a7_a8(self):
        edition = _sf_review("Kansas City beat San Francisco 20-9.")
        edition["currentState"] = {"thinkAbout": [{"body": A7}]}
        edition["matchups"] = [{"note": A8}]
        issues = facts.check_review(edition, LAST_SF, self.sf)
        self.assertEqual(_of("sacks", issues), [], issues)

    def test_e11_pressure_side_a8(self):
        match = list(facts._SACK_COUNT.finditer(A8))
        self.assertTrue(match, A8)
        self.assertEqual(facts._pressure_side(A8, match[0], self.sf), "opp_qb")

    def test_e12_qb_hits_eight_unchanged(self):
        issues = _of("hits", self._sf(A8))
        self.assertEqual(issues, [], issues)

    def test_e13_allowed_sack_subject_side_a8(self):
        self.assertEqual(
            facts._allowed_sack_subject_side(A8, self.sf),
            "opp_qb",
        )

    def test_e14_defense_recorded_skip_c15(self):
        sentence = "San Francisco recorded three sacks."
        match = list(facts._SACK_COUNT.finditer(sentence))
        self.assertTrue(match, sentence)
        side = facts._pressure_side(sentence, match[0], self.sf)
        other = facts._official_sacks(
            self.sf, "opp_qb" if side == "kc_qb" else "kc_qb"
        )
        self.assertFalse(
            facts._defense_recorded_sack_skip(
                sentence, 3, side, other, self.sf
            ),
            f"side={side} other={other}",
        )
        issues = _of("sacks", self._sf(sentence))
        self.assertTrue(
            any("sacks 3 disagrees with ESPN 1" in item for item in issues),
            issues,
        )

    def test_e15_last_name_token_unchanged_sneed_fumble(self):
        self.assertEqual(facts._last_name_token("Tranquill's"), "tranquills")
        self.assertEqual(facts._reject_credit_token("Tranquill's"), "tranquill")
        sentence = "L'Jarius Sneed forced and recovered the Willis fumble."
        issues = _of("int", self._mia(sentence))
        self.assertFalse(
            any("turnover credit" in item for item in self._mia(sentence)),
            issues,
        )

    def test_e_pipeline_check_review_on_546_rows(self):
        edition = {
            "lastGameReview": {
                "opponent": "San Francisco 49ers",
                "result": "W",
                "score": "KC 20–9",
                "lede": "Kansas City beat San Francisco 20-9.",
                "analysis": [{"body": A1_SENTENCES[0]}],
                "takeaways": [{"body": A1_SENTENCES[1]}],
                "whatWorked": [A2],
                "whatDidnt": [A4],
            },
            "currentState": {
                "workOn": [{"body": A1_SENTENCES[2]}],
                "thinkAbout": [{"body": A7}],
            },
            "gamePlan": {
                "keys": [
                    {"body": A1_SENTENCES[3]},
                    {"body": A5},
                ]
            },
            "strategies": [A1_SENTENCES[4]],
            "matchups": [
                {"note": A1_SENTENCES[5]},
                {"note": A3 + " " + A8},
            ],
            "coaching": [{"detail": A6}],
            "spotlight": [{"body": A9_SENTENCES[2]}],
        }
        issues = facts.check_review(edition, LAST_SF, self.sf)
        self.assertEqual(_of("td", issues), [], issues)
        self.assertEqual(_of("int", issues), [], issues)
        self.assertEqual(_of("attempts", issues), [], issues)
        self.assertEqual(_of("sacks", issues), [], issues)

    def test_fixture_wired_for_check_edition_and_archive_replay(self):
        edition = _sf_review("Kansas City beat San Francisco 20-9.")
        recap = generate._recap_for_edition(edition)
        self.assertEqual(str(recap.get("eventId") or ""), "401873153")
        self.assertEqual((recap.get("prior") or {}).get("oppAbbr"), "NE")
        self.assertTrue(generate.recap_is_usable(recap))
        self.assertFalse(generate.replay_fixture_missing(edition))
        self.assertEqual(
            archive_replay._EVENT_BY_OPP["san francisco 49ers"],
            "401873153",
        )
        last = archive_replay.last_game_for_edition(
            edition, [{"id": "401873153", "opponent": "San Francisco 49ers"}]
        )
        self.assertEqual(str((last or {}).get("id")), "401873153")
        loaded = archive_replay.load_recap("401873153")
        self.assertEqual(loaded.get("oppAbbr"), "SF")
        self.assertEqual(
            facts.official_count_by_team(loaded, "td").get("KC"),
            2,
        )


if __name__ == "__main__":
    unittest.main()
