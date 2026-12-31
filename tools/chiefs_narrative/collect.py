"""Collect live Chiefs signals: 2026 schedule + public news wires.

Only the Python standard library plus ``requests`` is required. RSS/Atom is
parsed with ``xml.etree`` so there is no ``feedparser`` dependency to install in
CI. Every network call fails soft: if a feed is down we simply skip it and keep
going, because the pipeline must never hard-fail the daily automation.
"""
from __future__ import annotations

import copy
import html
import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import requests

from . import config, locker_room, press_conferences


def _get(url: str) -> str | None:
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": config.USER_AGENT, "Accept": "*/*"},
            timeout=config.HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.text
    except Exception as exc:  # noqa: BLE001 - fail soft on any network error
        print(f"  [collect] warning: could not fetch {url}: {exc}")
        return None


def _get_json(url: str):
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"},
            timeout=config.HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:  # noqa: BLE001
        print(f"  [collect] warning: could not fetch JSON {url}: {exc}")
        return None


# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------
# ESPN seasonType ids: 1 = preseason, 2 = regular, 3 = postseason.
_SEASON_TYPES = (1, 2, 3)


def normalize_iso(raw: str) -> str:
    """ESPN sends ``2026-08-15T20:00Z``; Hugo's time.AsTime needs seconds."""
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:  # noqa: BLE001
        return raw


def kickoff_label(iso: str) -> str:
    """Human kickoff in US Central, e.g. 'Sat, Aug 15 · 3:00 PM CT'."""
    if not iso:
        return ""
    try:
        local = _central(iso)
        hour = local.strftime("%I").lstrip("0") or "12"
        return f"{local.strftime('%a, %b')} {local.day} · {hour}:{local.strftime('%M %p')} CT"
    except Exception:  # noqa: BLE001
        return ""


def _central(iso: str) -> datetime:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo("America/Chicago"))


def local_date_label(iso: str) -> str:
    """Calendar date in US Central, e.g. 'Mon Sep 14'."""
    if not iso:
        return ""
    try:
        local = _central(iso)
        return f"{local.strftime('%a')} {local.strftime('%b')} {local.day}"
    except Exception:  # noqa: BLE001
        return ""


def kickoff_prompt(iso: str) -> str:
    """Prompt-facing kickoff in CT, e.g. 'Sun Oct 4, 3:25 PM CT'."""
    if not iso:
        return ""
    try:
        local = _central(iso)
        hour = local.strftime("%I").lstrip("0") or "12"
        return f"{local.strftime('%a %b')} {local.day}, {hour}:{local.strftime('%M %p')} CT"
    except Exception:  # noqa: BLE001
        return ""


def kickoff_part_of_day(iso: str) -> str:
    """morning / midday / afternoon / evening / night from the CT kickoff hour."""
    if not iso:
        return ""
    try:
        hour = _central(iso).hour
    except Exception:  # noqa: BLE001
        return ""
    if hour < 11:
        return "morning"
    if hour < 14:
        return "midday"
    if hour < 17:
        return "afternoon"
    if hour < 19:
        return "evening"
    return "night"


def load_cached_schedule() -> list[dict]:
    """Last good slate written to data/schedule_2026.json."""
    try:
        data = json.loads(config.SCHEDULE_JSON.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(data, list):
        return []
    return [enrich_game(g) for g in data if isinstance(g, dict)]


def enrich_game(game: dict) -> dict:
    """Fill derived display fields on a normalized game dict."""
    if not isinstance(game, dict):
        return {}
    out = dict(game)
    if out.get("date"):
        out["date"] = normalize_iso(out["date"])
        if not out.get("kickoff"):
            label = kickoff_label(out["date"])
            if label:
                out["kickoff"] = label
    out.setdefault("inProgress", False)
    return out


def _to_int(value):
    """Parse an ESPN score. Never invent: missing/unreadable values stay None.

    The web API sends ``{"value": 12.0, "displayValue": "12"}``; older payloads
    send a bare string or int. A dict we cannot read is not a 0.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, dict):
        if value.get("value") is not None and value.get("value") != "":
            return _to_int(value.get("value"))
        return _to_int(value.get("displayValue"))
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def _to_float(value):
    """Parse an ESPN count, keeping halves. Missing/unreadable values stay None."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, dict):
        if value.get("value") is not None and value.get("value") != "":
            return _to_float(value.get("value"))
        return _to_float(value.get("displayValue"))
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _broadcast_name(comp: dict) -> str:
    broadcasts = comp.get("broadcasts") or []
    if not broadcasts:
        # Some web-API payloads put the call on geoBroadcasts / media.
        geos = comp.get("geoBroadcasts") or []
        if geos:
            media = geos[0].get("media") or {}
            return media.get("shortName") or media.get("name") or ""
        return ""
    media = broadcasts[0]
    tv = ""
    if isinstance(media, dict):
        inner = media.get("media") if isinstance(media.get("media"), dict) else {}
        tv = inner.get("shortName") or media.get("shortName") or ""
        if not tv and media.get("names"):
            tv = ", ".join(media["names"])
    return tv


def parse_event(event: dict) -> dict | None:
    """Normalize one ESPN event into the slate shape the site and phase use."""
    try:
        comp = event["competitions"][0]
        competitors = comp["competitors"]
        home = next(c for c in competitors if c["homeAway"] == "home")
        away = next(c for c in competitors if c["homeAway"] == "away")
        kc_is_home = home["team"].get("abbreviation") == "KC"
        kc = home if kc_is_home else away
        opp = away if kc_is_home else home
        status = (comp.get("status") or {}).get("type") or {}
        date = event.get("date") or comp.get("date")
        state = (status.get("state") or "").lower()
        game = {
            "id": event.get("id"),
            "week": (event.get("week") or {}).get("number"),
            "seasonType": (event.get("seasonType") or {}).get("abbreviation", "reg"),
            "date": date,
            "opponent": opp["team"].get("displayName"),
            "opponentAbbr": opp["team"].get("abbreviation"),
            "opponentShort": opp["team"].get("shortDisplayName")
            or opp["team"].get("name"),
            "homeAway": "home" if kc_is_home else "away",
            "venue": (comp.get("venue") or {}).get("fullName", ""),
            "tv": _broadcast_name(comp),
            "completed": bool(status.get("completed")),
            "inProgress": state == "in" and not status.get("completed"),
            "kcScore": _to_int(kc.get("score")),
            "oppScore": _to_int(opp.get("score")),
        }
        return enrich_game(game)
    except Exception as exc:  # noqa: BLE001 - skip malformed events
        print(f"  [collect] warning: skipped a schedule event: {exc}")
        return None


def fetch_schedule(season: int = None) -> list[dict]:
    """Return a normalized list of the Chiefs' games for the season.

    Pulls preseason, regular season, and postseason from ESPN's web API and
    merges them. Each game: {week, seasonType, date (ISO), kickoff, opponent,
    opponentAbbr, homeAway, venue, tv, completed, kcScore, oppScore}.
    """
    season = season or config.TEAM["season"]
    team_id = config.TEAM["espn_id"]
    games: list[dict] = []
    seen: set[str] = set()
    for stype in _SEASON_TYPES:
        url = config.ESPN_SCHEDULE.format(
            espn_id=team_id, season=season, stype=stype
        )
        data = _get_json(url)
        if not data:
            continue
        for event in data.get("events") or []:
            game = parse_event(event)
            if not game:
                continue
            key = str(game.get("id") or game.get("date") or "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            games.append(game)

    games.sort(key=lambda g: g.get("date") or "")
    return games


def merge_cached_scores(live: list[dict], cached: list[dict]) -> list[dict]:
    """Keep a previously published final if ESPN omits the score this fetch.

    Copies scores only. Never invents kickoffs, networks, or results.
    """
    prev = {str(g.get("id")): g for g in cached if g.get("id")}
    merged: list[dict] = []
    for game in live:
        out = dict(game)
        old = prev.get(str(out.get("id") or ""))
        if old and out.get("kcScore") is None and old.get("kcScore") is not None:
            out["kcScore"] = old["kcScore"]
            if out.get("oppScore") is None:
                out["oppScore"] = old.get("oppScore")
        merged.append(out)
    return merged


def resolve_schedule(season: int = None) -> list[dict]:
    """Live ESPN slate, or the last checked-in slate if ESPN is down."""
    cached = load_cached_schedule()
    live = fetch_schedule(season)
    if live:
        return merge_cached_scores(live, cached)
    if cached:
        print(f"  [collect] live schedule empty; using cached {len(cached)} games")
        return cached
    print("  [collect] warning: no live or cached schedule")
    return []


def write_schedule(games: list[dict]) -> bool:
    """Persist the slate the site reads. Refuse to overwrite with an empty list."""
    if not games:
        return False
    config.ensure_dirs()
    try:
        existing = json.loads(config.SCHEDULE_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        existing = None
    if existing == games:
        # Preserve exact bytes (including line endings/key order). A fetch of
        # the same slate must not mint another schedule PR or deploy.
        return True
    config.SCHEDULE_JSON.write_text(
        json.dumps(games, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return True


def refresh_schedule(season: int = None) -> list[dict]:
    """Fetch (or fall back) and write ``data/schedule_2026.json``."""
    games = resolve_schedule(season)
    if write_schedule(games):
        print(f"  [collect] wrote {len(games)} games to {config.SCHEDULE_JSON.name}")
    else:
        print("  [collect] warning: no slate to write; left last good file in place")
    return games


# ---------------------------------------------------------------------------
# News wires (RSS / Atom)
# ---------------------------------------------------------------------------
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_CHIEFS_HINT = re.compile(
    r"chiefs|mahomes|kansas city|reid|kelce|spagnuolo|bieniemy|arrowhead|worthy|"
    r"pacheco|rice|kingdom|chris jones|karlaftis|smith|butker",
    re.IGNORECASE,
)


def _clean(text: str, limit: int = 320) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = _TAG_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _parse_date(raw: str | None):
    if not raw:
        return None
    raw = raw.strip()
    for parser in (_parse_rfc822, _parse_iso):
        dt = parser(raw)
        if dt:
            return dt
    return None


def _parse_rfc822(raw: str):
    try:
        dt = parsedate_to_datetime(raw)
        if dt and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:  # noqa: BLE001
        return None


def _parse_iso(raw: str):
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:  # noqa: BLE001
        return None


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_feed(xml_text: str, publisher: str) -> list[dict]:
    items: list[dict] = []
    try:
        root = ET.fromstring(xml_text)
    except Exception as exc:  # noqa: BLE001
        print(f"  [collect] warning: could not parse feed for {publisher}: {exc}")
        return items

    # Works for both RSS (<item>) and Atom (<entry>).
    nodes = [n for n in root.iter() if _strip_ns(n.tag) in ("item", "entry")]
    for node in nodes:
        fields: dict[str, str] = {}
        link = ""
        for child in node:
            name = _strip_ns(child.tag)
            if name == "link":
                # Atom links carry the URL in an attribute.
                href = child.get("href")
                link = href or (child.text or "").strip() or link
            elif name in ("title", "description", "summary", "content", "pubDate", "published", "updated"):
                fields.setdefault(name, (child.text or "").strip())
        title = _clean(fields.get("title", ""), 200)
        if not title:
            continue
        summary = _clean(
            fields.get("description") or fields.get("summary") or fields.get("content", ""),
            320,
        )
        published = (
            fields.get("pubDate")
            or fields.get("published")
            or fields.get("updated")
        )
        dt = _parse_date(published)
        items.append(
            {
                "title": title,
                "summary": summary,
                "url": link,
                "publisher": publisher,
                "published": dt.isoformat() if dt else None,
                "_sort": dt.timestamp() if dt else 0.0,
            }
        )
    return items


def fetch_news(max_per_feed: int = 8, max_total: int = 24) -> list[dict]:
    """Fetch and Chiefs-filter recent headlines across all configured feeds."""
    collected: list[dict] = []
    for feed in config.NEWS_FEEDS:
        xml_text = _get(feed["url"])
        if not xml_text:
            continue
        items = _parse_feed(xml_text, feed["publisher"])
        # For general NFL feeds keep only Chiefs-relevant items; team feeds pass through.
        team_feed = feed["publisher"] in ("Chiefs.com", "Arrowhead Pride", "Arrowhead Addict")
        kept = []
        for it in items:
            blob = f"{it['title']} {it['summary']}"
            if team_feed or _CHIEFS_HINT.search(blob):
                kept.append(it)
            if len(kept) >= max_per_feed:
                break
        collected.extend(kept)

    # De-duplicate by title, newest first.
    seen: set[str] = set()
    unique: list[dict] = []
    for it in sorted(collected, key=lambda x: x["_sort"], reverse=True):
        key = it["title"].lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append({k: v for k, v in it.items() if k != "_sort"})
        if len(unique) >= max_total:
            break
    return unique


# ---------------------------------------------------------------------------
# Last-game recap (ESPN summary — fail soft)
# ---------------------------------------------------------------------------
_RECAP_STAT_NAMES = (
    "totalYards",
    "netPassingYards",
    "rushingYards",
    "rushingAttempts",
    "rushingTouchdowns",
    "turnovers",
    "firstDowns",
    "thirdDownEff",
    "possessionTime",
    "sacks",
    "totalDrives",
)


def _box_stats(team_block: dict) -> dict:
    stats = {}
    for row in team_block.get("statistics") or []:
        if not isinstance(row, dict):
            continue
        name = row.get("name") or ""
        if name in _RECAP_STAT_NAMES:
            stats[name] = str(row.get("displayValue") or row.get("value") or "").strip()
    return stats


_YARDS_RE = re.compile(r"(\d+)\s*(?:Yd|Yds|yard|yards)\b", re.IGNORECASE)


def _play_type(play: dict) -> str:
    scoring = play.get("scoringType")
    if isinstance(scoring, dict):
        label = (
            scoring.get("abbreviation")
            or scoring.get("displayName")
            or scoring.get("name")
            or ""
        )
        if label:
            return str(label).strip()
    typ = play.get("type")
    if isinstance(typ, dict):
        return str(typ.get("text") or typ.get("abbreviation") or "").strip()
    return ""


_PAREN_BLOCK = re.compile(r"\([^()]*\)")
_LATER_CONVERSION = re.compile(
    r"\b(?:PAT Attempt Blocked|extra point is|Defensive Two Point)\b",
    re.IGNORECASE,
)
_LATERAL_TO = re.compile(
    r"\blateral to\s+(?P<name>.+?)(?:\s+for\b|$)",
    re.IGNORECASE,
)
_SACKED_BY_SAFETY = re.compile(
    r"\bSacked by\s+(?P<name>.+?)\s+(?:for|in)\b.*\bSafety\b",
    re.IGNORECASE,
)
_NAMED_SAFETY = re.compile(
    r"^(?P<name>.+?)\s+Safety\s*$",
    re.IGNORECASE,
)
# Longer recovery/return phrases first so "Fumble Recovery in End Zone"
# wins over "Fumble Recovery", and "Run" does not steal "Return".
_SCORING_PHRASE = re.compile(
    r"^(?P<name>.+?)\s+"
    r"(?:(?P<yards>\d+)\s+Yd\s+)?"
    r"(?:"
    r"Field Goal|"
    r"pass\b|"
    r"Rush\b|"
    r"Run\b|"
    r"Interception Return|"
    r"Fumble Return|"
    r"Fumble Recovery in End Zone|"
    r"Fumble Recovery|"
    r"Kickoff Return|"
    r"Punt Return|"
    r"return of blocked punt|"
    r"Return of Blocked Field Goal|"
    r"Defensive PAT Conversion"
    r")",
    re.IGNORECASE,
)
_SCORING_LINE_PREFIX = re.compile(
    r"^Q(?P<quarter>\d+)\s+(?P<clock>\d+:\d+)\s+[—–-]\s+"
    r"(?P<team>[A-Z]{2,3})\s+(?P<text>.*)$"
)


def _strip_parentheticals(text: str) -> str:
    """Drop kicker / conversion parentheses; ignore type labels elsewhere."""
    out = text or ""
    prev = None
    while prev != out:
        prev = out
        out = _PAREN_BLOCK.sub(" ", out)
    return " ".join(out.split())


def _primary_scoring_text(text: str) -> str:
    """Text before a later PAT / defensive conversion (A43)."""
    cleaned = _strip_parentheticals(text)
    return _LATER_CONVERSION.split(cleaned, maxsplit=1)[0].strip()


def _clean_scorer_name(name: str) -> str:
    token = " ".join((name or "").split()).strip(" ,;")
    if not token or any(ch.isdigit() for ch in token):
        return ""
    if token.lower() == "team":
        return ""
    return token


def parse_scorer_from_text(text: str) -> str:
    """Name the scorer from ESPN play text. Empty when the form is unknown.

    Shared by the live collector, stored-recap resolution, and prompts.
    Parenthetical kickers are ignored. A later defensive-conversion
    lateral does not override the touchdown scorer.
    """
    if not (text or "").strip():
        return ""
    primary = _primary_scoring_text(text)
    if not primary:
        return ""
    lateral = _LATERAL_TO.search(primary)
    if lateral:
        return _clean_scorer_name(lateral.group("name"))
    sacked = _SACKED_BY_SAFETY.search(primary)
    if sacked:
        return _clean_scorer_name(sacked.group("name"))
    safety = _NAMED_SAFETY.match(primary)
    if safety:
        return _clean_scorer_name(safety.group("name"))
    scored = _SCORING_PHRASE.match(primary)
    if scored:
        return _clean_scorer_name(scored.group("name"))
    return ""


def _play_player(play: dict) -> str:
    athletes = play.get("athletesInvolved") or []
    names = [
        (a.get("displayName") or "").strip()
        for a in athletes
        if isinstance(a, dict) and (a.get("displayName") or "").strip()
    ]
    if names:
        typ = _play_type(play).lower()
        # Passing TDs list passer then receiver; the scorer is the receiver.
        if "pass" in typ and len(names) >= 2:
            return names[1]
        return names[0]
    return parse_scorer_from_text(play.get("text") or "")


def parse_scoring_line(line: str) -> dict | None:
    """Split a stored ``Q2 11:13 — KC <text>`` scoring row."""
    match = _SCORING_LINE_PREFIX.match((line or "").strip())
    if not match:
        return None
    text = match.group("text") or ""
    return {
        "quarter": match.group("quarter"),
        "clock": match.group("clock"),
        "team": match.group("team"),
        "text": text,
        "player": parse_scorer_from_text(text),
    }


def _scoring_play_key(quarter, clock, team) -> tuple[str, str, str]:
    return (
        str(quarter or "").strip(),
        str(clock or "").strip(),
        str(team or "").strip().upper(),
    )


def resolve_recap_scorers(recap: dict | None) -> dict:
    """Copy a recap, filling empty ``scoringPlays[].player`` from ``scoring``.

    Non-empty stored names win. Rows are matched on quarter, clock, and
    team — never by index. Unmatched or conflicting lines stay empty.
    Does not mutate the input recap.
    """
    out = copy.deepcopy(recap) if isinstance(recap, dict) else {}
    plays = out.get("scoringPlays") or []
    parsed_lines = [
        parse_scoring_line(line)
        for line in (out.get("scoring") or [])
        if isinstance(line, str)
    ]
    by_key: dict[tuple[str, str, str], list[str]] = {}
    for row in parsed_lines:
        if not row:
            continue
        key = _scoring_play_key(row["quarter"], row["clock"], row["team"])
        by_key.setdefault(key, []).append(row.get("player") or "")
    for play in plays:
        if not isinstance(play, dict):
            continue
        if (play.get("player") or "").strip():
            continue
        key = _scoring_play_key(
            play.get("quarter"), play.get("clock"), play.get("team")
        )
        names = by_key.get(key) or []
        unique = set(names)
        if len(names) >= 1 and len(unique) == 1 and names[0]:
            play["player"] = names[0]
        else:
            play["player"] = play.get("player") or ""
    return out


def _play_yards(play: dict):
    raw = play.get("statYardage")
    if raw is not None and raw != "":
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    text = play.get("text") or ""
    match = _YARDS_RE.search(text)
    return int(match.group(1)) if match else None


def _play_down_distance(play: dict) -> tuple[int | None, int | None]:
    """ESPN start.down / start.distance on a play-by-play row."""
    start = play.get("start") if isinstance(play.get("start"), dict) else {}
    raw_down = start.get("down", play.get("down"))
    raw_distance = start.get("distance", play.get("distance"))
    try:
        down = int(raw_down)
        distance = int(raw_distance)
    except (TypeError, ValueError):
        return None, None
    if down < 1 or down > 4 or distance < 0:
        return None, None
    return down, distance


def _kc_home_from_summary(data: dict) -> bool | None:
    comps = ((data.get("header") or {}).get("competitions") or [])
    if comps and isinstance(comps[0], dict):
        for row in comps[0].get("competitors") or []:
            if not isinstance(row, dict):
                continue
            abbr = ((row.get("team") or {}).get("abbreviation") or "").upper()
            if abbr == "KC":
                return row.get("homeAway") == "home"
    for block in (data.get("boxscore") or {}).get("teams") or []:
        if not isinstance(block, dict):
            continue
        abbr = ((block.get("team") or {}).get("abbreviation") or "").upper()
        if abbr == "KC" and block.get("homeAway") in ("home", "away"):
            return block.get("homeAway") == "home"
    return None


def parse_scoring_plays(plays: list, kc_home: bool | None = None) -> list[dict]:
    """Structured ESPN scoring plays for the prompt and the fact-check."""
    out = []
    for play in plays or []:
        if not isinstance(play, dict):
            continue
        period = (play.get("period") or {}).get("number")
        clock = (play.get("clock") or {}).get("displayValue") or ""
        team = ((play.get("team") or {}).get("abbreviation") or "").upper()
        away = _to_int(play.get("awayScore"))
        home = _to_int(play.get("homeScore"))
        kc_score = opp_score = None
        if kc_home is True:
            kc_score, opp_score = home, away
        elif kc_home is False:
            kc_score, opp_score = away, home
        score_after = ""
        if kc_score is not None and opp_score is not None:
            score_after = f"KC {kc_score}–{opp_score}"
        row = {
            "quarter": period,
            "clock": clock,
            "type": _play_type(play),
            "player": _play_player(play),
            "yards": _play_yards(play),
            "team": team,
            "scoreAfter": score_after,
            "kcScore": kc_score,
            "oppScore": opp_score,
        }
        if row["type"] or row["player"] or (play.get("text") or "").strip() or score_after:
            out.append(row)
    return out


_DRIVE_RESULTS = {
    "MISSED FG": "missed FG",
    "MISS FG": "missed FG",
    "INT": "INT",
    "INTERCEPTION": "INT",
    "FUMBLE": "fumble",
    "DOWNS": "turnover on downs",
    "TURNOVER ON DOWNS": "turnover on downs",
}


def _drive_period_clock(drive: dict) -> tuple:
    start = drive.get("start") if isinstance(drive.get("start"), dict) else {}
    period = (start.get("period") or {}).get("number")
    clock = (start.get("clock") or {}).get("displayValue") or ""
    return period, clock


def _play_clock_display(play: dict) -> str:
    clock = play.get("clock")
    if isinstance(clock, dict):
        return (clock.get("displayValue") or "").strip()
    return str(clock or "").strip()


def _play_period_number(play: dict):
    period = play.get("period")
    if isinstance(period, dict):
        return period.get("number")
    return period


def _drive_detail(drive: dict, result: str):
    """Last useful play text, yardage, and the play's own clock when present."""
    plays = drive.get("plays") or []
    needles = {
        "missed FG": ("no good", "missed", "wide"),
        "INT": ("intercept",),
        "fumble": ("fumble",),
        "turnover on downs": ("turnover on downs", "on downs"),
    }.get(result, ())
    chosen = ""
    chosen_play = None
    for play in reversed(plays):
        if not isinstance(play, dict):
            continue
        text = (play.get("text") or "").strip()
        if not text:
            continue
        low = text.lower()
        if "timeout" in low or "two-minute" in low:
            continue
        if needles and any(n in low for n in needles):
            chosen = text
            chosen_play = play
            break
        if not chosen:
            chosen = text
            chosen_play = play
    if not chosen:
        chosen = (drive.get("description") or "").strip()
    yards = None
    match = _YARDS_RE.search(chosen)
    if match:
        try:
            yards = int(match.group(1))
        except (TypeError, ValueError):
            yards = None
    # Keep the prompt line short: drop the long official-play recitation.
    detail = re.sub(r"\s+", " ", chosen)
    if len(detail) > 96:
        detail = detail[:93].rstrip() + "…"
    clock = _play_clock_display(chosen_play) if chosen_play else ""
    period = _play_period_number(chosen_play) if chosen_play else None
    return detail, yards, clock, period


_PLAY_FORCED = re.compile(r"FUMBLES\s*\(([^)]+)\)", re.IGNORECASE)
_PLAY_RECOVERED = re.compile(
    r"RECOVERED by\s+[A-Z]+-([A-Za-z.\-']+)", re.IGNORECASE
)
_PLAY_INT_BY = re.compile(r"INTERCEPTED by\s+([A-Za-z.\-']+)", re.IGNORECASE)
_PLAY_TARGET = re.compile(
    r"(?:pass\s+(?:incomplete\s+)?(?:deep|short)\s+\w+\s+)?"
    r"(?:to|intended for)\s+([A-Z]\.[A-Za-z\-']+)",
    re.IGNORECASE,
)
_PLAY_DIRECTION = re.compile(
    r"\b(deep middle|deep left|deep right|short middle|short left|short right)\b",
    re.IGNORECASE,
)


def _drive_team(drive: dict) -> str:
    return ((drive.get("team") or {}).get("abbreviation") or "").upper()


def _play_kind_from_text(text: str) -> str:
    low = (text or "").lower()
    if "intercept" in low:
        return "int"
    if "fumble" in low:
        return "fumble"
    if "incomplete" in low:
        return "incompletion"
    if "pass" in low and "complete" in low:
        return "completion"
    if "pass" in low and " to " in low and "incomplete" not in low:
        return "completion"
    if "pass" in low:
        return "pass"
    return "play"


def parse_plays(drives) -> list[dict]:
    """Notable ESPN play-by-play rows: turnovers and pass results.

    Forced/recovered/intercepted names come from the official play text so
    a writer cannot credit a tackler who was only in the original call.
    """
    if isinstance(drives, dict):
        rows = drives.get("previous") or []
    elif isinstance(drives, list):
        rows = drives
    else:
        rows = []
    out = []
    for drive in rows:
        if not isinstance(drive, dict):
            continue
        team = _drive_team(drive)
        for play in drive.get("plays") or []:
            if not isinstance(play, dict):
                continue
            text = (play.get("text") or "").strip()
            if not text:
                continue
            low = text.lower()
            if "timeout" in low or "two-minute" in low or "official timeout" in low:
                continue
            kind = _play_kind_from_text(text)
            interesting = kind in {
                "int",
                "fumble",
                "incompletion",
                "completion",
                "pass",
            }
            if "left end" in low or "right end" in low or "up the middle" in low:
                kind = kind if interesting else "rush"
                interesting = True
            if not interesting and "deep" not in low:
                continue
            direction = ""
            hit = _PLAY_DIRECTION.search(text)
            if hit:
                direction = hit.group(1).lower()
            forced = _PLAY_FORCED.search(text)
            recovered = _PLAY_RECOVERED.search(text)
            intercepted = _PLAY_INT_BY.search(text)
            target = _PLAY_TARGET.search(text)
            row = {
                "quarter": _play_period_number(play),
                "clock": _play_clock_display(play),
                "team": team,
                "text": re.sub(r"\s+", " ", text),
                "kind": kind,
                "direction": direction,
                "yards": _play_yards(play),
                "forcedBy": (forced.group(1) if forced else "").strip(),
                "recoveredBy": (recovered.group(1) if recovered else "").strip(),
                "interceptedBy": (intercepted.group(1) if intercepted else "").strip(),
                "target": (target.group(1) if target else "").strip(),
            }
            down, distance = _play_down_distance(play)
            if down is not None:
                row["down"] = down
                row["distance"] = distance
            out.append(row)
    return out


_PENALTY = re.compile(
    r"PENALTY on\s+([A-Z]+)-([A-Za-z.\-']+),\s*([^,]+),\s*(\d+)\s+yards",
    re.IGNORECASE,
)
_ELIGIBLE = re.compile(
    r"([A-Z]\.[A-Za-z.\-']+)\s+reported in as eligible",
    re.IGNORECASE,
)


def _iter_drive_plays(drives):
    if isinstance(drives, dict):
        rows = drives.get("previous") or []
    elif isinstance(drives, list):
        rows = drives
    else:
        rows = []
    for drive in rows:
        if not isinstance(drive, dict):
            continue
        team = _drive_team(drive)
        for play in drive.get("plays") or []:
            if isinstance(play, dict):
                yield team, play


def parse_penalties(drives) -> list[dict]:
    """Penalty rows with clock and what a No-Play flag wiped."""
    out = []
    for team, play in _iter_drive_plays(drives):
        text = re.sub(r"\s+", " ", (play.get("text") or "").strip())
        if "PENALTY" not in text.upper():
            continue
        hit = _PENALTY.search(text)
        if not hit:
            continue
        low = text.lower()
        wiped = ""
        if "no play" in low:
            intercepted = _PLAY_INT_BY.search(text)
            if intercepted:
                wiped = f"{intercepted.group(1).strip()} interception"
            elif "touchdown" in low:
                wiped = "touchdown"
            else:
                wiped = "play"
        out.append(
            {
                "quarter": _play_period_number(play),
                "clock": _play_clock_display(play),
                "team": hit.group(1).strip().upper(),
                "player": hit.group(2).strip(),
                "type": hit.group(3).strip(),
                "yards": int(hit.group(4)),
                "wiped": wiped,
                "text": text,
            }
        )
    return out


def parse_eligible_reports(drives) -> list[dict]:
    """Eligible-receiver reports per snap."""
    out = []
    for team, play in _iter_drive_plays(drives):
        text = re.sub(r"\s+", " ", (play.get("text") or "").strip())
        hit = _ELIGIBLE.search(text)
        if not hit:
            continue
        out.append(
            {
                "quarter": _play_period_number(play),
                "clock": _play_clock_display(play),
                "team": team,
                "player": hit.group(1).strip(),
                "text": text,
            }
        )
    return out


def _stat_map(category: dict) -> dict[str, str]:
    keys = [str(k) for k in (category.get("keys") or category.get("labels") or [])]
    return {k: i for i, k in enumerate(keys)}


def _stat_at(stats: list, index_by: dict[str, int], *names: str) -> str:
    for name in names:
        idx = index_by.get(name)
        if idx is None or idx >= len(stats):
            continue
        return str(stats[idx] or "").strip()
    return ""


def parse_player_usage(box: dict | None) -> dict:
    """Per-player touches, pass attempts, sacks, and QB hits from the box."""
    passing = []
    qb_hits = {"KC": 0, "OPP": 0}
    defensive_sacks: list[dict] = []
    usage: dict[tuple[str, str], dict] = {}
    for group in (box or {}).get("players") or []:
        if not isinstance(group, dict):
            continue
        abbr = ((group.get("team") or {}).get("abbreviation") or "").upper()
        side = "KC" if abbr == "KC" else "OPP"
        for category in group.get("statistics") or []:
            if not isinstance(category, dict):
                continue
            name = (category.get("name") or "").lower()
            index_by = _stat_map(category)
            for row in category.get("athletes") or []:
                if not isinstance(row, dict):
                    continue
                player = ((row.get("athlete") or {}).get("displayName") or "").strip()
                stats = row.get("stats") or []
                if not player:
                    continue
                key = (player, side)
                slot = usage.setdefault(
                    key, {"rushes": 0, "catches": 0, "receivingYards": 0}
                )
                if name == "rushing":
                    slot["rushes"] = _to_int(
                        _stat_at(stats, index_by, "rushingAttempts")
                    ) or 0
                elif name == "receiving":
                    slot["catches"] = _to_int(
                        _stat_at(stats, index_by, "receptions")
                    ) or 0
                    slot["receivingYards"] = _to_int(
                        _stat_at(stats, index_by, "receivingYards", "yards")
                    ) or 0
                elif name == "passing":
                    comp_att = _stat_at(
                        stats, index_by, "completions/passingAttempts"
                    )
                    completions = attempts = None
                    if "/" in comp_att:
                        left, right = comp_att.split("/", 1)
                        completions = _to_int(left)
                        attempts = _to_int(right)
                    sack_pair = _stat_at(stats, index_by, "sacks-sackYardsLost")
                    sacks = sack_yards = 0
                    if "-" in (sack_pair or ""):
                        sacks = _to_int(sack_pair.split("-", 1)[0]) or 0
                        sack_yards = _to_int(sack_pair.split("-", 1)[1]) or 0
                    touchdowns = _to_int(
                        _stat_at(
                            stats,
                            index_by,
                            "passingTouchdowns",
                            "touchdowns",
                        )
                    )
                    rating = _stat_at(
                        stats, index_by, "QBRating", "rating", "passerRating"
                    )
                    qbr = _stat_at(stats, index_by, "QBR", "totalQBR", "qbr")
                    row_out = {
                        "player": player,
                        "team": abbr or side,
                        "completions": completions,
                        "attempts": attempts,
                        "sacks": sacks,
                        "sackYards": sack_yards,
                        "touchdowns": touchdowns,
                    }
                    if rating:
                        row_out["rating"] = rating
                    if qbr:
                        row_out["qbr"] = qbr
                    passing.append(row_out)
                elif name == "defensive":
                    hits = _to_int(_stat_at(stats, index_by, "QBHits")) or 0
                    qb_hits[side] = qb_hits.get(side, 0) + hits
                    sacks = _to_float(_stat_at(stats, index_by, "sacks", "SACKS"))
                    if sacks is not None:
                        defensive_sacks.append(
                            {
                                "player": player,
                                "team": abbr or side,
                                "sacks": sacks,
                            }
                        )
    touches = []
    for (player, team), slot in sorted(usage.items()):
        rushes = slot["rushes"]
        catches = slot["catches"]
        if rushes or catches:
            row = {
                "player": player,
                "team": team,
                "rushes": rushes,
                "catches": catches,
                "touches": rushes + catches,
            }
            if slot.get("receivingYards"):
                row["receivingYards"] = slot["receivingYards"]
            touches.append(row)
    out = {
        "touches": touches,
        "passing": passing,
        "qbHits": qb_hits,
    }
    if defensive_sacks:
        out["defensiveSacks"] = defensive_sacks
    return out


def prior_completed_game(schedule: list, last_game: dict | None) -> dict | None:
    """The completed slate row immediately before ``last_game``."""
    last = last_game or {}
    last_id = str(last.get("id") or "")
    last_date = last.get("date") or ""
    prior = None
    for game in schedule or []:
        if not isinstance(game, dict) or not game.get("completed"):
            continue
        if last_id and str(game.get("id") or "") == last_id:
            continue
        if last_date and (game.get("date") or "") > last_date:
            continue
        if prior is None or (game.get("date") or "") > (prior.get("date") or ""):
            prior = game
    return prior


def parse_drive_counts(drives) -> dict:
    """Completed-drive counts by side from the ESPN drive chart."""
    if isinstance(drives, dict):
        rows = drives.get("previous") or []
    elif isinstance(drives, list):
        rows = drives
    else:
        rows = []
    kc = opp = 0
    for drive in rows:
        if not isinstance(drive, dict):
            continue
        abbr = _drive_team(drive)
        if not abbr:
            continue
        if abbr == "KC":
            kc += 1
        else:
            opp += 1
    return {"KC": kc, "OPP": opp}


def parse_drive_results(drives) -> list[dict]:
    """Missed FG / INT / fumble / turnover-on-downs with team, quarter, clock."""
    if isinstance(drives, dict):
        rows = drives.get("previous") or []
    elif isinstance(drives, list):
        rows = drives
    else:
        rows = []
    out = []
    for drive in rows:
        if not isinstance(drive, dict):
            continue
        raw = (drive.get("result") or drive.get("displayResult") or "").strip()
        label = _DRIVE_RESULTS.get(raw.upper())
        if not label:
            continue
        team = ((drive.get("team") or {}).get("abbreviation") or "").upper()
        period, clock = _drive_period_clock(drive)
        detail, yards, play_clock, play_period = _drive_detail(drive, label)
        if play_clock:
            clock = play_clock
        if play_period not in (None, ""):
            period = play_period
        out.append(
            {
                "quarter": period,
                "clock": clock,
                "team": team,
                "result": label,
                "yards": yards,
                "detail": detail,
            }
        )
    return out


def _scoring_lines(plays: list, limit: int = 16) -> list[str]:
    out = []
    for play in plays or []:
        if not isinstance(play, dict):
            continue
        team = ((play.get("team") or {}).get("abbreviation")) or ""
        text = (play.get("text") or "").strip()
        if not text:
            continue
        period = (play.get("period") or {}).get("number")
        clock = (play.get("clock") or {}).get("displayValue") or ""
        q = f"Q{period}" if period else ""
        stamp = " ".join(p for p in (q, clock) if p)
        prefix = f"{team} " if team else ""
        line = f"{prefix}{text}"
        if stamp:
            line = f"{stamp} — {line}"
        out.append(line)
        if len(out) >= limit:
            break
    return out


def recap_from_summary(data: dict | None, event_id: str = "") -> dict:
    """Build a last-game recap from an ESPN summary payload (no network)."""
    if not isinstance(data, dict):
        return {}

    recap = {
        "eventId": str(event_id or ""),
        "kc": {},
        "opp": {},
        "scoring": [],
        "scoringPlays": [],
        "driveResults": [],
        "plays": [],
        "leaders": [],
    }
    box = data.get("boxscore") or {}
    for block in box.get("teams") or []:
        if not isinstance(block, dict):
            continue
        abbr = ((block.get("team") or {}).get("abbreviation") or "").upper()
        stats = _box_stats(block)
        if abbr == "KC":
            recap["kc"] = stats
        elif abbr:
            recap["opp"] = stats
            recap["oppAbbr"] = abbr

    raw_plays = data.get("scoringPlays") or []
    recap["scoring"] = _scoring_lines(raw_plays)
    recap["scoringPlays"] = parse_scoring_plays(raw_plays, _kc_home_from_summary(data))
    recap["driveResults"] = parse_drive_results(data.get("drives"))
    recap["plays"] = parse_plays(data.get("drives"))
    recap["penalties"] = parse_penalties(data.get("drives"))
    recap["eligible"] = parse_eligible_reports(data.get("drives"))
    usage = parse_player_usage(box)
    recap["touches"] = usage["touches"]
    recap["passing"] = usage["passing"]
    recap["qbHits"] = usage["qbHits"]
    if usage.get("defensiveSacks"):
        recap["defensiveSacks"] = usage["defensiveSacks"]
    drive_counts = parse_drive_counts(data.get("drives"))
    if drive_counts["KC"] or drive_counts["OPP"]:
        recap["drives"] = drive_counts
        if not recap["kc"].get("totalDrives") and drive_counts["KC"]:
            recap["kc"]["totalDrives"] = str(drive_counts["KC"])
        if not recap["opp"].get("totalDrives") and drive_counts["OPP"]:
            recap["opp"]["totalDrives"] = str(drive_counts["OPP"])

    for group in data.get("leaders") or []:
        if not isinstance(group, dict):
            continue
        team = ((group.get("team") or {}).get("abbreviation") or "").upper()
        if team != "KC":
            continue
        for leader in group.get("leaders") or []:
            if not isinstance(leader, dict):
                continue
            people = leader.get("leaders") or []
            if not people or not isinstance(people[0], dict):
                continue
            athlete = people[0].get("athlete") or {}
            name = athlete.get("displayName") or ""
            value = people[0].get("displayValue") or ""
            category = leader.get("displayName") or leader.get("name") or ""
            if name and value:
                recap["leaders"].append(
                    {"player": name, "category": category, "value": value}
                )
            if len(recap["leaders"]) >= 4:
                break
        break

    if (
        not recap["kc"]
        and not recap["opp"]
        and not recap["scoring"]
        and not recap["scoringPlays"]
        and not recap["driveResults"]
        and not recap["plays"]
        and not recap["leaders"]
    ):
        return {}
    return recap


def fetch_game_recap(event_id: str) -> dict:
    """Box-score snapshot + scoring plays for one ESPN event.

    Used to ground last-game analysis. Missing or partial payloads become {}.
    Never invents a score that ESPN did not send.
    """
    if not event_id:
        return {}
    data = _get_json(config.ESPN_SUMMARY.format(event=event_id))
    if not isinstance(data, dict):
        return {}
    return recap_from_summary(data, event_id)


_NAME_SUFFIX = re.compile(r"\b(?:Jr\.?|Sr\.?|II|III|IV|V)\s*$", re.IGNORECASE)
_PBP_INITIAL = re.compile(
    r"(?<![A-Za-z])(?:(?P<prefix>KC)-)?\(?(?P<initial>[A-Z])\."
    r"(?P<last>[A-Za-z][A-Za-z'\-]{1,})\)?"
    r"(?P<suffix>\s+(?:Jr\.?|Sr\.?|III|II|IV|V))?"
)


def split_player_full_name(full_name: str) -> tuple[str, str]:
    """Given name and last name, keeping hyphens and dropping Jr./III suffixes."""
    text = _NAME_SUFFIX.sub("", (full_name or "").strip()).strip(" ,")
    if not text:
        return "", ""
    parts = text.split()
    if len(parts) == 1:
        return "", parts[0]
    # "R Mason Thomas": a single-letter given-name particle stays with the
    # given name so the family name is Thomas, not "Mason Thomas".
    if len(parts) >= 3 and len(parts[0].rstrip(".")) == 1:
        return " ".join(parts[:-1]), parts[-1]
    return parts[0], " ".join(parts[1:])


def _roster_row(item: dict, group: str) -> dict | None:
    if not isinstance(item, dict):
        return None
    full = (
        (item.get("displayName") or item.get("fullName") or "").strip()
    )
    if not full:
        first = (item.get("firstName") or "").strip()
        last = (item.get("lastName") or "").strip()
        full = " ".join(p for p in (first, last) if p)
    if not full:
        return None
    pos = item.get("position") if isinstance(item.get("position"), dict) else {}
    position = (pos.get("abbreviation") or pos.get("name") or "").strip()
    return {
        "fullName": full,
        "position": position,
        "group": (group or "").strip(),
    }


def parse_espn_roster(payload) -> list[dict]:
    """Normalize an ESPN team roster payload to [{fullName, position, group}]."""
    if not isinstance(payload, dict):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    groups = payload.get("athletes") or payload.get("roster") or []
    if not isinstance(groups, list):
        return []
    for group in groups:
        if not isinstance(group, dict):
            continue
        label = ""
        position = group.get("position")
        if isinstance(position, str):
            label = position
        elif isinstance(position, dict):
            label = (position.get("name") or position.get("abbreviation") or "")
        items = group.get("items") or group.get("athletes")
        if items is None and (group.get("displayName") or group.get("fullName")):
            items = [group]
            label = label or "player"
        if not isinstance(items, list):
            continue
        for item in items:
            row = _roster_row(item, label)
            if not row:
                continue
            key = row["fullName"].lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(row)
    return out


def fetch_kc_roster() -> list[dict]:
    """ESPN team 12 roster. Failures log a warning and return [] — never guess."""
    url = config.ESPN_ROSTER.format(espn_id=config.TEAM["espn_id"])
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"},
            timeout=config.HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001 - fail soft on HTTP/timeout/parse
        print(f"  [collect] warning: could not fetch Chiefs roster {url}: {exc}")
        return []
    try:
        rows = parse_espn_roster(payload)
    except Exception as exc:  # noqa: BLE001
        print(f"  [collect] warning: could not parse Chiefs roster: {exc}")
        return []
    if not rows:
        print("  [collect] warning: Chiefs roster payload had no players")
        return []
    print(f"  [collect] {len(rows)} Chiefs roster names loaded")
    return rows


def _initial_last_index(names: list[str]) -> dict[tuple[str, str], list[str]]:
    index: dict[tuple[str, str], list[str]] = {}
    for raw in names or []:
        full = (raw or "").strip()
        if not full:
            continue
        first, last = split_player_full_name(full)
        if not first or not last:
            continue
        key = (first[0].lower(), last.lower())
        bucket = index.setdefault(key, [])
        if full not in bucket:
            bucket.append(full)
    return index


def expand_pbp_initials(
    text: str,
    roster: list | None,
    other_names: list[str] | None = None,
) -> str:
    """Replace unique ``KC-X.Last`` / ``(X.Last)`` tokens with roster full names.

    Collision: same initial+last on the Chiefs, or cross-team without a ``KC-``
    prefix, is left unexpanded. ``KC-`` expands only when that pair is unique
    on the Chiefs roster.
    """
    source = text or ""
    if not source or not roster:
        return source
    kc_names = [
        row.get("fullName") or ""
        for row in roster
        if isinstance(row, dict) and row.get("fullName")
    ]
    kc_index = _initial_last_index(kc_names)
    other_index = _initial_last_index(list(other_names or []))

    def _apply_suffix(full: str, suffix: str) -> str:
        token = (suffix or "").strip()
        if not token:
            return full
        if _NAME_SUFFIX.search(full or ""):
            return full
        return f"{full} {token}"

    def repl(match: re.Match) -> str:
        initial = (match.group("initial") or "").lower()
        last = (match.group("last") or "").lower()
        prefix = match.group("prefix") or ""
        suffix = match.group("suffix") or ""
        key = (initial, last)
        kc_hits = kc_index.get(key) or []
        if prefix == "KC":
            if len(kc_hits) == 1:
                return _apply_suffix(kc_hits[0], suffix)
            return match.group(0)
        other_hits = other_index.get(key) or []
        if len(kc_hits) == 1 and not other_hits:
            return _apply_suffix(kc_hits[0], suffix)
        return match.group(0)

    return _PBP_INITIAL.sub(repl, source)


def opponent_box_full_names(recap: dict | None) -> list[str]:
    """Opponent display names from the box usage / passing / leaders tables."""
    recap = recap or {}
    names: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        full = (raw or "").strip()
        if not full or full.lower() in seen:
            return
        seen.add(full.lower())
        names.append(full)

    name_keys = (
        "player",
        "fullName",
        "displayName",
        "name",
        "target",
    )
    for key in (
        "touches",
        "passing",
        "rushing",
        "receiving",
        "leaders",
        "scoringPlays",
        "scoring",
        "penalties",
        "eligible",
        "injuries",
        "injury",
        "news",
        "wire",
        "plays",
        "driveResults",
    ):
        for row in recap.get(key) or []:
            if not isinstance(row, dict):
                continue
            team = str(row.get("team") or row.get("teamAbbr") or "").strip().upper()
            if team in {"KC", "KAN"}:
                continue
            if team == "" and key in {"leaders"}:
                continue
            for field in name_keys:
                _add(row.get(field) or "")
    return names


def expand_recap_pbp(recap: dict | None, roster: list | None) -> dict:
    """Copy a recap with PBP initial tokens expanded for the writer prompt."""
    payload = recap if isinstance(recap, dict) else {}
    if not roster:
        return dict(payload)
    others = opponent_box_full_names(payload)

    def _expand_value(value):
        if isinstance(value, str):
            return expand_pbp_initials(value, roster, others)
        if isinstance(value, list):
            return [_expand_value(item) for item in value]
        if isinstance(value, dict):
            return {k: _expand_value(v) for k, v in value.items()}
        return value

    return _expand_value(payload)


def collect_all(season: int = None) -> dict:
    """Gather every live signal into one bundle for the writer + phase logic."""
    print("  [collect] fetching 2026 schedule…")
    schedule = resolve_schedule(season)
    print(f"  [collect] {len(schedule)} games loaded")
    print("  [collect] fetching news wires…")
    news = fetch_news()
    print(f"  [collect] {len(news)} Chiefs headlines loaded")
    print("  [collect] fetching press conferences…")
    press = press_conferences.collect_candidates()
    print(f"  [collect] {len(press)} press-conference videos loaded")
    print("  [collect] fetching locker-room posts…")
    locker = locker_room.collect_candidates()
    print(f"  [collect] {len(locker)} locker-room posts loaded")
    print("  [collect] fetching ESPN Chiefs roster…")
    roster = fetch_kc_roster()
    return {
        "collectedAt": config.iso_now(),
        "schedule": schedule,
        "news": news,
        "pressConferences": press,
        "lockerRoom": locker,
        "roster": roster,
    }
