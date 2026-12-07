"""last_game_for_edition: Rams fixtures, time-ordered fallback, per-caller rows.

Asserts on last_game_for_edition output and check_review issues only.
"""
from __future__ import annotations

import copy
import json
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from tools.chiefs_narrative import facts
from tools.tests import archive_replay
from tools.tests.frozen_slate import frozen_schedule

ROOT = Path(__file__).resolve().parents[2]
LIVE_SLATE = ROOT / "data" / "schedule_2026.json"
W14_SLUG = "2026-12-07-0948.json"
W1_PREVIEW_SLUGS = (
    "2026-09-06-1417.json",
    "2026-09-07-1631.json",
    "2026-09-08-1513.json",
    "2026-09-09-1510.json",
    "2026-09-10-1502.json",
    "2026-09-11-1503.json",
    "2026-09-12-1410.json",
    "2026-09-13-1458.json",
    "2026-09-14-1701.json",
)
RAMS_KICKOFF = "2026-12-04T01:15:00Z"


def _live_slate() -> list[dict]:
    payload = json.loads(LIVE_SLATE.read_text(encoding="utf-8"))
    return [row for row in payload if isinstance(row, dict)]


def _load_edition(name: str) -> dict:
    return json.loads((archive_replay.EDITIONS / name).read_text(encoding="utf-8"))


def _rams_edition(*, score: str | None = "KC 17–10", stamp: str | None = None, **extra) -> dict:
    review = {
        "opponent": "Los Angeles Rams",
        "result": "W",
        "label": "Week 13 · Thu, Dec 3 · 7:15 PM CT",
    }
    if score:
        review["score"] = score
        pair = score.replace("KC ", "").replace("–", "-")
        review["lede"] = f"The {pair} win at the Los Angeles Rams is the receipt, not the lead."
    payload = {
        "phase": {"type": "regular", "mode": "preview", "week": 14},
        "lastGameReview": review,
    }
    if stamp is not None:
        payload["updatedAt"] = stamp
    else:
        payload["updatedAt"] = "2026-12-07T16:45:00+00:00"
        payload["generatedAt"] = "2026-12-07T09:48:37+00:00"
    payload.update(extra)
    return payload


@contextmanager
def without_rams_map():
    mapped = dict(archive_replay._EVENT_BY_OPP)
    mapped.pop("los angeles rams", None)
    with patch.object(archive_replay, "_EVENT_BY_OPP", mapped):
        yield


@contextmanager
def without_rams_recap():
    original = archive_replay.load_recap

    def _load(event_id: str) -> dict:
        if str(event_id) == "401873096":
            return {}
        return original(event_id)

    with patch.object(archive_replay, "load_recap", _load):
        yield


def _issues_for(edition: dict, schedule: list) -> list[str]:
    last = archive_replay.last_game_for_edition(edition, schedule)
    recap = archive_replay.recaps_by_event().get(str((last or {}).get("id") or "")) or {}
    return facts.check_review(edition, last, recap, schedule=schedule, changed=True)


