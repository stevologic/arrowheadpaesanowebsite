"""Offline archive replay: each edition against its own cached ESPN box."""
from __future__ import annotations

import copy
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from tools.chiefs_narrative import facts
from tools.tests.frozen_slate import frozen_schedule

FIXTURES = Path(__file__).resolve().parent / "fixtures"
EDITIONS = Path("data") / "narrative_editions"

_EVENT_BY_OPP = {
    "tampa bay buccaneers": "401873296",
    "seattle seahawks": "401873305",
    "denver broncos": "401872931",
    "indianapolis colts": "401872945",
    "miami dolphins": "401872952",
    "las vegas raiders": "401872976",
    "new york jets": "401873045",
    "los angeles rams": "401873096",
    "san francisco 49ers": "401873153",
}
# Regular-season rematches that share an opponent with an earlier fixture.
_EXTRA_EVENTS_BY_OPP = {
    "seattle seahawks": ("401873022",),
    "denver broncos": ("401873033",),
}
_PRIOR = {
    "401873096": "401873082",
    "401873045": "401873033",
    "401873033": "401873022",
    "401873022": "401873006",
    "401872976": "401872952",
    "401872952": "401872945",
    "401872945": "401872931",
    "401872931": "401873305",
    "401873305": "401873296",
    "401873153": "401873139",
}
# Only the Chargers prior needs a full name. Abbr-only LAC/la does not
# match "Chargers" in a 22-6 sentence, and labeling every prior city
# rebinds older Indianapolis first-down copy onto the prior KC box.
_FIXTURE_OPPONENT = {
    "401873006": ("Los Angeles Chargers", "LAC"),
    "401873033": ("Denver Broncos", "DEN"),
    "401873045": ("New York Jets", "NYJ"),
    "401873082": ("Buffalo Bills", "BUF"),
    "401873139": ("New England Patriots", "NE"),
    "401873153": ("San Francisco 49ers", "SF"),
}
_SCORE = re.compile(r"(\d+)\s*[–-]\s*(\d+)")


def recap_path(event_id: str) -> Path:
    return FIXTURES / f"espn_{event_id}_recap.json"


def pinned_edition_names() -> set[str]:
    """Known-bad allowlist. Unpinned committed editions still get strict replay."""
    return set(
        json.loads((FIXTURES / "archive_replay_editions.json").read_text(encoding="utf-8"))
    )


def committed_edition_names() -> set[str]:
    """Edition files tracked by git. Uncommitted generate overlays are omitted."""
    root = Path(__file__).resolve().parents[2]
    try:
        raw = subprocess.check_output(
            ["git", "ls-files", "-z", "--", "data/narrative_editions"],
            cwd=root,
        )
    except (OSError, subprocess.CalledProcessError):
        return {path.name for path in EDITIONS.glob("*.json")}
    return {Path(item.decode()).name for item in raw.split(b"\0") if item}


def load_recap(event_id: str) -> dict:
    path = recap_path(event_id)
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _label_recap(payload: dict, event_id: str) -> dict:
    """Put the ESPN opponent name on a box so prior-game copy can bind.

    Frozen slate rows for later weeks still have null scores. Abbr-only
    labels (LAC → lac/la) do not match 'Chargers' in a 22-6 sentence.
    """
    attached = dict(payload)
    name, abbr = _FIXTURE_OPPONENT.get(str(event_id), ("", ""))
    if name:
        attached["opponent"] = name
    if abbr:
        attached["oppAbbr"] = abbr
    return attached


def _all_event_ids() -> set[str]:
    extra = {event for events in _EXTRA_EVENTS_BY_OPP.values() for event in events}
    return set(_EVENT_BY_OPP.values()) | set(_PRIOR) | set(_PRIOR.values()) | extra


def recaps_by_event() -> dict[str, dict]:
    out = {}
    for event_id in _all_event_ids():
        payload = load_recap(event_id)
        if not payload:
            continue
        prior_id = _PRIOR.get(event_id)
        if prior_id:
            prior = load_recap(prior_id)
            if prior:
                payload = dict(payload)
                payload["prior"] = _label_recap(prior, prior_id)
                payload["prior"].setdefault("oppAbbr", prior.get("oppAbbr"))
        out[event_id] = payload
    return out


