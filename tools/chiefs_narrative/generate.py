"""End-to-end: collect -> phase -> write -> render diagrams -> write JSON.

Run it directly::

    python -m tools.chiefs_narrative.generate            # auto-pick provider
    python -m tools.chiefs_narrative.generate --provider grok
    python -m tools.chiefs_narrative.generate --provider offline
    python -m tools.chiefs_narrative.generate --schedule-only  # slate only
    python -m tools.chiefs_narrative.generate --diagrams-only  # SVG from JSON
    python -m tools.chiefs_narrative.generate --check-edition  # review + SVG gate
    python -m tools.chiefs_narrative.generate --gate-replay  # hold-only leftover vs refuse real issues
    python -m tools.chiefs_narrative.generate --dry-run  # print, don't write

Environment (all optional):
    CHIEFS_PROVIDER   force one of: grok|openai|anthropic|claude-cli|codex-cli|offline
    XAI_API_KEY (or GROK_API_KEY) / GROK_MODEL / XAI_BASE_URL  — Grok wins over OpenAI
    OPENAI_API_KEY / OPENAI_MODEL / OPENAI_BASE_URL
    ANTHROPIC_API_KEY / ANTHROPIC_MODEL
    ODDS_API_KEY      optional sportsbook consensus via The Odds API
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import collect, config, diagrams, facts, known_errors, odds, offline, phase as phase_mod
from . import hero_media, hero_posts, locker_room, press_conferences, prompts, providers, review_gate, schema, x_embeds

_CT = ZoneInfo("America/Chicago")

# How many published headlines to show the writer as "do not reuse".
RECENT_HEADLINE_LIMIT = 8
# Initial draft plus this many fact-check rewrites. The failed daily run
# 36358665975 died after one retry on mixed-team sentences.
FACT_CHECK_RETRIES = 2
# After a full-article uniqueness or fact-check rewrite, a cloned dek is
# regenerated in place this many times before the run fails — still
# bounded by the run-wide LLM call budget.
DEK_CLONE_ATTEMPTS = 3
# Run 41087549083: a fact-check rewrite cloned dek+theEdge and the
# uniqueness gate hard-failed after retries were spent. One full
# uniqueness rewrite is allowed from the remaining LLM budget when a
# fact-check draft clones more than just the dek.
FACT_CHECK_UNIQUENESS_RETRIES = 1
# One wall-clock budget for every generate_via_llm call (draft, uniqueness
# rewrite, fact-check rewrite, dek-only regen). 13 × 600s does not fit the
# 65-minute job; 6 × 600s does.
LLM_CALL_BUDGET = 6
REPLAY_NOT_RUN = "replay not run"
HARD_REPLAY_RC = 1


class LlmCallBudget:
    """Run-wide cap on provider calls. Exhaustion skips further LLM work."""

    def __init__(self, limit: int = LLM_CALL_BUDGET):
        self.limit = limit
        self.used = 0

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    def take(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


class DuplicateNarrativeError(RuntimeError):
    """Raised when an edition still clones the most recent published copy after retry."""


class LiveGameSkip(RuntimeError):
    """Do not mint a new edition (live game, or a signed Review already landed)."""


class FactCheckError(facts.FactCheckError):
    """Review still disagrees with ESPN after one retry; do not publish."""


def _slugify(text: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return text or "play"


def _xo_side(card: dict) -> str:
    spec = diagrams.CONCEPTS.get((card or {}).get("concept") or "")
    return (spec or {}).get("side") or "offense"


def _real_xo_card(card: dict) -> bool:
    if not isinstance(card, dict):
        return False
    return bool((card.get("why") or "").strip() or (card.get("situation") or "").strip())


def _concept_card(key: str, pool: list[dict]) -> dict | None:
    for card in pool:
        if card.get("concept") == key and _real_xo_card(card):
            return card
    spec = diagrams.CONCEPTS.get(key)
    if not spec:
        return None
    return {
        "title": spec["title"],
        "situation": spec["blurb"],
        "concept": key,
        "why": spec["blurb"],
        "coaching": spec["blurb"],
        "labels": {},
    }


def _ensure_six_xsandos(narrative: dict, signals: dict, ph: dict, upcoming: list) -> None:
    """Guarantee six real cards: four offense, two defense.

    Empty DEFAULT_CONCEPT placeholders are dropped. Defense must include
    Cover-2 and the zone blitz — the page promises those two looks.
    Top up from the offline writer; do not pad with empty cards.
    """
    cards = [c for c in (narrative.get("xsandos") or []) if _real_xo_card(c)]
    pool = [
        c
        for c in schema._norm_xsandos(offline.write(signals, ph, upcoming).get("xsandos"))
        if _real_xo_card(c)
    ]
    offense = [c for c in cards if _xo_side(c) == "offense"]
    defense = [c for c in cards if _xo_side(c) == "defense"]

    def _take(side: str, dest: list, want: int) -> None:
        for card in pool:
            if len(dest) >= want:
                return
            if _xo_side(card) != side:
                continue
            if card["concept"] in {c["concept"] for c in dest}:
                continue
            dest.append(card)

    _take("offense", offense, 4)
    for key in ("cover_two", "zone_blitz"):
        if any(c.get("concept") == key for c in defense):
            continue
        extra = _concept_card(key, pool)
        if extra:
            defense.append(extra)
    _take("defense", defense, 2)
    if len(offense) < 4:
        for key, spec in diagrams.CONCEPTS.items():
            if spec["side"] != "offense":
                continue
            if any(c.get("concept") == key for c in offense):
                continue
            extra = _concept_card(key, pool)
            if extra:
                offense.append(extra)
            if len(offense) >= 4:
                break
    offense = offense[:4]
    defense = defense[:2]
    narrative["xsandos"] = offense[:4] + defense[:2]


def _ensure_next_game(narrative: dict, ph: dict) -> None:
    """If the writer skipped nextGame, fill it from the live schedule row."""
    nxt = ph.get("nextGame")
    if not nxt or nxt.get("completed"):
        return
    if narrative.get("nextGame", {}).get("opponent"):
        return
    narrative["nextGame"] = schema._norm_next_game(
        phase_mod.format_next_game(nxt)
    )


def _ensure_desk_sections(
    narrative: dict, signals: dict, ph: dict, upcoming: list
) -> None:
    """Guarantee last-game / current-state / next-game plan when facts exist."""
    fallback = None

    def _fallback() -> dict:
        nonlocal fallback
        if fallback is None:
            fallback = offline.write(signals, ph, upcoming)
        return fallback

    if ph.get("lastGame") and not narrative.get("lastGameReview", {}).get("lede"):
        narrative["lastGameReview"] = schema._norm_last_game_review(
            _fallback().get("lastGameReview")
        )
    if not narrative.get("currentState", {}).get("lede"):
        narrative["currentState"] = schema._norm_current_state(
            _fallback().get("currentState")
        )
    if not narrative.get("gamePlan", {}).get("lede"):
        narrative["gamePlan"] = schema._norm_game_plan(_fallback().get("gamePlan"))

    review = narrative.get("lastGameReview") or {}
    last = ph.get("lastGame")
    if review:
        if last:
            header = phase_mod.format_last_game(last)
            # ESPN slate facts win over writer copy: date, result, and score
            # are not the model's to invent. Empty ESPN fields must also win
            # so a score-less row cannot leak a model 7–7.
            for key in ("opponent", "label"):
                if header.get(key):
                    review[key] = header[key]
        if last and phase_mod.is_final(last):
            header = phase_mod.format_last_game(last)
            review["result"] = header.get("result") or ""
            review["score"] = header.get("score") or ""
        else:
            review["result"] = ""
            review["score"] = ""
        narrative["lastGameReview"] = review

    nxt = narrative.get("nextGame") or {}
    slate_next = ph.get("nextGame")
    if slate_next and not slate_next.get("completed") and nxt:
        card = phase_mod.format_next_game(slate_next)
        for key in ("opponent", "label", "at", "tv"):
            if card.get(key):
                nxt[key] = card[key]
        narrative["nextGame"] = nxt


_SLUG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(\d{2})(\d{2})$")


def _edition_slug(narrative: dict) -> str:
    """Stable per-edition slug from the generation timestamp, e.g. 2026-07-25-1930."""
    stamp = (narrative.get("generatedAt") or config.iso_now())[:16]  # YYYY-MM-DDTHH:MM
    return stamp.replace("T", "-").replace(":", "")


def _bump_slug(slug: str) -> str:
    """Advance HHMM by one minute, wrapping inside the same calendar day."""
    match = _SLUG_RE.fullmatch(slug or "")
    if not match:
        raise ValueError(f"not an edition slug: {slug!r}")
    day = match.group(1)
    total = (int(match.group(2)) * 60 + int(match.group(3)) + 1) % (24 * 60)
    return f"{day}-{total // 60:02d}{total % 60:02d}"


def _slug_exists(slug: str) -> bool:
    """True when an edition file or image directory already owns this id."""
    if not slug:
        return False
    if (config.EDITIONS_DIR / f"{slug}.json").is_file():
        return True
    image_dir = config.DIAGRAM_DIR / slug
    try:
        return image_dir.is_dir() and any(image_dir.iterdir())
    except OSError:
        return False


def _mint_unique_slug(narrative: dict) -> str:
    """Mint from generatedAt / current time; bump HHMM while that id exists.

    Preview and Review on the same calendar day are different editions.
    Never reuse another edition's slug or image directory.
    """
    slug = _edition_slug(narrative)
    start = slug
    for _ in range(24 * 60):
        if not _slug_exists(slug):
            narrative["slug"] = slug
            return slug
        slug = _bump_slug(slug)
        if slug == start:
            break
    raise RuntimeError(
        f"Chiefs Narrative could not mint a free edition slug from {start}"
    )


def _edition_calendar_day(payload: dict | None) -> str:
    """America/Chicago calendar day for an edition (YYYY-MM-DD).

    Same-day Preview and Review keep separate slugs. UTC midnight is still
    Tuesday in Kansas City.
    """
    stamp = ((payload or {}).get("generatedAt") or "").strip()
    if stamp:
        try:
            dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(_CT).date().isoformat()
        except ValueError:
            pass
    slug = ((payload or {}).get("slug") or "").strip()
    if len(slug) >= 10 and slug[4] == "-" and slug[7] == "-":
        return slug[:10]
    return ""


def _prior_day_editions(recent: list[dict] | None, day: str) -> list[dict]:
    """Recent editions from earlier calendar days — not today's live copy."""
    rows = list(recent or [])
    if not day:
        return rows
    return [ed for ed in rows if _edition_calendar_day(ed) != day]