class ScoreMatchedRams(unittest.TestCase):
    """HK4(a): score-matched path with the Rams map and fixture."""

    def test_w14_edition_resolves_to_regular_season_17_10(self):
        edition = _load_edition(W14_SLUG)
        last = archive_replay.last_game_for_edition(edition, frozen_schedule())
        self.assertEqual(str((last or {}).get("id")), "401873096")
        self.assertEqual((last or {}).get("seasonType"), "reg")
        self.assertTrue((last or {}).get("completed"))
        self.assertEqual(
            ((last or {}).get("kcScore"), (last or {}).get("oppScore")),
            (17, 10),
        )

    def test_wrong_rams_scores_are_not_the_official_final(self):
        """HK5 / HM6: engine rejects 17-13 and 12-20 against the Rams box.

        10-17 is the reverse of 17-10; _check_scores allows both orders, so
        last_game_for_edition must still return 17-10 rather than a swapped pair.
        """
        slate = _live_slate()
        for score in ("KC 17–13", "KC 12–20"):
            with self.subTest(score=score):
                pair = score.replace("KC ", "").replace("–", "-")
                issues = _issues_for(_rams_edition(score=score), slate)
                hits = [
                    item
                    for item in issues
                    if f"score {pair} is not the official final" in item
                ]
                self.assertTrue(hits, issues)
        last = archive_replay.last_game_for_edition(
            _rams_edition(score="KC 10–17"), slate
        )
        self.assertEqual(str((last or {}).get("id")), "401873096")
        self.assertEqual(
            ((last or {}).get("kcScore"), (last or {}).get("oppScore")),
            (17, 10),
        )

    def test_mutated_fixture_final_rejects_real_17_10(self):
        """HM6: fixture 17-13 / 10-17 / 12-20 makes the real W14 17-10 fail."""
        edition = _load_edition(W14_SLUG)
        original = archive_replay.load_recap
        recap = original("401873096")
        slate = frozen_schedule()
        for kc, opp in ((17, 13), (10, 17), (12, 20)):
            with self.subTest(fixture=(kc, opp)):
                mutated = copy.deepcopy(recap)
                mutated["scoringPlays"][-1]["kcScore"] = kc
                mutated["scoringPlays"][-1]["oppScore"] = opp

                def _load(event_id, _mut=mutated):
                    if str(event_id) == "401873096":
                        return _mut
                    return original(event_id)

                with patch.object(archive_replay, "load_recap", _load):
                    last = archive_replay.last_game_for_edition(edition, slate)
                    recap_for = (
                        archive_replay.recaps_by_event().get(
                            str((last or {}).get("id") or "")
                        )
                        or {}
                    )
                    issues = facts.check_review(
                        edition, last, recap_for, schedule=slate, changed=True
                    )
                hits = [
                    item
                    for item in issues
                    if "score 17-10 is not the official final" in item
                ]
                self.assertTrue(hits, issues)


class FallbackRamsWithoutMap(unittest.TestCase):
    """HK4(b) / HS1: map and recap removed; fallback still finds Week 13."""

    def test_live_slate_picks_week13_not_preseason(self):
        edition = _rams_edition(score=None)
        with without_rams_map(), without_rams_recap():
            last = archive_replay.last_game_for_edition(edition, _live_slate())
        self.assertEqual(str((last or {}).get("id")), "401873096")
        self.assertEqual((last or {}).get("seasonType"), "reg")
        self.assertEqual(
            ((last or {}).get("kcScore"), (last or {}).get("oppScore")),
            (17, 10),
        )
        self.assertNotEqual(str((last or {}).get("id")), "401873283")

    def test_wrong_score_still_fails_without_map(self):
        """HK5 with map removed: fallback must not silently accept 12-20."""
        slate = _live_slate()
        with without_rams_map(), without_rams_recap():
            for score in ("KC 17–13", "KC 12–20"):
                with self.subTest(score=score):
                    pair = score.replace("KC ", "").replace("–", "-")
                    issues = _issues_for(_rams_edition(score=score), slate)
                    hits = [
                        item
                        for item in issues
                        if f"score {pair} is not the official final" in item
                    ]
                    self.assertTrue(hits, issues)
            last = archive_replay.last_game_for_edition(
                _rams_edition(score="KC 10–17"), slate
            )
            self.assertEqual(
                ((last or {}).get("kcScore"), (last or {}).get("oppScore")),
                (17, 10),
            )

    def test_frozen_unfinished_week13_is_never_returned(self):
        """HS7: frozen 401873096 is completed false / null scores."""
        edition = _rams_edition(score=None)
        with without_rams_map(), without_rams_recap():
            last = archive_replay.last_game_for_edition(edition, frozen_schedule())
        self.assertNotEqual(str((last or {}).get("id") or ""), "401873096")
        if last:
            self.assertTrue(last.get("completed"))
            self.assertIsNotNone(last.get("kcScore"))
            self.assertFalse(last.get("inProgress"))

    def test_in_progress_row_is_never_returned(self):
        slate = _live_slate()
        for row in slate:
            if str(row.get("id")) == "401873096":
                row["inProgress"] = True
        edition = _rams_edition(score=None)
        with without_rams_map(), without_rams_recap():
            last = archive_replay.last_game_for_edition(edition, slate)
        self.assertNotEqual(str((last or {}).get("id") or ""), "401873096")


