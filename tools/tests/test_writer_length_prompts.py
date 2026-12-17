"""W1–W6 writer length target, game-day boundary, and schema-key pins."""
from __future__ import annotations

import inspect
import json
import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.chiefs_narrative import config, facts, prompts, providers

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "narrative.yml"

FORBIDDEN_COPY = (
    "FORBIDDEN VERBATIM COPY from the most recent published edition. "
    "Headline, dek, and theEdge must not match these strings "
    "(case and extra whitespace do not count as new copy)."
)
CITATION_RULE = (
    "Every injuries[].source and every "
    "sources[] entry must correspond to a provided news item or be omitted."
)
XSANDOS_SIX = "EXACTLY 6 xsandos cards — four offense, two defense"
GAME_DAY_120 = "Limit last-game context to at most 120 words;"
SYSTEM_CITE = (
    "Cite sources using ONLY the provided news items (match the publisher + url). If "
    "a claim is general football knowledge, you do not need a citation. Do not "
    "fabricate URLs."
)


def _schema_keys(obj, prefix: str = ""):
    if isinstance(obj, dict):
        for key, val in obj.items():
            path = f"{prefix}{key}"
            yield path
            yield from _schema_keys(val, f"{path}.")
    elif isinstance(obj, list) and obj and isinstance(obj[0], dict):
        yield from _schema_keys(obj[0], f"{prefix}[].")


def _preview_phase(kickoff: datetime) -> tuple[dict, list]:
    iso = kickoff.isoformat().replace("+00:00", "Z")
    game = {"date": iso, "opponent": "Bengals"}
    phase = {
        "type": "regular",
        "mode": "preview",
        "week": 16,
        "label": "Week 16 · Preview",
        "nextGame": game,
    }
    return phase, [game]


class W1FloorsByteUnchanged(unittest.TestCase):
    def test_w1_floor_literals_and_values(self):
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
        self.assertIn(GAME_DAY_120, prompts_src)
        self.assertIn(GAME_DAY_120, inspect.getsource(prompts.preview_guidance))


class W2GameDayBoundary(unittest.TestCase):
    def test_w2_exactly_24h_keeps_120_word_cap_no_analysis_minimum(self):
        now = datetime(2026, 10, 25, 0, 0, tzinfo=timezone.utc)
        kickoff = now + timedelta(hours=24)
        phase, games = _preview_phase(kickoff)
        text = prompts.build_user_prompt(
            {"news": [], "lastGameRecap": {}}, phase, games, now=now
        )
        self.assertIn("GAME-DAY PREVIEW", text)
        self.assertIn("120 words", text)
        schema = json.loads(
            prompts._schema_hint(phase, "", is_game_day=True)
        )
        analysis = " ".join(schema["lastGameReview"]["analysis"])
        self.assertNotIn("4-5 film-room", analysis)
        self.assertIn("120-word", analysis)
        self.assertNotIn("4-5 film-room paragraphs", text)

    def test_w2_24h_plus_one_minute_is_not_game_day(self):
        now = datetime(2026, 10, 25, 0, 0, tzinfo=timezone.utc)
        kickoff = now + timedelta(hours=24, minutes=1)
        phase, games = _preview_phase(kickoff)
        text = prompts.build_user_prompt(
            {"news": [], "lastGameRecap": {}}, phase, games, now=now
        )
        self.assertNotIn("GAME-DAY PREVIEW", text)
        self.assertIn("4-5 film-room paragraphs", text)
        self.assertTrue(prompts.is_game_day_preview(phase, games, now=now) is False)
        self.assertTrue(
            prompts.is_game_day_preview(
                _preview_phase(now + timedelta(hours=24))[0],
                _preview_phase(now + timedelta(hours=24))[1],
                now=now,
            )
        )


