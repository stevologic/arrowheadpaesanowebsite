"""Karen reference extractor for PR 2 (SPEC-2 v2), WHOLE-FIELD scope.
Independent re-implementation (not imported from facts.py). Semantics:
  primary(value): None -> ""; str -> strip; dict -> str(value.get("lede") or "").strip(); else str(value).strip()
  phase_mode: phase dict -> str(mode or "").strip().lower(); str -> strip().lower(); else ""
  render order: preview -> dek, theEdge, currentState, gamePlan, lastGameReview, storyline
                otherwise -> dek, theEdge, lastGameReview, currentState, gamePlan, storyline
  render_lede_whole = first non-empty primary(...) in render order (NO paragraph split)
  lgr_lede_whole    = primary(lastGameReview) (NO paragraph split)
  headline          = headline if it is a str else ("" if missing/None else HOLD: non-string)
"""
from __future__ import annotations


class NonStringHeadline(Exception):
    pass


def primary(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("lede") or "").strip()
    return str(value).strip()


def phase_mode(narrative) -> str:
    phase = (narrative or {}).get("phase")
    if isinstance(phase, dict):
        return str(phase.get("mode") or "").strip().lower()
    if isinstance(phase, str):
        return phase.strip().lower()
    return ""


def ordered_fields(narrative):
    p = narrative or {}
    dek = primary(p.get("dek"))
    edge = primary(p.get("theEdge"))
    review = primary(p.get("lastGameReview"))
    state = primary(p.get("currentState"))
    plan = primary(p.get("gamePlan"))
    story = primary(p.get("storyline"))
    if phase_mode(p) == "preview":
        return [("dek", dek), ("theEdge", edge), ("currentState", state), ("gamePlan", plan),
                ("lastGameReview", review), ("storyline", story)]
    return [("dek", dek), ("theEdge", edge), ("lastGameReview", review), ("currentState", state),
            ("gamePlan", plan), ("storyline", story)]


def extract(narrative) -> tuple[str, str, str, str | None]:
    """Return (headline, render_lede_whole, lgr_lede_whole, which_render_field)."""
    p = narrative or {}
    h = p.get("headline")
    if h is None:
        hs = ""
    elif isinstance(h, str):
        hs = h
    else:
        raise NonStringHeadline(type(h).__name__)
    which, rl = None, ""
    for name, text in ordered_fields(p):
        if text:
            which, rl = name, text
            break
    return hs, rl, primary(p.get("lastGameReview")), which