class DenverRematch(unittest.TestCase):
    """HK4(c) / HS3: real Denver rows; first-by-opponent would keep Week 1."""

    def test_after_week1_before_week8_picks_opener(self):
        edition = {
            "updatedAt": "2026-10-15T12:00:00Z",
            "phase": {"type": "regular"},
            "lastGameReview": {"opponent": "Denver Broncos"},
        }
        with patch.object(archive_replay, "_EVENT_BY_OPP", {}):
            last = archive_replay.last_game_for_edition(edition, _live_slate())
        self.assertEqual(str((last or {}).get("id")), "401872931")
        self.assertEqual(
            ((last or {}).get("kcScore"), (last or {}).get("oppScore")),
            (31, 10),
        )

    def test_after_week8_picks_rematch_not_first_match(self):
        edition = {
            "updatedAt": "2026-11-02T12:00:00Z",
            "phase": {"type": "regular"},
            "lastGameReview": {"opponent": "Denver Broncos"},
        }
        with patch.object(archive_replay, "_EVENT_BY_OPP", {}):
            last = archive_replay.last_game_for_edition(edition, _live_slate())
        self.assertEqual(str((last or {}).get("id")), "401873033")
        self.assertEqual(
            ((last or {}).get("kcScore"), (last or {}).get("oppScore")),
            (24, 28),
        )
        self.assertNotEqual(str((last or {}).get("id")), "401872931")


class SeattleWeek1Preseason(unittest.TestCase):
    """HK4(d) / HS2: Week 1 Previews keep preseason 401873305."""

    def test_committed_week1_previews_keep_preseason_seattle(self):
        slate = frozen_schedule()
        for name in W1_PREVIEW_SLUGS:
            with self.subTest(slug=name):
                edition = _load_edition(name)
                last = archive_replay.last_game_for_edition(edition, slate)
                self.assertEqual(str((last or {}).get("id")), "401873305")
                self.assertEqual((last or {}).get("seasonType"), "pre")
                self.assertEqual(
                    ((last or {}).get("kcScore"), (last or {}).get("oppScore")),
                    (9, 9),
                )


class SeasonTypeMapping(unittest.TestCase):
    """HS4: explicit map; unknown values do not silently match everything."""

    def test_known_phase_types(self):
        table = (
            ("regular", "reg"),
            ("preseason", "pre"),
            ("training-camp", "pre"),
            ("offseason", "pre"),
            ("playoff", "post"),
            ("playoffs", "post"),
            ("postseason", "post"),
        )
        for phase_type, want in table:
            with self.subTest(phase=phase_type):
                self.assertEqual(
                    archive_replay.slate_season_for_edition(
                        {"phase": {"type": phase_type}}
                    ),
                    want,
                )

    def test_unknown_phase_is_none(self):
        self.assertIsNone(
            archive_replay.slate_season_for_edition({"phase": {"type": "exhibition"}})
        )
        self.assertIsNone(archive_replay.slate_season_for_edition({}))
        self.assertIsNone(archive_replay.slate_season_for_edition(None))


class SyntheticPostseason(unittest.TestCase):
    """HS5: labelled synthetic; no 2026 postseason row exists on the slate."""

    def test_synthetic_playoff_rematch_picks_latest_postseason(self):
        slate = _live_slate() + [
            {
                "id": "syn-pre-buf",
                "week": 1,
                "seasonType": "pre",
                "date": "2026-08-08T00:00:00Z",
                "opponent": "Buffalo Bills",
                "completed": True,
                "inProgress": False,
                "kcScore": 3,
                "oppScore": 6,
            },
            {
                "id": "syn-post-buf",
                "week": 19,
                "seasonType": "post",
                "date": "2027-01-17T21:00:00Z",
                "opponent": "Buffalo Bills",
                "completed": True,
                "inProgress": False,
                "kcScore": 21,
                "oppScore": 17,
            },
        ]
        edition = {
            "phase": {"type": "postseason"},
            "updatedAt": "2027-01-18T12:00:00Z",
            "lastGameReview": {"opponent": "Buffalo Bills"},
        }
        last = archive_replay.last_game_for_edition(edition, slate)
        self.assertEqual(str((last or {}).get("id")), "syn-post-buf")
        self.assertEqual((last or {}).get("seasonType"), "post")
        self.assertEqual(
            ((last or {}).get("kcScore"), (last or {}).get("oppScore")),
            (21, 17),
        )