def _edition_score(review: dict) -> tuple[int, int] | None:
    match = _SCORE.search(str((review or {}).get("score") or ""))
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


def _events_for_opponent(opp: str) -> list[str]:
    mapped = _EVENT_BY_OPP.get(opp)
    extra = list(_EXTRA_EVENTS_BY_OPP.get(opp) or ())
    out: list[str] = []
    for event_id in [*extra, mapped]:
        if event_id and event_id not in out:
            out.append(event_id)
    return out


def parse_instant(value) -> datetime | None:
    """Parse an ISO stamp to UTC. Z, offsets, and naive values are instants.

    String compare is not used: '2026-12-04T01:15:00Z' and
    '2026-12-04T01:15:00+00:00' sort differently as text.
    """
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def edition_as_of(edition: dict | None) -> datetime | None:
    """updatedAt, else generatedAt. Neither yields None (defined, not a crash)."""
    payload = edition or {}
    return parse_instant(payload.get("updatedAt")) or parse_instant(
        payload.get("generatedAt")
    )


_EDITION_PHASE_TO_SLATE = {
    "regular": "reg",
    "preseason": "pre",
    "training-camp": "pre",
    "offseason": "pre",
    "playoff": "post",
    "playoffs": "post",
    "postseason": "post",
}


def slate_season_for_edition(edition: dict | None) -> str | None:
    """Map edition phase.type to a slate seasonType. Unknown is None, not a wildcard."""
    phase = (edition or {}).get("phase") or {}
    raw = str(phase.get("type") or "").strip().lower()
    return _EDITION_PHASE_TO_SLATE.get(raw)


def _is_usable_completed(game: dict | None) -> bool:
    if not game or not isinstance(game, dict):
        return False
    if not game.get("completed") or game.get("inProgress"):
        return False
    return game.get("kcScore") is not None and game.get("oppScore") is not None


def _fallback_last_game(edition: dict, schedule: list, opp: str) -> dict | None:
    """Latest completed same-opponent row with kickoff strictly before edition time.

    Before is strict: kickoff == edition time is not eligible. Preseason rows
    stay reachable (Week 1 Previews after 401873305). Missing edition time
    returns None rather than crashing or picking a future row.
    """
    as_of = edition_as_of(edition)
    if as_of is None:
        return None
    picked = None
    picked_kickoff = None
    for game in schedule or []:
        if not isinstance(game, dict):
            continue
        if (game.get("opponent") or "").strip().lower() != opp:
            continue
        if not _is_usable_completed(game):
            continue
        kickoff = parse_instant(game.get("date"))
        if kickoff is None or not (kickoff < as_of):
            continue
        if picked_kickoff is None or kickoff > picked_kickoff:
            picked = game
            picked_kickoff = kickoff
    if picked is None:
        return None
    return dict(picked)


def last_game_for_edition(edition: dict, schedule: list) -> dict | None:
    review = edition.get("lastGameReview") or {}
    opp = (review.get("opponent") or "").strip().lower()
    if not opp:
        return None
    wanted = _edition_score(review)
    if wanted:
        for event_id in _events_for_opponent(opp):
            if _recap_final_score(load_recap(event_id)) != wanted:
                continue
            for game in schedule or []:
                if str(game.get("id")) == event_id:
                    row = dict(game)
                    row["completed"] = True
                    row["kcScore"] = wanted[0]
                    row["oppScore"] = wanted[1]
                    return row
            return {
                "id": event_id,
                "completed": True,
                "opponent": review.get("opponent"),
                "kcScore": wanted[0],
                "oppScore": wanted[1],
            }
    event_id = _EVENT_BY_OPP.get(opp)
    for game in schedule or []:
        if str(game.get("id")) == event_id and _is_usable_completed(game):
            return dict(game)
    fallback = _fallback_last_game(edition, schedule, opp)
    if fallback:
        return fallback
    if event_id:
        return {
            "id": event_id,
            "completed": True,
            "opponent": review.get("opponent"),
            "kcScore": 1,
            "oppScore": 0,
        }
    return None


