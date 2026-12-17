"""Length + roster isolating fixtures (L1–L5, R1–R5) and mutant killers (M1–M7).

Each independent constraint is its own behavioral fixture. Callers are the
real ones: collect.collect_all, prompts.build_user_prompt, facts.check_review,
facts.retry_instruction, generate.build.
"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from tools.chiefs_narrative import collect, config, facts, generate, odds, phase, prompts, providers

FIXTURES = Path(__file__).resolve().parent / "fixtures"

CAMP_PHASE = {
    "type": "training-camp",
    "label": "Training Camp",
    "mode": "camp",
    "edition": "Test Camp Edition",
}
REVIEW_PHASE = {
    "type": "regular",
    "label": "Week 15 Review",
    "mode": "review",
    "edition": "Test Review Edition",
    "lastGame": {
        "seasonType": "reg",
        "week": 15,
        "date": "2026-12-14T18:00:00Z",
        "homeAway": "home",
        "opponent": "New England Patriots",
        "venue": "GEHA Field at Arrowhead Stadium",
        "completed": True,
        "kcScore": 24,
        "oppScore": 17,
        "id": "401772999",
    },
}
NEXT = [{"opponent": "Denver Broncos", "homeAway": "home", "week": 1}]

FROZEN_ROSTER = [
    {"fullName": "Mansoor Delane", "position": "CB", "group": "defense"},
    {"fullName": "Chris Roland-Wallace", "position": "CB", "group": "defense"},
    {"fullName": "George Karlaftis", "position": "DE", "group": "defense"},
    {"fullName": "Patrick Mahomes", "position": "QB", "group": "offense"},
    {"fullName": "Travis Kelce", "position": "TE", "group": "offense"},
    {"fullName": "Mike Caliendo", "position": "G", "group": "offense"},
]

# Live Chiefs last-name collisions with staff / historical figures. Used so
# `_is_historical_or_staff` is load-bearing (M7): Hunt/Reid/Thomas appear as
# unique roster last names, so Clark Hunt / Andy Reid / Derrick Thomas must
# be exempted rather than skipped because the last name is absent.
COLLISION_ROSTER = FROZEN_ROSTER + [
    {"fullName": "Kareem Hunt", "position": "RB", "group": "offense"},
    {"fullName": "Justin Reid", "position": "S", "group": "defense"},
    {"fullName": "R Mason Thomas", "position": "DE", "group": "defense"},
]

ESPN_ROSTER_PAYLOAD = {
    "athletes": [
        {
            "position": "offense",
            "items": [
                {
                    "fullName": "Patrick Mahomes",
                    "displayName": "Patrick Mahomes",
                    "firstName": "Patrick",
                    "lastName": "Mahomes",
                    "position": {"abbreviation": "QB", "name": "Quarterback"},
                },
                {
                    "fullName": "Kenneth Walker III",
                    "displayName": "Kenneth Walker III",
                    "firstName": "Kenneth",
                    "lastName": "Walker III",
                    "position": {"abbreviation": "RB", "name": "Running Back"},
                },
                {
                    "fullName": "Mike Caliendo",
                    "displayName": "Mike Caliendo",
                    "firstName": "Mike",
                    "lastName": "Caliendo",
                    "position": {"abbreviation": "G", "name": "Guard"},
                },
            ],
        },
        {
            "position": "defense",
            "items": [
                {
                    "fullName": "Mansoor Delane",
                    "displayName": "Mansoor Delane",
                    "firstName": "Mansoor",
                    "lastName": "Delane",
                    "position": {"abbreviation": "CB", "name": "Cornerback"},
                },
                {
                    "fullName": "Chris Roland-Wallace",
                    "displayName": "Chris Roland-Wallace",
                    "firstName": "Chris",
                    "lastName": "Roland-Wallace",
                    "position": {"abbreviation": "CB", "name": "Cornerback"},
                },
                {
                    "fullName": "Melvin Smith Jr.",
                    "displayName": "Melvin Smith Jr.",
                    "firstName": "Melvin",
                    "lastName": "Smith Jr.",
                    "position": {"abbreviation": "CB", "name": "Cornerback"},
                },
                {
                    "fullName": "D'Arco Perkins-McAllister",
                    "displayName": "D'Arco Perkins-McAllister",
                    "firstName": "D'Arco",
                    "lastName": "Perkins-McAllister",
                    "position": {"abbreviation": "S", "name": "Safety"},
                },
            ],
        },
    ]
}

FALLBACK_ROSTER = FROZEN_ROSTER + [
    {"fullName": "Harrison Butker", "position": "K", "group": "special-teams"},
    {"fullName": "James Winchester", "position": "LS", "group": "special-teams"},
    {"fullName": "Kenneth Walker III", "position": "RB", "group": "offense"},
    {"fullName": "Melvin Smith Jr.", "position": "CB", "group": "defense"},
    {"fullName": "L'Jarius Sneed", "position": "CB", "group": "defense"},
]


def _full_roster():
    live = collect.fetch_kc_roster()
    if len(live) >= 40:
        return live
    return list(FALLBACK_ROSTER)


def _desk_filled(missing=()):
    filled = {
        "matchups": [
            {
                "unit": "pass rush",
                "chiefs": "KC",
                "opponent": "NE",
                "edge": "KC",
                "note": "note text",
            }
        ],
        "spotlight": [{"tag": "CB", "title": "Slot", "body": "body text here"}],
        "strategies": ["Crowd the formation and win first down."],
        "debates": ["Does the nickel stay on the field?"],
        "coaching": [{"topic": "Reid", "detail": "detail text here"}],
        "personnel": [{"move": "nickel", "detail": "detail text", "players": ["Mansoor Delane"]}],
        "sources": [
            {
                "title": "t",
                "publisher": "Chiefs.com",
                "url": "https://www.chiefs.com/x",
                "note": "n",
            }
        ],
        "injuries": [{"player": "Pacheco", "status": "Out", "note": "n", "source": "Chiefs.com"}],
    }
    out = {}
    skip = set(missing)
    for key in facts.REQUIRED_DESK_SECTIONS:
        out[key] = [] if key in skip else filled[key]
    return out


def _n_word_edition(n: int, missing=(), extra=None):
    payload = _desk_filled(missing)
    payload["headline"] = ""
    payload["dek"] = ""
    if extra:
        payload.update(extra)
        payload["headline"] = ""
        payload["dek"] = payload.get("dek") or ""
    extra_count = facts.edition_word_count(payload)
    need = n - extra_count
    if need < 1:
        raise AssertionError(f"desk copy already {extra_count} words; cannot pin {n}")
    payload["headline"] = ("word " * need).strip()
    if facts.edition_word_count(payload) != n:
        raise AssertionError(
            f"wanted {n} words, got {facts.edition_word_count(payload)}"
        )
    return payload


def _review_issues(lede: str, roster=FROZEN_ROSTER, recap=None):
    narrative = {"lastGameReview": {"lede": lede}, "headline": "h", "dek": "d", "theEdge": "e"}
    return facts.check_review(
        narrative, {}, recap or {}, roster=roster, copy_gates=False
    )


def _unique_raw(**overrides):
    raw = {
        "headline": "A new camp clock: PUP math, the slot job, and Denver on the horizon",
        "dek": "Today's tape is about who is closing camp jobs, not yesterday's thesis.",
        "theEdge": "Win the slot and the right tackle job this week or Week 1 starts behind.",
        "edition": "2026 Training Camp",
    }
    raw.update(overrides)
    return raw


class _BuildHarness(unittest.TestCase):
    HEADLINE = "Camp is about timing: Mahomes' knee and a defense that has to carry"
    DEK = "A film-room read on the storylines that decide camp."
    EDGE = "If the secondary settles, Kansas City can win early."
    SLUG = "2026-08-29-1540"

    def _edition_payload(self, **overrides):
        payload = {
            "generatedAt": "2026-08-29T15:40:37+00:00",
            "slug": self.SLUG,
            "headline": self.HEADLINE,
            "dek": self.DEK,
            "theEdge": self.EDGE,
        }
        payload.update(overrides)
        return payload

    def _seed_archive(self, tmp: Path):
        archive = tmp / "narrative_archive.json"
        editions = tmp / "narrative_editions"
        editions.mkdir()
        archive.write_text(
            json.dumps(
                [
                    {
                        "generatedAt": "2026-08-29T15:40:37+00:00",
                        "slug": self.SLUG,
                        "headline": self.HEADLINE,
                        "theEdge": self.EDGE,
                    }
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (editions / f"{self.SLUG}.json").write_text(
            json.dumps(self._edition_payload()) + "\n", encoding="utf-8"
        )
        return archive, editions

    def _generation_stack(self, *, llm, archive: Path, editions: Path, extra=None, roster=None):
        stack = ExitStack()
        stack.enter_context(
            patch.object(
                collect,
                "collect_all",
                return_value={
                    "schedule": [],
                    "news": [],
                    "markets": {},
                    "roster": list(roster or []),
                },
            )
        )
        stack.enter_context(patch.object(phase, "detect", return_value=CAMP_PHASE))
        stack.enter_context(patch.object(phase, "next_games", return_value=NEXT))
        stack.enter_context(patch.object(odds, "collect_markets", return_value={}))
        stack.enter_context(patch.object(providers, "generate_via_llm", llm))
        stack.enter_context(patch.object(generate, "_render_diagrams"))
        stack.enter_context(patch.object(generate, "_write_schedule"))
        stack.enter_context(patch.object(generate.config, "ARCHIVE_JSON", archive))
        stack.enter_context(patch.object(generate.config, "EDITIONS_DIR", editions))
        for item in extra or []:
            stack.enter_context(item)
        return stack


class L1FloorsByteUnchanged(unittest.TestCase):
    def test_l1_floors_and_caps_byte_unchanged(self):
        facts_src = Path(facts.__file__).read_text(encoding="utf-8")
        config_src = Path(config.__file__).read_text(encoding="utf-8")
        prompts_src = Path(prompts.__file__).read_text(encoding="utf-8")
        self.assertIn("HOLD_REPAIR_DROPS = 8", facts_src)
        self.assertIn("DROP_REDUCED_WORD_FLOOR = 3315", facts_src)
        self.assertIn("OFFLINE_WORD_FLOOR = 3000", facts_src)
        self.assertIn("PUBLISH_WORD_FLOOR = 3900", config_src)
        self.assertEqual(facts.HOLD_REPAIR_DROPS, 8)
        self.assertEqual(facts.DROP_REDUCED_WORD_FLOOR, 3315)
        self.assertEqual(facts.OFFLINE_WORD_FLOOR, 3000)
        self.assertEqual(facts.PUBLISH_WORD_FLOOR, 3900)
        self.assertIn("Limit last-game context to at most 120 words;", prompts_src)


class L2RetryInstruction(unittest.TestCase):
    def test_l2_retry_restates_length_and_desk_sections(self):
        text = facts.retry_instruction(["box disagrees"], recap={}, roster=FROZEN_ROSTER)
        self.assertIn("4,200–4,800", text)
        self.assertIn("3,900-word publish floor", text)
        for key in (
            "matchups",
            "spotlight",
            "strategies",
            "debates",
            "coaching",
            "personnel",
            "sources",
            "gamePlan",
            "xsandos",
        ):
            self.assertIn(key, text)
        self.assertNotIn("Use last names (Karlaftis, not George)", text)
        self.assertIn("Mansoor Delane", text)
        self.assertIn("Chris Roland-Wallace", text)
        self.assertIn("exact KC roster full names", text)

    def test_l2_retry_without_roster_still_drops_last_name_rule(self):
        text = facts.retry_instruction(["box disagrees"])
        self.assertNotIn("Use last names (Karlaftis, not George)", text)
        self.assertIn("4,200–4,800", text)
        self.assertIn("matchups", text)


class L3SectionPresence(unittest.TestCase):
    def test_l3_complete_edition_returns_empty(self):
        self.assertEqual(facts.missing_desk_sections(_desk_filled()), [])

    def test_l3_one_missing_returns_that_key(self):
        payload = _desk_filled(missing=("matchups",))
        self.assertEqual(facts.missing_desk_sections(payload), ["matchups"])

    def test_l3_retry22_eight_missing(self):
        payload = {}
        missing = facts.missing_desk_sections(payload)
        self.assertEqual(missing, list(facts.REQUIRED_DESK_SECTIONS))
        self.assertEqual(len(missing), 8)

    def test_l3_empty_shape_missing_key(self):
        payload = _desk_filled()
        del payload["spotlight"]
        self.assertIn("spotlight", facts.missing_desk_sections(payload))

    def test_l3_empty_shape_none(self):
        payload = _desk_filled()
        payload["strategies"] = None
        self.assertIn("strategies", facts.missing_desk_sections(payload))

    def test_l3_empty_shape_empty_list(self):
        payload = _desk_filled()
        payload["debates"] = []
        self.assertIn("debates", facts.missing_desk_sections(payload))

    def test_l3_empty_shape_empty_dict(self):
        payload = _desk_filled()
        payload["coaching"] = {}
        self.assertIn("coaching", facts.missing_desk_sections(payload))

    def test_l3_empty_shape_empty_string(self):
        payload = _desk_filled()
        payload["personnel"] = ""
        self.assertIn("personnel", facts.missing_desk_sections(payload))

    def test_l3_empty_shape_whitespace_only(self):
        payload = _desk_filled()
        payload["sources"] = "   "
        self.assertIn("sources", facts.missing_desk_sections(payload))

    def test_l3_empty_shape_list_of_empty_dicts(self):
        payload = _desk_filled()
        payload["injuries"] = [{}]
        self.assertIn("injuries", facts.missing_desk_sections(payload))


class L4ExpansionBoundaries(_BuildHarness):
    def test_l4_n_minus_one_triggers_helper(self):
        payload = _n_word_edition(3899)
        self.assertEqual(facts.edition_word_count(payload), 3899)
        self.assertEqual(facts.missing_desk_sections(payload), [])
        self.assertTrue(facts.needs_length_expansion(payload))

    def test_l4_n_with_zero_missing_does_not_trigger_helper(self):
        payload = _n_word_edition(3900)
        self.assertEqual(facts.edition_word_count(payload), 3900)
        self.assertEqual(facts.missing_desk_sections(payload), [])
        self.assertFalse(facts.needs_length_expansion(payload))

    def test_l4_at_floor_with_one_missing_triggers_helper(self):
        payload = _n_word_edition(3900, missing=("spotlight",))
        self.assertGreaterEqual(facts.edition_word_count(payload), 3900)
        self.assertEqual(facts.missing_desk_sections(payload), ["spotlight"])
        self.assertTrue(facts.needs_length_expansion(payload))

    def test_l4_build_triggers_expansion_when_desk_missing(self):
        llm = Mock(return_value=(_unique_raw(), "grok"))
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(llm=llm, archive=archive, editions=editions):
                generate.build("grok", persist_schedule=False)
        self.assertGreaterEqual(llm.call_count, 2)
        expansion_user = llm.call_args_list[1].args[2]
        self.assertIn("LENGTH EXPANSION", expansion_user)
        self.assertIn("4,200–4,800", expansion_user)

    def test_l4_build_does_not_trigger_when_floor_and_desks_present(self):
        raw = _unique_raw()
        raw.update(_desk_filled())
        raw["headline"] = ("word " * 4000).strip()
        llm = Mock(return_value=(raw, "grok"))
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(llm=llm, archive=archive, editions=editions):
                generate.build("grok", persist_schedule=False)
        self.assertEqual(llm.call_count, 1)
        self.assertNotIn("LENGTH EXPANSION", llm.call_args.args[2])

    def test_l4_build_triggers_when_at_floor_but_one_desk_missing(self):
        raw = _unique_raw()
        raw.update(_desk_filled(missing=("matchups",)))
        raw["headline"] = ("word " * 4000).strip()
        expanded = json.loads(json.dumps(raw))
        expanded["matchups"] = [
            {
                "unit": "added",
                "chiefs": "KC",
                "opponent": "NE",
                "edge": "KC",
                "note": "expanded note " + ("word " * 80),
            }
        ]
        llm = Mock(side_effect=[(raw, "grok"), (expanded, "grok")])
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(llm=llm, archive=archive, editions=editions):
                generate.build("grok", persist_schedule=False)
        self.assertEqual(llm.call_count, 2)
        self.assertIn("LENGTH EXPANSION", llm.call_args_list[1].args[2])

    def test_l4_budget_exhausted_does_not_call_llm_keeps_original(self):
        llm = Mock(return_value=(_unique_raw(), "grok"))
        real_cls = generate.LlmCallBudget

        def factory(*_a, **_k):
            return real_cls(limit=1)

        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            extra = [patch.object(generate, "LlmCallBudget", factory)]
            with self._generation_stack(
                llm=llm, archive=archive, editions=editions, extra=extra
            ):
                result = generate.build("grok", persist_schedule=False)
        self.assertEqual(llm.call_count, 1)
        self.assertEqual(
            result["narrative"]["headline"], _unique_raw()["headline"]
        )

    def test_l4_expansion_counts_against_llm_call_budget(self):
        llm = Mock(return_value=(_unique_raw(), "grok"))
        used = {}

        real_cls = generate.LlmCallBudget

        def factory(*_a, **_k):
            budget = real_cls(limit=6)
            used["budget"] = budget
            return budget

        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            extra = [patch.object(generate, "LlmCallBudget", factory)]
            with self._generation_stack(
                llm=llm, archive=archive, editions=editions, extra=extra
            ):
                generate.build("grok", persist_schedule=False)
        self.assertGreaterEqual(llm.call_count, 2)
        self.assertEqual(used["budget"].used, llm.call_count)

    def test_l4_reject_lower_or_equal_words_keeps_original(self):
        first = _unique_raw()
        first.update(_desk_filled(missing=("spotlight",)))
        first["headline"] = ("alpha " * 200).strip()
        second = json.loads(json.dumps(first))
        second["headline"] = "short"
        second["spotlight"] = [{"tag": "x", "title": "t", "body": "b"}]
        llm = Mock(side_effect=[(first, "grok"), (second, "grok")])
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(llm=llm, archive=archive, editions=editions):
                result = generate.build("grok", persist_schedule=False)
        self.assertIn("alpha", result["narrative"]["headline"])
        self.assertEqual(llm.call_count, 2)

    def test_l4_reject_missing_desks_not_reduced_keeps_original(self):
        first = _unique_raw()
        first.update(_desk_filled(missing=("spotlight",)))
        first["headline"] = ("deskkeep " * 200).strip()
        second = json.loads(json.dumps(first))
        second["headline"] = first["headline"] + " extra extra extra extra extra extra"
        llm = Mock(side_effect=[(first, "grok"), (second, "grok")])
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(llm=llm, archive=archive, editions=editions):
                result = generate.build("grok", persist_schedule=False)
        self.assertEqual(result["narrative"]["headline"], first["headline"])
        self.assertEqual(llm.call_count, 2)

    def test_l4_reject_lost_section_keeps_original(self):
        first = _unique_raw()
        first.update(_desk_filled(missing=("spotlight",)))
        first["headline"] = ("keepmatchups " * 200).strip()
        second = json.loads(json.dumps(first))
        second["matchups"] = []
        second["spotlight"] = [
            {"tag": "x", "title": "t", "body": ("more " * 120).strip()}
        ]
        llm = Mock(side_effect=[(first, "grok"), (second, "grok")])
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(llm=llm, archive=archive, editions=editions):
                result = generate.build("grok", persist_schedule=False)
        self.assertTrue(result["narrative"].get("matchups"))
        self.assertEqual(llm.call_count, 2)

    def test_l4_reject_new_roster_issue_keeps_original(self):
        first = _unique_raw()
        first.update(_desk_filled(missing=("spotlight",)))
        first["personnel"] = [
            {
                "move": "nickel",
                "detail": "Mansoor Delane held the slot all afternoon in camp work.",
                "players": ["Mansoor Delane"],
            }
        ]
        first["headline"] = ("rosterkeep " * 200).strip()
        second = json.loads(json.dumps(first))
        second["spotlight"] = [
            {"tag": "x", "title": "t", "body": ("more " * 80).strip()}
        ]
        second["personnel"] = [
            {
                "move": "nickel",
                "detail": "Mike Delane held the slot all afternoon in camp work.",
                "players": ["Mike Delane"],
            }
        ]
        llm = Mock(side_effect=[(first, "grok"), (second, "grok")])
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(
                llm=llm, archive=archive, editions=editions, roster=FROZEN_ROSTER
            ):
                result = generate.build("grok", persist_schedule=False)
        blob = facts.edition_text(result["narrative"])
        self.assertIn("Mansoor Delane", blob)
        self.assertNotIn("Mike Delane", blob)

    def test_l4_reject_parse_or_llm_failure_keeps_original(self):
        first = _unique_raw()
        first.update(_desk_filled(missing=("spotlight",)))
        first["headline"] = ("parsekeep " * 200).strip()
        llm = Mock(side_effect=[(first, "grok"), RuntimeError("boom")])
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(llm=llm, archive=archive, editions=editions):
                result = generate.build("grok", persist_schedule=False)
        self.assertIn("parsekeep", result["narrative"]["headline"])

    def test_l4_reject_headline_lede_when_untouched_keeps_original(self):
        first = _unique_raw()
        first.update(_desk_filled(missing=("spotlight",)))
        first["headline"] = ("ledekeep " * 200).strip()
        second = json.loads(json.dumps(first))
        second["headline"] = ("newheadline " * 220).strip()
        second["spotlight"] = [
            {"tag": "x", "title": "t", "body": ("more " * 80).strip()}
        ]
        llm = Mock(side_effect=[(first, "grok"), (second, "grok")])
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(llm=llm, archive=archive, editions=editions):
                result = generate.build("grok", persist_schedule=False)
        self.assertIn("ledekeep", result["narrative"]["headline"])
        self.assertNotIn("newheadline", result["narrative"]["headline"])

    def test_l4_reject_published_gate_regression_keeps_original(self):
        first = _unique_raw()
        first.update(_desk_filled(missing=("spotlight",)))
        first["headline"] = ("pubgate " * 200).strip()
        second = json.loads(json.dumps(first))
        second["spotlight"] = [
            {"tag": "x", "title": "t", "body": ("gatewords " * 80).strip()}
        ]
        llm = Mock(side_effect=[(first, "grok"), (second, "grok")])
        real = generate.archive_replay_issues

        def wrapped(narrative, schedule=None):
            issues = real(narrative, schedule)
            if "gatewords" in facts.edition_text(narrative):
                return list(issues) + ["published-edition gate extra"]
            return issues

        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            extra = [patch.object(generate, "archive_replay_issues", wrapped)]
            with self._generation_stack(
                llm=llm, archive=archive, editions=editions, extra=extra
            ):
                result = generate.build("grok", persist_schedule=False)
        self.assertNotIn("gatewords", facts.edition_text(result["narrative"]))
        self.assertIn("pubgate", result["narrative"]["headline"])


class L5Observability(_BuildHarness):
    def test_l5_usage_emits_completion_and_reasoning_tokens_including_absent_zero(self):
        class Resp:
            encoding = "utf-8"

            def iter_lines(self, decode_unicode=True, chunk_size=1):
                yield 'data: {"choices":[{"delta":{"content":"{}"},"finish_reason":"stop"}]}'
                yield 'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":9,"total_tokens":13}}'
                yield "data: [DONE]"

            def close(self):
                return None

        buf = io.StringIO()
        with redirect_stdout(buf):
            providers._read_stream("Grok", Resp())
        logged = buf.getvalue()
        self.assertIn('"completion_tokens": 9', logged)
        self.assertIn('"reasoning_tokens": 0', logged)

    def test_l5_usage_absent_logs_zero_completion_and_reasoning(self):
        class Resp:
            encoding = "utf-8"

            def iter_lines(self, decode_unicode=True, chunk_size=1):
                yield 'data: {"choices":[{"delta":{"content":"{}"},"finish_reason":"stop"}]}'
                yield "data: [DONE]"

            def close(self):
                return None

        buf = io.StringIO()
        with redirect_stdout(buf):
            providers._read_stream("Grok", Resp())
        logged = buf.getvalue()
        self.assertIn('"completion_tokens": 0', logged)
        self.assertIn('"reasoning_tokens": 0', logged)

    def test_l5_section_word_counts_logged_from_build(self):
        llm = Mock(return_value=(_unique_raw(), "grok"))
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(llm=llm, archive=archive, editions=editions):
                with redirect_stdout(buf):
                    generate.build("grok", persist_schedule=False)
        logged = buf.getvalue()
        self.assertIn("section word counts", logged)
        self.assertIn('"matchups":', logged)
        counts = facts.section_word_counts(_desk_filled())
        self.assertGreater(counts["matchups"], 0)
        self.assertGreater(counts["spotlight"], 0)


class R1RosterFetch(unittest.TestCase):
    def test_r1_parse_hyphens_suffixes_apostrophes(self):
        rows = collect.parse_espn_roster(ESPN_ROSTER_PAYLOAD)
        names = {row["fullName"] for row in rows}
        self.assertIn("Chris Roland-Wallace", names)
        self.assertIn("Kenneth Walker III", names)
        self.assertIn("Melvin Smith Jr.", names)
        self.assertIn("D'Arco Perkins-McAllister", names)
        delane = next(row for row in rows if row["fullName"] == "Mansoor Delane")
        self.assertEqual(delane["position"], "CB")
        self.assertEqual(delane["group"], "defense")

    def test_r1_http_failure_returns_empty_and_logs(self):
        buf = io.StringIO()
        with patch.object(
            collect.requests, "get", side_effect=collect.requests.Timeout("nope")
        ), redirect_stdout(buf):
            rows = collect.fetch_kc_roster()
        self.assertEqual(rows, [])
        self.assertIn("warning", buf.getvalue())

    def test_r1_parse_failure_returns_empty_and_logs(self):
        class Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return ["not", "a", "roster"]

        buf = io.StringIO()
        with patch.object(collect.requests, "get", return_value=Resp()), redirect_stdout(buf):
            rows = collect.fetch_kc_roster()
        self.assertEqual(rows, [])

    def test_r1_collect_all_stores_roster(self):
        with patch.object(collect, "resolve_schedule", return_value=[]), patch.object(
            collect, "fetch_news", return_value=[]
        ), patch.object(
            collect.press_conferences, "collect_candidates", return_value=[]
        ), patch.object(
            collect.locker_room, "collect_candidates", return_value=[]
        ), patch.object(
            collect, "fetch_kc_roster", return_value=list(FROZEN_ROSTER)
        ):
            bundle = collect.collect_all()
        self.assertEqual(bundle["roster"][0]["fullName"], "Mansoor Delane")
        self.assertEqual(bundle["roster"][0]["position"], "CB")
        self.assertEqual(bundle["roster"][0]["group"], "defense")


class R2PromptAndPbpExpansion(unittest.TestCase):
    def test_r2_prompt_roster_block_and_pbp_expansion(self):
        recap = {
            "plays": [
                {
                    "text": "KC-M.Delane pass defense (M.Delane)",
                    "kind": "int",
                    "team": "KC",
                },
                {
                    "text": "KC-C.Roland-Wallace tackle (C.Roland-Wallace)",
                    "kind": "fumble",
                    "team": "KC",
                },
            ],
            "scoringPlays": [
                {
                    "team": "KC",
                    "quarter": 2,
                    "clock": "3:11",
                    "type": "INT",
                    "player": "KC-M.Delane",
                    "yards": 12,
                    "scoreAfter": "7-0",
                },
                {
                    "team": "KC",
                    "quarter": 3,
                    "clock": "8:44",
                    "type": "FUM",
                    "player": "(C.Roland-Wallace)",
                    "yards": 0,
                    "scoreAfter": "14-7",
                },
            ],
        }
        signals = {"news": [], "roster": FROZEN_ROSTER, "lastGameRecap": recap}
        text = prompts.build_user_prompt(signals, REVIEW_PHASE, NEXT)
        self.assertIn("KC ROSTER", text)
        self.assertIn("Mansoor Delane", text)
        self.assertIn("Chris Roland-Wallace", text)
        self.assertIn("PBP", text)
        self.assertNotIn("M.Delane", text)
        self.assertNotIn("C.Roland-Wallace", text)

    def test_r2_suffix_not_doubled_on_jr_and_iii(self):
        roster = [
            {"fullName": "Melvin Smith Jr.", "position": "CB", "group": "defense"},
            {"fullName": "Kenneth Walker III", "position": "RB", "group": "offense"},
        ]
        self.assertEqual(
            collect.expand_pbp_initials("KC-M.Smith Jr. in coverage", roster),
            "Melvin Smith Jr. in coverage",
        )
        self.assertEqual(
            collect.expand_pbp_initials("KC-K.Walker III took the carry", roster),
            "Kenneth Walker III took the carry",
        )

    def test_r2_prompt_expands_drive_results_401872931(self):
        recap = json.loads(
            (FIXTURES / "espn_401872931_recap.json").read_text(encoding="utf-8")
        )
        roster = _full_roster()
        text = prompts.build_user_prompt(
            {"news": [], "roster": roster, "lastGameRecap": recap},
            REVIEW_PHASE,
            NEXT,
        )
        self.assertNotIn("M.Delane", text)
        self.assertNotIn("C.Roland-Wallace", text)
        self.assertNotIn("H.Butker", text)
        self.assertNotIn("J.Winchester", text)
        self.assertIn("Mansoor Delane", text)
        self.assertIn("Harrison Butker", text)
        self.assertIn("James Winchester", text)

    def test_r2_prompt_expands_drive_results_401873296(self):
        recap = json.loads(
            (FIXTURES / "espn_401873296_recap.json").read_text(encoding="utf-8")
        )
        roster = _full_roster()
        text = prompts.build_user_prompt(
            {"news": [], "roster": roster, "lastGameRecap": recap},
            REVIEW_PHASE,
            NEXT,
        )
        self.assertNotIn("M.Delane", text)
        self.assertNotIn("C.Roland-Wallace", text)
        self.assertNotIn("H.Butker", text)
        self.assertNotIn("J.Winchester", text)
        self.assertIn("Chris Roland-Wallace", text)
        self.assertIn("Harrison Butker", text)
        self.assertIn("James Winchester", text)

    def test_r2_collision_same_team_leaves_unexpanded(self):
        roster = [
            {"fullName": "Trey Smith", "position": "G", "group": "offense"},
            {"fullName": "Tyreke Smith", "position": "DE", "group": "defense"},
        ]
        text = collect.expand_pbp_initials("KC-T.Smith false start", roster)
        self.assertEqual(text, "KC-T.Smith false start")

    def test_r2_cross_team_without_prefix_leaves_unexpanded(self):
        roster = [{"fullName": "Mansoor Delane", "position": "CB", "group": "defense"}]
        text = collect.expand_pbp_initials(
            "(M.Delane) in coverage", roster, other_names=["Mike Delane"]
        )
        self.assertEqual(text, "(M.Delane) in coverage")

    def test_r2_kc_prefix_resolves_cross_team_collision(self):
        roster = [{"fullName": "Mansoor Delane", "position": "CB", "group": "defense"}]
        text = collect.expand_pbp_initials(
            "KC-M.Delane in coverage", roster, other_names=["Mike Delane"]
        )
        self.assertEqual(text, "Mansoor Delane in coverage")

    def test_r2_collect_all_to_prompt_real_caller(self):
        with patch.object(collect, "resolve_schedule", return_value=[]), patch.object(
            collect, "fetch_news", return_value=[]
        ), patch.object(
            collect.press_conferences, "collect_candidates", return_value=[]
        ), patch.object(
            collect.locker_room, "collect_candidates", return_value=[]
        ), patch.object(
            collect, "fetch_kc_roster", return_value=list(FROZEN_ROSTER)
        ):
            bundle = collect.collect_all()
        bundle["lastGameRecap"] = {
            "plays": [{"text": "KC-M.Delane breakup", "kind": "int", "team": "KC"}]
        }
        text = prompts.build_user_prompt(bundle, REVIEW_PHASE, NEXT)
        self.assertIn("Mansoor Delane", text)
        self.assertIn("PBP", text)
        self.assertNotIn("M.Delane", text)


class R3NoSilentRewrite(unittest.TestCase):
    def test_r3_check_review_flags_without_rewriting_copy(self):
        narrative = {
            "lastGameReview": {"lede": "Mike Delane blanketed the slot."},
            "headline": "h",
            "dek": "d",
            "theEdge": "e",
        }
        before = json.dumps(narrative)
        issues = facts.check_review(
            narrative, {}, {}, roster=FROZEN_ROSTER, copy_gates=False
        )
        self.assertTrue(any("roster identity" in item for item in issues), issues)
        self.assertEqual(json.dumps(narrative), before)
        self.assertIn("Mike Delane", narrative["lastGameReview"]["lede"])


class R4NameIdentityGate(unittest.TestCase):
    def test_r4_flag_wrong_first_name_delane(self):
        issues = _review_issues("Mike Delane blanketed the slot.")
        self.assertTrue(any("Delane" in item for item in issues), issues)

    def test_r4_flag_wrong_first_name_roland_wallace(self):
        issues = _review_issues("Christian Roland-Wallace missed the tackle.")
        self.assertTrue(any("Roland-Wallace" in item for item in issues), issues)

    def test_r4_flag_wrong_first_name_karlaftis(self):
        issues = _review_issues("Greg Karlaftis set the edge.")
        self.assertTrue(any("Karlaftis" in item for item in issues), issues)

    def test_r4_flag_wrong_first_name_mahomes(self):
        issues = _review_issues("Pete Mahomes checked the protection.")
        self.assertTrue(any("Mahomes" in item for item in issues), issues)

    def test_r4_flag_wrong_initial_delane(self):
        issues = _review_issues("T. Delane blanketed the slot.")
        self.assertTrue(any("initial" in item and "Delane" in item for item in issues), issues)

    def test_r4_flag_wrong_initial_roland_wallace(self):
        issues = _review_issues("R. Roland-Wallace missed the tackle.")
        self.assertTrue(
            any("initial" in item and "Roland-Wallace" in item for item in issues),
            issues,
        )

    def test_r4_flag_wrong_first_despite_other_team_in_sentence(self):
        for sentence in (
            "Mike Delane covered the Broncos receiver.",
            "Christian Roland-Wallace shadowed the Patriots slot.",
            "T. Delane pressed the Raiders receiver.",
            "Denver could not shake Mike Delane.",
            "Mike Delane covered the receiver.",
        ):
            issues = _review_issues(sentence)
            self.assertTrue(issues, sentence)

    def test_r4_pass_direct_opponent_attribution(self):
        roster = FROZEN_ROSTER + [
            {"fullName": "Cyrus Allen", "position": "WR", "group": "offense"}
        ]
        for sentence in (
            "Broncos cornerback Mike Delane blanketed the slot.",
            "Bills quarterback Josh Allen threw late.",
            "Josh Allen (BUF) threw late.",
            "Patriots' Mike Delane sat in the slot.",
        ):
            issues = _review_issues(sentence, roster=roster)
            self.assertEqual(issues, [], sentence)

    def test_r4_flag_unrostered_chiefs_linebacker(self):
        issues = _review_issues("Chiefs linebacker Marcus Vance blew up the run.")
        self.assertTrue(any("unrostered" in item for item in issues), issues)

    def test_r4_flag_unrostered_kansas_city_cornerback(self):
        issues = _review_issues("Kansas City cornerback Devon Holloway sat in Cover-2.")
        self.assertTrue(any("unrostered" in item for item in issues), issues)

    def test_r4_flag_wrong_opponent_first_name(self):
        recap = {"passing": [{"player": "Josh Downs", "team": "IND", "attempts": 0}]}
        issues = _review_issues(
            "John Downs beat the slot corner on third down.", recap=recap
        )
        self.assertTrue(any("opponent" in item and "Downs" in item for item in issues), issues)

    def test_r4_pass_exact_roster_full_names(self):
        for name in (
            "Mansoor Delane",
            "Chris Roland-Wallace",
            "Mike Caliendo",
            "Patrick Mahomes",
            "Travis Kelce",
        ):
            issues = _review_issues(f"{name} made the play.")
            self.assertEqual(issues, [], name)

    def test_r4_pass_last_name_only(self):
        for name in ("Delane", "Roland-Wallace", "Karlaftis", "Mahomes"):
            issues = _review_issues(f"{name} made the play.")
            self.assertEqual(issues, [], name)

    def test_r4_pass_function_word_before_last_name(self):
        for sentence in (
            "With Mahomes under center, the offense is ready.",
            "But Kelce can still win inside.",
            "After Delane blanketed the slot.",
            "Will Mahomes start this week?",
        ):
            issues = _review_issues(sentence)
            self.assertEqual(issues, [], sentence)

    def test_r4_pass_function_word_before_opponent_last_name(self):
        recap = {"passing": [{"player": "Josh Downs", "team": "IND", "attempts": 7}]}
        issues = _review_issues("With Downs in the slot, the coverage rotates.", recap=recap)
        self.assertEqual(issues, [])

    def test_r4_pass_coaches_and_staff(self):
        for sentence in (
            "Chiefs coach Andy Reid kept the play in.",
            "Chiefs defensive coordinator Steve Spagnuolo spun the safety.",
            "Matt Nagy called the boot.",
            "Brett Veach added a veteran.",
            "Clark Hunt addressed the team.",
            "Dave Toub got the return set.",
        ):
            issues = _review_issues(sentence)
            self.assertEqual(issues, [], sentence)

    def test_r4_pass_staff_and_historical_when_roster_last_collides(self):
        first, last = collect.split_player_full_name("R Mason Thomas")
        self.assertEqual((first, last), ("R Mason", "Thomas"))
        for sentence in (
            "Chiefs owner Clark Hunt addressed the team.",
            "Chiefs coach Andy Reid kept the play in.",
            "Derrick Thomas is the standard on the edge.",
            "Chiefs defensive coordinator Steve Spagnuolo spun the safety.",
        ):
            issues = _review_issues(sentence, roster=COLLISION_ROSTER)
            self.assertEqual(issues, [], sentence)
        for name in ("Kareem Hunt", "Justin Reid", "R Mason Thomas"):
            issues = _review_issues(f"{name} made the play.", roster=COLLISION_ROSTER)
            self.assertEqual(issues, [], name)

    def test_r4_flag_wrong_first_name_on_colliding_staff_last(self):
        issues = _review_issues("Pete Reid played safety.", roster=COLLISION_ROSTER)
        self.assertTrue(any("Reid" in item for item in issues), issues)
        issues = _review_issues("Mike Hunt took the carry.", roster=COLLISION_ROSTER)
        self.assertTrue(any("Hunt" in item for item in issues), issues)
        issues = _review_issues("Christian Thomas set the edge.", roster=COLLISION_ROSTER)
        self.assertTrue(any("Thomas" in item for item in issues), issues)

    def test_r4_pass_historical_and_venue_nouns(self):
        for sentence in (
            "Len Dawson still owns the building.",
            "Derrick Thomas is the standard on the edge.",
            "Arrowhead Stadium will be loud.",
            "Kansas City Chiefs host the next one.",
            "Super Bowl leftover tape still matters.",
        ):
            issues = _review_issues(sentence)
            self.assertEqual(issues, [], sentence)

    def test_r4_pass_opponent_box_full_name(self):
        recap = {"passing": [{"player": "Josh Downs", "team": "IND", "attempts": 7}]}
        issues = _review_issues("Josh Downs beat the slot corner.", recap=recap)
        self.assertEqual(issues, [])

    def test_r4_christian_is_not_a_chris_nickname(self):
        self.assertNotIn("christian", facts.ROSTER_NICKNAMES.get("chris") or ())
        issues = _review_issues("Christian Roland-Wallace missed the tackle.")
        self.assertTrue(issues)

    def test_r4_empty_roster_skips_with_zero_flags(self):
        issues = _review_issues("Mike Delane blanketed the slot.", roster=[])
        self.assertEqual(issues, [])
        issues = facts.check_review(
            {"lastGameReview": {"lede": "Mike Delane blanketed the slot."}},
            {},
            {},
            roster=None,
        )
        self.assertEqual(issues, [])


class R5ExistingEditionRegression(unittest.TestCase):
    def test_r5_archived_and_fixture_editions_no_staff_false_positives(self):
        paths = list(FIXTURES.glob("edition_*.json"))
        self.assertTrue(paths, "expected fixture editions")
        banned = (
            "Andy Reid",
            "Steve Spagnuolo",
            "Matt Nagy",
            "Brett Veach",
            "Clark Hunt",
            "Dave Toub",
            "Len Dawson",
            "Derrick Thomas",
        )
        flagged = []
        for path in paths:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            issues = facts.check_review(
                payload, {}, {}, roster=FROZEN_ROSTER, copy_gates=False
            )
            roster_issues = [item for item in issues if "roster identity" in item]
            for item in roster_issues:
                if any(name in item for name in banned):
                    flagged.append((path.name, item))
                if "('Delane')" in item or "('Karlaftis')" in item or "('Mahomes')" in item:
                    flagged.append((path.name, item))
        self.assertEqual(flagged, [])

    def test_r5_live_narrative_zero_roster_false_positives(self):
        root = Path(__file__).resolve().parents[2]
        live_path = root.joinpath("data", "narrative.json")
        self.assertTrue(live_path.is_file())
        payload = json.loads(live_path.read_text(encoding="utf-8"))
        roster = _full_roster()
        recap = {"kcRoster": roster}
        issues = facts.check_review(
            payload, {}, recap, roster=roster, copy_gates=True
        )
        roster_issues = [item for item in issues if "roster identity" in item]
        self.assertEqual(roster_issues, [])

    def test_r5_cross_newline_and_cross_field_not_joined(self):
        self.assertEqual(
            _review_issues("Monday\nMahomes checked the protection."), []
        )
        self.assertEqual(_review_issues("Feature\nKelce on early downs."), [])
        narrative = {
            "headline": "h",
            "dek": "d",
            "theEdge": "e",
            "playmakers": [{"name": "Mahomes", "role": "Walker"}],
        }
        issues = facts.check_review(
            narrative, {}, {}, roster=FROZEN_ROSTER, copy_gates=False
        )
        self.assertFalse(any("roster identity" in item for item in issues), issues)

    def test_r5_imperative_and_non_name_leading_tokens(self):
        roster = FROZEN_ROSTER + [
            {"fullName": "Kenneth Walker III", "position": "RB", "group": "offense"}
        ]
        for sentence in (
            "Give Mahomes the ball.",
            "Sell Walker in this look.",
            "Feature Kelce on early downs.",
            "Use Delane in the slot.",
            "Monday Mahomes threw it.",
        ):
            issues = _review_issues(sentence, roster=roster)
            self.assertEqual(issues, [], sentence)

    def test_r5_apostrophe_prefix_first_name(self):
        roster = FROZEN_ROSTER + [
            {"fullName": "L'Jarius Sneed", "position": "CB", "group": "defense"}
        ]
        self.assertEqual(
            _review_issues("Jarius Sneed covered the slot.", roster=roster), []
        )
        self.assertEqual(
            _review_issues("L'Jarius Sneed covered the slot.", roster=roster), []
        )

    def test_r5_recap_backed_opponent_name_exempt(self):
        roster = FROZEN_ROSTER + [
            {"fullName": "Cyrus Allen", "position": "WR", "group": "offense"}
        ]
        recap = {"passing": [{"player": "Josh Allen", "team": "BUF", "attempts": 30}]}
        self.assertEqual(
            _review_issues("Josh Allen threw late.", roster=roster, recap=recap),
            [],
        )
        self.assertTrue(
            _review_issues("Josh Allen threw late.", roster=roster, recap={})
        )
        self.assertTrue(
            _review_issues(
                "Mike Delane covered the receiver.", roster=roster, recap=recap
            )
        )

    def test_r5_opponent_loop_adverbs_kc_initial_and_pbp_xlast(self):
        recap_barner = {
            "receiving": [
                {"player": "AJ Barner", "team": "SEA", "receptions": 4},
                {"player": "Sam Darnold", "team": "SEA", "attempts": 28},
            ]
        }
        self.assertEqual(
            _review_issues("Later Barner found the seam.", recap=recap_barner),
            [],
        )
        self.assertEqual(
            _review_issues("Later Darnold checked the protection.", recap=recap_barner),
            [],
        )

        smith_roster = FROZEN_ROSTER + [
            {"fullName": "Melvin Smith Jr.", "position": "CB", "group": "defense"},
            {"fullName": "Trey Smith", "position": "G", "group": "offense"},
        ]
        recap_smith = {
            "passing": [{"player": "Geno Smith", "team": "NYJ", "attempts": 31}]
        }
        self.assertEqual(
            _review_issues(
                "M. Smith sat in the slot.", roster=smith_roster, recap=recap_smith
            ),
            [],
        )

        walker_roster = FROZEN_ROSTER + [
            {"fullName": "Kenneth Walker III", "position": "RB", "group": "offense"},
            {"fullName": "Cooper McDonald", "position": "LB", "group": "defense"},
        ]
        recap_pbp = {
            "plays": ["(Q.Walker) in coverage", "sack by W.McDonald"],
            "scoringPlays": [{"text": "Q.Walker interception", "team": "LV"}],
        }
        self.assertEqual(
            _review_issues(
                "Q. Walker sat in the second level.",
                roster=walker_roster,
                recap=recap_pbp,
            ),
            [],
        )
        self.assertEqual(
            _review_issues(
                "Quay Walker sat in the second level.",
                roster=walker_roster,
                recap=recap_pbp,
            ),
            [],
        )
        self.assertEqual(
            _review_issues(
                "W. McDonald collapsed the pocket.",
                roster=walker_roster,
                recap=recap_pbp,
            ),
            [],
        )
        self.assertTrue(
            _review_issues(
                "Quay Walker sat in the second level.",
                roster=walker_roster,
                recap={},
            )
        )
        recap_downs = {"passing": [{"player": "Josh Downs", "team": "IND", "attempts": 0}]}
        self.assertTrue(
            any(
                "opponent" in item and "Downs" in item
                for item in _review_issues(
                    "John Downs beat the slot corner on third down.",
                    recap=recap_downs,
                )
            )
        )


class CollectPromptReviewBuildChain(_BuildHarness):
    def test_collect_prompt_review_build_use_same_roster(self):
        with patch.object(collect, "resolve_schedule", return_value=[]), patch.object(
            collect, "fetch_news", return_value=[]
        ), patch.object(
            collect.press_conferences, "collect_candidates", return_value=[]
        ), patch.object(
            collect.locker_room, "collect_candidates", return_value=[]
        ), patch.object(
            collect, "fetch_kc_roster", return_value=list(FROZEN_ROSTER)
        ):
            bundle = collect.collect_all()
        prompt = prompts.build_user_prompt(bundle, CAMP_PHASE, NEXT)
        self.assertIn("Mansoor Delane", prompt)
        issues = facts.check_review(
            {"lastGameReview": {"lede": "Mike Delane blanketed the slot."}},
            {},
            {"kcRoster": bundle["roster"]},
            roster=bundle["roster"],
        )
        self.assertTrue(any("roster identity" in item for item in issues), issues)
        retry = facts.retry_instruction(issues, recap={"kcRoster": bundle["roster"]}, roster=bundle["roster"])
        self.assertIn("Mansoor Delane", retry)
        self.assertIn("4,200–4,800", retry)
        llm = Mock(return_value=(_unique_raw(), "grok"))
        with tempfile.TemporaryDirectory() as tmp:
            archive, editions = self._seed_archive(Path(tmp))
            with self._generation_stack(
                llm=llm, archive=archive, editions=editions, roster=bundle["roster"]
            ):
                generate.build("grok", persist_schedule=False)
        first_user = llm.call_args_list[0].args[2]
        self.assertIn("KC ROSTER", first_user)
        self.assertIn("Mansoor Delane", first_user)


if __name__ == "__main__":
    unittest.main()
