"""Karen frozen POST-548 PR 2b (sha256 of FROZEN-POST-548-2B.md).

Sentences go in storyline.body. Pronoun rows use two sentences in one field.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from tools.chiefs_narrative import facts, generate
from tools.tests import archive_replay
from tools.tests.archive_replay import load_recap
from tools.tests.test_stat_checker_post548_2a import (
    DROP2,
    DROP3,
    FIXTURES,
    LAST_NE,
    LAST_SF,
    ROOT,
    SLIM_NE,
    SLIM_SF,
    FrozenPost548PR2a,
    _git_json,
    _graft_defense,
    _payload,
)

FROZEN_2B = Path("/cursor/stores/bot/pr-qa/FROZEN-POST-548-2B.md")
FROZEN_2B_SHA256 = (
    "5b1994f53b2c36e938673f6990f3b2ea95c681e3d5ebeaea5c5b324dedbb78d2"
)
DROP4 = (
    "Do not invent a Chargers injury list the supplied reports do not name."
)
DROP6 = (
    "That is the standard Jones and Karlaftis can organize without a named "
    "blitz on every snap."
)
SACK_FAIL = "Gillotte recorded three sacks."
ED550_SCRAMBLE_FIELD = (
    "Mahomes finished with 196 yards. He also scrambled five times."
)
F3_SHIPPED = (
    "Against a division opponent on a 43.5 total, leaving four "
    "field-goal-range trips as field goals, plus a miss, is how a favorite "
    "sweats a fourth quarter."
)
INTENDED_NEW_FLAGS = {
    (
        "2026-12-29-0944.json",
        "Mahomes scrambled five times.",
    ),
    (
        "2026-12-29-0944.json",
        "He already scrambled five times.",
    ),
    (
        "2026-12-07-0948.json",
        "Mahomes scrambled five times",
    ),
}
NO_PLAYS_EDITIONS = (
    "2026-11-19-0950.json",
    "2026-11-20-0950.json",
    "2026-11-28-0947.json",
    "2026-12-22-0956.json",
    "2026-12-25-0953.json",
    "2026-12-27-1435.json",
)


def _of(kind: str, issues: list[str]) -> list[str]:
    if kind == "sacks":
        return [item for item in issues if item.startswith("sacks ")]
    if kind == "scramble":
        return [item for item in issues if item.startswith("scrambles ")]
    if kind == "fg":
        return [item for item in issues if "field-goal count" in item]
    if kind == "hits":
        return [item for item in issues if item.startswith("QB hits ")]
    if kind == "unknown":
        return [item for item in issues if "unknown-scorer" in item]
    if kind == "first":
        return [item for item in issues if "absolute first-claim" in item]
    if kind == "window":
        return [item for item in issues if "window-bound" in item]
    if kind == "echo":
        return [item for item in issues if "echoed writer instruction" in item]
    raise AssertionError(kind)


class FrozenPost548PR2b(unittest.TestCase):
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
        cls.schedule = archive_replay.frozen_schedule()
        cls.recaps = archive_replay.recaps_by_event()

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

    def _ne(self, *sentences):
        return self._check(self.ne, LAST_NE, *sentences)

    def _prior(self, *sentences):
        return self._check(self.sf_prior, LAST_SF, *sentences)

    def _edition(self, name: str):
        path = archive_replay.EDITIONS / name
        edition = json.loads(path.read_text(encoding="utf-8"))
        last = archive_replay.last_game_for_edition(edition, self.schedule)
        recap = self.recaps.get(str((last or {}).get("id") or "")) if last else {}
        issues = facts.check_review(
            edition, last, recap or {}, schedule=self.schedule, changed=False
        )
        return edition, last, recap or {}, issues

    def _salvage_log(self, *sentences, recap=None, until=False):
        recap = recap if recap is not None else self.sf
        payload = _payload(*sentences)
        problems = facts.check_review(payload, LAST_SF, recap)
        buf = io.StringIO()
        caller = generate._salvage_until_clean if until else generate._salvage
        with redirect_stdout(buf):
            result = caller(payload, problems, LAST_SF, recap)
        return buf.getvalue(), result, problems

    def _assert_flag(self, issues, kind: str, needle: str, sentence: str):
        found = _of(kind, issues)
        self.assertTrue(
            any(needle in item for item in found),
            f"{sentence}: expected {kind} {needle!r} in {issues}",
        )

    def _assert_clean(self, issues, kind: str, sentence: str):
        found = _of(kind, issues)
        self.assertEqual(found, [], f"{sentence}: {found}")

    # --- frozen list -----------------------------------------------------

    def test_frozen_list_sha256(self):
        if not FROZEN_2B.is_file():
            self.skipTest("frozen list is agent-local, not in CI")
        raw = FROZEN_2B.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        self.assertEqual(digest, FROZEN_2B_SHA256)

    # --- S scramble counts -----------------------------------------------

    def test_s1_mahomes_twice_clean(self):
        self._assert_clean(self._sf("Mahomes scrambled twice."), "scramble", "S1")

    def test_s2_mahomes_two_times_clean(self):
        self._assert_clean(
            self._sf("Mahomes scrambled two times."), "scramble", "S2"
        )

    def test_s3_purdy_no_count_clean(self):
        self._assert_clean(
            self._sf("Purdy scrambled up the middle."), "scramble", "S3"
        )

    def test_s4_purdy_once_clean(self):
        self._assert_clean(self._sf("Purdy scrambled once."), "scramble", "S4")

    def test_s5_he_five_same_field_flags(self):
        issues = self._sf(ED550_SCRAMBLE_FIELD)
        self._assert_flag(issues, "scramble", "scrambles 5 disagrees with ESPN 2", "S5")

    def test_s6_mahomes_five_flags(self):
        self._assert_flag(
            self._sf("Mahomes scrambled five times."),
            "scramble",
            "scrambles 5 disagrees with ESPN 2",
            "S6",
        )

    def test_s7_mahomes_three_flags_kneels_not_scrambles(self):
        self._assert_flag(
            self._sf("Mahomes scrambled three times."),
            "scramble",
            "scrambles 3 disagrees with ESPN 2",
            "S7",
        )

    def test_s8_mahomes_had_five_scrambles_flags(self):
        self._assert_flag(
            self._sf("Mahomes had five scrambles."),
            "scramble",
            "scrambles 5 disagrees with ESPN 2",
            "S8",
        )

    def test_s9_mahomes_had_two_scrambles_clean(self):
        self._assert_clean(
            self._sf("Mahomes had two scrambles."), "scramble", "S9"
        )

    def test_s10_mahomes_once_flags_n1(self):
        self._assert_flag(
            self._sf("Mahomes scrambled once."),
            "scramble",
            "scrambles 1 disagrees with ESPN 2",
            "S10",
        )

    def test_s11_mahomes_four_flags(self):
        self._assert_flag(
            self._sf("Mahomes scrambled four times."),
            "scramble",
            "scrambles 4 disagrees with ESPN 2",
            "S11",
        )

    def test_s12_five_not_accepted_as_rush_attempts(self):
        rushes = facts._index_player_values(
            self.sf.get("touches") or [],
            lambda row: None if row.get("rushes") is None else int(row["rushes"]),
        )
        self.assertEqual(facts._lookup_player(rushes, "Mahomes"), 5)
        self._assert_flag(
            self._sf("Mahomes scrambled five times."),
            "scramble",
            "scrambles 5 disagrees with ESPN 2",
            "S12",
        )

    def test_s13_season_out_of_scope(self):
        self._assert_clean(
            self._sf("This season Mahomes scrambled five times."),
            "scramble",
            "S13",
        )

    def test_s14_this_season_trailing_out_of_scope(self):
        self._assert_clean(
            self._sf("Mahomes scrambled five times this season."),
            "scramble",
            "S14",
        )

    def test_s15_prior_game_out_of_scope(self):
        self._assert_clean(
            self._prior("In the prior game, Mahomes scrambled five times."),
            "scramble",
            "S15",
        )

    def test_s16_fne_mahomes_three_clean(self):
        self._assert_clean(
            self._ne("Mahomes scrambled three times."), "scramble", "S16"
        )

    def test_s17_fne_mahomes_five_flags(self):
        self._assert_flag(
            self._ne("Mahomes scrambled five times."),
            "scramble",
            "scrambles 5 disagrees with ESPN 3",
            "S17",
        )

    def test_s18_fne_mahomes_twice_flags(self):
        self._assert_flag(
            self._ne("Mahomes scrambled twice."),
            "scramble",
            "scrambles 2 disagrees with ESPN 3",
            "S18",
        )

    def test_s19_purdy_twice_not_mahomes_two(self):
        self._assert_flag(
            self._sf("Purdy scrambled twice."),
            "scramble",
            "scrambles 2 disagrees with ESPN 1",
            "S19",
        )

    def test_s20_pronoun_binds_inside_field(self):
        issues = self._sf(
            "Mahomes finished with 196 yards. He also scrambled five times."
        )
        self._assert_flag(
            issues, "scramble", "scrambles 5 disagrees with ESPN 2", "S20"
        )

    def test_s21_he_without_qb_in_field_clean(self):
        self._assert_clean(
            self._sf("He also scrambled five times."), "scramble", "S21"
        )

    def test_s22_published_2026_12_29_0944_flags_both(self):
        edition, _last, recap, issues = self._edition("2026-12-29-0944.json")
        blob = " ".join(_of("scramble", issues))
        self.assertIn("scrambles 5 disagrees with ESPN 2", blob, issues)
        text = facts.edition_text(edition)
        self.assertIn("Mahomes scrambled five times", text)
        self.assertIn("He already scrambled five times", text)
        flagged = [
            field
            for field in facts._edition_fields(edition)
            if "scrambled five times" in field.lower()
            and facts._check_scramble_counts(field, recap)
        ]
        self.assertGreaterEqual(len(flagged), 2, flagged)

    def test_s23_published_2026_12_07_0948_flags(self):
        edition, _last, _recap, issues = self._edition("2026-12-07-0948.json")
        blob = " ".join(issues)
        self.assertIn("scrambles 5 disagrees with ESPN 2", blob, issues)
        self.assertIn(
            "Mahomes scrambled five times", facts.edition_text(edition)
        )

    def test_s24_published_2026_10_27_1915_two_scrambles_clean(self):
        _edition, _last, _recap, issues = self._edition("2026-10-27-1915.json")
        self.assertEqual(_of("scramble", issues), [], issues)

    def test_s25_empty_plays_editions_skip(self):
        for name in NO_PLAYS_EDITIONS:
            with self.subTest(name=name):
                _edition, last, recap, issues = self._edition(name)
                plays = facts._plays(recap) if recap else []
                if last and recap and plays:
                    self.fail(f"{name} unexpectedly has plays")
                self.assertEqual(_of("scramble", issues), [], issues)

    def test_s26_digit_two_clean(self):
        self._assert_clean(self._sf("Mahomes scrambled 2 times."), "scramble", "S26")

    def test_s27_digit_five_flags(self):
        self._assert_flag(
            self._sf("Mahomes scrambled 5 times."),
            "scramble",
            "scrambles 5 disagrees with ESPN 2",
            "S27",
        )

    # --- F field-goal trips ----------------------------------------------

    def test_f1_kc_two_clean(self):
        self._assert_clean(
            self._sf("Kansas City scored two field goals."), "fg", "F1"
        )

    def test_f2_two_made_of_43_and_33_clean(self):
        self._assert_clean(
            self._sf("two made field goals of 43 and 33"), "fg", "F2"
        )

    def test_f3_four_trips_flags(self):
        self._assert_flag(self._sf(F3_SHIPPED), "fg", "field-goal count 4", "F3")

    def test_f4_kc_four_direct_same_flag(self):
        self._assert_flag(
            self._sf("Kansas City scored four field goals."),
            "fg",
            "field-goal count 4 disagrees with ESPN 2",
            "F4",
        )

    def test_f5_four_kc_field_goals_same_flag(self):
        self._assert_flag(
            self._sf("Four Kansas City field goals."),
            "fg",
            "field-goal count 4 disagrees with ESPN 2",
            "F5",
        )

    def test_f6_two_miami_on_fsf_no_new_class_flag(self):
        sentence = (
            "Two Miami field goals kept the Dolphins in earshot until Kelce ended it."
        )
        issues = self._sf(sentence)
        self.assertFalse(
            any("field-goal-range" in item for item in _of("fg", issues)),
            issues,
        )

    def test_f7_sf_three_clean(self):
        self._assert_clean(
            self._sf("San Francisco scored three field goals."), "fg", "F7"
        )

    def test_f8_three_trips_matches_sf_clean(self):
        self._assert_clean(
            self._sf("leaving three field-goal-range trips as field goals"),
            "fg",
            "F8",
        )

    def test_f9_two_trips_matches_kc_clean(self):
        self._assert_clean(
            self._sf("leaving two field-goal-range trips as field goals"),
            "fg",
            "F9",
        )

    def test_f10_five_trips_combined_total_clean(self):
        self._assert_clean(
            self._sf("leaving five field-goal-range trips as field goals"),
            "fg",
            "F10",
        )

    def test_f11_four_trips_without_range_flags(self):
        self._assert_flag(
            self._sf("leaving four field-goal trips as field goals"),
            "fg",
            "field-goal count 4",
            "F11",
        )

    def test_f12_named_kc_four_trips_flags(self):
        self._assert_flag(
            self._sf("leaving four Kansas City field-goal-range trips as field goals"),
            "fg",
            "KC field-goal count 4 disagrees with ESPN 2",
            "F12",
        )

    def test_f13_named_sf_four_trips_flags(self):
        self._assert_flag(
            self._sf(
                "leaving four San Francisco field-goal-range trips as field goals"
            ),
            "fg",
            "SF field-goal count 4 disagrees with ESPN 3",
            "F13",
        )

    def test_f14_named_sf_three_clean(self):
        self._assert_clean(
            self._sf("San Francisco left three field-goal-range trips as field goals."),
            "fg",
            "F14",
        )

    def test_f15_named_kc_two_clean(self):
        self._assert_clean(
            self._sf("Kansas City left two field-goal-range trips as field goals."),
            "fg",
            "F15",
        )

    def test_f16_one_trip_flags(self):
        self._assert_flag(
            self._sf("leaving one field-goal-range trip as a field goal"),
            "fg",
            "field-goal count 1",
            "F16",
        )

    def test_f17_attempts_not_made(self):
        self._assert_clean(
            self._sf("Tucker attempted three field goals."), "fg", "F17"
        )

    def test_f18_published_red_zone_keeps_develop(self):
        _edition, _last, _recap, issues = self._edition("2026-09-08-1513.json")
        self.assertFalse(
            any("field-goal-range" in item or "trips as field" in item for item in issues),
            issues,
        )

    # --- L drop-reason log -----------------------------------------------

    def test_l1_failing_sack_log_includes_reason(self):
        log, result, problems = self._salvage_log(SACK_FAIL)
        self.assertTrue(_of("sacks", problems), problems)
        self.assertIn(SACK_FAIL, log)
        self.assertIn("sacks 3 disagrees with ESPN 2", log)
        gone = result[2]
        self.assertIn(SACK_FAIL, gone)

    def test_l2_dependent_logs_removed_with_neighbor(self):
        log, result, _problems = self._salvage_log(f"{SACK_FAIL} {DROP6}")
        gone = result[2]
        self.assertIn(SACK_FAIL, gone)
        self.assertIn(DROP6, gone)
        self.assertIn("removed with neighbor:", log)
        self.assertIn("sacks 3 disagrees with ESPN 2", log)
        self.assertIn(DROP6, log)

    def test_l3_drop4_echoed_instruction_reason(self):
        log, result, problems = self._salvage_log(DROP4)
        self.assertTrue(_of("echo", problems), problems)
        self.assertIn(DROP4, log)
        self.assertIn("echoed writer instruction", log)
        self.assertIn(DROP4, result[2])

    def test_l4_drop2_drop3_no_invented_drop(self):
        log, result, problems = self._salvage_log(f"{DROP2} {DROP3}", recap=self.sf_prior)
        self.assertEqual(_of("sacks", problems), [])
        gone = result[2]
        self.assertNotIn(DROP2, gone)
        self.assertEqual(gone, [])
        self.assertNotIn("dropped sentence:", log)

    def test_l5_salvage_until_clean_logs_reason(self):
        log, result, problems = self._salvage_log(SACK_FAIL, until=True)
        self.assertTrue(_of("sacks", problems), problems)
        self.assertIn("sacks 3 disagrees with ESPN 2", log)
        self.assertIn(SACK_FAIL, log)

    def test_l6_drop_set_unchanged_by_reason_log(self):
        payload = _payload(f"{SACK_FAIL} {DROP6}")
        problems = facts.check_review(payload, LAST_SF, self.sf)
        with redirect_stdout(io.StringIO()):
            _repaired, _leftover, with_reason, _logs = generate._salvage(
                payload, problems, LAST_SF, self.sf
            )
        original = generate._drop_log_includes_reason
        generate._drop_log_includes_reason = lambda: False
        try:
            with redirect_stdout(io.StringIO()):
                _repaired, _leftover, without_reason, _logs = generate._salvage(
                    payload, problems, LAST_SF, self.sf
                )
        finally:
            generate._drop_log_includes_reason = original
        self.assertEqual(with_reason, without_reason)

    # --- H hits pin (test only) ------------------------------------------

    def test_h1_sf_three_hits_flags_vs_6(self):
        self._assert_flag(
            self._sf("San Francisco's defense recorded three QB hits."),
            "hits",
            "QB hits 3 disagrees with ESPN 6",
            "H1",
        )

    def test_h2_sf_three_quarterback_hits_flags(self):
        self._assert_flag(
            self._sf("San Francisco recorded three quarterback hits."),
            "hits",
            "QB hits 3 disagrees with ESPN 6",
            "H2",
        )

    def test_h3_sf_six_hits_clean(self):
        self._assert_clean(
            self._sf("San Francisco's defense recorded six QB hits."),
            "hits",
            "H3",
        )

    def test_h4_sf_six_quarterback_hits_clean(self):
        self._assert_clean(
            self._sf("San Francisco recorded six quarterback hits."),
            "hits",
            "H4",
        )

    def test_h5_kc_eight_clean(self):
        self._assert_clean(
            self._sf("Kansas City recorded eight quarterback hits."),
            "hits",
            "H5",
        )

    def test_h6_kc_three_flags_vs_8(self):
        self._assert_flag(
            self._sf("Kansas City recorded three quarterback hits."),
            "hits",
            "QB hits 3 disagrees with ESPN 8",
            "H6",
        )

    def test_h7_sf_five_n1_flags(self):
        self._assert_flag(
            self._sf("San Francisco's defense recorded five QB hits."),
            "hits",
            "QB hits 5 disagrees with ESPN 6",
            "H7",
        )

    def test_h8_sf_seven_nplus1_flags(self):
        self._assert_flag(
            self._sf("San Francisco's defense recorded seven QB hits."),
            "hits",
            "QB hits 7 disagrees with ESPN 6",
            "H8",
        )

    # --- K NP modifier ---------------------------------------------------

    def test_k1_second_made_flags(self):
        self._assert_flag(
            self._sf("The box score has no kicker for the second made field goal."),
            "unknown",
            "unknown-scorer",
            "K1",
        )

    def test_k_unknown_scorer_flags(self):
        rows = [
            "K1 The box score has no kicker for the second made field goal.",
            "K3 The box score has no kicker for the third made field goal.",
            "K4 The scoring summary has no kicker for the second made field goal.",
            "K5 The recap has no kicker for the second made field goal.",
            "K6 The scoring table has no kicker for the second made field goal.",
            "K7 Kansas City's box score has no kicker for the second made field goal.",
            "K8 The official scoring summary has no kicker for the second made field goal.",
            "K9 The box score has no kicker for the first made field goal of the game.",
            "K10 The box score has no kicker for the second made field goal of the half.",
            "K11 The box score has no kicker for the second made kick.",
            "K12 The box score lists no kicker for the second made field goal.",
            "K13 The box score shows no kicker for the second made field goal.",
            "K14 There is no kicker in the box score for the second made field goal.",
            "K15 According to the box score, there is no kicker for the second made field goal.",
            "K16 The box score has no kicker for the late made field goal.",
            "K17 The box score has no kicker for the winning made field goal.",
            "K18 The box score has no kicker for the earlier made field goal.",
            "K19 The box score has no kicker for the second converted field goal.",
            "K20 The box score has no scorer for the second scored touchdown.",
            "K21 The box score has no scorer for the second made touchdown.",
            "K22 The box score has no scorer for the second disputed touchdown.",
            "K23 The box score has no scorer for the first disputed touchdown.",
            "K24 The box score has no scorer for the third disputed touchdown.",
            "K25 The box score has no scorer for the second overturned touchdown.",
            "K26 The box score has no scorer for the second reviewed touchdown.",
            "K27 The box score has no scorer for the late disputed touchdown.",
            "K28 The box score has no scorer for the second disputed Kansas City touchdown.",
            "K29 The recap has no scorer for the second controversial touchdown.",
            "K30 The scoring table has no kicker for the second disputed field goal.",
            "K31 The box score lists no scorer for the second disputed touchdown.",
            "K32 The box score shows no scorer for the second disputed touchdown.",
            "K33 There is no scorer in the box score for the second disputed touchdown.",
            "K34 The official box score has no scorer for the second disputed touchdown.",
            "K35 With no scorer listed, the second disputed touchdown stayed blank.",
            "K36 The box score has no kicker for the made field goal.",
            "K37 The box score has no kicker for the second field goal.",
            "K38 No kicker is named for the second made field goal.",
        ]
        for row in rows:
            kid, sentence = row.split(" ", 1)
            with self.subTest(id=kid, sentence=sentence):
                self._assert_flag(
                    self._sf(sentence), "unknown", "unknown-scorer", sentence
                )

    def test_k2_keeps_first_claim_and_adds_unknown_scorer(self):
        sentence = "The box score has no kicker for the first made field goal."
        issues = self._sf(sentence)
        self._assert_flag(issues, "first", "absolute first-claim", sentence)
        self._assert_flag(issues, "unknown", "unknown-scorer", sentence)

    def test_k39_k42_action_absence_stays_clean(self):
        clean = [
            "No kicker missed a field goal in the second half.",
            "No kicker missed a field goal.",
            "Kansas City had no kicker miss a field goal.",
            "No kicker made a field goal in the fourth quarter.",
        ]
        for sentence in clean:
            with self.subTest(sentence=sentence):
                self._assert_clean(self._sf(sentence), "unknown", sentence)

    def test_k43_no_published_unknown_scorer_from_modifier(self):
        shape = (
            "no kicker for the second made",
            "no scorer for the second disputed",
            "no scorer listed, the second disputed",
        )
        extras = []
        names = [
            path.name
            for path in sorted(archive_replay.EDITIONS.glob("*.json"))
            if path.name in archive_replay.committed_edition_names()
        ]
        for name in names:
            edition, _last, _recap, issues = self._edition(name)
            text = facts.edition_text(edition).lower()
            if not any(token in text for token in shape):
                continue
            for item in _of("unknown", issues):
                extras.append((name, item))
        self.assertEqual(extras, [], extras)

    # --- C 2b continuations ----------------------------------------------

    def test_c1_three_and_forced_flags(self):
        self._assert_flag(
            self._sf("Gillotte recorded three sacks and forced a fumble."),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "C1",
        )

    def test_c2_two_and_forced_clean(self):
        self._assert_clean(
            self._sf("Gillotte recorded two sacks and forced a fumble."),
            "sacks",
            "C2",
        )

    def test_c3_had_three_and_forced_flags(self):
        self._assert_flag(
            self._sf("Gillotte had three sacks and forced a fumble."),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "C3",
        )

    def test_c4_posted_three_and_forced_flags(self):
        self._assert_flag(
            self._sf("Gillotte posted three sacks and forced a fumble."),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "C4",
        )

    def test_c5_had_two_and_forced_clean(self):
        self._assert_clean(
            self._sf("Gillotte had two sacks and forced a fumble."),
            "sacks",
            "C5",
        )

    def test_c6_karlaftis_2_5_flags_on_fsf_table(self):
        sentence = (
            "Karlaftis just posted 2.5 sacks and forced a fumble Arizona recovered."
        )
        self._assert_flag(
            self._sf(sentence),
            "sacks",
            "sacks 2.5 disagrees with ESPN 0",
            "C6",
        )

    def test_c6_published_unbound_2026_11_25_0947_no_new_flag(self):
        _edition, _last, _recap, issues = self._edition("2026-11-25-0947.json")
        self.assertEqual(_of("sacks", issues), [], issues)

    def test_c7_two_clock_forced_already_checked_clean(self):
        self._assert_clean(
            self._sf("Gillotte posted two sacks, and, at Q3 10:30, forced a fumble."),
            "sacks",
            "C7",
        )

    def test_c8_three_clock_forced_same_flag(self):
        self._assert_flag(
            self._sf("Gillotte posted three sacks, and, at Q3 10:30, forced a fumble."),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "C8",
        )

    def test_c9_which_ended_the_drive_flags(self):
        self._assert_flag(
            self._sf("Gillotte had three sacks, which ended the drive."),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "C9",
        )

    def test_c10_which_ended_two_clean(self):
        self._assert_clean(
            self._sf("Gillotte had two sacks, which ended the drive."),
            "sacks",
            "C10",
        )

    def test_c11_both_in_second_half_keeps_window_and_defender(self):
        sentence = "Gillotte had three sacks, both in the second half."
        issues = self._sf(sentence)
        self._assert_flag(issues, "window", "window-bound team sacks count 3", sentence)
        self._assert_flag(issues, "sacks", "sacks 3 disagrees with ESPN 2", sentence)

    def test_c12_both_in_second_half_right_count_no_defender_flag(self):
        sentence = "Gillotte had two sacks, both in the second half."
        issues = self._sf(sentence)
        self._assert_flag(issues, "window", "window-bound team sacks count 2", sentence)
        self._assert_clean(issues, "sacks", sentence)

    def test_c13_two_of_them_on_third_down_flags(self):
        self._assert_flag(
            self._sf("Gillotte had three sacks, two of them on third down."),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "C13",
        )

    def test_c14_two_of_them_right_count_clean(self):
        self._assert_clean(
            self._sf("Gillotte had two sacks, two of them on third down."),
            "sacks",
            "C14",
        )

    def test_c15_including_one_on_third_down_flags(self):
        self._assert_flag(
            self._sf("Gillotte had three sacks, including one on third down."),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "C15",
        )

    def test_c16_including_one_right_count_clean(self):
        self._assert_clean(
            self._sf("Gillotte had two sacks, including one on third down."),
            "sacks",
            "C16",
        )

    def test_c17_and_then_forced_flags(self):
        self._assert_flag(
            self._sf("Gillotte had three sacks, and then forced a fumble."),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "C17",
        )

    def test_c18_and_then_forced_right_count_clean(self):
        self._assert_clean(
            self._sf("Gillotte had two sacks, and then forced a fumble."),
            "sacks",
            "C18",
        )

    def test_c19_ranking_seven_most_stays_clean(self):
        self._assert_clean(
            self._sf("Gillotte had seven sacks, most on the team."),
            "sacks",
            "C19",
        )

    def test_c20_ranking_second_stays_clean(self):
        self._assert_clean(
            self._sf("Gillotte had seven sacks, second on the team."),
            "sacks",
            "C20",
        )

    def test_c21_led_the_team_stays_clean(self):
        self._assert_clean(
            self._sf("Gillotte’s three sacks led the team."),
            "sacks",
            "C21",
        )

    def test_c22_r2_including_the_one_three_flags(self):
        self._assert_flag(
            self._sf(
                "Gillotte had three sacks, including the one on third down that ended the drive."
            ),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "C22",
        )

    def test_c23_r2_including_the_one_two_clean(self):
        self._assert_clean(
            self._sf(
                "Gillotte had two sacks, including the one on third down that ended the drive."
            ),
            "sacks",
            "C23",
        )

    def test_c24_published_team_aside_keeps_develop(self):
        _edition, _last, _recap, now = self._edition("2026-12-08-0948.json")
        self.assertFalse(
            any("Chris Jones" in item and item.startswith("sacks ") for item in now),
            now,
        )

    def test_c25_published_karlaftis_no_count_no_new_flag(self):
        _edition, _last, _recap, issues = self._edition("2026-11-06-0236.json")
        self.assertFalse(
            any("Karlaftis" in item and item.startswith("sacks ") for item in issues),
            issues,
        )

    def test_n3_and_kansas_city_put_the_game_away_still_flags(self):
        self._assert_flag(
            self._sf("Gillotte had three sacks, and Kansas City put the game away."),
            "sacks",
            "sacks 3 disagrees with ESPN 2",
            "N3",
        )

    # --- R2 guards carried forward ---------------------------------------

    def test_rg1_through_rg10(self):
        clean = [
            "Gillotte had two sacks, including the one on third down that ended the drive.",
            "Gillotte had two sacks, one of them in the first quarter.",
            "Gillotte had two sacks, including the 13-yard sack that led to a punt.",
            "Nwankpa had one sack in this game, the second on fourth down.",
            "Gillotte’s three sacks led the team.",
            "Gillotte had seven sacks, most on the team.",
        ]
        dirty = [
            (
                "Gillotte had three sacks, including the one on third down that ended the drive.",
                "sacks 3 disagrees with ESPN 2",
            ),
            (
                "Gillotte had three sacks, one of them in the first quarter.",
                "sacks 3 disagrees with ESPN 2",
            ),
            (
                "Gillotte had three sacks, including the 13-yard sack that led to a punt.",
                "sacks 3 disagrees with ESPN 2",
            ),
            (
                "Nwankpa had two sacks in this game, the second on fourth down.",
                "sacks 2 disagrees with ESPN 1",
            ),
        ]
        for sentence in clean:
            with self.subTest(sentence=sentence):
                self._assert_clean(self._sf(sentence), "sacks", sentence)
        for sentence, needle in dirty:
            with self.subTest(sentence=sentence):
                self._assert_flag(self._sf(sentence), "sacks", needle, sentence)

    def test_r_carry_forward_2a_methods_present(self):
        methods = [
            name
            for name in dir(FrozenPost548PR2a)
            if name.startswith("test_")
        ]
        self.assertGreaterEqual(len(methods), 105, methods)

    # --- G gates ---------------------------------------------------------

    def test_g1_intended_new_published_flags(self):
        found = []
        for path in sorted(archive_replay.EDITIONS.glob("*.json")):
            if path.name not in archive_replay.committed_edition_names():
                continue
            edition, _last, _recap, issues = self._edition(path.name)
            text = facts.edition_text(edition)
            for item in issues:
                if not item.startswith("scrambles "):
                    continue
                found.append((path.name, item, text))
        live = _git_json("HEAD", "data/", "narrative.json")
        last = archive_replay.last_game_for_edition(live, self.schedule)
        recap = self.recaps.get(str((last or {}).get("id") or "")) if last else {}
        live_issues = facts.check_review(
            live, last, recap or {}, schedule=self.schedule, changed=False
        )
        for item in live_issues:
            if item.startswith("scrambles "):
                found.append(("live", item, facts.edition_text(live)))
        matched = set()
        for name, item, text in found:
            for wanted_name, snippet in INTENDED_NEW_FLAGS:
                if name == wanted_name and snippet.rstrip(".") in item + " " + text:
                    matched.add((wanted_name, snippet))
        self.assertEqual(matched, INTENDED_NEW_FLAGS, found)
        extras = [
            (name, item)
            for name, item, _text in found
            if not any(
                name == wanted_name and snippet.rstrip(".") in item + " " + _text
                for wanted_name, snippet in INTENDED_NEW_FLAGS
            )
        ]
        self.assertEqual(extras, [], extras)

    def test_g3_check_edition_exit_0(self):
        proc = subprocess.run(
            [sys.executable, "-m", "tools.chiefs_narrative.generate", "--check-edition"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("edition gates: ok", proc.stdout)

    def test_g5_mutant_scramble_uses_rush_attempts(self):
        original = facts._scramble_use_rush_attempts
        facts._scramble_use_rush_attempts = lambda: True
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_s6_mahomes_five_flags()
        finally:
            facts._scramble_use_rush_attempts = original
        print("G5 killed test_s6_mahomes_five_flags:", ctx.exception)

    def test_g6_mutant_fg_trips_disabled(self):
        original = facts._fg_trip_claims_enabled
        facts._fg_trip_claims_enabled = lambda: False
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_f3_four_trips_flags()
        finally:
            facts._fg_trip_claims_enabled = original
        print("G6 killed test_f3_four_trips_flags:", ctx.exception)

    def test_g7_mutant_drop_log_omits_reason(self):
        original = generate._drop_log_includes_reason
        generate._drop_log_includes_reason = lambda: False
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_l3_drop4_echoed_instruction_reason()
        finally:
            generate._drop_log_includes_reason = original
        print("G7 killed test_l3_drop4_echoed_instruction_reason:", ctx.exception)

    def test_g8_mutant_hits_pin_skips_opponent_named(self):
        original = facts._recap_opponent_named_in
        facts._recap_opponent_named_in = lambda *args, **kwargs: False
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_h1_sf_three_hits_flags_vs_6()
        finally:
            facts._recap_opponent_named_in = original
        print("G8 killed test_h1_sf_three_hits_flags_vs_6:", ctx.exception)

    def test_g9_mutant_np_stop_before_participle(self):
        original = facts._usc_prenominal_mods
        facts._usc_prenominal_mods = lambda: frozenset()
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_k1_second_made_flags()
        finally:
            facts._usc_prenominal_mods = original
        print("G9 killed test_k1_second_made_flags:", ctx.exception)

    def test_g10_mutant_continuations_disabled(self):
        original = facts._sack_2b_continuations_enabled
        facts._sack_2b_continuations_enabled = lambda: False
        try:
            with self.assertRaises(AssertionError) as ctx:
                self.test_c1_three_and_forced_flags()
        finally:
            facts._sack_2b_continuations_enabled = original
        print("G10 killed test_c1_three_and_forced_flags:", ctx.exception)

    def test_g12_not_behind_develop(self):
        behind = subprocess.check_output(
            ["git", "rev-list", "--count", "HEAD..origin/develop"],
            cwd=ROOT,
        )
        self.assertEqual(behind.decode().strip(), "0")

    def test_g13_stored_recaps_and_narrative_untouched(self):
        mapping = {
            "tools/tests/fixtures/espn_401873153_recap.json": "7a9b639f",
            "tools/tests/fixtures/espn_401873139_recap.json": "2bb6cc9b",
        }
        for path, prefix in mapping.items():
            blob = subprocess.check_output(
                ["git", "rev-parse", f"HEAD:{path}"], cwd=ROOT
            ).decode().strip()
            self.assertTrue(blob.startswith(prefix), (path, blob))
            dirty = subprocess.check_output(
                ["git", "status", "--porcelain", path], cwd=ROOT
            ).decode().strip()
            self.assertEqual(dirty, "", dirty)
        live_blob = subprocess.check_output(
            ["git", "rev-parse", "HEAD:" + "data/" + "narrative.json"],
            cwd=ROOT,
        ).decode().strip()
        self.assertTrue(live_blob.startswith("e720e15b"), live_blob)
        live_dirty = subprocess.check_output(
            ["git", "status", "--porcelain", "data/" + "narrative.json"],
            cwd=ROOT,
        ).decode().strip()
        self.assertEqual(live_dirty, "", live_dirty)