class W3SchemaKeysAndCitation(unittest.TestCase):
    def test_w3_schema_keys_identical_and_six_xsandos(self):
        preview = json.loads(
            prompts._schema_hint({"type": "regular", "mode": "preview"}, "")
        )
        gameday = json.loads(
            prompts._schema_hint(
                {"type": "regular", "mode": "preview"}, "", is_game_day=True
            )
        )
        self.assertEqual(list(_schema_keys(preview)), list(_schema_keys(gameday)))
        self.assertEqual(len(preview["xsandos"]), 1)
        text = prompts.build_user_prompt(
            {"news": []},
            {"type": "regular", "mode": "preview", "label": "x"},
            [],
        )
        self.assertIn(XSANDOS_SIX, text)
        self.assertIn("four offense, two defense", text)

    def test_w3_forbidden_copy_and_citation_byte_identical(self):
        src = Path(prompts.__file__).read_text(encoding="utf-8")
        self.assertIn(
            "FORBIDDEN VERBATIM COPY from the most recent published edition.",
            src,
        )
        self.assertIn(
            "Headline, dek, and theEdge must not match these strings",
            src,
        )
        self.assertIn("Every injuries[].source and every", src)
        self.assertIn(
            "sources[] entry must correspond to a provided news item or be omitted.",
            src,
        )
        self.assertIn(SYSTEM_CITE, prompts.SYSTEM_PROMPT)
        prior = prompts._prior_titles_block(
            [{"headline": "H", "dek": "D", "theEdge": "E", "mode": "preview"}]
        )
        self.assertIn(FORBIDDEN_COPY, prior)
        text = prompts.build_user_prompt(
            {"news": []},
            {"type": "regular", "mode": "preview", "label": "x"},
            [],
            prior_editions=[{"headline": "H", "dek": "D", "theEdge": "E"}],
        )
        self.assertIn(CITATION_RULE, text)


class W4EffectiveMaxTokens(unittest.TestCase):
    def test_w4_effective_max_tokens_and_timeouts(self):
        prov = Path(providers.__file__).read_text(encoding="utf-8")
        self.assertIn("LLM_MAX_TOKENS", prov)
        self.assertIn("16384", prov)
        self.assertEqual(providers.llm_timeout(), 300)
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("LLM_MAX_TOKENS", workflow)
        self.assertNotIn("LLM_TIMEOUT", workflow)
        deadline = re.search(r"LLM_DEADLINE:.*\|\| '(\d+)'", workflow)
        self.assertIsNotNone(deadline)
        self.assertEqual(deadline.group(1), "600")
        # Default article writer is Grok streaming: max_tokens 16384, HTTP
        # timeout 300s, stream deadline 600s in CI (420s library default).
        prose_words = 4800
        json_overhead_tokens = 2500
        tokens_per_word = 1.3
        needed = int(prose_words * tokens_per_word) + json_overhead_tokens
        self.assertLess(needed, 16384)
        self.assertGreater(16384 - needed, 2000)


class W5ProseWordCounter(unittest.TestCase):
    def test_w5_prose_words_use_edition_word_count(self):
        self.assertEqual(
            facts.edition_word_count.__doc__,
            "Whitespace-separated words across generated edition sections.",
        )
        payload = {"headline": "one two three"}
        self.assertEqual(facts.edition_word_count(payload), 3)
        src = Path(prompts.__file__).read_text(encoding="utf-8")
        self.assertIn("4,200–4,800 prose words", src)
        self.assertIn("3,900-word publish floor", src)


class W6PromptBehavioral(unittest.TestCase):
    def test_w6_length_target_and_section_minimums_in_prompt(self):
        text = prompts.build_user_prompt(
            {"news": []},
            {"type": "regular", "mode": "review", "label": "Week 15 · Review"},
            [],
        )
        self.assertIn("LENGTH TARGET: 4,200–4,800 prose words", text)
        self.assertIn("4-5 film-room paragraphs", text)
        self.assertIn("4-5 takeaways, 3-4 sentences each", text)
        self.assertIn("4-5 substantive paragraphs", text)
        self.assertIn("5-6 items, 2-3 sentences each", text)
        self.assertIn("5-6 matchups, 3-4 sentences per note", text)
        self.assertIn('"body": "3-4 sentences"', text)
        self.assertNotIn('"body": "5-6 items, 3-4 sentences each"', text)


if __name__ == "__main__":
    unittest.main()