class ByeWeek(unittest.TestCase):
    """HS6: Week 6 after the Week 5 bye still resolves to Week 4, never null."""

    def test_week6_preview_keeps_week4_raiders(self):
        edition = _load_edition("2026-10-10-2102.json")
        last = archive_replay.last_game_for_edition(edition, _live_slate())
        self.assertIsNotNone(last)
        self.assertEqual(str((last or {}).get("id")), "401872976")
        self.assertEqual(
            ((last or {}).get("kcScore"), (last or {}).get("oppScore")),
            (30, 27),
        )


class FutureGameBound(unittest.TestCase):
    """HS8 / HM8: a completed row after the edition time is never picked."""

    def test_before_week13_kickoff_does_not_pick_rams_regular(self):
        edition = _rams_edition(score=None, stamp="2026-11-30T12:00:00Z")
        with without_rams_map(), without_rams_recap():
            last = archive_replay.last_game_for_edition(edition, _live_slate())
        self.assertEqual(str((last or {}).get("id")), "401873283")
        self.assertNotEqual(str((last or {}).get("id") or ""), "401873096")


class EditionTimeField(unittest.TestCase):
    """HT1–HT4: parsed instants, strict before, timezone spellings."""

    def test_neither_stamp_returns_defined_result(self):
        edition = {"lastGameReview": {"opponent": "Los Angeles Rams"}}
        last = archive_replay.last_game_for_edition(edition, _live_slate())
        self.assertTrue(last is None or isinstance(last, dict))
        self.assertIsNone(archive_replay.edition_as_of(edition))

    def test_updated_at_preferred_over_generated_at(self):
        edition = {
            "updatedAt": "2026-10-15T12:00:00Z",
            "generatedAt": "2026-11-02T12:00:00Z",
            "lastGameReview": {"opponent": "Denver Broncos"},
        }
        with patch.object(archive_replay, "_EVENT_BY_OPP", {}):
            last = archive_replay.last_game_for_edition(edition, _live_slate())
        self.assertEqual(str((last or {}).get("id")), "401872931")

    def test_kickoff_boundaries_are_strict_before(self):
        """Strict: kickoff == edition time is not eligible. Inclusive would pick it."""
        cases = (
            (RAMS_KICKOFF, "401873283", "exact kickoff is not before"),
            ("2026-12-04T01:14:59Z", "401873283", "1s before kickoff"),
            ("2026-12-04T01:15:01Z", "401873096", "1s after kickoff"),
            ("2026-12-04T00:00:00Z", "401873283", "same UTC day, earlier than kickoff"),
        )
        for stamp, want, label in cases:
            with self.subTest(label=label, stamp=stamp):
                edition = _rams_edition(score=None, stamp=stamp)
                with without_rams_map(), without_rams_recap():
                    last = archive_replay.last_game_for_edition(
                        edition, _live_slate()
                    )
                self.assertEqual(str((last or {}).get("id")), want, label)

    def test_timezone_spellings_of_the_same_instant(self):
        """HT3 / HT4: parsed datetimes, not string compare of Z vs +00:00 vs offsets.

        Dec 4 01:15Z kickoff is still Dec 3 in Chicago/MST.
        2026-12-03T23:00:00-06:00 = Dec 4 05:00Z, after kickoff.
        2026-12-03T18:00:00-06:00 = Dec 4 00:00Z, before kickoff.
        """
        after = (
            "2026-12-04T05:00:00Z",
            "2026-12-04T05:00:00+00:00",
            "2026-12-03T23:00:00-06:00",
            "2026-12-03T22:00:00-07:00",
        )
        for stamp in after:
            with self.subTest(stamp=stamp, side="after"):
                edition = _rams_edition(score=None, stamp=stamp)
                with without_rams_map(), without_rams_recap():
                    last = archive_replay.last_game_for_edition(
                        edition, _live_slate()
                    )
                self.assertEqual(str((last or {}).get("id")), "401873096")
        before = "2026-12-03T18:00:00-06:00"
        edition = _rams_edition(score=None, stamp=before)
        with without_rams_map(), without_rams_recap():
            last = archive_replay.last_game_for_edition(edition, _live_slate())
        self.assertEqual(str((last or {}).get("id")), "401873283")
        self.assertNotEqual(str((last or {}).get("id") or ""), "401873096")


