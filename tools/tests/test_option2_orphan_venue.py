"""Kenny Option 2: personnel[].players skip + venue whole-head guard.

Frozen ids are verbatim from FROZEN-515.md. Assert on returned issue lists
and _unknown_was_opponent values only — no source-text pins.
"""
from __future__ import annotations

import copy
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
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
from tools.tests.test_orphan_follower_skip import (
    ANTE,
    FIVE,
    FOUR,
    FRAG,
    OK,
    _orphans,
    _remove_sentence,
    _fixture_json,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DROP = (
    "Hunter Nourzad and Mike Caliendo each had a separate eligible report "
    "at Paycor, on different snaps, so jumbo is available without pretending "
    "those two snaps were the same look."
)
DROP_SNIPPET = "Hunter Nourzad and Mike Caliendo each had a separate eligible"
DROP_ISSUE = f"echoed writer instruction ('{DROP_SNIPPET}')"
MOVE_LABEL = "Backfield usage behind Walker"
P1_MOVE = "Tackle rotation after a benching mention"
RED_ZONE = "Red zone."
P2_DETAIL = (
    "Walker had 22 touches. Emmett Johnson had one rush. "
    "Jaydn Ott appears on a penalty."
)
BOX_TAIL = " was 234 net passing yards and 85 rushing yards in 25:28."
WAS_BOX = "was 234 net passing yards and 85 rushing yards in 25:28."


def _live_slate() -> list[dict]:
    payload = json.loads((ROOT / "data" / "schedule_2026.json").read_text(encoding="utf-8"))
    return [row for row in payload if isinstance(row, dict)]


def _game(event_id: str) -> dict:
    for row in _live_slate():
        if str(row.get("id") or "") == event_id:
            return copy.deepcopy(row)
    raise AssertionError(f"missing schedule row {event_id}")


def _cin_last() -> dict:
    return _game("401873119")


def _cin_recap() -> dict:
    return {
        "eventId": "401873119",
        "oppAbbr": "CIN",
        "kc": {
            "firstDowns": "19",
            "netPassingYards": "234",
            "rushingYards": "85",
            "possessionTime": "25:28",
            "totalYards": "319",
            "totalDrives": "10",
            "turnovers": "3",
        },
        "opp": {
            "firstDowns": "27",
            "netPassingYards": "200",
            "rushingYards": "130",
            "possessionTime": "34:32",
        },
    }


def _was(subject: str) -> str:
    return f"{subject}{BOX_TAIL}"


def _unknown(sentence: str, last=None, recap=None, schedule=None) -> str:
    if last is None:
        last = _cin_last()
    if recap is None:
        recap = _cin_recap()
    if schedule is None:
        schedule = _live_slate()
    return facts._unknown_was_opponent(sentence, last, recap, schedule)


def _lede(sentence: str, opponent: str = "Cincinnati Bengals") -> dict:
    return {
        "lastGameReview": {
            "opponent": opponent,
            "result": "L",
            "score": "KC 20–30",
            "lede": sentence,
        }
    }


def _personnel_cards(
    *,
    p1_detail: str | None = None,
    p1_players=None,
    p1_keys: tuple[str, ...] = ("move", "detail", "players"),
    p2_move: str = MOVE_LABEL,
    p2_detail: str = P2_DETAIL,
    p2_players=None,
    p0_detail: str | None = None,
):
    p0 = {
        "move": "Two kickers on the active conversation",
        "detail": p0_detail
        or (
            "Reid has addressed keeping Harrison Butker while Justin Tucker "
            "was promoted into the job discussion."
        ),
        "players": [
            "Harrison Butker",
            "Justin Tucker",
            "Matt Araiza",
            "James Winchester",
        ],
    }
    p1_body = p1_detail or (
        "Arrowhead Addict said Reid addressed Kahlil Benson's benching "
        f"along with the ground game. {DROP}"
    )
    p1_names = (
        ["Kahlil Benson", "Jaylon Moore", "Josh Simmons", "Hunter Nourzad", "Mike Caliendo"]
        if p1_players is None
        else p1_players
    )
    p1_raw = {
        "move": P1_MOVE,
        "detail": p1_body,
        "players": p1_names,
    }
    p1 = {key: p1_raw[key] for key in p1_keys if key in p1_raw}
    p2 = {
        "move": p2_move,
        "detail": p2_detail,
        "players": (
            ["Kenneth Walker III", "Emmett Johnson", "Jaydn Ott"]
            if p2_players is None
            else p2_players
        ),
    }
    return {"personnel": [p0, p1, p2]}


def _fragment(issues, snippet: str) -> bool:
    return any(
        "fragment after repair" in item and snippet in item for item in issues
    )


class FrozenOption2Orphans(unittest.TestCase):
    """F-A1..A13 personnel[].players skip and move-label continue."""

    def test_f_a1_515_shape_skips_players_and_move_label(self):
        issues, _ = _orphans(_personnel_cards(), [DROP])
        self.assertEqual(issues, [], issues)

    def test_f_a2d_correction_antecedent(self):
        before = _personnel_cards()
        after = _remove_sentence(before, DROP)
        issues = facts.check_repair_orphans(
            after, [], before=before, corrections=[DROP]
        )
        self.assertEqual(issues, [], issues)

    def test_f_a3_fragment_in_same_detail_still_flags(self):
        before = _personnel_cards(
            p1_detail=(
                "Arrowhead Addict said Reid addressed Kahlil Benson's benching. "
                f"{DROP} {RED_ZONE}"
            )
        )
        issues, _ = _orphans(before, [DROP])
        self.assertTrue(_fragment(issues, "Red zone."), issues)

    def test_f_a3b_continues_past_move_label_to_detail_fragment(self):
        before = _personnel_cards(
            p1_players=[],
            p2_detail=f"{RED_ZONE} Walker had 22 touches on the afternoon.",
        )
        issues, _ = _orphans(before, [DROP])
        self.assertTrue(_fragment(issues, "Red zone."), issues)

    def test_f_a3c_next_card_full_sentence_is_clean(self):
        before = _personnel_cards(p1_players=[])
        issues, _ = _orphans(before, [DROP])
        self.assertEqual(issues, [], issues)

    def test_personnel_move_orphan_opener_still_flags(self):
        """A following move that is a pronoun opener is not a card label."""
        before = {
            "personnel": [
                {
                    "move": "Line still unsettled",
                    "detail": f"Kansas City won the early downs. {DROP}",
                    "players": [],
                },
                {
                    "move": "It was the turning point of the game.",
                    "detail": OK,
                    "players": [],
                },
            ]
        }
        issues, _ = _orphans(before, [DROP])
        self.assertTrue(
            any("orphan opener" in item for item in issues),
            issues,
        )

    def test_f_a4a_a12_personnel_move_fragment_still_flags(self):
        before = {"personnel": [{"move": f"{ANTE} {FRAG}.", "detail": OK}]}
        issues, _ = _orphans(before, [ANTE])
        self.assertTrue(_fragment(issues, FRAG), issues)

    def test_f_a4b_a12_personnel_detail_fragment_still_flags(self):
        before = {
            "personnel": [
                {"move": "Line still unsettled", "detail": f"{ANTE} {FRAG}."}
            ]
        }
        issues, _ = _orphans(before, [ANTE])
        self.assertTrue(_fragment(issues, FRAG), issues)

    def test_f_a5a_storyline_players_not_skipped(self):
        before = {
            "storyline": {
                "lede": "Kansas City won the early downs.",
                "body": ["The run tape matches the box.", DROP],
                "players": ["Kahlil Benson"],
            }
        }
        issues, _ = _orphans(before, [DROP])
        self.assertTrue(
            any("Kahlil Benson" in item for item in issues),
            issues,
        )

    def test_f_a5b_spotlight_players_not_skipped(self):
        before = {
            "spotlight": [
                {
                    "title": "Market read",
                    "body": f"Kansas City won the early downs. {DROP}",
                    "players": ["Red zone"],
                }
            ]
        }
        issues, _ = _orphans(before, [DROP])
        self.assertTrue(any("Red zone" in item for item in issues), issues)

    def test_f_a5c_coaching_players_not_skipped(self):
        before = {
            "coaching": [
                {
                    "topic": "Reid and the run",
                    "detail": f"Kansas City won the early downs. {DROP}",
                    "players": ["Red zone"],
                }
            ]
        }
        issues, _ = _orphans(before, [DROP])
        self.assertTrue(any("Red zone" in item for item in issues), issues)

    def test_f_a6a_players_key_is_case_sensitive(self):
        before = _personnel_cards()
        before["personnel"][1]["Players"] = before["personnel"][1].pop("players")
        issues, _ = _orphans(before, [DROP])
        self.assertTrue(
            any("Kahlil Benson" in item for item in issues),
            issues,
        )

    def test_f_a6b_dict_string_players_still_flags(self):
        before = {
            "personnel": [
                {"move": ANTE, "players": "Kahlil Benson", "detail": OK}
            ]
        }
        issues, _ = _orphans(before, [ANTE])
        self.assertTrue(
            any("Kahlil Benson" in item for item in issues),
            issues,
        )

    def test_f_a6c_mixed_players_list_skips_strings_walks_dicts(self):
        before = {
            "personnel": [
                {
                    "move": ANTE,
                    "players": [{"name": "Kahlil Benson"}, "Red zone"],
                    "detail": OK,
                }
            ]
        }
        issues, _ = _orphans(before, [ANTE])
        self.assertTrue(
            any("Kahlil Benson" in item for item in issues),
            issues,
        )
        self.assertFalse(any("'Red zone'" in item for item in issues), issues)
        string_first = {
            "personnel": [
                {
                    "move": ANTE,
                    "players": ["Red zone", {"name": "Kahlil Benson"}],
                    "detail": OK,
                }
            ]
        }
        issues, _ = _orphans(string_first, [ANTE])
        self.assertTrue(
            any("Kahlil Benson" in item for item in issues),
            issues,
        )
        self.assertFalse(any("'Red zone'" in item for item in issues), issues)

    def test_f_a6d_empty_and_non_string_players_do_not_crash(self):
        for names in (["", "  ", "Kahlil Benson"], [None, 5, "Kahlil Benson"]):
            with self.subTest(players=names):
                before = _personnel_cards(p1_players=names)
                issues, _ = _orphans(before, [DROP])
                self.assertEqual(issues, [], issues)

    def test_f_a7a_dropped_players_item_is_not_a_follower(self):
        before = {
            "personnel": [
                {
                    "move": ANTE,
                    "players": ["Kahlil Benson", "Jaylon Moore"],
                    "detail": OK,
                }
            ]
        }
        issues, _ = _orphans(before, ["Kahlil Benson"])
        self.assertEqual(issues, [], issues)
        self.assertFalse(any("Jaylon Moore" in item for item in issues), issues)

    def test_f_a7b_drop_appended_as_players_item(self):
        before = _personnel_cards(
            p1_players=["Kahlil Benson", "Jaylon Moore", DROP]
        )
        issues, _ = _orphans(before, [DROP])
        self.assertEqual(issues, [], issues)
        self.assertFalse(any("Kahlil Benson" in item for item in issues), issues)

    def test_f_a8_players_before_detail_still_skips(self):
        before = _personnel_cards(p1_keys=("players", "move", "detail"))
        issues, _ = _orphans(before, [DROP])
        self.assertEqual(issues, [], issues)

    def test_f_a9_personnel0_drop_skips_butker_name(self):
        before = _personnel_cards(
            p0_detail=f"Reid kept Harrison Butker on the roster. {DROP}",
            p1_detail=(
                "Arrowhead Addict said Reid addressed Kahlil Benson's benching "
                "along with the ground game."
            ),
        )
        issues, _ = _orphans(before, [DROP])
        self.assertEqual(issues, [], issues)
        self.assertFalse(any("Harrison Butker" in item for item in issues), issues)

    def test_f_a10_last_row_drop_skips_walker_name(self):
        before = _personnel_cards()
        before["personnel"][2]["detail"] = f"{P2_DETAIL} {DROP}"
        issues, _ = _orphans(before, [DROP])
        self.assertEqual(issues, [], issues)
        self.assertFalse(
            any("Kenneth Walker III" in item for item in issues),
            issues,
        )

    def test_f_a11_prose_string_lists_still_flag(self):
        fixtures = {
            "storyline.body[]": {"storyline": {"body": [ANTE, FRAG]}},
            "whatWorked[]": {"lastGameReview": {"whatWorked": [ANTE, FRAG]}},
            "whatDidnt[]": {"lastGameReview": {"whatDidnt": [ANTE, FRAG]}},
            "gamePlan.script[]": {"gamePlan": {"script": [ANTE, FRAG]}},
            "strategies[]": {"strategies": [ANTE, FRAG]},
            "debates[]": {"debates": [ANTE, FRAG]},
        }
        for name, before in fixtures.items():
            with self.subTest(prose=name):
                issues, _ = _orphans(before, [ANTE])
                self.assertTrue(_fragment(issues, FRAG), (name, issues))

    def test_f_a13_fragment_cap_unchanged(self):
        prose4 = {"xsandos": [{"coaching": f"{ANTE} {FOUR}."}]}
        issues, _ = _orphans(prose4, [ANTE])
        self.assertTrue(_fragment(issues, FOUR), issues)
        prose5 = {"xsandos": [{"coaching": f"{ANTE} {FIVE}."}]}
        issues, _ = _orphans(prose5, [ANTE])
        self.assertEqual(issues, [], issues)


class FrozenOption2OrphanSalvage(unittest.TestCase):
    """F-A2a..c: F-A1 through generate._salvage_until_clean call sites."""

    def _raw(self):
        raw = _fixture_json("orphan_follower_c21ad7d1.json")
        raw["personnel"] = _personnel_cards()["personnel"]
        raw["headline"] = "Option two orphan salvage unique headline for week 15"
        raw["dek"] = "A unique dek so camp uniqueness does not retry the draft."
        raw["theEdge"] = (
            "A unique edge so camp uniqueness does not retry the draft."
        )
        return raw

    def _check_review_for_site(self, site: str):
        def wrapped(narrative, *args, **kwargs):
            blob = facts.edition_text(narrative)
            if DROP not in blob:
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
        raw = self._raw()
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

    def _assert_clean_salvage(self, result, linenos, site_line: int, logs: str):
        self.assertIn(site_line, linenos, (linenos, logs))
        leftover = result.get("leftoverIssues") or []
        self.assertFalse(
            any("left fragments after repair" in item for item in leftover),
            leftover,
        )
        self.assertFalse(
            any("Kahlil Benson" in item for item in leftover),
            leftover,
        )

    def test_f_a2a_retry_salvage_1422(self):
        result, linenos, logs = self._run_build("1221")
        self._assert_clean_salvage(result, linenos, 1422, logs)
        self.assertIn(DROP, result.get("droppedSentences") or [])

    def test_f_a2b_published_edition_gate_1520(self):
        result, linenos, logs = self._run_build("1319")
        self._assert_clean_salvage(result, linenos, 1520, logs)

    def test_f_a2c_archive_replay_salvage_1600(self):
        result, linenos, logs = self._run_build("1399")
        self._assert_clean_salvage(result, linenos, 1600, logs)


class FrozenOption2Venues(unittest.TestCase):
    """F-B1..B15 whole-head venue exemption on the unresolved path."""

    def test_f_b1_paycor(self):
        self.assertEqual(_unknown(_was("Paycor")), "")

    def test_f_b2_paycor_variants(self):
        cases = {
            "stadium": "Paycor Stadium",
            "the_stadium": "The Paycor Stadium",
            "PAYCOR": "PAYCOR",
            "paycor": "paycor",
            "possessive": "Paycor's",
            "box": "Paycor's box",
            "curly_box": "Paycor’s box",
            "stadium_box": "Paycor Stadium's box",
            "the_game": "The Paycor game",
        }
        for name, subject in cases.items():
            with self.subTest(case=name):
                self.assertEqual(_unknown(_was(subject)), "", subject)

    def test_f_b2g_had_and_held_leads(self):
        had = (
            "Paycor had 234 net passing yards and 85 rushing yards."
        )
        held = "Paycor held the ball for 25:28 with 19 first downs."
        self.assertEqual(_unknown(had), "")
        self.assertEqual(_unknown(held), "")

    def test_f_b3_slate_and_venue_keys(self):
        heads = (
            "SoFi",
            "SoFi Stadium",
            "Arrowhead",
            "Arrowhead Stadium",
            "GEHA Field at Arrowhead Stadium",
            "Highmark",
            "Highmark Stadium",
            "Raymond James Stadium",
            "Hard Rock Stadium",
            "Allegiant Stadium",
            "Lumen Field",
            "Empower Field at Mile High",
            "Mile High",
            "Mercedes-Benz Stadium",
            "Levi's Stadium",
            "Wembley",
            "Estadio Azteca",
        )
        for head in heads:
            with self.subTest(head=head):
                self.assertEqual(_unknown(_was(head)), "", head)

    def test_f_b4_generic_tokens_return_themselves(self):
        for head in ("Stadium", "Field", "Park", "Dome", "Bank", "State", "Ford"):
            with self.subTest(head=head):
                self.assertEqual(_unknown(_was(head)), head, head)

    def test_f_b5_non_slate_stadiums_return_themselves(self):
        for head in ("Lambeau Field", "MetLife Stadium", "Gillette Stadium"):
            with self.subTest(head=head):
                self.assertEqual(_unknown(_was(head)), head, head)

    def test_f_b6_bank_and_att_stadium_unchanged_empty(self):
        self.assertEqual(_unknown(_was("M&T Bank Stadium")), "")
        self.assertEqual(_unknown(_was("AT&T Stadium")), "")

    def test_f_b7_true_positives_keep_named(self):
        cases = (
            ("Seattle", "Seattle"),
            ("Green Bay", "Green Bay"),
            ("Seattle without Walker", "Seattle without Walker"),
            ("Green Bay with Rice", "Green Bay with Rice"),
            ("a Seattle defense", "a Seattle defense"),
            ("an unbeaten Green Bay squad", "an unbeaten Green Bay squad"),
            ("Seattle at Paycor", "Seattle at Paycor"),
            ("Seattle in SoFi Stadium", "Seattle in SoFi Stadium"),
            ("Paycor Seattle", "Paycor Seattle"),
            ("Carolina", "Carolina"),
            ("Cleveland", "Cleveland"),
            ("Denver", "Denver"),
        )
        for subject, expected in cases:
            with self.subTest(subject=subject):
                self.assertEqual(_unknown(_was(subject)), expected, subject)

    def test_m9_m17_venue_plus_non_alias_city_still_flags(self):
        """M9/M17: venue token + non-alias city must hit whole-head, not contain/prefix."""
        cases = (
            "Paycor Carolina",
            "SoFi Carolina",
            "Arrowhead Cleveland",
            "Mile High Cleveland",
        )
        for subject in cases:
            with self.subTest(subject=subject):
                self.assertEqual(_unknown(_was(subject)), subject, subject)

    def test_f_b7ef_empty_schedule_hits_venue_exemption(self):
        """F-B7e/f without a SEA alias so the venue check actually runs."""
        last = _cin_last()
        recap = _cin_recap()
        heads = (
            "Seattle at Paycor",
            "Seattle in SoFi Stadium",
            "Paycor Seattle",
        )
        for schedule in (None, []):
            for head in heads:
                with self.subTest(schedule=schedule, head=head):
                    self.assertEqual(
                        facts._unknown_was_opponent(
                            _was(head), last, recap, schedule
                        ),
                        head,
                    )

    def test_m13_generic_short_venue_on_synthetic_schedule(self):
        """M13: schedule venues whose stripped short is generic stay unexempted."""
        last = _cin_last()
        recap = _cin_recap()
        slate = (
            {"venue": "Stadium Field"},
            {"venue": "Park Stadium"},
            {"venue": "Arena Stadium"},
            {"venue": "Ford Field"},
        )
        for head in ("Stadium", "Park", "Arena", "Ford"):
            with self.subTest(head=head):
                self.assertEqual(
                    facts._unknown_was_opponent(
                        _was(head), last, recap, slate
                    ),
                    head,
                )

    def test_f_b8_last_game_and_kc_resolve_empty(self):
        for head in ("Cincinnati", "Bengals", "Kansas City"):
            with self.subTest(head=head):
                self.assertEqual(_unknown(_was(head)), "")

    def test_f_b9_schedule_opponents_return_named(self):
        for head in ("Rams", "Chargers", "Raiders", "Arizona"):
            with self.subTest(head=head):
                self.assertEqual(_unknown(_was(head)), head, head)

    def test_f_b10a_check_review_paycor_not_unverifiable(self):
        issues = facts.check_review(
            _lede(_was("Paycor")),
            _cin_last(),
            _cin_recap(),
            schedule=_live_slate(),
        )
        self.assertFalse(
            any("opponent Paycor box is unverifiable" in item for item in issues),
            issues,
        )

    def test_f_b10b_salvage_does_not_hold_paycor(self):
        sentence = _was("Paycor")
        payload = _lede(sentence)
        problems = [
            f"opponent Paycor box is unverifiable ({sentence!r})"
        ]
        _repaired, _leftover, _gone, logs = generate._salvage(
            payload,
            problems,
            _cin_last(),
            _cin_recap(),
            check_schedule=_live_slate(),
        )
        self.assertFalse(
            any("unverifiable opponent Paycor; holding" in line for line in logs),
            logs,
        )

    def test_f_b10c_seattle_still_flags_both_callers(self):
        sentence = _was("Seattle")
        payload = _lede(sentence)
        issues = facts.check_review(
            payload, _cin_last(), _cin_recap(), schedule=_live_slate()
        )
        self.assertTrue(
            any("opponent Seattle box is unverifiable" in item for item in issues),
            issues,
        )
        _fixed, logs = facts.apply_fact_corrections(
            payload,
            issues,
            recap=_cin_recap(),
            last_game=_cin_last(),
            schedule=_live_slate(),
        )
        self.assertTrue(
            any("unverifiable opponent Seattle" in line for line in logs),
            logs,
        )

    def test_f_b11_lar_sofi_with_recap_fixture(self):
        recap = json.loads(
            (FIXTURES / "espn_401873096_recap.json").read_text(encoding="utf-8")
        )
        last = _game("401873096")
        sentence = "SoFi was 315 net passing yards and 84 rushing yards in 32:04."
        self.assertEqual(
            facts._unknown_was_opponent(sentence, last, recap, _live_slate()),
            "",
        )

    def test_f_b12_last_box_previous_box_box_unchanged(self):
        last_box = (
            "The last box was 85 rushing yards, 234 net passing yards, "
            "and three giveaways."
        )
        self.assertEqual(_unknown(last_box), "last box")
        self.assertEqual(_unknown(_was("previous box")), "previous box")
        self.assertEqual(_unknown(_was("box")), "box")

    def test_f_b13_empty_schedule_still_uses_venue_keys(self):
        last = _cin_last()
        recap = _cin_recap()
        for schedule in (None, []):
            for head in ("Paycor", "Paycor Stadium"):
                with self.subTest(schedule=schedule, head=head):
                    self.assertEqual(
                        facts._unknown_was_opponent(
                            _was(head), last, recap, schedule
                        ),
                        "",
                    )

    def test_f_b14_object_position_unchanged_empty(self):
        self.assertEqual(
            _unknown(
                "At Paycor, Kansas City was 234 net passing yards."
            ),
            "",
        )
        self.assertEqual(
            _unknown("That is a different game from Paycor's 234 and 85."),
            "",
        )

    def test_f_b15_no_new_issues_vs_base_exemption_off(self):
        edition = {
            "lastGameReview": {
                "opponent": "Cincinnati Bengals",
                "result": "L",
                "score": "KC 20–30",
                "lede": (
                    f"{_was('Paycor')} {_was('Seattle')} "
                    "The last box was 85 rushing yards, 234 net passing yards, "
                    "and three giveaways."
                ),
            }
        }
        last = _cin_last()
        recap = _cin_recap()
        slate = _live_slate()
        patched = facts.check_review(edition, last, recap, schedule=slate)
        with patch.object(facts, "_unknown_head_is_venue", return_value=False):
            base = facts.check_review(edition, last, recap, schedule=slate)
        extra = [item for item in patched if item not in base]
        self.assertEqual(extra, [], extra)
        self.assertFalse(
            any("opponent Paycor box is unverifiable" in item for item in patched),
            patched,
        )
        self.assertTrue(
            any("opponent Seattle box is unverifiable" in item for item in patched),
            patched,
        )


if __name__ == "__main__":
    unittest.main()
