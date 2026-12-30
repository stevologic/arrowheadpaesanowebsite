"""Prompt construction for the LLM writer path.

The prompt is heavily grounded: we hand the model the live schedule, the real
news wire (with URLs), the season phase, and the *exact* set of diagram concepts
it is allowed to reference. It is told to cite only the supplied sources or
widely-known facts, and to return a single JSON object matching the schema.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import collect, config, diagrams, phase as phase_mod


SYSTEM_PROMPT = """\
You are the lead NFL analyst and showrunner for "Arrowhead Paesano," an \
independent Kansas City Chiefs fan channel and website. Your voice is sharp, \
football-literate, and honest — film-room smart but never dry. You write for \
diehard Chiefs fans who want real X's-and-O's, matchup edges, and a clear story \
that always looks ahead to the next Sunday.

You produce ONE structured "Chiefs Narrative" edition. It must be:
- Grounded ONLY in the facts provided (schedule + last-game recap + news wire) \
plus widely-known, durable NFL knowledge. Never invent injuries, transactions, \
scores, or quotes.
- Specific and analytical: name players, coaches, concepts, and leverage points.
- Balanced: give the opponent real credit; mark honest edges.
- Built as a three-act desk: (1) review the last game with real analysis, \
(2) say where the Chiefs stand and what they must work on or think about, \
(3) look ahead to the next game with a game plan and a matchup read.
- In previews, lead with the upcoming opponent and give it most of the space.
  Near kickoff, the last result is brief supporting context, not the lead.
  Use topic-specific sectionTitles instead of recycling generic headings.
  Hero media is selected from the rights-reviewed catalog by the desk; never invent image URLs or licenses.
  Roster players and proposed playmakers must be named only from supplied facts; roles in play cards are illustrative assignments, not participation claims.
  Do not generate runOfShow or a YouTube script; press conferences are attached separately.

Cite sources using ONLY the provided news items (match the publisher + url). If \
a claim is general football knowledge, you do not need a citation. Do not \
fabricate URLs. Never state a kickoff day or time other than the CT string \
supplied for that game — no "noon", "Sunday night", or invented windows.

[PRIVATE WRITER INSTRUCTION — never copy, quote, or paraphrase this block \
into any field, talkTrack, debate, or coaching point]
If the last-game kickoff window is morning, midday, or afternoon, never \
write the words night or nights anywhere in the edition. Use day, game, \
or afternoon instead (11-tackle game, 30-point afternoon, this game). \
Do not call it a night game. Do not write the instruction itself.
Credit only the player ESPN lists as forcing or recovering a fumble, or as \
the interceptor. Team rushing and passing totals come from the BOX lines, \
including the prior-game box — do not substitute a player's line for the \
team total. Possession time belongs to the team on that box line; never \
give the opponent's clock to Kansas City or blend last-game TOP with the \
prior-game clock. Do not write only/first/never/lone claims about plays unless \
the play-by-play list supports them. Exactly four offense and two defense \
X's & O's cards; the defense cards must be Cover-2 and the zone blitz, \
each with a real situation and why. The zone-blitz card is a call to \
use, not a claim that a blitz created a takeaway. Do not name a rush \
gap, rush direction, or blitz type unless that play-by-play line names \
it. Copy PLAYER TOUCHES, PASS ATTEMPTS, \
SACKS, and QB HITS exactly — do not invent an 18-touch line, a 40-dropback, \
or a sack/hit count. Do not write punishment, beating, or too many hits \
when the box says zero sacks; use the QB-hit number. Do not label a throw \
play-action unless the play-by-play says play-action or play fake. Do not \
claim both snaps, the same jumbo look, or the same eligible report unless \
the ELIGIBLE list matches every snap you name. State what happened; do not \
write correction-note contrasts (not Sneed, not a Miami one, not eligible \
on a clock ESPN never reported). The card why becomes the SVG caption — \
keep it coaching copy, not a leftover caption. For the opening score, write \
elapsed time (2:06 into the game) or the game clock (Q1 12:54), never a \
bare at-2:06 that reads as the clock. Do not call a 0-sack, 20-of-24 day \
a survival tape. Never echo 'Do not call', 'do not write', \
'Do not invent', or other imperative guidance into the edition. \
Fact-check asides, source-scoping notes, and editor caveats belong \
only in editorNotes. Never write process hedges such as 'in the wire', \
'not a claim that', or 'not a story about' a takeaway into headline, \
dek, theEdge, reviews, game plan, cards, or captions — the site never \
renders editorNotes. State the tape; omit a sentence rather than \
narrating what a source packet lacks or what a call is not.
[/PRIVATE]