def _live_slug() -> str:
    live = Path("data") / "narrative.json"
    if not live.is_file():
        return ""
    try:
        payload = json.loads(live.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if isinstance(payload, dict):
        return str(payload.get("slug") or "").strip()
    return ""


def edition_was_changed(
    name: str,
    edition: dict,
    *,
    changed_paths: set[str] | None = None,
    live_slug: str | None = None,
) -> bool | None:
    """True when this archive file or the live twin changed in this PR/commit."""
    return facts.edition_content_changed(
        name,
        edition,
        changed_paths=changed_paths,
        live_slug=live_slug if live_slug is not None else _live_slug(),
    )


def replay_edition(
    edition: dict,
    schedule: list,
    recaps: dict,
    *,
    changed: bool | None = None,
    name: str | None = None,
    changed_paths: set[str] | None = None,
    live_slug: str | None = None,
) -> list[str]:
    last = last_game_for_edition(edition, schedule)
    recap = recaps.get(str((last or {}).get("id") or "")) if last else None
    recap = recap or {}
    if changed is None and name:
        changed = edition_was_changed(
            name,
            edition,
            changed_paths=changed_paths,
            live_slug=live_slug,
        )
    return facts.check_review(
        edition, last, recap, schedule=schedule, changed=changed
    )


def replay_all_editions() -> list[tuple[str, list[str]]]:
    schedule = frozen_schedule()
    recaps = recaps_by_event()
    committed = committed_edition_names()
    changed_paths = facts.changed_edition_paths()
    live_slug = _live_slug()
    rows = []
    for path in sorted(EDITIONS.glob("*.json")):
        if path.name not in committed:
            continue
        edition = json.loads(path.read_text(encoding="utf-8"))
        rows.append(
            (
                path.name,
                replay_edition(
                    edition,
                    schedule,
                    recaps,
                    name=path.name,
                    changed_paths=changed_paths,
                    live_slug=live_slug,
                ),
            )
        )
    return rows


def salvage_edition(
    edition: dict,
    schedule: list,
    recaps: dict,
    *,
    changed: bool | None = None,
    name: str | None = None,
    changed_paths: set[str] | None = None,
    live_slug: str | None = None,
) -> dict:
    last = last_game_for_edition(edition, schedule)
    recap = recaps.get(str((last or {}).get("id") or "")) if last else None
    recap = recap or {}
    if changed is None and name:
        changed = edition_was_changed(
            name,
            edition,
            changed_paths=changed_paths,
            live_slug=live_slug,
        )
    issues = facts.check_review(
        edition, last, recap, schedule=schedule, changed=changed
    )
    fixed, logs = facts.apply_fact_corrections(
        copy.deepcopy(edition), issues, recap, last, schedule
    )
    leftover = facts.check_review(
        fixed, last, recap, schedule=schedule, changed=changed
    )
    repaired = (
        facts.repair_offending_copy(fixed, leftover, last, recap)
        if leftover
        else fixed
    )
    before = facts.edition_text(edition)
    after = facts.edition_text(repaired)
    return {
        "issues": issues,
        "logs": logs,
        "leftover": leftover,
        "drops": facts.dropped_sentences(edition, repaired),
        "changed": [log for log in logs if " → " in log],
        "before": before,
        "after": after,
        "before_sents": facts._split_sentences(before),
        "after_sents": facts._split_sentences(after),
    }


def salvage_all_editions() -> list[tuple[str, dict]]:
    schedule = frozen_schedule()
    recaps = recaps_by_event()
    committed = committed_edition_names()
    changed_paths = facts.changed_edition_paths()
    live_slug = _live_slug()
    rows = []
    for path in sorted(EDITIONS.glob("*.json")):
        if path.name not in committed:
            continue
        edition = json.loads(path.read_text(encoding="utf-8"))
        rows.append(
            (
                path.name,
                salvage_edition(
                    edition,
                    schedule,
                    recaps,
                    name=path.name,
                    changed_paths=changed_paths,
                    live_slug=live_slug,
                ),
            )
        )
    return rows


def salvage_edition_file(name: str, *, changed: bool | None = None) -> dict:
    """Replay one on-disk edition, including unpinned published Reviews."""
    schedule = frozen_schedule()
    recaps = recaps_by_event()
    edition = json.loads((EDITIONS / name).read_text(encoding="utf-8"))
    return salvage_edition(
        edition, schedule, recaps, changed=changed, name=name
    )


def quoted_snippets(issues: list[str]) -> list[str]:
    out = []
    for item in issues or []:
        hit = facts._quoted_violation(item)
        if hit:
            out.append(hit)
    return out