def normalize_copy(text) -> str:
    """Case-insensitive, whitespace-normalized copy key for uniqueness checks."""
    return " ".join(str(text or "").lower().split())


def _norm_copy(text) -> str:
    return normalize_copy(text)


def _edition_snapshot(payload: dict) -> dict:
    phase = payload.get("phase") if isinstance(payload.get("phase"), dict) else {}
    return {
        "generatedAt": payload.get("generatedAt") or "",
        "slug": payload.get("slug") or "",
        "headline": payload.get("headline") or "",
        "dek": payload.get("dek") or "",
        "theEdge": payload.get("theEdge") or "",
        "edition": payload.get("edition") or "",
        "mode": phase.get("mode") or payload.get("mode") or "",
    }


def _load_archive_snapshots(limit: int) -> list[dict]:
    try:
        archive = json.loads(config.ARCHIVE_JSON.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - missing or corrupt archive is "no history"
        return []
    if not isinstance(archive, list):
        return []
    out = []
    for row in archive:
        if not isinstance(row, dict):
            continue
        out.append(_edition_snapshot(row))
        if len(out) >= limit:
            break
    return out


def _load_recent_editions(limit: int = RECENT_HEADLINE_LIMIT) -> list[dict]:
    """Newest-first published editions from disk (not the live website).

    Prefers ``config.EDITIONS_DIR`` sorted by generatedAt, then filename.
    Falls back to ``config.ARCHIVE_JSON`` only when the editions directory
    has nothing usable.
    """
    rows: list[tuple[str, str, dict]] = []
    editions_dir = config.EDITIONS_DIR
    if editions_dir.is_dir():
        for path in editions_dir.glob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(payload, dict):
                continue
            stamp = (payload.get("generatedAt") or "").strip() or path.stem
            rows.append((stamp, path.name, _edition_snapshot(payload)))
    if rows:
        rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return [snap for _, _, snap in rows[:limit]]
    return _load_archive_snapshots(limit)


def _first_copy_collision(
    narrative: dict, recent: list[dict] | None
) -> tuple[dict | None, list[str]]:
    """First published edition whose headline, dek, or theEdge was reused."""
    for edition in recent or []:
        matched = _matched_copy_fields(narrative, edition)
        if matched:
            return edition, matched
    return None, []


def _matched_copy_fields(narrative: dict, previous: dict | None) -> list[str]:
    """Fields whose normalized copy matches the most recent published edition.

    Empty strings do not match — a missing dek/theEdge is not a clone.
    """
    if not previous:
        return []
    matched = []
    for field in ("headline", "dek", "theEdge"):
        left = normalize_copy(narrative.get(field) or "")
        right = normalize_copy(previous.get(field) or "")
        if left and right and left == right:
            matched.append(field)
    return matched


def is_clone(candidate: dict | None, previous: dict | None) -> bool:
    """True if headline, dek, or theEdge matches the previous edition."""
    if not candidate:
        return False
    return bool(_matched_copy_fields(candidate, previous))


def _uniqueness_retry_instruction(previous: dict, matched: list[str]) -> str:
    bits = []
    if "headline" in matched:
        bits.append(f"yesterday's title was {previous.get('headline')}, write a new one")
    if "dek" in matched:
        bits.append(f"yesterday's dek was {previous.get('dek')}, write a new one")
    if "theEdge" in matched:
        bits.append(f"yesterday's theEdge was {previous.get('theEdge')}, write a new one")
    if not bits:
        bits.append("write a new headline, dek, and theEdge")
    preview = _consecutive_preview_note(previous)
    return (
        "UNIQUENESS RETRY: the previous published edition already used this copy. "
        + " ".join(bits)
        + " Headline, dek, and theEdge must all be new — do not reprint yesterday."
        + preview
    )


def _consecutive_preview_note(previous: dict | None) -> str:
    row = previous or {}
    mode = str(row.get("mode") or "").lower()
    edition = str(row.get("edition") or "").lower()
    if mode != "preview" and "preview" not in edition:
        return ""
    return (
        " This is a consecutive Preview day for the same game — unchanged "
        "facts are not a reason to reprint that dek or theEdge."
    )


def _uniqueness_avoidance_instruction(recent: list[dict] | None) -> str:
    """Exact prior dek/theEdge the writer must not reprint on a rewrite."""
    if not recent:
        return ""
    previous = recent[0]
    headline = (previous.get("headline") or "").strip()
    dek = (previous.get("dek") or "").strip()
    edge = (previous.get("theEdge") or "").strip()
    if not (headline or dek or edge):
        return ""
    bits = []
    if headline:
        bits.append(f"yesterday's title was {headline}")
    if dek:
        bits.append(f"yesterday's dek was {dek}")
    if edge:
        bits.append(f"yesterday's theEdge was {edge}")
    return (
        "UNIQUENESS: do not reprint the most recent published headline, dek, "
        "or theEdge. "
        + "; ".join(bits)
        + ". Headline, dek, and theEdge must all be new wording."
        + _consecutive_preview_note(previous)
    )


def _dek_only_retry_instruction(previous: dict, attempt: int) -> str:
    return (
        f"DEK-ONLY RETRY {attempt}/{DEK_CLONE_ATTEMPTS}: "
        f"yesterday's dek was {previous.get('dek')}. "
        'Reply with JSON {"dek": "..."} only. Write a new dek. '
        "Do not reprint yesterday. Leave headline and theEdge untouched."
    )


def _refresh_cloned_dek(
    narrative: dict,
    previous: dict | None,
    name: str,
    generator_label: str,
    ph: dict,
    budget: LlmCallBudget,
) -> tuple[dict, str]:
    """Replace a cloned dek only. Headline, theEdge, and body stay put.

    No offline "refusing yesterday's dek" substitute. If the provider is
    already offline or the run-wide LLM budget is exhausted, stop.
    """
    del ph
    if not previous:
        return narrative, generator_label
    payload = dict(narrative)
    for attempt in range(1, DEK_CLONE_ATTEMPTS + 1):
        if "dek" not in _matched_copy_fields(payload, previous):
            return payload, generator_label
        retry_name = name if generator_label != "offline" else "offline"
        if retry_name == "offline" or not budget.remaining:
            print(
                "  [writer] uniqueness: cloned dek; no LLM budget left "
                "for a dek-only retry"
            )
            break
        slug = previous.get("slug") or "the most recent edition"
        print(
            f"  [writer] uniqueness: cloned dek from {slug}; "
            f"regenerating dek {attempt}/{DEK_CLONE_ATTEMPTS} "
            f"(llm {budget.used + 1}/{budget.limit})"
        )
        if not budget.take():
            break
        raw = None
        try:
            raw, generator_label = providers.generate_via_llm(
                retry_name,
                prompts.SYSTEM_PROMPT,
                _dek_only_retry_instruction(previous, attempt),
            )
        except Exception as exc:  # noqa: BLE001 - same fail-closed as _draft_raw
            if name in ("grok", "xai"):
                raise providers.ProviderError(
                    f"Grok dek regeneration failed ({exc}); "
                    "refusing a substitute writer"
                ) from exc
            print(
                f"  [writer] dek retry provider failed ({exc}); "
                "not substituting an offline dek"
            )
            break
        new_dek = str((raw or {}).get("dek") or "").strip()
        if new_dek:
            payload["dek"] = new_dek
    return payload, generator_label


def _clone_error(
    previous: dict | None, matched: list[str], *, after: str
) -> DuplicateNarrativeError:
    slug = (previous or {}).get("slug") or ""
    where = f" from {slug}" if slug else " from the most recent edition"
    return DuplicateNarrativeError(
        f"Chiefs Narrative uniqueness failed after {after}: cloned "
        + ", ".join(matched)
        + where
        + ". Refusing to publish a clone."
    )


def _dedupe_dek_or_raise(
    narrative: dict,
    previous: dict | None,
    name: str,
    generator_label: str,
    ph: dict,
    budget: LlmCallBudget,
    *,
    after: str,
) -> tuple[dict, str]:
    """If only the dek is a clone, regenerate it. Fail if a clone remains."""
    matched = _matched_copy_fields(narrative, previous)
    if not matched:
        return narrative, generator_label
    if matched == ["dek"]:
        narrative, generator_label = _refresh_cloned_dek(
            narrative, previous, name, generator_label, ph, budget
        )
        matched = _matched_copy_fields(narrative, previous)
    if matched:
        raise _clone_error(previous, matched, after=after)
    return narrative, generator_label


def _rewrite_cloned_copy(
    narrative: dict,
    previous: dict | None,
    matched: list[str],
    name: str,
    generator_label: str,
    system: str,
    user: str,
    signals: dict,
    ph: dict,
    upcoming: list,
    meta: dict,
    slate_record,
    budget: LlmCallBudget,
) -> tuple[dict, str]:
    """One full uniqueness rewrite when a fact-check draft cloned more than dek."""
    retry_name = name if generator_label != "offline" else "offline"
    if retry_name == "offline" or not budget.remaining:
        raise _clone_error(previous, matched, after="fact-check retry")
    print(
        "  [writer] uniqueness: cloned "
        + ", ".join(matched)
        + " after fact-check; retrying once with avoidance guidance"
    )
    retry_user = user + "\n\n" + _uniqueness_retry_instruction(previous, matched)
    raw, generator_label = _draft_raw(
        retry_name, system, retry_user, signals, ph, upcoming, budget
    )
    meta["generatedAt"] = config.iso_now()
    meta["updatedAt"] = config.iso_now()
    meta["generator"] = generator_label
    narrative = _assemble_narrative(raw, ph, meta, signals, upcoming)
    if slate_record:
        narrative["record"] = slate_record
    _mint_unique_slug(narrative)
    return narrative, generator_label


def _draft_raw(
    name: str,
    system: str,
    user: str,
    signals: dict,
    ph: dict,
    upcoming: list,
    budget: LlmCallBudget | None = None,
) -> tuple[dict, str]:
    """Grok fails closed; other providers retain their existing offline fallback."""
    budget = budget or LlmCallBudget()
    raw = None
    generator_label = "offline"
    if name != "offline":
        if not budget.take():
            if name in ("grok", "xai"):
                raise providers.ProviderError(
                    f"Grok article generation skipped; "
                    f"LLM call budget ({budget.limit}) exhausted"
                )
            print(
                f"  [writer] LLM budget exhausted ({budget.limit}); "
                "using offline writer"
            )
        else:
            try:
                raw, generator_label = providers.generate_via_llm(name, system, user)
                print(f"  [writer] LLM reply parsed ({generator_label})")
            except Exception as exc:  # noqa: BLE001 - provider failures share one policy
                if name in ("grok", "xai"):
                    raise providers.ProviderError(
                        f"Grok article generation failed ({exc}); refusing a substitute writer"
                    ) from exc
                print(f"  [writer] provider '{name}' failed ({exc}); using offline writer")
                raw = None
    if raw is None:
        raw = offline.write(signals, ph, upcoming)
        generator_label = "offline"
    return raw, generator_label


def _assemble_narrative(
    raw: dict, ph: dict, meta: dict, signals: dict, upcoming: list
) -> dict:
    narrative = schema.normalize(raw, phase=ph, meta=meta)
    narrative["edition"] = phase_mod.format_edition(ph)
    narrative["slug"] = _edition_slug(narrative)
    _ensure_next_game(narrative, ph)
    _ensure_desk_sections(narrative, signals, ph, upcoming)
    _ensure_six_xsandos(narrative, signals, ph, upcoming)
    # Models are not given X data and must not invent status IDs. Keep an
    # embed only when oEmbed 200s for an allowlisted official account.
    x_embeds.strip_unverified_embeds(narrative)
    # Models are not given YouTube IDs and must not invent them. Attach
    # only oEmbed-verified, allowlisted, game-week press conferences.
    # Collected candidates that fail verification are omitted so one
    # unverifiable clip cannot abort the edition. Published embeds still
    # fail closed.
    press_conferences.attach_verified(narrative, signals, ph)
    # Same rule for locker-room X posts: never keep a writer-invented
    # status ID. Empty is the honest fallback when X cannot be fetched.
    locker_room.attach_verified(narrative, signals, ph)
    hero_media.attach(narrative)
    return narrative


def _render_diagrams(narrative: dict) -> None:
    """Render each X&O concept to an SVG and attach the file path + side.

    Diagrams live in a per-edition directory so archived editions keep their
    own boards instead of being overwritten by the next day's run.
    """
    config.ensure_dirs()
    edition = narrative.get("slug") or _edition_slug(narrative)
    out_dir = config.DIAGRAM_DIR / edition
    used = {}
    for i, xo in enumerate(narrative.get("xsandos", []), 1):
        concept = xo.get("concept", diagrams.DEFAULT_CONCEPT)
        base = f"xo-{concept}"
        slug = base if base not in used else f"{base}-{i}"
        used[base] = True
        info = diagrams.write_diagram(
            out_dir,
            slug,
            concept,
            labels=xo.get("labels"),
            title=xo.get("title"),
            blurb=xo.get("why") or None,
        )
        xo["diagram"] = f"images/narrative/{edition}/{slug}.svg"
        xo["side"] = info["side"]


def _write_archive(narrative: dict) -> None:
    """Append a compact snapshot of this edition to the rolling archive."""
    try:
        archive = json.loads(config.ARCHIVE_JSON.read_text(encoding="utf-8"))
        if not isinstance(archive, list):
            archive = []
    except Exception:  # noqa: BLE001
        archive = []

    phase = narrative.get("phase") if isinstance(narrative.get("phase"), dict) else {}
    snapshot = {
        "generatedAt": narrative.get("generatedAt") or "",
        "slug": narrative.get("slug") or "",
        "edition": narrative.get("edition") or "",
        "phase": phase.get("label") or "",
        "headline": (
            narrative.get("headline")
            or narrative.get("edition")
            or "The Chiefs Narrative"
        ),
        "dek": narrative.get("dek") or "",
        "theEdge": narrative.get("theEdge") or "",
        "mode": phase.get("mode") or "",
    }
    # Replace only this slug. A same-day Preview and Review are different
    # editions and must both stay in the archive. Unlimited growth is
    # intended for now; do not prune.
    slug = (snapshot.get("slug") or "").strip()
    if slug:
        archive = [a for a in archive if (a.get("slug") or "").strip() != slug]
    archive.insert(0, snapshot)
    archive = _keep_archive_rows(archive)
    config.ARCHIVE_JSON.write_text(
        json.dumps(archive, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _keep_archive_rows(archive: list) -> list:
    """Keep every archived edition. Unlimited growth is intended for now.

    Same-day Preview and Review both stay (#241). A 30-row slice deleted
    2026-09-07-1631 and 2026-09-06-1417. Do not prune.
    """
    return archive


def _write_schedule(schedule: list[dict]) -> None:
    collect.write_schedule(schedule)


def _write_wire(headlines: list[dict]) -> None:
    """Publish the collected news wire so the site can render today's headlines."""
    rows = []
    for item in headlines or []:
        title = (item.get("title") or "").strip()
        url = (item.get("url") or "").strip()
        if not title or not url:
            continue
        rows.append(
            {
                "title": title,
                "url": url,
                "publisher": (item.get("publisher") or "").strip(),
                "published": item.get("published"),
            }
        )
        if len(rows) >= 12:
            break
    payload = {"updatedAt": config.iso_now(), "headlines": rows}
    config.WIRE_JSON.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _salvage(
    payload,
    problems,
    check_last,
    check_recap,
    *,
    check_schedule=None,
    check_copy_gates=False,
    check_changed=None,
    score_budget_ledger=None,
    score_exhausted=None,
):
    corrected, logs = facts.apply_fact_corrections(
        payload,
        problems,
        recap=check_recap,
        last_game=check_last,
        schedule=check_schedule,
    )
    for line in logs:
        print(f"  [writer] corrected: {line}")
    leftover = facts.check_review(
        corrected,
        check_last,
        check_recap,
        schedule=check_schedule,
        copy_gates=check_copy_gates,
        changed=check_changed,
    )
    if not leftover:
        return corrected, leftover, [], logs
    budget_left: list[str] = []
    repaired = facts.repair_offending_copy(
        corrected,
        leftover,
        check_last,
        check_recap,
        check_schedule,
        leftover_sink=budget_left,
        exhausted=score_exhausted,
        budget_ledger=score_budget_ledger,
    )
    gone = facts.dropped_sentences(corrected, repaired)
    for sentence in gone:
        print(_dropped_sentence_log_line(sentence, leftover, corrected, gone))
    leftover = facts.check_review(
        repaired,
        check_last,
        check_recap,
        schedule=check_schedule,
        copy_gates=check_copy_gates,
        changed=check_changed,
    )
    leftover = merge_score_progression_budget_leftover(
        leftover, budget_left
    )
    return repaired, leftover, gone, logs


def _salvage_until_clean(
    payload,
    problems,
    check_last,
    check_recap,
    *,
    check_schedule=None,
    check_copy_gates=False,
    check_changed=None,
    before=None,
    extra_corrections=None,
    score_budget_ledger=None,
    score_exhausted=None,
):
    repaired, leftover, gone, logs = _salvage(
        payload,
        problems,
        check_last,
        check_recap,
        check_schedule=check_schedule,
        check_copy_gates=check_copy_gates,
        check_changed=check_changed,
        score_budget_ledger=score_budget_ledger,
        score_exhausted=score_exhausted,
    )
    gone_all = list(gone)
    logs_all = list(logs)
    # A snippet drop can expose a newly bound leftover (run 36741379345
    # gave Miami's 34:21 to KC) or an orphan opener (run 36751657899).
    passes = 0
    while leftover and passes < 6:
        if salvage_should_stop_for_score_progression_budget(leftover):
            break
        passes += 1
        repaired, leftover, gone, logs = _salvage(
            repaired,
            leftover,
            check_last,
            check_recap,
            check_schedule=check_schedule,
            check_copy_gates=check_copy_gates,
            check_changed=check_changed,
            score_budget_ledger=score_budget_ledger,
            score_exhausted=score_exhausted,
        )
        gone_all.extend(gone)
        logs_all.extend(logs)
        if not gone:
            break
    start = before if before is not None else payload
    orphans = facts.check_repair_orphans(
        repaired,
        gone_all,
        before=start,
        corrections=list(extra_corrections or []) + list(logs_all),
    )
    # J2/A9: blockers were computed and only printed. Route them into
    # leftoverIssues (hard). Pass leftover=[] so word-floor and orphan
    # rows are returned, not the leftover-wrap message.
    blockers = facts.repair_publish_blockers(
        [], repaired, orphans, before=start
    )
    leftover = list(leftover or [])
    for item in blockers:
        if item not in leftover:
            leftover.append(item)
    if leftover or blockers:
        print(
            "  [writer] unfixable leftover after salvage; "
            "holding automerge instead of failing the run"
        )
        for item in blockers:
            print(f"  [writer] repair blocker: {item}")
    return repaired, gone_all, leftover, logs_all


def _log_section_word_counts(narrative: dict | None, label: str) -> None:
    counts = facts.section_word_counts(narrative)
    print(
        f"  [writer] {label} section word counts: "
        f"{json.dumps(counts, sort_keys=True)}"
    )
    print(
        f"  [writer] {label} prose words={facts.edition_word_count(narrative)} "
        f"missing_desk={facts.missing_desk_sections(narrative)}"
    )


def _length_expansion_instruction(narrative: dict) -> str:
    missing = facts.missing_desk_sections(narrative)
    words = facts.edition_word_count(narrative)
    miss_txt = ", ".join(missing) if missing else "(none)"
    desk = ", ".join(facts.RETRY_DESK_SECTIONS)
    return (
        "LENGTH EXPANSION: rewrite the full JSON to 4,200–4,800 prose words "
        f"(currently {words}; publish floor {facts.PUBLISH_WORD_FLOOR}). "
        f"Required desk sections: {desk}. Missing or empty now: {miss_txt}. "
        "Fill every missing required desk section. Do not drop a section "
        "that is already present. Keep facts consistent with the ESPN box "
        "and KC ROSTER. On first mention use exact roster full names. "
        "Return ONLY the JSON object."
    )


def _expansion_lost_present_sections(original: dict, candidate: dict) -> list[str]:
    before = set(facts.missing_desk_sections(original))
    after = set(facts.missing_desk_sections(candidate))
    present = set(facts.REQUIRED_DESK_SECTIONS) - before
    return sorted(present & after)


def _review_issues(
    narrative: dict,
    last_game: dict | None,
    recap: dict | None,
    schedule,
    *,
    copy_gates: bool = False,
    changed: bool | None = None,
) -> list[str]:
    return facts.check_review(
        narrative,
        last_game,
        recap,
        schedule=schedule,
        copy_gates=copy_gates,
        changed=changed,
        roster=(recap or {}).get("kcRoster"),
    )


def _expansion_regressed(
    original: dict,
    candidate: dict,
    last_game: dict | None,
    recap: dict | None,
    schedule,
    headline_or_lede_touched: bool,
) -> str | None:
    """Return a reject reason, or None when the expansion is acceptable."""
    if facts.edition_word_count(candidate) <= facts.edition_word_count(original):
        return "word count did not strictly increase"
    missing_before = facts.missing_desk_sections(original)
    missing_after = facts.missing_desk_sections(candidate)
    if missing_before and len(missing_after) >= len(missing_before):
        return "missing desk sections were not reduced"
    lost = _expansion_lost_present_sections(original, candidate)
    if lost:
        return "lost desk sections: " + ", ".join(lost)
    orig_issues = _review_issues(
        original, last_game, recap, schedule, copy_gates=True
    )
    new_issues = _review_issues(
        candidate, last_game, recap, schedule, copy_gates=True
    )
    extra = [item for item in new_issues if item not in orig_issues]
    if extra:
        return "check_review regression: " + "; ".join(extra[:4])
    orig_gate = archive_replay_issues(original, schedule)
    new_gate = archive_replay_issues(candidate, schedule)
    extra_gate = [item for item in new_gate if item not in orig_gate]
    if extra_gate:
        return "published-edition gate regression: " + "; ".join(extra_gate[:4])
    if not headline_or_lede_touched:
        orig_lede = ((original.get("lastGameReview") or {}).get("lede") or "")
        new_lede = ((candidate.get("lastGameReview") or {}).get("lede") or "")
        if (candidate.get("headline") or "") != (original.get("headline") or "") or (
            new_lede != orig_lede
        ):
            return "headline or lede touched"
    return None


def _try_length_expansion(
    narrative: dict,
    *,
    name: str,
    generator_label: str,
    system: str,
    user: str,
    signals: dict,
    ph: dict,
    upcoming: list,
    meta: dict,
    slate_record: str | None,
    budget: LlmCallBudget,
    last_game: dict | None,
    recap: dict | None,
    schedule,
    headline_or_lede_touched: bool,
    recent: list | None = None,
) -> dict:
    """One expansion LLM call when under floor or missing desks.

    Counts against LLM_CALL_BUDGET. Budget exhaustion, parse/LLM failure,
    lower/equal words, lost sections, or gate regression keep the original.
    """
    if not facts.needs_length_expansion(narrative):
        return narrative
    retry_name = name if generator_label != "offline" else "offline"
    if retry_name == "offline" or not budget.remaining:
        print(
            "  [writer] length expansion skipped; "
            "LLM budget exhausted or offline writer"
        )
        return narrative
    print(
        "  [writer] length expansion: "
        f"words={facts.edition_word_count(narrative)} "
        f"missing={facts.missing_desk_sections(narrative)}"
    )
    retry_user = user + "\n\n" + _length_expansion_instruction(narrative)
    retry_user += "\n\nCURRENT JSON:\n" + json.dumps(narrative, ensure_ascii=False)
    try:
        raw, generator_label = _draft_raw(
            retry_name, system, retry_user, signals, ph, upcoming, budget
        )
        expanded = _assemble_narrative(raw, ph, meta, signals, upcoming)
    except Exception as exc:  # noqa: BLE001 - parse/LLM failure keeps original
        print(f"  [writer] length expansion rejected ({exc}); keeping original")
        return narrative
    if slate_record:
        expanded["record"] = slate_record
    _mint_unique_slug(expanded)
    if recent:
        _previous, matched = _first_copy_collision(expanded, recent)
        if matched:
            print(
                "  [writer] length expansion rejected (cloned "
                + ", ".join(matched)
                + "); keeping original"
            )
            return narrative
    reason = _expansion_regressed(
        narrative,
        expanded,
        last_game,
        recap,
        schedule,
        headline_or_lede_touched,
    )
    if reason:
        print(f"  [writer] length expansion rejected ({reason}); keeping original")
        return narrative
    _log_section_word_counts(expanded, "expansion")
    print(
        "  [writer] length expansion accepted: "
        f"{facts.edition_word_count(narrative)} -> "
        f"{facts.edition_word_count(expanded)} words"
    )
    return expanded


def build(provider_name: str | None = None, persist_schedule: bool = True) -> dict:
    print("Arrowhead Paesano — Chiefs Narrative engine")
    print("-" * 52)

    # 1. Collect live signals and persist the slate immediately so a later
    # writer failure still leaves dates, networks, and scores in the repo.
    signals = collect.collect_all()
    schedule = signals["schedule"]
    if persist_schedule:
        _write_schedule(schedule)

    if phase_mod.any_live(schedule):
        raise LiveGameSkip(
            "Chiefs game is live (in progress, past kickoff, or completed "
            "without scores); skipping new edition"
        )

    # 2. Determine phase + upcoming games.
    ph = phase_mod.detect(schedule)
    print(f"  [phase] {ph['label']} (type={ph['type']}, mode={ph['mode']})")
    if _should_advance_to_preview(ph):
        if _live_preview_covers_upcoming(ph):
            print(
                "  [phase] live next-week Preview wins the review window; "
                "advancing to Preview"
            )
        else:
            print(
                "  [phase] signed Review is from a prior CT day; advancing to Preview"
            )
        ph = phase_mod.detect(schedule, advance_from_review=True)
        print(f"  [phase] {ph['label']} (type={ph['type']}, mode={ph['mode']})")
    if _signed_review_already_published(ph):
        raise LiveGameSkip(
            "signed Review edition already published; skipping new edition"
        )
    upcoming = phase_mod.next_games(schedule, count=3)

    last = ph.get("lastGame") or {}
    if last.get("id"):
        print(f"  [collect] last-game recap for event {last['id']}…")
        signals["lastGameRecap"] = collect.fetch_game_recap(str(last["id"]))
        prior = collect.prior_completed_game(schedule, last)
        if prior and prior.get("id"):
            print(f"  [collect] prior-game recap for event {prior['id']}…")
            prior_recap = collect.fetch_game_recap(str(prior["id"]))
            if prior_recap:
                prior_recap["opponent"] = prior.get("opponent") or ""
                prior_recap.setdefault("oppAbbr", prior.get("opponentAbbr") or "")
                prior_recap["week"] = prior.get("week")
                prior_recap.setdefault("eventId", prior.get("id"))
                signals["lastGameRecap"]["prior"] = prior_recap
                signals["priorGameRecap"] = prior_recap
                older = collect.prior_completed_game(schedule, prior)
                if older and older.get("id"):
                    print(f"  [collect] older-game recap for event {older['id']}…")
                    older_recap = collect.fetch_game_recap(str(older["id"]))
                    if older_recap:
                        older_recap["opponent"] = older.get("opponent") or ""
                        older_recap.setdefault(
                            "oppAbbr", older.get("opponentAbbr") or ""
                        )
                        older_recap["week"] = older.get("week")
                        older_recap.setdefault("eventId", older.get("id"))
                        signals["lastGameRecap"]["older"] = older_recap

    recap = signals.get("lastGameRecap") or {}
    if not isinstance(recap, dict):
        recap = {}
        signals["lastGameRecap"] = recap
    roster = signals.get("roster") or []
    if roster and not recap.get("kcRoster"):
        recap = dict(recap)
        recap["kcRoster"] = roster
        signals["lastGameRecap"] = recap

    # 3. Markets/predictions for the next game.
    next_game = ph.get("nextGame") or (upcoming[0] if upcoming else None)
    signals["markets"] = odds.collect_markets(next_game)

    # 4. Choose a writer. Feed recent published titles so the model does not reprint them.
    name = provider_name or providers.resolve_provider()
    print(f"  [writer] provider = {name}")
    if name in ("grok", "xai"):
        print(f"  [writer] model = {providers.grok_model()}")

    recent = _load_recent_editions()
    system = prompts.SYSTEM_PROMPT
    user = prompts.build_user_prompt(
        signals, ph, upcoming, prior_editions=recent
    )

    budget = LlmCallBudget()
    raw, generator_label = _draft_raw(
        name, system, user, signals, ph, upcoming, budget
    )

    # 5. Normalize + uniqueness. A clone of the most recent edition retries once,
    # then hard-fails — never publish yesterday's headline/dek/theEdge again.
    slate_record = phase_mod.current_record(schedule, ph)
    if ph.get("type") in ("regular", "postseason") and not slate_record:
        raise FactCheckError(
            "Chiefs Narrative has no current-season record from the schedule; "
            "refusing last-season fallback."
        )
    meta = {
        "generatedAt": config.iso_now(),
        "updatedAt": config.iso_now(),
        "generator": generator_label,
        "record": slate_record,
        "markets": signals.get("markets", {}),
    }
    narrative = _assemble_narrative(raw, ph, meta, signals, upcoming)
    if slate_record:
        narrative["record"] = slate_record
    _mint_unique_slug(narrative)
    _log_section_word_counts(narrative, "draft")
    previous, matched = _first_copy_collision(narrative, recent)
    if matched == ["dek"]:
        narrative, generator_label = _dedupe_dek_or_raise(
            narrative,
            previous,
            name,
            generator_label,
            ph,
            budget,
            after="retry",
        )
    elif matched:
        print(
            "  [writer] uniqueness: cloned "
            + ", ".join(matched)
            + " from the most recent edition; retrying once"
        )
        retry_user = user + "\n\n" + _uniqueness_retry_instruction(previous, matched)
        # If the LLM already failed and we fell back offline, don't burn another
        # full provider timeout on the retry — the offline writer is date-aware.
        retry_name = name if generator_label != "offline" else "offline"
        if retry_name != "offline" and budget.remaining:
            raw, generator_label = _draft_raw(
                retry_name, system, retry_user, signals, ph, upcoming, budget
            )
            meta["generatedAt"] = config.iso_now()
            meta["updatedAt"] = config.iso_now()
            meta["generator"] = generator_label
            narrative = _assemble_narrative(raw, ph, meta, signals, upcoming)
            if slate_record:
                narrative["record"] = slate_record
            _mint_unique_slug(narrative)
        previous, _ = _first_copy_collision(narrative, recent)
        narrative, generator_label = _dedupe_dek_or_raise(
            narrative,
            previous,
            retry_name,
            generator_label,
            ph,
            budget,
            after="retry",
        )

    # 5b. ESPN fact-check on every generated section. Feed the exact
    # violations back for up to FACT_CHECK_RETRIES rewrites, then fail loud.
    recap = signals.get("lastGameRecap") or {}
    attempts: list[dict] = []

    def _remember(draft, problems) -> None:
        attempts.append(
            {
                "narrative": copy.deepcopy(draft),
                "violations": list(problems or []),
                "words": facts.edition_word_count(draft),
            }
        )

    def _best_attempt() -> dict | None:
        ranked = [
            row
            for row in attempts
            if not facts.missing_required_copy(row["narrative"])
        ]
        if not ranked:
            ranked = list(attempts)
        if not ranked:
            return None
        ranked.sort(
            key=lambda row: (len(row["violations"]), -row["words"])
        )
        return ranked[0]["narrative"]

    leftover_issues: list[str] = []
    corrections: list[str] = []
    hold_only_sentinels: list[dict] = []
    score_budget_ledger: dict[str, int] = {}
    score_exhausted: list[dict] = []
    headline_or_lede_touched = False
    uniqueness_rewrites = 0

    def _extend_leftover(items) -> None:
        for item in items or []:
            if item not in leftover_issues:
                leftover_issues.append(item)

    def _note_hold_only(code: str) -> None:
        sentinel = facts.hold_only_sentinel(code)
        if any(row.get("code") == code for row in hold_only_sentinels):
            return
        hold_only_sentinels.append(sentinel)

    known_before = copy.deepcopy(narrative)
    known_fixed, known_logs = known_errors.apply_known_errors(narrative, recap)
    if known_logs:
        narrative = known_fixed
        corrections.extend(known_logs)
        headline_or_lede_touched = headline_or_lede_touched or (
            facts.copy_touches_headline_or_lede(known_logs, known_before)
        )
        for line in known_logs:
            print(f"  [writer] corrected: {line}")

    violations = facts.check_review(
        narrative,
        last,
        recap,
        schedule=schedule,
        copy_gates=True,
        roster=recap.get("kcRoster") if isinstance(recap, dict) else None,
    )
    _remember(narrative, violations)
    attempt = 0
    while violations and attempt < FACT_CHECK_RETRIES:
        retry_name = name if generator_label != "offline" else "offline"
        if retry_name == "offline" or not budget.remaining:
            print(
                "  [writer] fact-check: LLM budget exhausted; "
                "stopping rewrites"
            )
            break
        attempt += 1
        print(
            "  [writer] fact-check: "
            + "; ".join(violations)
            + f"; retrying {attempt}/{FACT_CHECK_RETRIES}"
        )
        retry_user = user + "\n\n" + facts.retry_instruction(
            violations, recap, roster=recap.get("kcRoster")
        )
        avoidance = _uniqueness_avoidance_instruction(recent)
        if avoidance:
            retry_user += "\n\n" + avoidance
        raw, generator_label = _draft_raw(
            retry_name, system, retry_user, signals, ph, upcoming, budget
        )
        meta["generatedAt"] = config.iso_now()
        meta["updatedAt"] = config.iso_now()
        meta["generator"] = generator_label
        narrative = _assemble_narrative(raw, ph, meta, signals, upcoming)
        if slate_record:
            narrative["record"] = slate_record
        _mint_unique_slug(narrative)
        previous, matched = _first_copy_collision(narrative, recent)
        if matched == ["dek"]:
            narrative, generator_label = _dedupe_dek_or_raise(
                narrative,
                previous,
                retry_name,
                generator_label,
                ph,
                budget,
                after="fact-check retry",
            )
        elif matched:
            if uniqueness_rewrites >= FACT_CHECK_UNIQUENESS_RETRIES:
                raise _clone_error(previous, matched, after="fact-check retry")
            uniqueness_rewrites += 1
            narrative, generator_label = _rewrite_cloned_copy(
                narrative,
                previous,
                matched,
                name,
                generator_label,
                system,
                user,
                signals,
                ph,
                upcoming,
                meta,
                slate_record,
                budget,
            )
            previous, matched = _first_copy_collision(narrative, recent)
            narrative, generator_label = _dedupe_dek_or_raise(
                narrative,
                previous,
                retry_name,
                generator_label,
                ph,
                budget,
                after="fact-check retry",
            )
        known_before = copy.deepcopy(narrative)
        known_fixed, known_logs = known_errors.apply_known_errors(narrative, recap)
        if known_logs:
            narrative = known_fixed
            corrections.extend(known_logs)
            headline_or_lede_touched = headline_or_lede_touched or (
                facts.copy_touches_headline_or_lede(known_logs, known_before)
            )
            for line in known_logs:
                print(f"  [writer] corrected: {line}")
        violations = facts.check_review(
            narrative,
            last,
            recap,
            schedule=schedule,
            copy_gates=True,
            roster=recap.get("kcRoster"),
        )
        _log_section_word_counts(narrative, f"retry {attempt}/{FACT_CHECK_RETRIES}")
        _remember(narrative, violations)
    dropped: list[str] = []

    if violations:
        print(
            "  [writer] fact-check still failing after retries; "
            "correcting ESPN disagreements, then dropping what cannot be fixed"
        )
        before_salvage = copy.deepcopy(narrative)
        narrative, gone, leftover, logs = _salvage_until_clean(
            narrative,
            violations,
            last,
            recap,
            check_schedule=schedule,
            check_copy_gates=True,
            before=known_before,
            extra_corrections=list(corrections),
            score_budget_ledger=score_budget_ledger,
            score_exhausted=score_exhausted,
        )
        corrections.extend(logs)
        _extend_leftover(leftover)
        headline_or_lede_touched = headline_or_lede_touched or (
            facts.copy_touches_headline_or_lede(
                list(gone) + list(logs), before_salvage
            )
        )
        too_noisy = (
            len(gone) > facts.HOLD_REPAIR_DROPS
            or facts.missing_required_copy(narrative)
        )
        if too_noisy:
            salvaged_espn = facts.check_review(
                narrative, last, recap, schedule=schedule
            )
            best = None
            if not salvaged_espn:
                _note_hold_only(facts.HOLD_ONLY_SALVAGE_NOISY)
                print(
                    "  [writer] salvage noisy but ESPN-clean; keeping "
                    "corrections and drops"
                )
            else:
                best = _best_attempt()
            if salvaged_espn and best:
                print(
                    "  [writer] salvage too noisy; keeping the best complete "
                    "retry and holding automerge"
                )
                narrative = facts.restore_required_copy(
                    best,
                    narrative,
                    last_game=last,
                    recap=recap,
                    schedule=schedule,
                )
                restored_left = facts.check_review(
                    narrative, last, recap, schedule=schedule, copy_gates=True
                )
                if restored_left:
                    _extend_leftover(restored_left)
                else:
                    _note_hold_only(facts.HOLD_ONLY_SALVAGE_WOULD_DROP)
                gone = []
            elif salvaged_espn:
                offline_raw = offline.write(signals, ph, upcoming)
                fallback = _assemble_narrative(
                    offline_raw, ph, meta, signals, upcoming
                )
                narrative = facts.restore_required_copy(
                    narrative,
                    fallback,
                    best or {},
                    last_game=last,
                    recap=recap,
                    schedule=schedule,
                )
                _note_hold_only(facts.HOLD_ONLY_SALVAGE_EMPTIED)
        dropped.extend(gone)
        narrative = facts.restore_required_copy(
            narrative,
            *reversed([row["narrative"] for row in attempts]),
            last_game=last,
            recap=recap,
            schedule=schedule,
        )
        print("  [writer] fact-check: corrections and drops logged")

    # --check-edition uses the checkout fixture recap, not the live ESPN
    # payload. Run 37099023312 wrote a live-clean edition that the gate
    # still rejected. Correct or drop whatever that published-edition check
    # would flag so generate and the gate agree.
    gate_last = _last_game_from_edition(narrative)
    gate_recap = _recap_for_edition(narrative)
    # Same last/recap/schedule/changed as archive_replay_issues and
    # --check-edition, so kick-yardage and sibling ESPN checks salvage
    # here instead of surviving until the publish gate.
    gate_issues = facts.check_review(
        narrative, gate_last, gate_recap, schedule=schedule, changed=True
    )
    if gate_issues:
        print(
            "  [writer] published-edition gate still failing; "
            "correcting or dropping so generate matches --check-edition"
        )
        gate_before = copy.deepcopy(narrative)
        narrative, gone, leftover, logs = _salvage_until_clean(
            narrative,
            gate_issues,
            gate_last,
            gate_recap,
            check_schedule=schedule,
            check_changed=True,
            before=narrative,
            score_budget_ledger=score_budget_ledger,
            score_exhausted=score_exhausted,
        )
        corrections.extend(logs)
        _extend_leftover(leftover)
        headline_or_lede_touched = headline_or_lede_touched or (
            facts.copy_touches_headline_or_lede(
                list(gone) + list(logs), gate_before
            )
        )
        gate_noisy = (
            len(gone) > facts.HOLD_REPAIR_DROPS
            or facts.missing_required_copy(narrative)
        )
        if gate_noisy:
            if facts.check_review(
                narrative,
                gate_last,
                gate_recap,
                schedule=schedule,
                changed=True,
            ):
                narrative = copy.deepcopy(gate_before)
                if not leftover_issues:
                    _note_hold_only(facts.HOLD_ONLY_SALVAGE_WOULD_DROP)
                gone = []
            else:
                _note_hold_only(facts.HOLD_ONLY_SALVAGE_NOISY)
                print(
                    "  [writer] published-edition salvage noisy but "
                    "ESPN-clean; keeping corrections and drops"
                )
        dropped.extend(gone)
        narrative = facts.restore_required_copy(
            narrative,
            gate_before,
            *reversed([row["narrative"] for row in attempts]),
            last_game=gate_last,
            recap=gate_recap,
            schedule=schedule,
        )
        print("  [writer] published-edition gate: corrections and drops logged")

    if corrections or dropped:
        narrative["updatedAt"] = config.iso_now()
    else:
        narrative["updatedAt"] = narrative.get("generatedAt") or config.iso_now()

    leftover_issues = list(leftover_issues or [])
    if replay_fixture_missing(narrative):
        print(f"  [writer] {REPLAY_NOT_RUN}")
        if REPLAY_NOT_RUN not in leftover_issues:
            leftover_issues.append(REPLAY_NOT_RUN)
        emit_held([REPLAY_NOT_RUN])
    else:
        held, hard = split_replay_issues(archive_replay_issues(narrative, schedule))
        for item in held:
            if item not in leftover_issues:
                leftover_issues.append(item)
        other_held = [
            item for item in held if "fact-checker note leaked" not in item
        ]
        if other_held:
            emit_held(other_held)
        if hard:
            print(
                "  [writer] archive replay still failing; "
                "correcting or dropping so generate matches archive replay"
            )
            replay_last = _last_game_from_edition(narrative)
            replay_recap = _recap_for_edition(narrative)
            replay_before = copy.deepcopy(narrative)
            narrative, gone, leftover_replay, logs = _salvage_until_clean(
                narrative,
                hard,
                replay_last,
                replay_recap,
                check_schedule=schedule,
                check_changed=True,
                before=narrative,
                score_budget_ledger=score_budget_ledger,
                score_exhausted=score_exhausted,
            )
            corrections.extend(logs)
            dropped.extend(gone)
            _extend_leftover(leftover_replay)
            headline_or_lede_touched = headline_or_lede_touched or (
                facts.copy_touches_headline_or_lede(
                    list(gone) + list(logs), replay_before
                )
            )
            narrative = facts.restore_required_copy(
                narrative,
                *reversed([row["narrative"] for row in attempts]),
                last_game=replay_last,
                recap=replay_recap,
                schedule=schedule,
            )
            held, hard = split_replay_issues(
                archive_replay_issues(narrative, schedule)
            )
            for item in held:
                if item not in leftover_issues:
                    leftover_issues.append(item)
            other_held = [
                item for item in held if "fact-checker note leaked" not in item
            ]
            if other_held:
                emit_held(other_held)
            if hard:
                print(
                    "  [writer] unfixable leftover after salvage; "
                    "holding automerge instead of failing the run"
                )
                for item in hard:
                    if item not in leftover_issues:
                        leftover_issues.append(item)
                emit_held(hard)
    narrative, stripped_leaks = facts.strip_leaked_notes(narrative)
    if stripped_leaks:
        leftover_issues = [
            item
            for item in leftover_issues
            if "fact-checker note leaked" not in item
        ]
        leftover_issues.extend(
            facts.leaked_note_issues(narrative, changed=True)
        )
        narrative = facts.restore_required_copy(
            narrative,
            *reversed([row["narrative"] for row in attempts]),
            last_game=gate_last,
            recap=gate_recap,
            schedule=schedule,
        )
        leftover_issues.extend(
            [
                item
                for item in facts.leaked_note_issues(narrative, changed=True)
                if item not in leftover_issues
            ]
        )
        for sentence in stripped_leaks:
            print(f"  [writer] stripped leaked note: {sentence}")
    leak_notes = [
        item for item in leftover_issues if "fact-checker note leaked" in item
    ]
    if leak_notes:
        emit_held(leak_notes)

    # #318: unfixable hard leftovers must be listed, not []. A rewrite
    # that "succeeds" then restore_required_copy can re-expose a leftover
    # after leftover_issues was already snapshotted.
    if not replay_fixture_missing(narrative):
        _, hard = split_replay_issues(
            archive_replay_issues(narrative, schedule)
        )
        for item in hard:
            if item not in leftover_issues:
                leftover_issues.append(item)

    _log_section_word_counts(narrative, "pre-expansion")
    narrative = _try_length_expansion(
        narrative,
        name=name,
        generator_label=generator_label,
        system=system,
        user=user,
        signals=signals,
        ph=ph,
        upcoming=upcoming,
        meta=meta,
        slate_record=slate_record,
        budget=budget,
        last_game=last,
        recap=recap,
        schedule=schedule,
        headline_or_lede_touched=headline_or_lede_touched,
        recent=recent,
    )

    # 6. Render diagrams only after uniqueness and fact-check have passed.
    _render_diagrams(narrative)
    caption_issues = facts.check_diagram_captions(narrative)
    if caption_issues:
        raise FactCheckError(
            "Chiefs Narrative XO captions do not match why: "
            + "; ".join(caption_issues)
        )

    leftover_issues = leftover_issues_with_score_progression_budget(
        leftover_issues
    )
    # A8/N8: HOLD_REPAIR_DROPS is the aggregate ceiling across every salvage
    # stage, including archive-replay. Per-stage len(gone) checks stay.
    if facts.drop_ceiling_exceeded(dropped):
        _note_hold_only(facts.HOLD_ONLY_SALVAGE_NOISY)
    if not headline_or_lede_touched:
        headline_or_lede_touched = facts.copy_touches_headline_or_lede(
            list(dropped) + list(corrections), narrative
        )
    return {
        "narrative": narrative,
        "schedule": schedule,
        "news": signals.get("news") or [],
        "droppedSentences": dropped,
        "correctedSentences": corrections,
        "leftoverIssues": leftover_issues,
        "holdOnlySentinels": hold_only_sentinels,
        "headlineOrLedeTouched": headline_or_lede_touched,
        "wordShortfall": facts.word_shortfall_below_publish_floor(narrative),
    }


def _write_edition_payload(narrative: dict) -> None:
    payload = json.dumps(narrative, indent=2, ensure_ascii=False) + "\n"
    config.NARRATIVE_JSON.write_text(payload, encoding="utf-8")
    slug = narrative.get("slug")
    if slug:
        config.ensure_dirs()
        dest = config.EDITIONS_DIR / f"{slug}.json"
        dest.write_text(payload, encoding="utf-8")


def render_published_diagrams(*, stamp: bool = False) -> dict:
    """Re-render public/images/narrative/<slug>/xo-*.svg from narrative.json."""
    narrative = json.loads(config.NARRATIVE_JSON.read_text(encoding="utf-8"))
    _render_diagrams(narrative)
    if stamp:
        narrative["updatedAt"] = config.iso_now()
        _write_edition_payload(narrative)
    issues = facts.check_diagram_captions(narrative)
    if issues:
        raise FactCheckError("; ".join(issues))
    return narrative


def _last_game_from_edition(narrative: dict) -> dict:
    review = narrative.get("lastGameReview") or {}
    score = review.get("score") or ""
    match = re.search(r"(\d+)\s*[–-]\s*(\d+)", score)
    kc_score = int(match.group(1)) if match else None
    opp_score = int(match.group(2)) if match else None
    recap = _recap_for_edition(narrative)
    recap_pair = _recap_final_score(recap)
    # ESPN box wins when the edition header disagrees (Week 9 stamped
    # 24-28, Jets box 35-12). Missing recap keeps the stamped pair so
    # Chargers still hold as replay-not-run instead of a fake 1-0.
    if recap_pair:
        kc_score, opp_score = recap_pair
    return {
        "completed": bool(review.get("result") or score or recap_pair),
        "id": str(recap.get("eventId") or ""),
        "kcScore": kc_score,
        "oppScore": opp_score,
        "opponent": review.get("opponent") or "",
        "kickoff": review.get("label") or "",
        "date": (narrative.get("generatedAt") or "")[:10] + "T17:00:00Z",
    }


_RECAP_FIXTURES = (
    (("miami",), "espn_401872952_recap.json"),
    (("las vegas", "raiders"), "espn_401872976_recap.json"),
    (("seattle", "seahawks"), "espn_401873022_recap.json"),
    (("denver", "broncos"), "espn_401873033_recap.json"),
    (("denver", "broncos"), "espn_401872931_recap.json"),
    (("new york jets", "jets"), "espn_401873045_recap.json"),
    (("san francisco", "49ers", "niners"), "espn_401873153_recap.json"),
)
# Same chain archive_replay uses: last-game fixture + prior-game fixture.
_PRIOR_RECAP_FIXTURE = {
    "espn_401873045_recap.json": "espn_401873033_recap.json",
    "espn_401873033_recap.json": "espn_401873022_recap.json",
    "espn_401873022_recap.json": "espn_401873006_recap.json",
    "espn_401872976_recap.json": "espn_401872952_recap.json",
    "espn_401872952_recap.json": "espn_401872945_recap.json",
    "espn_401872931_recap.json": "espn_401873305_recap.json",
    "espn_401873153_recap.json": "espn_401873139_recap.json",
}
# Full names, not just abbr. A Seattle Preview that cites "Chargers" and
# "a 22-6 win" (ESPN 401873006) cannot bind from LAC/la on the frozen slate.
_FIXTURE_OPPONENT = {
    "espn_401873045_recap.json": ("New York Jets", "NYJ"),
    "espn_401873033_recap.json": ("Denver Broncos", "DEN"),
    "espn_401873022_recap.json": ("Seattle Seahawks", "SEA"),
    "espn_401873006_recap.json": ("Los Angeles Chargers", "LAC"),
    "espn_401873305_recap.json": ("Seattle Seahawks", "SEA"),
    "espn_401872952_recap.json": ("Miami Dolphins", "MIA"),
    "espn_401872945_recap.json": ("Indianapolis Colts", "IND"),
    "espn_401872976_recap.json": ("Las Vegas Raiders", "LV"),
    "espn_401872931_recap.json": ("Denver Broncos", "DEN"),
    "espn_401873153_recap.json": ("San Francisco 49ers", "SF"),
    "espn_401873139_recap.json": ("New England Patriots", "NE"),
}


def _attach_prior_recap(recap: dict, fixture_name: str, fixtures) -> dict:
    """Attach the prior-game ESPN box so Miami 88 / 25:39 still bind.

    Live generate fetches prior. --check-edition used to load only the
    last-game fixture, so salvage dropped a true Miami-road sentence.
    """
    prior_name = _PRIOR_RECAP_FIXTURE.get(fixture_name)
    if not prior_name or (recap or {}).get("prior"):
        return recap
    path = fixtures / prior_name
    if not path.is_file():
        return recap
    try:
        prior = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return recap
    if not isinstance(prior, dict) or not prior:
        return recap
    attached = dict(prior)
    opp_name, opp_abbr = _FIXTURE_OPPONENT.get(prior_name, ("", ""))
    if opp_name:
        attached["opponent"] = opp_name
    if opp_abbr:
        attached["oppAbbr"] = opp_abbr
    payload = dict(recap)
    payload["prior"] = attached
    return payload


def _load_live_narrative() -> dict | None:
    path = config.NARRATIVE_JSON
    if not path.is_file():
        return None
    try:
        live = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return live if isinstance(live, dict) else None


def _live_preview_covers_upcoming(ph: dict | None) -> bool:
    """True when the published edition is already a Preview for next week's game.

    After Preview 2156 lands, the three-day review window still returns
    Review for Tue/Wed. That live Preview must win, or generate remints
    last week's Review.
    """
    live = _load_live_narrative()
    if not live or facts.is_review_edition(live):
        return False
    live_phase = live.get("phase") if isinstance(live.get("phase"), dict) else {}
    if str(live_phase.get("mode") or "").strip().lower() != "preview":
        return False
    next_game = (ph or {}).get("nextGame") or {}
    live_week = live_phase.get("week")
    next_week = next_game.get("week")
    try:
        return int(live_week) == int(next_week)
    except (TypeError, ValueError):
        return False


def _should_advance_to_preview(
    ph: dict | None, now: datetime | None = None
) -> bool:
    """Look ahead instead of reminting Review.

    True when a signed Review is from a prior CT day, or when a next-week
    Preview is already live inside the three-day review window.
    """
    if _live_preview_covers_upcoming(ph):
        return True
    return bool(
        _signed_review_already_published(ph)
        and _published_review_is_prior_ct_day(now)
    )


def _published_review_is_prior_ct_day(now: datetime | None = None) -> bool:
    """True when the live edition's America/Chicago day is already over.

    A Sunday-night Review stamped 02:26 UTC Monday is still Sunday in
    Kansas City. The next CT calendar day should mint the upcoming Preview
    instead of skipping inside the three-day review window.
    """
    pub_day = _edition_calendar_day(_load_live_narrative())
    if not pub_day:
        return False
    stamp = now or config.now_utc()
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    today = stamp.astimezone(_CT).date().isoformat()
    return today > pub_day


def _signed_review_already_published(ph: dict | None) -> bool:
    """True when Karen already signed the live Review for this last game.

    Same-day regen may still overwrite an unsigned draft. A signed Review
    must stay byte-identical; reminting it is what turned run 37358660165
    red after Week 4 landed. The next CT day is not a remint: detect
    advances to Preview so generate can look at the upcoming game.
    """
    if str((ph or {}).get("mode") or "").strip().lower() != "review":
        return False
    live = _load_live_narrative()
    if not live or not facts.is_review_edition(live):
        return False
    if not review_gate.review_signed_off(live):
        return False
    live_opp = ((live.get("lastGameReview") or {}).get("opponent") or "").strip().lower()
    last_opp = (((ph or {}).get("lastGame") or {}).get("opponent") or "").strip().lower()
    if live_opp and last_opp and live_opp != last_opp:
        return False
    return True


def _edition_review_score(narrative: dict) -> tuple[int, int] | None:
    review = (narrative or {}).get("lastGameReview") or {}
    match = re.search(r"(\d+)\s*[–-]\s*(\d+)", str(review.get("score") or ""))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _recap_final_score(recap: dict | None) -> tuple[int, int] | None:
    plays = (recap or {}).get("scoringPlays") or []
    if not plays:
        return None
    last = plays[-1]
    try:
        return int(last["kcScore"]), int(last["oppScore"])
    except (KeyError, TypeError, ValueError):
        return None


def _recap_for_edition(narrative: dict) -> dict:
    """Load the truth recap from this checkout's tools/ fixtures.

    Edition QA overlays only data/ + public/images/narrative from a PR.
    Fixtures stay on main so a fork cannot swap the ESPN recap.
    Rematches (Denver 31-10 vs 24-28) pick the box that matches the
    edition score; otherwise the most recent listed fixture for that
    opponent.
    """
    review = narrative.get("lastGameReview") or {}
    opponent = (review.get("opponent") or "").lower()
    fixtures = config.REPO_ROOT / "tools" / "tests" / "fixtures"
    wanted = _edition_review_score(narrative)
    matches: list[tuple[str, dict]] = []
    for tokens, name in _RECAP_FIXTURES:
        if not any(token in opponent for token in tokens):
            continue
        path = fixtures / name
        if not path.is_file():
            continue
        recap = json.loads(path.read_text(encoding="utf-8"))
        matches.append((name, recap))
    if not matches:
        return {}
    if wanted:
        for name, recap in matches:
            if _recap_final_score(recap) == wanted:
                return _attach_prior_recap(recap, name, fixtures)
    name, recap = matches[0]
    return _attach_prior_recap(recap, name, fixtures)


def recap_is_usable(recap: dict | None) -> bool:
    payload = recap or {}
    return bool(
        payload.get("plays")
        or payload.get("scoringPlays")
        or payload.get("kc")
        or payload.get("leaders")
    )


def replay_fixture_missing(narrative: dict | None) -> bool:
    """True when a Review names an opponent we have no ESPN replay fixture for.

    Miami, Las Vegas, Seattle, Denver, Jets, and 49ers recaps are wired
    into ``_RECAP_FIXTURES``. A Chargers review must hold automerge
    instead of passing silently.
    """
    payload = narrative or {}
    review = payload.get("lastGameReview") or {}
    if not str(review.get("opponent") or "").strip():
        return False
    if not facts.is_review_edition(payload):
        return False
    return not recap_is_usable(_recap_for_edition(payload))


def archive_replay_issues(narrative: dict, schedule=None) -> list[str]:
    """Same ESPN checks ``test_karen_archive_replay`` runs on a new edition.

    Hold-only leftovers go to the hold list. Hard leftovers refuse publish.
    """
    last = _last_game_from_edition(narrative)
    recap = _recap_for_edition(narrative)
    if schedule is None:
        schedule = collect.load_cached_schedule()
    return facts.check_review(
        narrative, last, recap, schedule=schedule, changed=True
    )


def merge_score_progression_budget_leftover(
    leftover: list[str] | None,
    budget_left: list[str] | None,
) -> list[str]:
    """Carry budget exhaustion into leftoverIssues as one HARD row.

    The surviving claim stays in the field, so check_review still reports
    the original score-progression leftover. Replace that class with the
    single budget-exhausted leftover. Unrelated leftovers stay.
    """
    leftover = list(leftover or [])
    budget_left = list(budget_left or [])
    if not budget_left:
        return leftover
    kept = [
        item
        for item in leftover
        if "score progression" not in facts.leftover_item_text(item)
        and not facts.is_score_progression_budget_exhausted(item)
    ]
    for item in budget_left:
        if item not in kept:
            kept.append(item)
    return kept


def leftover_issues_with_score_progression_budget(
    leftover_issues: list[str] | None,
) -> list[str]:
    """Write leftoverIssues with exactly one HARD budget row when exhausted.

    Archive replay can re-append the original score-progression leftover
    after salvage. Collapse that class to the budget leftover.
    """
    leftover_issues = list(leftover_issues or [])
    budget = [
        item
        for item in leftover_issues
        if facts.is_score_progression_budget_exhausted(item)
    ]
    return merge_score_progression_budget_leftover(leftover_issues, budget)


def salvage_should_stop_for_score_progression_budget(
    leftover: list[str] | None,
) -> bool:
    """Fail closed: do not run another salvage pass on an exhausted field."""
    return any(
        facts.is_score_progression_budget_exhausted(item)
        for item in leftover or []
    )


def split_replay_issues(issues: list[str] | None) -> tuple[list[str], list[str]]:
    """Partition archive leftovers into hold-only vs real publish blockers."""
    held: list[str] = []
    hard: list[str] = []
    for item in issues or []:
        if known_errors.is_hold_only_issue(item):
            held.append(item)
        else:
            hard.append(item)
    return held, hard


def emit_held(items: list[str], *, stream=None) -> None:
    """Print a held line and, in Actions, a warning annotation."""
    if not items:
        return
    out = stream or sys.stdout
    print(f"  held: {'; '.join(items)}", file=out)
    if os.environ.get("GITHUB_ACTIONS"):
        for item in items:
            safe = item.replace("\r", " ").replace("\n", " ")
            print(f"::warning title=held edition::{safe}", file=out)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            try:
                with open(summary, "a", encoding="utf-8") as fh:
                    fh.write("\n### Held edition\n")
                    for item in items:
                        fh.write(f"- {item}\n")
            except OSError:
                pass


def check_published_edition() -> list[str]:
    """Fact-check data/narrative.json plus visible XO captions."""
    narrative = json.loads(config.NARRATIVE_JSON.read_text(encoding="utf-8"))
    last = _last_game_from_edition(narrative)
    recap = _recap_for_edition(narrative)
    schedule = collect.load_cached_schedule()
    slug = str(narrative.get("slug") or "").strip()
    paths = facts.changed_edition_paths()
    # Unknown git state (missing develop, failed diff) fail-closed: scan.
    if paths is None:
        changed = True
    else:
        posix = {item.replace("\\", "/") for item in paths}
        changed = "data/narrative.json" in posix or (
            bool(slug) and f"data/narrative_editions/{slug}.json" in posix
        )
    issues = facts.check_review(
        narrative, last, recap, schedule=schedule, changed=changed
    )
    issues.extend(facts.check_diagram_captions(narrative))
    issues.extend(press_conferences.check_embeds(narrative, schedule=schedule))
    issues.extend(locker_room.check_posts(narrative, schedule=schedule))
    issues.extend(hero_posts.validate_sidecar())
    return issues


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Generate the Chiefs Narrative edition.")
    parser.add_argument("--provider", help="force provider (grok|openai|anthropic|claude-cli|codex-cli|offline)")
    parser.add_argument("--dry-run", action="store_true", help="print JSON, do not write files")
    parser.add_argument(
        "--schedule-only",
        action="store_true",
        help="refresh data/schedule_2026.json from ESPN and exit (no narrative)",
    )
    parser.add_argument(
        "--diagrams-only",
        action="store_true",
        help="re-render XO SVGs from data/narrative.json and exit",
    )
    parser.add_argument(
        "--stamp-updated",
        action="store_true",
        help="with --diagrams-only, write updatedAt on the in-place edition",
    )
    parser.add_argument(
        "--check-edition",
        action="store_true",
        help="run check_review, the SVG/why gate, press-conference oEmbed, and locker-room X resolution on data/narrative.json",
    )
    parser.add_argument(
        "--gate-replay",
        action="store_true",
        help="fail on hard archive leftovers; print held and exit 0 for hold-only",
    )
    args = parser.parse_args(argv)

    if args.schedule_only:
        games = collect.refresh_schedule()
        print("-" * 52)
        print(f"  slate: {len(games)} games")
        return 0

    if args.diagrams_only:
        try:
            narrative = render_published_diagrams(stamp=args.stamp_updated)
        except FactCheckError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"  diagrams: {len(narrative.get('xsandos', []))}")
        return 0

    if args.gate_replay:
        narrative = json.loads(config.NARRATIVE_JSON.read_text(encoding="utf-8"))
        if replay_fixture_missing(narrative):
            print(f"  {REPLAY_NOT_RUN}")
            emit_held([REPLAY_NOT_RUN])
            return 0
        held, hard = split_replay_issues(archive_replay_issues(narrative))
        if hard:
            print(
                "ERROR: generated edition would fail archive replay:",
                file=sys.stderr,
            )
            for item in hard:
                print(f"  - {item}", file=sys.stderr)
            repair = {}
            if config.REPAIR_JSON.is_file():
                try:
                    loaded = json.loads(
                        config.REPAIR_JSON.read_text(encoding="utf-8")
                    )
                except (OSError, json.JSONDecodeError):
                    loaded = {}
                if isinstance(loaded, dict):
                    repair = loaded
            if repair.get("holdAutomerge"):
                emit_held(hard)
                print(
                    "  archive replay gate: held leftover; failing the run",
                    file=sys.stderr,
                )
            return HARD_REPLAY_RC
        if held:
            emit_held(held)
            return 0
        print("  archive replay gate: ok")
        return 0

    if args.check_edition:
        issues = check_published_edition()
        press_issues = [
            item
            for item in issues
            if str(item).startswith("press conference:")
            or str(item).startswith("locker room:")
        ]
        other = [item for item in issues if item not in press_issues]
        if press_issues:
            print("ERROR: published edition failed gates:", file=sys.stderr)
            for item in press_issues + other:
                print(f"  - {item}", file=sys.stderr)
            return 1
        if other:
            print("ERROR: published edition failed gates:", file=sys.stderr)
            for item in other:
                print(f"  - {item}", file=sys.stderr)
            leak_hold = [
                item
                for item in other
                if "fact-checker note leaked" in item
            ]
            if leak_hold:
                emit_held(leak_hold)
                print(
                    "  edition gates: held leak; failing the run",
                    file=sys.stderr,
                )
                return 1
            repair = {}
            if config.REPAIR_JSON.is_file():
                try:
                    loaded = json.loads(
                        config.REPAIR_JSON.read_text(encoding="utf-8")
                    )
                except (OSError, json.JSONDecodeError):
                    loaded = {}
                if isinstance(loaded, dict):
                    repair = loaded
            if repair.get("holdAutomerge"):
                print(
                    "  edition gates: held leftover; failing the run",
                    file=sys.stderr,
                )
            return 1
        print("  edition gates: ok")
        return 0

    try:
        result = build(args.provider, persist_schedule=not args.dry_run)
    except LiveGameSkip as exc:
        print(f"  [generate] {exc}")
        return 0
    except DuplicateNarrativeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except press_conferences.UnverifiedPressConferenceError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except FactCheckError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except providers.ProviderError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    narrative = result["narrative"]
    missing_headline = not bool(str(narrative.get("headline") or "").strip())
    if missing_headline:
        # Archive write still needs a string. Hold so the edition label
        # never automerges as the published headline.
        narrative["headline"] = (
            narrative.get("edition") or "The Chiefs Narrative"
        )

    if args.dry_run:
        print(json.dumps(narrative, indent=2, ensure_ascii=False))
        return 0

    config.ensure_dirs()
    drops = result.get("droppedSentences") or []
    leftover = result.get("leftoverIssues") or []
    corrections = result.get("correctedSentences") or []
    hold_only = result.get("holdOnlySentinels") or []
    headline_or_lede = bool(result.get("headlineOrLedeTouched"))
    word_shortfall = int(result.get("wordShortfall") or 0)
    config.REPAIR_JSON.write_text(
        json.dumps(
            {
                "droppedSentences": drops,
                "correctedSentences": corrections,
                "leftoverIssues": leftover,
                "holdOnlySentinels": hold_only,
                "headlineOrLedeTouched": headline_or_lede,
                "wordShortfall": word_shortfall,
                "holdAutomerge": facts.should_hold_automerge(
                    drops,
                    narrative,
                    leftover=leftover,
                    corrections=corrections,
                    schedule=result.get("schedule"),
                    missing_headline=missing_headline,
                    hold_only_sentinels=hold_only,
                    headline_or_lede_touched=headline_or_lede,
                ),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    _write_edition_payload(narrative)
    hero_posts.attach_sidecar(narrative)
    _write_archive(narrative)
    _write_schedule(result["schedule"])
    _write_wire(result.get("news") or [])

    print("-" * 52)
    for path in (config.NARRATIVE_JSON, config.ARCHIVE_JSON):
        try:
            shown = path.relative_to(config.REPO_ROOT)
        except ValueError:
            shown = path
        print(f"  wrote {shown}")
    print(f"  edition: {narrative['edition']} — {narrative['headline']}")
    print(f"  generator: {narrative['generator']}")
    print(f"  diagrams: {len(narrative.get('xsandos', []))}")
    return 0


def _drop_log_includes_reason() -> bool:
    """P-548-8: print the drop issue. Mutant G7 returns False."""
    return True


def _issue_for_dropped_sentence(sentence: str, issues: list[str] | None):
    text = (sentence or "").strip()
    if not text:
        return None
    for item in issues or []:
        if text in item:
            return item
        for snippet in facts.violation_snippets([item]):
            if snippet and snippet in text:
                return item
    return None


def _neighbor_drop_reason(
    sentence: str,
    gone: list[str],
    issues: list[str] | None,
    before,
):
    ordered = [
        sent.strip()
        for sent in facts._split_sentences(facts.edition_text(before))
        if sent.strip()
    ]
    key = (sentence or "").strip()
    idx = next((i for i, sent in enumerate(ordered) if sent == key), -1)
    candidates: list[str] = []
    if idx > 0:
        candidates.append(ordered[idx - 1])
    if 0 <= idx + 1 < len(ordered):
        candidates.append(ordered[idx + 1])
    if key in gone:
        gi = gone.index(key)
        if gi > 0:
            candidates.append(gone[gi - 1])
        if gi + 1 < len(gone):
            candidates.append(gone[gi + 1])
    for neigh in candidates:
        if neigh not in gone:
            continue
        hit = _issue_for_dropped_sentence(neigh, issues)
        if hit:
            return neigh, hit
    return None, None


def _dropped_sentence_log_line(sentence, issues, before, gone) -> str:
    if not _drop_log_includes_reason():
        return f"  [writer] dropped sentence: {sentence}"
    reason = _issue_for_dropped_sentence(sentence, issues)
    if reason:
        return f"  [writer] dropped sentence: {sentence} [{reason}]"
    _neigh, nreason = _neighbor_drop_reason(sentence, gone, issues, before)
    if nreason:
        return (
            f"  [writer] dropped sentence: {sentence} "
            f"[removed with neighbor: {nreason}]"
        )
    return f"  [writer] dropped sentence: {sentence}"


if __name__ == "__main__":
    sys.exit(main())