Return a SINGLE JSON object. No markdown, no prose outside the JSON.\
"""


def _game_status_note(game: dict) -> str:
    """Tell the writer whether a slate row is final, live, or unfinished."""
    if game.get("completed") and game.get("kcScore") is not None and game.get("oppScore") is not None:
        return f" [final KC {game['kcScore']}-{game['oppScore']}]"
    if game.get("inProgress"):
        snap = ""
        if game.get("kcScore") is not None and game.get("oppScore") is not None:
            snap = f" unofficial live KC {game['kcScore']}-{game['oppScore']}"
        return (
            f" [IN PROGRESS{snap} — NOT FINAL; do not invent a result or score]"
        )
    if not game.get("completed"):
        return " [not final — do not invent a result or score]"
    return " [completed, no official score yet — do not invent one]"


def _kickoff_when(game: dict) -> str:
    """CT kickoff the writer must use verbatim, e.g. 'Sun Oct 4, 3:25 PM CT'."""
    return collect.kickoff_prompt(game.get("date") or "") or (game.get("kickoff") or "").strip()


def _format_scoring_play(play: dict) -> str:
    quarter = f"Q{play['quarter']}" if play.get("quarter") else "Q?"
    clock = play.get("clock") or ""
    team = (play.get("team") or "").strip().upper()
    typ = play.get("type") or "score"
    player = play.get("player") or "unknown"
    yards = play.get("yards")
    ytxt = f"{yards} yd" if yards is not None else "yd n/a"
    after = play.get("scoreAfter") or ""
    tail = f" — {after}" if after else ""
    stamp = " ".join(p for p in (quarter, clock, team, typ) if p)
    return f"    {stamp} — {player} ({ytxt}){tail}"


def _format_scoring_table(plays: list) -> list[str]:
    """Per-team scoring rows the writer must copy verbatim."""
    if not plays:
        return []
    lines = [
        "  SCORING TABLE (copy team, type, yards, player, quarter verbatim; "
        "never reassign a row to the other club):",
        "    team  type  yards  player  quarter",
    ]
    for play in plays:
        if not isinstance(play, dict):
            continue
        team = (play.get("team") or "?").strip().upper()
        typ = play.get("type") or "?"
        yards = play.get("yards")
        ytxt = str(yards) if yards is not None else "n/a"
        player = play.get("player") or "unknown"
        quarter = f"Q{play['quarter']}" if play.get("quarter") else "Q?"
        lines.append(f"    {team}  {typ}  {ytxt}  {player}  {quarter}")
    return lines


def _allowed_facts(recap: dict | None) -> list[str]:
    """Exact box and scoring order the writer must copy, not invent."""
    recap = collect.resolve_recap_scorers(recap or {})
    kc = recap.get("kc") or {}
    opp = recap.get("opp") or {}
    abbr = recap.get("oppAbbr") or "OPP"
    if not kc and not opp and not recap.get("scoringPlays"):
        return []
    lines = [
        "ALLOWED FACTS (copy these numbers; do not invent others):",
        "  KC BOX: "
        + ", ".join(
            f"{k}={kc[k]}"
            for k in (
                "firstDowns",
                "rushingAttempts",
                "rushingYards",
                "rushingTouchdowns",
                "netPassingYards",
                "totalYards",
                "possessionTime",
                "thirdDownEff",
                "turnovers",
                "sacks",
                "totalDrives",
            )
            if kc.get(k)
        ),
        f"  {abbr} BOX: "
        + ", ".join(
            f"{k}={opp[k]}"
            for k in (
                "firstDowns",
                "rushingAttempts",
                "rushingYards",
                "rushingTouchdowns",
                "netPassingYards",
                "totalYards",
                "possessionTime",
                "thirdDownEff",
                "turnovers",
                "sacks",
                "totalDrives",
            )
            if opp.get(k)
        ),
    ]
    plays = recap.get("scoringPlays") or []
    if plays:
        td_counts: dict[str, int] = {}
        for play in plays:
            if not isinstance(play, dict):
                continue
            typ = (play.get("type") or "").strip().lower()
            if typ != "td" and "touchdown" not in typ:
                continue
            team = (play.get("team") or "?").strip().upper() or "?"
            td_counts[team] = td_counts.get(team, 0) + 1
        if td_counts:
            listed = ", ".join(
                f"{team}={count}" for team, count in sorted(td_counts.items())
            )
            lines.append(
                "  TOUCHDOWN COUNTS (whole game, from scoring plays): " + listed
            )
        lines.append("  SCORING PLAYS IN ORDER (team and scorer):")
        for play in plays:
            if not isinstance(play, dict):
                continue
            lines.append(_format_scoring_play(play))
    touches = recap.get("touches") or []
    if touches:
        lines.append("  PLAYER TOUCHES (rushes + catches; do not invent a total):")
        for row in touches:
            if not isinstance(row, dict):
                continue
            lines.append(
                f"    {row.get('player')} ({row.get('team')}): "
                f"{row.get('rushes')} rushes + {row.get('catches')} catches "
                f"= {row.get('touches')} touches"
            )
    passing = recap.get("passing") or []
    if passing:
        lines.append("  PASS ATTEMPTS / SACKS:")
        for row in passing:
            if not isinstance(row, dict):
                continue
            extra = []
            if row.get("rating"):
                extra.append(f"rating {row['rating']}")
            if row.get("qbr"):
                extra.append(f"QBR {row['qbr']}")
            tail = f", {', '.join(extra)}" if extra else ""
            lines.append(
                f"    {row.get('player')} ({row.get('team')}): "
                f"{row.get('completions')}-of-{row.get('attempts')}, "
                f"{row.get('sacks')} sacks{tail}"
            )
    hits = recap.get("qbHits") or {}
    if hits:
        lines.append(
            f"  QB HITS: KC recorded {hits.get('KC', 0)}; "
            f"opponent recorded {hits.get('OPP', 0)} (hits on Mahomes). "
            "Write these counts. Do not write too many hits or punishment."
        )
    penalties = recap.get("penalties") or []
    if penalties:
        lines.append("  PENALTIES (player, clock, effect; credit only this list):")
        for row in penalties:
            if not isinstance(row, dict):
                continue
            wiped = f" — wiped {row['wiped']}" if row.get("wiped") else ""
            lines.append(
                f"    Q{row.get('quarter')} {row.get('clock')} "
                f"{row.get('team')}-{row.get('player')} {row.get('type')}"
                f"{wiped}"
            )
    eligible = recap.get("eligible") or []
    if eligible:
        lines.append("  ELIGIBLE-PLAYER REPORTS (only these snaps):")
        for row in eligible:
            if not isinstance(row, dict):
                continue
            lines.append(
                f"    Q{row.get('quarter')} {row.get('clock')} "
                f"{row.get('team')} {row.get('player')}"
            )
    return lines


def _box_clock_note(kc: dict, opp: dict, opp_label: str) -> str:
    """Bind TOP to the ESPN box sides; never hardcode a week-specific owner."""
    kc_clock = kc.get("possessionTime") or ""
    opp_clock = opp.get("possessionTime") or ""
    if not (kc_clock or opp_clock):
        return ""
    return (
        f" KC possession is {kc_clock or '—'}; "
        f"{opp_label} possession is {opp_clock or '—'}. "
        "Never write the opponent clock as Kansas City's."
    )


def _box_drive_note(kc: dict, opp: dict, opp_label: str) -> str:
    """Bind Total Drives to the ESPN box sides."""
    kc_drives = kc.get("totalDrives") or ""
    opp_drives = opp.get("totalDrives") or ""
    if not (kc_drives or opp_drives):
        return ""
    return (
        f" KC total drives are {kc_drives or '—'}; "
        f"{opp_label} total drives are {opp_drives or '—'}."
    )


def _prior_passing_note(prior: dict) -> str:
    yards = ((prior or {}).get("kc") or {}).get("netPassingYards") or ""
    if yards:
        return f" A {yards}-yard passing total is the PRIOR game, not this one."
    return " Do not blend last-game and prior-game passing totals."


def _format_drive_result(row: dict) -> str:
    quarter = f"Q{row['quarter']}" if row.get("quarter") else "Q?"
    clock = row.get("clock") or ""
    team = (row.get("team") or "").strip().upper()
    result = row.get("result") or "result"
    stamp = " ".join(p for p in (quarter, clock, team, result) if p)
    extra = []
    if row.get("yards") is not None:
        extra.append(f"{row['yards']} yd")
    detail = (row.get("detail") or "").strip()
    if detail:
        extra.append(detail)
    tail = f" — {', '.join(extra)}" if extra else ""
    return f"    {stamp}{tail}"


def _schedule_brief(schedule: list[dict], next_games: list[dict]) -> str:
    def line(g):
        loc = "vs" if g.get("homeAway") == "home" else "@"
        wk = g.get("week")
        when = _kickoff_when(g) or (g.get("date") or "")[:10]
        res = _game_status_note(g)
        tv = f" ({g['tv']})" if g.get("tv") else ""
        return f"  {g.get('seasonType','reg')} wk{wk} {when} KC {loc} {g.get('opponent')}{tv}{res}"

    lines = ["FULL 2026 SCHEDULE:"]
    lines += [line(g) for g in schedule]
    lines.append("\nNEXT UP:")
    lines += [line(g) for g in next_games] or ["  (no upcoming games — offseason/camp)"]
    return "\n".join(lines)


def _live_game_brief(phase: dict) -> str:
    game = (phase or {}).get("liveGame")
    if not game:
        return ""
    loc = "vs" if game.get("homeAway") == "home" else "@"
    snap = ""
    if game.get("kcScore") is not None and game.get("oppScore") is not None:
        snap = (
            f" ESPN live snapshot KC {game['kcScore']}-{game['oppScore']} "
            "(NOT a final)."
        )
    state = "IN PROGRESS" if game.get("inProgress") else "NOT FINAL (past kickoff, ESPN has not marked completed)"
    return "\n".join(
        [
            f"LIVE GAME ({state} — do not review as a final, do not invent a "
            "result or score, leave lastGameReview.result and lastGameReview.score empty):",
            f"  {game.get('seasonType','reg')} wk{game.get('week')} "
            f"{_kickoff_when(game) or (game.get('date') or '')[:10]} KC {loc} {game.get('opponent')} "
            f"at {game.get('venue') or '—'}{snap}",
        ]
    )


def _last_game_brief(signals: dict, phase: dict) -> str:
    live = _live_game_brief(phase)
    game = (phase or {}).get("lastGame")
    if not game:
        none = (
            "LAST COMPLETED GAME: none — do not invent a prior result."
            if live
            else "LAST GAME: none on the current slate yet — skip lastGameReview."
        )
        return "\n\n".join(p for p in (live, none) if p)
    loc = "vs" if game.get("homeAway") == "home" else "@"
    status = _game_status_note(game)
    if game.get("completed") and game.get("kcScore") is not None:
        lead = "LAST GAME (review this with real analysis; do not invent a different score):"
    else:
        lead = (
            "LAST GAME is not a final. Do not invent a result or score; "
            "leave lastGameReview.result and lastGameReview.score empty:"
        )
    when = _kickoff_when(game) or (game.get("date") or "")[:10]
    lines = [
        lead,
        f"  {game.get('seasonType','reg')} wk{game.get('week')} "
        f"{when} KC {loc} {game.get('opponent')}"
        f"{status} at {game.get('venue') or '—'}",
        "  Only this last-game final may appear unlabeled. Any other final "
        "must name that opponent — do not drop a prior score (3-20, 22-6) "
        "into this review.",
    ]
    part = collect.kickoff_part_of_day(game.get("date") or "")
    if part:
        window = (
            f"  KICKOFF WINDOW: {when} is {part} in America/Chicago. "
            "Name the part of day only if you mention the window at all."
        )
        lines.append(window)
    if live:
        lines = live.split("\n") + [""] + lines
    recap = collect.resolve_recap_scorers(
        collect.expand_recap_pbp(
            (signals or {}).get("lastGameRecap") or {},
            (signals or {}).get("roster") or [],
        )
    )
    allowed = _allowed_facts(recap)
    if allowed:
        lines.extend(allowed)
    kc = recap.get("kc") or {}
    opp = recap.get("opp") or {}
    if kc or opp:
        lines.append(
            "  LAST-GAME BOX (ESPN — do not mix these with the prior-game box):"
        )
        if kc:
            lines.append("    KC: " + ", ".join(f"{k}={v}" for k, v in kc.items() if v))
        label = recap.get("oppAbbr") or "OPP"
        if opp:
            lines.append(f"    {label}: " + ", ".join(f"{k}={v}" for k, v in opp.items() if v))
        lines.append(
            "  LAST-GAME CLOCK/DOWNS stay with this opponent."
            + _box_clock_note(kc, opp, label)
            + _box_drive_note(kc, opp, label)
            + _prior_passing_note(recap.get("prior") or {})
        )
    plays = recap.get("scoringPlays") or []
    if plays:
        lines.append(
            "  SCORING PLAYS (ESPN — team, quarter, clock, type, player, yards, "
            "score after; credit the TEAM on each line, do not invent a "
            "different sequence or give a score to the other club):"
        )
        for play in plays:
            lines.append(_format_scoring_play(play))
        lines.extend(_format_scoring_table(plays))
    else:
        for play in recap.get("scoring") or []:
            lines.append(f"  score: {play}")
    drives = recap.get("driveResults") or []
    if drives:
        lines.append(
            "  NON-SCORING DRIVE RESULTS (missed FG, INT, fumble, turnover on "
            "downs — team, quarter, clock; these are not made field goals):"
        )
        for row in drives:
            lines.append(_format_drive_result(row))
    for leader in recap.get("leaders") or []:
        lines.append(
            f"  KC leader: {leader.get('player')} — {leader.get('category')} "
            f"({leader.get('value')})"
        )
    prior = recap.get("prior") or {}
    if prior.get("kc") or prior.get("opp"):
        label = prior.get("opponent") or prior.get("oppAbbr") or "prior opponent"
        lines.append(
            f"  PRIOR GAME BOX vs {label} (ESPN team totals, not a player line; "
            "do not blend first downs, third down, or possession with the last game):"
        )
        if prior.get("kc"):
            lines.append(
                "    KC: " + ", ".join(f"{k}={v}" for k, v in prior["kc"].items() if v)
            )
        if prior.get("opp"):
            abbr = prior.get("oppAbbr") or "OPP"
            lines.append(
                f"    {abbr}: "
                + ", ".join(f"{k}={v}" for k, v in prior["opp"].items() if v)
            )
        prior_label = prior.get("oppAbbr") or "OPP"
        prior_clock = _box_clock_note(prior.get("kc") or {}, prior.get("opp") or {}, prior_label)
        if prior_clock:
            lines.append(
                "  PRIOR-GAME CLOCK belongs to the team on that box line."
                + prior_clock
            )
    for play in recap.get("plays") or []:
        if not isinstance(play, dict):
            continue
        kind = (play.get("kind") or "").lower()
        if (
            kind not in {"fumble", "int", "rush"}
            and "deep" not in (play.get("direction") or "")
        ):
            continue
        stamp = " ".join(
            p
            for p in (
                f"Q{play.get('quarter')}" if play.get("quarter") else "",
                play.get("clock") or "",
            )
            if p
        )
        credit = []
        if play.get("forcedBy"):
            credit.append("forcedBy=" + play["forcedBy"])
        if play.get("recoveredBy"):
            credit.append("recoveredBy=" + play["recoveredBy"])
        if play.get("interceptedBy"):
            credit.append("interceptedBy=" + play["interceptedBy"])
        extra = f" ({', '.join(credit)})" if credit else ""
        lines.append(
            f"  PBP {stamp} {play.get('team') or ''} "
            f"{play.get('kind') or ''} {play.get('direction') or ''}"
            f"{extra}: {play.get('text') or ''}"
        )
    if recap.get("plays"):
        lines.append(
            "  SCHEME LIMITS: rush gap, rush direction, and blitz type are "
            "allowed only when that play's PBP direction or text names them. "
            "Do not invent a gap for Walker's 70 or a blitz that produced an "
            "interception. The zone-blitz XO card is a call, not a takeaway "
            "credit. Write initials as "
            "'L. Sneed' or 'L'Jarius Sneed', never 'L'Sneed'."
        )
    return "\n".join(lines)


def _roster_block(roster: list | None) -> str:
    rows = [
        row
        for row in (roster or [])
        if isinstance(row, dict) and (row.get("fullName") or "").strip()
    ]
    if not rows:
        return ""
    lines = [
        "KC ROSTER (exact full names — use these on first mention; do not "
        "invent a different first name or expand initials by guess):"
    ]
    for row in rows:
        pos = (row.get("position") or "").strip()
        group = (row.get("group") or "").strip()
        tail = " ".join(p for p in (pos, group) if p)
        name = row["fullName"].strip()
        if tail:
            lines.append(f"  {name} ({tail})")
        else:
            lines.append(f"  {name}")
    return "\n".join(lines)


def _news_brief(news: list[dict]) -> str:
    if not news:
        return "NEWS WIRE: (empty — rely on durable knowledge and cite nothing)"
    lines = ["NEWS WIRE (cite these by publisher + url):"]
    for i, n in enumerate(news, 1):
        lines.append(
            f"  [{i}] {n['publisher']}: {n['title']}"
            + (f"\n      {n['summary']}" if n.get("summary") else "")
            + f"\n      url: {n.get('url','')}"
        )
    return "\n".join(lines)


def _concept_menu() -> str:
    lines = ["ALLOWED DIAGRAM CONCEPTS (use the exact key):"]
    for key, spec in diagrams.CONCEPTS.items():
        lines.append(f'  "{key}" — {spec["title"]} ({spec["side"]}): {spec["blurb"]}')
    return "\n".join(lines)


def _schema_hint(phase: dict, record: str = "", is_game_day: bool = False) -> str:
    record_hint = (
        record
        or "current slate W-L from completed regular-season games — never last season"
    )
    if is_game_day:
        analysis_hint = [
            "brief last-game context under the 120-word cap; shift depth to "
            "gamePlan, matchups, storyline, and xsandos — not a film-room minimum"
        ]
        takeaway_body = "brief takeaways that fit the 120-word last-game cap"
    else:
        analysis_hint = [
            "4-5 film-room paragraphs of analysis — not a box-score recitation"
        ]
        takeaway_body = "4-5 takeaways, 3-4 sentences each"
    return json.dumps(
        {
            "edition": "omit — the desk writes the edition header",
            "record": record_hint,
            "headline": "punchy edition headline",
            "sectionTitles": {"lastGame": "topic-specific context heading", "currentState": "current roster story", "gamePlan": "upcoming opponent thesis", "pressConferences": "dated podium coverage heading"},
            "dek": "one-sentence standfirst",
            "videoHook": "spoken cold-open line for the YouTube episode",
            "theEdge": "one-sentence thesis on where the season is trending",
            "editorNotes": [
                "private fact-check or editor asides — never rendered on the site"
            ],
            "storyline": {
                "lede": "the evolving story, one strong paragraph",
                "body": [
                    "4-5 substantive paragraphs (~100-130 words each) building the arc, looking ahead"
                ],
            },
            "lastGameReview": {
                "opponent": "last opponent",
                "label": "Week N · Day Mon DD",
                "result": "W | L | T",
                "score": "KC 24–17",
                "lede": "one-paragraph recap of what actually happened",
                "analysis": analysis_hint,
                "takeaways": [{"title": "takeaway", "body": takeaway_body}],
                "whatWorked": ["concrete things that held up"],
                "whatDidnt": ["concrete things that broke or lagged"],
            },
            "currentState": {
                "lede": "where the Chiefs are right now after that result — 3-4 substantive paragraphs across this section",
                "record": "current relevant record",
                "workOn": [
                    {"title": "fix or install", "body": "why it matters this week"}
                ],
                "thinkAbout": [
                    {"title": "question / debate", "body": "what the staff and fans should weigh"}
                ],
            },
            "gamePlan": {
                "opponent": "next opponent",
                "lede": "the assignment and the stakes",
                "howTheyMatch": "how the two teams match up — styles, personnel, leverage — fuller howTheyMatch",
                "keys": [
                    {"title": "game-plan key", "body": "how KC attacks or takes it away"}
                ],
                "script": ["5-6 items, 2-3 sentences each — concrete calls / adjustments for next Sunday"],
            },
            "nextGame": {
                "label": "Week N · Day Mon DD",
                "opponent": "Team",
                "at": "venue or '@ City'",
                "tv": "network",
                "note": "one line of stakes",
            },
            "spotlight": [
                {"tag": "short label", "title": "storyline title", "body": "3-4 sentences"}
            ],
            "matchups": [
                {
                    "unit": "e.g. Chiefs pass rush vs. Broncos OL",
                    "chiefs": "KC side",
                    "opponent": "opp side",
                    "edge": "KC | OPP | PUSH",
                    "note": "5-6 matchups, 3-4 sentences per note",
                    "chiefsStat": "optional exact sourced stat, else empty",
                    "opponentStat": "optional exact sourced stat, else empty",
                    "statSource": "provided source URL for both stats, else empty",
                    "statDate": "source date, else empty",
                }
            ],
            "xsandos": [
                {
                    "title": "play/scheme title",
                    "situation": "down/distance/context vs. THIS opponent",
                    "concept": "one allowed concept key — each of the 6 cards uses a different key",
                    "why": "why this call wins NOW — tie it to named players, current "
                           "injuries/availability, personnel battles, and the matchup "
                           "edges in this edition — 3-4 sentences",
                    "coaching": "the film-room coaching point, specific to the players "
                                "who will execute it — 3-4 sentences",
                    "labels": {"x": "route", "z": "route", "te": "route"},
                    "playmakers": [{"name":"verified player", "role":"proposed schematic role"}],
                }
            ],
            "coaching": [{"topic": "coaching matchup/staff note", "detail": "3-4 sentences"}],
            "injuries": [
                {"player": "name", "status": "e.g. PUP/Questionable/Out", "note": "context", "source": "publisher"}
            ],
            "personnel": [{"move": "roster move/battle", "detail": "3-4 sentences", "players":["verified full player name"]}],
            "strategies": ["5-6 items, 2-3 sentences each"],
            "debates": ["5-6 items, 2-3 sentences each"],
            "runOfShow": [],
            "sources": [
                {"title": "headline", "publisher": "name", "url": "url", "note": "why it matters"}
            ],
        },
        indent=2,
    )


def _markets_brief(markets: dict) -> str:
    if not markets:
        return ""
    lines = ["MARKETS & PREDICTIONS (reference these; cite the named source):"]
    model = markets.get("model")
    if model:
        lines.append(
            f"  Model: {model['label']} has KC {model['kcWin']}% to win the next game"
            + (f" (opp {model['oppWin']}%)" if model.get("oppWin") else "")
            + f" — source {model['source']}."
        )
    vegas = markets.get("vegas")
    if vegas:
        lines.append(
            f"  Vegas ({vegas.get('provider','book')}): {vegas.get('spreadDetail','')}, "
            f"O/U {vegas.get('overUnder')}, KC ML per book — source {vegas['source']}."
        )
    lines.append(
        "  Use these to frame expectations honestly (favored/underdog, value vs. narrative). "
        "Do not overstate certainty."
    )
    return "\n".join(lines)


def _prior_titles_block(prior_editions: list[dict] | None) -> str:
    """Tell the writer not to reprint recent headline / dek / theEdge copy."""
    if not prior_editions:
        return ""
    lines: list[str] = []
    newest = prior_editions[0]
    newest_headline = (newest.get("headline") or "").strip()
    newest_dek = (newest.get("dek") or "").strip()
    newest_edge = (newest.get("theEdge") or "").strip()
    if newest_headline or newest_dek or newest_edge:
        consec = ""
        mode = str(newest.get("mode") or "").lower()
        edition = str(newest.get("edition") or "").lower()
        if mode == "preview" or "preview" in edition:
            consec = (
                " This is a consecutive Preview covering the same game — "
                "facts may be unchanged; the dek and theEdge must still be "
                "new wording."
            )
        lines.append(
            "FORBIDDEN VERBATIM COPY from the most recent published edition. "
            "Headline, dek, and theEdge must not match these strings "
            "(case and extra whitespace do not count as new copy)."
            + consec
        )
        if newest_headline:
            lines.append(f"  headline: {newest_headline}")
        if newest_dek:
            lines.append(f"  dek: {newest_dek}")
        if newest_edge:
            lines.append(f"  theEdge: {newest_edge}")
    lines.append(
        "DO NOT REUSE these recent titles. Write a fresh headline, dek, and "
        "theEdge that do not match any of the following (case and extra "
        "whitespace do not count as a new title):"
    )
    seen: set[tuple[str, str, str]] = set()
    listed = 0
    for ed in prior_editions:
        headline = (ed.get("headline") or "").strip()
        dek = (ed.get("dek") or "").strip()
        edge = (ed.get("theEdge") or "").strip()
        triple = (
            " ".join(headline.lower().split()),
            " ".join(dek.lower().split()),
            " ".join(edge.lower().split()),
        )
        if not any(triple) or triple in seen:
            continue
        seen.add(triple)
        when = (ed.get("generatedAt") or ed.get("slug") or "prior")[:16]
        lines.append(f"  [{when}]")
        if headline:
            lines.append(f"    headline: {headline}")
        if dek:
            lines.append(f"    dek: {dek}")
        if edge:
            lines.append(f"    theEdge: {edge}")
        listed += 1
    if listed == 0 and not (newest_headline or newest_dek or newest_edge):
        return ""
    return "\n".join(lines)


def _hours_until_kickoff(phase: dict, next_games: list[dict], now=None) -> float | None:
    """Hours from `now` to the next-game kickoff, or None when unknown."""
    now = now or datetime.now(timezone.utc)
    game = phase.get("nextGame") or next(iter(next_games or []), {})
    try:
        kickoff = datetime.fromisoformat(str(game.get("date", "")).replace("Z", "+00:00"))
        if kickoff.tzinfo is not None:
            return (kickoff - now).total_seconds() / 3600
    except (ValueError, TypeError):
        return None
    return None


def is_game_day_preview(phase: dict, next_games: list[dict], now=None) -> bool:
    """True when kickoff is in [0, 24] hours, inclusive of the exact 24h boundary."""
    hours = _hours_until_kickoff(phase, next_games, now=now)
    return hours is not None and 0 <= hours <= 24


def preview_guidance(phase: dict, next_games: list[dict], now=None) -> str:
    """Shift space toward the approaching game without changing phase detection."""
    if is_game_day_preview(phase, next_games, now=now):
        return ("GAME-DAY PREVIEW: lead with the upcoming opponent, verified availability, "
                "matchup keys and what to watch. Devote at least three quarters of the analysis "
                "to the current/upcoming game. Limit last-game context to at most 120 words; "
                "include only facts that support the next-game plan. Do not claim an inactive "
                "list, outcome or final score before official confirmation.")
    return ("PREVIEW: lead with the upcoming opponent and give the next-game plan more space "
            "than the previous result. Keep last-game analysis as supporting context, with "
            "specific matchup keys, verified availability and topic-specific headings.")


def build_user_prompt(
    signals: dict,
    phase: dict,
    next_games: list[dict],
    prior_editions: list[dict] | None = None,
    now=None,
) -> str:
    team = config.TEAM
    slate_record = phase_mod.current_record(signals.get("schedule") or [], phase)
    last_season_bit = (
        f"Last season ({team['last_season']}) finished {team['last_season_record']}. "
        "That is history, not the live record."
    )
    current_bit = (
        f"CURRENT {team['season']} slate record: {slate_record}."
        if slate_record
        else (
            f"CURRENT {team['season']} slate record: none yet. "
            f"Do not print {team['last_season_record']} as the live record."
        )
    )
    facts = (
        f"TEAM FACTS: {team['name']} — HC {team['head_coach']}, OC "
        f"{team['offensive_coordinator']}, DC {team['defensive_coordinator']}, "
        f"QB {team['quarterback']}. {last_season_bit} {current_bit} "
        f"Camp at {team['camp_site']}. Home: {team['stadium']}."
    )
    phase_line = (
        f"SEASON PHASE: {phase.get('label')} (type={phase.get('type')}, "
        f"mode={phase.get('mode')}, week={phase.get('week')}). "
        f"Frame the edition for this phase and always look ahead."
    )
    guidance = {
        "training-camp": "Focus on camp battles, Mahomes' rehab ramp, install/scheme "
        "identity, rookies who must play early, and what a strong camp unlocks for Week 1. "
        "If a preseason or prior game is on the slate, review it before looking ahead.",
        "preseason": "Treat preseason as a dress rehearsal: review the last result, "
        "name the roster-bubble and install issues it exposed, then game-plan the next "
        "exhibition and how that opponent matches up.",
        "regular": "Open with a real last-game film review, then the current state of "
        "the season (what to fix), then a full next-game game plan and matchup thesis.",
        "postseason": "Raise the stakes: review the last playoff/regular result, the "
        "current state of the roster, then the next opponent's game plan and matchups.",
        "offseason": "Advance the roster-building story: what last season/last game "
        "proved, what still needs answering, and how the pieces point toward the opener.",
    }.get(phase.get("type"), "Advance the Chiefs story and look ahead.")

    game_day = False
    if str(phase.get("mode") or "").lower() == "preview":
        game_day = is_game_day_preview(phase, next_games, now=now)
        guidance = preview_guidance(phase, next_games, now=now)
    chunks = [
        facts,
        phase_line,
        "EDITORIAL GUIDANCE: " + guidance,
    ]
    recent = _prior_titles_block(prior_editions)
    if recent:
        chunks.append(recent)
    roster_block = _roster_block((signals or {}).get("roster") or [])
    if roster_block:
        chunks.append(roster_block)
    chunks.extend(
        [
            _last_game_brief(signals, phase),
            _schedule_brief(signals.get("schedule", []), next_games),
            _markets_brief(signals.get("markets", {})),
            _news_brief(signals.get("news", [])),
            _concept_menu(),
            "Return JSON with EXACTLY these keys (values are hints, replace them):\n"
            + _schema_hint(phase, slate_record, is_game_day=game_day),
            "LENGTH TARGET: 4,200–4,800 prose words before drops, comfortably "
            "above the 3,900-word publish floor.\n"
            "KICKOFF FACT: every game line includes its official America/Chicago "
            "kickoff (e.g. 'Sun Oct 4, 3:25 PM CT') and a KICKOFF WINDOW part of "
            "day. Use only that supplied string for the window.\n"
            "Rules: Always fill lastGameReview (unless LAST GAME says none), "
            "currentState, and gamePlan with specific, non-generic analysis. "
            "EXACTLY 6 xsandos cards — four offense, two defense — each "
            "using a DIFFERENT allowed concept key. Every card must earn its "
            "place in this edition: ground the situation, 'why', and coaching "
            "point in the current facts above — the upcoming opponent, injuries "
            "and availability, personnel/camp battles, coaching tendencies, and "
            "the strengths and weaknesses driving your matchup edges — and name "
            "the specific players or coaches involved. No generic filler that "
            "could run any week. 5-6 matchups. "
            "5-6 spotlight/strategies/debates. Every injuries[].source and every "
            "sources[] entry must correspond to a provided news item or be omitted. "
            "Do not invent or include X/Twitter status URLs — the desk "
            "attaches official embeds and locker-room posts after oEmbed "
            "verification. "
            "Do not invent or include YouTube video IDs — the desk attaches "
            "verified press-conference embeds after YouTube oEmbed. "
            "Output ONLY the JSON object.",
        ]
    )
    return "\n\n".join(chunks)