class Week13ReviewOverlap(unittest.TestCase):
    """HO4: #454 Week 13 Review 2026-12-05-0641 stays on 401873096."""

    def test_review_resolves_with_and_without_fallback_map(self):
        edition = {
            "updatedAt": "2026-12-05T06:43:30+00:00",
            "generatedAt": "2026-12-05T06:41:19+00:00",
            "edition": "2026 Week 13 · Review",
            "phase": {"type": "regular", "mode": "review", "week": 13},
            "lastGameReview": {
                "opponent": "Los Angeles Rams",
                "result": "W",
                "score": "KC 17–10",
                "label": "Week 13 · Thu, Dec 3 · 7:15 PM CT",
            },
        }
        with_map = archive_replay.last_game_for_edition(edition, frozen_schedule())
        self.assertEqual(str((with_map or {}).get("id")), "401873096")
        with without_rams_map(), without_rams_recap():
            without = archive_replay.last_game_for_edition(edition, _live_slate())
        self.assertEqual(str((without or {}).get("id")), "401873096")
        self.assertEqual(
            ((without or {}).get("kcScore"), (without or {}).get("oppScore")),
            (17, 10),
        )


class BuffaloPrior(unittest.TestCase):
    """HM10 / HM11: Week 12 Buffalo box must bind on a Rams edition."""

    def _preview(self) -> dict:
        return {
            "updatedAt": "2026-12-07T16:45:00+00:00",
            "lastGameReview": {
                "opponent": "Los Angeles Rams",
                "result": "W",
                "score": "KC 17–10",
                "lede": "Kansas City beat the Rams 17-10.",
            },
            "currentState": {
                "lede": "Kansas City lost 10-13 against the Bills."
            },
        }

    def test_buffalo_prior_10_13_is_clean(self):
        preview = self._preview()
        last = archive_replay.last_game_for_edition(preview, frozen_schedule())
        self.assertEqual(str((last or {}).get("id")), "401873096")
        recaps = archive_replay.recaps_by_event()
        recap = recaps.get("401873096") or {}
        prior = recap.get("prior") or {}
        self.assertEqual(str(prior.get("eventId")), "401873082")
        self.assertEqual(prior.get("opponent"), "Buffalo Bills")
        leftover = archive_replay.replay_edition(
            preview, frozen_schedule(), recaps
        )
        self.assertEqual(leftover, [])

    def test_dropping_buffalo_fixture_opponent_flags_10_13(self):
        preview = self._preview()
        labeled = dict(archive_replay._FIXTURE_OPPONENT)
        labeled.pop("401873082", None)
        with patch.object(archive_replay, "_FIXTURE_OPPONENT", labeled):
            leftover = archive_replay.replay_edition(
                preview, frozen_schedule(), archive_replay.recaps_by_event()
            )
        self.assertTrue(
            any("10-13" in item and "official final" in item for item in leftover),
            leftover,
        )

    def test_dropping_rams_to_buffalo_prior_flags_10_13(self):
        preview = self._preview()
        prior_map = dict(archive_replay._PRIOR)
        prior_map.pop("401873096", None)
        with patch.object(archive_replay, "_PRIOR", prior_map):
            leftover = archive_replay.replay_edition(
                preview, frozen_schedule(), archive_replay.recaps_by_event()
            )
        self.assertTrue(
            any("10-13" in item and "official final" in item for item in leftover),
            leftover,
        )


class ExistingArchiveCensus(unittest.TestCase):
    """HK3: 112 pre-W14 editions keep the same last-game id on frozen slate."""

    def test_non_w14_editions_keep_frozen_resolution(self):
        slate = frozen_schedule()
        changed = []
        for path in sorted(archive_replay.EDITIONS.glob("*.json")):
            if path.name == W14_SLUG:
                continue
            if path.name not in archive_replay.committed_edition_names():
                continue
            edition = json.loads(path.read_text(encoding="utf-8"))
            last = archive_replay.last_game_for_edition(edition, slate)
            if path.name.startswith("2026-09-0") and path.name in W1_PREVIEW_SLUGS:
                self.assertEqual(str((last or {}).get("id")), "401873305")
            if last is None:
                continue
            gid = str(last.get("id") or "")
            if gid == "401873283":
                changed.append(path.name)
        self.assertEqual(changed, [])


if __name__ == "__main__":
    unittest.main()
